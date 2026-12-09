# link_anything 启动器唯一化 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 机器上只留一份可双击的启动器——项目根的 `start.cmd`，它钉死 `LINK_DATA` 到安装根的数据根后起本检出的托盘；`link install` 不再携带启动器，装好份的 `start.cmd` 删除退役。

**Architecture:** 数据根跟着代码副本走（`cli.py:28`，`LINK_DATA` 是唯一覆盖），所以「点哪份 start.cmd」＝「用哪份数据根」。把唯一的启动器定在检出树根并钉 `LINK_DATA=%USERPROFILE%\.link_anything\data`，双击即真系统；拆掉 `install_launcher` 的拷贝机制防止第二份再生。`cli.py`、store/router/ops/sync/tray/ui 一行不动。

**Tech Stack:** Python 3.12 标准库＋cmd 批处理；`unittest`（本机没有 pytest）。

**Spec:** docs/superpowers/specs/2026-12-09-link-anything-single-launcher-design.md（与本计划一起进分支；动手前先读它的 §3 与 §4）

**代码块的标注**：每个代码块首行写着「文件＋怎么办」——`新建`（建这个文件，内容就是这一块）、`原文`（在文件里恰好出现一次，找得到才动）与紧跟着的`改成`（把它换成这一块）、`整段删除`（原样找到后删除）。照做的人按标注做。

## Global Constraints

- **测试命令**：单模块 `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_remote -v`；全量 `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest discover -s tests -t .`。都在仓库根目录执行。本机没有 pytest；PATH 上排第一的 python/pythonw 是 conda 的，**一律用 Python312 全路径**。
- **基线**：`main@22bedb4` 全量 `Ran 909 tests`＋1 skip＋1 基线 warning 是**无 pystray 的会话 python 口径**（22bedb4 合并时实跑）；**Python312（有 pystray）同树应为 910 跑、0 skip**（推算：本次删 2 测后 Python312 实测 908，加回 2 即 910）。开工实跑先分清自己用的解释器，再比对应口径的数字；1 基线 warning＝WinError 10038，两口径都有。
- **不动的东西**：`link/cli.py`、`link/store.py`、`link/router.py`、`link/ops.py`、`link/sync.py`、`link/tray.py`、`link/ui.py`、`link/static/*` 一行不改；本次只动 `link/remote.py`、`start.cmd`、`tests/test_remote.py`。
- **cmd 批处理只许 ASCII＋CRLF**；rem 行里不许出现 `<` `>` `|` 字符（cmd 连 rem 行都解析重定向）。D1 的六行内容是探针实测过的形状，**逐字照抄，不得改写**。
- **提交**：功能分支 `single-launcher`（基点 `main@22bedb4`）；说明照仓库惯例 `类型(范围)：中文一句话`；**不推送**（推不推 origin 由用户定）。主检出里与本次无关的未跟踪文件（`.zcode/`、`bubble_sort.*`、另一份 peer-centers spec）不进任何提交——`git add` 只点名本任务的文件。
- **用户重构规则**：对 `remote.py`／`test_remote.py` 都是小改＋删函数（远不到一半），不触发备份重写；`start.cmd` 全量重写以 git 历史为备份（四行原文在 `22bedb4`），不额外备份文件。
- **中文标点**：正文与注释用全角「，」。
- **会话防线**：实现者在 zcode 会话里跑 link 操作者命令会被防线拒绝（退出 2）——本计划**不跑 install**，无此依赖；Task 5 的进程操作用 PowerShell 原生 cmdlet（`Get-CimInstance`／`Stop-Process`），不走 link 子命令。
- **会话里不起真进程**：不调 `tray.run()`／`ui.run()`／`serve` 真实现；Task 5 的杀旧栈与用户双击是仅有的真机操作，且排在代码合入之后。

## Review Focus

1. **仓库停在功能分支时双击** → 跑的是那份未合并代码（方案一的已知代价，spec §3/§5；验收时向用户提醒，不加防护）。
2. **install 重跑** → 安装根下不得长出 `start.cmd`（Task 1 的 `test_install_local_leaves_no_launcher` 钉住）。
3. **启动器被改动丢了 LINK_DATA 行** → `test_start_cmd_is_the_six_line_launcher` 逐字断言变红。
4. **树根 start.cmd 被误删** → 同一测试 `read_bytes()` 抛 FileNotFoundError 变红（唯一启动器必须在树根，被测试钉住）。
5. **旧版装好份跑 install**（源根无 start.cmd）→ 旧 `install_launcher` 返回 False 不拷，不复活第二份；Task 5 验收第 4 点核对。

---

## 开始之前（开工准备，不单独成任务）

1. 在主检出切分支：`git -C "C:\Users\kang\Documents\project\link_anything" checkout -b single-launcher`（不开工作树——沿用用户 2026-12-09 对托盘任务的指示）。
2. 把 spec 与本计划提交进分支：`git add docs/superpowers/specs/2026-12-09-link-anything-single-launcher-design.md docs/superpowers/plans/2026-12-09-link-anything-single-launcher.md` ＋ `git commit -m "docs(single-launcher): 启动器唯一化的设计与实施计划"`。
3. 跑一遍全量确认基线：预期 `Ran 909 tests`＋`OK (skipped=1)`＋1 个既有 warning。形状不对先停下报告。

---

### Task 1: 测试先行——启动器的三条新规矩（test_remote.py）

**Files:**
- Modify: `tests/test_remote.py:107-139`

**Interfaces:**
- Consumes: `remote.install_local(config_path)`（现役签名不变）。
- Produces: 测试名 `test_install_local_leaves_no_launcher`、`test_start_cmd_is_the_six_line_launcher`；断言用的六行内容与 spec §4 D1 逐字一致——Task 2 的实现必须精确满足它们。

- [ ] **Step 1: 写失败测试**——三处修改：

原文（两处整段删除，连同中间空行）：

```python
# tests/test_remote.py　整段删除
    def test_install_launcher_without_a_launcher_in_the_source(self):
        # 源目录根下没有 start.cmd（对面的部署包、测试夹具可能只有 link/）：不拷也不报错
        self.assertFalse(remote.install_launcher(self.home, source=self.tmp))
        self.assertFalse((self.home / remote.LAUNCHER).exists())
        (self.tmp / remote.LAUNCHER).write_bytes(b'@echo off\r\n')
        self.assertTrue(remote.install_launcher(self.home, source=self.tmp))
        self.assertEqual((self.home / remote.LAUNCHER).read_bytes(), b'@echo off\r\n')

    def test_install_launcher_copy_failure_is_not_swallowed(self):
        # 拷不动原样抛出，不吞：拷失败要让装的人看见（它排在 hooks on 之后，不影响前三步）
        (self.tmp / remote.LAUNCHER).write_bytes(b'@echo off\r\n')
        with mock.patch('shutil.copyfile', side_effect=OSError('盘满了')):
            with self.assertRaises(OSError):
                remote.install_launcher(self.home, source=self.tmp)
```

原文：

```python
# tests/test_remote.py　改成
    def test_install_local_brings_the_launcher(self):
        # 托盘常驻：install 把项目根下的 start.cmd 一并带到安装目录根下，字节照搬
        remote.install_local(self.cfg)
        source = Path(remote.__file__).resolve().parent.parent / remote.LAUNCHER
        self.assertEqual((self.home / remote.LAUNCHER).read_bytes(), source.read_bytes())
```

```python
# tests/test_remote.py　改成后
    def test_install_local_leaves_no_launcher(self):
        # 唯一启动器定在检出树根（start.cmd 自钉 LINK_DATA 起本检出的托盘）：
        # install 不再带启动器——安装根下不得长出第二份可双击的
        remote.install_local(self.cfg)
        self.assertFalse((self.home / 'start.cmd').exists())
```

原文：

```python
# tests/test_remote.py　改成
    def test_start_cmd_is_the_four_line_launcher(self):
        # 双击启动的批处理：纯 ASCII（cmd 按系统代码页读文件）、恰好四行、进到自己所在的目录、
        # 用写死的 pythonw 绝对路径直调 %~dp0link\cli.py tray——PATH 上排第一的 pythonw 不一定是装了
        # pystray 的那个；cli.py 用绝对路径，进程表里才分得清哪个托盘是哪份代码的
        raw = (Path(remote.__file__).resolve().parent.parent / remote.LAUNCHER).read_bytes()
        self.assertTrue(raw.isascii(), raw)
        self.assertEqual(raw.decode('ascii').splitlines(), [
            '@echo off',
            'rem Start the link_anything tray hidden (pythonw, no console window). Double-click this file.',
            'cd /d "%~dp0"',
            'start "" "C:\\Users\\kang\\AppData\\Local\\Programs\\Python\\Python312\\pythonw.exe" '
            '"%~dp0link\\cli.py" tray'])
```

```python
# tests/test_remote.py　改成后
    def test_start_cmd_is_the_six_line_launcher(self):
        # 双击启动的批处理：纯 ASCII（cmd 按系统代码页读文件）、恰好六行、CRLF 落盘（cmd 对
        # LF-only 的批处理有历史坑）、进到自己所在的目录、钉死 LINK_DATA 到安装根的数据根
        # （数据根跟着代码走，不钉就起一套空仓库 data/ 的托盘）、用写死的 pythonw 绝对路径
        # 直调 %~dp0link\cli.py tray——PATH 上排第一的 pythonw 不一定是装了 pystray 的那个；
        # cli.py 用绝对路径，进程表里才分得清哪个托盘是哪份代码的
        raw = (Path(remote.__file__).resolve().parent.parent / 'start.cmd').read_bytes()
        self.assertTrue(raw.isascii(), raw)
        self.assertEqual(raw.count(b'\r\n'), 6)
        self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))
        self.assertEqual(raw.decode('ascii').splitlines(), [
            '@echo off',
            'rem The only launcher on this machine: starts the tray of THIS checkout with the real data root.',
            'rem cli.py resolves its data root next to the code copy, so LINK_DATA is pinned here.',
            'set "LINK_DATA=%USERPROFILE%\\.link_anything\\data"',
            'cd /d "%~dp0"',
            'start "" "C:\\Users\\kang\\AppData\\Local\\Programs\\Python\\Python312\\pythonw.exe" '
            '"%~dp0link\\cli.py" tray'])
```

- [ ] **Step 2: 跑模块确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_remote -v`（仓库根目录）
Expected: `FAILED (failures=2)`——`test_install_local_leaves_no_launcher`（现在 install_local 还在拷，start.cmd 存在）与 `test_start_cmd_is_the_six_line_launcher`（现文件还是四行旧内容）。

---

### Task 2: 实现——remote.py 拆拷贝机制，start.cmd 重写

**Files:**
- Modify: `link/remote.py:33`、`link/remote.py:80-105`
- Modify: `start.cmd`（全量替换，写法见 Step 3）

**Interfaces:**
- Consumes: Task 1 的两条测试（六行内容、安装根无启动器）。
- Produces: `remote.install_local(config_path=None)`（签名不变，行为＝三步、不带启动器）；`remote.LAUNCHER` 与 `remote.install_launcher` 从此不存在。

- [ ] **Step 1: 删常量**

原文：

```python
# link/remote.py:33　整行删除
LAUNCHER = 'start.cmd'      # 双击启动托盘的批处理（项目根下）；install 把它带到安装目录根下
```

- [ ] **Step 2: 删 install_launcher、改 install_local**

原文：

```python
# link/remote.py:80-92　整段删除
def install_launcher(dest, source=None):
    """把 source 根下的启动器 LAUNCHER（缺省是正在跑的这份代码的项目根）拷到 dest 根下，字节照搬，
    dest 不存在就建。源目录没有这个文件就不拷、返回 False（对面的部署包与测试夹具可能只有 link/）；
    拷不动抛 OSError，不吞。"""
    import shutil
    root = Path(source) if source is not None else Path(__file__).resolve().parent.parent
    src = root / LAUNCHER
    if not src.is_file():
        return False
    dst = Path(dest) / LAUNCHER
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    return True
```

原文：

```python
# link/remote.py:95-105　改成
def install_local(config_path=None):
    """安装：拷代码到 install_root()、写 install.json（python＝本次安装的解释器，
    cli＝装好的 cli.py）、hooks_on 把本机钩子指到装好的那份，最后把启动器 start.cmd 带到
    安装目录根下（源目录没有就不带）。启动器排在最后：它拷不动不影响前三步。返回安装记录。"""
    root = install_root()
    install_code(root)
    rec = write_install_record(root, sys.executable, root / 'link' / 'cli.py')
    from link import cli   # cli 顶层 import 本模块，反向在这里才接上
    cli.hooks_on(config_path or cli.CONFIG_PATH)
    install_launcher(root)
    return rec
```

```python
# link/remote.py　改成后
def install_local(config_path=None):
    """安装三步：拷代码到 install_root()、写 install.json（python＝本次安装的解释器，
    cli＝装好的 cli.py）、hooks_on 把本机钩子指到装好的那份。不再带启动器：唯一的
    start.cmd 在检出树根、自钉 LINK_DATA——装到安装根下会多出一份可点错的
    （2026-12-09 两次「界面空白」事故）。返回安装记录。"""
    root = install_root()
    install_code(root)
    rec = write_install_record(root, sys.executable, root / 'link' / 'cli.py')
    from link import cli   # cli 顶层 import 本模块，反向在这里才接上
    cli.hooks_on(config_path or cli.CONFIG_PATH)
    return rec
```

- [ ] **Step 3: 重写 start.cmd（CRLF 字节落盘，不用编辑器手写）**

先用 Write 工具把下面脚本原样落到 `C:\Users\kang\AppData\Local\Temp\single_launcher\write_start_cmd.py`（内容里的 `\\` 在 Python 源码里就是单反斜杠，照抄即可）：

```python
# 新建　C:\Users\kang\AppData\Local\Temp\single_launcher\write_start_cmd.py
import pathlib
import sys

lines = [
    '@echo off',
    'rem The only launcher on this machine: starts the tray of THIS checkout with the real data root.',
    'rem cli.py resolves its data root next to the code copy, so LINK_DATA is pinned here.',
    'set "LINK_DATA=%USERPROFILE%\\.link_anything\\data"',
    'cd /d "%~dp0"',
    'start "" "C:\\Users\\kang\\AppData\\Local\\Programs\\Python\\Python312\\pythonw.exe" "%~dp0link\\cli.py" tray',
]
raw = ('\r\n'.join(lines) + '\r\n').encode('ascii')
pathlib.Path(sys.argv[1]).write_bytes(raw)
print('wrote', len(raw), 'bytes')
```

然后在仓库根目录执行：

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" "C:\Users\kang\AppData\Local\Temp\single_launcher\write_start_cmd.py" start.cmd`
Expected: `wrote 364 bytes`（2026-12-09 已在 %TEMP% 副本实跑核对：364 字节、ASCII、恰 6 个 CRLF、无裸 LF、splitlines 与上表逐字一致）。

- [ ] **Step 4: 跑模块确认转绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_remote -v`（仓库根目录）
Expected: 全绿 `OK`。

- [ ] **Step 5: 提交**

```bash
git -C "C:\Users\kang\Documents\project\link_anything" add tests/test_remote.py link/remote.py start.cmd
git -C "C:\Users\kang\Documents\project\link_anything" commit -m "fix(install): 启动器唯一化——start.cmd 钉 LINK_DATA 起本检出托盘，install 不再带启动器"
```

---

### Task 3: 残留清点＋全量基线

**Files:**
- 无新增修改；本任务只核对。

- [ ] **Step 1: 残留引用清点**

Run: `grep -rn "LAUNCHER\|install_launcher" link tests --include=*.py`（仓库根目录；Git Bash）
Expected: 0 命中。

Run: `grep -rn "start.cmd" link tests --include=*.py`
Expected: 恰两处——`link/cli.py:1103`（tray 子命令帮助「双击 start.cmd 走的就是它」，语义仍成立）与 `tests/test_cli.py:1099`（注释，说明 start.cmd 拿绝对路径直调 cli.py，仍成立）。超出这两处的命中逐条核对语义，不成立就停下报告。

- [ ] **Step 2: 全量基线**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest discover -s tests -t .`（仓库根目录，约 6 分钟）
Expected: `Ran 907 tests`（909−2）＋`OK (skipped=1)`＋1 个既有 warning。不是这个形状先停下报告。

---

### Task 4: 提交并回 main

**Files:**
- 无新增修改。

- [ ] **Step 1: 合回 main（快进）**

```bash
git -C "C:\Users\kang\Documents\project\link_anything" checkout main
git -C "C:\Users\kang\Documents\project\link_anything" merge --ff-only single-launcher
git -C "C:\Users\kang\Documents\project\link_anything" branch -d single-launcher
```

Expected: main 快进到 Task 2 的 fix 提交。**不推送**——推不推 origin 由用户定。

- [ ] **Step 2: 合并后复跑受影响模块（终审 I1 的教训：checkout/merge 会用 blob 重写工作树，绿跑验证的是磁盘而非提交）**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_remote`（仓库根目录）
Expected: 全绿 `OK`。红了停下报告，不要继续。

---

### Task 5: 真机退役第二份＋验收（代码合入之后才做）

**Files:**
- 无代码修改；机器操作三件：停旧栈、删装好份 start.cmd、用户双击验收。

- [ ] **Step 1: 停掉现仓库份空根栈（杀前复核）**

先只读复核（此刻机器上跑着的就是 23:03 那套空根栈，命令行都指向仓库 cli.py）：

Run: `powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*link_anything*link*cli.py*' } | Select-Object ProcessId,CommandLine | Format-List"`
Expected: 恰两条——一条 `...cli.py" tray`、一条 `...cli.py serve`。多于两条或少于两条：停下报告，不要杀。

复核无误后结束它们（用户若不愿实施者动手，替代＝用户在托盘菜单点「停止 router」再「退出」，跳到 Step 2）：

Run: `powershell -NoProfile -Command "Stop-Process -Id <两条的PID，逗号分隔> -Force"`
Expected: 无输出；再跑一次 Step 1 的只读命令应返回空。

- [ ] **Step 2: 删装好份的 start.cmd（第二份退役）**

先复核存在再删：

Run: `ls -la ~/.link_anything/start.cmd && rm ~/.link_anything/start.cmd && ls ~/.link_anything`
Expected: 删除前列出该文件；删除后 `~/.link_anything` 清单里没有 start.cmd（data／install.json／link／backup-* 仍在）。

- [ ] **Step 3: 用户双击验收（必须用户亲手）**

请用户双击 `C:\Users\kang\Documents\project\link_anything\start.cmd`，点托盘图标打开界面。（从此机器上只有这一份启动器；旧空白界面的浏览器标签页会因旧栈已停而失效，关掉即可。）

- [ ] **Step 4: 四点核对（实施者只读做前三点）**

1. `tail -5 ~/.link_anything/data/log/tray.log`——新行含「数据根 C:\Users\kang\.link_anything\data」；
2. `ls ~/.link_anything`——无 start.cmd；
3. `ls ~/.link_anything/data/agents`——main.json、main2.json、timer.json 都在；
4. 界面（用户看）——通讯录里 main／main2／timer 在列，工作流页正常。

四点全过＝验收通过，把结论回填 spec §5（用户回报后）。

---

## Self-Review 记录（写完计划后自审，已按发现修正）

- **Spec coverage**：D1→Task 2 Step 3；D2→Task 2 Step 1-2；D3→Task 5 Step 2；D4→Task 1；D5→Task 3＋Task 5。无缺口。
- **Step scan**：每步只让实施者写一件确定的事；六行内容逐字钉死（探针实测），测试代码逐字给出。
- **Type consistency**：`remote.LAUNCHER`／`install_launcher` 在 Task 1 后不再被任何测试引用，Task 2 删除后 grep 归零（Task 3 Step 1 核对）。
- **Review Focus**：条目 2/3/4 由 Task 1 的两条测试钉住；条目 1/5 是行为记录＋Task 5 验收项。
- **Proportion**：计划约短于实现两倍的描述量，代码块均为「逐字内容」而非算法描述，符合模板。
