# link_anything 托盘常驻（双击启动＋托盘＋界面）设计

日期：2026-12-08；状态：**方案已批准**（用户 2026-12-08 回"可以"）；分支：待建（实施时定）。
参照：`C:\Users\kang\Documents\agent\changan\changan_chennel`（下称"参照工程"）。

## 1. 意图与为什么

用户 2026-12-08 的原话：

1. "你先把当前工程做成可以双击启动的工程，启动后隐藏终端，然后在右下角的托盘里面显示效果，双击托盘会进入网页，查看效果，整体呈现和agent/changan路径下的工程类似"
2. 就"双击之后看哪份数据"的答复："就是你目前现在浏览器里面能看到什么信息，我就希望看到什么信息呀。包括agent和工作流。"

要解决的事：现在要看界面，得开一个终端敲 `python …\link\cli.py ui`，那个终端得一直开着；没有托盘入口，也没有"退出"。

成功是什么样：双击一次 `start.cmd`，不出终端窗口，右下角出现托盘图标；点托盘，默认浏览器打开界面——通讯录里的 agent、工作流、桥接，都是真实的网络，和现在 `link ui` 看到的一样。

## 2. 现状（2026-12-08 查到的事实）

- **参照工程的做法**：根目录 `start.cmd` 用 `pythonw.exe` 拉起（无控制台）；日志写文件，起不来弹窗（pythonw 没控制台，不许静默失败）；pystray 托盘跑在主线程，图标按健康度变色，左键开网页，右键菜单四项。按 pystray 的 Windows 实现（`_win32._on_notify`），**每次左键抬起都触发默认项**——单击就开，双击会触发两次。
- **界面服务是现成的**：`link ui` → `ui.run` → `ui.make_server(data_root, port)`。只听 127.0.0.1；端口省略时自动挑空闲的；令牌现生成、**只存进程内存**，地址形如 `http://127.0.0.1:<端口>/#token=<令牌>`；`flows.resume` 续做上次没做完的 harness 流程（起的都是守护线程）；Ctrl+C 退出。页面上本来就能启停 router：`POST /api/router/start` → `ops.start_router`（把 `cli.py serve` 当分离的后台进程拉起，等心跳，最多 8 秒），`POST /api/router/stop` → `ops.stop_router`（写停止标记）。顶栏的圆点按 `store.router_alive()` 亮（心跳 5 秒内算在线；心跳文件坏了按不在线算）。
- **真实网络在"装好的那份"**：代码 `C:\Users\kang\.link_anything\link`（查的时候与仓库 `link/` 逐字节一致），数据 `C:\Users\kang\.link_anything\data`（router 正从那里跑，查的时候 5 个 agent、2 个值守）。仓库检出下没有 `data/`。数据根的规则：环境变量 `LINK_DATA`，否则 `<代码根>/data`——跟着代码走。
- **安装只拷代码**：`remote.install_local` 把 `link/` 拷到安装目录、写 `install.json`、把钩子指过去；不拷别的。
- **操作者命令防线**：`cli.require_operator_terminal`——`ZCODE_SESSION_ID` 在就拒绝（"操作者命令，请在自己的终端执行。"，退出 2）。`ui`、`serve` 都在名单里。
- **纯标准库的约束**：link 的代码要推到没外网的内网机，所以不引第三方依赖。远端自检（`link sync-probe`）import 的是写死的清单 `sync.LINK_MODULES`，不动态枚举。`zip_link_dir` 把整个 `link/` 打包给对面。
- **这台机器**：pystray、Pillow 装在 Python312 里（参照工程在用）。PATH 上排第一的 `pythonw` 是 conda 的 develop 环境，不是它；`pyw -3` 解析到 Python312。git 的 `core.autocrlf` 是 `input`，仓库里与检出都是 LF 行尾、没有 `.gitattributes`；参照工程的 `start.cmd` 就是 LF、纯 ASCII，正在这台机器上跑。pythonw 没有控制台：双击启动时标准输出、标准错误没有去处，`print` 出来的东西会丢（界面服务正是靠 `print` 往标准错误报错）。

## 3. 方案选择（用户 2026-12-08 批）

- **做法一（选）：托盘进程里直接跑现有的界面服务，router 仍是独立的后台进程。** 新增 `link/tray.py`，复用 `ui.make_server` 与 `ops.start_router`／`ops.stop_router`（网页按钮走的就是它们）。代码最少，行为和网页上点按钮完全一致。代价：router 与托盘是两个进程，"退出"托盘后 router 还在。
- 做法二（否）：router 也装进托盘进程，退出即全停——误点一下"退出"就停了全网的路由；`router.serve()` 有自己的退出路径和几个线程，进程内收尾要动它。
- 做法三（否）：托盘只做图标，页面另起一个 `link ui` 子进程——令牌在子进程内存里，要靠管道把地址传给托盘，两个进程还得互相照看生死。
- **库：pystray**（参照工程里用户已定），只在托盘启动时才 import。被否的：纯 ctypes 写托盘——多两百行 Win32 细节自己背；pystray 缺了会弹窗提示，不拖累别的命令。

## 4. 设计

### 4.1 启动器与安装

- **`start.cmd`**（仓库根目录，四行，纯 ASCII，不用标签、goto、多行括号块）：`cd /d "%~dp0"` 之后 `start "" "<Python312 的 pythonw.exe 绝对路径>" "%~dp0link\cli.py" tray`。解释器路径写死，照参照工程——PATH 上排第一的不是它（§2）。`cli.py` 用绝对路径：进程表里分得清哪个托盘是哪份代码的（写计划时冒烟脚本认错过人，改成绝对路径后清场才兜得住）。
- **`link install` 把 `start.cmd` 一并拷进安装目录**：源目录根下有这个文件才拷，没有不报错（对面的部署包与测试夹具可能只有 `link/`）。排在最后（`hooks on` 之后）：它拷不动不影响代码、安装记录与钩子这三步；拷不动原样抛出，不吞。
- **于是有两份启动器，各看各的数据**（数据根跟着代码走）：`C:\Users\kang\.link_anything\start.cmd` 看真实网络——**用户双击的是这一份**；仓库根目录那份是源文件，也是开发的沙盒：双击它会在仓库下建出 `data/`（已在 `.gitignore`），并拉起一个只认这份沙盒数据的 router，与真实网络互不相干。

### 4.2 入口：`link tray`（操作者命令）

- `cli.py` 加子命令 `tray`，带 `--port`（缺省 0，自动挑），归进 `operator_cmds`——zcode 会话内一律拒绝，与 `link ui` 同一道防线。分到它才 import `link.tray`。
- 端口校验与 `link ui` 同一套规则（0 到 65535 的整数、不能是 80——80 端口的 Host 头不带端口号，会被界面服务的校验拒绝）：不合法时弹窗一句原因、退出 1，不起服务。
- 钩子热路径不受影响：`cli.py` 只多一个子命令的解析与分发。`link.tray` **不进** `sync.LINK_MODULES`，也不被任何模块在顶层 import——对面没有 pystray，自检照旧全过。`tray.py` 会随 `link/` 被带到对面，只是不 import。

### 4.3 启动序列（`tray.run`）

按先后：

1. **端口校验**（§4.2）。
2. **重复启动检测**（在建目录、起服务之前）：Windows 命名互斥体（命名对象，进程死了系统自动放开，不留残锁），名字是数据根的散列——互斥体名只许一个部件（`Local\<名字>`），照搬带反斜杠的路径 `CreateMutexW` 会报 3（路径找不到；2026-12-08 实测）。已经被占＝这个数据根上有托盘在跑：弹窗"link 托盘已经在运行（数据根 …）"、退出 1；这一行日志要直接补写进 `tray.log`——此时日志还没打开，而 pythonw 下标准错误是 None，不补就哪儿都没有。除这一行以外什么都不建。Windows 之外不做这一步。
3. **日志**：`<数据根>/log/tray.log`（追加、UTF-8、按行刷），`sys.stdout` 与 `sys.stderr` 都指到它——界面服务原有的 `report_state_error`／`handle_error` 靠 `print` 报错，不接过来就丢了。在终端里跑也一样，终端上不出字。打不开：弹窗"起不了运行日志"、退出 1（数据根多半写不进，后面也起不来）。不轮转，与 `log/` 下其它日志一致（界面服务连续相同的错只打一次，量很小）。**日志里不许出现令牌**：不记带令牌的地址。
4. **加载 pystray、Pillow**（只在这一刻）：没装——弹窗"没有装 pystray。请在终端执行：`"<python.exe 的路径>" -m pip install pystray`"、退出 1。
5. **起界面服务**：`ui.make_server(数据根, port=port)`——令牌现生成、只存内存，不写任何文件。起不来（端口被占、数据目录建不了）：弹窗一句带系统给的原因、退出 1。接着 `flows.resume(server.store)`（同 `link ui`），续做的编号写日志。服务循环放守护线程。
6. **拉起 router**（后台线程，不挡图标出现）：持 `server.start_lock`（与网页的"启动"互斥——同一时刻只许一个在启停）调 `ops.start_router`。`started`／`already_running` 写日志；`no_heartbeat`（拉起了、8 秒内没等到心跳）与异常只写日志、不弹窗——界面照常可用，图标是灰的，页面上写着"router 不在线 · 点击启动"。
7. **托盘**（主线程，pystray 的要求）：见 4.4。
8. **退出**（菜单"退出"）：托盘停 → 等在途的菜单动作收尾（最多 10 秒；它们正在写的日志行要落盘）→ 界面服务收掉（`shutdown`＋`server_close`）→ 日志"已退出" → 退出码 0。**router 不动**——它本来就是独立的后台进程，和现在关掉 `link ui` 的终端一样。
9. **托盘自己出错**（`run()` 抛异常）：日志记整段、界面服务收掉、弹窗"托盘启动失败，详情见 log\tray.log"、强制结束进程、退出码 1（照参照工程）。必须强制结束：pystray 起托盘时拉的那个 setup 线程不是守护线程，托盘没就绪就出了错它还卡着，正常返回会让进程在退出时挂死——pythonw 下没人看得见。

### 4.4 托盘的外观与动作

```
托盘图标   ● 绿  (46,160,67)  router 在线            ○ 灰  (125,125,125)  router 不在线
悬停       link：router 在线 ｜ link：router 不在线
点击       默认浏览器打开 http://127.0.0.1:<端口>/#token=<令牌>
右键       打开界面 ／ 启动 router ／ 停止 router ／ 退出
```

- **图标**：64×64 的圆点加白色描边（同参照工程的画法）。
- **刷新**：每 2 秒读一次 `store.router_alive()`，与界面顶栏那颗圆点同一个口径（心跳文件坏了按不在线算）；状态没变不重设图标。
- **点击**：单击、双击都开网页；两次触发相隔不到 0.5 秒，第二次忽略（pystray 每次左键抬起都触发，不挡的话双击会开两个标签页）。浏览器打不开只记日志。
- **菜单**：启停两项的动作放后台线程跑——pystray 的菜单回调跑在消息线程上，启停各要等最多 8 秒，阻塞它会卡住托盘；打开界面留在消息线程（毫秒级的 `webbrowser.open`，而且连点去重的状态因此只被一个线程碰）。
  - 打开界面：同"点击"。
  - 启动 router：同 4.3 第 6 步，做完立刻刷新图标；已在线时 `ops.start_router` 自己返回 `already_running`，不动它。
  - 停止 router：`ops.stop_router`，结果写日志，做完刷新图标。不二次确认（照参照工程的"全部停止"；起回来也是一下）。
  - 退出：见 4.3 第 8 步。

### 4.5 不变的防线

界面服务原样：只听 127.0.0.1、Host 校验、令牌只存内存且放在 `#` 后面、写接口验过令牌才动盘。托盘只是换了一个宿主，不新增任何接口，也不放宽任何一条。

## 5. 目标 / 非目标 / 反目标

**目标**：双击启动、无窗口、托盘、点托盘开界面（§1）；看的是真实网络（§4.1）；启动时 router 不在线就拉起。

**非目标**：不改页面（`link/static/*` 一行不动）；不改 `router.py`／`ops.py`／`store.py`／`sync.py`；`link ui` 的行为不变；不把托盘做到对面机器（部署包不带启动器，对面也不装 pystray）；不固定端口（想固定自己给 `--port`）；不做开机自启；不改 router 与托盘的生死关系（做法二已否）。

**反目标**：双击后留着一个终端窗口＝失败；点开是空网络＝失败；为了让托盘跑起来，让 `link` 的别的命令变慢或依赖第三方包＝失败。

## 6. 测试

`tests/test_tray.py`：pystray、Pillow 用假模块顶替（不依赖机器上真装了 pystray），数据根用临时目录，弹窗与互斥体也换成可断言的桩。

1. 启动序列：服务起了（端口、令牌在 `server.url` 里）、`flows.resume` 被调、图标出现、启动即拉 router（`ops.start_router` 恰好调一次，且持着 `start_lock`）。
2. 图标：在线绿、不在线灰；心跳文件坏了按不在线；状态没变不重设图标。
3. 点击：开的是 `server.url`；0.5 秒内连点两次只开一次；隔久了再点照开。
4. 菜单四项的文案与动作：打开→浏览器；启动→`ops.start_router`；停止→`ops.stop_router`；退出→服务收掉、返回 0，且 `ops.stop_router` 没被调（退出不停 router）。
5. 致命错各弹窗一次、退出 1：重复启动、日志起不来、没装 pystray、端口被占；端口不合法／80 的拒绝同 `link ui`。
6. 日志里有启动与启停的结果行，**没有令牌**。
7. 托盘 `run()` 抛异常：日志有整段、服务收掉、弹窗、退出 1。

`tests/test_cli.py`：`link tray` 在 zcode 会话内被拒（"操作者命令"）；主命令 `--help` 的清单里有它。

`tests/test_remote.py`：`install_local` 把 `start.cmd` 拷进安装目录、字节相等；源目录没有 `start.cmd` 时不拷也不报错。

**真实进程冒烟**（仓库外副本、临时数据根、去掉会话变量的干净环境——沿用 `test_cli.py` 测"无会话"分支的既有做法）：`pythonw … link/cli.py tray --port <空闲端口>` → 进程在、`GET /` 200、`/api/state` 不带令牌 403、日志有启动行且没有令牌、router（pythonw 起的）写出心跳 → 结束进程。弹窗那几条路径只走单元测试（真弹窗要点掉，自动化里没法点）。

**基线**：`main@845f412`，`python -m unittest discover -s tests -t .`，数字以实施前实跑为准。

**留给用户的真机验收**（界面才能做的）：自己的终端 `python link\cli.py install` → 双击 `C:\Users\kang\.link_anything\start.cmd` → 托盘出现、不出终端窗口；点托盘，三个页签里是真实的 agent 与工作流；右键四项各试一遍；退出后 `link status` 里 router 仍在线。

## 7. 上线步骤（用户做）

1. 在自己的终端：`python link\cli.py install`——代码与 `start.cmd` 进 `~/.link_anything`，钩子重指向。
2. 双击 `C:\Users\kang\.link_anything\start.cmd`。
3. 正在跑的 router 不用重启：这次没动 router 的代码。

## 8. 裁定清单

**用户批的六条（2026-12-08）**：启动器放仓库根目录当源文件、`link install` 带进安装目录，看真实网络双击安装目录那份；启动时 router 不在线就拉起；绿／灰圆点与悬停文字；菜单四项；退出不停 router；单击双击都开、连点只开一次。

**其余是我在实施前定的（可推翻）**：

1. 入口做成操作者子命令 `link tray`（不是 `pythonw -m link.tray`）：防线白拿，`link --help` 里看得见。
2. 端口校验同 `link ui`；不固定端口，令牌规则一字不改。
3. 重复启动按数据根判、用 Windows 命名互斥体（名字是数据根的散列，只许一个部件——带反斜杠的路径实测报 3）；Windows 之外不做。
4. 日志 `<数据根>/log/tray.log`，标准输出与标准错误一并接过去；不轮转；不记令牌。
5. 拉起 router 放后台线程、持 `start_lock`；失败只记日志不弹窗。
6. 停止 router 不二次确认。
7. 连点的间隔 0.5 秒（Windows 双击间隔的缺省值）。
8. 启动器写死 Python312 的 `pythonw.exe` 绝对路径、纯 ASCII、四行简单形状（先例：`router.py` 的 `PY`／`CLI` 兜底常量、参照工程的 `start.cmd`）；`cli.py` 也用绝对路径（`%~dp0link\cli.py`）。
9. `install` 拷启动器排在 `hooks on` 之后；拷不动原样抛出。
10. `start.cmd` 不配 `.gitattributes`：LF 行尾下这种逐行执行的批处理实跑通过（参照工程正在跑），不为它多添一个文件。
11. 托盘自己出错时强制结束进程（`os._exit(1)`），不留挂死的后台进程（§4.3 第 9 步）。
12. 退出前等在途的菜单动作收尾，上限 `ops.START_WAIT + 2` 秒（§4.3 第 8 步）。

## 9. 验收记录（2026-12-09，分支 tray）

- **基线**：`main@845f412` 全量 1058 全绿（仓库外副本，374.997 秒）。
- **新增用例**：43 条——`tests/test_tray.py` 33、`tests/test_cli.py` 5、`tests/test_remote.py` 4、`tests/test_ui.py` 1（它加在 `_ServerTest` 里，子类连测试方法一起继承、跑两遍，所以全量多 43）；全量 `Ran 1102 tests in 371.966s`，OK。终审修复又添 1 条（`test_a_failure_in_the_middle_of_serving_is_logged_in_full`），全量 `Ran 1103 tests in 375.427s`，OK。
- **真实进程冒烟**：照 `start.cmd` 的真实形状（cmd → pythonw，没有控制台）起——托盘进程在、界面服务 `GET /` 200 且无令牌 `/api/state` 403、router 由 pythonw 起的托盘拉起并写出心跳、`tray.log` 有启动行与 `启动 router：started` 且没有令牌、同一数据根第二次启动被拦住并在日志里留了一行；清场后无残留进程、无残留目录。
- **写计划时抓到并修掉的真机问题**：①命名互斥体带路径会报 3 → 名字改成数据根的散列；②第二个托盘在开日志之前就被拦下，"已经在运行"那行在 pythonw 下无处可去 → 直接补写进 `tray.log`；③启动器用相对路径时进程表里认不出是哪份代码 → `cli.py` 改绝对路径。
- **留给用户的真机验收**（界面才能做的）：`python link\cli.py install` → 双击 `C:\Users\kang\.link_anything\start.cmd` → 托盘出现、不出终端窗口；点托盘三个页签里是真实的 agent 与工作流；右键四项各试一遍；退出后 `link status` 里 router 仍在线。
