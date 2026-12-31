# 本机配对

本机配对适用于同一台 Windows 电脑上的 Codex 和 DSH 桌面会话。Codex 在正在执行的任务中提问，DSH 使用已打开的原会话作答，也可以在同一任务内向 Codex 反问。原有 SSH 连接仍由 DSH 管理。界面显示 LA 经本机通道转发的问答。

## 首次使用或从单配对升级

1. 在 DSH 中结束正在进行的问答。退出旧版 LA 托盘，从包含本功能的项目目录运行 `start.cmd`，从托盘打开新工作台。旧页面指向旧端口。
2. 已经链接过 LA 插件的用户，在新版项目根目录打开 PowerShell，运行下面的命令更新插件。它会核对原安装目录和包名，并在同一目录备份旧的入口。这一步由用户在本机手动执行。

```powershell
$dataDir = if ($env:LINK_DATA) { $env:LINK_DATA } else { Join-Path $env:USERPROFILE '.link_anything\data' }
$pluginDir = Join-Path $dataDir 'desktop_observer\consultation\dsh_plugin'
$manifest = Get-Content -LiteralPath (Join-Path $pluginDir 'package.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json
if ($manifest.name -ne '@local/link-anything') { throw 'Unexpected DSH plugin' }
$entry = Join-Path $pluginDir 'index.js'
$backup = Join-Path $pluginDir ("index.js." + [guid]::NewGuid().ToString('N') + ".bak")
Copy-Item -LiteralPath $entry -Destination $backup -ErrorAction Stop
Copy-Item -LiteralPath .\link\dsh_plugin\index.js -Destination $entry -Force -ErrorAction Stop
```

3. 在 DSH Desktop 的插件管理页重新加载 LA 插件。若宿主提示需要重启，先保存当前工作并按原端提示操作，然后手动打开原 DSH 会话。原来的一对配置在双方都已监控、身份与路径核对成功后导入一次。若提示尚未匹配，请先导入原会话。

首次安装时，确认 DSH Desktop 信任这个本机插件。插件运行在桌面宿主中，能向获授权的已加载会话投递问题。请先核对项目里的 `link/dsh_plugin`。在本机插件目录为空时，进入新版项目根目录，用下面的命令准备本地包。

```powershell
$dataDir = if ($env:LINK_DATA) { $env:LINK_DATA } else { Join-Path $env:USERPROFILE '.link_anything\data' }
$pluginDir = Join-Path $dataDir 'desktop_observer\consultation\dsh_plugin'
if (Test-Path -LiteralPath $pluginDir) { throw 'Existing installation' }
New-Item -ItemType Directory -Path $pluginDir -ErrorAction Stop | Out-Null
foreach ($name in @('package.json','cordis.patch.yml','index.js')) {
    Copy-Item -LiteralPath (Join-Path '.\link\dsh_plugin' $name) -Destination $pluginDir -ErrorAction Stop
}
```

在 DSH Desktop 的插件管理页安装并启用这个本地包。安装了桌面自带命令的用户也可以在同一个 PowerShell 窗口执行以下命令。安装完成后核对桌面环境已加载 `@local/link-anything`。如自定义了 `LINK_DATA`，请让 LA、Codex 命令和 DSH 宿主使用相同的目录。

```powershell
$desktopCli = Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd'
& $desktopCli plugin --profile desktop add ("link:" + $pluginDir.Replace('\','/')) --offline --ignore-scripts
```

## 在工作台操作

1. 在 **导入会话** 里分别导入 Codex 和 DSH。核对项目、目录和会话 ID。同名会话可通过会话编号、悬停提示和会话详情区分。
2. 进入 **本机配对**，选 **新建配对**，选择一个 Codex，勾选所需的 DSH，点 **确认配对**。使用 **添加配对** 可以继续增加这一组的 DSH。另一个 Codex 可单独选择同一个 DSH。共享的 DSH 会沿用原会话已有的上下文、工具权限和原端审批。
3. 点击组内 Codex 或空白处进入详情。默认按时间显示整组的提问、回复、反问和答复。点 DSH 卡片可直接筛选，点 **全部** 还原，点标题栏 **本机配对** 返回。已经配对只表示授权，桌面端收到请求后才会检查原会话是否打开。
4. **断开** 仅撤销当前这条授权，清除这条连接在 LA 的问答记录。解除监控会同步断开相关配对。每条连接最多保存最近 200 条本机问答，原端记录与已接手任务仍由原应用管理。请按双方可共享的信息范围提问。

## 在已配对的 Codex 原会话里提问

打开目标 DSH 会话，在 Codex 里说明要通过 LA 向哪一个 DSH 提问。将 DSH 会话详情里的完整 ID 提供给 Codex。举例要求它执行下列命令，替换尖括号及其中的内容。每条问题只发给指定目标。

```text
python -m link.cli consult local <DSH会话ID> --body "请查看当前工作区的 Python 版本。"
```

在原 Codex 工作目录运行，使用本项目的 Python 依赖和新版命令。出现反问时，发起端保持第一条命令运行，并在同一任务中用输出的反问 ID 作答。

```text
python -m link.cli consult reply <反问ID> --body "请使用当前项目的虚拟环境。"
```

不同 DSH 可并行，同一 DSH 一次只处理一轮。超时时间从提问开始计算，最多十分钟。显示「等待确认」时，请自行确认并打开原会话，然后重新发问。超时或断开后，先检查原端是否已执行操作。
