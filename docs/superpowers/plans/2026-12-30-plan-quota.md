# 工作区套餐额度栏实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**目标** 在主内容底部一行展示 ChatGPT 和本机 DSH 每项配置的实际剩余额度。

**架构** 本机 Python 后端按配置查询并返回有序显示数据。工作区复用已鉴权的桌面请求，独立更新底栏。

**技术栈** Python 标准库、现有 HTML/CSS/JavaScript、pytest 和现有浏览器测试。

**设计稿** [套餐额度栏](../specs/2026-12-30-plan-quota-design.md)

## 全局约束

- 每个配置独立展示，保留原顺序和左侧监控区，超宽仅底栏横向滚动。
- 打开页面查询，页面可见时每 5 分钟刷新。凭据仅用于对应服务，前端只接收显示数据。
- 注释和文档用中文，print 和 plot 用英文。沿用项目命名及尽早返回规则。

## 审查重点

- 同一账号有多个配置时保留每个名称。
- GLM 缺一个窗口时另一个仍然可读。
- 余额为零和查询失败可区分。
- 第三方同名模型使用自己的服务地址和凭据。
- 后台标签恢复时避免重复请求。

---

### 任务 1　读取本机配置并查询额度

新增 link/plan_quota.py 和 tests/test_plan_quota.py。对外提供 get_plan_quotas() -> list[dict[str, str]]，每项仅含 name 和 detail。

- [ ] 只读核对 DSH_HOME 下实际配置清单、启用顺序和凭据引用，区分配置与历史凭据。核对本机 Codex 的账号限额读取方式、DeepSeek /user/balance、智谱国内套餐及第三方各自的查询协议。用脱敏样本记录单位、窗口时长和已用或剩余语义。无法核实的接口归为不支持，禁止猜测地址发送密钥。
- [ ] 使用临时配置和模拟响应编写 test_plan_quotas，断言 ChatGPT 已用 32% 显示剩余 68%，DeepSeek 返回 CNY 32.50 显示余额 ¥32.50，GLM 乱序窗口按 5 小时、周排列，缺周时显示本周剩余 未知。断言共享账号的两个名称都保留，第三方请求仅发往对应服务，超时显示暂无法查询，零余额显示余额 ¥0.00。
- [ ] 执行 python -m pytest tests/test_plan_quota.py -v，确认缺少模块导致失败。
- [ ] 实现上述入口，先列出 ChatGPT 再依次列出 DSH 配置。按核实的服务协议只读查询，网络超时 5 秒，禁止跨域转发凭据。按时长识别窗口，仅对明确的已用百分比做减法。逐项隔离错误，缺接口显示不支持查询，凭据失效显示暂无法查询。
- [ ] 重跑同一命令，确认全部通过。
- [ ] 执行 git commit -m "按本机配置查询套餐额度" -- link/plan_quota.py tests/test_plan_quota.py 前先用 git add 暂存这两个文件。

### 任务 2　接入桌面接口

修改 link/workspace.py 的 ACTIONS 和 handle，以及 tests/test_workspace.py、tests/test_ui.py。复用 link/ui.py 的认证流程。

- [ ] 添加 test_plan_quota_action 和 test_plan_quota_auth，模拟任务 1 的入口，断言 POST /api/desktop/plan_quota 使用空对象返回 {"items":[{"name":"GLM","detail":"暂无法查询"}]}，无令牌返回 403 且未调用查询，拒绝客户端传入的服务地址。
- [ ] 执行 python -m pytest tests/test_workspace.py tests/test_ui.py -k plan_quota -v，确认新动作未注册。
- [ ] 在 handle 的会话参数校验之前分派 plan_quota，仅接受空对象，返回 {"items": get_plan_quotas()}。
- [ ] 去掉 -k plan_quota 重跑，确认全部通过。
- [ ] 暂存本任务三个文件，执行 git commit -m "通过桌面鉴权接口提供套餐额度"。

### 任务 3　固定单行底栏并验证

修改 link/static/workspace.html、link/static/workspace.css、link/static/desktop_observer.js 和 tests/test_ui_page.py。消费任务 2 的 items。

- [ ] 添加 test_plan_quota_bar，模拟两个同服务配置及超长名称，断言 #plan_quota 按序显示纯文本，窄屏 scrollWidth 大于 clientWidth，滚动到底后最后一条消息在底栏上方，切换会话保持底栏位置。
- [ ] 添加 test_plan_quota_refresh，模拟时钟验证首次加载一次，隐藏 300 秒无新增请求，恢复可见时到期只查询一次，前次未结束时不重复请求，失败后下轮可恢复。
- [ ] 执行 python -m pytest tests/test_ui_page.py -k plan_quota -v，确认找不到底栏。
- [ ] 在主区滚动容器外添加 #plan_quota，布局为底部自动高度行，内容区允许收缩，底栏禁止换行并设置 overflow-x: auto。
- [ ] 在 desktop_observer.js 实现 async function refresh_plan_quota()，复用桌面请求和 textContent。按上次查询时间和 300000 毫秒间隔处理可见性变化，结束时释放请求标记。整体失败显示暂无法查询。
- [ ] 重跑页面测试，确认通过且无跳过。执行 python -m pytest -q 检查回归。
- [ ] 在本机工作区对照各可用服务的余额或套餐页面核验数值及配置数量，检查窄屏与侧栏收起状态。记录无法实测的服务和原因。
- [ ] 暂存本任务四个文件，执行 git commit -m "在工作区底部单行展示各配置剩余额度"。


