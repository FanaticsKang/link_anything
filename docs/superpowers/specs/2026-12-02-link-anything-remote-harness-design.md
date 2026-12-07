# link_anything 设计：Harness 跨机器（新建与删除 harness、ssh 接入另一台电脑、对账式同步）

> 2026-12-02。状态：已批准（用户，2026-12-03："ok，批准，writing plans"）。评审：一位"拿着本文去排计划"的工程师（子智能体）通读全文并逐条对照了代码（2026-12-02）；它确认第 2 节的现状描述全部属实，揪出的四个口子（新机器在写建 harness 请求时还没有机器名、机器记录被界面与 router 两个进程写、删除贴话之后由谁推进收尾、提问登记不该全量推给每台机器）已按裁定补进 5.1、5.3、5.6、5.9 与 11。
> 本文是《2026-11-28-link-anything-design.md》"第二步（远端）"的重启与改写。那次设想的是"远端仅 171docker、`deploy` 一条命令部署"，没有实现；本文按用户 2026-12-02 的新决定重做：新建的单位是 harness（不是机器），harness 属于某台机器，一个 harness 由人贴一段话建起它的守护会话（即此前文档里的"值守会话"，本文跟随用户的叫法）。
> 第一版 §3 的约束除本文注明外全部沿用：中心主动外连（只有中心经 ssh 连对面，不要求对面访问本机）、纯标准库、消息与状态全落文件、Windows 文件语义、内网离线、不去逆向 zcode 内部 API。
> 前四期界面机制（快照、令牌、请求目录、值守代建 agent、防注入）除本文注明外不变。

## 1. 意图与为什么

用户 2026-12-02 的原话要点，按时间顺序（后者覆盖前者）：

1. "要连接另一台电脑的一个 agent，电脑可以使用 ssh 连通；增加一个功能，可以新建一个机器和 harness，目前的 harness 暂时只支持 zcode；创建这个页面，然后实现这功能。"
2. "新建的不是机器，直接新建 harness，不过这个 harness 属于另一台机器。"
3. "然后开始同步，同步完成后，这台机器上会展示一段话，这段话贴到那台机器上，就创建了守护会话。"
4. "这台机器的 harness（zcode）可以删除和新建，也会重复这个过程，只是没有 ssh 连接。默认为本机的 ssh 连接。"　"本机无法再新建 zcode，需要删除之后才能再新建。"
5. "对面的电脑是 windows，目前是免密钥，我建议第一次连接的时候设置 ssh 的时候要选择密钥，然后要部署过去，部署成免密钥的。"（读法：对面现在要输密码、没配密钥；第一次连接时选一把密钥，把公钥部署过去，之后免密。）
6. "删除的时候也有一段对话，给到守护会话就删除。"　删除的清理范围选第 2 种：停同步，再把对面 ZCode 的钩子配置卸掉；代码和数据目录留着。
7. （2026-12-03，审文档时）"要放在～/.link_anything 下，本机也要 copy 到这个目录下。"——代码的安装位置两台机器统一是 `~/.link_anything`；本机也从仓库拷一份装到那里跑，不再直接跑仓库里的代码。

为什么现在做：用户的终局是多 harness、多电脑、多个守护会话，并且要一个不依赖各个 harness 自身界面的统一控制台。这次是"第二步远端"的正式重启，并且改由界面发起。

本轮对话里另外拍板的三件事：

- **harness 当"类型"看**，现在只有 zcode 一种；部门 = 机器 × harness 类型，一台机器上同一种 harness 只有一个。
- **消息怎么跨机器**：对账式同步（§3）。
- **界面放在哪**：收在通讯录里，不加页签（§3）。

成功是什么样：在界面上给另一台 Windows 电脑新建一个 zcode harness，输一次密码、贴一段话之后，那台电脑上的 agent 和本机的完全一样——能被守护会话代建、接线、盲发互达、被叫醒、提问；通讯录里只是多一个部门，部门名默认是那台电脑的计算机名。之后能从界面把它删干净，再重新建。

## 2. 现状（2026-12-02 查到的事实）

**部门与机器**

- 界面快照里部门已经是 (harness, machine) 两元组（同一个 harness 在两台机器上是两个部门），但后端各处只按 harness 认部门：值守登记 `doorkeepers/<harness>.json`、`Store.claim_wake(harness)`、`Store.claim_requests(harness)`、请求记录的 `harness` 字段、`ops.request_harness` 的重名检查，全部没有机器。
- agent 记录有 `machine` 字段，但注册时写死 `'local'`（`cli._cmd_register` 与 `_register_from_request` 两处）；`ops.department_of` 把缺失或 `'local'` 换成本机的 `COMPUTERNAME`，只用于显示。
- 现在的"＋ 新建部门"只有一个框（部门名），请求 `kind=harness` 由任意一个部门的守护会话认领（`claim_requests` 的 `kind == 'harness'` 分支），守护会话调 `CreateSession` 建出新会话，新会话跑 `doorkeeper-join`（只扫 `requests/claimed/`）。部门永远落在本机。harness 实际只是个部门名，类型隐含就是 zcode。
- harness 类型的实际分布：生产数据里 `zcode` 部门有守护会话；`workbuddy` 部门是桥的两个服务身份（`harness` 字段是 `workbuddy`），没有守护会话。main、timer 没有 `harness` 字段，按 zcode 算——删本机 zcode 会删掉它们，碰不到桥的两个身份（2026-12-03 查生产数据确认）。

**数据与钩子**

- 所有消息、注册、能力项、唤醒、请求都是读写数据根下的文件；数据根 = `LINK_DATA` 或 `<项目>/data`。钩子和 agent 命令在会话所在的机器上跑，直接读写这个目录。
- **代码里没有任何 ssh、peer、relay、deploy**。第一版设计留过方案（`peers/<peer>.json`、对端 `relay/inbox` 与 `relay/outbox`、中心周期推拉、`deploy --peer`），一个字没写。
- agent 侧代码对数据根的依赖不止收发件箱。每个命令和每次钩子都要查注册表（`agent_by_session`）；钩子直接改写 agent 记录里的 `last_seen`、`last_poll`（`heartbeat`、`touch_poll`），PostToolUse 的节流读的就是记录里的 `last_poll`；`link me` 读 `edges/` 算通道方向；钩子注入的能力清单读 `edges/` 加 `caps/`；提问方的本地记录在 `outbox/<名字>/`；`router_alive()` 读心跳文件。
- 守护会话侧依赖 `doorkeepers/`、`queue/wake/`、`requests/`、`projects.json` 及其暂存、尝试标记；`wake.gate`、`wake.wait`、`render_jobs` 都在守护会话所在机器的钩子进程里跑。
- **唤醒计数是两处合写的**：`wake.sweep`（中心 router，每 5 秒）在 agent 不空闲时删 `wakestate/<名字>.json`（"一有新的活动就重新计数"）；`wake.claim`（守护会话所在机器）给它加认领次数、记认领时间。
- 界面的聊天记录读收方的 `archive/<名字>/`；"待收数"数 `inbox/<名字>/` 里的文件。
- `cli.py` 硬编码本机路径：`HOOK_PY`、`HOOK_CLI`（指向主检出，所以从 worktree 跑 `hooks on` 注册的也是主检出）、`CONFIG_PATH`。`hooks_on` 写进配置的匹配器是 `{'command': HOOK_PY, 'args': [HOOK_CLI, 'hook', 事件]}`——换成别的机器，这三样都不同。
- 中心的代码是从仓库里直接跑的：router、界面、钩子都指向 `C:\Users\kang\Documents\project\link_anything\link\cli.py`，生产数据在仓库的 `data/`（被 `.gitignore` 忽略）。
- **会话的钩子命令在会话创建时就定死，之后改配置它不跟着改**：autoperm 那次窗口期建出的会话（2026-12-02），配置恢复之后仍指向窗口期那个 worktree 的 cli.py。
- 消息编号是 `<毫秒时间戳>-<8 位十六进制>`（`new_id`），按发送方的时钟。
- 文件原语：`write_json` 写 `<名>.<随机>.tmp` 再改名；`locked(目录)` 在目录里开 `.lock` 文件加锁；`write_json` 的中间文件以 `.tmp` 结尾（巡检数"有信"时靠这点避开）。

**时序常数**：router 主循环 `SCAN_INTERVAL` 0.3 秒；唤醒巡检 5 秒一轮；空闲阈值 60 秒；认领后冷却 90 秒；挂等单次上限与每轮预算 540 秒，挂等时每 0.3 秒看一眼队列；守护会话失联阈值 600 秒；PostToolUse 节流 10 秒。

**界面服务**：两个页签（通讯录、群聊）；九条 POST（`ui.POST_ROUTES`）；请求体上限 8192 字节；只听 127.0.0.1，令牌只存内存；页面 CSP 只放行内联脚本与同源请求。

**会话工具**：守护会话手里 `CreateSession`、`SendToSession`、`OpenSession`、`SetSessionArchived`、`RenameSession`、`CronCreate`、`ListProjects` 都已实测可用。会话删自己的定时任务（`CronDelete`）、会话归档自己也都可行（2026-12-03 用一次性会话实测：`CronDelete` 回 `deleted: true`；对自己调 `SetSessionArchived` 回 `applied`，之后那一轮仍把最后一句回复说完）。`CronList` 列出的是这个 ZCode 里的全部定时任务、条目里没有所属会话——只能按标题找。

**平台**：中心是 Windows，Python 3.12.9。对面是 Windows，现在登录要输密码。本机 `~/.ssh` 有 `id_ed25519`、`id_rsa` 两把密钥；系统自带 `C:\Windows\System32\OpenSSH\ssh.exe`（OpenSSH_for_Windows_9.5p2）。Windows 的 ssh 服务对管理员账户默认不读用户目录下的 `authorized_keys`，而读 `C:\ProgramData\ssh\administrators_authorized_keys`（要求它的权限只给 SYSTEM 与 Administrators）。Windows 上 ssh 默认 shell 是 cmd.exe，命令行以引号开头且引号多于两个时它会吃掉首尾两个引号。

**测试基线**：main@d1e4730（2026-12-03 对齐；create-then-wait 那次合入后的记录是 648 个测试全绿，动工时以实跑为准）。

## 3. 方案选择（已与用户确认，2026-12-02）

### 3.1 消息怎么跨机器

**做法一：对账式同步（用户选）。** 对面装同一套 link 代码，读写它自己电脑上的一个数据目录；这个目录是中心数据在它那台机器上的"分身"。中心 router 里每个对面机器一个同步线程，经 ssh 连一次对面对一次账：中心有给对面的就送过去，对面新产生的就收回来。哪类文件归谁写用一张表定死（§5.6）。两边各留一份，断线时东西停在各自硬盘上，连上后补发。时延：中心到对面约 1–2 秒（有新东西立刻推），对面到中心约 3 秒（中心每 3 秒问一次，安静时放慢到 15 秒）。代价：新写一个同步器和归属表；对面那份代码有几处要认得出"我是对面"。

做法二：隧道加接口——中心到对面架常连的 ssh 反向隧道，对面的命令和钩子不存业务数据，每次穿过隧道直接读写中心。时延接近即时。被否：对面每次工具调用都要过隧道，隧道一断对面整个停摆，还是得给对面做离线排队；中心要新开二十多个接口；隧道口把中心的服务暴露给对面电脑，任何 agent 都碰得到，要另配令牌把操作者接口挡在外面。

做法三：共享文件夹——两台都是 Windows，让对面直接用中心的共享目录。被否：要对面能访问本机（违反"只有中心往外连"）；文件锁和原子改名在共享目录上不保证和本机一样，而整套消息机制都压在这两样上。

### 3.2 界面放在哪

**收在通讯录里，不加页签（用户选）。** 部门标题栏加一个 ⋯ 菜单（"状态…"、"删除 harness"），"＋ 新建部门"换成"＋ 新建 harness"，"那段话"用对话框展示。独立页签「Harness」被否。

### 3.3 第一次连接的密码怎么输

**弹一个终端窗口，输一次密码（我的裁定，用户在草图上点过头）。** 页面选好密钥后弹出一个新的控制台窗口跑 ssh，密码在那个窗口里输，link 不经手密码。被否的两个：页面里填密码（密码要经过界面进程，还得落一个临时的 askpass 脚本）；让操作者自己在终端里敲命令（要抄一长串命令）。

## 4. 架构（相对现状的增量）

```
中心（本机 Windows）
  仓库里的 link/                   只是源码：`python link/cli.py install` 把它拷到下面那儿
  ~/.link_anything/link/           装好的代码：router、界面、钩子都从这里跑
  ~/.link_anything/data/           数据根（生产数据，一次性从仓库的 data/ 迁来）
      router.py ── serve() 里多挂一个同步器：每个在线的对面机器一个线程
      ui.py     ── 新建／删除 harness 的三条流程（经 ssh 做对面那侧的一次性动作）
      sync.py   ── 新：对账同步（清单、归属表、两端角色、协议编解码、同步状态）
      remote.py ── 新：机器记录、ssh 调用、密钥部署、安装与卸载
    data/machines/<机器>.json        机器记录（内部用，界面上不是一件事）
    data/sync/<机器>.json            中心侧的同步状态（对面上次报的清单、待删名单）
        │ ssh（中心主动外连，密钥登录；推过去的是中心正在跑的这份代码）
        ▼
对面（另一台 Windows）
  ~/.link_anything/link/             同一份代码（装过去的就是中心在跑的那份）
  ~/.link_anything/data/             分身：中心数据在这台机器上的那一份
  ~/.link_anything/data/machine.json "我是对面"：机器名（中心没有这个文件）
  那台电脑的 ZCode ── 钩子 ──▶ 同一份 cli ──▶ 读写本地分身
  守护会话（一个 ZCode 会话，每分钟巡检，用会话工具叫醒那台机器上的 agent）

（`~` 即 `%USERPROFILE%`。）
```

分工：

- **持续的事归 router**：对账同步。router 不在线则跨机器也停，和现在"router 不在线则本机互发也停"一致（我的裁定）。
- **一次性的事归界面**：连 ssh、部署、卸钩子。它们是操作者动作，和改名、启停 router 同类。
- **应用侧的事归那台机器上的守护会话**：建 agent 会话、叫醒、归档会话、注销自己。和现在一样，只是搬到了对面。

## 5. 关键机制

### 5.1 机器：内部记录，不是界面上的事

用户定了不单独"新建机器"，但 ssh 设置必须记住（同一台电脑删了 harness 再建时不用重输密码）。所以机器只作为内部记录存在：`data/machines/<机器名>.json`，在第一次给某台电脑建 harness 时自动产生。

- **机器名**：对面的 `COMPUTERNAME` 规范化——字母数字之外的字换成 `-`、连续的并成一个、不超过 64 字；不许是 `local`、`link`，不许含 `__`。中心自己的机器名固定记作 `local`（agent 记录里本来就是这条约定）。机器名就是那个部门的默认显示名（现行规则：部门没改名时显示机器名），所以对面部门默认显示那台电脑的计算机名。
- **重名**：已有同名的机器记录而且 ssh 目标不同 → 部署那一步报"已有同名机器，请改那台电脑的计算机名"；机器名和中心自己的计算机名相同（不分大小写）也拒——否则两个部门在通讯录里会同名。
- **两个互不相干的状态字段**。`phase` 是界面流程走到哪（界面进程写）：`awaiting_password`（等你在弹窗里输密码）→ `deploying`（部署中）→ `ready`（钩子已装、该同步了）；harness 删光以后是 `idle`（钩子已卸、代码数据留着、ssh 设置留着）。`sync` 是同步健康（只有 router 的同步线程写）：`online`、`offline`（带原因），还没同步过是 `none`。界面上机器的"状态"：`phase` 不是 `ready` 时显示 `phase`，是就显示 `sync`。
- **记录字段**：机器名、ssh 目标、端口、密钥路径（空＝ssh 默认那把）、对面计算机名、对面的 python 与 cli 路径、ZCode 配置路径、钩子是否已装、`phase`、`created_at`、`deployed_at`、python 版本——以上界面进程写；`sync`、原因、最近一次成功同步的时间、时钟差——以上 router 写。
- **写纪律**：两个进程都写这份记录，所以每次写都持 `machines/` 的目录锁、整份读改写（`locked` ＋ `read_json` ＋ `write_json`），并且只动归自己的字段——界面不碰同步健康，router 不碰流程字段。router 只在 `phase` 是 `ready` 且钩子已装的机器上写同步健康。

### 5.2 部门的键：从 harness 变成（机器, harness）

- **部门 ID = 值守登记文件的文件名**：`zcode`（本机，现状不变）或 `OFFICE-PC__zcode`（对面）。本机 `doorkeepers/zcode.json` 一个字不用迁，正在跑的守护会话不受影响（定时任务绑会话不绑登记文件）。
- agent 记录的 `machine`：`'local'`（或缺）＝本机，其余＝机器名。`department_of` 的显示规则不变。
- 以下各处的 `harness` 参数一律换成部门 ID：`Store.doorkeeper_of`、`set_harness_doorkeeper`、`update_harness_doorkeeper`、`claim_wake`、`claim_requests`、`claimable_requests`、`wake.gate`／`wait`／`patrol_stale`／`_job_blocks`、`ops.request_agent` 的部门校验、`ui._doorkeeper`。`claim_wake`、`claim_requests`、`claimable_requests` 按请求所指 agent／请求记录的（机器, harness）比对：记录里 `machine` 缺失或为空按本机。
- 请求记录一律带 `machine`（缺失按本机）：建 agent 的请求、归档会话的请求、建与删 harness 的请求。
- `list_doorkeepers()` 每条多给一个 `machine`；`doorkeeper_by_session` 返回部门 ID。
- `ops.request_harness` 的重名检查改成：同一台机器上同一种 harness 只能有一个（现有部门 ∪ 已登记的守护会话 ∪ 在途的建 harness 请求）；harness 类型只认 `zcode`，别的类型报"暂不支持"。

### 5.3 新建 harness 的流程

表单（界面已定）：机器（本机／另一台电脑／连过的机器）、ssh 目标、端口、密钥、harness 类型。本机已有 zcode 时提交是灰的，红字"本机已有 zcode，要先删除才能新建"。写请求处有字符集校验：ssh 目标、端口、密钥名、机器名、harness 名各自过白名单（ssh 目标只许 `A-Za-z0-9 . _ - @ : \ [ ]`、1–255 字、不以 `-` 开头——host 会裸放进 ssh 的 argv 末位；端口是 1–65535 的整数；密钥名不含空白、引号与 `% & | ^ ;`；harness 在枚举里；删 harness 的 machine／harness 同一套），流程线程从请求记录取值时再过一遍——手改坏的记录不得走到 ssh。

提交后写一条请求 `kind=harness`，进 `requests/pending/`：`{machine, harness, token, host, step, note}`。本机和连过的机器，`machine` 一开始就是机器名；**新机器提交时机器名还不知道**（要到第②步探环境才有），`machine` 先写 `null`、`host` 记 ssh 目标，探到以后由界面进程把 `machine` 改成机器名。为此立一条新规矩：**建与删 harness 的请求记录是界面进程的流程记录，界面在步骤推进时可以原地改写它**（持 `requests/` 目录锁、整份读改写、`write_json` 原子替换）；其它请求（建 agent、归档会话）照旧只有取消、重发、消费三种整文件操作。新机器同一时刻只允许一个在途——`machine` 还是 `null` 的建 harness 请求已经有一条就拒绝下一条（"已有一台新电脑在连接，等它完成或取消"），因为名字未知时没法按机器去重。

探到机器名之后：已有同名机器记录且 ssh 目标相同 → 沿用它（操作者手填了一台连过的电脑的目标）；同名但目标不同 → 第②步失败（§5.1 的重名）；那台机器上已经有这种 harness → 第②步失败并提示"那台电脑上已经有 zcode 了"，请求留在原地（`failed` 记在哪一步、`note` 记原因，对话框显示原因，关掉对话框即取消）。虚框部门行在机器名出来之前显示 ssh 目标（如 `kang@office-pc · 连接中`），出来之后换成机器名。

**这两类请求不再由守护会话认领执行**——`claim_requests` 改成只认 `kind` 是 `agent` 或 `archive` 的请求（建与删 harness 的请求带着同样的 harness 与机器字段，不按 `kind` 排除会被对面闸门当成待办注入）；`render_jobs` 的 harness 段删掉，`opening_prompt_harness` 改成本节的模板。请求由新会话跑 `doorkeeper-join` 时消费（它改扫 `pending/` 与 `claimed/` 两处）。`machine` 还是 `null` 的请求不推给任何机器。

建 harness 的请求以那个部门的守护会话登记在了为准收尾：对账每轮开头收掉「部门已有值守登记、中心这份却还在」的请求（中心删自己的、对面那份照待删名单删），中心改过的请求不再因对账重推而复活（R40：`run_create` 的最后一步把 `step` 换成 `paste` 发生在最后一次对账之后，对面贴话 join 又赶在下一轮对账之前——没有这道收尾，改过的请求会被当「清单里哈希对不上」推回对面，两边永远收不了尾）。

五步（本机只有后两步；连过的机器前两步几秒内自动完成）：

| 步 | 做什么 | 谁做 | 完成的判据 |
|---|---|---|---|
| ① 连接 | 新机器：弹出控制台窗口，输一次密码，公钥部署到对面（§5.4）。连过的机器：直接测一次免密登录 | 界面进程（后台线程） | 免密登录（`BatchMode=yes`）成功 |
| ② 部署 | 探环境、拷代码、写 `install.json` 与 `machine.json`、装钩子（§5.5）。**每次新建都重拷一次代码** | 界面进程（后台线程） | 对面回显的机器名与预期一致 |
| ③ 同步 | 等第一轮对账成功 | router 的同步线程 | 机器记录里写出最近成功同步的时间；router 不在线时这步一直等，界面写明"router 不在线" |
| ④ 贴话 | 对话框里给出那段话，带"复制这段话" | 操作者 | — |
| ⑤ 就位 | 那台机器的 ZCode 里新建会话、粘贴；新会话跑 `doorkeeper-join --machine … --harness … --token …`，自己建每分钟的定时任务 | 操作者 ＋ 新会话 | 守护会话登记出现、请求被消费；界面自己发现，那一行变在线、对话框自关 |

- 提交那一刻界面就出一条虚框的部门行，点它能回到进度对话框；关掉对话框不影响后台继续做。"进行中的操作"横带里有一行"建 harness：X － <当前步>"。
- **取消**：④之前取消＝删请求、机器回到 `idle`（对面已装钩子的顺手卸掉）；④之后请求还在时取消同样处理，但那段话随即作废（令牌随请求删）。例外（R40）：那个部门已经有值守登记——harness 其实已经就位（对面上 join 办完了、中心这份请求却因上面的复活窗口还活着）——只删请求：不卸钩子、不把机器记录放回 `idle`，那等于取消一个正在跑的 harness。
- **中断**：界面进程在①②中途退出，机器记录停在原状态并带时间；下次打开界面时那一步显示"中断了，重试"，重试从那一步接着做。

### 5.4 第一次连接与密钥部署

1. 页面选的密钥是本机 `~/.ssh` 里现有的（列表＝该目录下的 `*.pub`），或"新建一把"（界面进程跑 `ssh-keygen -t ed25519 -N "" -f ~/.ssh/link_<机器名>`，只在第一次用得上，机器名还没探到之前先不起名——我的裁定：新建的密钥统一叫 `link_ed25519`，已存在就复用）。请求没带密钥时（下拉选了"自动"）由界面进程缺省挑：`~/.ssh` 里现成的第一把（`id_ed25519` 优先），一把都没有才现建 `link_ed25519`；选中的私钥路径写回请求，重试不再重挑。
2. 界面进程先测一次免密登录。已经通（连过的机器、或本来就配了密钥）→ 跳过本节余下部分。
3. 不通则弹窗：`Popen([COMSPEC, '/k', ssh, …, 目标, 远端命令], creationflags=CREATE_NEW_CONSOLE)`。ssh 用系统自带的 `C:\Windows\System32\OpenSSH\ssh.exe`（没有就用 PATH 里的），带 `-o PubkeyAuthentication=no -o PreferredAuthentications=keyboard-interactive,password -o NumberOfPasswordPrompts=3 -o StrictHostKeyChecking=ask`。窗口标题是经 `cmd /k title <标题> & ssh …` 链设置的（标准库的 `subprocess` 传不了窗口标题），固定为「link：部署公钥」——不拼 ssh 目标（目标拼进 cmd 的命令行会被 `&` 一类元字符撕开，写请求处的白名单是第一道、这里不拼是第二道）。第一次连这台主机时"是否信任这台主机"的提问也在这个窗口里答，答过之后 `known_hosts` 里就有它了。
4. 远端命令是 `powershell -NoProfile -EncodedCommand <base64>`：脚本里嵌着公钥那一行（公钥不是秘密），逻辑是：在 `%USERPROFILE%\.ssh\authorized_keys` 里没有就追加；当前账户若是管理员，同时往 `C:\ProgramData\ssh\administrators_authorized_keys` 追加，并用 `icacls` 把它的权限收成只给 SYSTEM 与 Administrators；成功打印 `LINK_KEY_OK`，失败打印一行以 `LINK_KEY_FAIL` 开头的原因。窗口留着不关（`/k`），操作者看得到结果。控制台里只用 ASCII 英文，中文说明放界面上。
5. 界面进程每 2 秒测一次免密登录，成功就进下一步；窗口被关掉、或等了 10 分钟仍不通，这一步停在①并给出"再弹一次"。
6. 密钥有口令（无人在旁边输）→ 免密测试始终失败，①报"这把密钥有口令，换一把或去掉口令"。

**必须真机实测**（§9 的 S1）：在真控制台窗口里 ssh 的密码提问确实走控制台而不是标准输入；管理员账户那一份公钥文件的追加与权限；`/k` 窗口里的退出码与输出。

### 5.5 安装：两台机器同一套步骤

每台机器上 link 都装在 `~/.link_anything`（Windows 即 `%USERPROFILE%\.link_anything`）：`link\` 是代码，`data\` 是数据根（现有规则"数据根在代码目录旁边"不用改），`install.json` 记着这次安装用的 python 与装好的 cli 路径。钩子命令里的 python 与 cli 就取这里（§5.7）。仓库从此只是源码。

**安装三步**（一个函数，两台机器共用）：

1. 把代码拷到 `~/.link_anything/link/`（覆盖同名文件；`data\` 不动）。
2. 写 `~/.link_anything/install.json`：`{"python": 执行安装的解释器, "cli": 装好的 cli.py 路径, "installed_at": 时间}`。
3. `hooks on`：写本机 ZCode 配置，钩子命令指向装好的那份。同一套读改写回读校验，备份留在本机（`.link-bak`）。

**本机**：操作者在仓库里跑 `python link/cli.py install`（新命令，操作者命令）。它就是上面三步，拷的是所在仓库的 `link/`。以后升级也是它：改完代码、跑过测试，`install` 一次，再重启 router 与界面。从任何检出（含 worktree）跑 `hooks on`，写进配置的都是装好的那份的路径。

**对面**：前提是对面的 sshd 是**微软版 OpenSSH**（Windows 的「OpenSSH 服务器」可选功能，或 Win32-OpenSSH 发行包）——用户名写法、管理员账户读的公钥文件、远端命令行都按它来（§9）。界面进程经免密 ssh 做同样三步，前后各加一步。远端命令行由一个函数统一拼（路径都加引号，直接用空格连接；**不再整体包一层引号**——微软 sshd 自己会包一层，§9）：

1. **探环境**（一条 `powershell -EncodedCommand`）：`COMPUTERNAME`、`USERPROFILE`；按 `%USERPROFILE%\.link_anything\python\python.exe`（便携版）→ `py -3`、`python`、`python3`（ssh 会话只有机器级 PATH）→ 注册表 `SOFTWARE\Python\PythonCore\*\InstallPath` 的顺序找 3.10 以上的解释器，记下路径与版本；`%USERPROFILE%\.zcode\cli\config.json` 在不在。没有 Python 走下一步；配置文件不在这一步就停，界面给出原因（"没找到 ZCode 的配置文件，确认用的是登录 ZCode 的那个账户"）。
1b. **没有 Python 就送便携版**：本机 `~/.link_anything/vendor/python-3.12.10-embed-amd64.zip`（官方 embeddable 包，代码里钉死 SHA-256）在，就经反向隧道送到对面，对面核对哈希后解到 `~/.link_anything/python/`；不在就停，界面提示把官方包放到那个目录后重试（附下载地址）。
2. **拷代码**：把**中心正在跑的那份**（`~/.link_anything/link/`，不是仓库）打成 zip，**经反向隧道**送过去解开：中心起的这条 ssh 带一条 `-R 127.0.0.1:端口:127.0.0.1:端口`，对面上只有它自己的 `127.0.0.1` 多出一个端口，对面用 PowerShell 从这个端口取文件并核对 SHA-256；数据沿中心建的那条连接走，对面不需要能访问中心（§9：经标准输入送数据在真机上不可用，scp／sftp 也不通）。
3. **写 `install.json`**。
4. **写 `machine.json`** 到 `~/.link_anything/data/machine.json`：`{"machine": 机器名, "installed_at": 时间}`。有这个文件，那份代码就知道自己是对面（中心没有它）。
5. **装钩子**：对面跑 `"<python>" "<cli>" hooks on`。ssh 里没有 `ZCODE_SESSION_ID`，操作者命令的防线不拦它。
6. **自检**：对面跑 `"<python>" "<cli>" sync-probe`，把 `link` 各模块都 import 一遍再打印机器名与 python 版本——语法不兼容、缺文件都在这里暴露。

**卸钩子**（删 harness 的最后一步，对面上已经没有别的 harness 时做）：对面跑 `hooks off`，只摘 link 自己那三条，用户自己的钩子不动；机器记录回到 `idle`。代码、数据、公钥都不动（用户选的第 2 种）。

对面的代码只在新建 harness 时更新（推的是中心当时在跑的那份）；正在跑的 harness 不做在线升级（§8）。

**本机的迁移**（一次性；新代码合进 main 之后做；用户 2026-12-03 定了现有会话按"甲"处置——用这次的"删除 harness 再新建"重建）：

1. 停掉正在从仓库跑的 router 与界面。
2. 把仓库的 `data/` 整个复制到 `~/.link_anything/data/`，核对两边的文件数一致。仓库里那份**原样留着当备份**，验收通过后再删——旧会话的钩子还会去读它，读到的是迁移前的旧数据，无害。
3. 在仓库里跑 `install`。钩子从此指向装好的那份，但只对此后新建的会话生效（§2）。
4. 从 `~/.link_anything/link/cli.py` 起界面，router 由界面上的按钮起。之后操作者命令都从装好的那份跑（`& <python> $env:USERPROFILE\.link_anything\link\cli.py ui`）。
5. 界面里对 zcode 部门点 ⋯ → 删除 harness → 确认。中心删掉 main、timer 的身份。WorkBuddy 桥的两个服务身份挂在 `workbuddy` 部门下（2026-12-03 查生产数据确认），不受影响。
6. 把删除的那段话贴进**旧的**守护会话。它归档 main、timer 和自己、删掉自己的定时任务；第 3 步的 `doorkeeper-leave` 会在旧的数据目录里找不到请求而报错——模板本来就写了报错也继续。
7. 对话框里点"守护会话不在了，直接删记录"：中心清掉旧登记与请求，本机的 zcode 部门消失。
8. "＋ 新建 harness"，机器选本机，把那段话贴进一个新会话。新的守护会话用的已经是新的钩子路径。
9. 需要的话在通讯录里重新添加 main、timer。
10. §10 第 13 条验收通过后，删掉仓库里的 `data/`。

### 5.6 对账式同步

**每个可同步的文件有唯一的归属（谁产生内容）。** 归属表：

| 路径 | 归属 | 中心 → 对面 | 对面 → 中心 | 对面可消费 |
|---|---|---|---|---|
| `agents/<名字>.json` | 中心（router 登记、能力与归属变更、并入心跳） | 推，只推这台机器上的 agent | — | 否 |
| `edges/*.json`、`caps/<名字>.json` | 中心 | 推，全部（对面算通道方向、算能力清单要用） | — | 否 |
| `asks/<编号>.json` | 中心（router 写） | 推，只推提问方在这台机器上的（登记里有问题原文和提问方、提供方的名字；回答方不读登记，裁决全在中心的 router） | 删除回报（提问方在对面上时它自己删） | 是 |
| `inbox/<名字>/*.json` | 中心（router 投递） | 推，只推这台机器上的 agent | 删除回报 | 是（读完改名进归档） |
| `spool/<会话ID>/*.json` | 中心 | 推，只推这台机器上的会话 | 删除回报 | 是 |
| `queue/wake/<名字>.json` | 中心（巡检写） | 推，只推这台机器上的 agent | 删除回报 | 是（认领改名进 `archive/wake/`） |
| `requests/pending/<编号>.json` | 中心（界面写） | 推，只推这台机器的部门的请求（建 agent、归档会话、建与删 harness） | 删除回报 | 是（认领改名进 `claimed/`；建与删 harness 的请求由 `doorkeeper-join`／`leave` 消费） |
| `requests/claimed/<编号>.json` | 对面（认领时产生） | 界面"重发"时的改名 | 推 | 是（销账即删） |
| `queue/{msgs,regs,caps}/*.json` | 对面（对面的 agent 入队） | 中心处理完后的删除 | 推 | 由中心消费 |
| `doorkeepers/<机器>__<harness>.json` | 对面（登记、巡检盖章） | 删 harness 时的删除 | 推 | — |
| `wakestate/<名字>.json` | 对面（认领记数） | 中心清除（agent 活动时清零）、删 agent 时的删除 | 推 | — |
| `hb/<名字>.json` | 对面（心跳，见下） | — | 推，中心并入 agent 记录 | — |
| `archive/<名字>/*.json`、`archive/wake/*.json`、`archive/spool/**` | 对面（收取时产生） | 删 agent／删 harness 时的整删 | 推 | — |
| `projects.json`（对面的项目注册表正本） | 对面（对面的守护会话同步） | — | 推，中心存成 `machines/<机器>/projects.json` | — |
| `router.heartbeat` | 对面每次成功对账后自己写 | — | — | — |
| `outbox/`、`preagents/`、`log/`、`processing/`、`quarantine/`、`projects.staging.json`、`projects.attempt.json`、`router.stop`、`machine.json`、`bridge*.json`、`departments.json`、`machines/`、`sync/` | 不同步 | | | |

对面的 `agents/` 只镜像这台机器自己的 agent（别的机器的会话 ID 不外送）；`edges/` 与 `caps/` 镜像全部，和本机 agent 今天能读到的一样。提供方的判据（能力清单与提问路由共用）因此**不看注册记录**：＝双向边＋caps 文件在——要求记录会让对面 agent 的清单恒为空、永远不知道能问谁（R44，真机验收抓到；正常删除路径连 caps 与边一起删，孤儿 caps 只可能来自手改）。

**协议**：一轮一次 ssh，这条 ssh 同时带一条反向隧道；对面跑 `"<python>" "<cli>" sync --machine <机器名> --url http://127.0.0.1:端口/令牌/req.json`——请求（一行 JSON）由对面经隧道用 HTTP 取回，应答是一行纯 ASCII 的 JSON 打印在标准输出，退出。**不用标准输入**（§9 实测：对面 sshd 上经标准输入送数据会卡死、截断；标准输出到 6 MB 逐字可靠）。

请求（中心 → 对面）：

```
{"v": 1, "machine": "…", "now": <中心时钟>,
 "push":  [{"path": "inbox/a/….json", "body": "<全文>"}, …],   // 中心归属的新文件与改动，以及中心改写的对面归属文件（如"重发"）
 "del":   ["queue/msgs/….json", …],                            // 中心已删、对面还持有的（任何归属）
 "purge": ["archive/a/", "outbox/a/", …],                      // 按前缀整删
 "ack":   {"queue/msgs/….json": "<sha1>", …},                  // 中心此刻持有的"活跃的对面归属文件"的哈希
 "need":  ["archive/a/….json", …]}                             // 中心点名要内容的（归档类）
```

应答（对面 → 中心）：

```
{"ok": true, "machine": "…", "now": <对面时钟>,
 "put":    [{"path": …, "body": …}, …],                        // 活跃的对面归属文件里哈希与 ack 对不上的，加 need 点名的
 "listing": {"agents/a.json": "<sha1>", …}}                    // 对面此刻持有的全部可同步文件（两种归属都有）的哈希
```

"活跃的对面归属文件" = 上表里归对面的那几行去掉三个归档目录；归档不进 `ack`，靠 `need` 取，所以慢一轮也不要紧。

**每一轮怎么算**（状态都从"清单"推出来，不靠记事）：

- 中心这边的推送 = 中心归属里、这台机器该有、而对面上次报的清单里没有或哈希对不上的文件。清单是上一轮应答带来的；丢失一轮（ssh 中断）下一轮自然补上。
- 对面收到请求：按 `purge`、`del`、`push` 的顺序执行（都走 `write_json`／持目录锁的删除，和其它写者同一套），再算自己的清单。**推过来的收件箱文件如果归档里已有同名文件，就只删不写**——和中心 `deliver` 的幂等规则一样，防止"推过去、对面上已读完"被重投。
- 对面把活跃的对面归属文件里哈希不在 `ack` 或与 `ack` 不同的放进 `put`，`need` 点名的也放进去。
- 中心收应答：先应用 `put`（`hb/` 并入 agent 记录、`projects.json` 换地方存，其余原样落盘），把新清单存进 `sync/<机器>.json`；然后判**消费**：中心归属、允许消费的某个文件，上一轮清单里有（或本轮刚推过去）、这一轮清单里没有、中心这边内容没变 → 中心把自己那份删掉。中心归属、不许消费的文件在对面上不见了 → 下一轮自动再推。**镜像删除**是同一判定的另一半：对面归属的文件从对面报的清单里消失时，中心也删自己那份（对面是正本——对面删了就是删了；只看上次清单里的路径，中心自己的本机文件如本机 agent 的归档从没进过任何清单，绝不会被它碰到）。
- **中心删了就算删**（中心赢）：中心删掉一个对面归属的文件（router 处理完队列、巡检清零唤醒计数、删 agent、删 harness）时把它记进 `sync/<机器>.json` 的待删名单，之后每轮都放进 `del`（整删目录放 `purge`），直到对面报的清单里不再有它才划掉；名单上的路径对面推回来也不收。这样"中心已消费、对面还不知道"的那几秒里文件不会复活。记待删的固定来处：router 处理完 `queue/{msgs,regs,caps}` 的每一条时把路径记进待删名单；巡检把唤醒计数清零（`clear_wake_state`）时同样记。

**心跳**：对面钩子里的 `heartbeat`、`touch_poll` 不再改 agent 记录（那是中心归属），改写 `hb/<名字>.json`＝`{"last_seen": …, "last_poll": …}`；中心并入记录。PostToolUse 节流要读的 `last_poll` 走 `Store` 的一个取值方法：中心读记录，对面读 `hb/`——否则对面照搬会被节流失效，每次工具调用都收一遍信。

**时钟**：每轮请求与应答各带自己当时的时钟。中心按"往返最短的那个样本"估两台机器的时钟差，存进机器记录；并入心跳、唤醒计数、守护会话盖章的时间时按它修正。差超过 5 分钟在"状态"里提示"对面时钟差 X 秒，请校时"。

**节奏**（我的裁定，§9 的 S2 实测后可调）：

- 中心每 0.5 秒比一次"中心归属里这台机器该有的文件"与对面上次报的清单，有出入就立刻起一轮（两轮之间至少隔 1 秒）；没有就按间隔拉：最近 2 分钟内两个方向有过任何变化用 3 秒，否则 15 秒。安静下来以后对面的第一条会慢到 15 秒以内，这是为了不让 ssh 每几秒连一次白烧 CPU。
- 一轮超过 20 秒没回就杀掉 ssh 进程，按失败算。失败后间隔 5、10、20、40、60 秒退避，机器的同步健康记 `offline` 并带原因（超时、连接被拒、认证失败、host key 对不上、对面回的错误）。
- 成功的一轮里对面写自己的 `router.heartbeat`；对面的 `router_alive()` 按 45 秒算过期（中心仍是 5 秒）。所以同步断了，对面的 agent 执行命令时会看到和本机 router 停了一样的提示"router 不在线，消息将在其启动后处理"。

**安全**：请求与应答里的每个路径都要过校验——相对路径、不含 `..`、不绝对、首段在允许的范围里、文件名合 `valid_key` 加 `.json`、整删的前缀必须落在三个允许整删的目录之下。任何一条不过，这一轮整份拒收、记日志。对面的 `sync` 入口只动本地分身，对面的 agent 就算自己拿它来跑也得不到额外权限。

**落盘**：同步状态在中心是 `sync/<机器>.json`（上次清单、待删名单、最近成功时间、连续失败次数）；对面不存状态，每次都是一锤子买卖。状态文件读不出 → 当空清单，下一轮全量补齐。

**挂载**：`serve()` 里多起一个同步器（守护线程），每 2 秒看一眼机器记录：`phase` 是 `ready` 且钩子已装的机器各起一个线程，其余的收线；同步线程每轮开头再看一眼记录，不再是 `ready` 就自己退出、不再写同步健康；`finally` 里和桥、网关一起收。

### 5.7 对面那份代码怎么知道自己是对面

`data/machine.json` 在就是对面，不在就是中心。没有这个文件时，所有行为与现在逐字相同（测试基线不许动）。有它时只变这几处：

- 注册（两处）把 `machine` 写成机器名，不写 `'local'`。
- 心跳写 `hb/`，节流从 `hb/` 读。
- ZCode 配置路径取 `%USERPROFILE%\.zcode\cli\config.json`（本机等价于现在硬编码的那个值）。
- `router_alive()` 过期阈值 45 秒。
- `doorkeeper-join`、`doorkeeper-leave` 可以跑（§5.3、§5.9）；`sync` 是它和中心说话的入口。

钩子命令里的 python 与 cli 路径，两台机器是同一条规则：读安装目录的 `install.json`。中心的 `HOOK_PY`、`HOOK_CLI` 常量取消——`HOOK_CLI` 原来硬编码主检出的路径，如今主检出也只是源码，钩子指向装好的那份（python 的值与本机现在硬编码的相同）。

### 5.8 对面的守护会话、唤醒与建 agent

机制原样搬到对面，只列跨机器才有的几处：

- **守护会话登记**在对面的 `doorkeepers/<机器>__zcode.json`，由 `doorkeeper-join` 在对面本地写（闸门要靠它当场放行巡检，等不起一个来回），随下一轮对账回到中心。
- **巡检盖章**（`last_patrol`、`wait_started`）同样对面写、回到中心；界面判"失联"时按时钟差修正。
- **唤醒**：中心巡检发现对面 agent"收件箱有信＋空闲"，照旧写 `queue/wake/<名字>.json`，一轮对账推过去；对面的守护会话在挂等或下一分钟巡检时认领（改名进 `archive/wake/`、计数加一，都是对面归属，随同一轮回到中心——中心和它之间没有"请求没了、计数还没到"的空窗，不会重复叫醒），再用会话工具 `SendToSession` 叫醒那台电脑 ZCode 里的会话。
- **建 agent**：在那个部门里点"＋ 添加成员"，表单的项目下拉列的是**那台机器**的项目——对面守护会话每轮巡检照旧 `ListProjects`、`projects-add`、`projects-commit`，把那台电脑的注册表写在自己的 `projects.json` 里，回到中心存成 `machines/<机器>/projects.json`。`ops.request_agent` 的项目校验按部门的机器查对应的注册表。请求推过去，对面闸门从它自己的注册表里查出项目对象注入，`CreateSession` 建在那台电脑的 ZCode 里；新会话在对面上跑 `register --request`，注册请求带着机器名回到中心。之后的欢迎信、能力项、自改名都是现有链路。
- 对面新会话第一回工具调用的自动放行靠 `preagents/<会话ID>.json`，写在对面上、只在对面上读，不同步。
- **欢迎信**（R42）：router 发给 agent 的欢迎信里，命令行的 python 与 cli **按那个 agent 所在的机器取**——本机取安装记录（install.json），对面取机器记录里部署时探到的那一对；记录不在或缺任一字段才退回中心这一对（不然对面那台机器上五条命令一条都不存在）。

### 5.9 删除 harness 的流程

⋯ → 删除 harness → 先确认（列出会一并删掉的 agent、写明"会话归档、记录清掉；对面电脑上的代码和数据留着，钩子配置会卸掉"）→ `POST /api/harness/delete`。

确认那一刻中心做的事（`ops.harness_delete`，持各目录锁，即时）：

1. 记下这个部门每个 agent 的会话 ID；
2. 逐个 agent 走现有的删除面（`delete_agent`，只是不再逐个写"归档会话"请求、不再留注销通知——归档改由下面那段话一次做完）；agent 在对面上时，它的归档、唤醒计数、`outbox/` 进那台机器的待整删名单；
3. 写请求 `kind=harness-delete`：`{machine, harness, token, sessions: […], doorkeeper_sid}`，进 `pending/`。

两条执行期裁定：同一个部门同时只有一条在途的删除请求——已有一条（`pending/` 与 `claimed/` 两处都查）就拒绝再写第二条（400「这个 harness 的删除已经在进行中」），不然第二条会在第一条销账后永远留在原地；守护会话跑 `doorkeeper-leave` 时登记文件被占用没删成（并发的读句柄，clear 给 False），请求留在原地不销账，等下一次贴话或兜底重试——登记还在而请求先销，删除的两条恢复路径会同时失效。

然后对话框给出另一段话，让操作者贴给**那台机器的守护会话**（在它那个会话里粘贴）。守护会话按话做：

1. 对 `sessions` 里每个会话调 `SetSessionArchived`（一个都没有就跳过）；
2. `CronList` 里标题是「link 值守巡检 每分钟」的每一条都 `CronDelete` 删掉——一台机器上同一种 harness 只有一个部门，同名的只会是本部门历代守护会话留下的；
3. 跑 `doorkeeper-leave --machine … --harness … --token …`：令牌对上才注销——删掉自己的守护会话登记、消费这条请求，并写一个 10 分钟的预登记标记（注销后它就不再是登记会话，后面那步的自动放行要靠这个标记）；
4. 对那段话里给出的本会话 ID 调 `SetSessionArchived`。第 3 步报错（请求已被兜底删掉）也照做第 2、4 步。

中心这边看到的收尾，由**界面进程里的一个监视线程**推进（确认删除那一刻起，每 2 秒看一眼；和新建①②的后台线程同款，关掉对话框不影响它）：

- 本机部门：登记消失、请求消失 → 完成，部门从通讯录消失。
- 对面部门：上一条经对账回来 → 监视线程经 ssh 做卸钩子（§5.5），把机器记录改成 `idle`、钩子已装改回否（持锁、只动自己的字段），router 的同步器看到以后自己收线 → 完成。
- 界面进程中途退出：下次 `link ui` 启动时扫一遍 `requests/`，有在途的删 harness 请求就重新起监视线程接着做（卸钩子推迟到界面下次打开，期间对面的钩子多留一会儿，无害）；有停在①②的新建请求就显示"中断了，重试"。还有第三件事：机器记录说钩子还挂着、那台机器却一个值守登记、一个 agent 都没有了（也没有在途的新建）的——上次删除的收尾没做完界面就退了——补卸一次钩子、把记录放回 `idle`。

兜底："守护会话不在了，直接删记录"——`POST /api/harness/delete/force`：中心直接删登记与请求，然后走上面"对面部门"的收尾。代价写明：那几个 ZCode 会话要操作者自己在应用里归档。

**实测结论**（§9 的 S4，2026-12-03 已做）：守护会话删自己的定时任务、归档自己都可行，归档之后那一轮的最后一句回复照常送达；界面在第 4 步之后看到的仍是"登记消失、请求消失"。

### 5.10 界面

- 部门标题栏右侧 ⋯（鼠标不在标题栏上时不显示，和改名铅笔同一规矩）："状态…"、"删除 harness"。
- **状态对话框**：机器（本机＝计算机名；对面＝机器名与 ssh 目标）、守护会话（在线／失联、最近巡检）、成员数、同步（本机显示"—"；对面"正常 · N 秒前"或红字"断开 · 原因"；时钟差超过 5 分钟多一行提示）。对面部门的在线／失联按补了时钟差的巡检时间判（R38：登记是对面写的正本，巡检章盖的是对面的时钟）。
- "＋ 新建部门"换成"＋ 新建 harness"，表单按 §5.3。机器那一项：本机；连过的机器（`idle` 的那些，各带 ssh 目标）；"另一台电脑"（填 ssh 目标、端口、密钥）。
- 新建进度对话框、虚框部门行、横带行、删除对话框、"直接删记录"，都按已定的草图。
- "＋ 添加成员"的项目下拉按部门的机器取。

### 5.11 两段话（模板）

只带受控值：机器名、harness 类型、令牌、那台机器的 python 与 cli 路径、过了 `valid_key` 的会话 ID。表单里的自由文本一个字不进（延续第三期 §5.7）。

新建（贴进那台机器 ZCode 的新会话；首句按字面匹配，钩子据此写预登记标记）：

```
你是 link_anything <机器名> 机器上 <harness> 部门的守护会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。
现在只做下面三步，不做任何别的事。

第 1 步：用 Bash 运行下面这条命令：
"<python>" "<cli>" doorkeeper-join --machine <机器名> --harness <harness> --token <令牌>

第 2 步：调用 CronCreate 新建定时任务，只用下面四个参数，必须原样使用：
（与现行 opening_prompt 的四项相同）

第 3 步：只回复「已就绪」，然后结束本轮。

（"之后的规则"一段与现行 opening_prompt 相同）
```

预登记标记的判定改成：以 `你是 link_anything ` 开头、首个自然句含 `部门的守护会话。`。现行 harness 版的 `部门的值守会话。` 不再有来源，删掉；手工值守版、agent 两版的前缀不动。

删除（贴给那台机器的守护会话；首句故意不同，不触发预登记）：

```
你是 link_anything <机器名> 机器上 <harness> 部门的守护会话，操作者要删除这个 harness。请按下面的步骤收尾，不做任何别的事。

第 1 步：对下面每一个会话各调用一次 SetSessionArchived（archived 填 true）：
- <会话ID>
（一个都没有就跳过这一步。）
第 2 步：调用 CronList，把标题是「link 值守巡检 每分钟」的每一条定时任务都用 CronDelete 删除。
第 3 步：用 Bash 运行下面这条命令（报错也继续做第 4 步）：
"<python>" "<cli>" doorkeeper-leave --machine <机器名> --harness <harness> --token <令牌>
第 4 步：对会话 <守护会话自己的会话ID> 调用 SetSessionArchived（archived 填 true）——这就是你自己的会话。
```

### 5.12 安全与信任

- 中心用的是操作者自己的 ssh 密钥去对面跑命令（部署、装卸钩子、每几秒一次对账）。私钥不出本机；有口令的密钥用不了（§5.4 第 6 条）。
- 部署会改对面 ZCode 的钩子配置（备份留在对面的 `.link-bak`）；装上以后那台电脑 ZCode 里每个会话的每次工具调用都会跑一次 link 的钩子（非 link 会话零输出、零行为变化）。
- autoperm 在对面上同样生效：对面的 link agent 默认完全访问。**给本机 agent 接上一条到对面 agent 的线，等于信任它能在那台电脑上跑任意命令**——"接线即信任"跨机器成立，范围从一台电脑变成接进来的每一台。
- 两段话里的令牌只授权那一个部门的守护会话登记或注销，请求一消费或一取消就作废；那段话只在带令牌的界面上显示。
- 操作者命令在两台机器的会话内照旧一律拒绝；经 ssh 跑时环境里没有 `ZCODE_SESSION_ID`，所以装卸钩子做得动。
- 对面的分身里有全部的 `edges/`、`caps/` 和它自己机器的 agent 记录——与本机 agent 今天在本机能读到的一样，没有新的暴露。
- 收取类函数的目录锁会在数据根下留机制文件（如对面 `inbox/<名>/.lock`）：它们不在同步范围（清单只收 `*.json`），agent 删除后可能留在对面上——零字节、无害。

## 6. 数据形状

**`data/machines/<机器名>.json`**（中心）：

```
{"machine": "OFFICE-PC", "host": "kang@office-pc", "port": null, "key": null,
 "computer": "OFFICE-PC", "python": "C:\\…\\python.exe", "cli": "C:\\…\\link\\cli.py",
 "config": "C:\\Users\\kang\\.zcode\\cli\\config.json", "hooks_installed": true,
 "phase": "ready", "created_at": 0.0, "deployed_at": 0.0, "python_version": "3.12.9",
 "sync": "online", "reason": null, "last_sync": 0.0, "clock_offset": 0.0}
```

**`~/.link_anything/install.json`**（每台机器）：`{"python", "cli", "installed_at"}`。

**`data/machine.json`**（只有对面有）：`{"machine", "installed_at"}`。

**`data/sync/<机器名>.json`**（中心）：`{"listing": {路径: 哈希}, "pending_del": [路径], "pending_purge": [前缀], "last_ok": 时间, "failures": 次数, "offset": 秒, "best_rtt": 秒}`。

**`data/hb/<名字>.json`**（对面）：`{"last_seen", "last_poll"}`。

**`data/doorkeepers/<机器>__<harness>.json`**（对面部门，记录内容与本机的相同）。

**请求记录**：

- `kind=harness`：`{"id", "ts", "kind": "harness", "machine", "harness", "token", "host", "port", "key", "step", "note", "failed"}`——新机器在探到机器名之前 `machine` 是 `null`；`host` 是 ssh 目标（本机为 `null`）；`port` 是 ssh 端口（缺省 `null`＝22）；`key` 是选定私钥的路径（没选过没有这个键）；`step`、`note` 是界面写的当前步与说明；`failed` 记停在哪一步失败了（没有失败时没有这个键，重试与续步会清掉）——失败的请求不删，留在原地给对话框显示原因。ssh 目标、端口、密钥名在写请求处过字符集校验（§5.3），流程线程从记录取值时再过一遍。
- `kind=harness-delete`：`{"id", "ts", "kind": "harness-delete", "machine", "harness", "token", "sessions": […], "doorkeeper_sid"}`。
- 两条请求里的 `token` 都是 32 个字符、字母表同 `token_urlsafe`，但**首字符保证是字母或数字**（R43）——贴话模板里是空格写法 `--token <值>`，值以 `-` 开头会被命令行参数解析当成选项（「expected one argument」），照贴话跑的 `doorkeeper-join`／`doorkeeper-leave` 就会失败。
- `kind=agent` 与 `kind=archive` 多一个 `machine`（缺失按本机）。

**快照**（`GET /api/state`）多出来的：

- `machines`：每台机器 `{machine, host, port, phase, sync, reason, last_sync, clock_offset}`（`port` 是 ssh 端口，缺省 `null`）。
- `departments[]` 每项多 `machine_id`（`'local'` 或机器名）、`sync`（本机 `null`；对面 `{state, reason, last_sync}`）、`projects`（那台机器的注册表标题数组；本机部门就是现有的全局清单）。
- `harness_flows`：在途的两类 harness 请求，每条 `{id, kind, machine, harness, host, steps: [{key, state: "done"|"now"|"todo"|"failed", note}], text}`——`host` 是请求记录里的 ssh 目标（新电脑还在连接时页面拿它显示 `<host> · 连接中`，没有是 `null`）。`steps` 的键：新建是 `key`、`deploy`、`sync`、`paste`、`join`（本机只有后两个）；删除是 `leave`、`uninstall`、`stop`（本机只有第一个）。`text` 是当前该贴的那段话，还不到贴的时候或已经作废是 `null`。
- `pubkeys`：本机 `~/.ssh` 里现有公钥的名字（`*.pub` 去后缀，只有名字、不含密钥内容），新建 harness 表单的密钥下拉用。

**POST**（都沿用现有防线；`ui.POST_ROUTES` 增四条）：

| 路径 | 请求体 | 做什么 |
|---|---|---|
| `/api/harness/create`（改） | `{machine: "local" \| "new", harness, host?, port?, key?, machine_id?}`——`machine_id` 在（非空字符串，连过的机器里选中的那台）时优先于 `machine`，host／port 从机器记录里带；`key` 取 `null`（缺省＝ssh 默认那把）｜本机 `~/.ssh` 里现成公钥的名字（`.pub` 去后缀）｜`'new'`（专用密钥 `~/.ssh/link_ed25519`） | 校验后起 §5.3 的流程，立刻回 `{id}` |
| `/api/harness/delete` | `{machine, harness}` | §5.9 的确认动作，回 `{id}` |
| `/api/harness/delete/force` | `{id}` | 兜底删记录 |
| `/api/harness/cancel` | `{id}` | 取消在途的新建 |
| `/api/harness/retry` | `{id}` | 从停住的那一步重试（再弹一次密码窗口、重做部署） |

## 7. 边界与故障

| 情形 | 行为 |
|---|---|
| ssh 断了 | 消息、注册、唤醒请求各停在两边的硬盘上；机器的同步健康记 `offline`；连上后按清单全量补齐，不丢不重（投递按消息编号幂等、收件箱推送有归档查重） |
| 一轮对账做到一半断 | 对面可能已经应用了推送、中心没收到应答：下一轮中心照清单重推，对面按归档查重跳过并报告"已消费" |
| 中心已消费、对面还留着队列文件 | 待删名单保证下一轮删掉；其间对面再推回来也不收 |
| 对面时钟偏 | 并入时间戳时按估出的时钟差修正；偏差超过 5 分钟界面提示校时。消息编号用的是发送方时钟，界面按文件名排序，跨机器的先后在小偏移下可能有一两秒错位，接受 |
| 对面没装 Python 3.10 以上 | 由中心送官方便携版（§5.5 的 1b）；本机没有包或哈希不对才停，界面给下载地址与放置路径 |
| 对面 ZCode 配置文件不在 | 同上（ssh 登录的账户和跑 ZCode 的账户不是同一个时会出现） |
| 密钥窗口被关、密码输错 | 停在①，"再弹一次"；`NumberOfPasswordPrompts=3` 用完 ssh 自己退出 |
| host key 变了 | 对账一律失败（`StrictHostKeyChecking=yes`），机器的同步健康记 `offline`、原因"host key 对不上"，界面写明；要操作者核对后自己处理 `known_hosts` |
| 界面进程在①②中途退出 | §5.3：停在原状态，"重试"接上 |
| 两台新电脑同时提交新建 | 第二个被拒："已有一台新电脑在连接，等它完成或取消"（机器名未知时没法去重） |
| 删 harness 贴完话之后界面进程没在跑 | 卸钩子推迟到界面下次启动（启动时扫在途请求接着做）；期间对面的钩子多留一会儿，无害 |
| router 不在线 | 新建远端 harness 停在③并写明；已建好的对面部门同步停、消息排队 |
| 删 agent 时 agent 在对面上 | 现有"删除 agent"对远端 agent 同样可用：中心删自己那份，待删名单与整删把对面那份清掉，归档会话的请求经对账交给对面守护会话 |
| 删了又立刻有同名注册从对面回来 | 和第三期 §5.5 一样接受这个窗口（再删一次即净） |
| 对面代码比中心旧 | 只在新建 harness 时重推；正在跑的 harness 不升级。协议带版本号 `v`，对面不认得就回错误，界面提示"对面的 link 版本旧，删掉重新新建" |
| 同步状态文件坏了 | 当空清单处理：下一轮中心全量推、对面全量报，多传一次而已 |
| 对面上有 `inbox/<名>/.lock` 这类锁文件 | 收取类函数的目录锁机制文件，不在同步范围（清单只收 `*.json`）；agent 删除后可能留在对面上——零字节、无害 |

## 8. 非目标与后续

- 不做：zcode 以外的 harness 类型（类型按枚举校验，留位）；非 Windows 的对面；一台电脑上同时有多个 harness 时删其中一个不卸钩子的分支按"该机器上还有别的 harness 就不卸"写，但眼下只有 zcode，走不到；对面代码的在线升级；常驻 ssh 连接（协议已按"一行一条"设计，升级只换传输层）；从界面直接和 agent 说话；第五期的界面重排。
- 删除时不清对面的代码、数据与公钥（用户选的第 2 种）。
- 后续：把节奏常数按实测调优；归档清单改增量（若实测单轮过大）；远端项目（本 ZCode 连着的远端源）另期。

## 9. spike 与观察项（实施第一步收口，全部在真机上，用一次性的临时数据）

- **S1 密钥部署弹窗**：真控制台窗口里密码提问走的是控制台；管理员账户两份公钥文件的追加与 `icacls`；免密测试转通的时延；`/k` 窗口里成功与失败各长什么样。**（2026-12-03～04 已做；弹窗路线没走通，免密改走手工部署后通过）**这台对面机器原来的 22 端口 sshd 是 2016 年的 MSYS2 版（服务名 `OpenSSHd`、装在 `C:\Program Files\OpenSSH`），只认它自己 `/etc/passwd` 里的用户名 `<账户名>`（不带域）、不读 `administrators_authorized_keys`、远端 shell 是 `/bin/sh`——弹窗里输的密码是拿去对一个它不认的用户名校验的。处置：对面另装微软 OpenSSH 10.4（Win32-OpenSSH 发行包，2222 端口，与原 sshd 并存）；公钥手工写进 `C:\ProgramData\ssh\administrators_authorized_keys`（权限 SYSTEM＋Administrators）；免密转通，`<域>\<账户>@<对面IP>`、2222 端口；主机指纹先与对面回执核对一致再写进本机 `known_hosts`。**弹窗机制本身没有在真机上验证**（密码那一步没有再试），留到 S5。
- **S2 一轮对账的耗时**：Windows sshd 上一轮 ssh 往返加对面 python 启动要多久（目标 2 秒以内）；空闲 15 秒一轮时两台机器的 CPU。**（2026-12-04 已做，通过）**同一网段各 5 次取中位数：`echo` 0.63 秒、PowerShell 0.97 秒，远低于 2 秒，节奏常数不动。空闲时的 CPU 没有测。**同步全链的真机冒烟（2026-12-04 晚，通过）**：对面上 `%TEMP%` 下的临时安装＋`machine.json`，中心用临时数据根，真 ssh——中心→对面的 agent／接线／收件箱、对面消费后归档回中心且中心那份按消费判定删掉、对面的消息／注册／心跳回到中心（对面时钟慢 3.9 秒，并入时已修正）、中心赢的删除、新 agent 镜像回对面，全部一致；**一轮对账 1.4–1.9 秒、空闲不动点一轮 1.38 秒、2–3 轮到不动点**，节奏常数不动。
- **S3 对面环境**：`%USERPROFILE%\.zcode\cli\config.json` 在；经 ssh 装钩子后，对面 ZCode 新建的会话里钩子会跑、`ZCODE_SESSION_ID` 在、python 路径带空格也跑得动；cmd 吃引号的绕法对不对。**（2026-12-04 已做；三处设计依实测改了，见下面的记录）**配置文件在；引号：**各段加引号后直接连接、不整体再包一层**（包了就不通）；写文件往返（UTF-8 无 BOM，含中文与两种引号）逐字一致；带空格的路径、带中文和空格的参数都原样到达。「装钩子后对面新会话里钩子会跑」留到 S5。

**S1–S3 实测记录（2026-12-04，对面：Windows 10 ＋ 微软 OpenSSH 10.4，登录账户在管理员组）**

| 通道 | 实测 | 结论 |
|---|---|---|
| 中心 → 对面，命令的标准输出 | PowerShell 4 MB 文本、Python 6 MB 文本逐字一致 | 可用；应答走它 |
| 中心 → 对面，反向隧道（这条 ssh 带 `-R 127.0.0.1:端口:127.0.0.1:端口`，对面用 HTTP 从自己的 `127.0.0.1` 取） | 1 MB 文件 0.8 秒，哈希一致 | 可用；送文件走它 |
| 中心 → 对面，命令的标准输入 | 32／64 KB 两次通；128 KB 卡死；256 KB 与 1 MB 只到 108,544 字节就被当作结束；48 KB 连送第 9 块卡死，之后新会话拿不到标准输入 | **不可用**（卡死后殃及后续会话） |
| scp／sftp | 认证通过后请求子系统即被断开，事件日志无原因；`sftp-server.exe` 手动能跑，`Subsystem` 改绝对路径后依旧 | **不可用**（这个预览版的毛病） |

其它事实：

- 对面上**没有任何 Python**（PATH、注册表、各盘浅层搜索都没有）。处置：官方便携版 3.12.10（embeddable 包，核对了 python.org 的校验值）由操作者用别的渠道拷进去，解到 `%USERPROFILE%\.link_anything\python\`。由此立了 §5.5 的 1b（没有 Python 就送便携版）。
- 微软 sshd 会话的 PATH **只有机器级 PATH**，不含登录用户的 PATH——探测脚本要查便携版位置与注册表（§5.5 第 1 步已改）。
- `powershell -EncodedCommand` 会把「正在准备首次使用模块」的进度记录以 CLIXML 写到 stderr：脚本第一行设 `$ProgressPreference = 'SilentlyContinue'`，取错误原因时跳过 CLIXML。
- PowerShell 5.1 给原生命令传参时不转义参数内层的双引号：传给 python 的 `-c` 代码里只能用单引号（`print('%d.%d' % …)`），否则引号被吃掉、代码语法错误，解释器被误判成「无效」。探测脚本第一版在真机上就是这样漏掉了明明能跑的便携版 Python。
- **对面配着系统代理**（`http://…:3128`，例外名单没有 `127.*`）。Windows 上的 Python 会读系统代理，连 `http://127.0.0.1:…` 的请求也会发给代理、然后被断开。对面 Python 发的 HTTP 请求一律用 `urllib.request.build_opener(urllib.request.ProxyHandler({}))` 禁代理（取文件、同步的 `sync --url` 都是）。
- **两台机器上的安全软件会拦已知的脚本下载手法**：PowerShell 的 .NET 下载（`Net.WebClient`／`Invoke-WebRequest`）在对面上被直接掐掉（连 try／catch 都接不住，进程以「拒绝访问」结束）；`certutil -urlcache` 在中心这边启动带它的 ssh 进程时就被拒。所以对面取文件只有两条路：**有 Python 用 Python（禁代理），没有 Python 用 `curl.exe`**（Windows 10 1803 起自带）＋ PowerShell 的 `Get-FileHash` 算哈希。
- PowerShell 5.1 的两个坑：`Split-Path -Parent -LiteralPath` 是冲突的参数组合；`Expand-Archive` 报的是非终止性错误，`try／catch` 接不住、会假报成功——try 块里要设 `$ErrorActionPreference = 'Stop'`。
- 对面上 cmd／PowerShell 的报错按系统代码页（GBK）编码：解码先按 UTF-8 严格解、解不出再按本机 ANSI 代码页解，界面上的失败原因才读得懂。
- 对面输出默认按系统代码页（GBK）编码：脚本里设 `[Console]::OutputEncoding` 为 UTF-8、调 python 前设 `PYTHONIOENCODING`；同步应答用 `ensure_ascii`。
- 本机自带的 `ssh-keyscan`（9.5p2）扫不了 10.4 的服务端；取主机指纹改用 `ssh -o UserKnownHostsFile=<临时文件> -o StrictHostKeyChecking=accept-new`，核对后再写进 `known_hosts`。
- 微软 sshd 给管理员账户的是完整的管理员令牌（会话里 `IsInRole(Administrators)` 为真），经 ssh 改该用户自己的 ZCode 配置没有权限问题。
- 过程记录：有一个脚本把「sshd 配置里的主目录」当成了专用目录去改权限，而它是**指向真实用户目录的目录联接**，结果改了操作者真实主目录与 `.ssh` 的权限、弄断了操作者的 scp；已恢复原状。教训：在对面上做任何修改之前先只读勘察（路径是不是联接、目录内容、权限现状）并备份权限，勘察与修改不写在同一个脚本里。
- 依实测改的设计：§5.5 的引号包法、探测顺序、新增 1b、拷代码改走反向隧道；§5.6 协议改「请求经隧道取、应答走标准输出」。
- **S4 守护会话自删（2026-12-03 已做，通过）**：一次性会话建定时任务后照删除那段话的步骤做——`CronDelete` 删自己的任务回 `{"deleted": true, …}`；对自己调 `SetSessionArchived` 回 `{"status": "applied"}`，会话随后是已归档，那一轮的最后一句回复照常送达。`CronList` 列的是这个 ZCode 里全部定时任务（含别的会话的），条目没有所属会话，只能按标题找。
- **S5 全链路**：新建远端 harness → 贴话就位 → 添加成员（带那台机器的项目）→ 两边 agent 双向接线互发 → 对面的空闲 agent 被叫醒并回信 → 提问 → 删 harness → 重新新建。
- **S5 预验（2026-12-04 晚，通过；本机迁移之前做的）**：①**经 ssh 跑 `hooks on`／`hooks off`**——对面上用生产形状的命令行（`"<python>" "<cli>" hooks on`），把那条命令的 `USERPROFILE` 指到 `%TEMP%` 下的临时用户目录，于是安装记录与 ZCode 配置都落在临时目录里（真实的两样前后未动，比对过修改时间）。装上恰好 3 条（命令＝便携版 python、参数＝`cli.py hook <事件>`）、用户自己的钩子与别的键原样在、`enabled` 为真、备份 `.link-bak` 在配置旁边、重复执行幂等；卸载只摘 link 自己的；换了安装位置后再装是在原组里原地换成新路径，不重复追加；没有安装记录时报「没有安装记录：先运行 install」、退出 1。②**删除链路**：对面临时安装上，中心确认删除 → 请求与贴话推到对面 → 对面跑 `doorkeeper-leave`（错令牌被拒且什么都不写；对令牌注销登记并销账）→ 登记与请求的消失同步回中心 → 监视线程收尾、机器记录回到 `idle`；对面上那个 agent 的身份、归档、登记文件全删（只留一个零字节的 `inbox/<名>/.lock`，无害）。③**新建链路的「贴话 → 对面 `doorkeeper-join` → 中心销账＋登记回来」**同理在对面临时安装上通过。这三条里对面的命令都是经 ssh 真跑的，只有「卸钩子」那一步在删除链路的冒烟里用的是假件（真的会去改对面的 ZCode 配置，由①单独验过）。**仍未在真机上验证的**：真实 ZCode 配置上的那一次 `hooks on`、真实 ZCode 会话里跑 `doorkeeper-join`／`doorkeeper-leave`、密钥部署弹窗——都在本机迁移后的全链路里做。
- 观察：对面 sshd 日志的噪声；单轮请求与应答的字节数（归档多了以后）；安静后的第一条消息实际花几秒。
- **S3 补一条**：本机迁移之后，从装好的那份起的 router 与界面读到迁移过来的全部数据；迁移之后新建的会话，钩子调用的是装好的那份（应用日志里 `hook.run` 的来源路径）。

**D1（已定，用户 2026-12-03 选甲）**：本机迁移之后，按旧钩子路径创建的现有会话（main、timer、现在的守护会话）会继续调仓库里的 cli.py，而数据已经搬走。处置＝用这次的"删除 harness 再新建"重建本机 zcode，步骤见 §5.5 的迁移第 5–9 步。被否的乙：在仓库路径上留转发垫片让旧钩子转去执行装好的那份——仓库路径从此是生产的一部分，和"仓库只是源码"相抵触。

## 10. 验收

能自动做的都由实现会话自动做，只把"界面里点、在 ZCode 里贴话、输密码"留给操作者。

**自动化（计划逐任务 TDD）**

1. 归属表：按表逐行的推送方向、消费规则；中心赢的删除（队列消费、清零、删 agent、重发改名）；推送到的收件箱文件在归档里已有则不重投并报消费。
2. 同步器：两个数据根经一个假的 ssh（直接调对面的应答函数）对账到不动点——对面的信到了中心的收件箱、中心的信到了对面的收件箱、对面的归档回到中心、心跳并进记录、时钟差修正、断一轮后下一轮补齐、路径校验拒收。
3. 部门键：本机 `zcode.json` 不迁也能认；`OFFICE-PC__zcode` 的认领按部门过滤；请求带机器。
4. `machine.json` 的五处差异；没有它时全部现有测试逐字不变。
5. 流程：`ops.request_harness` 的新校验、`harness_delete` 的删除面与请求、`doorkeeper-join`／`leave`（令牌、标记、消费）、`hooks on` 在对面上写对路径。
6. 界面：快照的新字段、四条新 POST、页面的 ⋯ 菜单、表单、进度对话框、横带行、删除对话框；`tests/test_ui.py` 里钉页面结构的那几条跟着更新。
7. 端到端：远端 agent 发一条 → 中心路由 → 本地 agent 的收件箱；反向同理；唤醒请求过去、认领与计数回来；删 harness 的请求与兜底。

**真机（§9 的五个 spike 加全链路，数据为证）**

8. 界面提交新建另一台电脑的 harness：弹窗、输一次密码、免密通、部署完、同步通、那段话出现，每一步的界面状态与时间记下来。
9. 贴话后那一行自己变在线；对面 ZCode 里守护会话的定时任务在跑。
10. 对面建出的 agent 注册带机器名、能和本机 agent 互发、空闲后能被叫醒。
11. 删 harness：贴话后对面会话归档、钩子卸掉、同步停、部门消失；本机 harness 删了能重新新建。
12. 拔网线再插：断开期间的 message 不丢不重。
13. 本机迁移后：从装好的那份起的 router 与界面读到迁移过来的全部数据（agent、边、`workbuddy` 部门的两个服务身份、归档，数目与迁移前一致）；迁移之后新建的会话，钩子调用的是装好的那份；旧的三个会话（main、timer、旧守护会话）都已归档，新的守护会话在巡检。

**验收记录（2026-12-07，第 8–10、13 条与终验收全部通过，数据为证）**

- 第 13 条（本机迁移）：仓库 `data/` 一次性复制到 `~/.link_anything/data/`（逐字节一致）后，`install`（Python 3.12.9）装出 `~/.link_anything/link/` 与主检出逐字节一致、ZCode 钩子只换 cli 路径（备份 `.link-bak`＝安装前原文）；生产形态固定为**界面由用户自己的终端拉起、router 由页面按钮拉起（父进程＝界面进程）**；旧三个会话归档、新守护会话登记并巡检。验收通过后仓库 `data/` 删除（本条第 13 项的既定动作）。
- 第 8–10 条（对面全链路）：用户在界面提交 `<域>\<账户>@<对面IP>:2222`＋密钥「自动」（选中 id_ed25519，已在对面授权名单，免密直接过、输密码弹窗未出现）→ 机器 **<计算机名> ready**（真实装到对面 `~/.link_anything`、真实 ZCode 配置上的 hooks on、对面便携 Python 复用未重发）；用户在对面的 ZCode 里贴话 → 对面值守登记并自建巡检定时任务；对面建 agent **main2**、与本机 timer 双向接线；同步 online（时钟差 0.87 秒）。
- 真机验收抓到并修掉两个缺陷（预演与单测都没抓到的原因记在 R44/R45）：**R45** 同步 ssh 弹控制台窗口（54fc745，CREATE_NO_WINDOW；用户确认修复后不再弹）、**R44** 跨机清单恒空（78870ef，判据改双向边＋caps 文件在）。两笔各自 TDD、全量 1057 passed＋315 subtests；ask.py／remote.py 已换进两台机器装好的那份（对面经反向隧道 fetch_file 推送、SHA-256 核对）。
- **终验收（用户按「拆线→修复→重接→实测」执行）**：拆掉 main2↔timer（同步删掉对面的边）→ 界面重接 → main2 发起跨机提问——中心 asks/ 记录 `1796633844033`：from=main2、cap=报时、to=timer、**answered=true**，提问 16:57:24、回答 16:57:52——**28.8 秒跨机问链全通**（对面发起 → 同步回中心 → 路由 → 唤醒 timer → 作答 → 同步回对面 → main2 收信归档，对面镜像里有同名 answer 文件）。
- 第 12 条未专门拔线实测：断一轮补齐有自动化第 2 条的单测钉；router 多次重启后同步状态都从盘上恢复继续（当天实际发生）；留作已知。

## 11. 裁定清单（我的决定，可推翻）

1. 同步器住在 router 进程里；一次性动作归界面进程。
2. 机器名取对面计算机名规范化；中心自己记作 `local`；部门 ID＝守护会话登记的文件名，本机那份零迁移。
3. 机器只做内部记录；"连过的机器"＝状态 `idle` 的那些。
4. 新建 harness 不再由守护会话代建（`kind=harness` 的认领分支与注入段删除），一律贴话。
5. 新建时总是重推代码；不做在线升级。
6. 一台机器上自己的 agent 记录才镜像过去，`edges/`、`caps/` 全镜像。
7. 节奏：3 秒／15 秒，中心侧有变化 0.5 秒内起一轮；对面 `router_alive` 按 45 秒；一轮超时 20 秒；失败退避到 60 秒封顶。S2 实测后可调。
8. 时钟差取往返最短的样本，超过 5 分钟提示。
9. "新建一把"密钥统一叫 `link_ed25519`，已存在就复用。
10. ssh 用系统自带的那个；同步一律 `BatchMode=yes` 加 `StrictHostKeyChecking=yes`。
11. 删 harness 时 agent 的身份在确认那一刻就删（和现在删 agent 一样即时、不可撤回），会话归档交给那段话；确认对话框必须把这一点写明白。
12. `doorkeeper-leave` 自己写预登记标记，不靠删除那段话的首句去撞开场白的判定。
13. `workbuddy` 部门不在这套流程里：它没有守护会话，⋯ 菜单里不给"删除 harness"（类型不是 zcode）。
14. `.superpowers/` 由仓库的 `.git/info/exclude` 本地忽略（不在 `.gitignore` 里），本轮的界面草图在 `.superpowers/brainstorm/` 下，不会入库；这份设计文档本身尚未提交。
15. 建与删 harness 的请求记录是界面的流程记录，界面可原地改写（持锁、原子替换）；其它请求照旧。新机器同一时刻只允许一个在途。
16. 机器记录分两个状态字段：`phase` 界面写、`sync` router 写；每次写持 `machines/` 锁、只动自己的字段。
17. 删除的收尾由界面进程的监视线程推进，界面启动时接着做在途的。
18. `asks/` 只推给提问方所在的机器——评审指出，全量推等于把全网的提问原文送到每台电脑，和 §5.12"没有新的暴露"对不上。
19. （用户 2026-12-03 定）代码装在 `~/.link_anything`，两台机器一样；本机也从仓库拷一份装过去，仓库只是源码。
20. 数据根跟着代码走（现有规则不改）：本机的生产数据从仓库的 `data/` 一次性迁到 `~/.link_anything/data/`（§5.5）。
21. 新命令 `install`＝拷代码、写 `install.json`、`hooks on` 指向装好的那份；本机手跑，对面经 ssh 由界面进程做，对面拿到的永远是中心正在跑的那份代码。`HOOK_PY`、`HOOK_CLI` 常量取消，改读 `install.json`。
22. 现有会话在迁移后怎么处置：用户选甲——用"删 harness 再新建"重建本机 zcode（§5.5 的迁移步骤）；不留转发垫片。
