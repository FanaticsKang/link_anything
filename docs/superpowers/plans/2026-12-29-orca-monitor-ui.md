# LA 深色会话工作台实施计划

> 执行者按任务使用 superpowers:subagent-driven-development 或 superpowers:executing-plans，完成一步勾选一步。

**目标**　按用户选定的 B 版改造只读工作台，让用户按名称找到会话，直接阅读带格式的助手回复。

**架构**　原生读取器提供核验过的标题，监控器管理编号和本地别名。工作台消费现有快照和详情，在浏览器本地渲染助手 Markdown。后台生命周期、原生会话、任务状态和最近活动时间取值保持不变。

**技术栈**　Windows、Python 3.12、SQLite、原生 JavaScript、离线 Markdown 和代码高亮资源、现有 Chrome 测试夹具。

**设计依据**　[已确认的工作台设计](../specs/2026-12-29-orca-monitor-ui-design.md)

## 全局约束

- 显示顺序固定为 LA 自定义名称、原生标题、会话 N。详情始终提供原始名称。无标题不取首条消息，不调用模型。
- 仅将已导入会话的本地名称和编号写入 LA。保持原生只读、认证和 CSP。无输入框、无主动通信、无远端加载。发现时不解析聊天正文。
- 只改本计划涉及的文件。不改独立通信命令。修改超过半数的原文件先在工作区外备份，再完整重写，验证后删除本次备份。中文注释和文档，程序打印英文。
- 在仓库根目录执行。设置 `$env:PYTHONUTF8='1'`，下文 python 指 `.venv/Scripts/python.exe`。每一阶段使用临时数据库、原生目录和浏览器配置。不得改变真实会话或用户的正式监控清单。

## 重点复核

1. DSH 同名文件跨项目或旧投影晚到，不能把错误标题交给当前会话。
2. 重命名时旧轮询正返回，不能覆盖新名称，解绑后不能按旧键写回。
3. 旧库迁移中断、重启、先筛选再导入时，已有编号与会话绑定必须稳定。
4. 含 HTML、图片和伪装链接的消息不能执行脚本或发起外部请求。
5. 长表格、代码、窄屏和消息淘汰不能让页面横向溢出或把阅读位置拖回底部。

### Task 1: 原生标题读取

**文件**　修改 `link/desktop_observer.py`、`link/transcript_decoder.py`、`link/transcript.py`、`tests/test_desktop_observer.py`、`tests/test_transcript.py`。

**接口**　原签名不变。discover() 和 read_session() 的各条记录新增 native_title（字符串或空值）、title_stale（布尔）。标题变化独立于正文 version。投影序号、文件身份仅在服务端使用。

- [x] 编写临时线程库测试，覆盖 name 优先、仅 title、两列均缺失、空值和单独改名。为 DSH 构造版本 7 的投影、事件、清空、错误项目、重复候选和读取失败。断言无正文回退，消息计数不受标题事件影响。
- [x] 运行 `python -m unittest tests.test_desktop_observer tests.test_transcript`，确认新字段或标题判定断言失败。
- [x] 按 SQLite 实际列名选择固定白名单字段，兼容旧库。DSH 以完整 ID 查找标题投影，复核目录边界、版本、项目和记录头身份。只提取标题及核验字段。发现时按批次定位文件，轮询复用已核验路径并复查变更。
- [x] 已导入会话按设计合并 title 投影与 session/title 事件。按可核验序号确定最新值，显式清空禁止旧值回流，身份不符清空，临时读取错误仅保留本次运行的已核实标题并标记过期。
- [x] 重跑上述测试全部通过后提交。核验未导入正文、标题值和预览未出现在日志。

### Task 2: 本地命名与编号

**文件**　修改 `link/desktop_monitor.py`、`link/workspace.py`、`tests/test_desktop_monitor.py`、`tests/test_workspace.py`、`tests/test_ui.py`。

**接口**　沿用任务一字段。候选、摘要和详情扩展 custom_name、number、display_name。新增 DesktopMonitor.rename(key, name) 返回更新后的公开摘要。POST /api/desktop/rename 只接受 key 和 name，沿用令牌与主机校验。

- [x] 构造旧版 sessions 表，测试已绑定行迁移、迁移失败回滚、重启与归档后编号不变、同名会话可并存、候选不落盘、解除后旧键失效。验证中文和表情长度、空白恢复、换行、超长、未授权请求和改名并发。
- [x] 运行 `python -m unittest tests.test_desktop_monitor tests.test_workspace tests.test_ui`，确认旧实现缺少迁移和改名能力。
- [x] 在事务内增加本地名称和唯一正整数编号，按已有绑定键的固定顺序补号。以已有最大编号为起点，运行期按原生身份记住发现时分配的编号，导入时落库。过滤和列表重排不重新分配。数据库不保存原生标题。
- [x] 后端统一计算显示名。限制为单行，首尾去空白后最多 80 个字符，空值字符串清除覆盖。只对已导入键执行事务更新，同步候选和当前快照。轮询提交时只合并原生字段，保留最新别名。配置接口白名单，拒绝原生标题等额外字段。
- [x] 重跑本阶段测试并检查临时数据库不含原生标题和正文，通过后提交。

### Task 3: Orca 风格工作台

**文件**　重写 `link/static/workspace.html`、`link/static/workspace.css`，调整 `link/static/desktop_observer.js`，扩充 `tests/test_ui_page.py`。

**接口**　使用任务二的显示名称、原始名称、编号和改名接口，保留现有导入确认、解除确认、只读快照及消息 ID。正文渲染在下一阶段替换。

- [x] 用临时双来源会话验证同名目录、项目折叠、按别名和原名搜索、无标题编号、详情编辑和恢复、导入前核对完整 ID、键盘关闭对话框及解除后的迟到响应。
- [x] 运行 `python -m unittest tests.test_ui_page`，确认当前页面缺少分组和详情交互。
- [x] 实现 B 版深灰配色、约 280 像素侧栏、来源图标、选中态、状态文字、摘要栏和底部统计。按规范化项目路径分组，同名目录显示最短可区分父路径。窄屏侧栏可收起。区分空清单、搜索无结果、归档和读取失败。
- [x] 详情菜单分列原名和本地名称，支持修改及恢复。原名过期时提示，解绑沿用确认。名称只按文本呈现。对话框固定绑定打开时的键，晚返回请求不能改变当前会话或覆盖输入焦点。
- [x] 重跑界面测试，并在 1177 和 390 像素宽度检查布局、键盘焦点和选择状态。通过后提交。

### Task 4: 安全的 Markdown 阅读与整体验收

**文件**　修改 `link/static/desktop_observer.js`、`link/static/workspace.html`、`link/static/workspace.css`、`link/ui.py`、`tests/test_ui.py`、`tests/test_ui_page.py`。新增 `link/static/vendor/markdown-it.min.js`、`link/static/vendor/highlight.min.js` 及各自许可证、来源版本与校验记录。

**接口**　show_detail(data) 继续按消息 ID 维护滚动锚点。仅助手正文进入本地渲染函数，用户输入、公开进度、标题及项目路径保持纯文本。

- [x] 将截图中的中文表格、标题、粗体、编号列表做成测试样例。加入引用、超长代码、未知语言、恶意 HTML、图片、自动链接和跨窗口滚动。检查实际 DOM、零外部请求、CSP 与纯文本回退。
- [x] 运行 `python -m unittest tests.test_ui tests.test_ui_page`，确认未渲染表格等新增断言失败。
- [x] 固定并记录经核验的离线依赖版本和许可证。静态资源按文件名显式放行，禁用 HTML、自动链接、图片和可点击链接，保留可见文本。只高亮受支持语言，未知或异常时转义显示原文，不能向页面插入未转义的原生 HTML。
- [x] 实现不超过约 900 像素的正文列、中文行距、表格与代码块内部滚动。只在接近底部时跟随，其他情况按首条可见消息及相对位置恢复。无变化不重建正文。
- [x] 重跑页面与安全测试，执行 `node --check link/static/desktop_observer.js` 和 `git diff --check`。配置原有隔离 native-center 协议夹具后执行 `python -m unittest discover -s tests -t .`，列明任何跳过或失败。
- [x] 对照 B 版检查桌面和窄屏截图、改名恢复、后台追加及重启。确认不写原生数据，验证通过后清理本次备份并提交。

## 验收结果

- 实现提交范围为 b29e65e 至 e536807。隔离 native-center 夹具下最终完整运行 736 项全部通过，无跳过。中途出现过旧进程没有加载新增脚本路由、访问校验和邮件重启测试偶发连接中止，重新启动测试进程后均通过。
- 使用临时监控库验证两种来源的导入、同名、重启和恢复。未修改正式清单或原生会话。浏览器在 1177 和 390 像素下检查中文表格、代码块、标题和滚动。脚本语法与差异检查通过。
