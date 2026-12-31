# 跨电脑配对的原端能力核验

## 2026-12-31 隔离测试

下表只适用于列出的测试宿主。模型使用合成输入，无账号和用户项目。未核验的桌面版本和真实会话保持关闭。两个宿主均未达到跨电脑执行的验收条件。

| 宿主 | identify | read | execute | 证据和限制 |
| --- | --- | --- | --- | --- |
| Windows Codex CLI 0.180.0 的隔离 App Server | true | false | false | 通过本机代理核对原线程和项目。两次采样都向模型声明本地工具，本机缺少强制禁用网页搜索的受管策略。未验证所有工具执行前的阻断和原生审批。 |
| DSH 0.3.0-rc.2 的隔离 Cordis 宿主 | true | true | false | 真实 Agent 对象提供会话身份，可在原会话上下文做无工具推理。仅验证了原生注册表中的测试工具，未验证桌面完整插件和工具链。 |

`identify` 只表示可在所测宿主核对对象和会话。Codex 测试沿用临时桌面来源标记，未连接正在运行的桌面应用，未证明真实发起命令的归属。DSH 的 npm 包测试也不能代表桌面应用。接入时仍须核对原端、项目、已加载状态和实际调用来源。不能根据表格直接为真实会话授予权限。

### Codex

- `app-server proxy` 的 `initialize` 验证隔离的 `CODEX_HOME`、系统和版本。`thread/read` 核对原线程，`turn/start` 仅用于建立无敏感信息的测试上下文。
- `thread/sample` 固定 `expectedTurnId`，关闭 MCP，禁止在运行中插入。普通采样返回 `blue`。模型仅返回未注册的 `marker` 调用时得到 `text=null`，这只能证明没有文本答复。两次采样请求均向模型声明了 `exec_command` 等工具，且 `tool_choice=auto`，无法证明无工具推理或实际调用前拦截。
- `thread/turns/list` 仍仅有原轮次且状态为完成。重启隔离进程后原会话保持关闭，拒绝答疑，没有新增模型请求，测试配置文件未变。
- `configRequirements/read` 未给出 `allowedWebSearchModes` 限制，`can_serve` 返回假。单次请求没出现网页搜索无法证明会话永远不能使用搜索。未验证受控工作轮次、每次调用的真实参数与审批，不能允许执行。

### DSH

- `ctx.agents.get` 核对已加载对象。测试工具的 `exec.agent.session.id` 对应原会话。释放对象后再次投递，没有恢复会话或启动新轮次。
- `session.deriveMessages()` 读取本地会话上下文，`ctx.llm.stream` 传入空工具列表。合成模型返回文本时读到 `blue`，返回工具请求时测试直接拒绝，未进入 Agent 循环或追加会话事件。
- 在临时目录中，普通 `deliver` 加 `followup` 不能阻止越界写入。加上 `ctx.tools.guard` 后，同一轮只写出 `allowed`，`denied` 被阻断。第三个操作由 `tools/pre-execute` 请求审批，测试插件只返回拒绝。`approval/asked` 与 `approval/decided` 编号一致，未写出 `approval`，`turn/start` 与 `turn/end` 编号一致，原审批策略保持 `ask`。该测试没有覆盖其他工具注册表、嵌套调用或完整桌面环境。

## 复测

在仓库根目录的独立 PowerShell 进程运行，使用已安装的受信任程序。按本机安装位置调整路径。Codex 控制套接字需要较短且可写的临时目录。测试自己创建临时项目和测试会话，禁止传入日常会话、配置或凭据。

```powershell
$py = (Resolve-Path -LiteralPath '.venv/Scripts/python.exe').Path
$npm_modules = Join-Path $env:APPDATA 'npm/node_modules'
$env:LINK_CODEX_EXE = Join-Path $npm_modules '@openai/codex/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe'
$env:LINK_DSH_DIR = Join-Path $npm_modules '@deepseek-ai/dsh'
& $py -B -m unittest tests.test_collaboration_runtime_live -v
node --test tests/test_dsh_collaboration_live.mjs
```

缺少对应路径变量时测试报告跳过。跳过、只见工具结束通知、部分审批请求或模型自行遵守提示均不计为能力通过。两台不同网络电脑上的三种组合双向实测仍待完成。
