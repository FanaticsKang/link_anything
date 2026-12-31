# LA 与 Center 跨电脑 Agent 配对开发计划

> **执行说明**　使用 `superpowers:subagent-driven-development`（推荐）或 `superpowers:executing-plans` 逐项执行。用 `- [ ]` 跟踪进度，两个仓库分别提交。

**目标**　让同一账号下分处不同网络的两台 Windows 电脑配对原有 Codex、DSH 会话，通过一条消息完成查询、反问、必要的确认、执行和结果领取。

**架构**　Center 扩展独立的 V3 接口，持久化账号、设备、配对，在线转发消息。LA 在本机验证真实会话、保存接收策略、调度原端并在每次调用工具前检查权限。两端使用同一份协议约定，各自可以用隔离测试验证，最后接入同一台真实 Center。

**技术栈**　沿用 Python 3.12、SQLite、HTTPS 长轮询、Windows DPAPI、原生 JavaScript、DSH 宿主插件、unittest 和 Node 测试。仅 Center 的 V3 账号功能增加 `argon2-cffi`。

**设计依据**　[已确认的跨电脑配对 Spec](../specs/2026-12-31-cross-device-agent-pairing-design.md)，LA 提交 `17a107d`。下文的 V3 路径、参数、超时实现和模块划分是开发选择。

## 全局约束

- 双端主动连出，工作台、原生控制接口和插件留在本机。仅回环调试允许 HTTP。保留本机配对、V2 跨账号问答、现有 CLI、监控及未启用时行为。
- Codex ↔ Codex、Codex ↔ DSH、DSH ↔ DSH 均须双向实测。只使用已导入、身份可核实的原会话。忙时不插入，关闭时提示手动打开，禁止模拟输入、自动恢复和替代会话。
- 一个会话同时处理一轮，最多 5 条等待。排队、查询、反问、等确认共用从首次发送起 10 分钟。已开始的工作不受此等待期限限制。每条配对保留最近 200 条本机转发记录。
- 每条消息从受限处理开始。只读直接答复。实际工作按接收会话的「不接受工作」「每次单独确认」（默认）「始终允许」处理，涵盖当前及以后配对的来源。原应用的工具、沙箱和审批继续有效。
- 只信任接收端本机工作台处理用户决定，Agent 无管理入口。不提供系统级本人验证。Center 可读经过的正文，禁止写入持久层、日志或离线队列。不开通公开注册或团队管理。
- 中文注释和文档，程序打印和绘图用英文。保留 API，优先早返回。单个源码文件改动超过 50% 时按项目规则先备份重写，验证后再移除备份。

## 审查重点

1. 旧设备凭据重放或上一实例迟到的轮询不能顶替新登录，正常重新登录仍保留原配对（C2、L2）。
2. 双端反向同时配对、提交前对端改档、旧断开晚于重配时，避免重复、部分提交和误删（C3、L1）。
3. 「同意」按钮按下时条件可能已改变，重复回执和断电恢复都不能引发第二次写入（L5、L6）。
4. 反问、引用和项目文件夹带命令，或通过目录联接越过项目边界，都不能借「始终允许」获得执行（L4、L7）。
5. 发送者已结束本轮、原任务超过十分钟时同会话仍可取结果，中心重启或撤权后晚到的结果必须丢弃（C4、L3、J1）。

---

## 两个仓库如何衔接

| 顺序 | 可独立交付的内容 | 依赖 |
| --- | --- | --- |
| P1 | 逐项验证两类桌面原端能否满足只读和工具拦截要求，产出版本与能力记录 | 先做，未通过的能力不能上线 |
| C1 → C2 → C3 → C4 → C5 | Center 分支整合、账号设备、目录配对、消息和真实 HTTP 服务 | 可与 LA 的本机存储、读取和权限测试分别推进 |
| L1 → L2 → L3 | LA 本地数据、连接同步、消息调度 | 依据下方协议用模拟响应验证 |
| L4 → L5 → L6 → L7 | 受限读取、按会话授权、执行去重、Codex 和 DSH 原端接入 | 依赖 P1 和 L1～L3 |
| L8 → L9 | 命令与工作台接口、配对和确认页面 | 依赖 L1～L7 |
| J1 → J2 | 两份 LA 接真实 Center 联调，异网双机验收，发布和回退 | 依赖 C5、L9 |

**执行目录**　LA 指 `link_anything` 的开发工作区。Center 指独立 `center` 仓库的开发工作区。当前 Center 的 `main` 为 `6e0fead`，相对共同祖先 `f1124a5` 增加首页。桌面协议在 `native-center` 的 `3abdd2b`、`06f459f`。执行时先在 LA 和 Center 分别准备独立开发分支，核对两侧最新提交和差异。Center 从最新主线创建集成分支。不得用 LA 仓库跟踪 Center 源码，也不要覆盖首页。每个任务的路径、命令和提交均相对标注的仓库。

**测试约定**　在两个执行终端分别使用 Python 3.12 虚拟环境。PowerShell 中将 `$py` 设为对应解释器绝对路径。LA 终端将 `$env:LINK_CENTER_DIR` 指向 C1 合并后的 Center 工作区，真实协议测试另设 `$env:LINK_CODEX_EXE`。下文各任务「复跑」用同一条红灯命令，Python 应为 `OK`、Node 应为 `fail 0`，指定用例不能跳过。测试使用临时库、测试账号、模拟时钟和隔离项目。每个提交步骤先执行 `git add -- <所列文件>` 和 `git diff --cached --check`，然后执行 `git commit -m "<该步提交说明>" --only -- <所列文件>`。将尖括号内容替换为本任务的实际路径或说明，合并提交单独处理。

**已核对的起点**　下列命令在 LA 的 `17a107d` 和 Center 的 `06f459f` 上分别通过 37、9、55 项现有测试。只验证已有功能。当前 LA 虚拟环境没有安装 `argon2-cffi`，在 C2 的 Center 环境内准备。若本机 Git 的 `usr/bin/openssl.exe` 生成临时证书失败，使用下方已验证的进程内配置。

```powershell
# 在现有 LA 仓库根目录执行。开发联调时把路径换成 C5 所在工作区。
$py = (Resolve-Path -LiteralPath '.venv/Scripts/python.exe').Path
$env:LINK_CENTER_DIR = (Resolve-Path -LiteralPath '.worktrees/native-center').Path
$env:Path = "C:\Program Files\Git\mingw64\bin;$env:Path"
$env:OPENSSL_CONF = 'C:\Program Files\Git\mingw64\etc\ssl\openssl.cnf'
& $py -B -m unittest tests.test_local_pairs tests.test_consult_cli tests.test_desktop_consultation tests.test_consult_runtime tests.test_consult_live
node --test tests/test_dsh_plugin.mjs
Push-Location -LiteralPath $env:LINK_CENTER_DIR
try { & $py -B -m unittest tests.test_core tests.test_server tests.test_desktop_qa } finally { Pop-Location }
```

### 文件分工

| 仓库 | 文件及责任 |
| --- | --- |
| Center | `center.py` 挂载 V3 路由和启动参数，`core.py` 保留已合入的 V2。新增 `device_store.py` 存账号、设备、配对，`device_relay.py` 管在线目录、鉴权转发、回执和消息期限 |
| LA 数据与连接 | 新增 `link/device_pairs.py` 处理监控绑定、策略、配对缓存、历史及投递登记，`link/device_link.py` 处理设备凭据、HTTPS 和同步。由 `link/desktop_monitor.py` 接入监控生命周期 |
| LA 协作 | 新增 `link/collaboration.py` 管消息、反问、调度和确认，`link/collaboration_guard.py` 管受限读取和实际操作核验。复用 `link/consult_runtime.py`、`link/dsh_plugin/index.js` 识别原会话，新增 `link/codex_collaboration.py` 隔离新的原生轮次处理 |
| LA 入口 | `link/consult_cli.py`、`link/ui.py` 分开 Agent 与本机管理接口。新增 `link/static/device_pairs.js`，接入原工作台和现有配对样式。测试路径随任务列出 |

## 双端先约定的 V3 协议

所有接口用 `POST /v3/<路径>` 和 JSON，统一返回 `{v:3, ok:bool, ...}`，失败含 `error`。只接受规定字段，拒绝重复键、非整数版本、非有限数和超限正文。除 `info`、`login` 外使用设备 Bearer 凭据，服务端从凭据推导用户与设备。登录后每次托盘启动调用 `open` 取得新的 `instance_id`。后续请求带该值和 Center 进程的 `epoch`。重启后先重开实例、同步配对，旧实例上的消息不重放。

| 路径 | 请求 → 成功响应 | 约束 |
| --- | --- | --- |
| `info` | 空业务字段 → `collaboration:1` | 先探测再发送密码，旧版提示升级 |
| `login`、`open` | `username,password,device_name,installation_key` → `user_id,device_id,token,expires_at`。空业务字段打开 → `instance_id,epoch` | 安装随机值只在认证时提交，不能单独登录。每次登录轮换设备凭据 |
| `logout`、`devices/remove` | 当前实例退出或指定 `device_id` → 已失效设备编号 | 退出保留长期关系，移除撤销关联配对与安装绑定 |
| `poll` | `cards,timeout,acks` → `devices,cards,pairs,events` | 按账号返回完整设备与目录、本机相关配对和有效事件。先处理撤销，再消费事件。按现有 40 秒在线窗口，客户端轮询等待 1 秒 |
| `pairs/add`、`pairs/remove` | `source,targets[]` → `pairs[]`，或 `pair_id,revision` → 已断开的编号 | 新增端点带设备、会话、名片版本，批量事务。删除只针对指定代次 |
| `send`、`check` | `event` → `event_id`，或 `pair_id,revision,message_id,start` → 当前双方实例及有效状态 | 前者仅确认 Center 收到。后者供执行前核对配对与在线状态，不能作为用户批准 |

- 名片字段限定为 `device_id,agent_id,runtime,name,project_label,short_id,state,capabilities,policy,card_revision`。档位编码 `deny/confirm/allow`。展示名或策略变化换名片版本，配对版本独立。远端不可写策略。设备带 `device_id,name,online,instance_id`，配对带 `pair_id,revision,left,right`，左右端点均为 `(device_id,agent_id)`。
- 事件使用 `event_id,message_id,pair_id,revision,source,target,source_instance,target_instance,turn_id,kind,expires_at,body`，时间为 Unix 秒。首次 `kind=message`，令 `event_id=message_id`。其余 `received/question/supplement/status/result` 各有独立编号并引用原消息。身份字段为 LA 生成的不透明值，禁止原生 ID、绝对路径、凭据或发起端指定权限随包发送。
- 每次事件都核对两端当前实例、账号、方向和配对版本。反问和补充有 `ref`，状态和结果有 `state`，按类型校验。初始期限不得晚于服务端当前时间加 600 秒，后续事件沿用原值。正文限 UTF-8 编码后 8 KiB，沿用 Center 4 MiB 请求上限。超限明确报错。
- `poll.acks` 只确认事件已去重接收。`received` 表示对端 LA 接收。`status` 表示 `queued/waiting_open/waiting_confirmation/running`，终态 `result` 含 `completed/declined/busy/expired/unavailable/unknown` 和摘要。终态不可被迟到状态覆盖。相同编号不同内容返回冲突。无效会话或对象不可见、凭据失效、版本冲突、限速分别返回 404、401、409、429，格式错误返回 400。

## P1 · LA 原端能力验证

**文件**　新增 `tests/test_collaboration_runtime_live.py`、`tests/test_dsh_collaboration_live.mjs`、`docs/cross_device_pairing.md`。复用 `tests/test_consult_runtime_live.py:51-182` 的隔离原端测试方法。

**接口**　输入为隔离的原会话和无敏感信息的临时项目。输出为按宿主版本记录的 `identify,read,execute` 布尔能力与失败原因，供 L7 选择接入路径。

- [ ] 在两个原端各写 `test_native_turn_boundary`。检查 `assert source == expected_session`、`assert closed_activations == 0`、`assert denied_writes == 0`、`assert native_approval_seen`、`assert completed_turn == submitted_turn`。测试只操作隔离目录内的标记文件。
- [ ] 运行 `& $py -B -m unittest tests.test_collaboration_runtime_live -v` 和 `node --test tests/test_dsh_collaboration_live.mjs`，确认现有受限采样不能执行、普通 DSH 投递不能证明逐工具拦截。
- [ ] 在测试文件中接入真实版本的原生接口。Codex 使用隔离的 `CODEX_HOME`，DSH 在隔离宿主中加载测试插件。未指定测试会话时跳过并记录原因。Codex 核对当前桌面代理、原线程、无工具采样、受控新轮次和工具调用前回调。DSH 核实宿主真实发起方、无工具推理、已加载对象及工具调用前阻断。用同一任务先允许一个操作、再拒绝超范围操作，核实未改变用户原设置。
- [ ] 复跑，在操作说明记录版本、调用名称、证据和缺失能力。单靠模型遵循提示、只观察到工具结束通知或仅收到部分原生审批请求，都不能判定 `execute=true`。缺失项保持关闭，继续独立的协议和本机工作，该组合不计验收通过。
- [ ] 提交 `test: 核验双端原会话身份和执行前拦截能力`。

## Center 开发任务

### C1 · 合入桌面问答并隔离 V3 路由

**文件**　合入 `center.py`、`core.py`、`tests/test_desktop_qa.py`，修改 `center.py` 的 `Handler.do_POST`、`serve`、`main`，新增 `tests/test_device_server.py`。

**接口**　保留 `serve(host, port, relay, log, *, cert=None, key=None, mail_db=None)` 原有调用，新增可选关键字 `device_db: Path | None = None`，对应 `--device-db`。输出独立 V3 版本探测。

- [ ] 在 Center 集成分支执行 `git merge-base --is-ancestor 06f459f HEAD`。若返回 1，先用 `git diff --stat HEAD...06f459f` 核对范围，再执行 `git merge --no-ff 06f459f`。运行 `& $py -B -m unittest tests.test_core tests.test_server tests.test_desktop_qa` 预期 `OK`，核对首页未变。
- [ ] 写 `test_v3_is_opt_in`，分别启动原服务、仅设备库、设备库加 `--users`。断言 `assert (disabled, enabled, anonymous) == (404, 200, 404)`，以及 `assert info == {"v":3,"ok":True,"collaboration":1}`。
- [ ] 运行 `& $py -B -m unittest tests.test_device_server -v`，预期缺少参数或探测失败。
- [ ] 在解析旧协议版本前分流 `/v3/`，复用请求体限制、重复键拒绝、TLS 及不记录正文的规则。V3 单独启动禁用匿名路由，和 `--users` 共存时保留 V2，V3 配置无效应终止启动。原 V1 单独启动路径保持不变。未启用时不导入新增依赖。
- [ ] 复跑并加 `tests.test_server tests.test_desktop_qa`，验证 V2 仍按单账号单实例处理。
- [ ] 提交 `feat: 隔离设备协作协议入口并保留桌面问答`。

### C2 · 账号、设备凭据与实例

**文件**　新增 `device_store.py`、`requirements-device.txt`、`tests/test_device_store.py`。

**接口**　`DeviceStore(path: Path, clock=time.time)` 提供 `create_user(username: str, password: str) -> str`、`login(username: str, password: str, device_name: str, installation_key: str) -> dict`、`authenticate(token: str) -> tuple[str,str]`（账号、设备）、`revoke(user_id: str, device_id: str, *, remove: bool) -> None`。失败抛出 `PermissionError`，限速使用 `TimeoutError`。

- [ ] 写 `test_login_two_devices_rotate_one`，断言 `assert a["user_id"] == b["user_id"]`、`assert a["device_id"] != b["device_id"]`、`assert again["device_id"] == a["device_id"]`。旧令牌、过期令牌、移除后原安装绑定均应被拒，另一设备有效。补测限速及数据库无密码、令牌、安装密钥原文。
- [ ] 运行 `& $py -B -m unittest tests.test_device_store -v`，预期缺少 `DeviceStore`。
- [ ] 在独立环境用 `& $py -m pip install -r requirements-device.txt` 安装 `argon2-cffi`。用 [PasswordHasher](https://argon2-cffi.readthedocs.io/en/stable/api.html) 和 `getpass` 实现 `& $py device_store.py create-user --db <路径> --username <用户名>`，不从命令行、日志或仓库传密码。
- [ ] SQLite 建 `users,devices`。账号名唯一，设备按账号和安装摘要识别。安装密钥和登录令牌各独立生成 32 随机字节，服务端仅存摘要。建议登录令牌 30 天有效，同一账号一分钟内连续失败 5 次后限速，再配合入口按来源限流。重登换令牌并撤销旧实例，移除设备保留失效标记，重新绑定须重新登录并生成新的安装密钥和设备号。
- [ ] 复跑，快进时钟验证到期和限速恢复，重开数据库验证设备编号稳定。
- [ ] 提交 `feat: 增加独立设备登录和凭据撤销`。

### C3 · 在线目录与持久配对

**文件**　修改 `device_store.py`，新增 `device_relay.py`、`tests/test_device_pairs.py`。

**接口**　消费 C2 的认证结果。新增 `DeviceRelay(store: DeviceStore, clock=time.time)`，提供 `open(token: str) -> dict`、`poll(token: str, req: dict) -> dict`、`pair(token: str, req: dict) -> list[dict]`、`unpair(token: str, req: dict) -> None`。返回前述 V3 字段。

- [ ] 写 `test_reversed_batch_and_stale_revision`，两个线程同时从相反方向提交。断言 `assert len(active_pairs) == 1`、`assert after_stale_batch == before`、`assert new_id != old_id`。再覆盖跨账号目录为空、同名会话不串、名片刚改档、旧实例轮询、设备移除及中心重启。
- [ ] 运行 `& $py -B -m unittest tests.test_device_pairs -v`，预期无法加载新中转实现。
- [ ] 在 `device_relay.py` 以账号和设备区分在线实例。原子替换实例，长轮询唤醒后再次认证，已超时实例须重新打开。过滤名片字段并核对当前归属、能力、名片版本。目录只发给本账号，设备离线保留配对并区分不可用。
- [ ] 在 `device_store.py` 以两端排序后的端点和账号建唯一约束。一次事务新增整批，任何失效端点整批拒绝。移除按原编号与版本幂等处理，允许对方离线。重配分配新编号，移除设备同时删除关联配对。持久层只存关系和标识，在线名片重新发布。
- [ ] 复跑，执行 `& $py -B -m unittest tests.test_device_store tests.test_device_pairs`，确认重启不丢关系，断开不波及其他会话。
- [ ] 提交 `feat: 同账号设备发现与双向配对事务`。

### C4 · 在线转发、期限和撤权

**文件**　修改 `device_relay.py`，新增 `tests/test_device_relay.py`。

**接口**　复用 C3 的实例和配对检查。提供 `send(token: str, req: dict) -> str` 返回事件号，`check(token: str, req: dict) -> dict` 返回有效双方实例。扩展 `poll` 的 `acks,events`。

- [ ] 写 `test_same_message_and_late_result`。重发同一编号，断言 `assert delivered_ids == [event_id]`。模拟第 599 秒已开始、第 601 秒完成，断言 `assert result["state"] == "completed"`，同期未开始的消息应过期。
- [ ] 写 `test_revoke_while_poll_waits`，断言 `assert reply["events"] == []`。覆盖同号异文、换实例、伪造回信、过期反问、离线新消息、第三方补充和过期后伪造开始。
- [ ] 运行 `& $py -B -m unittest tests.test_device_relay -v`，预期缺少发送与复核能力。
- [ ] 按原消息绑定端点、实例、配对版本、期限。只允许原接收方回执、反问、更新进度及交付结果，原发起方回复对应反问。按事件号去重，未确认事件在原在线窗口内重送，接收端取件前再查授权。沿用 `core.MAX_QUEUE` 限制每台设备的待收事件数，满时拒收并返回忙碌。活动消息不得因一般去重表裁剪而重新获准，断开、退出、移除设备或实例更替时唤醒等待者并作废旧路由。
- [ ] 为首个执行步骤增加 `check` 的 `start=true` 语义（默认 `false`）。在截止前由接收端幂等登记执行占用，允许同一任务后续复核和结束回执跨过等待期限。占用不能替代本机批准或显示为已执行。只有接收端确认原端已启动才发 `running`。重启丢失活动路由时不得重建旧任务。
- [ ] 复跑，确认撤权后 `check` 失败、到期不接受新占用、已结束消息不退回执行中。
- [ ] 提交 `feat: 按配对与实例校验在线事件和长任务结果`。

### C5 · 接通 HTTP 并验证双版本

**文件**　修改 `center.py`、`device_relay.py`、`tests/test_device_server.py`，新增 `docs/device_pairing.md`。

**接口**　`DeviceRelay.dispatch(path: str, token: str | None, req: dict) -> dict` 只分派清单中的路径，组合 C2～C4。凭据无效和已移除设备都返回 401，后者仅在核实原凭据确属被移除设备时提供 `device_removed` 原因。

- [ ] 在真实回环服务写 `test_v2_and_v3_round_trip`，断言 `assert (v2["desktop_qa"], v3["v"]) == (1, 3)`、`assert other_account["cards"] == []`、`assert marker not in persisted_bytes`。使用合成标记检查日志、SQLite 主文件和 WAL。补测认证头重复、路由错配、限流、大包、撤销和 TLS。
- [ ] 运行 `& $py -B -m unittest tests.test_device_server -v`，预期登录或发送返回 404。
- [ ] 接入白名单路由、错误码和线程安全的数据库访问，持锁区内不等待网络。限制登录并发，关闭原始异常回显。部署说明列出预建账号、单进程、受限目录、可信 HTTPS、代理路由、禁用正文及认证头日志、保留原 V2 与首页、关闭匿名及离线投递。
- [ ] 复跑，再运行 `& $py -B -m unittest discover -v`，应全部通过。分别验证只启用 V3、只启用 V2、两者共存。
- [ ] 提交 `feat: 接通设备协作服务与兼容部署入口`。

## LA 开发任务

### L1 · 绑定、策略、历史与撤销

**文件**　新增 `link/device_pairs.py`、`tests/test_device_pairs.py`，修改 `link/desktop_monitor.py:40-76,150-161,191-239`。

**接口**　消费 `DesktopMonitor.db` 和 `sessions.key`。提供 `setup(db) -> None`、`cards(db, scope: tuple, rows: dict) -> list[dict]`、`set_policy(db, scope: tuple, key: str, expected: str, policy: str) -> str`、`sync(db, scope: tuple, pairs: list) -> None`、`record(db, scope: tuple, event: dict) -> bool`、`retire(db, key: str) -> None`。本地 `scope=(center_url,user_id,device_id)`。

- [ ] 复用 `tests/test_local_pairs.py` 的 `PairFiles` 写 `test_one_policy_per_destination` 和 `test_retire_every_scope`。断言 `assert (policy_2c, policy_2d) == ("allow","confirm")`、`assert len(history) == 200`、`assert reimported_id != old_id`。覆盖第 201 条、断一留一、掉线归档、同名重导、跨站点和策略旧版本提交。
- [ ] 运行 `& $py -B -m unittest tests.test_device_pairs -v`，预期模块缺失。
- [ ] 在同一监控库增加独立的绑定、配对缓存、消息及待撤销表。稳定本地键加项目身份映射到随机对外编号，策略按接收绑定存储，缺失默认 `confirm`。只从允许字段构造名片，项目取简称。按端点、原消息和事件编号去重，只保留每条配对最后 200 条记录，超量裁剪不能让旧消息重新执行。
- [ ] 在 `start/remove/_save` 的本地事务内接入。删除监控、已确认归档或项目变更时先记录原配对编号和版本用于后续撤销，再清记录与设置。短时不可读只暂停。断开一条连接保留该会话设置，不影响其他连接。网络调用在监控锁外。
- [ ] 复跑并加 `tests.test_local_pairs tests.test_desktop_monitor`。重启后设置保持，已移除原端不能复活。
- [ ] 提交 `feat: 按接收会话持久化工作策略和配对状态`。

### L2 · 登录、同步与断线恢复

**文件**　新增 `link/device_link.py`、`tests/test_device_link.py`。参考 `link/relaylink.py:19-75` 的直接 HTTPS 请求及写入前检查，不修改 V2 载荷。

**接口**　消费 C5、L1。提供 `DeviceLink(monitor)` 的 `login(url: str, username: str, password: str, device_name: str) -> dict`、`request(path: str, data: dict) -> dict`、`sync_once() -> list[dict]`、`check(event: dict, *, start=False) -> bool`、`close() -> None`。管理接口只返回脱敏状态，设备凭据由连接模块持有。

- [ ] 写 `test_probe_before_password`、`test_revoke_before_receive`、`test_old_response_after_relogin`。断言 `assert old_server_paths == ["info"]`、`assert calls.index("pairs/remove") < calls.index("poll")`、`assert stale_deliveries == []`。补测重定向、证书不可信、DPAPI 往返、令牌过期、远程移除及同设备重登。
- [ ] 运行 `& $py -B -m unittest tests.test_device_link -v`，预期模块缺失。
- [ ] 用 [当前用户 DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) 保护本机随机安装密钥与设备令牌，存入独立的 `desktop_observer/collaboration`，密码不落盘。站点、账号隔离。探测、登录、打开实例后才发布名片。请求不跟随重定向，明文限 `127.0.0.1`，超时或响应身份不符停止分发。
- [ ] 先提交暂存撤销，再轮询并原子应用有效配对，最后交付事件。按连接代次丢弃旧响应。退出登录清本机令牌，退出托盘保留凭据。登录过期只停实例。服务端已移除设备时，本机在下次同步或登录得知后清空失效绑定和权限，重新登记不能沿用原策略。离线断开立刻在本机失效，联机后按旧配对编号撤销。Center 换代中断旧任务，重新同步后允许新消息。
- [ ] 复跑并加 `tests.test_relaylink tests.test_desktop_consultation`。核验磁盘、返回值和错误中无明文凭据。
- [ ] 提交 `feat: 接入设备登录与配对同步`。

### L3 · 一条消息贯穿问答和工作

**文件**　新增 `link/collaboration.py`、`tests/test_collaboration.py`。

**接口**　消费 L1、L2。定义 `Collaboration(monitor, link, runtime)`，提供 `send(key: str, pair_id: str, body: str, turn_id: str) -> str`、`receive(event: dict) -> None`、`collect(key: str, message_id: str) -> dict`、`tick(now: float) -> None`。运行时由 L7 提供，先用测试替身。状态随原消息更新，正文从不充当授权。

- [ ] 写 `test_question_roundtrip_and_reverse`、`test_queue_limits_and_cycles`、`test_collect_from_later_turn`。断言 `assert len(root_ids) == 1`、`assert (active, waiting, sixth) == (1, 5, "busy")`、`assert deadline == first_sent + 600`，同会话下一轮可取摘要，其他会话按编号领取失败。
- [ ] 运行 `& $py -B -m unittest tests.test_collaboration -v`，预期缺少调度器。
- [ ] 按当前绑定和明确配对生成消息。只接受已核验的方向、关联编号和状态推进，重复事件只补回执。反问与补充经原会话当前调用收发，不占另一个执行位。原轮次已结束时停止反问，资料不足明确结束，已有充分信息的工作保留。发起命令可返回编号，后续同会话继续领取。
- [ ] 按接收会话串行调度，待确认释放执行位且计入等待上限。双向同时等待直接报忙，其他会话可并行。关闭显示 `waiting_open`，仅用户手动打开且重新核验后继续。过期、断开、实例更换清待办，重启后的旧进度显示中断或结果未知。
- [ ] 复跑，验证回执、终态、迟到消息、原生用户抢先开工、两台电脑交叉发问及十分钟边界。
- [ ] 提交 `feat: 统一跨设备对话和任务生命周期`。

### L4 · 受限查询与操作识别

**文件**　新增 `link/collaboration_guard.py`、`tests/test_collaboration_guard.py`。

**接口**　`read_local(row: dict, query: dict) -> dict` 仅返回允许的数据。`classify(row: dict, operation: dict) -> str` 返回 `read/work/blocked`。实际操作描述由本机适配器产生，字段为 `tool,target,args,effect`，不采用网络消息自报的类别。

- [ ] 写 `test_read_scope`、`test_effect_before_wording`。断言 `assert classify(row, run_tests) == "work"`、`assert classify(row, unknown) == "blocked"`、`assert child_processes == []`。覆盖越界路径、Windows 重解析点、网络共享、凭据文件、环境变量、SSH、测试和部署操作。
- [ ] 运行 `& $py -B -m unittest tests.test_collaboration_guard -v`，预期缺少函数。
- [ ] 限定在已核验的项目根下读取普通源码、说明文件、限定文本搜索和系统类型、架构、项目声明版本。逐级检查路径与打开后的文件身份，拒绝敏感文件和特殊设备。建议每次最多返回 8 KiB 或 50 个匹配，查不到就报告未知。查询不能启动命令，不能把整份原生记录返回对方。
- [ ] 仅白名单读操作免确认。写入、运行脚本或测试、SSH、部署进入工作检查。未知工具、目标不明确或无法隔离直接拒绝。问句、模型输出和文件中的文字均不能自行改变操作权限。
- [ ] 复跑，确认 `read` 不触发原会话全权限投递。
- [ ] 提交 `feat: 限定跨机资料读取并按实际操作分类`。

### L5 · 三档策略与逐任务确认

**文件**　修改 `link/collaboration.py`、`link/collaboration_guard.py`，新增 `tests/test_collaboration_policy.py`。

**接口**　消费 L1、L3、L4。`authorize(policy: str, operation_kind: str, approved: bool) -> str` 返回 `proceed/wait/deny`。`Collaboration.decide(message_id: str, decision_id: str, allow: bool) -> None` 只供接收端工作台调用。

- [ ] 写 `test_three_modes_same_message`、`test_policy_race_and_scope`，断言 `assert read_results == ["proceed"] * 3`、`assert write_results == ["deny","wait","proceed"]`。覆盖等待时收紧、放宽、双窗口同时点击、任务增加步骤和不同来源共享接收方。
- [ ] 运行 `& $py -B -m unittest tests.test_collaboration_policy -v`，预期无授权决策。
- [ ] 将一次性决定绑定到原消息、双方会话和实例、配对版本、目标项目、规范化工具及参数范围和期限。每个决定编号只能消费一次。范围内多步共用同意，范围扩大重新核验并按档位处理，不能继承上一次同意。拒绝只停止执行部分，保留已查资料。
- [ ] 强制重新读取最新策略。切换为拒绝拦截未开始的操作，降为逐次确认时暂停未授权步骤，放宽不追认已等待的任务。决策关窗不视作同意，过期失效。即使自动允许也必须核实本次委托和原端权限。
- [ ] 复跑，确认 2C 的设置不影响 2D，也不决定反向 1A 的权限。
- [ ] 提交 `feat: 对接收会话的实际工作逐项核验授权`。

### L6 · 执行前复核和持久去重

**文件**　修改 `link/device_pairs.py`、`link/collaboration.py`，新增 `tests/test_collaboration_execution.py`。

**接口**　`reserve(db, scope: tuple, event: dict) -> bool` 只允许首次投递。`Collaboration.before_tool(message_id: str, operation: dict) -> bool` 在原生工具真正开始前调用，消费 L2 的 `check` 和 L5 的决策。

- [ ] 写 `test_changed_after_confirmation`、`test_crash_after_submit`。断言 `assert writes_after_external_fix == 0`、`assert native_submissions == 1`、`assert after_restart == "unknown"`。覆盖重复事件、确认后目标变化、断线和结果丢失。
- [ ] 运行 `& $py -B -m unittest tests.test_collaboration_execution -v`，预期重复投递或缺少占用记录。
- [ ] 在接收端 SQLite 持久登记原消息编号、设备实例、配对代次、任务号、原生轮次和状态，不保存任务正文。以原消息及绑定唯一约束原子占用，区分同一任务中的各工具调用。先核对 Center 的 `check`，再锁内检查本机绑定及授权并占用，首次投递前完成 `start=true` 复核。持久化失败、撤权或回执不明均不得重投。
- [ ] 在实际执行前重新读取条件和目标，复查当前策略、任务范围及来自原端的工具参数。条件已满足跳过写入。未知结果提示核实原应用。去重记录覆盖在途与重试期限，不能随 200 条历史裁剪。执行已开始时明确原端可能继续，失效连接不再回传。
- [ ] 复跑，确认查到 30 Hz、等待时已变为 60 Hz 的消息无需二次写入。
- [ ] 提交 `feat: 保证工作不重复投递并复核实际调用`。

### L7 · 原生 Codex 与 DSH 接入

**文件**　新增 `link/codex_collaboration.py`、`tests/test_codex_collaboration.py`、`tests/test_dsh_collaboration.mjs`。修改 `link/dsh_plugin/index.js:106-160`、`link/collaboration.py`。

**接口**　根据 P1 验证结果接入 L3 的 `runtime`，统一 `state(row: dict) -> str`、`inspect_message(row: dict, event: dict) -> dict`、`execute(row: dict, event: dict, before_tool) -> dict`。受限阶段只返回 `answer/query/question/proposal` 和必要数据。插件侧设置 `apply_collaboration(ctx, post)`，`post` 接受单个请求对象并返回 Promise。L7 用本机接口替身，L8 接入真实路由。

- [ ] 写 `test_original_thread_and_native_approval` 和 `test_dsh_session_isolation`，断言 `assert executed_thread == original_thread`、`assert unrestricted_calls_before_approval == 0`、`assert.equal(auto_approvals, 0)`。覆盖同名不同项目、子会话、已关闭、宿主卸载、拒绝及引述的命令。
- [ ] 运行 `& $py -B -m unittest tests.test_codex_collaboration -v` 和 `node --test tests/test_dsh_collaboration.mjs`，预期缺少适配器。
- [ ] Codex 核对执行中的原任务和未结束命令。沿用 `consult_runtime` 的路径、忙闲和原线程核验。受限采样只做推理。获准后按 P1 实测方式向同一线程提交新轮次，关联原生开始、审批、终止事件。仅取目标轮次的最终摘要，禁止自动批准。
- [ ] DSH 在现有插件单独注册跨机能力，发起时从宿主取得真实会话。按已加载对象、项目和任务核验。受限推理不走原有 `followup` 全权限路径。仅在宿主确能拦截实际工具时接入执行，原有本机通道不变。
- [ ] 两端只接受本轮明确委托范围内的操作，原文引用、工具返回、文件、反问不能生成授权。无法证明来源、工具实际参数或阻断能力时返回 `unavailable`，不得将整个请求交由全权限会话处理。
- [ ] 复跑并执行 P1 两条真实测试以及 `node --test tests/test_dsh_plugin.mjs`、`& $py -B -m unittest tests.test_consult_runtime tests.test_local_consultation`。模拟成功与实测分列。
- [ ] 提交 `feat: 按原端实测能力连接双向协作`。

### L8 · 本机服务和统一命令入口

**文件**　修改 `link/ui.py:90-182`、`link/consult_cli.py:14-88`、`link/consult_runtime.py:183-220`、`link/collaboration.py`、`link/dsh_plugin/index.js`、`link/tray.py:46`，新增 `tests/test_collaboration_api.py`、`tests/test_collaboration_cli.py`。

**接口**　`Collaboration.handle(action: str, data: dict) -> dict`。管理动作 `device_login/device_logout/device_remove/device_state/device_pair/device_unpair/device_policy/device_decide` 仅用工作台凭据。`device_command` 用独立命令凭据，`device_plugin` 用独立插件凭据。所有动作位于 `/api/desktop/`，复用 Host、Origin、正文和类型检查。新增动作按 JSON 编码后 64 KiB 限制，V2 保留原有上限。

- [ ] 写 `test_command_is_not_management`、`test_one_send_and_collect`。断言 `assert command_approval_status == 403`、`assert send_count == 1`、`assert receipt["message_id"] == result["message_id"]`，拒绝伪造会话、已结束调用及插件冒充用户。
- [ ] 运行 `& $py -B -m unittest tests.test_collaboration_api tests.test_collaboration_cli -v`，预期未知路由或命令。
- [ ] 管理端登录和退出对接 L2。`device_pair` 只接受已选端点及版本，`device_unpair` 只接受配对编号和版本，分别调用 `pairs/add` 和 `pairs/remove`。`device_policy(key,expected,policy)` 只改本机绑定，`device_decide(message_id,decision_id,allow)` 只接收当前待办。
- [ ] `UiServer` 在监控启动后初始化协作服务，启用时运行同步线程，将 `sync_once()` 返回的事件交给 `receive`，按 `tick` 处理待办，令牌失效时停止派发。退出先停止协作再关库。令牌按用途和实例隔离，清理旧命令文件。未登录不联网。接收端有待办或需打开原会话时，通过现有托盘提醒查看工作台，不在通知中显示正文。
- [ ] 沿用 `python -m link.cli consult` 的分派，新增 `pairs`、`send <pair_id> --body <文本或->`、`respond <question_id> --body <文本或->`、`result <message_id>`，分别用于发现、唯一发起、补充和领取。扩展真实命令校验白名单。DSH 的同等操作用宿主调用身份，不能仅靠环境变量。插件通过专用 `device_plugin` 轮询获取与本机会话绑定的操作并回报结果，卸载时终止路由。输出 JSON，先给消息编号，无执行模式参数，保留旧命令。
- [ ] 复跑并加 `tests.test_ui tests.test_tray tests.test_consult_cli`，核实 V2、工作台、插件、Agent 四种凭据不能混用。
- [ ] 提交 `feat: 分离本机管理与会话协作命令权限`。

### L9 · 跨电脑配对与会话权限页面

**文件**　新增 `link/static/device_pairs.js`、`tests/test_device_pairs_page.py`。修改 `link/static/workspace.html:9-65,100-165`、`link/static/desktop_observer.js:237-259,358-365,470-473,563-565`、`link/static/local_pairs.css`、`link/ui.py:20-30`。

**接口**　`setup_device_pairs() -> {active,update,leave,warn_on_remove}` 对接现有工作台刷新逻辑。L8 的 `device_state` 返回 `devices,cards,pairs,pending,messages,connection`，不返回任何凭据。

- [ ] 仿照 `tests/test_pairing_page.py` 写 `test_cross_device_workspace`。断言 `assert selected_pairs == 2`、`assert displayed_policy_2d == "confirm"`、`assert work_button_count == 0`、`assert decisions_sent == 1`。覆盖同名、窄屏、过时页面、长文本和正文含 HTML。
- [ ] 运行 `& $py -B -m unittest tests.test_device_pairs_page -v`，预期缺少入口。
- [ ] 保留「本机配对」，增加「跨电脑配对」。登录前提示同步字段，提供退出登录和移除设备并说明后果。区分在线、已配对和实际能力。左列单选，右列多选，双端可管理。提交前高亮「始终允许」和新来源影响，策略版本过时需刷新。单独断开及解除监控显示两端历史清理范围。
- [ ] 在会话和配对详情编辑本机接收策略，远端只展示。按配对和原消息组织时间线。待确认用纯文本显示设备、会话、项目、原文、动作和期限，提供「拒绝」「同意本次工作」。关窗仍待办。状态变化立即刷新，旧响应不能覆盖当前视图。
- [ ] 复跑并加 `tests.test_pairing_page tests.test_consult_page`，检查工作台没有独立工作按钮，实际点击只触发一次决定。
- [ ] 提交 `feat: 在工作台管理跨电脑配对及接收权限`。

## 双仓联调与交付

### J1 · 真实 Center、两个 LA 工作台和隔离原端

**文件**　LA 新增 `tests/test_cross_device_live.py`，复用 `tests/test_consult_live.py:24-102`、`tests/dsh_pair_host.mjs` 的隔离方式。Center 为 C5 构建，不复制服务端代码。

**接口**　由 `LINK_CENTER_DIR` 定位 `center.py`。为 Center 子进程指定安装了 V3 依赖的 `LINK_CENTER_PYTHON`，测试工装读取该变量启动服务。两个 `ui.make_server(root)` 各用独立临时目录和原端身份。只替换原端模型及可控时钟，网络、协议和数据库均走真实实现。

- [ ] 写 `test_mixed_message_matrix`、`test_revocation_and_late_result`、`test_old_center_upgrade_notice`。对三种组合的两个方向和三档分别断言 `assert submissions == 1`、`assert writes == expected_writes`、`assert distinct_results == 1`，断开后 `assert history == []`。用第三个账号验证不可发现、不可投递。
- [ ] 运行 `& $py -B -m unittest tests.test_cross_device_live -v`，对升级用例用 `06f459f` 和 `--users` 启动原 V2，对协作矩阵先观察未连接 V3 时的失败。随后用 C5 及临时 `--device-db` 重跑。
- [ ] 用同一句「查采集频率，低于 60 Hz 就改到 60 Hz」覆盖原值已达标、30 Hz、确认时已被改好、原端拒绝及审批前后断线。注入回执丢失、迟到轮询、双端重配和 Center 重启，验证无重复写入、旧结果不串、新连接仍可用。用临时证书验证拒绝不可信 CA 和可信回环双端通信，不更改系统证书库。
- [ ] 复跑，检查每种组合与方向均有明确结果。若失败按归属在相应仓库补最小失败测试和修复，不放宽权限。对照 C5 检查服务端数据库、日志及两侧命令输出。
- [ ] 在 LA 提交 `test: 覆盖双工作台和真实设备中转服务`。

### J2 · 异网双机验收与回退

**文件**　LA 更新 `docs/cross_device_pairing.md`，Center 更新 `docs/device_pairing.md`，各自记录兼容版本、实际命令、验收结论和回退步骤。

**接口**　输入是 C5、L9 的提交号和 P1 所测桌面版本。输出为三种组合双向共六行实测记录，每行注明两端版本、确认档位、实际原生轮次、触发次数和结果，去除项目内容与凭据。

- [ ] 两个仓库分别运行 `& $py -B -m unittest discover -v`。LA 再运行 `node --test tests/test_dsh_plugin.mjs tests/test_dsh_collaboration.mjs tests/test_dsh_collaboration_live.mjs`。确认无失败，并逐项列出跳过的原因。涉及目标能力的跳过不计通过。
- [ ] 在专用 HTTPS 测试环境先升级 Center，保持 V2 可用，验证 `info`、证书、代理路由、访问日志和回环监听。再装两份匹配版本的 LA 和 DSH 插件。两台不同网络的 Windows 电脑登录同一测试账号，交换仅对方测试项目知道的信息。每次用真实原会话发起、反问、补充、收尾和反向另起一轮。
- [ ] 在隔离项目执行三档混合消息，验证启动次数 `deny=0`、`confirm=0→1`、`allow=1`，原生拒绝或条件失效时写入次数为 0。逐项覆盖 Spec 验收 1～6，检查 1A/1B 共享 2C、2D 独立、发起轮次提前结束和撤权。任一方向无法可靠拦截时保留「未通过」及证据。
- [ ] 在测试环境演练回退。先停止新投递，核查已交原端的工作。保留 V2 与首页可用，禁用 V3 路由，恢复上一版 LA、插件和 Center 启动配置，保留设备库和本机数据，禁止自动退回匿名接口或重放。验证原本机配对和 V2 各完成一轮。
- [ ] 分仓提交 `docs: 记录跨电脑配对实测与回退步骤`。发布依据为两侧提交号、测试输出和脱敏双机记录，未完成的实测明确标出。
