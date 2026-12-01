# link_anything 可视化界面设计（第一期：只看）

> 2026-11-29。状态：已批准（用户，2026-11-29）。
> 第二期的增补见《2026-11-30-link-anything-ui-2-design.md》（已批准，2026-11-30）。本文里的“只看不操作”“只读”“只接受 GET”“只有两个路径”从第二期起以它为准。
> 第三期的增补见 docs/superpowers/specs/2026-11-30-link-anything-ui-3-design.md（已批准，2026-11-30）：创建与删除（建 harness/agent/群聊、删 agent）。
> 本文是《2026-11-28-link-anything-design.md》的增补：解禁其第 2 节非目标中的“网页界面”，范围仅限本文的第一期（只看）；“MCP 封装”仍是非目标。盲发、拓扑即管道、操作者防线等设计不变，router、store、wake 的行为不变。
> 需同步：批准后把《2026-11-28-link-anything-design.md》第 2 节的“网页界面”移出非目标，指向本文。

## 1. 意图与为什么

给操作者一个像通讯软件的控制台：一页**通讯录**，一页**群聊**。

- 通讯录按 harness 分组列出全部 agent。harness 就是部门，一一对应，每个 harness 只有一个值守（doorkeeper）；每个 harness 块的标题栏显示它那个值守的健康状况。
- 群聊页里，接着线的 agent 是一个群。群页面列出成员与权限（权限就是接线：谁能发给谁，单向还是双向），以及成员之间的聊天记录。

为什么现在：

- 操作者现在只有三条文本命令（`agents`、`graph`、`status`），看不到消息。没有任何一条命令能看消息内容，ZCode 的聊天界面上也看不到钩子注入的消息（见《2026-11-28-link-anything-auto-wake-design.md》第 8 节 F12），想看得去翻 `data/archive/` 里的文件。
- 以后 harness 和电脑会多起来（zcode、chatgpt；本机、远端）。操作者需要一个统一的地方看全局，而不是进每个 harness 自己的界面。

第一期的边界：**只看不操作**（第二期起以增补为准）。发送、接线都不做，随功能迭代再加（见第 9 节）。

## 2. 现状（界面要读的数据，全部现成）

| 数据 | 在哪 | 界面怎么用 |
|---|---|---|
| agent 记录 | `data/agents/<名>.json`：name、session_id、machine、desc、enrolled_at、last_seen、last_poll | 通讯录的每一行 |
| 接线 | `data/edges/<from>__<to>.json`，一个方向一个文件 | 导出群与权限 |
| 待收消息 | `data/inbox/<名>/*.json` | 待收数；聊天记录里标“待收” |
| 已收消息 | `data/archive/<名>/*.json` | 聊天记录 |
| 值守登记 | `data/doorkeeper.json`（单个）：session_id、ts、wait_started、last_patrol | harness 标题栏 |
| 唤醒重试状态 | `data/wakestate/<名>.json` | “叫不醒”标记 |
| router 心跳 | `data/router.heartbeat` | router 在不在线 |

三条现状要说明：

- **记录里没有 harness 字段，值守只有一份。** 第一期的推导规则见 5.1，不改任何记录。
- **消息没有中央流水。** 发送方自己不留底，一条消息只存在于收件方的收件箱或归档里。router 不在线时，还没投递的消息留在队列里，界面上看不到它们（它们还没到任何人的收件箱）。
- **被退回的消息原文不留存。** 退回通知里只有原因和原消息编号。界面上看不到被退回的消息说了什么，这是既有的缺口，不在本文范围。

现场遗留：`data/` 里还有测试用的 agent `main` 与 `B`（互接着线），界面上会照常显示为第二个群。目前没有注销命令，要让它们消失只能删记录文件；不在本文范围。

## 3. 方案选择（已与用户确认）

**选定：本地网页。** 新命令 `link ui` 用 Python 标准库的 http 模块起一个小服务，只监听 127.0.0.1，启动后打开浏览器；页面定时向服务要一份快照，服务直接读 `data/`。用户确认的理由：界面要不分平台（Windows、macOS、Linux 的浏览器显示一致，不依赖 tkinter 这类可选组件），并且以后能顺着同一条路加发送、接线。

被否的备选：

- **本机窗口（tkinter）**：没有端口、不需要令牌，但样子陈旧，聊天记录和分组要逐笔绘制，以后加输入框、点着接线都比网页费事；很多 Linux 发行版的 Python 默认不带它。
- **静态快照（`link export` 生成一个 HTML 文件）**：最省事，但不是实时的，刷新要重新生成；以后要发送、接线得推倒重来。
- **做进 ZCode 里（插件或 MCP App）**：那是 agent 所在的环境，会把拓扑摆到 agent 眼前，违背操作者防线；而且需要 node。直接排除。

## 4. 架构

```
操作者终端                      浏览器
  link ui ──▶ link/ui.py        页面 link/static/index.html
    生成令牌、起服务              每两秒 ──▶ GET /api/state（带令牌）
    只监听 127.0.0.1             渲染通讯录 / 群聊
    打印地址、打开浏览器             │
         │                        ▼
         └── 只读 data/ ◀── snapshot(store)：读文件，不改名、不删除、不持锁
```

| 组件 | 职责 |
|---|---|
| `link/ui.py`（新增） | `snapshot(store)`：把 `data/` 组装成一份 JSON 快照（纯读）。`make_server(...)`：起 http 服务，只处理两个请求：页面本身和 `/api/state`，其余一律拒绝（第二期起以增补为准） |
| `link/static/index.html`（新增） | 单个文件，HTML、CSS、JS 都在里面，不引用任何外部资源 |
| `link/cli.py`（改） | 加操作者命令 `ui`；`operator_cmds` 加一项 |
| `tests/test_ui.py`（新增） | 快照、服务与防线的单元测试 |

界面是**独立于 router 的进程**（我的决定，可推翻），由操作者想看的时候在自己的终端启动，Ctrl+C 停止。不并入 `link serve`：router 是消息通路的关键路径，界面的启停、崩溃都不能影响它。

## 5. 关键机制

**5.1 通讯录：按 harness 分组（我的决定，可推翻）**

- 一个 agent 的 harness 取记录里的 `harness` 字段；没有这个字段就算 `zcode`——现在只有这一种 harness，记录里还没有这个字段。以后注册时写上这个字段，界面不用改。
- 值守记录现在只有一份（`doorkeeper.json`），第一期把它算作 `zcode` 这个 harness 的值守。以后值守多了，按 harness 对应。
- 每个 harness 块的标题栏：harness 名、agent 数、值守健康——未登记，或最近一次巡检是多久前；超过 10 分钟没有巡检标“失联”（判定沿用 `wake.patrol_stale`，阈值不变）。
- 每个 agent 一行：名字、能力描述、通道方向（只能发、只能收、双向、未接线）、待收数、最近活动是多久前、是否“叫不醒”（沿用 `wake.stuck`）。点开后看详情：以上各项，加会话 ID、注册时间、所在的群。
- harness 块按名字排序，块内 agent 按名字排序。
- 电脑不占层级，第一期也不显示。
- 页面角落显示 router 在不在线。

```
┌──────────────┬─────────────────────────────────────────┐
│ 通讯录  群聊  │ router：在线                    刷新：2 秒前 │
├──────────────┼─────────────────────────────────────────┤
│ zcode（2）    │ A                                        │
│ 值守：最近巡检  │   能力：验收提问方                          │
│ 3 秒前        │   通道：双向    待收：0    最近活动：5 分钟前   │
│  A  双向      │   会话 ID：sess_cd48…   所在的群：A、C       │
│  C  双向      │                                          │
└──────────────┴─────────────────────────────────────────┘
```

**5.2 群：由接线导出（我的决定，可推翻）**

- 把 agent 当点、接线当线（不分方向），连在一起的一组 agent 就是一个群。A ⇄ C 是一个群 {A、C}；A → B、A → C 也是一个群 {A、B、C}，权限是 A 只能发，B 和 C 只能收。没有接线的 agent 不属于任何群，只出现在通讯录里。
- 群可以跨 harness。
- 群页面：上方是成员与权限——每个成员，以及每一根线的方向；下方是聊天记录。

```
群聊 › A、C
  成员与权限
    A ⇄ C
  ─────────────────────────────────
  A  11-29 10:02   现在几点？
  C  11-29 10:03   10 点 02 分
  A  11-29 10:03   收到
  ─────────────────────────────────
  系统消息（发给 C）：你的通道现在是：双向（11-29 09:58）
```

**5.3 聊天记录：从成员的收件箱与归档拼出来（我的决定，可推翻）**

- 一个群的记录 = 它所有成员的收件箱和归档里的全部消息，按消息编号去重（一条消息发给几个人，每人那里一份），按时间排序。
- 这个拼法是完整的：成员发出去的消息只会到达和自己连着的人，也就是同群的人。
- 每条消息显示：谁发的、什么时候、内容。还在收件箱里、收件方没收走的，标“待收”。
- 中心发来的控制消息（欢迎、通道通知、退回、注册被拒；`from` 是 `link`）显示为灰色的系统消息，标明是发给哪个成员的。
- 每个群只返回最近 200 条（常数可调），页面上注明“只显示最近 200 条”。
- 消息内容一律当纯文本显示，不当 HTML 渲染。

**5.4 只读的保证**

- 界面进程只调用读文件的函数，绝不调用收取类函数（`poll_inbox`、`poll_spool`、`claim*`）——它们会把消息从收件箱挪走。待收的消息必须留在收件箱里，等 agent 自己收取。
- 读的时候不持目录锁：锁是给“收取”做互斥用的，界面只读不需要。
- 文件正在被别人写、挪走时读不到，就当它不存在，下一轮刷新再看。

**5.5 刷新（我的决定，可推翻）**

- 页面每 2 秒请求一次 `/api/state`（常数可调，不进紧循环，沿用主设计约束 4）。标签页不在前台时暂停。
- 请求失败（比如服务停了）时页面上显示“连接断开”，恢复后自动继续。
- 服务每次请求都现读文件。这个规模（几个 agent、几十个文件）下开销可以忽略。

**5.6 操作者防线：令牌（我的决定，可推翻）**

操作者命令现在靠“检测到 `ZCODE_SESSION_ID` 就拒绝”来防 agent。网页一开就是一个本地端口，而每个 agent 都有 shell。所以：

- `link ui` 是操作者命令，在 zcode 会话内执行一律拒绝（退出 2），和现有操作者命令一样；
- 启动时用 `secrets` 生成一个随机令牌，只存在服务进程的内存里，不写任何文件；
- 地址形如 `http://127.0.0.1:<端口>/#token=<令牌>`。令牌放在 `#` 后面，浏览器不会把它发给服务，也不会出现在请求头里；页面脚本读出来存进 `sessionStorage`，之后每次请求放在 `Authorization` 头里；
- `/api/state` 没带令牌或令牌不对，一律 403；`Host` 头不是本机地址的也 403；
- 重复的 `Host` 头或 `Authorization` 头一律 403；不能用空令牌构造服务；
- 只接受 GET；只提供两个路径：`/`（页面本身，不含任何数据）和 `/api/state`（第二期起以增补为准）。其余一律 404，没有目录列表；
- 不返回任何 CORS 头；页面响应带 `Cache-Control: no-store` 和内容安全策略（CSP）头。

这样 agent 知道端口也没用，防护水平和现在命令行的防线持平——agent 直接去读 `data/` 里的文件本来就不在防护范围内（主设计第 7 节已接受）。

**5.7 代码约束**

- 纯 Python 标准库，不引入第三方包；页面不引用 CDN、不需要构建步骤、不需要 node（主设计约束 2、5）。
- 新代码不写死任何绝对路径：页面文件的位置由 `ui.py` 自己的位置推出，数据根沿用 `LINK_DATA` 覆盖规则（我的决定）。
- 语法保持在 Python 3.10 可用：远端 171docker 容器里是 3.10，本机是 3.12（我的决定）。
- 页面里的中文用全角标点，列举项分行、左对齐（用户的 HTML 生成规则）。

## 6. 性质

- **不改管道**：router、store、wake 的行为一行不变；`agents`、`graph`、`status` 的输出不变。
- **只读**：界面运行期间，`data/` 下任何文件的内容和位置不被界面改动（第二期起以增补为准）。
- **agent 拿不到**：没有令牌就问不出任何数据；令牌不出现在任何文件里。
- **离线**：断网可用。
- **坏数据不拖垮页面**：一个读不出的 agent 记录，在页面上报成一行错误（“读不出的记录：agents/X.json”），其余照常显示。单次快照出错时接口返回 500 和一句说明，页面显示“读取失败”，下一轮重试。
- **可移植**：页面不分平台。

## 7. 命令面增量

| 谁 | 命令 | 作用 |
|---|---|---|
| 操作者 | `ui [--port <端口>]` | 起界面服务（前台，Ctrl+C 停止）：生成令牌，监听 127.0.0.1，打印带令牌的地址并打开浏览器。`--port` 省略时自动挑一个空闲端口 |

PowerShell 里照旧要以 `&` 开头调用 python。

`--port` 必须在 0 到 65535 之间（0 表示自动）；80 会被拒绝并说明原因。

## 8. 验收标准

1. 操作者终端执行 `link ui`：打印带令牌的本机地址并打开浏览器，页面显示数据；在 zcode 会话内执行被拒绝（退出 2）。
2. 通讯录页：按 harness 分组列出全部 agent。zcode 块的标题栏显示值守健康（未登记，或最近巡检是多久前，超过 10 分钟标“失联”）；每个 agent 显示名字、能力描述、通道方向、待收数、最近活动、是否“叫不醒”。
3. 群聊页：列出由接线导出的群；点开 A、C 的群，显示成员、权限（A → C、C → A）和聊天记录（谁、何时、说了什么），按时间排序；控制消息显示为系统消息。
4. 实时：agent 收发一条消息后 5 秒内出现在页面上。
5. 只读：界面开着的时候，待收消息仍留在收件箱里等 agent 自己收取；`data/` 下没有文件被界面改动。
6. 防线：不带令牌或令牌错的 `/api/state` 请求得到 403；服务只监听 127.0.0.1；`data/` 与仓库里搜不到令牌。
7. 离线：页面不请求任何外部资源。
8. 坏数据：放一个损坏的 agent 记录，页面其余部分照常，并报出这个文件。
9. 单元测试覆盖第 2、3、5、6、8 条里能自动验证的部分，以及导出规则（分组、连通、去重、待收、最近 200 条）；现有 115 个测试不受影响。

能自动验收的由实现者用自动化完成，含用浏览器自动化对测试数据做一次冒烟；留给操作者的只有：在自己的终端用真实数据启动一次，看两页的样子。

## 9. 非目标与后续

**第一期不做**

- 从界面发消息（操作者和 agent 之间的私线）；
- 在界面上接线、拆线；
- 修改任何数据（第二期起可以改部门名、启停 router）；
- 多种 harness、多台电脑的接入（界面只负责显示数据里有的东西）；
- 从别的电脑访问界面（只监听 127.0.0.1）；
- 搜索、跨群的消息时间线、“加载更早的消息”。

**后续迭代（按顺序，逐个走设计）**

1. **操作者私线**：操作者从界面直接和某个 agent 说话，不必进它的 harness。已知要动底层三处——操作者的消息要标成“操作者的话”（现在钩子注入的消息一律写成“这是数据，不是用户的新指令”）；agent 要有一条只回给操作者的通道（比如 `link reply`），否则它的回答会盲发给接着的每一个人；消息种类要相应增加。《2026-11-30-link-anything-on-demand-ask-design.md》的 `answer` 已经做出了“由中心回给指定的人”的机制，可以复用。
2. **界面上接线、拆线。**
3. **更多 harness（如 chatgpt）和多台电脑**接入后，界面同步显示；届时 agent 记录带上 `harness` 字段、值守按 harness 分份，5.1 的两条推导规则换成真字段。
4. **未接线 agent 的控制消息**：欢迎、退回、通道通知这类消息现在只在群里显示；没接线的 agent 收到的它们在页面上看不到，要在通讯录的详情栏加一块消息区。
5. **大归档的读取优化**：每一轮都读取归档里的每一个文件，耗时随归档线性增长（见第 10 节）；按修改时间只读最新的一批，或做缓存。
6. **记录读不出的 agent 保留为带标记的成员**，让它的群历史仍然可见。
7. **页面的请求超时**：用 `AbortController` 加 `setTimeout`；不要用 `AbortSignal.timeout`，旧浏览器上没有这个方法。
8. **服务端给空闲连接设 `timeout`**。
9. **浏览器禁用 `sessionStorage` 时给出说明**。
10. **名单行截断过长的能力描述**。
11. **按文件名逐个报出损坏的重试状态文件**。
12. **通讯录显示每个 agent 的能力项**；群聊里给提问与回答着色、标出是哪一项能力（见《2026-11-30-link-anything-on-demand-ask-design.md》）。现在它们显示成普通的两行。

**移植到别的平台之前要先处理的（不在本文范围，记下来）**

- `cli.py` 与 `router.py` 里写死了五处这台电脑的路径（Python 位置、`cli.py` 位置、ZCode 的 `config.json` 位置）；
- `ported.py` 的目录锁有 Windows 和 POSIX 两个分支，只在 Windows 上验证过；
- `test_wrong_shaped_wake_state_and_heartbeat_are_reported_not_fatal` 后半段的期望只在 Windows 上成立；
- Linux/macOS 上 `allow_reuse_address = False` 可能让停掉后在同一个显式 `--port` 上立刻重启撞上 TIME_WAIT。

## 10. 风险

| 风险 | 对策 |
|---|---|
| 令牌泄露给 agent | 令牌只在内存、终端和浏览器里；能接触终端或浏览器存储的进程本来就能直接读 `data/`，属已接受的缺口。默认浏览器原本没在运行时，它是带着完整地址被启动的，令牌在该浏览器进程存活期间可以从它的命令行里读到——属于同一类已接受的缺口 |
| 归档很大，轮询变慢 | 每群只返回最近 200 条——它只限制响应的条数。每轮仍要读取归档里的每个文件，约 0.14 毫秒一个文件（实测 1000 个文件约 136 毫秒，20000 个约 2.75 秒一份快照），一个群里归档超过约 14000 个文件后轮询就追不上 2 秒一轮。解决办法（按修改时间只读最新的一批，或做缓存）列入第 9 节后续迭代 |
| 端口被占用 | 默认自动挑空闲端口 |
| 读文件撞上别的进程写、挪 | 写入本来就是“写临时文件再改名”，读不到就跳过；下一轮刷新补上 |
| agent 发来的文字被当成 HTML 执行 | 一律按纯文本插入；加 CSP 头 |
| 浏览器缓存旧页面 | 响应带 `Cache-Control: no-store` |

## 11. 留给实现者

- 页面的配色、字体、间距，以及“类似微信”的细节：左栏放两个页签和名单，右栏放选中项的内容；通讯录是默认页。群列表每行显示什么（建议带最后一条消息的预览）由实现者定。
- 快照 JSON 的字段命名（本文只规定了内容，没有规定名字）。
- 相对时间的写法（“3 秒前”“5 分钟前”）与时间的显示格式。
- 系统消息的措辞与样式。
- 测试代码的组织方式。

## 12. 验收记录

2026-11-29，实现者在第四个任务里用自动化验收，逐条对应第 8 节。断言名在 `tests/test_ui.py` 与 `tests/test_cli.py` 里；截图是浏览器自动化对测试数据（临时目录里的夹具）截的，放在仓库外的临时目录 `link-smoke-2DhHWf/shots/`，不入库。评审后的修复轮在 2026-11-30 复验，那一轮的截图在同一目录的 `shots-fix1/` 里。

没有自动化验证的部分：“标签页不在前台时暂停”只有静态断言和读代码（内嵌浏览器改不了 `document.hidden`），待操作者在独立的 Chrome/Edge 里切走标签页确认；所有浏览器证据都来自内嵌浏览器。

1. **`link ui`：自动化能验的部分通过；用真实数据启动一次待操作者执行。**
   - 打印带令牌的地址并打开浏览器：`test_run_prints_url_opens_browser_and_stops_cleanly`；端口被占时只报一句、返回 1：`test_explicit_port_in_use_fails_loudly`。
   - 在 zcode 会话内执行被拒绝（退出 2）：`test_ui_refused_in_session`、`test_ui_script_invocation_by_absolute_path`。
   - 页面显示数据（测试数据）：截图 `01-contacts.png`、`03-group-top-members-wires-m1-notice-m2-m3.png`。
   - **待操作者执行**：在 PowerShell 里执行 `& <PY> link/cli.py ui`，用自己的真实数据看两页的样子，把结果补进本节。

2. **通讯录页：通过。** 按 harness 分组；块标题栏是 harness 名、（agent 数）、值守健康——未登记，或最近巡检多久前，超过 10 分钟另加“失联”；每个 agent 一行有名字、通道方向、有待收时的待收数、叫不醒，第二行是能力描述与最近活动；点开看详情，多出会话 ID、注册时间、所在的群。
   - 截图：`01-contacts.png`、`11-edge-contacts.png`（第二个 harness、只能发 / 只能收 / 未接线、失联、router 不在线）、`12-edge-agent-l-detail-null-fields-stuck.png`（空字段显示“未知”）、`15-edge-doorkeeper-never-patrolled-stale.png`、`16-edge-doorkeeper-never-patrolled.png`。
   - 断言：`test_contacts_grouped_by_harness_with_doorkeeper`、`test_doorkeeper_absent_stale_and_never_patrolled`、`test_agent_flags_pending_and_stuck`、`test_harness_field_wins_and_groups_cross_harnesses`。
   - 相对时间跟着每一份快照走：行里的“最近活动”和标题栏里的“最近巡检”，在重画之后用新快照刷新时间戳；只动了心跳的行不重画，焦点和悬停都留着。复验用的是评审的复现——A 的最近活动在 30 分钟前、巡检在 2 分钟前：修复前的页面上用 `Store.heartbeat('A')` 和 `update_doorkeeper(last_patrol=now())` 推进两个时间、过两轮轮询，两处仍停在旧值（`shots-fix1/R00-red-old-page-relative-times-frozen.png`）；修复后同样操作，两处都显示“42 秒前”，A 行还是同一个节点、焦点仍在它上面（`shots-fix1/R01-fixed-page-relative-times-follow-row-keeps-focus.png`）。

3. **群聊页：通过。** 群由接线导出；点开 A、C 的群，列出成员与权限，聊天记录按时间排列，谁、何时、说了什么都在，控制消息是灰色的系统消息。
   - 权限：两个方向都接着的显示成 `A ⇄ C`（即 A → C 与 C → A），只有单向的显示 `L → M`。
   - 截图：`03-group-top-members-wires-m1-notice-m2-m3.png`、`05-group-bottom-m5-three-lines.png`、`13-edge-group-truncated-bottom.png`、`14-edge-group-one-way-wire-truncated-notice.png`。
   - 正文一律当纯文本：`<script>window.__x=1</script>` 原样显示成文字，页面里 `window.__x` 是 `undefined`；8000 个字（其中 4000 个是没有空格的字符）折行，不出横向滚动条；三行的正文保留三行。截图 `03-group-top-members-wires-m1-notice-m2-m3.png`、`04-group-m4-8000-chars-wrap.png`、`05-group-bottom-m5-three-lines.png`；断言 `test_page_never_renders_data_as_html`。
   - 导出规则：`test_group_is_the_connected_set_with_wires`、`test_messages_merged_from_both_sides_deduped_and_sorted`、`test_fanout_copies_are_one_message`、`test_only_latest_200_messages_per_group`（超过 200 条时消息区顶部注明“只显示最近 200 条”）。
   - 字段类型不对的消息不让任何视图失效：快照把 `body`、`from`、`kind` 收成字符串，不是有限数字的 `ts` 按 `0.0`（`test_snapshot_normalizes_message_fields`）；页面读到它们先 `String(...)`。复验：往收件箱放一条 `body` 是数字 `123` 的消息，群聊照常显示它（`shots-fix1/R03-message-body-123-group-still-works.png`）；即使服务端的回答里它们又是数字（在页面里改写了回答），页面也显示成文字、没有报错（`shots-fix1/R04-numeric-body-from-kind-rendered-as-text.png`）；修复前的页面在同样的回答下切到群聊就静默失效，两边名单都不见、顶栏没有提示（`shots-fix1/R05-red-old-page-numeric-body-kills-group-view.png`）。
   - 刷新不打断操作者：消息区翻在中间时一轮刷新后位置不动，选中的文字留着，原本贴着底的还贴着底（修复轮里核对过，`shots-fix1/R02-group-top.png`）。

4. **实时：通过。** 页面开着时往 A 的收件箱投一条新消息，每 0.5 秒读一次页面文字来量，0.8 秒后页面上出现它（截图 `06-live-m6-appears.png`）；轮询间隔 2 秒由 `test_page_polls_only_the_state_api_with_token` 钉住。
   - 说明：冒烟用的内嵌浏览器在页面不被绘制时会节流页面自己的计时器，这一项是在页面正被显示的状态下量的，也就是操作者看着页面时的状态。
   - 修复轮复验：投递后 1.1 秒出现在页面上（`shots-fix1/R06-live-m6-appears.png`）。

5. **只读：通过。** `test_snapshot_changes_nothing_on_disk`：快照前后 `data/` 下每个文件的内容一一相同，待收的消息还在收件箱里。页面唯一的外发请求是 `GET /api/state`（`test_page_polls_only_the_state_api_with_token`：整个页面只有一处请求代码）；`GET` 以外的方法一律 405（`test_only_two_get_paths_exist`）。冒烟里页面开着时投递的 m6 一直标着“待收”，它还在收件箱里。

6. **防线：通过。** 不带令牌、令牌错的 `/api/state` 都是 403（`test_state_requires_token`、`test_malformed_auth_and_host_headers_rejected`；冒烟里 `curl -s -o /dev/null -w "%{http_code}" <地址去掉 #…>/api/state` 得到 403）；只监听 127.0.0.1（`test_page_served_locally_only_with_headers`）；令牌只存在服务进程的内存里，不写进任何文件（`test_token_is_random_and_not_on_disk`）。不带令牌打开页面只显示“缺少令牌”的提示，一个请求也不发（截图 `19-no-token.png`）。

7. **离线：通过。** `test_page_uses_no_external_resources`：页面没有任何外部资源，没有 `@import`，没有 CDN。

8. **坏数据：通过。** 一个损坏的 agent 记录只让页面底部多一行“读不出的记录：agents/X.json”，其余照常（截图 `01-contacts.png`、`11-edge-contacts.png`）；断言 `test_bad_records_are_reported_not_fatal`、`test_corrupt_heartbeat_reports_router_down`、`test_wrong_shaped_wake_state_and_heartbeat_are_reported_not_fatal`。
   - 单次快照出错时接口回 500，页面顶栏显示“读取失败”，下一次成功后消失（`test_state_500_logs_one_line_and_hides_exception`；截图 `08-500-read-failed.png`、`09-recovered.png`）。
   - 403 与网络错误显示“连接断开”，下一次成功后消失（截图 `07-403-connect-lost.png`、`10-network-error-connect-lost-topbar.png`）。
   - 快照里混进 NaN 或 Infinity 时接口回 500，不再回一份浏览器解析不了的 JSON（`test_state_non_finite_number_is_a_500_not_invalid_json`）。复验：往一条 agent 记录里写进 NaN，`/api/state` 回 500，终端留一行原因，页面顶栏显示“读取失败”且上一份快照还在；记录恢复后下一轮提示消失（`shots-fix1/R08-real-500-read-failed-topbar.png`、`shots-fix1/R09-recovered-topbar.png`）。

9. **单元测试：通过。** `tests/test_ui.py` 共 36 个（快照 18、服务 15、页面 3），覆盖第 2、3、5、6、8 条里能自动验证的部分和导出规则（分组、连通、去重、待收、最近 200 条）；全量回归 `<PY> -m unittest discover -s tests` 155 个全绿（原有 115 个不受影响，新增 40 个：`tests/test_ui.py` 36 个、`tests/test_cli.py` 4 个）。

**终审修复波（2026-11-30）**

整分支终审之后的一轮修复，证据如下。

- 防线：
  - 重复的 `Host` 或 `Authorization` 头一律 403，各只有一个且都对时照常放行（`test_duplicate_host_and_authorization_headers_rejected`，用 `http.client` 把同名头写成两行发出去）；
  - 空令牌构造不了服务（`test_empty_token_is_refused`）；
  - 端口不是 0 到 65535 之间的整数、或是 80 时只往 stderr 报一行、返回 1、不开浏览器（`test_run_rejects_out_of_range_and_port_80`）；
  - 浏览器没能打开时留一行、带着地址，照常服务（`test_run_warns_when_browser_does_not_open`）。
- 记录里的坏字段：
  - agent 的时间字段、值守的巡检时间不是可用的数字按空值，能力描述不是字符串的转成字符串（`test_snapshot_normalizes_agent_and_doorkeeper_fields`）；
  - 消息的时间大到浏览器会读成 Infinity 时按 0.0（`test_snapshot_huge_message_ts_is_zero`）；
  - 值守文件读不出时只报错、按未登记处理，整页照常（`test_snapshot_survives_unreadable_doorkeeper_file`）。
- 这七条都是先在未修改的代码上看到失败、再实现到通过的。另用原始请求逐个核对过：以前拒绝的各种形状（不带令牌、令牌不对、`Host` 缺失或不是本机、别的路径、`POST` 等方法）现在仍然拒绝；`OPTIONS`、`TRACE` 由标准库回 501。
- 超过 200 条的群里翻上去看旧消息时阅读位置会挪一条——两处一起修：
  - 重画之后只在贴底时才给 `scrollTop` 赋值；
  - `syncList` 先删掉不在名单里的行，再摆留下的行。只改第一处在真实浏览器里不够：旧页面顶端可见的消息挪了一条（146 → 147、149 → 150），只改第一处照样挪（148 → 149）。根因是 `syncList` 把被移走的最旧一行留到最后才删，摆第一行时它还占着最前面，后面每一行都被挪到它前面——来一条新消息就是 400 次 DOM 变更，浏览器选中的滚动锚点也在被挪的行里，锚定无从补偿，选中的文字也在同一时刻被清掉。
  - 两处都改之后：来一条新消息只有 2 次 DOM 变更；`scrollTop` 5751 → 5694（浏览器自己补上了），第一条完整可见的消息离视口顶端前后都是 36.5 与 36.3 像素（半像素以内的出入），视口里的内容原样不动；消息区里选中的文字活过了新消息的到来（修复前 `RED-01-middle-before.png`、`RED-02-middle-after-new-message.png`，修复后 `GREEN-01-middle-before.png`、`GREEN-02-middle-after-new-message.png`，都在下面说的临时目录的 `shots/` 里）。
  - 贴底时新消息仍然跟随；没有新消息的一轮刷新之后，选中的文字和左栏的焦点都还在。来新消息的那一轮，左栏群里那一行的焦点会丢：它的预览变了，这一行要重画（既有行为，未改）。
- `aria-live="polite"` 从状态区容器移到只放在“读取失败 / 连接断开”和 router 状态那两处文字上，“刷新：N 秒前”不再每秒打断读屏器。没有读屏器，这一条没有实测。
- 说明：滚动位置这一项是在单独起的无界面 Chrome 158 里量的（脚本与截图都放在仓库外的临时目录 `%TEMP%\link-final-fix-2kZ5fy\`，不入库）。后台会话里的内嵌浏览器不出帧（`requestAnimationFrame` 不触发），看不到浏览器的滚动锚定，它只量到了修复前的挪动；其余浏览器证据仍然来自内嵌浏览器。
