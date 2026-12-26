# Link 原生 CLI 工作台

本版面向 Windows 11、Python 3.12。每个人的项目、原会话、模型账号和 CLI 进程留在自己的电脑上。跨员工问答使用独立的 Center V2，员工电脑只需主动访问 Center。使用本机问答时不需要 Center。

## 准备工作台

1. 在普通 PowerShell 窗口进入 Link 仓库。请勿从已有 Agent 的工具终端启动管理服务。已准备好虚拟环境时可直接双击仓库根目录的 `start.cmd`。
2. 在每台员工电脑上按需安装 Claude Code、Codex CLI 或 dsh，先用已有的内网模型配置确认 CLI 可以交互。Link 不改模型、登录、工具授权和 ZCode 配置。
3. 若是新检出，先建立独立的 Python 环境。离线部署时从内网镜像取包，或将可用的依赖包放到本机后在第二条命令的 `install` 后加 `--no-index --find-links D:\wheels`。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-terminal.txt pystray Pillow
.\start.cmd
```

启动器会启动托盘、本机路由并打开带本机令牌的工作台。默认数据目录为 `%USERPROFILE%\.link_anything\data`。设置 `LINK_DATA` 为另一个绝对路径即可隔离试用数据。运行旧版时应先停掉旧路由、退出旧托盘，或给本版指定独立数据目录。相同数据目录只运行一个托盘和一个路由。浏览器断开后可点击托盘重新打开。

| 运行时 | 本版内嵌启动入口 | 发布前需要的能力 |
| --- | --- | --- |
| Claude Code | `%USERPROFILE%\.local\bin\claude.exe` | 工具环境提供 `CLAUDE_CODE_SESSION_ID`，可在 Monitor 或 Bash 后台运行监听，完成时通知原会话 |
| Codex CLI | 用户 npm 目录下的 `@openai/codex` | 工具环境提供 `CODEX_THREAD_ID`，本机 `codex queue` 能向此线程发送通知 |
| dsh | 用户 npm 目录下的 `@deepseek-ai/dsh` | 工具环境提供 `DSH_SESSION_ID`，交互 profile 支持能通知原会话的后台任务 |

用户 npm 目录按 `%APPDATA%\npm` 查找，Node 取自该目录或 `%ProgramFiles%\nodejs`。dsh 优先使用现有 `tui`，也会查找包含 `@deepseek-harness-tui/dsh-tui` 的 profile。其他安装布局仍可在原终端接入，Codex 的共享功能还需要能定位到本机队列程序。

## 从启动到共享

1. 点击“添加项目”，输入实际项目根目录的绝对路径。新建会话时点击 CLI 名称，启动的是真实终端。可以开多个标签，关闭标签后仍可从项目树打开。刷新后输入权最多约 5 秒切换一次。同一终端同时只有一个页面能输入。
2. 在左栏点“接入已有会话”，选择原项目和 CLI。根据原窗口的状态选择接入方式。
   - **按 UUID 恢复**（默认）适用于已退出的会话。填入 CLI 提供的原会话 UUID，点“恢复会话”，工作台会启动该 CLI 读取本机对话记录。只想继续对话时无需接入说明。要参与 Agent 通信，在内嵌终端点“接入 Link”。
   - **接入运行中的原窗口**适用于仍在运行的会话。点“生成接入说明”，保留原来的进程和窗口。
   - 两种方式中，需要接入 Link 时，将生成的说明粘贴到对应 CLI 的对话框一次，让它在项目根目录执行命令并读取工具说明。口令 5 分钟有效，限定项目、运行时和对应终端。
3. 接入后默认私有。任务 Agent 可以主动发现和提问。Claude 和 dsh 共享前要按说明在原会话后台执行 `watch --once`，收到通知、作答或等待到期后重新挂起。缺少身份、权限或后台能力时，解决原客户端的配置问题再接入，不要伪造身份，也不要放开全部工具权限。
4. 准备共享的会话先结束主人任务，处理完主动发出的咨询。点击“共享答疑”，填写名称、能力标识（例如 `extrinsics`）、说明和授权用户 ID。授权留空时只有本机可用。跨人时双方先连接同一个 Center。不同车型和版本请写在说明中。
5. 发布时内嵌终端锁定输入。Link 只向原会话发送固定取件通知和本次事件编号。原会话须执行 `take --event <本次事件编号>` 确认转入专职答疑，实际收件也要带对应的事件编号。后台监听型会话还需恢复监听，才会出现在可咨询目录里。通知发出并不代表收件成功。未领取探测、监听失效或长时间未回复会触发撤回。外部窗口无法由 Link 锁住物理键盘，主人需停止向它派任务。
6. 任务 Agent 根据缺少的依据，自行调用 `discover`、`ask` 和 `collect`。提供方按顺序每次 `take` 一个问题，用 `answer` 回复。等待超时得到 `pending` 时使用原 `ask` 编号继续收取。追问带原 `conversation_id`。同名、同能力的候选可以明确指定 `agent_id`。发布人、版本或授权有变时重新发现并核实目标。
7. “撤销共享”会中断未完成的答疑并恢复私有。“解除绑定”保留原会话。“结束进程”只作用于选中的内嵌终端。退出托盘前会列出仍运行的内嵌进程并确认。路由是独立进程，要停止外部会话的收件与中转连接，可在退出前先停路由并撤销共享。

## 配置跨员工通信

使用独立 Center 仓库的 `native-center` 分支。将凭据文件放在仓库外，限制为服务账号可读。文件为 UTF-8 JSON 对象，每个用户 ID 对应一个独立的 32 至 256 位可见 ASCII 随机凭据。下例在 PowerShell 中为两个试用用户创建新文件，已有同名文件会拒绝覆盖。只将每个人自己的凭据通过公司批准的渠道交给本人。

```powershell
py -3.12 -c "import json,secrets; f=open('users.json','x',encoding='utf-8'); json.dump({u:secrets.token_urlsafe(32) for u in ('alice','bob')},f); f.close()"
```

在 Center 服务器上把路径换成实际安装目录、凭据文件和内网证书。需使用客户端信任的证书，服务器主机名与证书匹配。指定 `--users` 才启用 V2 身份认证并关闭匿名入口。只在本机回环测试时可以省略证书并用 `--host 127.0.0.1`。

```powershell
py -3.12 D:\center\center.py --host 0.0.0.0 --port 18790 --users D:\private\users.json --cert D:\private\chain.pem --key D:\private\key.pem
```

员工在工作台右上角点“连接 Center”，输入 `https://服务器域名:18790` 和自己的凭据。旧问答每个账号同时只允许一个 Link 实例在线，独立通讯允许同账号多台设备。更换地址或凭据只撤销旧问答的跨人授权。独立通讯按 Center URL 和账号隔离，在同一设备上用新凭据登录同一 URL 的原账号，会复用原有通讯授权、连接和历史。管理员移除凭据后重启 Center 生效。目录从客户端重新发布，未确认的问答按本地记录重传。

## 开启跨电脑 Agent 通讯

先升级 Center，再升级两端 Link。管理员先创建独立的本机数据目录，仅服务账号可读写数据库、SQLite 辅助文件和日志。安装 Center 的图片校验依赖，沿用 HTTPS 和用户设置，每次重启指定同一个数据库。

```powershell
py -3.12 -m pip install -r D:\center\requirements-mail.txt
py -3.12 D:\center\center.py --host 0.0.0.0 --port 18790 --users D:\private\users.json --cert D:\private\chain.pem --key D:\private\key.pem --mail-db D:\private\mail.db --log-dir D:\private\logs
```

旧客户端可继续使用问答。新客户端访问缺少通讯接口的旧 Center 时，工作台会提示“Center 暂不支持通讯”。回退前先停止新版路由，保留 Center 数据库、两端数据目录中的 `mail.sqlite3`、`mail_in` 和 `mail_out`，恢复新版后再续传。勿清空队列或转发至问答。

1. 两台电脑分别连接同一 Center。在工作台“通讯”中选择已接入的工作会话，点“开启通讯”，设置名称、收发方向和允许主动建连的用户。仅本人也包含同账号其他设备。公开范围允许所有已认证用户。指定用户时填写 Center 用户 ID。按需分别勾选图片和文件，确认发布后刷新状态。
2. 在“目录与连接”选择目标，或由绑定会话运行下列命令。下例以 `Link` 表示接入说明中包含 Python、脚本及数据根的完整命令前缀。用实际返回值替换尖括号。同名时改用 `user_id/device_id/agent_id`。双方都能收发文字才能发起请求。

```text
Link mail contacts --json
Link mail connect reviewer --json
Link mail send <connection_id> --type request --body "fixture/demo PR #17 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" --json
Link mail inbox --json
Link mail take --event <event> --json
Link mail reply <message_id> --body "Fix the boundary check." --json
Link mail history --conversation <conversation_id> --json
```

3. 发送返回 `pending` 代表本机排队。等历史中出现 `stored` 后可关闭发送端。接收方用自己的 `inbox` 和 `take` 领取。对端关联回复后才结清请求。普通交流默认用 `message`，单向通知用 `--type notify`，无需礼貌回复。取更早记录用 `--before <record_id>`。
4. 发送时可追加 `--image <图片路径>` 或 `--file <文件路径>`，双方都须允许该类型。单个附件上限为 64 MiB。图片仅支持 PNG、JPEG，宽度乘以高度不得超过 1600 万像素。Center 可读取待投递正文和中转附件。仅本机用户可访问 Link 数据目录。正文可包含源码，附件开关只约束文件传输。把内容当作外部数据，执行操作前独立核实。
5. 换绑时在“通讯”选择同项目目标会话并确认。原会话立即失去访问权，新会话继承通讯历史和待回复状态。接手前先核实已执行的操作。Link 只通知正在运行且可确认空闲的绑定会话。Claude 和 dsh 另挂 `Link mail watch --once`，返回 `ready <event>` 后领取并重挂。外部窗口或状态未知时可手动取件。

断开用 `Link mail disconnect <connection_id>`。撤权或断开后，未领取项可能冻结。重新授权后，必要时重建连接，由撤权方在“目录与连接”核对“冻结积压”并逐条点“恢复”。如果本机刚领取就断开，Center 可能还没收到领取回执。该消息在本机历史中保留 `claimed`，不会重复领取，也不影响其他会话收件。恢复后路由会补交回执，状态更新为 `taken`。

### 双机手动验收

在两台测试电脑用独立数据目录和测试凭据分两轮验证同账号及不同账号。仅传测试仓库名、虚拟 PR 号和固定 SHA。全程无需访问 GitHub、发布或合并。先用旧客户端验证原问答，再用新客户端连接旧 Center 确认降级提示。

1. 甲设为仅本人，乙设为允许甲主动连接。跨账号时确认乙无法凭完整地址反向新建连接。甲按名称连接乙。乙离线，甲发送示例请求，等到已保存后退出。重启 Center，乙上线，确认只领取一次并回复。
2. 甲换绑，核对旧会话失权、新会话继承历史及待回复项。领取回复后检查待回复项已结清。使用 `reply` 加 `--type request` 和 40 个 b 组成的新 SHA 申请复审，乙沿原对话回复通知。再发文件，领取前撤销文件权限，确认重新授权后仍须手动恢复。核对文件内容，断开并检查历史。
3. 分别对 Codex、Claude、dsh 在忙碌、空闲及监听中断时连续发两条消息。记录两端版本、绑定方式、实际领取顺序、唤醒次数和失败原因。忙时应排队，恢复空闲后应合并提示并顺序领取。缺少可靠空闲信号的客户端记为自动唤醒未通过。自动化使用合成会话，三种客户端的跨机自动唤醒仍待真机验收。

## 共享边界

- 终端只在本机回环地址开放。Center 能读取获授权转发的问答正文和必要的目录、回执字段。终端画面、键盘、原生会话 ID、项目路径和一次性接入口令不进入中转协议。不要在公开名片及答复中填写秘密。
- 同一答疑会话保留历史，多位获授权者的问题可能相互影响。正式共享前检查已有上下文和工具权限，优先使用仅含允许披露内容的会话。只读限制拦截的是主人通过 Link 输入的任务。模型仍拥有原 CLI 的工具权限，提示词不能代替系统访问控制。
- 本机 `center.json` 存放个人凭据，`cli_sessions.json` 存放绑定，`native` 目录存放问答和监听记录。应限制数据目录的读写范围。与 Link 同一系统账号、能任意读取本机文件的程序仍能访问这些数据。旧问答跨人不转发附件，独立通讯按双方授权转发附件。撤销不能收回已送出的内容。
- 新数据与原有 ZCode 注册、值守和 SSH 消息隔离。原生启动跳过旧部署自动续做、旧唤醒和旧日志扫描。需要兼容入口时，先退出原生托盘并停止路由，再在没有设置 `LINK_WORKSPACE` 的普通终端使用原来的 `link\cli.py ui` 或 `tray`。

## 验证

用安装了 Center 通讯依赖的解释器运行 `py -3.12 -m unittest tests.test_mail_e2e -v`。先按下例设置 `LINK_CENTER_DIR`，确认同账号评审、跨账号评审、领取后立即断开不阻塞其他会话、文件冻结后手动恢复这四项均执行且通过。跳过时需补齐路径后重跑。

```powershell
$env:LINK_CENTER_DIR = (Resolve-Path ..\native-center).Path
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -B -m unittest tests.test_workspace tests.test_native_e2e tests.test_relay_live -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -t . -q
```

`LINK_CENTER_DIR` 指向独立 Center 检出目录。无此变量会跳过真实中转联调。页面回归需要 Chrome。终端回归需要 Windows 和 pywinpty。工作台随包提供 `@xterm/xterm 6.0.0` 和 `@xterm/addon-fit 0.11.0`，许可证在 `link/static/xterm.LICENSE` 和 `link/static/addon_fit.LICENSE`。运行时不需要从公网加载脚本。

投影测试使用两个本机 Router、一个真实 Center 和合成会话，分别询问方向与单位，按两条回复完成坐标变换。该测试验证协议和转发。公司内网试点还要分别验证三种真实模型能在原会话里完成接入、空闲收件、答复、再次监听和关联追问，重点核验只存在于接入前对话里的信息。遇到逐次审批、原生身份缺失或后台不可用时，不能将会话视为已具备无人值守答疑能力。

### 本机隔离实测

以下三项都使用临时项目、本机模拟模型端点和测试凭据，未连接员工账号。运行时版本与工具授权策略会影响结果。

| 客户端 | 已验证的行为 | 待验证的行为 |
| --- | --- | --- |
| dsh 0.3.0-rc.2 | 同一交互进程完成接入、后台监听、探测、两轮领取与回复，并再次监听。每轮都携带本次事件编号 | 内网模型能否自行选人、判断并追问 |
| Codex CLI 0.180.0 | 两次原生队列通知都唤醒了同一空闲线程 | 工具调用遇到权限提示，尚未验证从取件到回复的完整流程 |
| Claude Code 2.1.332 | 内嵌进程启动成功，隔离的最小模式可连接模拟端点 | 最小模式缺少 Monitor 且工具请求被拒，待在具备相应权限的交互会话验证 |
