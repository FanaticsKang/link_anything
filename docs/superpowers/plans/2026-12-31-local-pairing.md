# 本机配对与组内对话实施计划

> 在独立工作区按 executing-plans 逐项实现，先验证失败，再修复并复跑。

**目标**　按已确认的方案 B 让用户自行管理本机多对多授权，并按组查看经过 LA 的实际问答。

**架构**　桌面服务和命令共享监控库中的配对及消息。插件按 DSH 领取本机请求，命令根据发起会话和目标定位单条连接。工作台沿用有令牌的本机接口。

**技术**　Python 3.12、SQLite、原生 JavaScript、DSH 宿主插件、unittest 和 Node 测试。

**设计**　[已确认的方案 B](../specs/2026-12-31-local-pairing-design.md)

## 约束和审阅重点

仅本机 Codex 与 DSH 原会话，保持原端审批、十分钟超时、关闭等确认、同任务内反问。正文每条连接最多 200 条。用临时目录和模拟原端测试，保留用户自己的配对及原生记录。

- 错选同名、归档或已移除的端点时，整批回滚。
- 共享 DSH 时，回复只属于发起配对。
- 等待时撤权又重配时，旧标识失效。
- 两个 DSH 同时投递可并行，同一 DSH 的回信按问题编号定位。
- 旧配置及重启可读，筛选和断开不串组。

## 实施顺序

- [x] 在 tests/test_local_pairs.py 构造多对多与陈旧授权。运行 python -m unittest tests.test_local_pairs 确认失败。在 link/local_pairs.py 管理授权、状态和问答，接入 link/ui.py、link/desktop_monitor.py。验证监控删除、迁移与重启。
- [ ] 在 tests/test_local_consultation.py 和 tests/test_dsh_plugin.mjs 编写错投、反问、并发与撤权测试。验证失败后更新 link/local_consultation.py 和 link/dsh_plugin/index.js，保留 consult local、reply 调用方式。执行 python -m unittest tests.test_local_consultation 和 node --test tests/test_dsh_plugin.mjs。
- [ ] 在 tests/test_pairing_page.py 通过浏览器操作真实临时桌面服务，验证方案 B 和逐组切换。观察缺失入口后在 link/static/workspace.html、desktop_observer.js、配对脚本和样式、link/ui.py 加入入口、列表、多选及筛选。复跑页面及现有交互回归。
- [ ] 更新本地操作说明、核对插件升级路径。运行 python -m unittest discover 和 Node 插件测试，核对版本和工作区差异，执行只读审查并修正影响交付的问题。
