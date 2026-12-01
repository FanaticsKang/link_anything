# link_anything 可视化界面设计（第二期：部门折叠、图标、改名与 router 启停）

> 2026-11-30。状态：已批准（用户，2026-11-30）。评审：一位“拿着本文去排计划”的工程师（子智能体）预读过全文并核对了代码（2026-11-30），没有需要用户裁定的问题；它提出的几处补充已并入本文，标“评审补充”。
> 本文是《2026-11-29-link-anything-ui-design.md》（第一期）的增补。第一期里有四处说法从本期起改掉，以本文为准：界面“只看不操作”（现在可以改部门名、启停 router）；“只读”（现在会写两个文件，见第 6 节）；“只接受 GET”“只提供两个路径”（见 5.5）；快照里的 `harnesses`（改名为 `departments`，见 5.1）。其余不变：盲发、拓扑即管道、操作者防线；router 的路由、唤醒巡检与 store、wake 的行为不变。
> 实现时要在《2026-11-29-link-anything-ui-design.md》开头加一行指向本文，并把上面四处说法注明“第二期起以增补为准”。

## 1. 意图与为什么

用户看过第一期之后提出四处修改（2026-11-30）：

1. 部门可以折叠：zcode 是部门，A、C 是它的人，人多了要能收起来；
2. 部门标题不要写“zcode（2）”，用 harness 的 logo 当部门图标，以后每个 harness 都用自己的 logo；
3. 部门可以改名，默认名是机器名——现在这个 zcode 部门显示成“zcode 的 logo + ZHUANZ”；
4. 顶栏的 router 状态做成按钮：router 断开了，点一下就重连。

为什么现在：router 确实会停（2026-11-30 上午那一次，心跳已经停了约 16 小时），停了之后操作者只能回终端重新启动。部门名和图标是 harness、电脑多起来之前先定下的显示规则。

括号里的数字是部门里的 agent 数。去掉之后，标题上不再显示人数。

## 2. 现状（2026-11-30 查到的事实）

- 顶栏只有两段状态文字：“连接断开 / 读取失败”的红标，和 router 状态（在线 / 不在线 / 未知）。都不是按钮。
- router 在不在线看 `data/router.heartbeat` 的新鲜度：`serve()` 每秒写一次（`HEARTBEAT_INTERVAL = 1.0`），`router_alive()` 认 5 秒以内为在线。
- 机器名：环境变量 `COMPUTERNAME` 是 `ZHUANZ`，`socket.gethostname()` 是 `ZhuanZ`。
- agent 记录没有 `harness` 字段，`machine` 一律写死为 `local`（`cli._cmd_register`）。现有 4 个 agent（A、B、C、main）都算 zcode，这一期不改注册流程。
- `link ui` 与 router 是各自独立的进程；`link ui` 是操作者命令，在 zcode 会话内被拒（退出 2）。
- 页面每 2 秒轮询一次；`syncList` 按 key 与内容摘要复用行。
- `link ui` 不带 `--port` 时，端口由系统随机挑，每次可能不同。
- ZCode 安装目录里有两张图标：`resources/icon.png`（四周有留白）和 `resources/icon_windows.png`（满幅）。
- 探针结果（一次性脚本，不进仓库）：从控制台里的 Python 进程用 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` 拉起子进程，父进程退出后子进程仍在（Windows 10.0.26300，Python 3.12.9）。“关掉跑着 `link ui` 的终端窗口之后，拉起的 router 还在”没有自动化验证，留给操作者（第 8 节）。
- 评审补充，已实测：子进程的环境里有 `ZCODE_SESSION_ID` 时，`cli.py serve` 被操作者防线拒绝（退出 2）。在 zcode 会话里跑的测试和冒烟必须先去掉这个变量再拉起 router；生产路径不受影响（`link ui` 在会话内本来就被拒），生产代码也不替子进程去掉它。去掉之后拉起 router，实测 0.23 秒写出第一份心跳。
- 已实测：http 服务不读请求体就回应并关连接时，客户端有一定概率收不到回应（连接被中止：请求体 5000 字节时 30 次里 1 次，20000 字节时 30 次里 3 次）。浏览器会把它当成“连接断开”，所以回应之前要先把请求体读完（见 5.5）。
- 评审补充：拉起的 router 跟着启动 `link ui` 的那个解释器走（`sys.executable`），测试只在 Python 3.12.9 上跑过。
- 现有测试里会被这次改动碰到的断言：
  - `TestPage.test_page_polls_only_the_state_api_with_token`：页面里只有一处 `fetch(`；
  - `_ServerTest.test_only_two_get_paths_exist`：GET 以外的方法一律 405；
  - 快照测试里的 `snap['harnesses']`；
  - `test_router.test_serve_sweeps_after_routing_every_round`：`serve()` 里的 `Store` 被换成了 `mock.Mock()`，对它调任何方法都返回真值的 Mock。

## 3. 方案选择（已与用户确认，2026-11-30）

**做法二（用户选定）：部门名存进 data/，界面服务有了写接口。**

- 部门 = 某台机器上的一个 harness，现在只有 zcode@ZHUANZ 一个。部门名存在 `data/departments.json`，随每份快照下发；改名是带令牌的写请求，服务端校验后落盘。换哪个浏览器看都是同一个名字。
- 折叠状态留在浏览器里：它是个人的查看习惯，不是数据。
- logo 一个 harness 一个文件，界面服务把它列进快照；没有 logo 的 harness 显示通用图标。以后接新 harness，放一张图进去就行。
- router 的启动和停止走带令牌的接口。

**重连做到哪一步：A（用户选定）。** router 不在线时按钮可点，点一下界面服务把 router 拉起来；在线时点它、确认后停掉。

被否的做法：

- **做法一：状态都留在浏览器里。** 折叠、改名都存浏览器本地，界面服务不写任何文件；logo 写死在页面里。否的理由：换浏览器或清了站点数据，改过的名字就没了；加一个 harness 的 logo 要改页面。
- **做法三：把部门做成真记录**（agent 记录引用部门、值守记录归到部门下）。现在只有一个部门，却要迁移现有记录、改注册和唤醒流程。等多 harness 真的来了再做。
- **重连 B：打开界面发现 router 不在线就自动拉起。** 否的理由：操作者故意停掉 router（比如测试）时，界面会跟操作者对着干。
- **重连 C：按钮只让页面立刻重查一次状态。** 否的理由：router 停着的时候点了也没变化，解决不了眼前的问题。

## 4. 架构（相对第一期的增量）

```
浏览器                                   link ui（界面服务）                    router（后台进程）
  点“✎”改名 ──▶ POST /api/department/name ──▶ 校验 → 写 data/departments.json
  点“启动”   ──▶ POST /api/router/start  ──▶ 拉起 cli.py serve ──────────────▶ 每秒写心跳
  点“停止”   ──▶ POST /api/router/stop   ──▶ 写 data/router.stop ───────────▶ 看到标记：删掉、退出
  <img>      ──▶ GET  /logo/<harness>.png ──▶ 读 link/static/logos/
  轮询       ──▶ GET  /api/state ───────────▶ snapshot：读 departments.json、列出 logo
  折叠       ──▶ 只写浏览器 localStorage
```

| 组件 | 这一期多做的事 |
|---|---|
| `link/ops.py`（新增） | 操作面的写操作，不碰 http：这台机器的名字、部门的推导、`departments.json` 的读写与名字校验、拉起 router、写停止标记 |
| `link/ui.py`（改） | 快照按部门分组并带上显示名与 logo；三个 POST 接口；logo 路径；页面多出来的那一项内容安全策略 |
| `link/static/index.html`（改） | 标题栏（折叠、logo、改名）；顶栏 router 按钮 |
| `link/static/logos/zcode.png`（新增） | zcode 的图标 |
| `link/store.py`（改） | 只多两个方法：读停止标记、删停止标记（它们和心跳文件放在同一节） |
| `link/router.py`（改） | 只多一件事：认停止标记（5.4） |
| `link/cli.py`（改） | 只改 `ui` 的帮助文字和 `_cmd_ui` 的说明：不再写“只看” |
| `tests/test_ops.py`（新增）、`tests/test_ui.py`、`tests/test_router.py`、`tests/test_store.py`、`tests/test_cli.py`（改） | 新增与调整，见第 8 节 |

写操作单独放在 `ops.py` 里，是为了让“界面服务只在这几处写文件”一眼能核对：`ui.py` 里只有对 `ops` 的调用会写。

## 5. 关键机制

**5.1 部门：某台机器上的一个 harness（我的决定，可推翻）**

每个 agent 归到哪个部门，按它的记录推导：

```
harness = 记录里的 harness 字段；缺失、为空或不是字符串 → 'zcode'
machine = 记录里的 machine 字段；缺失、为空、不是字符串或等于 'local' → 这台机器的名字
这台机器的名字 = 环境变量 COMPUTERNAME，没有就用 platform.node()，再没有就用 'local'
```

- 现有的 4 个 agent 都落在 zcode@ZHUANZ。机器名用大写的 `ZHUANZ`。
- 现有的一份值守记录（`doorkeeper.json`）算 zcode@这台机器 这个部门的；别的部门一律“未登记”。
- 部门按 (harness, machine) 排序。改名不挪动部门的位置。
- 快照里原来的 `harnesses` 改名为 `departments`，每块的字段：

```
harness、machine            部门的键
name                        显示名：改过就是改过的名字，否则是 machine
renamed                     是否改过名
logo                        '/logo/<harness>.png' 或 null
doorkeeper                  同第一期（registered / last_patrol / stale）
agents                      同第一期，字段不变
```

**5.2 标题栏：折叠、logo、改名**

```
展开：                                      折叠：
▾ [Z] ZHUANZ          ✎                     ▸ [Z] ZHUANZ          ✎
  值守：最近巡检 3 秒前
    A   双向
    C   双向
```

（`[Z]` 代表 logo；`✎` 鼠标移到标题栏上才出现。）

- **标题**只剩 logo 和部门名。“zcode（4）”不再出现，zcode 这个词也不写在标题里；logo 上有提示“harness：zcode”。
- **logo**：20 像素见方。`logo` 为 null 的 harness 显示通用图标——灰色圆角方块，里面是 harness 名的第一个字符（ASCII 字母转大写）。图标一律用 DOM 与文字拼，不把任何数据当 HTML 解析。
- **折叠**（以下都是我的决定，可推翻）：
  - 点标题栏折叠或展开；键盘也能操作（标题栏可聚焦，回车或空格切换，带 `aria-expanded`）。
  - 折叠时只留标题这一行：值守那一行和 agent 行一起收起；“失联”标记留在标题上。
  - 折叠状态存在浏览器的 localStorage 里，按部门记；页面刷新后保留。**已知限制**：浏览器按“地址（含端口）”区分存储，`link ui` 默认每次随机挑端口，所以重开界面后不保证还记得；要跨重启保留，用固定端口启动（`link ui --port <端口>`）。
  - 部门从快照里消失了，它在 localStorage 里的记录顺手清掉。
  - 折叠不影响右栏：右栏正显示着这个部门的某个 agent，照样显示。
  - 重新展开后，原来选中的那一行仍然高亮；名单的滚动位置不跳。
- **改名**（我的决定，可推翻）：
  - 点“✎”，名字变成输入框，内容是当前的显示名。回车保存；Esc 或输入框失去焦点（点到别处）取消；清空后回车 = 恢复默认名（删掉保存的名字）。
  - 标题栏是可点的，`✎` 也是按钮：两者不能嵌套成按钮里套按钮。
  - 保存以服务端为准。服务端拒绝（400）时输入框不关、名字不变，并让人看得出没保存成功。服务端出错（500）或部门已不存在（404）时取消编辑、名字不变，并让人看得出没保存成功。保存成功后立刻取一次快照。
  - 输入框开着的时候，轮询不能把这一栏重画掉：输入中的文字和焦点都要留着。
- **值守那一行**与第一期相同，最近巡检的时间照旧跟着每份快照走。

**5.3 部门名的存储与改名接口**

文件 `data/departments.json`，形状是 harness → machine → 名字：

```json
{"zcode": {"ZHUANZ": "研发部"}}
```

- 读：文件不存在就是没有部门改过名。文件读不出、不是 JSON、不是对象、内层不是对象，或名字不是字符串——整份当作损坏：所有部门显示默认名，快照的 `errors` 里加一项 `departments.json`（页面底部照常报“读不出的记录”）。
- 写：持数据根目录的目录锁（`locked(<数据根>)`），读—改—写，用 `write_json`（临时文件再替换）。两个浏览器同时改同一个部门，后写的生效。
- **文件已存在但损坏时拒绝写**（接口回 500）：改一个部门的名字，不能把别的部门的名字冲掉。这时由操作者手工处理这个文件。
- 恢复默认名后，如果某个 harness 底下一个部门都不剩，把这一层也删掉；都不剩就把文件内容写成空对象 `{}`，不删文件。

接口 `POST /api/department/name`，请求体是一个 JSON 对象：`{"harness": "…", "machine": "…", "name": "…"}`。

| 情况 | 回应 |
|---|---|
| 成功（保存了名字，或恢复成了默认名） | 200 `{"ok": true, "name": <显示名>, "renamed": <是否改过名>}` |
| harness、machine 不是字符串，或对不上任何一个现有部门 | 404 |
| name 不是字符串；去掉首尾空白后超过 40 个字符（按 Unicode 码点计）；去掉首尾空白后含有控制字符（U+0000 到 U+001F、U+007F）；或含有写不成 UTF-8 的字符（孤立的代理项，评审补充） | 400 |
| 去掉首尾空白后是空的 | 按恢复默认名处理，200 |
| `departments.json` 损坏，或写文件失败（比如锁超时） | 500，终端留一行原因 |

名字存的是去掉首尾空白之后的原文，中间的空格保留。保存的名字等于默认名也照存。部门名可以重复，不查重。评审补充：要写的内容和文件里现在的一样时（比如给从没改过名的部门“恢复默认名”），不写文件。

**5.4 router 的启动与停止**

接口都不带请求体，带令牌（同 `/api/state`）。

`POST /api/router/start`：

1. `router_alive()` 为真：不拉起，回 200 `{"outcome": "already_running"}`。
2. 取界面服务进程内的启动锁（非阻塞）。取不到说明已有一个启动在进行：回 409 `{"error": "starting"}`。
3. 拉起 router：`[sys.executable, <link/cli.py 的路径>, "serve"]`。`cli.py` 的路径由 `ui.py` 自己的位置推出。工作目录是项目根。环境变量继承本进程（评审补充：不去掉 `ZCODE_SESSION_ID`，也不动别的变量），并显式把 `LINK_DATA` 设成界面服务数据根的绝对路径（`store.root` 可能是相对路径，而子进程的工作目录是项目根）。stdin、stdout 接 DEVNULL；stderr 追加到 `<数据根>/log/router-stderr.log`（打不开就用 DEVNULL）。Windows 用 `creationflags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`，别的平台用 `start_new_session = True`。
4. 拉起时抛错：终端留一行原因，回 500 `{"error": "spawn_failed"}`。
5. 等心跳：每 0.1 秒看一次 `router_alive()`，最多等 `START_WAIT = 8.0` 秒。等到回 200 `{"outcome": "started"}`；没等到回 500 `{"error": "no_heartbeat"}`。
6. 释放启动锁。

`POST /api/router/stop`：

1. `router_alive()` 为假：不写标记，回 200 `{"outcome": "not_running"}`。
2. 写一个空的 `<数据根>/router.stop`。
3. 等心跳变旧：每 0.1 秒看一次 `router_alive()`，最多等 `STOP_WAIT = 8.0` 秒。变旧回 200 `{"outcome": "stopped"}`；仍是新的回 500 `{"error": "still_running"}`。

router 一侧（`router.serve()`，这一期对 router 的唯一改动）：

- 开局先删掉残留的 `router.stop`——否则上一次没被消费的标记会让新进程一启动就退出；
- 每一轮循环的开头：`router.stop` 存在就删掉它，退出循环。

时序：router 每 0.3 秒一轮（`SCAN_INTERVAL`），看到标记就退出；它的心跳在最后一次写入的 5 秒后变旧。所以从点“停止”到显示“不在线”最多约 6 秒，`STOP_WAIT` 的 8 秒留了余量。从终端启动的 router 也认这个标记。

页面上的顶栏按钮：

```
不在线：  ● router 不在线 · 点击启动       ← 点一下就启动
启动中：  ● 正在启动 router…               （按钮不可点）
在线：    ● router 在线                    ← 点一下弹确认“停止 router？”，确认后才停
停止中：  ● 正在停止 router…               （按钮不可点）
失败：    ● router 不在线 · 启动失败       ← 再点一次重试；原因在终端和 log/router-stderr.log
```

- 一次 POST 结束后立刻取一次快照。请求进行中，按钮按上表显示“启动中”或“停止中”，不被轮询的结果冲掉。
- 停止失败（`still_running`）时显示“router 在线 · 停止失败”，仍可再点。
- “连接断开 / 读取失败”那块红标不变、不可点：它是页面连不上界面服务，页面自己每 2 秒重试，点了也帮不上。
- 还没取到第一份快照时按钮不可点，显示“router 未知”。

**5.5 http 服务与防线的增量**

- 路径：GET `/`、`/api/state`、`/logo/<harness>.png`；POST `/api/department/name`、`/api/router/start`、`/api/router/stop`。
- `do_POST`：先验 Host（不对 403）；路径不是这三个之一 404；再验令牌（不对 403）。顺序与 GET 一致：拿不准一律拒绝。
- 其它方法不变：PUT、DELETE、PATCH、HEAD 一律 405；`OPTIONS`、`TRACE` 仍由标准库回 501。**不要实现 `OPTIONS`**——跨站的预检请求拿不到许可，带自定义 `Authorization` 头的跨站请求就发不出去。
- 请求体：先验令牌，再读请求体。**验过令牌之后、发出任何回应之前，把声明的请求体读完**——`Content-Length` 恰好一行、是非负整数时，读它声明的那么多字节（最多读 64 KiB，多出的丢掉）。不读完就关连接，客户端有一定概率收不到回应（第 2 节）。
  - 改名接口：`Content-Type` 必须是 `application/json`（允许带 `; charset=utf-8`），否则 415；`Content-Length` 缺失、重复、不是非负整数，或带了 `Transfer-Encoding`，回 400；声明超过 4096 字节回 413；正文必须是 UTF-8 的一个 JSON 对象，否则 400。
  - `start` 与 `stop`：不接收请求体。`Content-Length` 缺失或是 0 才放行；否则读完丢掉，回 400。
- **执行期修订（Task 3 裁定）——拒绝的请求同样排空**：上面一条只盖住验过令牌的请求；拒绝的请求与被拒的其它方法（PUT、DELETE、PATCH、HEAD）在回应发出之后、关连接之前，把“声明了却还没读完”的请求体限时读掉（只丢不解析）——总时长不超过 `DRAIN_SECONDS`（0.5 秒，是总时长而不是单次读的超时：对端慢慢发，循环也要在时限内自己停）、字节数不超过 `DRAIN_MAX`（64 KiB）；没声明请求体的不碰套接字；`_read_body` 已经读完的不再排空；读的时候出 `OSError` 就算完，套接字的超时在结束前恢复原样。本服务按 HTTP/1.0 应答（没设 `protocol_version`，用的是 `BaseHTTPRequestHandler` 的默认），每条连接只服务一个请求，连接总是回完就关——**排空才是拒绝能到达客户端的机制**：Windows 上带着没读的数据关连接会发 RST，刚发出的回应就丢了（实测丢回应率 3% 到 10%：请求体 5000 字节 30 次里 1 次、20000 字节 30 次里 3 次）。拒绝的决定仍然是不读请求体就做出并发出的，读只为送达。代码里 `close_connection = True` 的各处是防御性不变量：将来若升级 HTTP/1.1 真有长连接，带残余请求体的连接也不许被复用。
- **执行期修订（Task 5 裁定）——统一异常**：三条 POST 的处理函数里，`ops` 抛的任何异常（不只 `OSError`：心跳文件坏了——不是 JSON、不是对象、`ts` 不是数字——时 `router_alive()` 抛的是 `ValueError`、`AttributeError` 之类，深嵌套还会抛 `RecursionError`）都回 500 固定正文，原因经 `report_state_error` 在终端留一行——不枚举异常类型，枚举总有漏的；与 `/api/state` 的既有策略一致。
- 停止标记的读写放在 `Store` 里（`stop_requested()`、`clear_stop()`），和心跳文件同一节；`router.serve()` 与停止接口都通过它们访问 `router.stop`。
- logo 路径：`<harness>` 必须匹配 `\A[A-Za-z0-9_-]{1,64}\Z`，并且 `link/static/logos/<harness>.png` 是一个文件，否则 404。响应 `image/png`，带 `Cache-Control: no-store`。它和页面本身一样不需要令牌（不含任何数据）。名字里有别的字符的 harness 永远没有 logo。
- 页面的内容安全策略加一项 `img-src 'self'`，其余不变。
- 新接口的回应都是 JSON（`application/json; charset=utf-8`），照旧不返回 CORS 头、带 `Cache-Control: no-store`；出错时正文是固定的一句，不带异常内容与路径，原因由 `report_state_error` 在终端留一行（连续相同的只打一次）。
- 页面里仍然只有一处 `fetch(`：轮询和三个 POST 都走同一个带令牌的请求函数。

**5.6 logo 文件**

- `link/static/logos/zcode.png`：取本机 ZCode 安装目录里的 `resources/icon_windows.png`（满幅的那张，小尺寸下字更清楚），缩到 64×64 像素，一次性产物，入库。
- 缩图用系统自带的工具做（Windows 上 PowerShell 的 System.Drawing 就够），不因此引入依赖。程序运行时不读 ZCode 的安装目录，代码里也不写它的路径。
- 以后接新的 harness：放一张 `<harness>.png` 进这个目录，页面自动用上。

**5.7 代码约束**（同第一期）

纯 Python 标准库；页面不引 CDN、不需要构建、不需要 node；不写死绝对路径；语法在 Python 3.10 可用；页面里的中文用全角标点。

## 6. 性质（相对第一期的变化）

- **不再只读**：界面服务只写这几处——`data/departments.json`（改名时）、`data/router.stop`（停止 router 时）、`data/log/router-stderr.log`（拉起的 router 自己写的）。其余照旧：不改名、不删除别的文件、不调用任何收取类函数，待收的消息仍留在收件箱里等 agent 自己收取。
- **不改管道**：router 的裁决、投递、巡检都不变；`serve()` 只多“认停止标记”一件事。
- **agent 拿不到**：三个 POST 都要令牌；令牌仍只存在服务进程的内存里。
- **router 独立于界面**（不变，且反过来也成立）：界面的启停、崩溃不影响 router；界面进程退出后，它拉起的 router 继续运行，下一次打开界面能看到它、也能停它。
- **坏数据不拖垮页面**：`departments.json` 坏了，各部门显示默认名，页面底部多一行错误，其余照常。
- **离线、可移植**：不变。logo 是界面服务自己提供的同源文件，不算外部资源。

## 7. 操作面

| 谁 | 操作 | 结果 |
|---|---|---|
| 操作者 | 点部门标题栏 | 折叠 / 展开 |
| 操作者 | 点标题栏上的“✎”，改完回车 | 部门改名，写进 `data/departments.json` |
| 操作者 | router 不在线时点顶栏按钮 | 拉起 router，几秒后显示在线 |
| 操作者 | router 在线时点顶栏按钮，确认 | router 退出，显示不在线 |
| 操作者 | 界面起不来时要停后台 router | 手工建一个空的 `data/router.stop`；或按 `data/router.heartbeat` 里的 pid 结束进程 |

没有新的命令行命令。`link ui` 的帮助文字不再写“只看”。

## 8. 验收标准

1. **标题栏**：每个部门显示“logo + 部门名”，没有“（N）”；zcode@ZHUANZ 显示 zcode 的图标和 `ZHUANZ`；图标上有提示“harness：zcode”；没有 logo 的 harness 显示通用图标。
2. **折叠**：点标题栏，agent 行和值守行收起，“失联”标记仍在；再点展开。右栏显示着的 agent 不受影响；重新展开后选中行仍高亮。刷新页面后折叠状态保留（同一个地址下）。
3. **改名**：改名后 2 秒内页面上是新名字，`data/departments.json` 里是 `{"zcode": {"ZHUANZ": "<新名字>"}}`；换一个浏览器（或清掉站点数据）打开，看到的还是新名字。Esc 取消不改名；清空后回车恢复成 `ZHUANZ`，文件里不再有这一项。40 个字符可以存，41 个被拒；首尾空白被去掉。
4. **router 启动**：router 不在线时点“点击启动”，实测记录从点击到显示“在线”的秒数（应在 3 秒以内）；`data/router.heartbeat` 是新的，进程列表里多了一个 `cli.py serve`。已经在线时再点，不会再拉起一个。
5. **router 停止**：在线时点按钮并确认，实测记录从确认到显示“不在线”的秒数（应在 8 秒以内）；进程列表里那个 `cli.py serve` 不在了，`data/router.stop` 不存在。
6. **防重复**：启动进行中再点（或两个标签页同时点），只拉起一个 router。
7. **残留标记**：先放一个 `data/router.stop` 再启动 router，router 照常运行，标记被删掉。
8. **防线**：三个 POST 不带令牌或令牌错，403；Host 不对，403；`/api/department/name` 的请求体不是 JSON 对象、太大、`Content-Type` 不对，分别 400 / 413 / 415；别的路径 404；`OPTIONS` 501；logo 路径带 `..` 或不存在的 harness，404；回应里没有 CORS 头。
9. **坏数据**：`departments.json` 损坏时各部门显示默认名、页面底部报出这个文件，此时改名被拒（500）；文件恢复后改名成功。
10. **界面拉起的 router 不依赖界面进程**：强杀界面服务进程后，它拉起的 router 仍在写心跳。
11. **回归**：全量测试通过；第 2 节列的四处断言按新行为调整，其余现有测试不变。

能自动验证的由实现者用自动化完成，含用浏览器自动化对测试数据做冒烟（展开、折叠、改名、router 几种状态各一张截图）。冒烟里“页面只请求 `/api/state`”一类的断言要放行 `/logo/<harness>.png` 和三个 POST。评审补充：真拉起 router 的测试和冒烟，要在去掉了 `ZCODE_SESSION_ID` 的环境里跑（第 2 节）。留给操作者的只有两项：在自己的终端用真实数据走一遍第 1 到 5 条；关掉跑着 `link ui` 的终端窗口，确认拉起的 router 还在。

## 9. 非目标与后续

**这一期不做**

- 界面上接线、拆线、发消息、注销 agent（B 与 main 仍会显示）；
- 自动拉起 router（做法 B，已否）；
- 折叠状态存到服务端；
- 改注册流程（`machine` 仍写 `local`），或给 `departments.json` 以外的任何记录加字段；
- 新的命令行命令（包括 `router stop`）；
- 把部门做成真记录（做法三）。

**记下来，以后再做**

- 多台电脑接入时统一机器名的写法（大小写），以及注册时写真实的机器名；
- 两个 router 同时运行的防护：现在只防界面自己重复拉起。操作者在终端另起一个的同时界面也拉起，会有两个 router；认领是互斥的、投递按编号去重，不会重复投递，但不该长期如此；
- 界面用固定端口，浏览器就能跨重启记住更多东西（折叠状态等）；
- 更新《2026-11-28-link-anything-design.md》里与界面有关的条目。

## 10. 风险

| 风险 | 对策 |
|---|---|
| 关掉终端窗口时，拉起的 router 被一起结束 | 用的是不带控制台的分离进程，探针验证了父进程退出后它仍在；关窗口这一步留给操作者确认。真是如此的话改成由计划任务或独立启动器拉起 |
| 启动的 router 起不来，操作者看不到原因 | 它的 stderr 追加到 `log/router-stderr.log`；页面上显示“启动失败”并指到这个文件 |
| 停止标记写了却没人消费（router 在看到之前就崩了） | router 开局先删残留标记；停止接口只在心跳是新鲜的时候才写标记 |
| 改名把别的部门的名字冲掉 | 写的时候持目录锁、读—改—写；文件损坏时拒绝写 |
| 跨站页面拿着令牌调用写接口 | 令牌只在 `Authorization` 头里；跨站带不上这个头（没有 `OPTIONS`、没有 CORS 头），Host 不对也拒绝 |
| 恶意或手滑的名字让页面出错 | 名字长度与字符有限制；页面一律按纯文本显示 |
| 折叠状态在重开界面后丢失 | 已知限制：浏览器按地址（含端口）存；要跨重启保留就用固定端口启动 |
| 新的写接口被误用到别的文件上 | 写的路径都是固定的（`departments.json`、`router.stop`），请求里没有任何路径成分；logo 路径有白名单 |

## 11. 留给实现者

- 标题栏与顶栏按钮的 DOM 结构、样式与尺寸（logo 20 像素是定的，其余自定），折叠箭头的画法；
- 改名输入框的样式、出错时的提示文案，以及“启动失败 / 停止失败”的呈现；
- 快照里部门的组装函数、三个接口的处理函数怎么拆、叫什么；机器名由哪个函数给出（测试里要能替换它）；
- 请求函数怎么共用：页面里只能有一处 `fetch(`；
- 输入框开着的时候“不重画这一栏”的具体做法；
- 测试的组织方式；冒烟脚本放仓库外；
- 缩图具体用什么工具做。

## 12. 验收记录

2026-11-30，实现者对第 8 节验收 1–11 逐条自动化验收（Subagent-driven 执行，七个功能任务各经一轮评审）。断言名在 `tests/test_ops.py`、`tests/test_ui.py`、`tests/test_router.py`、`tests/test_store.py`、`tests/test_cli.py` 里。冒烟（Task 6 九项、Task 7 五项）由**自起的无头 Chrome 158**（`--headless=new`，独立临时 profile，经 CDP 驱动真实鼠标与键盘事件、真实渲染）对测试数据完成——会话里的浏览器桥接对子代理不可用，这是替代工具；夹具一律用 `ui.make_server` 起、临时目录做数据根，第一句去掉 `ZCODE_SESSION_ID`，没碰主检出的 `data/`。截图放在仓库外的临时目录（`%TEMP%\link-t6-smoke\screens\` 与 `%TEMP%\link-t7-screens\`），不入库。执行会话的模型不能读图，视觉核对用程序化解码 PNG、在顶栏条带里数颜色代做，截图留供人工复核。

1. **标题栏：通过。** 每个部门显示“图标 + 部门名”，没有“（N）”。
   - 冒烟第 1 项（截图 `item1.png`）：三个部门的标题依次是通用图标（字母 `C`，提示“harness：chatgpt”）、zcode@171docker（名字是 `<img src=x onerror=window.__x=1>` 的**原样文字**）、zcode@ZHUANZ（`img.dept-logo` 的 `naturalWidth` 是 64，`title` 是“harness：zcode”）；页面上没有“（2）”“（1）”这样的人数；`window.__x` 是 `undefined`。
   - 断言：`test_department_logo_in_snapshot`（名字里有别的字符的 harness 永远没有 logo）、`test_logo_route`（200、`image/png`、`no-store`，九个坏路径 404）、`test_zcode_logo_is_a_small_64px_png`（入库的图 64×64、2377 字节）。

2. **折叠：通过。** 点标题栏，agent 行和值守行收起、“失联”标记仍在标题上；再点展开。右栏显示着的 agent 不受影响；重新展开后选中行仍高亮。刷新页面后折叠状态保留（同一个地址下）。
   - 冒烟第 2、3、4 项（截图 `item2.png`、`item3.png`、`item4.png`）：折叠后 `aria-expanded="false"`、`localStorage.link_collapsed` 里有它、右栏不变；展开→点 A→再折叠→再展开，A 行带 `selected`；`Page.reload` 后 ZHUANZ 仍是折叠的。
   - 断言：`test_page_remembers_collapsed_departments_in_the_browser`（`'link_collapsed'`、`aria-expanded`、`dept-toggle` / `dept-rename` / `dept-edit` / `dept-logo`）。

3. **改名：通过。** 实测从回车到新名字上屏 **0.10 秒**（要求 2 秒以内）；`departments.json` 里是期望的内容；换一个浏览器（无痕上下文、同一个带令牌地址）看到的还是新名字。Esc 取消不改名；清空后回车恢复成 `ZHUANZ`，文件里不再有这一项。40 个字符可以存，41 个被拒；首尾空白被去掉。
   - 冒烟第 5、6、7 项（截图 `item5.png`、`item5b-incognito.png`、`item6.png`、`item7.png`）：回车后 0.10 秒标题变“研发部”、文件恰为 `{"zcode": {"171docker": "<img …>", "ZHUANZ": "研发部"}}`、无痕上下文标题仍是“研发部”；41 个字回车后输入框还在、后面有 `.dept-error`、文件没变，Esc 取消；全是空格回车后标题回到 `ZHUANZ`、文件里不再有 `ZHUANZ` 这一项。
   - 断言：`test_rename_department_through_http`（改名不挪动部门的位置）、`test_forty_chars_ok_forty_one_rejected_and_default_kept`、`test_invalid_names_are_rejected`、`test_save_and_restore_default`、`test_restore_when_never_renamed_writes_nothing`、`test_corrupt_file_refuses_to_write`、`test_lock_timeout_propagates`。
   - 评审修复轮复验（截图 `fix1-ime-guard.png`、`fix1-scoped-message.png`）：输入法组合中的回车不当提交（守卫 `isComposing`）；保存成功的提示只清本部门的失败提示。

4. **router 启动：通过。** 实测从点击“点击启动”到显示“在线” **259 毫秒**（要求 3 秒以内）；`data/router.heartbeat` 是新的；进程列表里多了一个 `cli.py serve`。已经在线时再点，不会再拉起一个。
   - 冒烟第 1 项（截图 `item1.png`）：点击后 259 毫秒变成“router 在线”，心跳的 `ts` 距读取 0.43 秒（新写出的）。
   - 断言：`test_start_wait_and_stop_a_real_router`（真拉起：`start_router` 实测 0.11–0.23 秒回 `'started'`、进程 `_pid_alive`、停止后 `'not_running'`）、`test_start_when_alive_does_not_spawn`。
   - 真拉起合计：测试与冒烟两项的启动耗时都在 **0.11–0.26 秒** 之间。

5. **router 停止：通过。** 在线时点按钮并确认，实测从确认到显示“不在线” **4605 毫秒**（要求 8 秒以内）；进程列表里那个 `cli.py serve` 不在了，`data/router.stop` 不存在。
   - 冒烟第 2 项（截图 `item2.png`）：确认返回 `false` 时一个停止请求也不发、router 仍在线；换成 `true` 后停止期间（45 个 100 毫秒样本）文字一直是“正在停止 router…”且按钮 `disabled`，4605 毫秒后“router 不在线”，`router.stop` 不存在。
   - 断言：`test_start_wait_and_stop_a_real_router`（`stop_router` 实测 4.95–5.06 秒回 `'stopped'`、退出前删掉了标记、进程不在了）。真停合计在 **4.6–5.1 秒** 之间。

6. **防重复：通过。** 启动进行中再点（或两个标签页同时点），只拉起一个 router。
   - 冒烟第 3 项（截图 `item3.png`）：慢启动（拉起先睡 3 秒）期间连点三下，3 秒窗口内恰好 1 条 `/api/router/start` 请求、拉起恰好 1 次；第二个标签页同时点，显示“router 不在线 · 另一个窗口正在启动”（服务端 409）；router 上线后两个标签页都显示“在线”。
   - 断言：`test_router_start_refuses_second_start_and_bodies`（`start_lock` 被占着回 409、不调 `ops.start_router`）、`test_router_start_lock_is_released_after_a_failure`（拉起出错锁也释放）。

7. **残留标记：通过。** 先放一个 `data/router.stop` 再启动 router，router 照常运行，标记被删掉。
   - 断言：`test_stop_flag_roundtrip`、`test_serve_clears_stale_stop_flag_on_start`（开局清掉残留、照常路由）、`test_serve_exits_when_stop_requested`（每轮开头看到标记就删掉并退出）；`test_start_wait_and_stop_a_real_router` 先写一个残留标记再启动，router 照常运行、标记被删。本任务后另有 `test_serve_stop_flag_oserror_propagates_unlogged`、`test_clear_stop_reraises_other_oserror` 钉住查、删标记的 `OSError` 透传。

8. **防线：通过。** 三个 POST 不带令牌或令牌错，403；Host 不对，403；`/api/department/name` 的请求体不是 JSON 对象、太大、`Content-Type` 不对，分别 400 / 413 / 415；别的路径 404；`OPTIONS` 501；logo 路径带 `..` 或不存在的 harness，404；回应里没有 CORS 头。
   - 断言：`test_rename_requires_token_and_host`（403 三种，被拒时什么都没写）、`test_rename_rejects_bad_requests`（400 / 413 / 415 各按回应表）、`test_post_routes_and_methods`（404、`OPTIONS` 501、无 `Access-Control-Allow-Origin`）、`test_router_start_refuses_second_start_and_bodies`（start 与 stop 无令牌 403）、`test_logo_route`（`..%2F`、不存在的 harness 等九个坏路径 404）、`test_page_served_locally_only_with_headers`（CSP 含 `img-src 'self'`）。
   - 超大请求体（5000 字节）连发 30 次每次都收到 413，PUT 带请求体连发 30 次每次都收到 405（`test_oversized_body_is_drained_so_the_reply_arrives`、`test_put_with_body_is_drained_so_the_405_arrives`）——5.5 的执行期修订（拒绝的请求同样排空）生效。

9. **坏数据：通过。** `departments.json` 损坏时各部门显示默认名、页面底部报出这个文件，此时改名被拒（500）；文件恢复后改名成功。
   - 冒烟第 8 项（截图 `item8.png`）：文件改坏后三个标题都是机器名、底部有“读不出的记录：departments.json”；这时改名，标题不变、标题栏下“没保存成功”；文件改回去后再改名成功（提示与错误行都消失）。
   - 断言：`test_corrupt_departments_file_shows_default_names`、`test_corrupt_file_refuses_to_write`（坏文件时拒绝写、原样留着、不留半截文件）、`test_rename_reports_save_failure`（HTTP 层 500 固定正文、终端一行、文件恢复后 200）。

10. **界面拉起的 router 不依赖界面进程：通过。** 强杀界面服务进程后，它拉起的 router 仍在写心跳。
    - 断言：`test_router_outlives_the_process_that_started_it`（真拉起后**强杀**启动它的进程，1.6 秒内两次心跳的 `ts` 相差 1.213 / 1.208 秒，router 仍在写心跳、进程仍活）。
    - 说明：自动化里强杀的是“启动它的进程”（在测试中扮演界面服务的角色）；“关掉跑着 `link ui` 的终端窗口”留给操作者（下面两项的第 2 条）。

11. **回归：通过。** 全量测试通过；第 2 节列的四处断言按新行为调整，其余现有测试不变。
    - 第二期最后一个功能任务提交后全量 **214** 个全绿（约 40 秒）；本任务（文档对齐与帮助文字）加 3 条后 **217** 个。
    - 四处调整：快照断言的 `['harnesses']` 改成 `['departments']`；`test_only_two_get_paths_exist` 改名 `test_only_listed_get_paths_exist`（POST 只认列出的路径）；页面仍只有一处 `fetch(`（`test_page_posts_through_the_one_request_function`，轮询与三个 POST 共用同一个请求函数）；`test_serve_sweeps_after_routing_every_round` 的 Mock 配上 `stop_requested` 返回假。

**待操作者执行**（结果留空待补）：

- 在 PowerShell 里执行 `& <PY> <主检出的 link\cli.py> ui`（合并之后），用自己的真实数据走一遍第 1 到 5 条，把结果补进本节；
- 让 router 在线时直接关掉这个 PowerShell 窗口，再执行 `& <PY> <主检出的 link\cli.py> status`——以它打印的“router：在线”为证（界面拉起的 router 不随终端窗口消失）。
