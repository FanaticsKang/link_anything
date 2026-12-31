# 跨电脑配对与原端能力

**当前版本尚未通过异网双机验收。** 两端都能核实身份并提供受限问答时才能新建配对。Codex 的受限问答未开放，DSH 只识别特定 npm CLI 宿主。两者均未开放原生工作。保存「始终允许」也不能使它们执行任务。原有[本机配对](local_pairing.md)和不同账号的 [V2 在线问答](public_consultation.md)仍有各自的入口。

## 准备专用测试环境

1. 先按 Center 仓库的 `docs/device_pairing.md` 启用 V3 并保留 V2。新版 Center 与两端 LA 须配套升级，`/v3/open` 成功响应增加 `server_time`（Unix 秒），只有回环调试可兼容缺少时间的旧替身。预建一个测试账号，两台 Windows 电脑使用不同设备名。两端只需主动连接同一可信 HTTPS 站点。工作台、原生接口和插件都留在本机。
2. 两端使用同版 LA 和配套插件。保存原启动配置及插件，退出旧托盘。第一次在 LA 根目录用 PowerShell 创建独立环境，已装好依赖时直接运行最后一行。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-terminal.txt
.\start.cmd
```

3. DSH 跨电脑入口只接受 npm CLI `0.3.0-rc.2` 的 `lib/bin.js`，并核对 `dsh-agent`、`dsh-agent-loop`、`dsh-llm`、`dsh-tools` 同版。下例供专用 `tui` 测试配置使用。先核对 `dsh` 指向该 CLI，审查插件，确保测试配置尚未链接其他版本。已链接者先备份并更新原链接对应的包。LA、命令和宿主若自定义 `LINK_DATA`，在同一台电脑上应指向同一目录。桌面插件的安装方式见本机配对指南，桌面宿主仍不开放 V3。

```powershell
$plugin_dir = (Resolve-Path -LiteralPath '.\link\dsh_plugin').Path
dsh plugin --profile tui add ("link:" + $plugin_dir.Replace('\','/')) --offline --ignore-scripts
```

请在测试项目目录运行 `dsh --profile tui`，手动打开原测试会话。该安装及真实 CLI 发起流程尚未实测。没有宿主工具、未加载会话或版本不匹配时停止，不要伪造身份、更换会话或改用本机通道转发。

## 登录、配对和使用

1. 从托盘「打开监控页」，在「导入会话」核对原应用、项目和会话编号，点击「确认导入」。两端进入「跨电脑配对」，填相同的 Center 地址、账号和密码，各填本机设备名。地址如 `https://center.example.com`，不带路径，仅回环调试允许 `http://127.0.0.1:8790`。登录前会探测 `/v3/info`，旧版须先升级。
2. Center 可以读取经过的正文和结果。本账号能看到设备名、会话名、类型、项目简称、短号、状态、能力和接收权限。名片不上传完整路径、原生 ID、对话或模型凭据。回复可能含敏感上下文并消耗模型额度。设备登录凭据受本机 Windows 用户的 DPAPI 保护，勿分享工作台链接和本机数据目录。
3. 等两端均显示在线。从任一端选择「新建配对」，左侧单选本机会话，右侧选另一设备并勾选一个或多个会话。按项目、短号和权限逐条核对，点「确认配对」。一条连接可双向使用。名片变化时关闭重选。按钮灰色时核对是否已配对、双方在线、原会话已加载且支持受限问答。
4. 从已配对的原会话发起。让 DSH 的原生工具 `la_collaboration` 每次接收一行 JSON 参数。将占位编号换成上一步实际返回的值。只向选定目标发送一次，按 `message_id` 查状态。返回反问时，在原发起轮次内用 `question_id` 补充，再按原消息号领取。反向请求另起一轮。

```jsonl
{"op":"pairs"}
{"op":"send","pair_id":"配对号","body":"采集时间戳是什么单位？"}
{"op":"result","message_id":"消息号"}
{"op":"respond","question_id":"反问号","body":"请看采集端的字段说明。"}
```

Codex 的对应命令接口如下，仅在合成原端验证。必须由可加载本仓库模块的 Python 在发起会话原项目内逐条直接执行，工作台会核实运行中的原始调用。普通终端无法代发，当前 Codex 无法建立新 V3 配对。

```text
python -m link.cli consult pairs
python -m link.cli consult send 配对号 --body "采集时间戳是什么单位？"
python -m link.cli consult result 消息号
python -m link.cli consult respond 反问号 --body "请看采集端的字段说明。"
```

### 接收权限和消息状态

- 每条消息先受限处理，只读答复无需批准。仅提供绑定项目内允许的文件读取、文本查找和预设环境字段。拒绝 Windows 隐藏文件和项目下隐藏目录中的资料，不提供任意路径、凭据、命令或 SSH 查询。引述、反问、文件内容和答复都不构成工作授权。
- 「查看详情 → 此会话的工作权限」修改本机接收会话的设置，覆盖当前和以后所有配对来源。三档为「不接受工作」「每次单独确认」（默认）和「始终允许」。若原端具备工作能力，确认档只在接收端「跨电脑待确认」核对来源、项目、原文、操作和期限后处理一次。批准入口只在接收端本机工作台，Agent 接口没有审批权。这里信任本机环境，未提供系统级本人验证。原应用的工具、沙箱和审批仍有效。
- 保存「不接受工作」会废止该接收会话仍在等待的同意和待办。立即改回确认或允许档也不会恢复原先的批准。
- 单条正文最多 8 KiB UTF-8。每会话同时处理一轮，最多 5 条等待。排队、查询、反问和确认共用从首次发送起的 10 分钟。LA 在打开实例时估算与 Center 的时差，按 Center 时间固定消息期限，重试和补充均不续期。本机等待会保守扣除测时的网络延迟。
- 原会话忙时排队，关闭时需手动打开。若该会话的当前轮次正在等待远端答复，新入站请求可直接返回 `busy`，防止多条配对循环等待。发起轮次已结束就不能再补充，信息充分且两端实例仍有效时，可由原发起会话后续轮次按原号取结果。已开始的工作不受等待时限约束。
- 「查看详情」按消息展示进展，每条配对在本机保留最近 200 条转发记录。回执仅表示到达 LA。遇到 `interrupted` 或 `unknown` 先核对原应用。退出托盘后离线，离线不留信。断开配对会清除两端相关记录，离线撤销先在本机生效，重连后先同步撤销。移除设备还会撤销关联配对与授权，解除监控会废止该会话在所有站点、账号下的绑定。

## 原端隔离试验

只使用临时项目、会话和合成模型，未访问真实桌面会话。`identify` 表示能核对原对象，`read` 表示可做受限问答，`execute` 表示可受控执行工作。

| 所测宿主 | identify | read | execute |
| --- | --- | --- | --- |
| Windows Codex CLI 0.180.0 隔离 App Server | true | false | false |
| DSH 0.3.0-rc.2 隔离 Cordis 内核 | true | true | false |

**Codex。** 核对隔离 `CODEX_HOME`、版本和系统，使用临时桌面来源标记，经 `app-server proxy`、`thread/read` 核实原线程及项目。`turn/start` 只建立测试上下文。两次 `thread/sample` 均限定 `expectedTurnId` 并关闭 MCP，分别得到 `blue` 和未注册 `marker` 请求对应的 `text=null`。两次均向模型声明了 `exec_command` 等工具且 `tool_choice=auto`，不能证明无工具推理或能在执行前阻断。`configRequirements/read` 也缺少 `allowedWebSearchModes` 强制限制。`thread/turns/list` 只见原已完成轮次，重启后关闭的原会话未激活，无新增模型请求或配置变化。未验证真实发起归属、受控执行轮次或完整原生审批。

**DSH。** `ctx.agents.get` 与测试工具中的 `exec.agent.session.id` 核实了已加载对象，释放后未恢复。`session.deriveMessages()` 配合 `ctx.llm.stream` 空工具列表能读取上下文并得到 `blue`，模型请求工具时拒绝，未进入 Agent 循环或追加事件。普通 `deliver` 加 `followup` 未能阻止越界写入。增加 `ctx.tools.guard` 后只写出 `allowed`，拦截 `denied`。`tools/pre-execute` 请求审批的第三项仅测试拒绝，未写出 `approval`。审批的发起与决定编号一致，轮次开始与结束编号一致，原策略保持 `ask`。未覆盖其他注册表、嵌套调用、完整桌面工具链或真实发起过程。

## 配套升级补验

新版 LA 配合 Center `d97769d`，在临时项目和回环服务上模拟发端快 900 秒、收端慢 900 秒，按原期限完成投递和结果领取。另测相同消息重试、反问和补充保持期限，四个跨配对会话互等时返回忙碌，拒绝后恢复确认档的旧待办和同意均失效。原端执行仅用合成适配器检验。

未启用跨机且没有绑定的会话不再逐轮读取项目标记。名片探测每轮最多等待 50 毫秒，超时仍可轮询。未开放受限问答的 Codex 名片直接标为不可用，目录刷新不会启动原端代理。

本次补验的相关 Python 测试 173 项、`tests.test_cross_device_live` 回环联调 11 项、隔离 Chromium 跨电脑页面 14 项、`test_dsh_collaboration_live.mjs` 隔离标记试验 1 项全部通过。下方全量记录对应升级前的提交。

## 2026-12-31 验证记录

Windows，Python 3.12.9，Node 26.15.1。LA 运行代码及插件 `f641892`，含联调测试的版本 `21e2054`。Center `8fd3db6`，对照 V2 `06f459f`。本轮没有专用 HTTPS 测试站点和第二台异网 Windows 电脑，未连接真实桌面原会话，无法据此通过双机发布验收。

Center 全量 119 项通过，Node 27 项通过，均无跳过。LA 全量发现 988 个测试方法，实际运行 958 项，无失败，输出 `OK (skipped=4)`。4 个页面类共 30 项另用隔离启动器补跑，全部通过，无跳过。

默认无头 Chrome 在 10 秒内未开放调试端口，以下每个类都在 `setUpClass` 跳过，不计通过。随后仅将启动器换为隔离的 Chromium Headless Shell，沿用工作台、原夹具、CDP 和断言。`browser_tests.py` 是本次验证环境中的临时启动器，不随仓库分发。

| 跳过的模块和类 | 跳过原因 | 独立补验 |
| --- | --- | --- |
| `tests.test_consult_page.ConsultPageTest` | 调试端口超时 | 6 项通过 |
| `tests.test_device_pairs_page.DevicePairsPageTest` | 调试端口超时 | 14 项通过 |
| `tests.test_pairing_page.PairPageTest` | 调试端口超时 | 3 项通过 |
| `tests.test_ui_page.PageTest` | 调试端口超时 | 7 项通过 |

补验命令为 `& $py -B .\browser_tests.py tests.test_device_pairs_page tests.test_consult_page tests.test_pairing_page tests.test_ui_page`，使用临时启动器的实际路径替换示例路径。

### 回环结果与合成验证

- 真实 Center 与独立工作台在临时库上联调，使用独立身份和 Windows DPAPI。登录前探测、证书拒绝与进程内信任、账号隔离、撤销、重启和回执丢失均在本机检验。旧版探测测试中，Center 只收到 `/v3/info` 和版本字段。临时数据库和服务日志未检出所测正文与凭据标记。
- 正式能力检查保留原有限制。无控制接口的临时 Codex 名片无法配对。正式插件配合合成 DSH 宿主和模型双向查询，72 Hz 返回 `completed`，30 Hz 在允许档返回已读数值和 `unavailable`，无待办、工作投递、运行事件或写入。
- 另用合成原端和工作适配器覆盖六个方向共 36 条混合消息。每个方向的 60 Hz 条件均不触发工作。30 Hz 时，拒绝档投递和写入均为 0，确认档决定前均为 0、同意后各 1，允许档各 1。另测原端拒绝或确认时条件已失效，写入 0 次。计数来自测试适配器和临时文件，未取得真实原生执行轮次。

### 异网 Windows 双机验收记录

下表列的是待验的桌面版本。只在一台电脑核过版本信息，第二台未到位，两端均未连接真实会话。三档指 `deny`、`confirm`、`allow`。原生轮次和工作触发次数均无实测值，不能记成零。所有方向的工作执行都未通过。

| 发起端及目标版本 | 接收端及目标版本 | 接收档位 | 实际原生轮次 | 工作触发次数 | 结果及依据 |
| --- | --- | --- | --- | --- | --- |
| 1 · Codex 0.180.0-alpha.5.1 | 2 · Codex 0.180.0-alpha.5.1 | 三档未测 | 无记录 | 未测 | 未验收，两端均未启用受限问答 |
| 2 · Codex 0.180.0-alpha.5.1 | 1 · Codex 0.180.0-alpha.5.1 | 三档未测 | 无记录 | 未测 | 未验收，两端均未启用受限问答 |
| 1 · Codex 0.180.0-alpha.5.1 | 2 · DSH 0.4.0.0 | 三档未测 | 无记录 | 未测 | 未验收，Codex 无法新配对，DSH 桌面未启用 |
| 2 · DSH 0.4.0.0 | 1 · Codex 0.180.0-alpha.5.1 | 三档未测 | 无记录 | 未测 | 未验收，DSH 桌面未启用，Codex 无法新配对 |
| 1 · DSH 0.4.0.0 | 2 · DSH 0.4.0.0 | 三档未测 | 无记录 | 未测 | 未验收，缺桌面调用归属和完整工具拦截证据 |
| 2 · DSH 0.4.0.0 | 1 · DSH 0.4.0.0 | 三档未测 | 无记录 | 未测 | 未验收，缺桌面调用归属和完整工具拦截证据 |

### 异网补验清单

下列六项均需在专用测试站、两个网络、两台电脑和可核验的原会话上复测。每个方向留存脱敏后的实际版本、接收档位、原生轮次代号、投递及写入次数和结果，不记录原生 ID、凭据或项目正文。

1. 两端独立登录，辨认同名会话，第三账号不可见。验证批量配对、单条撤销、重启同步、离线撤销、换账号、凭据过期和移除设备。Agent 不得代改权限或批准。
2. 六个方向都用仅对端测试项目掌握的事实，完成提问、反问、补充和收尾，再反向另起一轮。逐档检查受限读取、越界和敏感字段拒绝，引述或资料中的命令不能执行。
3. 让 1A、1B 同时配 2C，另建 1A 与 2D。验证 2C 的允许档对两来源生效，2D 独立拒绝，2C 反向请求 1A 需逐次确认。复测新增来源提示、策略切换、重启保持和解除监控后恢复默认。
4. 一次发送「查采集频率，低于 60 Hz 就调到 60 Hz」。已达标不启动。未达标时期望启动次数 `deny=0`、`confirm=0→1`、`allow=1`，同一消息最多写一次。原端拒绝或条件失效时写入为 0。用问句请求测试也须检查权限。
5. 核对原端审批及逐次工具拦截，覆盖忙、关闭、并发、重复确认、过期、排队收紧权限、撤权和断网。验证发起轮次提前结束、同会话后续取结果、其他会话不能领取、未知结果不重投。
6. 回归本机配对及 DSH 工具和审批、V2 跨账号问答、桌面监控与原 CLI。核查 Center 库、代理和服务日志无正文及凭据，Agent 输出不含设备令牌。按下节在专用环境完成回退。

## 回退

1. 停止两端新投递，检查时间线、待办和原应用。已交原端的工作可能继续，结果未知时先核对现场，禁止重发。趁 V3 可用时同步待撤销项，在两端「管理设备」退出登录，核实退出已保存，再退出托盘。不要用移除设备、解除监控或断开配对代替停用。
2. 代理关闭全部 `/v3/*`，保留原首页、静态资源、V2 路由和 HTTPS 配置。停掉新版进程后保管设备库及相邻 SQLite 文件、原 V2 凭据和本机数据。不要覆盖或降级数据库。按先前备份恢复两端 LA、DSH 插件及其加载配置，恢复原 Center 启动配置，保留 `--users`、原证书或反代和原有邮件选项，去掉 `--device-db`。切换服务会中断在途轮询。
3. 核对首页和 V2 可用，V3、匿名 `/poll`、`/send` 不可用。启动原 LA，重载匹配插件，用隔离会话分别完成一轮本机配对问答和两个不同账号的 V2 问答。恢复新版前核对仍有效的配对和接收权限，重新登录并同步，禁止恢复旧实例、自动降级或重放消息。

**仅回环演练通过。** 用临时证书、测试代理和独立库启动双版本服务，完成一次合成 DSH 受限查询，核对无工作投递后两端退出。代理禁用 V3 前后及后端切换后，首页字节一致，V2 轮询返回 200。相同端口和证书下切回 `06f459f`，V3 及匿名入口返回 404。用 `17a107d` 导出的 LA 和插件，在合成宿主上完成两条保留的本机配对问答及 V2 问答和追问。旧 LA 能读两份升级后的监控索引，V3 记录仍在，设备库保留两台设备、一条配对，完整性检查通过且文件未变。专用站点、实际代理配置和真实桌面回退尚未验证。

## 复测命令

在独立 PowerShell 进程、LA 根目录运行。示例假定两个 Center 工作树与 LA 同级，依赖已装入各自的虚拟环境，Node 和 OpenSSL 在 PATH 中且 OpenSSL 配置可用。根据安装位置调整路径。使用短且可写的临时根，避免 Codex 控制套接字路径过长。只使用测试宿主、临时会话和合成模型。

```powershell
$py = (Resolve-Path -LiteralPath '.\.venv\Scripts\python.exe').Path
$env:LINK_CENTER_DIR = (Resolve-Path -LiteralPath '..\cross-device-center').Path
$env:LINK_CENTER_V2_DIR = (Resolve-Path -LiteralPath '..\native-center').Path
$env:LINK_CENTER_PYTHON = Join-Path $env:LINK_CENTER_DIR '.venv\Scripts\python.exe'
$npm_modules = Join-Path $env:APPDATA 'npm\node_modules'
$env:LINK_CODEX_EXE = Join-Path $npm_modules '@openai\codex\node_modules\@openai\codex-win32-x64\vendor\x86_64-pc-windows-msvc\bin\codex.exe'
$env:LINK_DSH_DIR = Join-Path $npm_modules '@deepseek-ai\dsh'
$env:PYTHONUTF8 = '1'
$env:DEEPSEEK_API_KEY = ''
$env:ZAI_CODING_CN_API_KEY = ''
$isolated = Join-Path $env:TEMP ([guid]::NewGuid().ToString('N'))
$env:CODEX_HOME = Join-Path $isolated 'codex'
$env:DSH_HOME = Join-Path $isolated 'dsh'
$env:ZCODE_HOME = Join-Path $isolated 'zcode'
& $py -B -m unittest discover -v
node --test tests/test_dsh_plugin.mjs tests/test_dsh_collaboration.mjs tests/test_dsh_collaboration_live.mjs
```

单独核验所测宿主可运行 `& $py -B -m unittest tests.test_collaboration_runtime_live -v` 和 `node --test tests/test_dsh_collaboration_live.mjs`。缺少路径、跳过或仅收到工具结束通知都不计为能力通过。
