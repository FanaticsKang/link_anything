# 工作台本地对话与终端兼容实施计划

> 按 subagent-driven-development 分工，独立交付后整体验收。

**目标**　落实用户已选 A01–K06 全部 89 项，仅针对 Claude Code、Codex CLI 与 DeepSeek Harness 本机工作台。
**架构**　默认双视图共用一个 PTY，以本机只读会话记录核实消息，屏幕仅用于降级、编辑区和待处理控制。独立结构化会话显式启用，恢复、分支和文件回退必须区分。
**技术栈**　Python、原生 JavaScript、xterm、Windows ConPTY 和本地 CLI。Orca 源码位于 C:/Users/kang/Documents/project/orca，基线 62e54a28。
**规格**　[用户确认的清单](C:/Users/kang/.codex/visualizations/2026/12/24/01a2a6e5-8987-7f61-8be3-709a1f821cea/orca_checklist.md)，逐项参考其中对应的源码与验收场景。

## Global Constraints

只处理本机对话和终端，不改 Agent 连接、网络共享或手机接入。不得自动向交互终端写入额度命令、Esc 或授权。所有正文按已核验的当前项目和原生会话 ID 隔离，不扫读其他会话正文，不记录密钥、不发起真实付费调用。默认不另存全文。沿用既有会话级供应商选择与失败回退。代码和文档注释用中文，打印文字用英文。隔离工作树内按测试驱动开发，先见失败再实现后重跑，通过后仅提交负责文件。

## 复核重点

同文重复与重复回显分开。旧代次迟到的按键和结果要拒绝。窗宽变化和输入法候选不能误提交。身份、授权或恢复不确定时拒绝写入。第三方套餐不可借用官方额度。

### 任务一 本地记录读取和归一化

- [x] 先在 tests/test_transcript.py 用临时目录覆盖 B02–B08、C01–C02、C04、D01–D02、E01–E02、E05、H04–H05、J05–J06 的后端部分。测试版本、格式、压缩、半行、追加、截断、同文多次、系统注入、子任务、伪造路径、ID、项目、重放与工具结果。命令 .venv/Scripts/python.exe -m unittest tests.test_transcript。
- [x] 只负责 link/transcript.py、可选配套解码模块、link/adapters/provider_hook.py 必要的已核验路径记录、requirements-terminal.txt 必要的 zstd 依赖和上述测试。实现 read_transcript(item, limit=200, version='') 返回 {sid,version,turns,more,usage,status,reason}，同版本可省 turns，status 为 ready、waiting 或 unavailable。item 来自 TerminalManager._get，读取 item.provider 已核验状态。turns 顺序列表，每条 {id,role,text}，role 为 user、agent、tool、status 或 progress，工具加 name、call_id、output、patch，按需加元数据。usage 对象。变更协议先告知集成方。调用路由和前端由集成方实现。
- [x] 先检查 Orca 与本机安装包源码，核实记录位置与字段，必要时沟通接入本地事件。测试通过后自审。

### 任务二 本地独立结构化模式

- [x] 用 tests/test_structured.py 和确定性子进程协议夹具覆盖 K01–K06、J 与 H 的独立模式。命令 .venv/Scripts/python.exe -m unittest tests.test_structured。验证丢失身份、重复请求、权限卡片、中断、异常关闭和回退确认。
- [x] 只负责 link/structured.py、link/structured_*.py、必要的 link/adapters/structured_*.mjs 和对应测试。实现 handle(server, data) 以及 close(server)，集成方负责注册 /api/terminal/structured、生命周期、PTY 转交和前端。以 data.action 处理 open/read/send/interrupt/answer/close 以及按底层能力支持的 fork/rewind 等。open 仅从 server.store 已注册 project_id、runtime、已选 choice 和可选 resume_id 启动，其他调用带 client_id 与独立 chat_id，校验所有权、限制单写，绝不执行用户指定的程序路径。返回 {chat_id,sid,turns,status,capabilities,...}，消息同 {id,role,text}，role 限 user、agent、tool、status、progress，可附 output、patch。尽快同步精确协议给集成方。
- [x] 核对 Orca 和本机 CLI 接口，Claude Agent SDK 或等价底层 stream-json，Codex app-server、dsh ACP，真实启动实现，优先本机已安装组件。支持明确的真实恢复、显式分支与安全的历史回退，无法支持时诚实禁用，不能伪造历史。不改全局设置或用户原始记录文件。复测及自审。

### 任务三 原生终端体验与可靠性

- [x] 在 tests/test_terminal_view.py 验证 I01–I14、B09–B10 及终端侧输入法、多行粘贴和恢复，先见失败。命令 .venv/Scripts/python.exe -m unittest tests.test_terminal_view。
- [x] 只负责 link/static/terminal.js、link/static/terminal_view.js、link/static/terminal_view.css、上述测试，必要时沟通其他文件。原生终端视图工具条等动态创建。集成方负责注册新增脚本和样式、后端与 chat.js。在 terminal_view.js 定义 terminal_view_changed(screen, raw) 供 select_view 调用。保留所有现有 API、单写及代次，清理资源。源码对照 Orca，重视 ConPTY、xterm、IME、字宽、重绘、查找复制、字体、滚轮、拖放和回滚。文件跳转和文件粘贴需要后端时与集成方约定。复测及自审。

### 任务四 对话、交互、模型与集成

- [x] 以 tests/test_workspace.py 和新对话用例锁定 A01–A08、B–E 前端行为、F01–F09、G01–G09、H01–H08、J01–J07、K01–K06。验证零后台写键、三张图、草稿、同文、代码复制、注入、标签隔离、权限与异常。
- [x] 在 link/workspace.py、link/static/workspace.html 及配套工作台文件接入本地接口和脚本。更新 models.js、chat.js，拆分消息渲染、输入与独立会话控制，保持现有入口。实现增量合并、搜索、消息操作、交互卡片、附件、队列和有来源的用量。只在明确点击时切换独立会话或回退。
- [x] 运行 .venv/Scripts/python.exe -m unittest discover 和界面回归。逐项核对差距、修复并报告证据。


## 运行与验收

入口为本工作树的 `start.cmd`。安装 `requirements-terminal.txt` 后由本机托盘服务提供工作台，已在运行的旧服务需重启一次以加载新代码。普通对话和终端共享进程。可在对话的“更多”中停用本地记录读取，或将已确认可恢复的会话转为独立对话。

- Claude Code 对接本机 stream-json，Codex 对接 app-server，dsh 对接 ACP。协议能力以当前 CLI 和选定配置为准。同 ID 转交必须先释放原写入端。只有 Codex 提供由新分支实现的历史回退，不回滚项目文件。
- 自动化入口为 `python -m unittest discover -v`。记录、独立模式、终端与工作台的专项回归为 `python -m unittest tests.test_transcript tests.test_structured tests.test_terminal_view tests.test_workspace`。
- 真实 CLI 验证使用临时配置和本机模拟服务。未使用真实付费服务、个人历史或真实外部工具授权。Windows 真人输入法、高 DPI 和第三方套餐仍需结合实际运行环境验收。
