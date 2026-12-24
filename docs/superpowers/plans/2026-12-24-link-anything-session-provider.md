# 内嵌会话独立选择供应商实施计划

> 执行时使用 superpowers:subagent-driven-development 或 superpowers:executing-plans，逐项开发并验证。

**目标**　工作台为每个 Claude Code、Codex 和 dsh 会话独立指定供应商，在原生能力允许时续接同一对话，失败时恢复并说明原因。

**架构**　沿用 Windows ConPTY 和现有本机 HTTP 服务。适配器负责配置与原生状态，终端管理器负责互斥、进程替换及回退，工作台负责权限、持久化及视图。每个进程拥有独立的本机状态目录。

**技术栈**　Python 3.12、pywinpty、Node.js、原生 JavaScript、xterm、unittest 和项目现有 Chrome 测试工具。

**设计**　[已确认的设计](../specs/2026-12-24-link-anything-session-provider-design.md)

## 全局约束

- 保留默认启动、共享只读、外部窗口和原有恢复接口。供应商和模型仅用于目标进程。保留原生 UUID，禁止另建会话续接、重发任务、覆盖全局偏好。
- 只允许本机已配置的目标。命令行、页面、持久化映射和日志禁止携带密钥。终端内容与会话身份留在本机。
- 代码注释和文档用中文，程序打印文字用英文。复用现有工作树。测试使用隔离配置和本机模拟端点。

## 重点检查

1. 同名模型跨供应商，dsh 的共享偏好文件必须保持原值。
2. 配置同名换地址或被删除时阻止恢复，凭据不串用。
3. Codex 0.180.0 预检拦截已有线程换供应商，两个新进程可分别指定配置。
4. 重复请求、刷新、共享和退出同时发生时单次执行，保留私有绑定，禁止旧输入写入新进程。
5. 恢复失败、回退再次失败时保留重试入口、草稿和原配置。

### Task 1 · dsh 原生会话选择

文件为 `link/adapters/dsh_provider.py`、`link/adapters/dsh_provider.mjs` 和 `tests/test_dsh_provider.py`。保持原有 `dsh.py` 启动函数接口。使用用户现有 dsh 0.3.0-rc.2 和 dsh-tui 0.21.3 的原生配置及主会话接口，避免 `/model` 写全局文件。

- [x] 写 `test_switch_same_model`、`test_reject_busy_or_wrong_session`，断言切换后 `(provider, model)` 与目标完全相同、错误会话拒绝、偏好文件字节相同。
- [x] 运行 `.venv/Scripts/python.exe -X utf8 -B -m unittest tests.test_dsh_provider`，先确认缺少适配器。
- [x] 实现 `catalog() -> list[dict]`，每行含 `id,label,provider,model,models,stamp`，均为字符串，只有 models 是模型 ID 列表。id 为供应商 ID，stamp 为配置来源及接口身份摘要。仅返回可供本机选择的供应商，无默认占位项。优先通过 dsh 原生配置或其已安装的解析库读取，禁止输出密钥。
- [x] 实现 `prepare(folder: Path, selection: dict | None) -> list[str]`，folder 是已创建的独占目录，返回追加到 dsh --profile 名称之后的 --patch 及路径。选择含 provider、model，None 保留原生默认。仅在目标进程加载插件，获取当前主会话和已加载模型目录。通过 `status(folder: Path) -> dict` 返回 `session_id,provider,model,busy` 和可选 `error`，未就绪返回空字典。切换用 `switch(folder: Path, session_id: str, selection: dict, timeout: float) -> dict`，成功返回新状态，失败抛脱敏 RuntimeError。主机调用者负责失败后再次调用原选择，插件校验 UUID、忙碌、能力、请求过期，防止迟到操作覆盖新选择。使用 agent.model.select/current，保持原生持久化，禁止操作子会话。
- [x] 重跑单测并在隔离目录用真实 dsh 和本机模拟供应商验证下一轮的实际路由、PID、偏好隔离与恢复。记录实验结果。提交 `feat: 支持 dsh 主会话独立选择模型供应商`。

### Task 2 · Codex 和 Claude 的启动配置与原生回执

文件为 `link/providers.py`、`link/adapters/provider_hook.py`、`tests/test_providers.py`。消费任务 1 的目录及进程接口。

- [x] 写 `test_codex_profiles`、`test_claude_isolation` 和 `test_changed_config`。断言裸供应商使用 `-c`、独立配置使用 `--profile`，Claude 进程只收到相应密钥，地址变化阻止复用。
- [x] 用 `.venv/Scripts/python.exe -X utf8 -B -m unittest tests.test_providers` 检查缺少实现的失败。
- [x] 实现 `catalog(runtime: str) -> list[dict]`、`resolve(runtime: str, choice: dict) -> dict` 和 `prepare(runtime, argv, env, folder, selection, resume_id)`。服务端根据 id、stamp、model 重新解析，选择记录只保存非敏感标识。Claude 使用用户目录中的 *.settings.json 和进程级钩子，Codex 读取 TOML。通过 `status(runtime, folder) -> dict` 读取本轮独立回执。对无可靠证据的启动保留待确认状态。
- [x] 复跑测试，使用隔离端点检查真实 CLI 的启动参数与请求去向，提交 `feat: 解析本机供应商并隔离终端配置`。

### Task 3 · 工作台切换、验证和回退

改动 `link/terminal.py`、`link/workspace.py`，切换流程放在 `link/provider_switch.py`，新增 `tests/test_provider_switch.py`。复用任务 2 的配置和状态接口。

- [x] 先写 `test_switch_and_rollback`、`test_conflicts` 和 `test_retry_original`，断言 UUID 相同、重复请求只切换一次、原 PID 在预检失败时保留、私有绑定可用、旧输入被拒绝、双失败可重试。
- [x] 运行 `.venv/Scripts/python.exe -X utf8 -B -m unittest tests.test_provider_switch`，确认接口尚缺失。
- [x] 新增本机 POST `/api/terminal/providers`、`/api/terminal/switch`，新建可传 `choice`。切换按 terminal_id、client_id、seq、进程代次和请求编号检查。保留终端 ID 和宿主标记，替换进程递增代次。工作台快照提供进度、错误、可重试状态。按项目、CLI 和 UUID 原子保存已确认配置引用。
- [x] 异步执行等候空闲、正常退出、单次恢复、核验和单次回退。忙时可取消，回退失败可重试原选择。限制共享、咨询和输入冲突，阻止未验证的跨供应商恢复。
- [x] 运行任务测试及 `tests.test_terminal tests.test_workspace`，验证通过后提交 `feat: 工作台会话切换和原供应商恢复`。

### Task 4 · 工作台交互和联合回归

改动 `link/static/sessions.js`、`link/static/terminal.js`、`link/static/workspace.css`，按需调整 `link/static/chat.js`。浏览器回归放在 `tests/test_workspace.py`。

- [x] 写浏览器测试 `test_provider_menu` 和 `test_switch_keeps_draft`，检查默认一键启动、目标选择、只读限制、恢复进度、同页草稿及标签位置。
- [x] 用 `.venv/Scripts/python.exe -X utf8 -B -m unittest tests.test_workspace.TestWorkspacePage` 验证界面缺少入口。
- [x] 使用工作台现有按钮和弹窗显示供应商、模型、版本限制和失败原因。按代次更新输入队列和渲染器，隔离迟到响应，保留同页对话、视图和草稿。复用工作台轮询，刷新时读后台操作状态。
- [x] 复跑页面回归，再用 `.venv/Scripts/python.exe -X utf8 -B -m unittest discover -s tests -t . -q` 执行全套测试及 `git diff --check`。核对跳过项和模拟端点验证结果，提交 `feat: 在工作台按会话选择供应商`。

## 实施与验收记录

在工作台新建区点击 CLI 名称按原配置启动，点击旁边的「供应商」可单独选择。已有会话从顶部「供应商」进入。需重启的会话先结束本轮对话、处理授权并清空原生输入框。未发送的工作台草稿保留在当前页面。

| 运行时 | 隔离验证结果 | 实际限制 |
| --- | --- | --- |
| Claude Code | 两轮请求经不同本机端点，第二轮使用新凭据并携带原上下文，恢复回执中的 UUID 相同 | 额外配置使用 Claude 用户配置目录下的 `<名称>.settings.json`。用 `env` 设置 `ANTHROPIC_BASE_URL`、`ANTHROPIC_MODEL` 和一种匹配的认证变量。原设置已有模型别名时需在目标配置显式覆盖。认证冲突会阻止启动。 |
| Codex 0.180.0 | 两个新进程分别命中指定端点。同供应商换模型后，原线程的第二轮请求使用新模型。跨供应商切换保留原进程。 | 工作台在本次进程的状态栏显示线程 ID 和模型。首次对话落盘后只读核对线程所属项目和供应商。未核实时不发起重启。 |
| dsh 0.3.0-rc.2 与 dsh-tui 0.21.3 | 同名模型跨供应商切换保持 PID 和 UUID。原生恢复后使用已选供应商，另开会话仍按默认值，偏好文件字节不变。 | 仅列出能从本机配置核实的供应商。进程启动后接口配置发生变化时需重新启动。恢复时阻止 TUI 自动向旧供应商发送摘要。 |

验证使用临时目录、合成对话、测试凭据和本机 HTTP 服务。工作台不会自动向真实套餐发送探测消息，也不保证套餐余额或远端模型可用性。

最终回归覆盖全部 37 个测试模块，按四组运行。独立认证服务使用本机的 `native-center` 工作树。1,527 项中 1,526 项通过，Windows 按条件跳过 1 项仅适用于 POSIX 的权限位测试。dsh 请求文件被占用的回归修复后，重跑了包含该用例的 623 项测试，并通过 Node 插件连续 100 次选择与回读。JavaScript 语法和 Git 差异检查通过。
