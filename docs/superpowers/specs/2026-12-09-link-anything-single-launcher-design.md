# link_anything 启动器唯一化（single-launcher）设计

日期：2026-12-09　｜　状态：待批准　｜　上游事故：同日两次「界面空白」

## §1 背景与意图

2026-12-09 傍晚（16:28）与深夜（23:03）两次「界面打开是空白的」同根：数据根跟着代码副本走（`link/cli.py:28`＝`<代码根>/data`，唯一覆盖是环境变量 `LINK_DATA`，`link/cli.py:49`），而机器上有两份长得一模一样的 `start.cmd`——

- 项目根 `C:\Users\kang\Documents\project\link_anything\start.cmd`：`cd /d "%~dp0"` 后起本检出的 `cli.py tray` → 落在仓库旁的空壳 `data/`（23:03 被当场重建，`agents/`、`doorkeepers/` 全空，tray.log 自述「数据根 C:\...\link_anything\data」）；
- 安装根 `C:\Users\kang\.link_anything\start.cmd`：起装好份 → 连真数据根 `~/.link_anything/data`（main／main2／timer 注册记录都在）。

而且 `link install` 会把项目根那份拷去安装根（`link/remote.py:104`）——删了也会长回来。用户裁定：**启动器只留一份，就放在项目目录（日常双击的位置），保证不会点错。**

## §2 目标／非目标／反目标

**目标**
1. 机器上只剩一份可双击的启动器，位于项目根（检出树根）；
2. 双击它必起真系统：数据根＝`~/.link_anything/data`，界面见 main／main2／timer；
3. 合并进 main 后新托盘能力立刻可用——不依赖 `link install` 重装（装好份缺当天合并的图标三态，就是本设计要消掉的别扭）。

**非目标**
- 不改数据根解析机制本身（`cli.py:28` 的默认与 `LINK_DATA` 覆盖原样保留——测试与远端复用同一份代码靠它）；
- 不动钩子安装（hooks 仍指装好份 cli.py，`install.json` 语义不变）；
- 不做「启动器免绑本机 pythonw 路径」的 parked 改进；
- 不处理纯安装机器（无检出）的托盘拉起——那是「多人版」spec 的事，见 §6。

**反目标（出现即失败）**
- 安装根下再出现可双击的 `start.cmd`（第二份再生）；
- 双击启动器后托盘落在空仓库 `data/` 上（即：启动器忘了钉 `LINK_DATA`）。

## §3 做法与取舍（用户已拍板：方案一）

- **方案一（选定）：启动器起「本检出」的 cli.py，脚本内钉 `LINK_DATA` 到安装根的数据根。** 合并即生效、不依赖 install；代价是仓库若停在开发分支，双击跑的就是那份未合并代码（主检出平时在 main，接受并记录在案）。
- **方案二（否决）：启动器起装好份 cli.py。** 代码冻结稳定，但每次合并都得重跑 install 才更新——同一天里已为此别扭两次，且启动器会依赖 install 是否跑过。

无论选哪个，`link install` 都不再携带启动器（`remote.py:104` 那次拷贝是第二份的再生机制，必须拆除）。

## §4 定案

### D1　启动器新内容（项目根 start.cmd，全量替换）

ASCII、CRLF、恰好六行。写法经过两轮 cmd 探针实测（echo 替身、不起托盘）：`%USERPROFILE%` 展开与引号无误；**rem 行里不许出现 `<` `>` `|` 等字符——cmd 连 rem 行都解析重定向**（第一版草稿的 `<code>` 就是被探针前推演抓掉的）。六行内容逐字如下，实施时不得改写：

```cmd
@echo off
rem The only launcher on this machine: starts the tray of THIS checkout with the real data root.
rem cli.py resolves its data root next to the code copy, so LINK_DATA is pinned here.
set "LINK_DATA=%USERPROFILE%\.link_anything\data"
cd /d "%~dp0"
start "" "C:\Users\kang\AppData\Local\Programs\Python\Python312\pythonw.exe" "%~dp0link\cli.py" tray
```

（pythonw 写死本机 Python312 绝对路径，沿用现行启动器惯例；`cli.py:1103` 帮助文案「双击 start.cmd 走的就是它」语义不变。四行原文在 git 历史 `22bedb4` 里，即是备份。）

### D2　install 不再带启动器

`link/remote.py`：删 `LAUNCHER` 常量（:33）、删 `install_launcher`（:80-92）、`install_local`（:95-105）删去 `install_launcher(root)` 调用，文档字符串改回「安装三步」＋一句为什么不带启动器。装好份代码在重装前仍是旧版：旧版 `install_launcher` 在源根找不到 start.cmd 时本来就返回 False 不拷（现役容错），不会复活第二份。

### D3　现存第二份退役

实施时删除 `C:\Users\kang\.link_anything\start.cmd`（一次性；此后新版 install 不会再带来，旧版 install 也因源根无此文件而跳过）。

### D4　测试（tests/test_remote.py）

- `test_install_local_brings_the_launcher` → 改为 `test_install_local_leaves_no_launcher`：install 后 `self.home / 'start.cmd'` 不存在；
- `test_start_cmd_is_the_four_line_launcher` → 改为 `test_start_cmd_is_the_six_line_launcher`：仍从树根读字节，断言纯 ASCII、恰六个 CRLF、无裸 LF、六行逐字内容（见 D1）；
- 删 `test_install_launcher_without_a_launcher_in_the_source` 与 `test_install_launcher_copy_failure_is_not_swallowed`（函数随删）。

净变化：全量用例 909 → 907（＋1 skip＋1 基线 warning 不变）。

### D5　验收

自动化：`tests.test_remote` 先红后绿；全量 `python -m unittest discover -s tests -t .` 与基线一致（907＋1 skip＋1 warning）。
真机（plan Task 5）：删装好份 start.cmd → 停掉现仓库份空根栈（杀前复核命令行）→ 用户双击项目根 start.cmd → 核对四点：托盘在、tray.log 新行「数据根 C:\Users\kang\.link_anything\data」、界面见 main/main2/timer、安装根下无 start.cmd。

## §5 风险与边界

1. 仓库停在功能分支时双击＝跑未合并代码（方案一已知代价，§3）；
2. 其他工作树（tray-l-icon@370d、e05c）在合并前各自树根仍是旧版 start.cmd——它们按既定计划退役删除；用户日常只在主检出处双击；
3. 仓库旁的空壳 `data/` 保留：它是开发数据根（`cli.py:28` 机制如此），删了下次开发还会生成；启动器钉了 LINK_DATA 后不再被它误伤；
4. 装好份代码在此后某次 install 前保持旧版——托盘从此跑检出代码，装好份只剩钩子职责。

> **真机验收（2026-12-10 早，四点核对全过）**：用户双击项目根 start.cmd 起真系统——tray.log「数据根 C:\Users\kang\.link_anything\data」✓、安装根无 start.cmd ✓、agents 三注册记录在 ✓、界面实际使用 ✓；随后 ask→answer 全链真机复通（timer 答北京时间，5 条积压提问全部作答）。提交 e8552fb／acb440a 在 main，未推送。

## §6 留给将来的

- 纯安装机器（内网机）无双击启动器：多人版 spec（2026-12-07，待批准）设计它自己的拉起方式时一并解决；
- parked：启动器 pythonw 路径按 install.json 现场重写（免绑本机）——本设计不碰。
