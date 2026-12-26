# Link 跨电脑 Agent 双向异步通讯实施计划

> **执行者须知**　逐项使用 `superpowers:subagent-driven-development` 或 `superpowers:executing-plans`。用复选框记录进度，每项独立验证、提交。

**目标**　开发 Agent 推送 PR 后通过 Link 直接请求评审。评审 Agent 空闲后处理并回信，双方跨电脑、跨重启延续同一连接，无需轮询 GitHub 评论。

**架构**　Center V2 增设独立的认证通讯接口，持久保存设备目录、连接和待投递消息。Link Router 负责本地收发、长轮询与空闲唤醒，工作台负责用户授权和换绑，原生 CLI 提供 `mail` 子命令。两个仓库按同一份协议拆成可独立验证的阶段。

**技术栈**　Windows 11、Python 3.12、标准库 sqlite3 / http.client / unittest、现有 ConPTY 和工作台原生 JS。沿用现有 HTTPS 与 Bearer 认证。

**设计依据**　[跨电脑 Agent 双向异步通讯设计](../specs/2026-12-26-link-anything-agent-messaging-design.md)，执行前一起阅读。以下接口名、存储布局和默认值为实施建议。

## 全局约束

- 两个仓库各自提交。Link 基线 `b7191ad`，Center 使用 `native-center` 基线 `080e2de`，避免误改 `center-relay`。先核对工作树和现有改动。仅在临时数据目录、回环端口及测试凭据下自动测试。
- 中文文档和注释，程序 print 与 plot 使用英文。遵守项目命名、尽早返回及最小改动规则。若单文件改动超过 50%，按项目约定先备份再重写，验证后清理备份。
- 保持旧版 ask/answer、共享答疑、旧命令和现有 Center 客户端兼容。仅唤醒已运行的绑定会话，不创建或恢复进程，不自动合并，不引入 MCP、群聊、自动轮数限制或 GitHub 轮询。
- 禁止把本机路径、原生会话 ID、终端内容、凭据写入目录或跨机消息元数据。远端正文和附件仅作数据，禁止拼接成命令。附件权限约束传输类型，不能阻止把源码作为普通文本粘贴。

## 评审重点

1. 知道私有 ID 也不能反向新建连接，但可用私有方先建立的有效连接回信（任务 2）。
2. Center 保存后发送方关机，接收端写盘后丢失确认，重启仍只显示一份（任务 3、7、11）。
3. 文件伪装成图片或撤权后沿用旧下载引用均应被拒绝（任务 4）。
4. 换绑瞬间旧会话拿到迟到提示，不能领取，新会话继承完整历史（任务 5、9）。
5. 忙碌、状态未知、切换供应商或监听中断时不打断用户，恢复空闲只发一次有效提示（任务 9）。

## 执行位置与接口约定

在 Link 根目录准备 PowerShell 会话。后文 C 任务在 Center 根执行，L 任务在 Link 根执行。所有路径相对各自仓库。每项列出测试、修改和新增文件，提交只包含该项文件。

```powershell
$link_root = (Get-Location).Path
$env:LINK_CENTER_DIR = 'C:\Users\kang\Documents\project\link_anything\.worktrees\native-center'
git status --short --branch
git -C $env:LINK_CENTER_DIR status --short --branch
py -3.12 -m unittest tests.test_sessions tests.test_native_ask tests.test_relaylink -v
Set-Location $env:LINK_CENTER_DIR
py -3.12 -m unittest tests.test_core tests.test_server -v
Set-Location $link_root
```

记录基线失败。任务 1–4 交付可单测的 Center，5–6 交付本地身份与收件箱，7–10 完成跨机联调及用户入口，11 验证发布。状态修改须在事务中完成，网络等待不得持有本地锁。

- 新接口统一 `POST /v2/mail/<op>`，请求为 `{v:2, instance, device_id, ...}`。服务端从认证获得 user_id，校验 agent_id 所属设备。地址为 `(user_id, device_id, agent_id)`，本地数据另按 Center URL 隔离。新建 ID 为不透明字符串。成功返回 JSON，失败返回稳定 error 码。
- 名片含地址、name、visibility、direction、images、files、online、can_connect。protected 的 users 名单只传给 Center。通讯配置与原问答 role 分开。用户确认前不发布。
- 消息含 `connection_id, conversation_id, message_id, reply_to, sender, recipient, kind, body, created_at, attachments`。新话题生成 conversation_id，reply_to 可空。Center 分配收件箱序号 seq。消息本地待发、Center 已保存、收件端已落盘、会话已领取各自独立，request 的待回复状态另计。
- 采用设计提案中的三项默认规则。双方图片和文件授权取交集，request 需要双向文字权限，同一持久连接允许多条对话。每条消息按当前实际方向校验。重新授权不自动释放积压。

---
### 任务 1　C · 多设备登记与通讯录

**文件**　修改 `center.py`、修改 `core.py`、新增 `mail.py`。新增测试 `tests/test_mail_directory.py`。

**接口**　依赖 SharedRelay.authenticate(header) → user_id。交付 mail.handle(db_path, user_id, op, data) → dict，支持 register、contacts。

- [ ] 1. 编写 `test_two_devices_same_user`，核心断言 `self.assertEqual({c['device_id'] for c in cards}, {'pc1', 'pc2'})`。同一账号两个实例登记不同设备，重启后两张名片仍在，超时仅标离线。未认证、冒用其他设备、旧实例覆盖新配置均拒绝。旧 poll 的单用户冲突保持原行为。register 返回当前认证用户 ID。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_directory -v`。预期新增路径返回 404。
- [ ] 3. 在 center.py 的认证分派与路径白名单加入 mail，服务启动用 --mail-db 指定持久库，未配置时旧服务照常工作。mail.py 初始化 devices、agents 表，设备键为用户和稳定设备 ID，实例占用沿用现有在线窗口，目录按访问者计算 can_connect。只接受已认证用户自己的名片，配置带版本，拒绝旧写入。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_directory -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- center.py core.py mail.py tests/test_mail_directory.py`，核对暂存差异后执行 `git commit -m "feat: 支持多设备目录" -- center.py core.py mail.py tests/test_mail_directory.py`。

### 任务 2　C · 持久连接与权限裁决

**文件**　修改 `mail.py`。新增测试 `tests/test_mail_access.py`。

**接口**　依赖 任务 1 的 handle。交付 mail.authorize(db, sender, recipient, kind, media, connection_id) → None，拒绝抛 core.Rejected。增加 connect、disconnect、connections。

- [ ] 1. 编写 `test_private_opens_public`，核心断言 `self.assertEqual(first['connection_id'], again['connection_id'])`。私有可见但外人主动连入失败，私有方连公开后可在同一连接反向发起新话题。覆盖 protected 名单内外、同账号、并发重复连接、第三方断开、断开后重连及重启。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_access -v`。预期connect 未识别。
- [ ] 3. 连接表用无序地址对保证仅一个有效连接，另存原发起方和目标。只在建连时按目标判断 public、protected、private。变更目标权限时复核原发起资格，撤销即失效。每次收发检查有效连接、双方方向及内容交集，单向 request 拒绝。断开后新建分配新 ID。记录断开与撤权，任务 3 在同一事务中冻结受影响的未领项。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_access -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- mail.py tests/test_mail_access.py`，核对暂存差异后执行 `git commit -m "feat: 持久连接与权限校验" -- mail.py tests/test_mail_access.py`。

### 任务 3　C · 离线队列、重投与手动恢复

**文件**　修改 `mail.py`、修改 `center.py`。新增测试 `tests/test_mail_queue.py`。

**接口**　依赖 任务 2 的 authorize。交付 handle 增加 send、poll、ack、restore、check、taken。send 返回 message_id、seq、status，poll 返回 items，ack 指明收件设备及消息 ID。

- [ ] 1. 编写 `test_restart_before_ack`，核心断言 `self.assertEqual([m['message_id'] for m in replay], [mid])`。模拟提交后重启、取件后丢确认、重复确认、伪造确认、同 ID 不同正文、并发发送和队列满。撤权冻结，重新授权仍不投递，restore 后只投一次。保留未领取状态，新增 check、taken 操作，为已落盘未领取项同步冻结，taken 幂等。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_queue -v`。预期send 无持久结果。
- [ ] 3. 增加 messages、receipts 表，按发送地址和消息 ID 唯一，入库前检查字段、长度、关联消息及对话双方。事务提交后才返回 stored。按 seq 长轮询，复用 core.MAX_ITEMS、MAX_QUEUE 和条件变量，读不删除，确认后释放正文，保留去重摘要及关联元数据。仅权限所有者可手动恢复，须复核双方授权。冻结项跳过，重连恢复时记录新连接授权，保留原消息 ID。禁止按旧 HOLD 清除离线消息。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_queue -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- mail.py center.py tests/test_mail_queue.py`，核对暂存差异后执行 `git commit -m "feat: 实现离线投递和幂等确认" -- mail.py center.py tests/test_mail_queue.py`。

### 任务 4　C · 离线图片和文件传输

**文件**　修改 `mail.py`、新增 `mail_files.py`、修改 `center.py`、新增 `requirements-mail.txt`。新增测试 `tests/test_mail_files.py`。

**接口**　依赖 任务 2 的 authorize 与任务 3 的 send、ack。交付 mail_files.handle(db, user_id, op, data) → dict，包含 upload、download。附件描述为 attachment_id、name、media、size、sha256。

- [ ] 1. 编写 `test_source_renamed_as_image`，核心断言 `self.assertEqual(result['error'], 'media_denied')`。禁用文件时拒绝改名为 PNG 的源码。允许图片时图片通过，允许文件时 .py 原字节通过。覆盖越权下载、错序块、损坏、撤权、路径穿越、重复上传及重启续传。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_files -v`。预期upload 路由缺失。
- [ ] 3. 使用 256 KiB 原始块加 Base64，保持单次请求在现有 4 MiB 上限内。暂存块绑定发送者、目标连接、消息和偏移，重复块必须内容相同。完成时核验总长和摘要，图片按实际可解码格式验证，在 requirements-mail.txt 声明 Pillow，在 Center 测试环境运行 `py -3.12 -m pip install -r requirements-mail.txt`。使用 Pillow 验证并重新编码 PNG/JPEG 后按最终字节校验，其他类型走文件权限。下载只允许指定收件方，逐次复核，全部附件落盘后才能 ack。确认后清理内容，清理未提交孤块不得影响已保存消息。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_files -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- mail.py mail_files.py center.py requirements-mail.txt tests/test_mail_files.py`，核对暂存差异后执行 `git commit -m "feat: 受权限约束的附件中转" -- mail.py mail_files.py center.py requirements-mail.txt tests/test_mail_files.py`。

### 任务 5　L · 稳定身份、解绑与换绑

**文件**　修改 `link/sessions.py`、修改 `link/peers.py`、新增 `link/mail_store.py`。新增测试 `tests/test_mail_identity.py`。

**接口**　依赖 sessions.join_session、session_for、leave_session 和 peers.configure。交付 mail_store.bind(store, agent_id, session_id) → int，mail_store.identity(store, session) → dict，含地址和 binding_version。session_id 指本地接入记录键。

- [ ] 1. 编写 `test_rebind_rejects_old_session`，核心断言 `self.assertGreater(new_version, old_version)`。用 tests.test_peers.make_user 建立临时项目，首次沿用 agent_id，解绑后在同一设备项目绑定另一 CLI。旧身份不可访问，双绑定、跨项目和切换 Center 后串读均拒绝。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_identity -v`。预期mail_store 不存在。
- [ ] 3. 在 Link 数据根创建 mail.sqlite3，独立持久 device_id，通讯身份与 cli_sessions 中当前会话键分开。按 native、cli_sessions 既有锁顺序和数据库事务更新唯一绑定与版本。leave_session 删除原生记录前撤销绑定，保留身份和历史。换账号或 URL 隔离目录、旧任务和凭据，不迁移授权。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_identity -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- link/sessions.py link/peers.py link/mail_store.py tests/test_mail_identity.py`，核对暂存差异后执行 `git commit -m "feat: 分离通讯身份和会话绑定" -- link/sessions.py link/peers.py link/mail_store.py tests/test_mail_identity.py`。

### 任务 6　L · 本地收发、请求关联与历史

**文件**　修改 `link/mail_store.py`。新增测试 `tests/test_mail_store.py`。

**接口**　依赖 任务 5 的 identity 和绑定版本。交付 mail_store.enqueue(store, session, envelope) → str、ingest(store, envelope) → bool、take(store, session, event) → list、history(store, session, conversation_id=None, before=None) → list。

- [ ] 1. 编写 `test_reply_settles_only_named_request`，核心断言 `self.assertEqual(pending_ids, [second_id])`。同一话题有两项请求，回执、无关消息和跨对话引用不能结清。回复可提出新请求。重复 ingest 不重复入箱，换绑后分页可见全部收发、未读和已领待答，旧事件失效。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_store -v`。预期enqueue 尚未定义。
- [ ] 3. 以稳定身份分区保存收发记录、待发状态、待答及领取进度。事务内二次校验绑定与事件，按 seq 领取未读项。history 用本地递增记录号游标，查询不改变未读。已领未答只提示接手，避免重做外部操作。双方记录关联回复，未获接受的发件不能提前结清请求。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_store -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- link/mail_store.py tests/test_mail_store.py`，核对暂存差异后执行 `git commit -m "feat: 持久收件箱与请求关联" -- link/mail_store.py tests/test_mail_store.py`。

### 任务 7　L · 独立中转与附件落盘

**文件**　新增 `link/mail_sync.py`、修改 `link/relaylink.py`、修改 `link/router.py`。新增测试 `tests/test_mail_sync.py`。

**接口**　依赖 任务 1–4 的 HTTP 契约、任务 5–6 的本地库及 peers.config。交付 mail_sync.exchange(store, settings) → None、mail_sync.run(store, stop) → None，mail_sync.call(store, op, data) → dict。

- [ ] 1. 编写 `test_ack_only_after_local_commit`，核心断言 `self.assertEqual((ack_count, inbox_count), (1, 1))`。首次写盘失败不得确认，第二次成功后丢回执再投只留一份。模拟旧 poll 冲突、404、换账号、附件不足、下载中撤权。拒绝时本地不得暴露半份附件。已落盘未领的消息在领取前向 Center 校验当前权限和冻结记录，断网暂缓，撤权事件须同步至本机。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_sync -v`。预期mail_sync 未导入。
- [ ] 3. 提取 relaylink._post 的认证传输复用部分，保持旧接口行为。Router 单独启停通讯线程，先登记同步权限，再上传待发、长轮询收取。每轮核对配置代次，旧响应丢弃。附件在发送时快照，下载按 ID 写入受控临时目录，核对摘要后原子落盘。ingest 提交成功或确认已有完整副本才 ack。断网退避重试，明确拒绝记录原因，旧 Center 显示不支持。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_sync -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- link/mail_sync.py link/relaylink.py link/router.py tests/test_mail_sync.py`，核对暂存差异后执行 `git commit -m "feat: 独立同步消息及附件" -- link/mail_sync.py link/relaylink.py link/router.py tests/test_mail_sync.py`。

### 任务 8　L · Agent CLI 与接入说明

**文件**　修改 `link/cli.py`、修改 `link/native_cli.py`、新增 `link/mail_cli.py`。新增测试 `tests/test_mail_cli.py`。

**接口**　依赖 任务 5–7 的 identity、enqueue、history、call。交付 mail_cli.main(argv, store, session) → int，通过原生入口 mail 分派。

- [ ] 1. 编写 `test_send_without_waiting_for_reply`，核心断言 `self.assertEqual((exit_code, result['status']), (0, 'pending'))`。覆盖唯一名称、重名需完整地址、多对话、关联回复、附件、空正文、身份冒用、断线待发和未经授权连接。旧 send、inbox、connect、ask、answer 保持原分派。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_cli -v`。预期mail 未进入原生入口。
- [ ] 3. 在 cli.main 的 native 列表增加 mail，native_cli.main 提前分派。提供 mail contacts、connect <address>、connections、disconnect <id>、send <id> --type message|request|notify --body <text>、reply <message_id> --body <text>、inbox、history [--conversation ID] [--before N]。发件支持 --image、--file、--conversation，回复可指定类型。支持 --json。仅从绑定推导发送方。发送本地持久化即返回，接入说明强调 notify 无需礼貌回复。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_cli -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- link/cli.py link/native_cli.py link/mail_cli.py tests/test_mail_cli.py`，核对暂存差异后执行 `git commit -m "feat: 提供独立原生通讯命令" -- link/cli.py link/native_cli.py link/mail_cli.py tests/test_mail_cli.py`。

### 任务 9　L · 空闲唤醒与按事件取件

**文件**　新增 `link/mail_wake.py`、修改 `link/workspace.py`、修改 `link/provider_switch.py`、修改 `link/router.py`、修改 `link/adapters/codex.py`、修改 `link/mail_cli.py`、修改 `link/native_cli.py`。新增测试 `tests/test_mail_wake.py`。

**接口**　依赖 任务 6 的 take、任务 8 的 mail 入口，已有供应商状态和原生后台监听。交付 mail_wake.sweep(store) → None、mail_wake.watch(store, session, timeout) → str；mail watch --once 和 mail take --event ID。

- [ ] 1. 编写 `test_busy_then_idle_coalesces`，核心断言 `self.assertEqual((notices_while_busy, notices_after_idle), (0, 1))`。逐个模拟 Codex、Claude、dsh。状态未知、过期、退出、切换、监听丢失、旧绑定均不发。空闲恢复两封信一个提示，未领超时重试，已读无重放，通知不含正文或文件名。用 check 校验后本地事务领取，再可靠补交 taken。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_wake -v`。预期没有独立消息唤醒路径。
- [ ] 3. 工作台将绑定版本、进程状态及带时效的空闲信号写给 Router，核对 provider_switch 的 codex_busy、Claude 钩子和 dsh 状态。外接终端采用客户端可验证的任务结束事件，无信号显示等待，禁止凭静默时间猜测空闲。Router 在 native_wake.sweep 旁独立调度。Codex 固定 queue 提示，Claude/dsh 后台 watch 返回事件并按接入说明重新监听。每个绑定仅一个有效事件，领取复核绑定和权限，避免把取件动作自身识别为新的用户任务。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_wake -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- link/mail_wake.py link/workspace.py link/provider_switch.py link/router.py link/adapters/codex.py link/mail_cli.py link/native_cli.py tests/test_mail_wake.py`，核对暂存差异后执行 `git commit -m "feat: 空闲会话合并收件提醒" -- link/mail_wake.py link/workspace.py link/provider_switch.py link/router.py link/adapters/codex.py link/mail_cli.py link/native_cli.py tests/test_mail_wake.py`。

### 任务 10　L · 用户授权、换绑与恢复操作

**文件**　修改 `link/workspace.py`、修改 `link/static/workspace.html`、修改 `link/static/sessions.js`、修改 `link/static/workspace.css`、修改 `link/mail_store.py`。新增测试 `tests/test_mail_workspace.py`。

**接口**　依赖 任务 1–9 的配置、绑定和通讯状态。交付 工作台操作 mail_configure、mail_rebind、mail_disconnect、mail_restore，沿用现有受保护工作台请求入口。

- [ ] 1. 编写 `test_rebind_requires_owner_confirmation`，核心断言 `self.assertEqual(binding_after_cancel, binding_before)`。未确认不发布。检查三种开放范围、方向、名单和图片文件独立开关。私有可见但不可点连接，取消换绑不生效，重授权后需手动恢复，Agent CLI 无权改配置。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_workspace -v`。预期工作台尚无通讯配置动作。
- [ ] 3. 为工作台增加单独通讯设置和连接列表，不走 _session_op 的专职答疑锁屏逻辑。文字固定开启，附件默认关闭。确认换绑时展示旧新会话和历史授权范围。显示本地待同步、Center 已生效、离线、冻结和监听不可用。恢复操作明确展示所选积压项。管理操作需验证工作台令牌，禁止借 CLI 透传。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_workspace -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- link/workspace.py link/static/workspace.html link/static/sessions.js link/static/workspace.css link/mail_store.py tests/test_mail_workspace.py`，核对暂存差异后执行 `git commit -m "feat: 工作台管理通讯权限与绑定" -- link/workspace.py link/static/workspace.html link/static/sessions.js link/static/workspace.css link/mail_store.py tests/test_mail_workspace.py`。

### 任务 11　L · 双路由回归与发布验收

**文件**　修改 `docs/native_cli.md`。新增测试 `tests/test_mail_e2e.py`。

**接口**　依赖 任务 1–10，参照 tests/test_native_e2e.py 的临时 Center 与真实 Router 进程。交付 可重复运行的双机模拟用例及运维说明。

- [ ] 1. 编写 `test_review_survives_center_restart`，核心断言 `self.assertEqual((received_ids, pending_ids), ([review_id], []))`。分别使用同账号双设备及不同账号。A 请求评审后等 stored 再退出，重启 Center、B 接入，领取回复。A 换绑后验证历史及待回复状态，再走修改、复审、notify 和断开。补测撤权时冻结附件与手动恢复。
- [ ] 2. 运行 `py -3.12 -m unittest tests.test_mail_e2e -v`。先在测试夹具中暂时禁止接收同步，预期收件断言失败。
- [ ] 3. 恢复同步，用真实 HTTP 和隔离数据根执行全部场景。文档写明 --mail-db、目录权限、依赖、升级顺序、旧版本提示和手动验收步骤。用测试仓库、虚拟 PR 号和固定 SHA 做消息往返，不向 GitHub 发布或合并。
- [ ] 4. 重跑 `py -3.12 -m unittest tests.test_mail_e2e -v`，预期 OK，新增用例无跳过。
- [ ] 5. 运行 `git add -- docs/native_cli.md tests/test_mail_e2e.py`，核对暂存差异后执行 `git commit -m "test: 验证跨机评审与恢复流程" -- docs/native_cli.md tests/test_mail_e2e.py`。

## 发布前验证

- [ ] 在上述 PowerShell 会话运行两仓库回归。要求两个退出码均为 0，单独确认双路由套件实际执行，不能以缺少 LINK_CENTER_DIR 导致的跳过作为通过。

```powershell
Set-Location $env:LINK_CENTER_DIR
py -3.12 -m unittest discover -s tests -v
Set-Location $link_root
py -3.12 -m unittest discover -s tests -v
py -3.12 -m unittest tests.test_mail_e2e tests.test_native_e2e -v
```

- [ ] 在两台测试电脑上分别验证 Codex、Claude、dsh 的真实空闲与忙碌行为。记录客户端版本、绑定方式、实际收件顺序、唤醒次数及失败原因。没有可靠空闲信号的客户端标记未通过，不宣称已支持自动唤醒。
- [ ] 先升级测试 Center 并指定独立可写数据库，再启用两个 Link。用旧客户端验证问答，用新客户端连接旧 Center 验证明确降级。回退时停止新通讯线程，保留数据库、附件及本地历史，禁止清空队列或将消息改走旧问答。
- [ ] 验收结果写入实施交付说明，分别列出两仓库提交、自动化结果、真机证据和未通过项。以上是计划中的验证，编写计划时未执行产品测试。
