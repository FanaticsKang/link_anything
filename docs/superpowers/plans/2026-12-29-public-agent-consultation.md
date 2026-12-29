# LA 公网在线问答实施计划

> 按 superpowers:subagent-driven-development 或 superpowers:executing-plans 逐项执行。独立接口并行验证，各自先写失败用例，再实现、复测和提交。

**目标**　A 通过公网找到授权的 B，按需获得原会话的答复，继续自己的任务。

**架构**　两端由本机托盘持有在线服务，沿用 HTTPS 的 Center V2 名片和问答协议。将问答正文保留在进程内存，本机受限命令只通过回环通道联系托盘。B 端只对已核实的运行时启用原会话答疑。

**技术栈**　Windows，Python 3.12，原生 JavaScript，Codex App Server，DSH，unittest。

**设计**　[已通过的方案 A](../specs/2026-12-29-public-agent-consultation-design.md)

## 全局约束

- 现有未启用联网的会话保持只读。两端不同账号，单个目标，纯文本，最多排队 5 条，有效期 600 秒。
- 不通过命令、按键或直接修改原生文件投递。默认不允许写操作和外发。仅用合成会话实测，暂停不满足能力条件的适配。
- 注释、可读文档中文，程序打印英文。修改超过原文件一半时先备份并重写，通过后删除备份。
- 独立 Center 使用 native-center 工作区，基线 f1124a5。LA 沿用当前隔离工作区。下文 python 指项目已有 Python 3.12 虚拟环境。

## 评审重点

1. 已加载线程在提交前切换轮次，禁止向用户正在处理的任务追加输入。
2. 旧 V2、未授权账号与过期回信不能跨范围看到或投递名片。
3. 第六条待处理请求、迟到恢复操作和重复回执不能触发第二次答疑。
4. 只有获准的原会话能取回自己的答案。管理令牌不能出现在命令返回值。
5. 网页关闭后托盘继续提醒。移除后网络重连、旧表单及归档失败不能恢复授权。

---

### 1. 原会话接入

新增 link/consult_runtime.py、tests/test_consult_runtime.py。输入为已核验的本地 row（runtime、home、sid、root）。state(row) 返回 idle、busy、closed 或 unavailable。answer(row, body, resume, valid) 返回正文。archive(row) 成功返回 True。valid() 在恢复、答疑前检查有效性。

- [x] 写 test_changed_turn 和 test_closed_requires_confirmation，断言切换轮次或未获确认时不会投递，工具请求不返回正文。
- [x] python -m unittest tests.test_consult_runtime，先确认缺少上述能力。
- [x] 验证同一 App Server 的 thread/read 和 thread/sample，绑定 expectedTurnId，拒绝执行工具。只对已确认请求 resume。检查 DSH 是否能提供相同保证，无法支持时明确禁用。
- [x] 重跑用例，确认错误身份、子会话、原端故障和归档结果，再提交接入端。

### 2. 独立 Center 的版本协商与鉴权

修改 Center 的 core.py、center.py，新增 tests/test_desktop_qa.py。POST /v2/poll 返回 desktop_qa=1 表明支持，二次轮询带相同标志。对应 /v2/send 中每项增加 expires_at（Unix 整秒），支持 waiting_confirmation。

- [x] 写 test_scope 和 test_expiry，断言旧版看不到新版名片，变更到期时间或发起者后拒绝。
- [x] python -m unittest tests.test_desktop_qa，先确认新请求被拒绝。
- [x] 复用 SharedRelay，区分版本、校验授权和失效时间，重投不能延长寿命。
- [x] python -m unittest discover 验证新旧协议，再提交 Center。

### 3. 本机在线服务与队列

新增 link/desktop_consultation.py、tests/test_desktop_consultation.py，复用 link/relaylink.py、link/peers.py 和原生问答的校验规则。DesktopConsultation(monitor) 提供 handle(action, data)、command(data)、close()，处理端与网络线程分离。

- [x] 写 test_busy_limit、test_revoke 和 test_duplicate，断言仅 5 条排队，过期确认无效，重复问题仅调用一次。
- [x] python -m unittest tests.test_desktop_consultation 检查失败。
- [x] 实现独立配置、名片、内存问答、超时与去重，发出前再校验。持久化绑定和不含正文的已接收编号，重启不重演。
- [x] 复跑上述测试，确认网络异常不阻塞本机监控，再提交服务。

### 4. 工作台、托盘与本机命令

修改 link/ui.py、link/tray.py、link/cli.py、link/static/workspace.html、link/static/workspace.css、link/static/desktop_observer.js，按需新增 link/static/consultation.js、link/consult_cli.py。测试 tests/test_consult_page.py、tests/test_consult_cli.py。

- [x] 写 test_consult_page、test_wrong_caller，断言工作台不回显认证信息，不能跨原会话收件，整体撤销后旧操作失效。
- [x] python -m unittest tests.test_consult_page tests.test_consult_cli 确认新入口缺失。
- [x] 工作台经 /api/desktop/qa_* 管理配置、授权、确认和移除。托盘提示不带正文。python -m link.cli consult discover、ask、collect 使用独立令牌、原生身份和工作目录。
- [x] 复跑桌面访问控制、页面和命令测试，确认无旧控制入口，再提交工作台。

### 5. 双端验收与使用说明

新增 tests/test_consult_live.py 和 docs/public_consultation.md，更新 README.md。

- [x] 写 test_roundtrip，隔离数据目录运行两个 LA 与真实 Center，核对发现、待确认、回复、追问和移除后无法继续。
- [x] 设置 LINK_CENTER_DIR 指向 native-center，运行 python -m unittest tests.test_consult_live，检查每个交付状态。
- [x] 补全跨仓库衔接，记录 HTTPS 入口、双账号配置、角色启用和限制。
- [x] 在两个仓库运行 python -m unittest discover，检查 git diff --check。实机与异网结果独立记录，缺少授权环境时不以回环代替。提交验证结果。

## 2026-12-29 本地验收记录

- LA 实现截至 `ec7edcf`，完整测试 762 项通过。Center 对应 `native-center` 分支的 `06f459f`，完整测试 77 项通过。两处均通过 `git diff --check`。详见[部署与使用说明](../../public_consultation.md)。
- Windows Codex 0.180.0 的隔离 App Server 实测能按原线程、最近轮次采样，并在用户确认后恢复。已验证对忙碌、错误轮次、工具请求和策略缺失的拒绝。实际监控记录仍在运行时，即使原端报告未加载，也会按忙碌处理。
- 用当前 A 会话的原生命令、临时 LA 数据目录、HTTPS 回环 Center 和独立 B 端实测发现、提问、等待确认与取回答案。B 原记录预置合成事实，确认前没有采样。由测试程序确认后，A 收到 `blue`，继而验证 B 的原生归档和名片撤下。B 的模型与受管策略查询结果由测试程序模拟。没有修改用户的客户端策略。
- 本机真实策略未强制关闭联网搜索，无法在该配置下启用 B。当前答疑只用原会话上下文，未开放项目文件检索。DSH 0.3.0-rc.2 无法保证投递时不自动恢复，保留只读监控。
- 仍需在获准的 B 端环境、真实模型和两台不同外网的 Windows 电脑上，用实际公网域名、证书和独立账号完成验收。未部署公网服务。
