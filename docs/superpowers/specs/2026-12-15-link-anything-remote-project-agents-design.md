# link_anything 设计：ssh 项目源里的成员（把 171 docker 容器接成 link 的一台机器）

> 状态：待批准（2026-12-15）。前置文档：`2026-12-01-link-anything-ui-4-design.md`（第四期，
> 远端项目当时「另期」）、`2026-12-02-link-anything-remote-machine-harness-design.md`（跨机
> harness 与对账式同步）、`2026-12-10-link-anything-file-transfer-design.md`（跨机带文件）。

## 1. 意图与为什么

用户要的是：**在 link 界面里给 drive2gauss／nurec／reality_view 添加成员，和给 changan
添加一样。**这三个项目是本机 ZCode 经 ssh 接入的项目（任务列表里带云朵图标的那几栏），
不是另一台电脑上的 ZCode（用户 2026-12-14 明确更正过口径）。

用户说清的用途（2026-12-14）：**有些 ssh 开发机不能上网；需要上网时，那边的成员要能连到
本机会话，由本机会话完成联网的事。**当时的例子：「下载 Drive2Gauss_ 开源模型权重」正在给
drive2gauss 工程下载数据。这是跨机问答带文件回传的场景（link 现有链路，单文件 ≤ 1 GB）。

用户 2026-12-15 指定：**「两边统一」（把本机定时值守也换成后台挂等＋看门狗）列为 TODO，
本工程完成后提醒用户**——不在本期范围。

## 2. 目标、非目标、反目标

**目标（v1）**

1. 界面能「接入 ssh 项目源」：填机器名与 ssh 目标，install 流程把 link 装进那台机器、
   装好 ZCode 钩子，并给出开场白；用户在那台机器的任一项目里开一个新会话、贴上开场白，
   通讯录里就多一个部门（默认名＝机器名）。
2. 那个部门的「项目」下拉列出那台机器自己 ListProjects 看到的项目（drive2gauss／nurec／
   model_edit／reality_view）；「添加成员」能选项目、建出成员。
3. 成员在容器里的项目中运行：能注册、收发消息、被叫醒、提问与回答、带文件（≤ 1 GB，
   沿用现有专线）；跨机问本机会话（代为联网）走现有 ask／answer。
4. 值守住在容器里，不靠定时任务触发（容器没有 CronCreate 工具）：后台挂等命令退出即唤醒。
5. 值守失联可见（沿用 `patrol_stale` 的 600 秒阈值）；删除 harness 有 source 版收尾贴话。

**非目标（v1）**

- 另外两个 ssh 来源：171 开发机本体（`e0aae056…`，项目「171开发机」）、23 号开发机
  （`6b5f9d8f…`，项目「23号开发机」）——机制相同，可后续按同一套接入。
- 超过 1 GB 的模型权重文件的传输通道（现有单文件上限 1 GB 不动；大文件怎么送另议）。
- 本机定时值守的改造（**TODO：两边统一**，见 §8）。
- 容器重建后的自动重装／自愈；界面「一键重挂值守」。
- ssh 免密的交互式公钥部署（Windows 那台的弹窗流程是 PowerShell／cmd 专用；source 对端
  要求操作者先在自己终端确认 ssh 别名／密钥可免密登录）。

**反目标**

- 不要走已被实测堵死的路：本机会话去 CreateSession／SendToSession／ReadSession 那边会话
  （`Target is outside the trusted scope`）；容器里用 `zcode -p`／`--resume` 命令行
  （没有 provider 配置，立刻退出）；容器里设 CronCreate（运行时不下发这组工具）。
- 不把项目标题或任何表单值放进注入值守的文本（延续 ui-3 §5.7 / ui-4 §5.9 的纪律）。
- 不改容器里 ZCode 的服务进程、不杀用户的会话、不动用户已有会话的钩子（钩子只在会话创建
  时加载，装上的钩子只作用于装完之后新建的会话）。

## 3. 现状（2026-12-14／15 勘察与探路实测的事实）

### 3.1 项目与来源（本机 `~/.zcode/v2/setting.json` 的 sourceServers）

| 来源 id | 是什么 | 本机 ssh 别名（`~/.ssh/config`） | 项目 |
|---|---|---|---|
| `60ac9568-9a4f-478f-859e-70617e5eb9b0`（本期目标） | 171 开发机上的 docker 容器，hostname `6cc3b9a62a0b`，root | `triton-docker`＝127.0.0.1:2223 → dev171 → 容器 sshd | drive2gauss `d1a181d7…`、nurec `e1d424c0…`、model_edit `8d76a65d…`（`/workspace/model_edit` 不存在，陈旧条目）、reality_view `ff34fb44…` |
| `e0aae056…` | 171 开发机本体，yifei.kang | `dev171`，隧道口 127.0.0.1:2222 | 171开发机 |
| `6b5f9d8f…` | 23 号开发机，root | `dev23`，隧道口 127.0.0.1:2224 | 23号开发机 |

三个 127.0.0.1 隧道口由别的工具（changan_chennel）维持，不保证常在。容器外网半通：baidu、
pypi 通，huggingface.co、github.com 直连不通；容器根分区 99% 已用（剩约 39G）。

### 3.2 容器里有什么

- Ubuntu 24.04、`/usr/bin/python3`＝3.10.18；**没有** `~/.link_anything`；`/usr/bin/link`
  是 coreutils 的 link（不是 link_anything——文档里写 `link …` 会被当成 coreutils，命令
  一律写全 `python3 cli.py …`）。
- ZCode 运行时在 `/root/.zcode`（cli／server／v2；server 4.2.0 linux-x64；`cli/config.json`
  原本只有 `plugins`）。`server/run/control.sock`＋`ingress-token` 是内部接口，无文档、
  不依赖。

### 3.3 权限范围：本机会话够不着那边的会话（已定论，不是瞬时）

- 本机会话 `CreateSession` 传远端 project → `Target is outside the trusted scope`（直接重试
  两次仍拒；主检出另开的一次性会话里 `ReadSession` 远端会话同样被拒）。
- `ListSessions` 能列出远端源会话，但 `availableActions` 为空。
- 结论：**对方会话的创建、唤醒、归档只能在容器里的会话做**；本机值守因此不能替那边
  建会话、叫醒。

### 3.4 容器里会话能做什么（实测）

- 工具：有 CreateSession／SendToSession／ListProjects／ListSessions／OpenSession／
  ReadSession／WaitSessions／SetSessionArchived 等；**没有 CronCreate 那一组定时任务工具**。
- 容器里 `ListProjects` **只列它自己的 4 个项目**，但 `sourceServerId` 与本机看到的一样是
  `remote:server:60ac9568-9a4f-478f-859e-70617e5eb9b0`（searchScope 只有它自己的 host 范围）。
- 同源会话之间全套可用：CreateSession（`firstInput accepted`、立即开跑）、SendToSession
  （`accepted`、`delivery queued`，对方 UserPromptSubmit 被触发）、WaitSessions、
  SetSessionArchived。会话的 Bash 环境里有 `ZCODE_SESSION_ID`。
- 容器里 `zcode -p "…" --cwd /workspace/nurec` **立刻退出、不建会话**：日志一行
  「无法定位 CLI ZCode Built-in Provider Config」——模型配置是桌面端连上时经协议喂给
  服务进程的（bundle 里有 `provider/updateAccountConfig`「进程级 Account Provider
  Config」），shell 新起的进程拿不到。**headless 命令行这条路不成立。**

### 3.5 钩子（实测）

- 配置在 `~/.zcode/cli/config.json`，与官方 zcode-guide 的形状一致（顶层 `hooks`，
  `type: process` 的 `command`＋`args`＋`timeoutMs`；事件 SessionStart／UserPromptSubmit／
  PreToolUse／PostToolUse 等七个；stdout 是严格 schema 的 JSON）。
- **对新会话生效**：补丁后新建的 nurec 会话记到了四个事件；探路钩子的
  `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}`
  被采信（带 `/tmp/link-spike/` 的 Bash 没等批准就跑）。PreToolUse 对每个工具调用都会触发。
  载荷里 `sessionId`＋`session_id` 都有、`toolName`＋`tool_name`、`toolInput`＋`tool_input`、
  `prompt`（UserPromptSubmit）、`mode`／`permission_mode`、`cwd`、`turnId` 等。
- **旧会话不重载**：补丁前建的会话之后又跑了 76 次工具调用，钩子一次没响（与「钩子只在
  会话创建时加载」一致）。

### 3.6 触发（实测）

- `run_in_background` 起的 Bash 进程退出时，**空闲会话会被重新唤起**：两轮实测——一轮等
  30 分钟超时退出、一轮放触发文件后 3 秒退出，会话都在几秒内被唤起并继续干活；空闲 30
  分钟也没有被「10 分钟卸载」挡住。
- **但后台任务退出唤起时不触发 UserPromptSubmit 钩子**（两轮钩子日志都没有那条）——
  值守待办得由那个后台命令自己打到 stdout，随任务结果进会话，不能只靠现在的闸门注入。

### 3.7 Linux ＋ Python 3.10.18 测试基线（2026-12-14 在容器里实跑，main@1b41580）

`python3 -m unittest discover -s tests -t .`：编译全过；`Ran 1084 tests in 113.8s`，
failures=8、errors=5、skipped=40。13 个不过的分四类：

1. Windows 专用（7 个）：`test_remote` 4 个 ERROR（`subprocess.CREATE_NO_WINDOW`／
   `CREATE_NEW_CONSOLE`）、`test_decode_remote_falls_back_to_ansi_codepage`（GBK）、
   `test_start_cmd_is_the_six_line_launcher`（start.cmd）、`test_tray` 的
   `test_console_python_is_the_python_next_to_the_interpreter`（'python3' != 'python.exe'）。
2. 测试脚手架问题（1 个）：`tests/test_ops.py::_pid_alive` 在 Linux 不认僵尸进程（router
   停掉后子进程未回收，`os.kill(pid, 0)` 仍成功）——改测试助手认 `/proc/<pid>/stat` 的
   Z 状态。
3. 待查同因（3 个）：`test_wrong_shaped_wake_state_and_heartbeat_are_reported_not_fatal`
   （`test_ui` 三个类）——Windows 上快照后数据根多出 `wakestate` 目录、Linux 没有；实施时
   查是哪条路径经 `locked(wake_state_dir)` 建了目录，统一行为并同步改测试。
4. 夹具假设（2 个）：`test_rename_department_through_http` 期望顺序 `['BOX2', <本机名>]`，
   容器 hostname `6cc3b9a62a0b` 以数字开头、ASCII 排在前面——夹具改成不依赖本机名排序。

另：网络传输两项已实测——**反向隧道 `-R` 过容器 sshd 可用**（rc=0，中心 FileServer 收到
对面连接）；**容器 sshd 的标准输入可用于喂文件**（tar／cat 流实测通）。Windows 那台
sshd 的标准输入不可用（原设计转反向隧道的理由），所以 Windows 路径保留原样。

### 3.8 代码现状里本设计要动/要用的点

- 注册表：`store.projects_add` 跳过 `source_server_id != 'local'`（返回「已跳过远端项目 X」）；
  `_check_project_entry` 写侧要求恰为 `'local'`；`project_by_title` 读侧同样要求 `'local'`。
  读法按机器：本机读根目录 `projects.json`，别的机器读 `machines/<机器>/projects.json`
  （`_registry_path`：`machine == 机器自己的 token` 时也读根目录——容器里读的就是它自己的根
  目录那份）。
- 机器记录 `machines/<名>.json`：`MACHINE_FIELDS`（界面进程写）＋`SYNC_FIELDS`（router 写），
  经 `machines.update_machine／update_sync` 字段白名单互不越界。
- 接入流程 `flows.run_create`：Windows 专用（`remote.test_login／probe／install_remote` 里
  探测与安装全是 PowerShell）。贴话 `flows.opening_text → wake.opening_prompt_harness`
  （第 2 步是 `CronCreate` 每分钟巡检）。
- 同步：`sync.SshTransport`＝每轮起 `FileServer`＋`ssh -R` 反向隧道＋对面
  `cli.py sync --machine M --url URL` 取请求、stdout 一行 JSON 应答；`serve_remote` 协议
  （`build_request`／`_apply_response`）；命令拼装用 `remote.quote_cmd`（**cmd 引用规则**
  ——POSIX 对端不能直接用）。专线（blobs）同样是 `--url`＋`blob-fetch`／`blob-send`。
- 值守：`doorkeeper-join --machine M --harness zcode --token T`（在 `machine.json` 的
  machine 与 `--machine` 一致的那台机器上才生效，部门 ID `<机器>__zcode`，两边同名）；
  `wake.gate`＝巡检提示的 UserPromptSubmit 钩子：认领名单（`claim`）与待办
  （`claim_requests`）、盖 `last_patrol`、判 `should_sync_projects`、拼
  `projects_sync_block`／`render_jobs`／`render_wake`／`render_wait`，空则 `Blocked`（exit 2）；
  `wake.wait`（`wake-wait --timeout 540`）＝轮内挂等名单；`patrol_stale` 600 秒判失联。
- 安装记录：`~/.link_anything/install.json`（`python`、`cli`）；`cli.hook_cmd()` 从安装记录
  取路径拼钩子条目；`cli.hooks_on(config_path)` 写 `CONFIG_PATH`＝`USERPROFILE or Path.home()`
  下的 `.zcode/cli/config.json`。
- `machine.json`（对面）：`store.machine_token()` 读 `machine` 字段（对面身份、dept ID、
  `register --request` 的 machine 都取它）。

## 4. 方案选择（已定与否掉的）

**选定：把 171 docker 当 link 的一台「机器」，值守住在容器里，触发用后台挂等命令。**
用户 2026-12-14 认可这一骨架（「重新制定你的计划」后的方案），范围先只做 171 docker；
2026-12-15 认可后台挂等的可行性分析（本机不动，容器用挂等 + 自愈）。

否掉的：

1. **本机值守／本机会话直接驱动那边会话**——建／读／发全被 trusted scope 拒（§3.3）。
2. **容器里用 `zcode -p`／`--resume` 当值守触发**——没有 provider 配置，起不来（§3.4）。
3. **容器里用前台循环挂等（一轮里反复跑 540 秒 `wake-wait`）**——每轮空等一次模型往返、
   会话永远显示在忙。
4. **不加机器边界、把成员记到本机部门名下**——成员的 Bash 在容器里，`register`／钩子够不着
   本机数据根，路由也送不进去。
5. **本机定时值守换后台挂等**——本机倾向不动（2026-12-15 分析）：应用退出会带走会话里
   拉起的后台进程（重启后没人重挂），且「每轮记得重挂」依赖模型记性；定时值守的外层循环
   在系统里（每分钟钩子拦截、零成本），重启存活。**两边统一列 TODO（§8）。**

## 5. 设计

### 5.1 机器类型 `kind='source'`

- 机器记录新增字段 `kind`（进 `MACHINE_FIELDS`）：`'source'`＝本 ZCode 的 ssh 项目源
  （ZCode 已在那台机器上、由本 ZCode 的桌面端驱动）；缺字段／其它值＝现有类型（给对面
  装 ZCode harness 的 Windows 机器）。
- **机器名由表单填**（例如 `171docker`），因为容器 hostname `6cc3b9a62a0b` 是容器 ID、重建
  就变；校验沿用 `machines.slug_problem`（非空、不是 local／link／new、不含 `__`、不与
  本机名撞、不与已有记录同名）。v1 **不提供**对已有同名记录的 source 重装（同名记录已存在
  就拒）。
- 容器里的 `data/machine.json` 写 `{"machine": "<机器名>", "kind": "source", "installed_at":
  <ts>}`；`Store` 加一个宽松读 `machine_kind()`（同 `machine_token()` 的读法，缺省 `''`）。
- 不改 `store.machine_token()` 语义；部门键仍是 `(机器名, 'zcode')`，部门 ID
  `<机器名>__zcode`（容器里 `doorkeeper-join` 算出的与中心同名）。

### 5.2 项目注册表：放开远端源条目

- 新增一个共用的格式校验：`source_server_id` 允许 `local` 或
  `remote:server:<8-4-4-4-12 小写十六进制 UUID>`（严格锚定正则，供写侧与读侧共用，也用来
  保注入安全——这个值会进值守注入）。
- `store.projects_add`：本数据根 `machine_kind() == 'source'` 时，上句格式的
  `remote:server:<uuid>` 条目照收（写进暂存）；否则仍只收 `local`，其它照旧返回
  「已跳过远端项目 X」。容器里 ListProjects 只列它自己来源的项目（§3.4），所以不需要
  再分辨「哪个远端源是自己的」。
- `_check_project_entry`（commit 换正本前）：`source_server_id` 只要过上面格式校验即可
  （不再要求恰为 `local`；容器里 kind 是 source 才会写进这种条目，写侧格式校验是第二道）。
- `project_by_title`（读侧）：同样换成格式校验（不再要求 `'local'`）。
- 运行时效果：容器值守 `ListProjects → projects-add ×4 → projects-commit` 写容器根目录
  `projects.json`；同步把 `projects.json` 收到中心 `machines/<机器>/projects.json`
  （`sync.center_path` 已有）；界面该部门下拉＝`store.projects(机器)` 的标题（已有）；
  `ops.request_agent` ⑥ 校验标题（已有，按部门机器读）；值守注入
  `{"kind": "app", "projectId": "<uuid>", "sourceServerId": "remote:server:<uuid>"}`
  （`wake._job_blocks` 已有，值来自注册表受控字面量）。
- 不额外过滤陈旧条目（`model_edit` 目录已不存在但 ZCode 还列着——照收，等 ZCode 那边清掉；
  用户在界面看到它并不受影响，选了也只会建出一个空项目会话；写进观察项）。

### 5.3 接入流程（「新建 harness」表单里的第二种机器类型）

- **界面**（`static/forms.js` 的 `openHarnessForm`）：加一个「机器类型」选择：
  `另一台电脑（装 ZCode）`（现有行为，缺省）／`本 ZCode 的 ssh 项目源`。选后者时：隐藏
  机器下拉，显示 机器名（必填，例如 171docker）、ssh 目标（必填，可写 `~/.ssh/config`
  别名如 triton-docker，或 用户@主机）、端口（可空）、密钥（可空；语义同现有表单）。
  提交 body：`{harness: 'zcode', machine: <机器名>, machine_kind: 'source', host, port?,
  key?}`。
- **写请求** `ops.request_harness(store, machine, harness, host=None, port=None, key=None,
  machine_kind=None)`：`machine_kind` 只许 `None` 或 `'source'`（`'source'` 时 harness 只许
  zcode）；`'source'` 时 `machine` 就是机器名：须过 `machine_slug` 非空与 `slug_problem`
  无问题、且 `machines.get_machine(store, slug)` 为 None（已有同名记录拒「已有同名机器」）、
  `harness_taken` 不中；`host` 必填并过 `_ssh_target_problem`。请求记录：`machine`＝规范化
  后的机器名、`machine_kind='source'`、`host/port/key`、`step='key'`（不另设 name 字段）。
- **流程**（`flows.run_create` 按 `machine_kind == 'source'` 分支，步骤名沿用
  `key`→`deploy`→`sync`→`paste`，界面进度对话框不改）：①校验 ssh 三样、未给密钥按现有
  规则挑 `~/.ssh` 里现成的（id_ed25519 优先）；②`test_login` 不通 → `fail('key',
  'ssh 连接不通：请先在本机终端确认能免密 ssh 到该目标')`（不弹公钥窗口）；③**POSIX
  探环境**（新 `remote.posix_probe`）：一条 ssh 命令打印 `LINK_PROBE` 行——`os`（uname
  -s，须 Linux）、`user`、`home`、`python`（`command -v python3`）、`pyver`（须 ≥3.10）、
  `config`（`$HOME/.zcode/cli/config.json` 须存在）、`server`（`$HOME/.zcode/server`
  须存在）；缺一项就按中文原因 `fail`；④落机器记录：`machines.new_machine_record(store,
  name, host, port, key)` 后 `update_machine(..., kind='source', computer=<uname 主机名>,
  python, cli=<home>/.link_anything/link/cli.py, config, python_version, phase='deploying')`；
  ⑤**POSIX 安装**（新 `remote.install_remote_posix`）：`mkdir -p <home>/.link_anything` →
  tar 流经 ssh 标准输入送 `link/`（排除 `__pycache__`、`*.pyc`，只含 `link/` 下文件）→
  写 `<home>/.link_anything/install.json`（`python`、`cli`、`installed_at`）与
  `data/machine.json`（`machine`、`kind='source'`、`installed_at`）→ 跑
  `"<py>" "<cli>" hooks on` → 更新记录 `hooks_installed=True, deployed_at`，跑
  `"<py>" "<cli>" sync-probe` 核对 `LINK_SYNC_PROBE machine=<机器名>` → `phase='ready'`；
  ⑥等同步（`last_sync ≥ deployed_at`，同现有）；⑦停在 `paste`——界面贴话框显示
  **source 版开场白**（§5.5）。
- **不装 ZCode、不送 Python**（容器已有）；不动容器里 ZCode 服务进程。
- **取消／删除**：取消沿用 `flows.cancel`（卸钩子 `hooks off` 经 ssh、记录放回 idle）；
  删除 harness 沿用 `ops.harness_delete` 与 `flows.run_delete_watch`，贴话模板换 source 版
  （§5.5，去掉 CronDelete 一步），卸钩子。`remote.uninstall_remote` 与三处命令拼装按机器
  `kind` 选引用风格（§5.4）。
- **`hooks on` 在 Linux 上保留配置原权限**：`_patch_config` 现在 `tmp.write_text` 后替换，
  600 权限会变成默认 umask；实施时替换前把原文件 mode 拷到 tmp（无原文件时 600 或默认）。
  `.link-bak` 备份照旧。

### 5.4 Linux 对端的传输（复用现有同步与专线，不新造协议）

- 同步与专线都沿用现有 `--url` 协议：`sync.SshTransport`（每轮中心起 `FileServer`＋
  `ssh -R` 反向隧道；对面 `python3 cli.py sync --machine M --url URL`，stdout 一行 JSON）
  与 `blob-fetch`／`blob-send`。**不改协议、不改节奏常数**（`ACTIVE_INTERVAL` 3 秒、
  `IDLE_INTERVAL` 15 秒、`CYCLE_TIMEOUT` 20 秒、`BACKOFF` 等原样）。
- 唯一要改的是**引用风格**：新增 `remote.quote_sh(argv)`（`shlex.quote` 逐段），
  `sync_command`／`blob_fetch_command`／`blob_send_command`／`uninstall_remote` 等拼 ssh
  命令行的地方按机器记录的 `kind`（`'source'` 用 `quote_sh`，其余用现有 `quote_cmd`）。
  `SshTransport` 构造时已拿得到机器记录（`rec`），把风格带进去即可。
- `ssh_argv` 不变（`BatchMode=yes`、`StrictHostKeyChecking=yes`、`ConnectTimeout=10`；
  给了 port／key 才带 `-p`／`-i`）。host 写别名时 User／Port／IdentityFile 由
  `~/.ssh/config` 提供 → 表单里 port／key 可留空。
- 容器 sshd 的标准输入（POSIX 安装里 tar 流与写文件用）：走 `run_ssh(..., stdin=bytes)`，
  实测可用；Windows 对端不碰这条（原有" stdin 不可用"的结论只针对 Windows 那台）。

### 5.5 值守：登记与两段贴话（source 版模板）

- 登记沿用 `doorkeeper-join --machine <机器名> --harness zcode --token <令牌>`：
  `_machine_mismatch` 比的是容器 `machine.json` 的 machine（＝机器名）与 `--machine`，
  一致才写 `doorkeepers/<机器名>__zcode.json`（部门和中心同名）。
- **source 版开场白**（新 `wake.opening_prompt_harness_source`；`flows.opening_text` 按机器
  kind 选）：

  ```
  你是 link_anything <机器名> 机器上 zcode 部门的守护会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。
  现在只做下面两步，不做任何别的事。

  第 1 步：用 Bash 运行下面这条命令：
  "<py>" "<cli>" doorkeeper-join --machine <机器名> --harness zcode --token <令牌>

  第 2 步：用 Bash 运行下面这条命令，并且设 run_in_background=true（后台运行，不要等它）：
  "<py>" "<cli>" doorkeeper-wait --timeout 1800
  然后只回复「已就绪」，结束本轮。

  之后的规则：
  - 每当收到以「【link 值守】」开头的文本（来自后台任务的返回，或来自用户消息），严格按它下面的说明执行，不要做它没要求的事。
  - 每轮把该做的全部做完之后（包括最后一条按说明执行的命令），再用 Bash 以后台方式运行同一条 doorkeeper-wait --timeout 1800 命令一次，然后结束本轮。
  - 若后台任务返回的是挂等超时或出错提示：不要做别的，重新以后台方式运行同一条 doorkeeper-wait --timeout 1800 命令，然后结束本轮。
  ```

  用户操作：在**那台机器的任一项目**（如 nurec）里开一个新会话，把界面给的这段话贴进去
  （和现有贴话流程一样在界面对话框里显示）。
- **source 版收尾贴话**（新 `wake.leave_prompt_harness_source`，给删除 harness 用）：归档
  各 agent 会话 → `doorkeeper-leave --machine <机器名> --harness zcode --token <令牌>` →
  归档自己；**没有 CronDelete 一步**（容器里没有定时任务）。
- 未登记的会话贴错开场白：`doorkeeper-join` 的机器闸门与令牌校验照旧兜住（什么都不写）。

### 5.6 触发命令 `doorkeeper-wait`（新 CLI 子命令，值守会话专用）

- 定位：给**没有定时任务工具的机器**当值守的「心跳触发器」——以后台 Bash 任务常驻等待，
  有事就退出（stdout 是注入文本），ZCode 把结果送回值守会话把它唤起（§3.6 实测）；
  空闲零模型调用。进 `cli.py` 会话侧子命令（与 `wake-wait` 同组，不进 operator 命令）。
- 用法：`<py> <cli> doorkeeper-wait [--timeout 秒]`（缺省 1800）。
- 行为：
  1. 取 `ZCODE_SESSION_ID`（`require_session`）；`store.doorkeeper_by_session(sid)` 解部门；
     解不出（不是登记的值守）→ stderr 一句、退出 1。
  2. 每 0.3 秒（`WAIT_POLL`）一轮；每 ≤ 60 秒盖一次 `last_patrol`（`update_harness_doorkeeper`）
     ——进程活着＝守活，进程没了（容器／ZCode 服务重启）→ 600 秒后 `patrol_stale` 判失联
     （界面已有显示）。每轮重解一次部门：挂等期间换了值守会话就退出并打印一句提示。
  3. 待办判定与注入文本**与 `wake.gate` 共用同一段逻辑**（把 gate 里「认领名单＋认领待办＋
     盖巡检章＋判 `should_sync_projects`＋判 guard／`wait_started`＋拼
     `projects_sync_block／render_jobs／render_wake／render_wait`」抽成共用函数，gate 与
     doorkeeper-wait 各自包一层）：有文本 → `print(文本)`、退出 0；空 → 继续等。
     取值全为受控值（沿用现有渲染，表单值不进注入）。
  4. 到 `--timeout` 仍无待办 → 打印固定一行「【link 值守】挂等超时：没有待办。请用 Bash
     以后台方式重新运行同一条 doorkeeper-wait 命令，然后结束本轮。」退出 0（开场白规则
     要求重挂；一次超时＝一次极小的模型轮次）。
  5. 出错／未登记等以非 0 退出（stderr 进任务结果的通知）——会话按「出错提示重挂」。
- 值守会话的 `UserPromptSubmit` 闸门不变：容器里没人发巡检提示，gate 不会被巡检触发；
  `render_wake`／`render_wait` 里的轮内挂等 `wake-wait --timeout 540` 照旧可用（前台 Bash
  跑同一个 python，超时参数 `600000` 毫秒按文本由模型设）。

### 5.7 建成员、唤醒、收发、问答、传文件（复用，写清接线）

- **添加成员**：界面表单（部门 `171docker__zcode`，项目下拉＝容器注册表 4 项）→
  `ops.request_agent` 校验（⑥ 标题按机器读 `machines/171docker/projects.json`）→ 请求落
  `requests/pending/`（`machine='171docker'`）→ `sync.center_paths` 按机器过滤推到容器
  → 容器 `doorkeeper-wait` 认出待办 → 文本给 `CreateSession` 指令（`render_jobs` 用机器
  记录里的 py／cli＝`/usr/bin/python3`、`/root/.link_anything/link/cli.py`）→ 值守调
  CreateSession（project 对象带 `remote:server:60ac9568…`）→ 新会话跑
  `register --request`（容器 Bash，`ZCODE_SESSION_ID` 在；`_register_from_request` 的
  machine 取 `store.machine_token()`＝机器名）→ `queue/regs` → 同步回中心 → router 注册
  agent 记录（machine、project 照落）。
- **唤醒**：router `wake.sweep` 写 `queue/wake/<name>.json`（中心归属、按机器过滤推容器）→
  容器 `doorkeeper-wait` 认领名单 → 文本给 `SendToSession` 指令（同源可用，实测）＋
  `DELIVER_CHECKS`（`sessionNotFound` → `OpenSession` → 重发）。
- **收信／发信**：容器侧钩子（PostToolUse `poll_inbox`、UserPromptSubmit 触发语注入）读容器
  镜像数据根（`inbox/<name>` 中心归属、按机器推过去）；发送写 `queue/msgs` 回中心分拣。
- **提问／回答与带文件**：`ask`／`answer`／`send --file` 走 `queue/msgs`＋`blobs` 专线
  （`blob-fetch`／`blob-send` 用 §5.4 的 posix 引用）；单文件 ≤ 1 GB、每台总量 ≤ 10 GB 等
  现有上限不变（容器磁盘 99% 已用是现实约束——写进边界）。
- **任务收尾**：`request-done` 等会话侧命令都在容器数据根跑、经同步回中心，沿用现有逻辑。
- **时钟差**：沿用 `clock_offset`／`CLOCK_WARN`（机器记录 sync 那组，router 同步线程填）。

### 5.8 界面

- 新建表单第二种机器类型（§5.3）；进度对话框沿用，标题／贴话按 `machine_kind` 选 source
  版文案与 source 版开场白。
- 快照 `machines` 每项加 `kind`（`'source'` 或 None，给表单/展示用；不新增必填字段）。
- 部门出现时机：值守登记经同步回到中心后自动出现（`_doorkeeper_depts`）；显示名默认＝
  机器名，可改（现有能力）。
- 值守失联：沿用 `patrol_stale`（`doorkeeper-wait` 心跳续着 `last_patrol`）。
- 列表页「连过的机器」显示 source 机器（host 照旧可显）。

### 5.9 安全与注入

- `source_server_id` 严格格式（§5.2）才收、才读、才进注入。
- POSIX 引用用 `shlex.quote`；host 白名单沿用 `ops._ssh_target_problem`（别名
  `triton-docker` 在字符集内）。
- tar 流只含本仓库 `link/` 下的文件（排除 `__pycache__`／`*.pyc`），解到固定目录
  `<home>/.link_anything`。
- `hooks on` 写容器 ZCode 配置：保留原文件 mode；`_patch_config` 的备份与回读校验照旧。
- `doorkeeper-wait` 的输出与 gate 同源（受控值），不引入表单值。
- 不改容器里 ZCode 服务进程／不杀会话；安装只碰 `~/.link_anything` 与
  `~/.zcode/cli/config.json`（与 `hooks off` 卸载回原）。

### 5.10 Linux 兼容修复（实施时一起做）

1. `tests/test_ops.py::_pid_alive`：Linux 上把僵尸进程（`/proc/<pid>/stat` 状态 Z）判为
   已死（Windows 分支不变）。
2. 查清 `wakestate` 目录在 Windows 上被谁建出来（三处 `test_ui` 断言），统一读路径行为
   并同步改测试。
3. `test_rename_department_through_http` 夹具不依赖本机名排序（按实际规范化名推期望）。
4. Windows 专用 7 个测试保持原样（Windows 上必须绿）；容器里的全量跑用于冒烟，记录基线即可。

## 6. 数据形状

```jsonc
// 中心 data/machines/<机器名>.json（现有字段 + kind）
{"machine": "171docker", "kind": "source", "host": "triton-docker", "port": null, "key": null,
 "computer": "6cc3b9a62a0b", "python": "/usr/bin/python3",
 "cli": "/root/.link_anything/link/cli.py", "config": "/root/.zcode/cli/config.json",
 "hooks_installed": true, "phase": "ready", "created_at": 0, "deployed_at": 0,
 "python_version": "3.10.18", "sync": "online", "reason": null, "last_sync": 0.0,
 "clock_offset": 0.0}

// 容器 /root/.link_anything/data/machine.json
{"machine": "171docker", "kind": "source", "installed_at": 0}

// 容器 /root/.link_anything/data/projects.json（经同步收进中心 machines/171docker/projects.json）
{"synced_at": 0, "projects": [
  {"title": "drive2gauss", "project_id": "d1a181d7-…", "source_server_id": "remote:server:60ac9568-…"},
  {"title": "nurec", "project_id": "e1d424c0-…", "source_server_id": "remote:server:60ac9568-…"},
  … 4 项（含 model_edit，陈旧条目照收）
]}

// 建 harness 请求（新增字段）
{"kind": "harness", "machine": "171docker", "machine_kind": "source",
 "harness": "zcode", "token": "…", "host": "triton-docker", "port": null, "key": null,
 "step": "key", "note": ""}

// 值守登记（容器 data/doorkeepers/171docker__zcode.json，两边同名，字段不变）
{"session_id": "sess_…", "ts": 0, "wait_started": null, "last_patrol": 0}
```

- `source_server_id` 允许形状：`local` 或 `remote:server:<uuid 8-4-4-4-12 小写十六进制>`。
- `doorkeeper-wait` 输出沿用 gate 注入文本，无新格式；超时/未登记为固定中文行。

## 7. 边界、故障与恢复

- **隧道不在**（127.0.0.1:2223 由 changan_chennel 维护）：同步按现有 backoff，界面离线可
  见；隧道恢复后自动续。同步 ssh 与 ZCode 远程会话共用同一个本机隧道口——观察项（§9）。
- **容器重建**：hostname／host key 变（`StrictHostKeyChecking=yes` 会报 host key 对不上——
  界面原因照现有 `classify_failure`）；容器内 `/root/.link_anything` 丢失 → 需要重新接入
  （v1 手动；把失败原因写清楚）。
- **容器或 ZCode 服务重启**：后台 `doorkeeper-wait` 进程死 → 600 秒内 `patrol_stale` 判
  失联、界面可见；恢复 v1＝用户在该值守会话里发一句让它重新运行 `doorkeeper-wait` 并
  结束（开场白第 3 条规则覆盖：收到提示就重挂）。不做自动重挂。
- **值守忘了重挂**：同一条失联可见；开场白常驻规则＋超时提示行是两道提醒。
- **用户已有会话没有链接钩子**：钩子装完之后新建的会话才有（值守、成员都是新建的）；
  不改用户已有会话。
- **注册表陈旧条目**（model_edit）：照列；属 ZCode 侧数据问题。
- **容器磁盘 99%**：带文件与文件库的现有上限照旧，磁盘满时按现有错误文案暴露。

## 8. 非目标、后续与 TODO

- **TODO（用户指定，本工程完成后提醒）：两边统一** ——把本机（ZHUANZ）的定时值守也换成
  「后台挂等为主＋稀疏看门狗定时」：看门狗定时任务每小时／每 10 分钟触发一次，UserPromptSubmit
  闸门查挂等心跳（`last_patrol` 是否在阈值内），心跳正常就 exit 2 零成本拦截，心跳停了才
  放行让值守重挂。这样两种值守机制统一，既有秒级延迟又能重启自愈。**本工程完成后提醒用户。**
- 其它后续：另外两个 ssh 来源（dev171、dev23）接入；>1 GB 权重文件通道；容器重建自愈；
  界面「一键重挂值守」；陈旧项目条目的清理。

## 9. spike 与观察项

探路（2026-12-14／15，用户批准，容器已还原）结论已并进 §3；现场已清（`/tmp/link-spike` 删、
配置还原、测试会话归档）。观察项：

1. 本机侧 `ListProjects`／`ListSessions` 偶发 60 秒超时（12-14、12-15 各见一次）——原因
   未查；不影响设计，但同步 ssh 与 ZCode 远程源共用同一隧道，真机验收时留意是否互相影响。
2. 容器里建出的会话，`workspaceIdentity` 显示为 `remote:ssh:127.0.0.1:2223:root:/workspace/nurec`
   （`ListSessions` 里又是 `remote:server:60ac9568…:…`）——不影响 link。
3. 容器 hostname 是容器 ID（`6cc3b9a62a0b`），重建会变 → 机器名由用户起（§5.1）。
4. 容器里 `/usr/bin/link` 是 coreutils 的 link：贴话与模板里的命令一律写全
   `"<py>" "<cli>" …`，不写裸 `link`。

## 10. 验收

**自动化（实施时写测试）**：注册表格式校验（add／commit／读侧、非 source 机器仍跳过）；
`request_harness` source 分支校验；`run_create` 的 source 流程（用假 ssh／假探针注入，像
现有 test_flows）；`posix_probe／install_remote_posix` 的命令形状（喂假 run_ssh）；`quote_sh`；
`doorkeeper-wait`（注入时钟／短超时：有名单、有待办、注册表过期、超时、未登记、换值守）；
source 版两段贴话模板逐字；`gate` 抽出共用函数后的回归（现有 test_wake 全绿）；`flows` 的
source delete 收尾；界面路由新字段；Linux 兼容修复的测试。

**真机（实施后，一次）**：容器里跑一遍全量测试记基线（同 §3.7 口径，新增修复项须绿）；
界面流程：通讯录底部「新建 harness」→「本 ZCode 的 ssh 项目源」→ 填 171docker／
triton-docker → 进度走完出现贴话 → 在 nurec 开新会话贴话 → 部门 `171docker` 出现、
项目下拉 4 项 → 添加成员（选 drive2gauss）→ 值守自动建出会话并注册 → 成员出现在通讯录、
能收发一条消息 → 本机会话 ask 该成员（或反向）通道通 → `send --file` 小文件跨机通 →
服务端重启级观察（可选：重启容器 ZCode 服务看失联显示与手动重挂）→ 删除 harness 收尾
贴话走通 → 容器里 `hooks off` 后配置还原、`~/.link_anything` 可手动清。

## 11. 裁定清单（我的决定，可推翻）

1. 机器记录加 `kind` 字段（`'source'`）；机器名由表单填、默认建议 `171docker`；source
   请求把 `machine` 直接填成机器名（不另设 name 字段）；v1 同名机器记录存在就拒，不做重装。
2. `machine.json` 加 `kind`；`source_server_id` 允许 `local` 或严格
   `remote:server:<uuid>`；`projects_add` 按本数据根 `machine_kind()` 决定收不收远端源条目。
3. 传输沿用现有反向隧道 `--url` 协议（已实测 `-R` 可用），只加 POSIX 引用 `quote_sh`；不新造
   stdin 同步协议。
4. 触发命令名 `doorkeeper-wait`、缺省超时 1800 秒、轮询 0.3 秒、心跳 ≤ 60 秒；与 gate 共用
   同一段待办判定／拼装逻辑；超时打印固定重挂提示。
5. 值守与成员的「source 版」模板各一份（开场白没有 CronCreate、有后台挂等规则；收尾贴话
   没有 CronDelete）；`flows.opening_text／leave_text` 按机器 kind 选。
6. 新建表单在现有「新建 harness」里加机器类型二选一，不另起入口；流程步骤名沿用
   `key/deploy/sync/paste`。
7. `hooks on` 在 Linux 保留原配置 mode；取消／删除沿用现有流程，只换模板与引用风格。
8. 不额外过滤陈旧项目条目（model_edit）。
9. v1 范围只做 171 docker（`60ac9568…`）；免密 ssh 由操作者先确认，不做 source 对端的
   公钥部署弹窗。
10. **「两边统一」列 TODO，本工程完成后提醒用户（用户 2026-12-15 指定）。**
