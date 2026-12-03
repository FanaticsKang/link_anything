# link_anything 可视化界面设计（第五期：重新设计——工作流页、桥接页）

> 2026-12-02。状态：已批准（用户，2026-12-03）。评审：一位"拿着本文去排计划"的工程师（子智能体）通读了全文并对照代码（2026-12-02）——第 2 节的事实逐条核实相符；它指出的一处笔误（验收里的 401 应为 403）与三个口子（冒烟别钉当天的计数、"没人能答"的代答怎么算、旧式提问的话题怎么显示）已按裁定补进 5.4、5.5、7、9、10。
> 排计划时（2026-12-03）在仓库外副本上把全部测试实跑过一遍，顺手更正三处与实现细节有关的出入（已告知用户）：① `qa` 连等回答的问也收，`a`、`ats` 记 `null`（原文"只收成对的"做不到——等回答的问话也要在记录里露面）；② `set_bridge` 中途失败不"原样抛 OSError"，包成 `ops.BridgeControlFailed(outcome, exc)`——接口要按出错的那一步回不同的正文；③ 开关的确认框用页面自己的弹层而不是原生 `confirm`——原生 confirm 的两个按钮没法写成"停用并重启 router"，已确认的草图上本来就是带字的按钮；同时把 500 的三种正文各自对应的话补齐。
> 实施（2026-12-03，分支 `ui-5`，未合并、未推送）：八个任务按《2026-12-03-link-anything-ui-5.md》做完，全量 682 个测试、17 个既有错。执行时比本文多做了两件小事：`link/ui.py` 的模块说明里逐条数 POST 路由、列快照字段的几处文字跟着同步了（加了第十条 POST 与 `bridge` 段之后原文已过时）；计划的几处"Expected"计数勘正了（见计划末尾的"执行记录"）。验收记录见 §9。
> 本文是《2026-12-01-link-anything-ui-4-design.md》（第四期）的增补。前四期机制（快照、令牌、请求状态机、值守代建、防注入、项目归属）除本文注明外一律不变；router、store、wake、bridge 的行为本期一处不改——本期只读它们落下的数据，唯一的写动作是"改桥的开关配置＋重启 router"，走的都是现成函数。
> 用户另有决定（2026-12-02）：`.gitignore` 不加 `.superpowers/`。

## 1. 意图与为什么

用户 2026-12-02 提出重新组织界面（参考 orca.dev），四条：

1. 桥接单独做一页；
2. "群聊"改名**工作流**，中间部分是会话记录；不要显示"系统消息（发给 timer）：[link] 欢迎加入…／你的通道现在是：双向／能力已更新…"这类，显示"main 11-30 21:50 现在几点？／timer 11-30 21:51 现在是 2026 年…"这样的即可；
3. 工作流页右侧有"工作流的排布"——main 和 timer 是一个双向通讯的工作流，就绘制两个框，展示其是双向通讯；
4. main 给 timer 通讯时，main 指向 timer 的箭头亮起，反之亦然。

本轮对话里另定：桥接页**能开关桥**（用户在"只看／能开关"里选了后者，代价已知：点了等于改配置＋重启 router）。

为什么：用户要的是一个不依赖各 harness 自身界面的统一控制台。此前群聊页里一大半是 link 自己发的通知，看不出谁在和谁说话；桥的两个服务身份混在通讯录里像一个部门，桥的状态和开关只能去终端看。本期把"人和人怎么连、话走到哪"摆到明面上，把桥的东西归到一处。

用户上次提过的第 5 条（"新增 agent 时巡检线程也应进入工作状态"）已在别处说清是系统行为，另案处理（create-then-wait），**不在本期**。

## 2. 现状（2026-12-02 查到的事实）

- 页面 `link/static/index.html`（1651 行，单文件）两个页签：通讯录、群聊。`view ∈ {contacts, groups}`，`render()` 按它分派；左栏 `#list` 两个页签共用；右栏三种内容只显示一种：`#pane-empty`、`#pane-agent`、`#pane-group`（上方"成员／权限"两栏文字，下方消息）。
- 消息画法：`from === 'link'` 一律画成"系统消息（发给 X）：正文（时间）"。快照每条消息带 `kind`：link 发的有 `welcome`、`notice`、`bounce`（退回）、`rejection`，以及"没人能答"的 answer（id 形如 `noans-<原消息编号>`，`from: 'link'`，`kind: 'answer'`）；agent 发的有 `msg`、`ask`、`answer`。
- 快照 `groups`：接着线的 agent 连成的一组，`wires` 带方向（`{from, to}`），`messages` 里每条的 `to` 是"持有它的成员"（从收件箱与归档推出来，不是记录字段）；每群最多 200 条（`MAX_MESSAGES`）。没接线的 agent 不在任何群里（`agents[].groups` 为空数组）。
- 页面每 2 秒取一次快照（`POLL_MS = 2000`）；`poll()` 在 `document.hidden` 时直接返回；没有事件流。
- 桥的落盘面：`bridge.json`（`{"workbuddy": true, "port": 8765}`，router 启动时读一次）；服务身份两条记录 `workbuddy`、`workbuddy-gw`（`session_id` 以 `link-bridge-` 开头，`harness: workbuddy`）——它们现在出现在通讯录里（一个 workbuddy 部门）和群聊里（一个群）；问答原文都是 link 消息：ask 在 `workbuddy` 的收件箱／归档（`from: workbuddy-gw`，正文是 `{"conv": 会话 ID, "q": 问题, "ctx": 压缩历史}` JSON；`conv` 就是 ZCode 会话 ID），answer 在 `workbuddy-gw` 的收件箱／归档（`from: workbuddy`，`reply_to` 指向 ask 的编号）；答失败时回的是固定短句 `link.bridge.ERR_CONNECT`／`ERR_SELECTORS`；`bridge-conv.json`（`{<conv>: {title, ts}}`，答成功的话题才有标题）；`log/bridge.log`（一行一条，`YYYY-MM-DD HH:MM:SS 事件…`：认领提问、续问、回答失败、回信字数、桥／网关线程启动、停止收尾）。
- 开关：`link bridge on|off` 改写 `bridge.json`；router 在线时 CLI 提示"需重启 router 生效"——配置只在 `serve()` 启动时读。网关是 router 进程里的线程（`ThreadingHTTPServer`，默认 8765 端口，访问日志已静音；一条空连接——连上不发数据就关——它当空请求关掉，不留日志）。
- 现成函数：`ops.stop_router(store)`（写停止标记等心跳变旧：`not_running`／`stopped`／`still_running`，写标记出错抛 OSError）、`ops.start_router(store)`（`already_running`／`started`／`no_heartbeat`，拉起出错抛 OSError）；`UiServer.start_lock`（同一时刻只许一个请求在拉起 router，取不到回 409）。router 的 `_bridge_conf`／`_bridge_port`／`BRIDGE_CONF_NAME`／`BRIDGE_DEFAULT_PORT` 是宽容读法，cli 已在 import；router 不 import ops，ops import router 不成环。
- 测试钉着页面的几处（`tests/test_ui.py::TestPage`）：正文不得出现 `innerHTML`／`outerHTML`／`insertAdjacentHTML`／`document.write`／`eval(`；`fetch(` 恰好一处；页面里出现的 `/api/…` 路径全在白名单里；`POLL_MS = 2000` 字面量；入口文案里有 `'新建群聊'`、`'这会把这些成员并成一个'`；无外部资源。
- 现场数据（2026-12-02 晚）：agents＝main、timer、workbuddy、workbuddy-gw；边＝main⇄timer、workbuddy-gw⇄workbuddy；main／timer 的归档里 7 条消息中 5 条是 link 的欢迎与通知；桥开着，6 条问答（一个话题 5 问，另一个会话 1 问、答失败）。

## 3. 方案选择（已与用户确认，2026-12-02）

**做法**（用户选定做法一）：

- **做法一：在现有页面上接着长。** 单文件页面＋2 秒轮询的骨架不动；加第三个页签；群聊那一节改成工作流三栏，排布图是页面里现画的矢量图（不引外部库）；桥接页是新的一节，数据由界面服务读盘塞进快照；开关是一条新增的写接口。代价：`index.html` 从 1650 行涨到 2300 行上下，改动的既有代码不到两成，够不上"改过半就重写"。
- 做法二：按页签把页面拆成多个文件重写——要动安全防线（新增取静态文件的路、放宽 CSP）、重钉"单文件／一处 fetch／不拼 HTML"的测试，这一期不值。**用户另记：下一次单独做一次**（见第 8 节）。
- 做法三：轮询换事件推送——标准库的 HTTP 服务是一问一答的老式写法，撑长连接要改底层；2 秒精度够用。

**形状**（草图在浏览器里看过，用户已确认）：工作流页三栏——左工作流列表、中会话记录、右排布图——用户回"对"；桥接页——顶部状态条、左话题、右问答记录、底部最近事件——用户回"ok"。

## 4. 架构（相对第四期的增量）

- **页面** `link/static/index.html`：页签变三个（通讯录｜工作流｜桥接）；`#pane-group` 换成 `#pane-workflow`（标题＋会话记录＋排布图）；新增 `#pane-bridge`；"群聊"的字眼全部改"工作流"。
- **快照** `link/ui.py::snapshot`：顶层加一段 `bridge`；`session_id` 以 `link-bridge-` 开头的记录不再进 `departments` 和 `groups`。其余字段不变。
- **新接口** `POST /api/bridge/toggle`（`ui.py`）→ `ops.set_bridge(store, on)`（`ops.py` 新函数）：改 `bridge.json`，router 在线就停了再拉起。
- **测试**：`tests/test_ui.py`、`tests/test_ops.py` 跟着加与改（第 9 节）。

## 5. 关键机制

### 5.1 页签与三栏

- 页签：通讯录｜工作流｜桥接。`view ∈ {contacts, workflow, bridge}`，三个页签各自记选中项（`picked.contacts` 是 agent 名，`picked.workflow` 是工作流编号，`picked.bridge` 是话题编号＝会话 ID）。
- 左栏照旧三个页签共用，只是各画各的行、各带各的底部按钮：通讯录不变；工作流页是"＋ 新建工作流"；桥接页没有底部按钮，列表上方一行小标题"话题"。
- 右栏四种内容只显示一种：一句提示、agent 详情（通讯录）、工作流（5.2、5.3）、桥接（5.5）。
- "群聊"改叫"工作流"的地方：页签、底部按钮（"＋ 新建工作流"）、建群弹层（标题"新建工作流"、提交键"建工作流"、不足两人的报错、并群预告改成"这会把这些成员并成一个 N 人工作流：…"）、空列表提示"还没有工作流"、agent 详情里"所在的群："改"所在的工作流："。建工作流的行为不变（仍是全员双向，`POST /api/group/create` 一字不改）。
- 通讯录页其余不动。

### 5.2 工作流列表与会话记录

- **列表的每一项**（页面自己算，快照不改）：先是快照里的每个群（顺序照快照），再是没接线的 agent——`departments[].agents` 里 `groups` 为空的——按名字排序跟在后面。没接线的 agent 是"一个人的工作流"：编号就是它的名字，没有箭头。
- **行**：第一行成员名用"、"连接，右端是最后一条消息几天前（不到一天算"今天"，没有消息就空着）；第二行是最后一条**会显示的**消息的前 20 个字，没有就写"还没有消息"；没接线的 agent 第二行写"未接线"。
- **哪些消息显示**：`from` 是 `link` 且 `kind` 是 `welcome` 或 `notice` 的不显示（欢迎信、通道通知、能力变更通知）。其余照旧显示——agent 说的话（`msg`／`ask`／`answer`），以及 link 的 `bounce`、`rejection` 和"没人能答"的 answer（消息没送到的唯一线索，样式沿用现在的"系统消息（发给 X）：正文（时间）"灰字一行）。过滤只在页面上做，快照的 `messages` 原样带着这些消息。
- **右栏中间**：标题是成员名（没接线的 agent 后面跟一句灰字"未接线"），下面是会话记录，贴底、翻上去看旧消息时不拽回去——都沿用现在的消息区。原来群聊上方的"成员／权限"两栏文字撤掉（排布图已经说明了谁连着谁）。快照说"只留了最近 200 条"时，消息区顶上提示"更早的消息没有显示"。

### 5.3 排布图与箭头亮灭

- **位置**：工作流页右栏，宽 400 像素，上方一行小标题"排布"，图在栏里居中。**只看**：框和箭头都不响应点击，不在图上连线、拆线。
- **怎么画**：内联 SVG，全部用 `document.createElementNS` 建节点、`textContent` 写字（页面不得出现 `innerHTML`，测试钉着）。
- **框**：一个成员一个，110×54 的圆角矩形，第一行名字（加粗；超过 12 个字截成"前 11 个字＋…"，完整名字放进 `<title>` 悬停可见），第二行所属项目（灰字；记录里没有项目就不写）。
- **摆法**：一个成员——居中；两个——左右各一（名字小的在左）；三个及以上——按名字排序，从正上方起顺时针均匀摆在一圈上。画布 400×260，等比缩放适配栏宽。成员超过 12 个时不保证框不重叠（现在最多 2 个）。
- **箭头**：接线有几个方向就画几根（快照 `wires` 里的每一条一根），箭头尖在 `to` 那头，两头停在框边上。同一对成员的两个方向并行画两根，各让开 9 像素（名字小的发出的那根靠上／靠左）。
- **三种状态**：
  - 没用过：浅灰（`#d9d9d9`）、2 像素。
  - 留痕：中灰（`#909090`）、2 像素。箭头 a→b 在已载入的会话记录里送过至少一条**会显示的**消息——存在一条消息 `from` 是 a、`to` 里有 b——就是留痕。
  - 亮起：绿（`#07c160`）、3.5 像素、带一圈辉光；一个小圆点顺着箭头从 a 滑到 b（约 0.6 秒）；b 的框边框绿 0.7 秒。亮 **3 秒**（`LIT_MS = 3000`），然后暗成留痕。
- **什么时候亮**：每次取回新快照，拿正在显示的工作流比对上一份快照里没有的消息编号；每条新消息只要**会显示**、`from` 不是 `link`、发出时间在 10 秒内，就把它经过的箭头点亮——`from` 到 `to` 里的每一个成员，且这个方向上确实有接线。一轮里到了几条就一起亮。
- **刚打开页面或刚切到某个工作流**：只按会话记录摆出"留痕"，没有亮的——亮只给新到的消息。
- **标签页在后台时**：不取快照，自然不亮；回到前台后一起到的那批里，只有 10 秒内发出的才闪一下。
- 提问和回答都算消息：main 的提问亮 main→timer，timer 的回答亮 timer→main。

### 5.4 快照的 `bridge` 段（界面服务读盘）

快照顶层多一段，形状固定（字段类型照 `_messages` 的规矩钉死，整份快照永远是合法 JSON）：

```
bridge: {
  configured: bool,      # bridge.json 的 workbuddy 是不是 true（宽容读，同 router._bridge_conf）
  port: int,             # 网关端口：bridge.json 的 port，缺了或不合法按 8765（同 router._bridge_port）
  listening: bool,       # 此刻 127.0.0.1:port 连得上（connect 超时 0.3 秒）；探测出错按 false
  registered: bool,      # workbuddy、workbuddy-gw 两条记录都在注册表里
  topics: [{id, title, titled, ts, asks, answered, failed, waiting, legacy?}],   # 按 ts 倒序；legacy 只有旧式提问那一个话题带（true）
  qa: [{id, conv, q, qts, a, ats, failed, qcut, acut}],                  # 按 qts 升序；等回答的问也收（a、ats 记 null）
  events: [str]          # log/bridge.log 的最后 10 行，原样（去掉行尾换行）
}
```

- **问答从哪来**：ask 取 `workbuddy` 收件箱与归档里 `kind == 'ask'` 的消息，正文按 JSON 读出 `conv`、`q`（读不出 JSON 的是旧语义的普通提问：`conv` 记空串、`q` 记整个正文）；answer 取 `workbuddy-gw` 收件箱与归档里 `kind == 'answer'` 的消息，按 `reply_to` 对到 ask 上（一条 ask 对多条时取时间最晚的那条）。`failed`：回答是 link 发的"没人能答"代答（`from: 'link'`、`kind: 'answer'`，`reply_to` 对得上——桥的身份不在了、接线拆了、能力项没了时提问方拿到的就是它，网关本来就把它当响亮失败原样透传），或正文等于 `link.bridge.ERR_CONNECT` 或 `ERR_SELECTORS`。没对上回答的 ask 是"等回答"（`waiting`）。
- **话题**：问答按 `conv` 归并，一个 conv 一个话题（旧语义的普通提问 `conv` 都是空串，并成固定的一个话题：`id` 记 `"(旧式提问)"`、标题"旧式提问"、带 `legacy: true`——选中键不会是空串）；`title` 取 `bridge-conv.json` 里这个 conv 的 `title`（非空字符串才算，`titled: true`），否则用这个话题第一句问话的前 30 个字（`titled: false`）；`ts` 是这个话题最后一条问话的时间；`asks`／`answered`／`failed`／`waiting` 是计数。
- **上限**：两个身份的收件箱、归档四个目录，**每个只读修改时间最新的 200 个文件**（桥的问答比 agent 之间的消息多得多，不能像群那样每轮全读）；问话正文超过 2000 字、回答正文超过 4000 字就截断（落盘的回答本身最多 32000 字），`qcut`／`acut` 记 true（页面上接一句"（过长，已截）"）。`qa` 最多 200 对。
- **读不出怎么办**：单个消息文件读不出、不是 JSON、形状不对——跳过（同 `_messages`）；`bridge.json`、`bridge-conv.json` 不存在——按默认（关、8765、没有标题），不报错；存在但读不出——按默认，并往 `errors` 里记一项文件名（顶栏的"读不出的记录"会显示）。桥身份从没注册过（目录不存在）——`registered: false`，问答与话题为空，其余照常。
- **`listening` 的探测**：每轮快照对 `127.0.0.1:<port>` 做一次 `socket.create_connection`（超时 0.3 秒），连上立刻关，不发任何数据。对网关那头是一条空请求，静默关掉（见第 2 节）。端口不通、超时、任何 OSError——`false`。实测（2026-12-02，真网关）：连上就关 31 毫秒、桥的日志不留痕；没人听时本机回环要等满超时才返回（约 0.32 秒），所以超时定 0.3 秒——网关没在听时每轮快照多花这 0.3 秒。
- **`events`**：日志不存在是空数组；否则从文件尾读最后 4KB、取最后 10 行（解码不了的字节替换掉；不是从文件开头读起时，落在截断处的不完整第一行丢掉）。
- **桥的常量从哪拿**：`BRIDGE_HARNESS`、`GW_HARNESS`、`ERR_CONNECT`、`ERR_SELECTORS` 取自 `link.bridge`，在这个读盘函数里就近 import（界面进程才 import，钩子热路径不付这份钱）。

### 5.5 桥接页（页面）

- **顶部状态条**："workbuddy 桥"＋一枚状态丸（`configured`：开／关）＋"网关 127.0.0.1:<port> 在听／没在听"（`listening`）＋"最近活动 <MM-DD HH:MM>"（`events` 最后一行开头的 `YYYY-MM-DD HH:MM:SS`，没有就写"—"）；最右边是按钮：开着显示"停用"，关着显示"开启"。
- **配置和实际对不上时多一句**：`configured` 与 `listening` 不一致（多半是终端里改了开关没重启 router），状态条下多一行橙字："开关改过，router 还没重启，现在的状态不算数。"
- **左栏话题**：`topics` 每项一行。第一行标题（`titled: false` 的，标题后面跟灰字"（没起标题）"）；第二行"MM-DD HH:MM · N 问"，有失败的加红字"答失败"，有等回答的加橙字"等回答"。没有话题时一句"还没有问答"。
- **右栏问答记录**：标题是话题标题，下面一行灰字"ZCode 会话 <conv 前 8 位…后 4 位>　⇄　WorkBuddy 话题"（旧式提问那一个话题写"agent 直接经 link ask 提问　⇄　WorkBuddy 话题"）。正文按时间升序，一问一答各一块：问那块头是"问"＋时间，答那块头是"答"＋时间（绿色），回答失败的正文红字；还在等回答的问话后面跟一句橙字"等回答…"。贴底规则同会话记录。
- **底部"最近事件"**：`events` 逐行灰字。
- 没有输入框，不能删话题，不在这里装模型（`link bridge model` 留在终端）。

### 5.6 开关

- **页面上**：点"停用／开启"先弹页面自己的弹层（与建工作流同一副骨架：`buildForm`；不用原生 `confirm`——它的两个按钮写不成下面这句），标题与正文各占一行：
  > 停用 workbuddy 桥？（开启时首句换成"开启 workbuddy 桥？"）
  > ① 开关改了配置，要重启 router 才生效；
  > ② 重启的那几秒里，正在用 workbuddy 模型的会话会断一下；
  > ③ 消息投递暂停几秒，重启后接着投。
  > 按钮：取消 ／ 停用并重启 router（开启时写"开启并重启 router"）。

  确认后 `post('/api/bridge/toggle', {on: <与现在相反>})`。请求在途期间，这个按钮和顶栏的 router 按钮都灰着；回来后按结果在底部提示行留一句（见下），再立刻取一次快照。
- **接口**：`POST /api/bridge/toggle`，请求体是一个 JSON 对象、恰好 `{"on": true}` 或 `{"on": false}`。防线与九条既有 POST 完全一致（Host、路径、令牌依次验过才读请求体；`MAX_BODY` 照旧；回完排空）。请求体不是对象 400 `'请求体不是 JSON 对象'`；`on` 不是布尔 400 `'参数不合法'`。先非阻塞地拿 `start_lock`，拿不到 409 `{'error': 'starting'}`（别处正在拉起 router）；`finally` 里放开。
- **`ops.set_bridge(store, on) -> dict`**：
  1. 照 router 的宽容读法取出配置，改 `workbuddy`；开的时候没有 `port` 就补默认 8765（与 `link bridge on` 写出的一致，已有的 `port` 不动）；`write_json` 写回 `bridge.json`。写不出（OSError）不原样抛：包成 `ops.BridgeControlFailed('write_failed', exc)`（`outcome` 说出在哪一步、`exc` 是原始异常），接口回 500 `'write_failed'`。
  2. router 不在线：不重启，返回 `{'outcome': 'saved'}`（下次启动时生效）。
  3. router 在线：`ops.stop_router`——`still_running` 就返回 `{'outcome': 'still_running'}`（配置已写、router 没停下：等它停下或手动重启后生效）；`not_running`（判完在线到写标记之间它恰好退了——多半是另一个窗口刚停了它）不替操作者重新拉起，返回 `{'outcome': 'saved'}`；OSError 包成 `BridgeControlFailed('stop_failed', exc)`，接口回 500 `'stop_failed'`。
  4. 停下来了：`ops.start_router`——`no_heartbeat` 返回 `{'outcome': 'no_heartbeat'}`（原因照 `/api/router/start` 的先例在终端留一行）；OSError 包成 `BridgeControlFailed('spawn_failed', exc)`，接口回 500 `'spawn_failed'`。
  5. 起来了：`{'outcome': 'restarted'}`。
- **回应**：200 `{'outcome': …}`；出错 500 `{'error': …}`，原因只进终端（`report_state_error`），与其它写接口一致。
- **页面按结果说的话**：`restarted`——"已停用 workbuddy 桥，router 已重启。"；`saved`——"已停用 workbuddy 桥，下次启动 router 时生效。"；`still_running`、以及 500 `'stop_failed'`——"开关已改，但 router 没停下来；等它停下或手动重启后生效。"；`no_heartbeat`、以及 500 `'spawn_failed'`——"开关已改，router 停了但没重新起来；点顶栏的 router 按钮启动，原因看 log/router-stderr.log。"；`starting`——"另一个窗口正在启停 router，稍后再试。"；其余（500 `'write_failed'`、别的非 2xx、网络断了）——"没改成，稍后再试。"（"停用"随动作换成"开启"）。
- **在途时长**：最长约 `ops.STOP_WAIT + ops.START_WAIT` 秒，这条 POST 一直挂着；页面照上面说的把按钮灰着。

### 5.7 桥的服务身份不再进通讯录和工作流

- `snapshot()` 里读完 agent 记录后，把 `session_id` 以 `link-bridge-` 开头（`store.SERVICE_SID_PREFIX`）的记录先滤掉，再推导部门与群。效果：通讯录里那个只有两个服务身份的 workbuddy 部门消失；工作流里那个"群"消失；建工作流的候选名单里没有它们；删不到它们。它们之间的边因为"两端都在注册表里才进群"的既有规矩自然出局。
- 名字重名的防线在服务端：`ops.request_agent` 照旧对着整份注册表查重，页面上看不到这两个名字也占不住它们的名字。
- 桥接页要读的问答，直接按 `link.bridge` 里的两个名字去找目录（5.4），不经快照的 `departments`。

### 5.8 防线（延续）

- GET 还是三条路（`/`、`/api/state`、`/logo/<harness>.png`），CSP 一字不改——内联 SVG、内联样式都在已放开的范围里。
- 新 POST 进 `POST_ROUTES` 与分派表；检查顺序、排空、固定正文、终端一行，全部照旧。
- 页面还是只有一处 `fetch(`，不拼 HTML；页面里出现的 `/api/` 路径全在白名单里（测试的白名单加 `/api/bridge/toggle`）。
- 探测只连 `127.0.0.1` 上配置里写的那个端口，不发数据。

## 6. 数据形状

- 快照：顶层加 `bridge`（5.4）；`departments`、`groups`、`messages` 等字段不变，只是少了桥的服务身份。
- `POST /api/bridge/toggle`：请求 `{"on": bool}`；回应 200 `{"outcome": "restarted" | "saved" | "still_running" | "no_heartbeat"}`，或 400／409／500 `{"error": …}`。
- `bridge.json` 的写法与 `link bridge on|off` 相同：`{"workbuddy": bool, "port": int}`（关的时候已有的 `port` 原样留着）。

## 7. 边界与故障

| 情形 | 表现 |
|---|---|
| 桥从没注册过（两个身份不在注册表里） | `registered: false`，状态条多一句灰字"还没注册"；问答与话题为空；开关照常可用 |
| 终端里改了开关没重启 router | 配置与实际对不上，状态条下有橙字提示（5.5） |
| 点了开关，router 停不下来 | 配置已写；页面提示"没停下来"；再点一次或手动重启后生效 |
| 停下来了，起不来 | 页面提示去点顶栏的 router 按钮；原因在 `log/router-stderr.log` |
| 写不了 `bridge.json` | 500；页面"没改成"；router 没被动过 |
| 两个窗口同时点开关（或一边点开关一边点启动 router） | 后到的 409；页面提示稍后再试 |
| 一边点开关、一边停 router，router 恰好在两者之间退了 | 开关这边按"没重启"回报（`saved`），不替操作者把 router 拉起来 |
| 别的进程恰好占着 8765 端口 | `listening` 误报为真，状态条会对不上地亮橙字；不加判断，接受 |
| 提问方拿到的是 link 的"没人能答"代答 | 算答失败：记录里是红字，计入"答失败" |
| 桥开着但 WorkBuddy 没带调试端口启动 | 网关在听，问话会答失败——记录里是红字；状态条不额外判断 WorkBuddy 在不在（桥自己也要问到才知道） |
| 一轮里到了好几条消息 | 经过的箭头一起亮 |
| 消息是标签页在后台时到的 | 回到前台后，10 秒内发出的才闪 |
| 问答很多 | 每个目录只读最新 200 个文件；更早的问答不显示 |
| 问话或回答特别长 | 截断并标"（过长，已截）" |
| 工作流成员超过 12 个 | 排布图不保证框不重叠；会话记录与列表不受影响 |
| 选中的工作流散了（成员被删、接线变了） | 回到"点左边的一个工作流"的提示，沿用现有规矩 |

## 8. 非目标与后续

**本期不做**：界面上和 agent 说话的输入框（"说"，第一期起就搁置）；在排布图上连线、拆线；拆线与单向接线的表单（仍在终端）；桥接页删话题；轮询换事件推送；把"装模型"搬进页面；页面文件拆分。

**TODO（用户 2026-12-02 记）**：下一次把页面文件 `link/static/index.html` **按功能拆分成多个文件**，用户单独做一次，不并入任何一期；到那时一并处理做法二列的代价（新增取静态文件的路、CSP、重钉"单文件／一处 fetch／不拼 HTML"的测试）。**已于 2026-12-03 拆完**（用户转给我做，见《2026-12-03-link-anything-ui-split-design.md》）。

**已另案**：用户新增 agent 后值守也进入挂等（create-then-wait）。

**沿袭第一期的遗留**：归档很大时轮询变慢（每轮全读归档）；桥的问答目录本期已按"只读最新一批"处理，群的归档仍照旧。

## 9. 验收

**自动化（我来做）**：

- `tests/test_ui.py` 快照：`bridge` 段的形状与计数（话题归并、标题有无、失败、等回答、截断标记）；四个目录各只读最新 200 个文件；桥身份不进 `departments`／`groups`，它们的边不进群；`listening` 真／假各一（临时起一个监听套接字／用一个没人的端口）；`bridge.json` 与 `bridge-conv.json` 缺失不报错、坏了进 `errors`；快照不改盘。
- `tests/test_ui.py` 接口：`/api/bridge/toggle` 的 400／403／409／500／200 各支；令牌与 Host 的拒绝；不带请求体、带错请求体；锁在失败后放开；在 POST_ROUTES 与分派表里。
- `tests/test_ops.py`：`set_bridge` 写出的配置（开补默认端口、关留端口、已有端口不动）、router 不在线不重启、在线时停了再起、`still_running`／`no_heartbeat` 的返回、OSError 在三步各自包成的 `BridgeControlFailed`（`outcome` 说出在哪一步）。启停用 mock，不真起进程。
- `tests/test_ui.py::TestPage`：`'新建群聊'` 改钉 `'新建工作流'`；白名单加 `/api/bridge/toggle`；原有"无外部资源／不拼 HTML／一处 fetch／`POLL_MS = 2000`"照旧要过。
- **页面行为测试**（排计划时补，2026-12-03）：页面里的逻辑光靠钉字符串验不住，加 `tests/test_ui_page.py`——起真的界面服务（`ui.make_server`，临时数据根），在无头 Chrome 里点页签、读 DOM、往收件箱里放消息：工作流页的行（接着线的在前、没接线的在后、预览跳过欢迎信）与会话记录的显示规则；排布图的框、每根接线一根箭头、新消息点亮与 3 秒后暗成留痕、旧消息与 link 的消息不点亮、单向接线只有一根；桥接页的话题行、问答记录（答失败红字、等回答）、状态条与最近事件；开关先弹确认框、取消不发、确认后 POST 并在提示行留话。找不到 Chrome 的机器上整类 skip。
- **真实数据的冒烟**（不碰生产数据）：把生产 `data/` 只读拷到临时目录，用 `LINK_DATA` 指过去起界面，无头浏览器截三张图并查 DOM。断言是结构性的、**不钉当天的计数**（生产数据天天在变）：工作流页里没有欢迎与通知、每根送过消息的箭头是留痕；往拷贝的收件箱里放一条新消息，下一轮快照后对应箭头带上 `lit`、3 秒后变回留痕；桥接页至少列得出话题、答失败的是红字、状态条与最近事件有内容。需要特定状态就往拷贝里造，不指望生产数据刚好长那样。

**留给用户（只有界面里才能做的）**：

1. 真界面三个页签点一遍：通讯录里 workbuddy 部门没了；工作流页形状和草图一致；桥接页有话题、有问答。
2. **开关往返一次**（停用→开启）——这会重启生产 router 两次，所以由用户来点；确认框三句话看得清，提示行的话与结果对得上。

**验收记录（2026-12-03，分支 `ui-5`）**：

- 自动化：全量 `python -m unittest discover -s tests -t .` → `Ran 683 tests`，`FAILED (errors=17)`，17 个全是 `tests/test_bridgegw.py` 的既有错（`_RouterThread.__init__` 在 Python 3.12.9 上盖掉了 `Thread._stop()`，本期不修），此外没有失败。本期新增 35 个测试（`TestSetBridge` 6、快照与接口 14、`TestPage` 3、无头 Chrome 的页面行为测试 12）全绿。
- 真实数据的冒烟（生产 `data/` 只读拷到 `%TEMP%/link-ui5-smoke/data`，用 `ui.make_server` 起界面，无头 Chrome 查 DOM、截图；脚本在仓库外）：20 项结构性断言全过。
  - 通讯录里没有 workbuddy；快照的 `departments`、`groups` 里也没有两个服务身份。
  - 工作流页：选中 main、timer 的工作流，会话记录里只有两个 agent 说过的话（欢迎信、通道与能力通知不再出现）；刚打开没有亮着的箭头，两个方向都送过消息、都是留痕。往拷贝里放一条新消息（main → timer），下一轮快照里对应的箭头亮起、约 3 秒后暗成留痕，会话记录里多出这一条。
  - 桥接页：列得出话题（起了标题的与没起标题的都有）；选中一个，问答的条数（问、答、答失败红字、等回答）与快照逐项对得上；状态条（开关、网关在听、最近活动）与最近事件都有内容。开关只点到确认框：三句话各占一行、按钮写着"停用并重启 router"；点取消后框关上，`bridge.json` 没动。
- 截图与草图的对照：`%TEMP%/link-ui5-smoke/` 里的 `2-workflow.png`、`3-workflow-lit.png`、`4-bridge.png`、`5-bridge-confirm.png`，与 `.superpowers/brainstorm/287072-1796222935/content/` 里用户回"对""ok"的 `workflow-page-v3.html`、`bridge-page.html`（渲染成 `mock-*.png`）形状一致：工作流页三栏、两个框左右各一、两根并行箭头分得开（亮着的那根在上，加粗带辉光）；桥接页四处（状态条、话题、问答、最近事件）齐全，文字没有挤在一起。
- 冒烟里看到、留给用户定的两点：
  - 排布图里的名字与项目名超过 12 个字会截成"前 11 个字＋…"（§5.3）；真实数据里 main、timer 的项目名 `link_anything` 是 13 个字，显示成 `link_anythi…`。框宽 110 像素装得下 16 个字上下，要不要放宽由用户定；本期按 §5.3 不动。
  - 拷贝里的心跳是生产 router 的，拷出来几秒后就旧了，所以冒烟截图的顶栏写着"router 不在线"——那是拷贝的现象，不是生产的现象。
- 终审修复波（2026-12-03，提交 `bb7610f`、`c2bcd49`、文档同步提交）：① 开关后 router 没重新起来时（200 `no_heartbeat`）终端照 `/api/router/start` 的先例留一行原因——本文 §5.6 第 4 步有、计划漏了；② "后台标签页"那条页面测试的桩改成换 `window.request`（原来的换 `window.poll` 不起作用）；③ 桥接页列表上方补"话题"小标题——本文 §5.1 与确认的草图都有、计划漏了；④ `TestPage` 钉住旧式提问的归并字面量。修完全量 683 个测试、17 个既有错。
- 合并与收尾：`main` 快进到 `7aea661`（2026-12-03，本地合并，合并不用重启 router；随后推送 origin）。
- **用户手动验收（2026-12-03）**：
  - 三页签在真界面点过，用户回报"点完了"，没有提出问题。
  - 开关的"停用"方向已在真界面走通：`bridge.json` 变 `{"workbuddy": false, "port": 8765}`、router 停了又起（重启后在线、桥线程日志见"停止收尾"）。**"往返"的后半程（开启）暂不验证**——workbuddy 侧现有问题在另一个 worktree 里修（不在本期范围），桥暂留"关"；修好后补做"开启"方向，结果补记在这里。
  - 排布图 12 字截断**维持不变**（用户 2026-12-03 定）；`test_bridgegw.py` 的 17 个既有错由另一个 worktree 修，不属本期。
  - 上面"留给用户"的两步：第 1 步已完成；第 2 步推迟（见上），完成后补记。

## 10. 裁定清单（我的决定，可推翻）

1. 箭头暗下去的规矩取 C：亮 3 秒后暗成留痕，不回到"没用过"。用户没在三个小图里点选，我告知后按此走。
2. 不显示的只有 `welcome` 和 `notice`；`bounce`、`rejection`、"没人能答"留着。
3. 没接线的 agent 排在有接线的工作流之后，各占一行。
4. 排布图只看；两个横排、三个及以上围一圈；成员超过 12 个不保证不重叠。
5. 桥的服务身份按 `session_id` 前缀 `link-bridge-` 隐藏。
6. "网关在不在听"靠每轮探测端口，不靠"配置开着＋router 在线"推断。
7. 问答的读取上限：每目录最新 200 个文件、`qa` 最多 200 对、问 2000 字、答 4000 字。
8. 开关沿用"重启 router 才生效"，不做热加载；停不下、起不来都如实回报，不自动补救。
9. 确认框的三句话（5.6）；第三句依据是 router 开局恢复 `processing/` 残留的既有行为。
10. `.gitignore` 不加 `.superpowers/`（用户定）。
11. 测试钉子的改动只有两处：`'新建群聊'`→`'新建工作流'`、白名单加 `/api/bridge/toggle`。
12. 页签与元素的 id 怎么改名由实施者定；建工作流走的老接口 `/api/group/create` 不改名。
13. 桥接页左栏没有"＋"；"装模型"不进页面。

评审（预审）指出后我定的，可推翻：

14. link 的"没人能答"代答算这条问答的回答，记答失败（红字），不计入"已答"。
15. 旧语义的普通提问并成一个固定话题（`id: "(旧式提问)"`、`legacy: true`），副题写"agent 直接经 link ask 提问"。
16. 开关过程中 router 恰好在"判在线"之后退了（`stop_router` 回 `not_running`）：不重新拉起，按 `saved` 回报。
17. 日志尾部被截断的不完整第一行丢掉，不原样带出。
18. 别的进程占着 8765 端口时 `listening` 误报为真——接受，不加判断。
19. 冒烟的断言是结构性的，不钉当天的计数；需要的状态往数据拷贝里造。
