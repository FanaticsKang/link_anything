# link_anything 可视化界面设计（第三期：创建与删除）

> 2026-11-30。状态：已批准（用户，2026-11-30）。评审：一位"拿着本文去排计划"的工程师（子智能体）预读过全文并核对了代码（2026-11-30）：第 2 节事实性声称全部核实相符；它揪出的三个口子（换值守路径、outbox/asks 的删除面、删除后注册复活的窗口）已按裁定补进 5.2、5.3、7、10 与 11。
> 本文是《2026-11-29-link-anything-ui-design.md》（第一期）与《2026-11-30-link-anything-ui-2-design.md》的增补。第一期"只读"的说法从第二期起已两次放宽（部门名、router 启停），本期再进一步：创建与删除。前两期的机制（快照、令牌、Host 校验、排空、操作者命令会话内拒绝、盲发、拓扑即管道）除本文注明的外一律不变；router 的路由行为只改一处（第 5.3 节：拒投未注册的名字）。

## 1. 意图与为什么

用户 2026-11-30 提出四个写操作做进可视化：

1. **创建 harness**（同步创建巡检）；
2. **创建 agent**；
3. **删除 agent**；
4. **创建群聊**。

随后在本轮对话里逐项拍板：

- **创建 agent 由值守代建**（用户提出）：操作者只填表单，会话由巡检的值守会话 CreateSession 出来、自己完成注册——不经 whoami 抄 ID；
- **部门就是 harness，表单不填**（用户拍板）：如 zcode；"添加成员"的入口放在部门块里，点了建的就是这个部门的 agent；
- **能力项可以选"自动"**（用户提出）：由 AI 总结当前目录（仓库）的信息，这个 agent 作为该仓库的代言人；
- **删除＝删掉身份，归档 ZCode 会话**（用户拍板）：会话归档指的是 ZCode 会话本身。

为什么现在：创建一个 agent 目前要在终端跑命令或教新会话跑 whoami、再由操作者登记值守；删 agent 没有命令，只能手删文件。而巡检的值守会话是现成的执行器——它有 CreateSession、SetSessionArchived 这类应用侧工具，界面进程没有。所以本期确立一条分工：**界面发起与直接落盘，值守执行应用侧动作**。

## 2. 现状（2026-11-30 查到的事实）

- `cli._cmd_register` 写死 `machine='local'`，注册不带 harness 字段；agent 记录没有 harness 字段时按 `ops.DEFAULT_HARNESS`（zcode）推导部门。
- 值守登记只有一份 `data/doorkeeper.json`（`{session_id, ts, wait_started, last_patrol}`），`wake.is_doorkeeper` 只认这一份；界面的值守栏只算 zcode@本机部门。**这份文件现在是生产数据（真实值守会话的登记），改造不能丢。**
- 没有注销命令（第一期设计 §2 已注明）。
- 群＝接线的连通块（`ui._groups`），创建群聊本质是接线（`store.add_edge` + `enqueue_topo`）。
- 巡检闸门（`wake.gate`）：值守会话每分钟收到固定巡检提示（PATROL_PROMPT），钩子认领唤醒请求并注入名单；没有名单就拦下（exit 2）省一个模型轮次。**闸门是注入指令进值守上下文的既有通道——本期的创建请求走同一条。**
- 钩子只读巡检提示本身，注入内容由闸门决定：instructions 完全可以与唤醒名单并存。
- 未注册会话的钩子会收 `spool/<会话ID>/` 里的信（`cli.hook`：`agent_by_session` 为 None 时 `poll_spool`）——**注销通知走这里**。
- 能力清单（`ask.catalog`）只列**双向接着**的提供方声明的能力项——代言人要能被问到，前提是接着线。
- 界面 POST 现状：三条路由（部门名、router 启停），令牌＋Host 校验＋排空防线齐全，`MAX_BODY` 4096；POST_ROUTES 白名单。
- 钩子只在会话创建时加载（所以新会话建立在 hooks on 之后，现状已满足）；定时任务绑在建它的会话上（所以巡检定时任务必须由值守会话自己 CronCreate——开场白机制已如此）。
- 界面进程（纯标准库 http 服务）建不了 ZCode 会话，也够不着应用的归档；zcode CLI 有 `--prompt` 但定时任务绑 CLI 会话的行为未验证，不采用。
- `run_once` 的处理顺序固定：regs → topo → caps → msgs——注册与能力声明一起入队时，注册必然先于能力裁决。
- 生产数据现状：`doorkeeper.json` 里是 zcode 值守的真实登记；agent 记录（main、timer 等）无 harness 字段，默认 zcode。

## 3. 方案选择（已与用户确认，2026-11-30）

**创建 agent：值守代建（用户提出并选定）。**

- 表单只填名字、说明、能力（手填或"自动"）；界面写请求文件；巡检闸门认领并注入；值守照固定模板 CreateSession；新会话运行 `register --request <编号>` 自注册（会话 ID 取自环境变量）。
- 被否：**whoami 抄 ID 表单**——抄长 ID 易错，还得先教新会话跑 whoami，省掉的仪式感又还回去了；
- 被否：**UI 进程直接 `zcode --prompt` 拉会话**——定时任务能否绑上 CLI 会话未验证，每次烧模型轮次，且界面从"不碰会话"变成"替你起会话"，出事难收拾。

**创建 harness：由现有值守代建新值守会话（沿用上条的机制，我的读法、用户未反对）。** 表单收 harness 名，界面生成登记令牌随请求下发；值守 CreateSession 一个新会话，给它 harness 版开场白（含令牌）；新会话自己建巡检定时任务、用 `doorkeeper-join` 自登记。被否：向导式人工粘贴开场白再回填会话 ID——多两步抄写，仅在值守失联时作为兜底保留（第 7 节）。

**删除 agent：删掉身份＋归档 ZCode 会话（用户拍板"zcode会话归档"）。**

- 身份（agents 记录、边、能力项、唤醒状态、队列里未投递的信、收件箱与归档的记录文件）由界面持锁直接删；
- ZCode 会话由值守在下一轮巡检里归档（SetSessionArchived）；旧账翻得到——钩子注入的消息与它的回信本来就在会话记录里；
- 被否：**全删不留**——旧账就真没了；**只删身份留文件**——孤儿文件永远清不掉。
- 被否：收件箱/归档挪 `retired/` 退役目录（我先前提的选项①）——用户明确归档的是 ZCode 会话，历史走会话记录，link 侧文件直接删。

**创建群聊：全员双向（我的决定，可推翻）。** 勾两个以上成员，两两互接；单向接线仍是终端 `connect` 的细活，不做拓扑编辑器。

**请求传递：文件＋巡检注入，不进 router 队列（我的决定，可推翻）。** router 建不了会话，请求也不是消息；闸门（钩子进程）直接认领请求文件，机制上与 `claim_wake` 同构。

## 4. 架构（相对第二期的增量）

```
操作者 ──POST（令牌）──▶ 界面服务
   │ 表单：建 agent/建 harness/建群/删 agent        │ 直接落盘：请求文件、删身份、接线
   ▼                                              ▼
requests/pending/<id>.json                    agents/、edges/、caps/、wakestate/…
   │                                              ▲
   │ 每分钟巡检的钩子（闸门）认领 pending→claimed，注入指令     │ register --request / doorkeeper-join
   ▼                                              │（新会话/新值守自己跑的命令）
值守会话（小模型，照固定模板抄）                             │
   ├─ CreateSession ──新会话：register --request ──┘──▶ regs/caps 队列 ──▶ router 落名、写 caps
   ├─ CreateSession ──新值守：CronCreate＋doorkeeper-join ─▶ doorkeepers/<harness>.json
   └─ SetSessionArchived ──归档被删 agent 的会话，request-done 销账
```

| 组件 | 职责 |
|---|---|
| `link/ui.py`（改） | 新增六条 POST（第 5.6 节）；快照加 `requests` 与按部门的值守栏；防线原样沿用 |
| `link/wake.py`（改） | 闸门认领创建请求并注入（无唤醒名单时不拦）；唤醒认领按部门过滤；新增 harness 版开场白（现有 `opening_prompt` 原样保留，两版并存见 5.2） |
| `link/store.py`（改） | 值守记录改 `doorkeepers/<harness>.json`（含迁移）；请求目录与生命周期；deliver 拒投未注册 |
| `link/cli.py`（改） | `register --request`；`doorkeeper-join`；`request-done`；`doorkeeper --session` 增 `--harness`（默认 zcode——手工兜底与换值守的路径）；wake-wait 按部门的值守身份 |
| `link/router.py`（改） | 拒投未注册名字的投递（记日志）；reg 处理写 harness 字段 |
| `link/static/index.html`（改） | 部门块"添加成员"、通讯录"新建部门"、agent 详情"删除"、群聊页"新建群聊"、"进行中的操作"区 |
| `tests/`（改/增） | 上述全部的单测与集成测试 |

## 5. 关键机制

### 5.1 创建 agent（部门块里的"添加成员"）

**表单**（部门块的"＋ 添加成员"按钮，弹层）：

- 名字：单行，界面即时校验——字符集与长度同 `register`（valid_key）、不叫 `link`、不含 `__`、不与现有 agent 及挂着的请求重名；
- 说明：一段文本；选"自动"能力时默认预填"某某仓库代言人"，可改（我的决定，可推翻）；
- 能力：二选一——**手填**：一行一条"名字＝说明"（与 `caps --add` 同语法，至多 20 条）；**自动**：留空，新会话自己总结（见下）。

**链路**：

1. 界面 POST `/api/agent/create`（带部门，来自入口）：校验后写 `requests/pending/<id>.json`（形状见第 6 节），返回 200 与编号；
2. 该部门值守的下一轮巡检，闸门把 pending 请求**认领**（`pending/` 改名进 `claimed/`，与 `claim_wake` 同构）并注入。没有唤醒名单、只有创建请求时**不拦**——否则请求永远没人理（对"巡检拦下省模型轮次"不变量的唯一修订）；
3. 注入文本给值守的是**固定模板**：调用 CreateSession，prompt 原样使用下面这一段（**project 参数传值守所在的项目**——spike 实测它必传可信范围对象；其余参数不传）——模板正文只有"你是 link 的 agent；用 Bash 运行 `<PY> <CLI> register --request <编号>`；（自动档另有一段固定说明，见下）注册完成后结束本轮"。**表单里的名字、说明、能力一个字都不进任何 prompt**（防注入，也防引号坑——原始值只存在请求文件里，由命令读文件）；
4. 值守 CreateSession 出新会话（全功能模型，默认 build 模式）；
5. 新会话照 prompt 跑 `register --request <编号>`：CLI 读 `requests/claimed/<编号>.json`，把名字、说明、部门（harness 字段）与本会话环境里的会话 ID 一起入 regs 队列；手填能力的再紧接着入 caps 变更（`run_once` 顺序保证注册先裁决）；随后**删掉请求文件**（销账）；
6. router 落名（`process_reg` 增写 harness 字段）、投欢迎信（确定性 id，幂等）、裁决 caps 并回执——都经钩子进新会话的上下文。新会话注册后 PostToolUse 的钩子即刻轮询收件箱，欢迎信几乎实时到达。

**"自动"能力档**：新会话开场模板多一段固定说明——探索当前工作目录的仓库（README、设计文档、目录结构），总结你能回答什么，用 `caps --add` 自我声明 3～8 条能力项，说明里不写路径、会话 ID（规矩写死在模板里）。**总结由新会话自己干**：它本来就是全功能 ZCode 会话，读得到整个仓库；link 自己不接任何 AI（纯标准库）。它建成后是一个普通 agent：别的 agent 经提问（ask）问它"这个仓库怎么构建"，它拿开场总结＋现场读文件回答；前提是接着线（清单只列双向接着的提供方），正好用上 5.4 的建群聊。"当前目录（仓库）"＝新会话的工作区＝建它的值守所在的项目（眼下是 link_anything 仓库）；给别的仓库配代言人＝将来让值守指到别的项目建会话，机制留口，本期不做。caps 会过时：不做自动刷新——它自己能改、也能删了重建，且回答时能现读文件。

### 5.2 创建 harness（同步创建巡检）

**表单**（通讯录底部常驻"＋ 新建部门"）：只填 harness 名（校验同名字规矩：valid_key、≤64、不叫 `link`、不含 `__`、不与现有部门及挂着的请求重名）。

**链路**：

1. 界面 POST `/api/harness/create`：生成登记令牌（`secrets.token_urlsafe`），写 `requests/pending/<id>.json`（kind=harness，含令牌）；
2. 任意现有值守的巡检认领并注入（新 harness 还没有自己的值守，由现存的代建——眼下就是 zcode 值守）：固定模板指示值守 CreateSession 一个新会话，prompt 原样用 **harness 版开场白**——它由 `wake.opening_prompt` 改造：第 1 步改为"用 Bash 运行 `<PY> <CLI> doorkeeper-join --harness <名字> --token <令牌>`"（自登记，替代原来的 whoami 报数＋操作者终端登记），第 2 步 CronCreate 建每分钟巡检定时任务（参数原样），第 3 步回复"已就绪"；之后规则同现有开场白。开场白从此两个版本并存：现有 `opening_prompt`（whoami 报数＋操作者终端登记）原样保留，作手工兜底与换值守的路径；harness 版（doorkeeper-join 自登记）只在值守代建流程里用；
3. 新值守会话跑 `doorkeeper-join`：CLI 从环境取本会话 ID，校验令牌与 `requests/claimed/<编号>.json` 里的一致，写 `doorkeepers/<harness>.json`（形状同现 doorkeeper.json；harness 由文件名推导、不落盘，见第 6 节），删请求文件销账。**令牌挡住任意会话抢值守位**——没有界面发起的请求与令牌，`doorkeeper-join` 拒绝；
4. 部门立即出现在通讯录（快照的部门从 agent 记录∪doorkeepers 记录归并推导，见 5.6），标题栏显示新值守的健康状况——哪怕还没有一个 agent。

**多值守的底座改造**：

- 值守记录从单份 `doorkeeper.json` 改为 `doorkeepers/<harness>.json`，一份一份互不相干；`Store` 首次触碰新布局时做迁移：`doorkeeper.json` 存在且 `doorkeepers/zcode.json` 不存在，就改名过去（值守不中断——定时任务绑在会话上，不绑在登记文件上）。迁移持 wakestate 目录锁——与 `set_doorkeeper`/`update_doorkeeper` 同一把，登记不会写进迁移的中间；
- `wake.is_doorkeeper(store, sid)` 改为"sid 是哪个 harness 的值守"（反查）；闸门收到巡检提示时按值守会话所属部门过滤：唤醒认领、创建请求认领都只管本部门的；`claim_wake` 由"整箱搬走"改为"逐个读、只搬本部门 agent 的请求、其余原地不动"（不然 zcode 值守会把别的部门的唤醒请求也搬走）；`wait`/`wake-wait` 同样带上 harness 上下文；
- 机器维度本期不区分（用户："两层，不管电脑"）：巡检与唤醒按 harness 过滤，全部 agent 眼下都在本机；多机器来了再细分，记入后续；
- **换值守（某部门的值守会话死了）**：不走界面——部门已存在，创建请求发不出（查重严格，创建≠换人）。手工路径：新建会话、粘贴现有开场白（whoami＋CronCreate 那版）、终端 `doorkeeper --session <会话ID> --harness <名字>` 登记换人（沿用 `set_doorkeeper` 的换人语义：只改登记记录，各 agent 的重试状态原样保留）。`--harness` 默认 zcode，旧用法不破；

### 5.3 删除 agent

1. 界面 POST `/api/agent/delete`（agent 详情页的"删除"按钮，二次确认）：持相应的目录锁逐项删——`agents/<名>.json`、它的全部边（两方向）、`caps/<名>.json`、`wakestate/<名>.json`、`wake/<名>.json`（若挂着）、regs 队列里同名请求、msgs 队列里它发的未投递消息（router 可能已认领走的那条就随它投递，见下一条兜底）、整个 `inbox/<名>/`、`archive/<名>/` 与 `outbox/<名>/`（它作为提问方的本地记录，没有别的清理机制）。Windows 上被占着的文件按 `set_caps` 的重试办法删；实在删不掉的跳过并进 POST 响应的 `leftovers` 字段、界面提示重删（快照每 2 秒扫全目录对注册表太贵，实施期改读法），下次删除或下轮刷新再清。它名下的 `asks/<编号>.json` 提问登记不进删除面：按编号归属、router 是唯一写者、24 小时 TTL（`ask.prune` 在有人提问时触发）——有清理机制的东西交给清理机制，在途回答投给已删名字由下一条兜底；
2. **router 补一条**：`Store.deliver` 投递前看 `agents/<名>.json` 在不在——不在就跳过写入、返回标记，router 记一行日志。这一条规则同时兜住：删完身份后其队列残留消息的退回、提问回答投给已删提问方、topo 通知（后者本就有 agent 存在检查）。spool 不受影响（按会话 ID，不按名字）。它兜的是**消息类**投递；**注册类**兜不住——已被 router 认领进 `processing/regs/` 的同名请求（删除扫不到它，且认领时内容已读进内存，删 processing 文件也拦不住裁决）、以及删除后、归档前它自己的会话重跑一次 `register`，都会让 agent 复活。裁定（预审 2026-11-30）：**接受这个窗口**——复活在界面上可见，再点一次删除即净；不为它加墓碑机制（预期罕见，与 5.5 的取舍一致）；
3. 归档请求：删除的同时写 `requests/pending/<id>.json`（kind=archive，含从记录里取出的会话 ID），值守下一轮巡检认领并注入固定模板：对 `<会话ID>` 调用 SetSessionArchived，然后用 Bash 运行 `<PY> <CLI> request-done <编号>` 销账；
4. spool 里给该会话留一条注销通知（"你已注销：agent X 已被操作者删除，你不再是 link 的 agent"）——哪天这个会话被恢复或继续用，钩子一收 spool 它就知道发生了什么；
5. 兜底：值守失联时归档请求挂在界面"进行中的操作"区（state=已交值守），你可以自己在应用里手动归档（一次点击）再 `request-done` 销账，或取消该请求。

删除对 WorkBuddy 部门的 agent（将来）：它没有 ZCode 会话，归档动作换成桥去关会话——执行器归桥的工程，机制留口（请求的 kind 已经分开）。

### 5.4 创建群聊

- 群聊页"＋ 新建群聊"：多选全部已注册 agent（复选）≥2 人，提交 POST `/api/group/create`：两两 `add_edge`（双向）＋ `enqueue_topo(全部成员)`，router 照常给每人发通道变更通知；
- **并群预告**：提交前界面本地计算——所选成员已经所在的群，连同会因此连通进来的其他成员，一并显示（"这会把群 A、B 并成一个 7 人群"）；确认后才提交（我的决定，可推翻）；
- 权限即接线：群页照旧显示谁能发给谁。单向接线不做表单（终端 `connect --one-way` 保留细活）。

### 5.5 请求机制与状态机

```
（界面 POST 写）pending/<id>.json ──闸门认领（改名）──▶ claimed/<id>.json ──消费者销账（删文件）──▶ 无
     ▲                                                      │
     └────────────── 界面"重发"（改名回 pending）◀────────────┘
   （界面"取消"＝直接删文件，两种状态都可）
```

- 闸门**只认领 pending**：一条请求至多注入一次，值守不会因为新会话建慢了而在下一轮巡检里重复 CreateSession（这是防重复建会话的关键）；
- 消费者：`register --request`（agent）、`doorkeeper-join`（harness）、`request-done`（archive）；
- 快照读两份目录（只读、不持锁）下发 `requests` 数组，界面显示：待值守认领（pending）／已交值守（claimed）／销账后消失（agent 出现、会话归档完成）；
- 值守失联：请求一直挂着（界面把值守健康亮在旁边）；可重发、可取消；
- 建了会话但新会话没照模板跑命令（模板不被遵守）：请求停在 claimed，界面显示"已交值守（未完成）"，操作者重发会再建一个会话——上一个成为孤儿会话，由操作者自己在应用里清理。模板照抄是既有巡检验证过的形状，预期罕见，不为它加机制。

### 5.6 界面端点与页面

**新 POST 路由**（全部沿用现有防线：Host → 路径 → 令牌 → `_read_body` → 固定错误正文，出错原因经 `report_state_error` 留终端一行）：

| 路由 | 请求体 | 行为 |
|---|---|---|
| `/api/agent/create` | `{harness, name, desc, caps_mode, caps[]}` | 校验，写 pending 请求 |
| `/api/harness/create` | `{harness}` | 校验，生成令牌，写 pending 请求 |
| `/api/group/create` | `{members[]}` | 校验（≥2、全部已注册），两两接线＋topo 通知，即时生效 |
| `/api/agent/delete` | `{name}` | 5.3 的全部：直删＋归档请求＋spool 通知 |
| `/api/request/cancel` | `{id}` | 删 pending 或 claimed 的请求文件 |
| `/api/request/resend` | `{id}` | claimed 改名回 pending |

`POST_ROUTES` 白名单加六条。表单字段上限：名字 80、说明 500、能力 20 条（`MAX_BODY` 8192 兜底超限回 413，原 4096；合法满额表单超限，实施期改，见计划执行期裁定）。

**快照扩展**（`snapshot()`，全部只读）：

- `requests`：两目录合并的数组，每项 `{id, kind, harness, name?, state, ts}`（agent 请求带 name，operator 在界面上认得出自己提交了什么）；
- 部门推导改为 agent 记录∪`doorkeepers/` 记录归并：只有值守、没有 agent 的部门也出现；每个部门标题栏的值守栏读本部门的 `doorkeepers/<harness>.json`（registered／last_patrol／stale，判定沿用 `patrol_stale`）；无值守记录的部门显示"未登记"；
- `errors` 增加 `requests/`、`doorkeepers/` 读不出时的报错项（一个坏文件不拖垮整页，沿用快照的宽容读法）。

**页面**：

- 部门块标题栏右侧"＋ 添加成员"→ 表单弹层（5.1）；
- 通讯录列表底部常驻"＋ 新建部门"→ 表单（5.2）；
- agent 详情页"删除"按钮（危险动作放详情页不放行上）→ 二次确认 → POST delete → 行消失，归档请求进"进行中的操作"；
- "进行中的操作"区：通讯录底部一条横带，列出全部 requests（含 agent/harness/archive 三种）与状态，可取消/重发；
- 群聊页"＋ 新建群聊"→ 成员多选＋并群预告（5.4）；
- 部门块内 agent 请求挂起时显示为幽灵行（状态芯片：待值守／已交值守）。

页面仍单文件、无外部资源；中文排版遵守全局规则（①②③ 列举换行左对齐，中文用全角逗号）。

### 5.7 防注入与权限

- **表单值不进任何 prompt**：注入给值守的模板、CreateSession 的 prompt 都只含请求编号（harness 请求另含 harness 名与令牌，均为校验过的受控值）；名字、说明、能力只存请求文件，由 `register --request` 读文件入队；
- **令牌**：harness 自登记的门禁（5.2）；agent 创建不需要令牌（`register` 本来就是会话侧命令，请求文件在数据根下，能读它的都能直接写注册）；
- **批准点击（spike 实测）**：值守调用 CreateSession/SetSessionArchived **零批准**；新会话默认 build 模式，`register --request` 与 `caps --add` 的第一条 Bash 会挂在批准上——**批准界面不可见，操作者要打开新会话点一次**。写进验收预期（第 10 节操作者步骤 1 的"批准"即指此事）；
- 界面新端点不接收除 JSON 外的类型（415），不接受畸形长度（400/413），响应固定一句——全部沿用 `_rename` 的模式。

## 6. 数据形状

**`requests/pending/<id>.json`、`requests/claimed/<id>.json`**（id 为 `new_id()`）：

| kind | 字段 |
|---|---|
| agent | `{id, kind:'agent', harness, name, desc, caps_mode:'manual'|'auto', caps:[{name,desc}]?, ts}` |
| harness | `{id, kind:'harness', harness, token, ts}` |
| archive | `{id, kind:'archive', name, session_id, harness, ts}` |

**`doorkeepers/<harness>.json`**：`{session_id, ts, wait_started, last_patrol}`（现 doorkeeper.json 的字段；harness 由文件名推导、不落盘，迁移零字段改动）。迁移见 5.2。

**agent 记录**：增 `harness` 字段（`register` 与 `process_reg` 落；省略时推导照旧按 zcode，老记录不动）。

**请求目录的锁**：写 pending 与销账各持 `requests` 目录锁（与 agents/edges 同款目录锁）。

## 7. 边界与故障

| 情形 | 行为 |
|---|---|
| 值守失联 | 请求挂着显示；重发/取消归操作者；归档可手动兜底＋`request-done` 销账 |
| 部门值守会话整个死了 | 手工换人：新会话＋现有开场白（whoami＋CronCreate）＋终端 `doorkeeper --session <ID> --harness <名字>`，重试状态原样保留（见 5.2） |
| 重复创建 | 闸门只认领 pending，一条请求至多注入一次 |
| 建了会话但没注册 | 请求停在 claimed 显示"未完成"；重发会再建一个；孤儿会话操作者手清 |
| 删除与 router 并发 | 逐文件重试删；被 router 认领走的消息照投，deliver 拒投未注册兜底；已认领进 processing/regs 的同名注册（或删除后、归档前它自己重跑 register）会让它复活——界面可见，再删一次即净 |
| router 不在线 | 创建链路照走（值守建会话、register 入队），队列等 router；界面照旧显示 router 不在线 |
| 新值守 CronCreate 被拒 | 登记已写入、定时任务没建成→部门显示"失联"；操作者在该会话里手动重发开场白即可 |
| 名字被占（注册被 router 拒） | 拒绝信进新会话 spool/inbox；界面表单已预查重，预期罕见；操作者重提交 |
| WorkBuddy 部门 | 请求按部门路由留口：其部门无值守栏（将来显示桥状态）；创建/归档执行器归桥的工程 |

## 8. 非目标与后续

- 界面发消息（对 agent 说话）；
- 单向接线的表单（终端 `connect --one-way` 保留）；
- 删除部门/harness、给 agent 或 harness 改名；
- 能力项自动刷新（代言人自己能改、能删了重建）；
- 多项目/别的仓库的代言人（机制留口：值守指别的项目建会话）；
- WorkBuddy 执行器（归桥的工程；本期只把请求按部门路由的口留好）；
- retired 退役目录（被否——历史走归档会话的记录）。

## 9. spike（实施第一步，先于一切代码）

用临时 `LINK_DATA` 与一次性会话验证，跑完即删，不碰生产数据：

1. 值守会话的工具面：手里有没有 CreateSession 与 SetSessionArchived；
2. CreateSession 出的新会话：钩子加载了吗、Bash 环境里有 `ZCODE_SESSION_ID` 吗、出现在应用的会话列表里吗、落在哪个项目；
3. 权限：值守调 CreateSession、新会话跑 register/caps 各要批几次；
4. 全链路一次：请求文件 → 闸门认领注入 → 值守 CreateSession → `register --request` → router 落名 → 欢迎信进新会话上下文。

spike 结果修订第 5.7 与第 10 节的预期，再排计划。

**spike 结果（2026-11-30 深夜实测，生产值守亲跑）**：

1. **值守工具面：全过，零批准**。CreateSession 成功（新会话 `sess_dc85fa8e…`，creation=created、首条输入 accepted）；SetSessionArchived 返回 `status: applied`。两步都在值守的一轮里完成，无一次批准点击。
2. **CreateSession 的 project 参数必传**（可信范围对象）。第一次调用报过一次瞬态错误 `Target is outside the trusted scope`（当时工作目录集合恰在变动）；值守自己调 ListProjects、带上 `sourceServerId` 原样重试即成功——小模型有从这类报错里恢复的能力，模板照抄可行的判断成立。5.1 的"别的参数都不传"已按此修正。
3. **新会话落在 link_anything 项目的主检出工作区**，出现在应用会话列表里。
4. **新会话（默认 build 模式）的第一条 Bash 挂在一个没人看得见的批准上**：一次性会话的 whoami 命令 8 分钟无结果（无 permission 记录、无工具结果），直到操作者打开该会话才会看到批准。生产流程里 `register --request` 的那次批准需要操作者打开新会话点一下——与 5.7 预期"各批一次"一致，补充了"批准不可见、须打开会话"这一点。
5. **ZCODE_SESSION_ID 随 Bash 传给子进程：以生产证据为准**——main 与 timer 当年就是在各自会话里跑 `link register` 注册成功的，注册只认环境里的会话 ID。spike 的一次性会话因上一条卡在批准上，没跑完 whoami，此项不重复验证。

## 10. 验收

**自动（我来做，数据为证）**：

- 请求生命周期：写→认领→销账／取消／重发，状态与文件一一对应；
- 闸门：只有创建请求、无唤醒名单时放行注入；认领只发生一次；注入文本与模板逐字一致（表单值不出现）；
- `register --request`：字段从文件取、harness 落记录、手填 caps 入队且裁决在注册之后、销账；
- `doorkeeper-join`：令牌对/错两支；值守记录写入与迁移（老 doorkeeper.json → doorkeepers/zcode.json，内容不丢）；
- `claim_wake` 过滤：别的部门的唤醒请求原地不动；
- `deliver` 拒投未注册：退回/回答/通知都不再给已删名字落文件，router 日志有一行；
- 删除：按名字归属的文件全清——agents 记录、双向边、caps、wakestate、wake、outbox、inbox、archive、regs 同名项、msgs 同发件人项（含被占用时的重试与残留上报）；asks 留给 TTL；归档请求与 spool 通知就位；
- 复活窗口（已接受）：删除后同名注册（processing 残留或会话重跑）会让 agent 复活——集成测试钉住这个行为，界面上再删一次即净；
- 界面端点：六条路由的正误两路（含防线：错 Host、错令牌、超大、非 JSON）；
- 现有 287 个测试全绿不回归。

**留给操作者（只有界面能做）**：

1. 建一个 agent 全流程：表单→（批准）→约一分钟后部门块里出现新 agent、点开看到欢迎信已进它上下文；
2. 自动档：新会话自己总结仓库并声明了能力项；
3. 建一个 harness：表单→新值守"已就绪"→通讯录出现新部门、标题栏值守健康在走；
4. 删一个 agent：行消失、应用里它的会话进了归档、（恢复会话后）它收到注销通知；
5. 建一个群聊：并群预告正确、群页出现新群与成员权限。

### 验收记录（2026-12-01，实施会话执行）

- **自动部分全过**：全量 `python -m pytest tests/ -q` 最终 388 passed＋121 子测试（基线 287，含终审修复波 5 条），本节"自动（我来做）"各条均有对应测试；端到端集成（tests/test_e2e.py 新增类）把"请求→闸门注入→`register --request`→router 落名→欢迎信与 caps 回执"与"删除→残留投递拒投→复活窗口（再删即净）"在临时根上整链跑通。
- **真机冒烟（2026-12-01，全链通过；数据根为临时目录）**：临时根起 router（心跳正常）→ `wake.gate` 注入文本与 5.1 模板逐字一致 → 操作者在两个真会话里各点了一次 build 模式批准（5.7 预言的"批准不可见、须打开会话"真机复现）→ ①值守代建的 agent 会话：`register --request` 以它自己环境里的会话 ID 注册（smoke3 落名、harness 与说明来自请求文件、请求销账、欢迎信进它收件箱），"自动"档随后自己探索仓库、经 `caps --add` 声明了两条能力项（"link设计答疑""link仓库导览"，模板写 3～8 条、它声明 2 条——条数下限不硬卡）且回执入箱；②值守自登记会话：`doorkeeper-join --harness smokewb --token <令牌>` 写出 `doorkeepers/smokewb.json`（冒烟变体：命令前缀 LINK_DATA 指临时根；跳过 CronCreate 不建真定时任务）。终审整分支评审＋单波修复＋范围性复审全过；分支已并入 main（合并提交 9683b56）。
- 实施分支 `ui-3`（自 main@727991e）：Task 2–12 经"实现＋独立评审"两道门（Task 5 一轮修复循环、Task 6 一次模板裁定）；Task 1 为文档型 spike 不派评审（gate 判定即结论）；Task 13 的评审与整分支终审合并。

## 11. 裁定清单（我的决定，可推翻）

1. 请求目录叫 `requests/`，pending/claimed 两级，销账即删文件；
2. 新命令名：`register --request`、`doorkeeper-join --harness --token`、`request-done <编号>`；
3. "进行中的操作"放通讯录底部横带；部门块内挂起的 agent 请求显示为幽灵行；
4. 自动档说明预填"某某仓库代言人"；能力条数建议 3～8；
5. 表单上限：说明 500 字、能力 20 条；
6. 并群预告为提交前本地计算＋确认；
7. 巡检与唤醒按 harness 过滤、机器维度本期不区分；
8. 注销通知文案："你已注销：agent X 已被操作者删除，你不再是 link 的 agent"；
9. 创建请求不设令牌（会话侧命令本就开放）；harness 自登记必须令牌；
10. 换值守＝手工路径：`doorkeeper --session` 增 `--harness`（默认 zcode）；部门查重严格，创建≠换人，界面不加"重建值守"按钮（预审裁定，2026-11-30）；
11. 删除面含 `outbox/<名>/`；`asks/<编号>` 留给 24 小时 TTL（预审裁定，2026-11-30）；
12. 接受"删除后并发注册复活"的窗口：可见、再删一次即净，不加墓碑（预审裁定，2026-11-30）。
