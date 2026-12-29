# LA 个人桌面会话持续监控实施计划

> 执行者按任务使用 superpowers:subagent-driven-development 或 superpowers:executing-plans，逐项勾选。

**目标**　移除内嵌 Harness，仅持续观察用户手动导入的本机 ChatGPT 开发会话和 DSH 会话。

**架构**　托盘拥有本机服务和后台监控任务。独立 SQLite 保存关系、状态、计数及游标，详情从原记录按需解析。浏览器不负责驱动索引更新。

**技术栈**　Windows、Python 3.12、SQLite、backports.zstd、原生 JavaScript、现有托盘及 Chrome 测试夹具。

**设计依据**　[已批准的设计](../specs/2026-12-29-desktop-observer-design.md)

## 全局约束

- 只读原应用。禁止调用模型、启动或接管 CLI、安装钩子、唤醒、恢复、归档和消息注入。首版不启动 Center 或路由。
- 保留无关协议及存储接口、已有用户数据和未提交的实验成果。开始前备份实验文件，改动过半的文件按项目约定在工作区外备份后重写，验证通过后只清理本次备份。
- 中文文档和注释，程序打印英文。每步在仓库根目录使用已有项目虚拟环境的 Python。自动测试均用临时原生目录和独立数据目录。
- 每任务先验证新增测试因预期缺口失败，再实现并复测。只提交本任务涉及的文件。

## 重点复核

1. 同名会话或同一 ID 出现在不同数据根时不得串读。
2. 原应用归档时索引与文件可能先后更新，不能因此丢失绑定。
3. 不完整的压缩帧及重复回显不得造成漏读或重复计数。
4. 在后台读写期间解除监控，迟到结果不能恢复条目或显示旧正文。
5. 升级时旧路由仍在运行，必须区分真实冲突与过期心跳。

### 任务一　独立的桌面记录读取与归档识别

**文件**　重构 `link/desktop_observer.py`、`link/transcript.py`、`link/transcript_decoder.py`，调整 `tests/test_desktop_observer.py`、`tests/test_transcript.py`。

**接口**　`discover() -> list[dict]` 仅返回来源、根目录、原生 ID、项目、最近活动和可空的归档状态。内部 `read_session(binding: dict, cache: dict, limit: int = 200) -> dict` 返回已核验的事件、计数、任务状态及游标。前端只收到不透明键和展示字段。

- [x] 用临时线程库及 DSH 的 v4 压缩记录覆盖双根同 ID、归档迁移、失效路径、子会话、未知归档字段、截断及跨帧追加。验证未导入正文不被解析，推理摘要不出现。
- [x] 运行 `python -m unittest tests.test_desktop_observer tests.test_transcript`，确认新接口和归档用例失败。
- [x] 将实验读取器从终端和模型配置解耦。仅接受经核验的 sessions、archived_sessions 和 DSH 根目录，分别按线程索引和 archivedSessionIds 复查归档。保留原始记录版本及身份校验。
- [x] 实现完整行与完整帧增量解析。区分公开进度、助手消息、用户输入和终态事件，去重后累计全量计数，详情单独限量。临时保留旧调用方需要的入口至任务四。
- [x] 重跑上述命令，核对绿色结果并提交读取器及测试。

### 任务二　持久化关系和独立后台监控

**文件**　新增 `link/desktop_monitor.py`、`tests/test_desktop_monitor.py`。使用任务一的发现与读取接口。

**接口**　`DesktopMonitor(data_root)` 提供 `start()`、`close()`、`discover()`、`add(key)`、`remove(key)`、`snapshot()`、`detail(key, version)`。列表和详情返回可序列化数据，导入幂等，详情只接受已导入键。

- [x] 编写双会话并行追加、无页面更新、退出后补读、重复导入、归档往返、记录丢失复现、慢文件与解除竞态测试。用特征文本断言索引及日志不含正文。
- [x] 运行 `python -m unittest tests.test_desktop_monitor` 确认失败。
- [x] 在 LA 数据目录新建 `desktop_monitor.sqlite3`，按来源、规范化记录根和原生 ID 唯一约束。索引原子更新，删除后以绑定代次拒绝迟到提交。
- [x] 按会话隔离读任务和有界缓存，普通记录每秒检查，归档或失败记录每十秒复查。文件位置变化、解析上下文丢失时重新核验并重建，缺少终态证据显示未知。
- [x] 重跑测试，确认正常小记录两秒内可见、监听停止后无后台更新并提交。

### 任务三　本机工作台和托盘接管监控生命周期

**文件**　重写 `link/workspace.py`、`link/ui.py`、`link/tray.py` 和 `link/static/` 下的 `workspace.html`、`workspace.css`、`desktop_observer.js`。更新 `tests/test_workspace.py`、`tests/test_ui.py`、`tests/test_ui_page.py`、`tests/test_tray.py` 和桌面观察页面测试。

**接口**　复用 `make_server(data_root, token=None, port=0)` 和回环地址令牌校验。只开放工作台资源及 `/api/desktop/` 下的 discover、add、remove、snapshot、detail 操作，调用任务二同名方法。列表不带正文。

- [x] 编写未授权拒绝、旧接口不可达、筛选导入、切换、滚动、关闭页面继续监控、解除清理及旧进程冲突测试。保留现有浏览器安全与单实例测试。
- [x] 运行 `python -m unittest tests.test_workspace tests.test_ui tests.test_ui_page tests.test_tray tests.test_desktop_observer` 确认新增用例失败。
- [x] 本机服务启动和关闭时管理监控器。确认旧托管或投递进程存活时阻止启动，无法核实时提示并使用隔离目录。托盘只负责打开监控页和退出。
- [x] 首页展示已导入会话及状态、计数、更新时间。候选列表可筛选并确认导入，详情只输出纯文本，跟随末尾且保留向上阅读位置。切换和解除时清空旧详情并检查请求代次。
- [x] 重跑上述命令，核对关闭浏览器后仍有索引更新，再提交工作台。

### 任务四　删除旧执行链并做整体验收

**文件**　调整 `start.cmd`、`link/cli.py`、`requirements-terminal.txt`、`README.md`、`docs/native_cli.md`。清除 `link/adapters/`、`link/terminal.py`、`link/structured*.py`、`link/provider*.py`、`link/model_catalog.py`、`link/native_*.py`、`link/mail_wake.py`、`link/mail_workspace.py` 中的旧执行实现及旧前端专用资源。检查 `link/mail_cli.py`、`link/peers.py`、`link/router.py`、`link/sessions.py`、`link/wake.py` 的引用，保留无关通讯与存储职责。同步维护对应测试和专用夹具。

- [x] 在 `tests/test_cli.py` 增加旧执行命令拒绝与启动不加载终端、路由、推理组件的测试，运行 `python -m unittest tests.test_cli` 确认失败。
- [x] 逐处检查导入和命令分派，移除旧执行路径及专用依赖。迁移仍适用的只读、安全和协议断言，只删除已移除行为专用的测试。更新启动、归档与隐私说明，保留 README 原架构图及未来愿景。
- [x] 运行 `python -m unittest discover -s tests -t .`、`node --check link/static/desktop_observer.js` 和 `git diff --check`。核验无悬空引用、无可调用注入入口，逐项记录失败或跳过。
- [x] 隔离启动真实工作台，仅验证用户指定的当前 ChatGPT 开发会话及 DSH 的 session-f14c18df-e17f-4f16-9de9-97802c3fc802。检查切换、关闭页面后重开、重启补读，不代用户发消息。没有自然新增时单列模拟结果。
- [x] 验证通过后清理本次备份，提交清理及验收改动，复核工作区差异。

## 验收记录

最终代码提交为 `d965455`。在 Windows 的 Python 3.12 虚拟环境中，使用临时目录及匹配协议的本机 native-center 测试夹具，运行 `python -m unittest discover -s tests -t .`，722 项全部通过。JavaScript 语法及 Git 差异检查通过。四阶段均已独立审查，整体验收提出的四项修复已复核。

实机验证使用临时索引。指定的 ChatGPT 开发会话与 DSH 会话均可导入、切换、重启恢复，离开页面后收到一条真实 ChatGPT 公开进度。DSH 新增记录和归档往返使用模拟数据验证，未操作原应用。保留原生两种 DSH 编号的精确匹配。未启用正式监控或部署 Center。
