# 设计：页面呈现 agent 运行异常（含套餐／配额不可用）

日期：2026-12-14　状态：待批准（2026-12-14 依据真机复现重写：主通道改成读应用日志）

## 1. 意图与为什么

用户的原话：「如果在创建过程中，或者运行过程中一个 agent 没有了套餐，整个 html 没有反应，
你需要让 html 可以给用户呈现 agent 运行的异常，包括套餐过期。」随后明确：**这件事必须能在
跑着的界面里看到**（用户点名的地址是托盘那份界面服务，`http://127.0.0.1:55817/`）。

也就是说：某个 agent 跑不动了（模型／套餐／配额不可用、会话加载不起来、或者建它的时候就没
起来），**页面上什么也看不出来**——联系人还是"活"的、没有待收、进行中的操作也没有一句说明。
要的是：这类事发生时，页面自己就能让人看出来，**并且给出确认过的原因**，而不是含糊的"可能
出问题了"。

## 2. 现状与关键发现（真机复现，2026-12-14）

页面是盘上文件的投影：`ui.snapshot()` 只读 `agents/`、`wakestate/`、`doorkeepers/`、
`requests/`、`archive/` 等，前端每 2 秒轮询 `/api/state`。而失败这件事，从前没有任何一个字节
落在这些地方：

- 「投递被拒」（会话被卸载 `sessionNotFound`、模型不可用 `modelUnavailable`）只出现在**值守
  会话的模型输入里**：link 自己的代码从不调用 `SendToSession`，注入文案只让值守"跳过它，继续
  处理下一个"（`wake.py:205`）。
- 现有信号只有 `wakestate` 的认领计数（连续 3 次 → 「叫不醒」）与部门头的「失联」
  （`wake.patrol_stale`），两者都**说不出原因**。
- 创建请求被认领后**没有任何超时**（`store.claim_requests` 只是把 `pending/` 挪进
  `claimed/`），只有人工「重发／取消」（`contacts.js:317`）。

**2026-12-14 的复现（用户造的一个坏 agent）**：本机新建 `main`，它被挑的模型套餐额度已用光。
盘上留下的全部痕迹是：

| 盘上的东西 | 说明 |
|---|---|
| `requests/claimed/1797230280396-4b7e6b83.json`（14:38） | 创建请求，被认领后**永远躺着**，没有一个字的原因 |
| `preagents/sess_8d1f3550-….json`（14:39） | 新会话的钩子写的预登记标记：**会话起来了、创建提示递进去了**、钩子跑了 |
| 没有 `agents/main.json` | 模型从没调用过 `link register` |

**而原因在 ZCode 自己的日志里，原文俱在**（`~/.zcode/cli/log/zcode-2026-12-14.jsonl`，
按 `sessionId` 定位）：

```
event=model.request.failed   attempt=10  maxAttempts=11  retryable=true
reason=rate_limited          statusCode=429
statusMessage=您本月百炼TokenPlan消费已达个人限额（150037/150000credits），
              2027-01-01 00:00 重置，如有需要请联系管理员调整限额
providerId=account:bigmodel-individual-coding-plan   modelId=GLM-5.4
```

会话的 `turn.started`（拿到创建提示）→ 11 次重试（退避约 30 秒）→ `turn.failed`，整轮约 4
分钟。**所以"套餐过期"是可确认的，连重置时间都在原文里。**

三条邻近通道各自只装一半，别混（都实测过）：

| 通道 | 装了什么 | 缺什么 |
|---|---|---|
| `~/.zcode/cli/log/zcode-<日期>.jsonl` | **失败的 `reason`／`statusCode`／`statusMessage` 原文**，带 `sessionId`／`providerId`／`modelId`／`attempt` | 应用私有格式；一天一个文件，盘上约留 6~7 天 |
| `~/.zcode/v2/coding-plan-cache.json` | 每个套餐 `available`／`unavailable`＋`reason`（账户级） | 只说"有没有资格"——**"有资格但额度用光"它看不出来**（这次就是） |
| `~/.zcode/cli/rollout/model-io-<会话>.jsonl` | **只有成功的调用**（providerId／modelId／attempt／usage） | 失败不进这里 |

## 3. 目标／非目标／反目标

**目标**

- G1：agent 跑不动时，页面**看得见**——联系人行一枚红芯片＋一句原因，详情页一行。
- G2：**拿原因原文当事实说**：从应用日志里读到什么就写什么（`429 rate_limited` ＋提供方那句
  中文原文），不加工、不翻译成猜的结论。
- G3：创建失败（会话起来了但模型没跑、或 `CreateSession` 被拒）也看得见，挂在"进行中的操作"
  那一行上；救法仍是现有的「重发／取消」。
- G4：恢复后异常自己消失，不需要人去点掉。
- G5：**在跑着的那份界面上真能看到**（`127.0.0.1:55817`，即主检出那份代码）——见 §6 的落地步骤。

**非目标**

- 不动投递行为：不改冷却、重试次数、`STUCK_RETRY_SECONDS`，不改唤醒判据，不自动重启会话。
- 不自动取消／自动重发请求：只显示，动手的仍是人。
- 不做页面之外的推送（不推手机、不推飞书）。
- 不做「agent 忙不忙」「回答得对不对」之类的判断。
- **不做主动探测**：日志已经给到确认级的原因，不必再往疑似 agent 的上下文里塞探测信、花它的
  额度（原设计的探测那一整段删掉）。
- 不读 `~/.zcode/cli/db/db.sqlite`（1.4 GB、代价大、收益不明）。

**反目标（做成也算失败）**

- 把推断当事实说：只有日志／值守给出的原文才配叫"确认"；推断必须写成"疑似"。
- 误报成群：人手动打断或换模型的那一轮是 `reason=cancelled`（本次复现第一条就是），必须排除；
  新注册 agent 收到欢迎信后"没干活"也不算异常。
- 页面为了显示原因而变慢：日志是 25 MB/天量级，必须**按字节增量读**，不能每轮全量解析。
- 应用日志读不到（版本变了、被清理了、对面机器读不着）时假装知道：一律退回旧通道（值守报告／
  沉默推断），宁可少报。

## 4. 做法

**做法一：只靠值守报告**（投递当场被拒时让值守记一笔）
精确但只覆盖"值守当场看见的失败"；本次这类（投递被接受、模型随后 429）它一无所知。

**做法二：只靠沉默推断**（「被唤醒后没有动作」＋「创建请求迟迟没完成」）
不需要任何私有格式、值守彻底不干活也照样报；但永远说不出原因，只能给"疑似"。

**做法三：读应用日志当主通道（选定）**
`~/.zcode/cli/log/zcode-<日期>.jsonl` 里按 `sessionId` 拿到失败的 `reason`／`statusCode`／
`statusMessage` 原文 → 写进账 → 页面显示。确认级、带原因、不需要推理、不需要打扰 agent。
代价是吃应用私有格式（版本会变）、只能读到本机的日志（对面那台由对面的 link 读自己的）。

**叠法（选定）**：做法三为主，做法一保留（投递当场被拒时日志里可能什么都没有），做法二降级成
**兜底**（日志读不到／格式变了／对面没在跑 watcher 时至少还能看出"它不干活"）。
两者同时命中时**日志优先**（有原文 > 只有形状）。

## 5. 设计

### 5.1 主通道：应用日志观察器（`link/applog.py`）

跑在**路由器循环**里（`router.py` 每 5 秒一轮，`ask.notify_stuck` 就在那儿），因为它是常驻的、
每台机器各有一份。

- **只读、按字节增量 tail**：`~/.zcode/cli/log/zcode-<YYYY-MM-DD>.jsonl`，跨零点同时看昨天。
  读取位置（每个文件已消费的字节数）记在 link 自己的数据根里（`applog.state.json`），
  下次从那里接着读；文件变小／不见了（被清理、轮转）就从 0 重来。**不做全量解析**。
- **只关心两类事件**（其余一律丢）：
  - `model.request.failed` / `model.network.failed`：带 `reason`／`statusCode`／`statusMessage`
  - `turn.failed`：这一轮彻底失败（重试到 `maxAttempts` 之后）
- **只关心认识的会话**：`sessionId` 是某个 agent 的 `session_id`，或者是某个待完成创建请求
  对应的新会话（§5.2）。别的会话（值守自己、人在用的会话）一概不管。
- **原因映射**（把 `reason`＋`statusCode`＋`statusMessage` 归一成一句给人看的话）：

  | reason／statusCode | 页面上的话 |
  |---|---|
  | `rate_limited`／429（原文含"限额""额度""quota"等） | `套餐／额度用尽：<statusMessage 原文>` |
  | `auth`／`forbidden`／401／403 | `凭据或权限被拒：<原文>` |
  | `cancelled` | **不报**（人手动打断／换模型） |
  | 其它 | `<reason>（HTTP <statusCode>）：<原文>` |

  `<原文>` 截断到 `REASON_MAX`（200 字符）。原文是提供方的话，可能很长（本次 60 字），照抄。
- **同一条失败只记一次**：同一会话同一 `reason`＋`statusMessage` 在窗口内重复（11 次重试）
  只写一笔，`ts` 取第一条。

### 5.2 会话怎么对上 agent／请求

- **运行中的 agent**：`agents/<名字>.json` 里有 `session_id`，直接对上。
- **创建中的 agent**：请求被认领后、新会话还没注册时，`agents/` 里没有它的记录。对上靠
  `preagents/<会话 ID>.json` —— 那是新会话的钩子在 `UserPromptSubmit` 时写的标记
  （`cli.py` 的 `_mark_preagent`）。**给这个标记补一个字段 `request: <请求编号>`**：钩子手里
  就是那句创建提示，编号在 `register --request <编号>` 里，按固定模板取即可（模板是 link 自己
  的，受控）。于是：一个 `kind='agent'` 的请求编号，能精确指到它的新会话；那个会话在日志里
  报错而它始终没注册 → 这笔失败就挂在这个请求上。
- 标记里没有 `request` 字段的旧标记（升级前写的）按对不上处理：宁可少报。
- 请求已完成（注册成了、或人取消了）：请求记录从 `requests/` 里消失，账跟着不显示（§5.5）。

### 5.3 兜底之一：值守报告（保留）

值守当场看见投递被拒时记一笔。命令 `link wake-fail --name <agent 名> --reason <原文>`：
身份必须是**登记过的值守**（同 `wake-wait` 的纪律，部门由会话 ID 反查，不接受 `--dept`），
agent 必须是本部门的合法记录；原因去空白、去控制字符、截 200 字符。注入文案在
`DELIVER_CHECKS` 末尾加一条（名单段与挂等段共用，`tests/test_wake.py` 两处字面量一起改）。

### 5.4 兜底之二：沉默推断（降级为兜底，不做探测）

新模块里的纯函数（可并入 `applog.py` 或独立 `anomaly.py`）：

- **R1「被唤醒后没有动作」**：`archive/wake/<名字>.json`（认领过的唤醒请求，一个 agent 一个
  文件、同名覆盖）的 `ts` 起 `SILENT_SECONDS`（300 秒）内零工具活动。两个可观察形状分开写：
  `last_seen <= ts_wake`＝「信投不进去／会话加载不起来」；`last_seen > ts_wake` 且
  `last_tool <= ts_wake`＝「钩子跑了但模型没出活」。
  - "这一轮有没有实质消息"（避免新注册 agent 因欢迎信被误报）由 `wake.sweep` 写请求时算成
    一个布尔 `substantial` 随记录归档（有一封信的 `kind` 不在 `{welcome, notice}` 里即为真；
    读不出／不成形的按真算）。不能事后翻 `archive/<名字>/`：触发唤醒的那封信 `ts` 必然早于
    `ts_wake`（信先到、巡检才写请求），时间窗挑不准。
  - 跨机时间一律补差（比照 `wake.patrol_stale` 的 `clock_offset`），否则阈值会被时钟差吃掉。
- **R2「创建请求迟迟没有完成」**：`kind` 是 `agent`／`archive` 的请求，`now - ts > SILENT_SECONDS`
  且仍在 `requests/pending/` 或 `requests/claimed/`。用请求自己的 `ts`，不加新字段。
- 需要一个新的原始事实 `last_tool`（只在 `PostToolUse` 写）：`last_seen`／`last_poll` 在
  `UserPromptSubmit` 就会更新，那一刻模型还没跑——静默死亡时它们恰恰是新鲜的。写法：
  `store.heartbeat(name, tool=False)`，`tool=True` 时**一次读改写写两个字段**；调用点在
  `cli.py:227`（在事件分支之前），按 `event == 'PostToolUse'` 传参；`sync.py:469` 的合并键表
  加上 `'last_tool'`（对面 agent 靠它到中心）。
- 日志读到过的会话，其 R1 不再重复报（日志优先）。

### 5.5 账、形状、清除

一本账：**`doorkeepers/<部门 ID>.json` 里的 `failed` 映射**，走
`store.update_harness_doorkeeper(dept, failed=…)`（持锁读改写，只动这一个键）。写它的人是
**跑在这台机器上的路由器**（本机部门＝中心自己；对面部门＝对面的路由器写它自己的那份，随现有
同步路径回中心）。不写 `requests/`：`store.update_request` 只认 harness 类、只找
`requests/pending/`（`store.py:949-974`），而 `requests/claimed/` 在同步表里是"对面是正本、
中心只收"（`sync.py:44-45`）——写进去不是抛错就是被覆盖。

```
"failed": {
  "1797230280396-4b7e6b83": {"kind": "request", "source": "applog",
                             "reason": "套餐／额度用尽：您本月百炼TokenPlan消费已达…",
                             "ts": <浮点时刻>},
  "timer":                  {"kind": "agent", "source": "doorkeeper",
                             "reason": "modelUnavailable", "ts": <浮点时刻>}
}
```

快照里每个 agent 或请求行拿到的形状：

```
"anomaly": null |
  {"text": "<一句原因>", "ts": <浮点时刻>,
   "kind": "reported" | "inferred" | "applog"}     // 页面前缀分别：值守报告／疑似／异常
```

清除（**读时过滤，没有删除者**；写账时顺手丢掉已过期条目，控制文件体积）：

- agent 类：`ts` 之后出现工具活动（`last_tool > ts`），或 `ts` 超过 `ANOMALY_TTL`（24 小时）。
- 请求类：那条编号从 `requests/`（pending＋claimed）里消失了——注册成功或人取消都会，账跟着
  不再显示。**重发不清原因**（`store.resend_request` 只是把 `claimed/` 挪回 `pending/`、内容
  一字不动，`store.py:996-1016`）：上一次失败的原因仍是关于它的最新信息；真成了它才消失。
- 多种来源同时命中：`applog` > `doorkeeper` > `inferred`。

### 5.6 页面

`ui.snapshot()`：每个 agent 多一个 `anomaly` 键（§5.5）；每个请求行多 `failed`／`note`。
其余键与顺序不动。呈现沿用「传送失败」的既有视觉语言（红芯片＋一行原因文字）：

```
通讯录 · zcode 部门                                  [异常 1]
  ┌──────────────────────────────────────────────────────────┐
  │ timer  →  main            [叫不醒] [异常]                   │
  │   报时                            最近活动 3 天前           │
  │   值守报告：modelUnavailable                                │
  └──────────────────────────────────────────────────────────┘
  ┄ 进行中的操作 ┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄
  │ 创建 agent main · zcode      [创建失败]     [重发] [取消]  │
  │   异常：套餐／额度用尽：您本月百炼TokenPlan消费已达个人限额   │
  │        （150037/150000credits），2027-01-01 00:00 重置…     │
```

- 联系人行：`agent.stuck` 那枚芯片旁再加 `异常`（红色，复用 `chip('stuck', …)` 样式），
  描述行下方加一句红色原因文字。
- 详情页：`叫不醒` 那行下面加 `运行异常：<原因>（<相对时间>）`。
- 部门头：`失联` 芯片旁加 `异常 N`（本部门异常 agent 数），0 时不显示。
- 操作行与 ghost 行：有账时加红芯片 `创建失败`＋原因一行；`resend.disabled` 仍只看"是不是
  `claimed`"（`contacts.js::buildOpRow`）——有账不解禁：`store.resend_request` 只把 `claimed/`
  挪回 `pending/`，对 `pending` 的请求点下去只会 404，按钮不能指着一个只会失败的操作。

### 5.7 常量

| 名字 | 值 | 用途 | 落点 |
|------|----|------|------|
| `LOG_DIR` | `~/.zcode/cli/log` | 应用日志目录（可用环境变量覆盖，测试用） | `link/applog.py` |
| `REASON_MAX` | 200 | 原因截断长度 | `link/applog.py` |
| `ANOMALY_TTL` | 86400.0 | 账最长存活（抄 `transfer.FAILED_TTL`） | `link/anomaly.py` |
| `SILENT_SECONDS` | 300.0 | 兜底推断的沉默阈值 | `link/anomaly.py` |

## 6. 落地到"跑着的那个界面"（用户点名的那一步）

- 界面服务与 router 跑的是**主检出那份代码**（`C:\Users\kang\Documents\project\link_anything`，
  实测：`tray` PID 23500＋`serve` PID 5344，今天 09:05 起）。静态文件每次请求现读盘
  （`ui._static` 里 `read_bytes()`），所以**前端改动刷新即可见**；快照是 Python 算的，
  **改完要重启托盘与 router**——按现行规矩由用户自己的终端跑项目根 `start.cmd`（会话里拉起的
  常驻进程会被 ZCode 退出带走）。
- 所以顺序是：改动落在工作树的分支上 → 测试全绿 → 合进 main → 用户重启一次托盘 → 在
  `127.0.0.1:55817` 上看验收。

## 7. 验收（以真机复现为夹具）

现成的夹具就是 2026-12-14 那个坏掉的 `main`：请求 `1797230280396-4b7e6b83` 还躺在
`requests/claimed/`，它的会话在日志里留着 429 与中文原文。验收：

1. 重启后打开 `127.0.0.1:55817`，**"进行中的操作"那一行显示 `创建失败` 与那句 429 原文**
   （不重启、不重新造一个坏 agent）。
2. 新建一个坏模型会话运行，页面在它失败后的下一轮（≤5 秒）出现 `异常：套餐／额度用尽…`。
3. 把它的模型换成好的、让它出活 → 异常自己消失。
4. 人手动打断／换模型那种 `cancelled` 一轮**不产生**异常。
5. 单元测试：日志增量读取（跨零点、文件被清理、坏行跳过）、事件筛选、原因映射（含 `cancelled`
   被排除）、会话→agent／请求的对应（含标记缺 `request` 字段就少报）、账的写入与读时清除、
   快照新字段、前端在 `tests/uichrome.py` 的 `UiChromeCase`（`open_ui`／`texts`／`wait`）里断言
   新芯片与原因行。

## 8. 我的裁定（供核对）

1. **主通道＝读应用日志**（用户提交了真机复现、并要求"必须能在界面里显示出来"）。
2. **不做主动探测**：日志已给确认级原因，不值得再花 agent 的额度去戳它。
3. **一本账放 `doorkeepers/<部门>.json` 的 `failed`**：不放 `wakestate/`（会被
   `clear_wake_state` 删）、不放 `requests/`（写不进、且归属是"对面正本"）。
4. **创建失败挂在请求编号上**（`preagents` 标记补 `request` 字段做对应），运行失败挂在 agent 名上。
5. **原因照抄提供方原文**（截 200 字符），只做最小归类（额度／凭据），不翻译。
6. **`cancelled` 不报**；重复重试只记一笔。
7. **时间一律补差**（跨机），不拿两边的钟直接相减。
8. **兜底保留但不打扰**：值守报告＋沉默推断，均低于日志的优先级。
9. **不动投递行为、冷却常数与 `requests/` 的归属**。
10. **落地要重启**（Python 在内存里），前端改动刷新即见；重启由用户在终端做。
