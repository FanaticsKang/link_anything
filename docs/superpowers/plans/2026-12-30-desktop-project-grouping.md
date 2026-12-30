# 工作台按项目路径归组 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** LA 深色工作台的侧栏把 git worktree 里的会话归到主仓库路径下，与同路径的其他来源（Codex / DSH）会话同组；不在仓库里的会话分组不变。

**Architecture:** 服务端发现候选时读会话目录的 `.git` 文件解析出 `project`（`link/desktop_observer.py`），监控索引新增 `project` 列持久化并在启动时回填（`link/desktop_monitor.py`），页面分组键改为 `row.project || row.root`（`link/static/desktop_observer.js`）。不跑 git 子进程，不改原生读取与快照轮询。

**Tech Stack:** Python 3.12 标准库、SQLite、原生 JavaScript、`unittest` + 无头 Chrome 页面测试（`tests/uichrome.py`、`tests/cdp.py`）。

**Spec:** `docs/superpowers/specs/2026-12-30-desktop-project-grouping-design.md`

## Global Constraints

- 只读：不运行 git 子进程、不写原生记录；`.git` 文件只读前 4096 字节；解析失败（含非 UTF-8、多行、非 `gitdir:`）一律回退为目录自身，不抛错。
- 只有 `gitdir` 指向 `…/.git/worktrees/<名>` 的 linked worktree 归主仓库（去掉末尾三段）；`.git` 目录、无 `.git`、`…/.git/modules/…`（子模块）都归目录自身；不向上查找父目录。
- `gitdir` 相对路径相对会话目录解析；结果经 `native_path` 规范化为与 `root` 同样的绝对路径字符串。
- 分组键沿用 `project_key`（Windows 路径不分大小写）；组名与同名消歧逻辑不变。
- 隐私规则不变：原生标题与正文不落盘；新增的 `project` 只是路径字符串。
- 测试只用临时目录与临时监控库，不得触碰用户的正式清单 `~\.link_anything\data\desktop_observer\desktop_monitor.sqlite3` 与原生会话文件。
- 中文文案：详情弹窗新增一行「会话目录」，仅当会话目录与项目路径不同时显示。
- 命令：在仓库根目录，先 `$env:PYTHONUTF8='1'`；下文 python 指 `.venv\Scripts\python.exe`。unittest 的进度点走 stderr，PowerShell 会把它当错误标红——以末尾的 `OK`/`FAILED` 行和 `$LASTEXITCODE` 为准。
- 环境：若在 DSH 文件沙箱内跑测试，`tempfile.mkdtemp`（mode 0o700）建的目录测试进程自己进不去，全部用例在 setUp 报 PermissionError；须在沙箱外运行（本会话当前已是 danger-full-access）。
- 基线（2026-12-30，main 092cde9）：`python -m unittest tests.test_desktop_observer tests.test_desktop_monitor tests.test_ui_page tests.test_ui tests.test_workspace` → 28 个用例 OK，1 个跳过。

## Review Focus

1. `.git` 文件是 CRLF 换行、或含中文仓库路径 → 仍要解析出主仓库。→ Task 1 测试覆盖。
2. 旧索引升级时 worktree 目录已被删 → 回填为会话目录自身，不能让启动失败。→ Task 2 迁移测试覆盖（行 `a`）。
3. 导入后 worktree 被删再重启 → 仍归主仓库（持久化值不重算）。→ Task 2 测试覆盖。
4. 组 tooltip、顶栏项目名、详情「项目路径」都要显示主仓库而不是 worktree；普通检出的会话不显示「会话目录」行。→ Task 3 页面测试覆盖。
5. 搜索按项目路径（如 `alpha`）要能同时命中主检出与 worktree 里的会话。→ Task 3 页面测试覆盖。

---

### Task 1: 发现层解析项目路径

**Files:**
- Modify: `link/desktop_observer.py:175-187`（`_candidate`）、新增 `project_path`
- Test: `tests/test_desktop_observer.py`

**Interfaces:**
- Produces: `project_path(root: Path) -> Path`（`link.desktop_observer`）；`discover()` 返回的每个候选字典新增键 `project: str`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_desktop_observer.py` 的 `DesktopObserverTest` 里新增两个用例（文件顶部补 `from pathlib import Path`）：

```python
def test_project_path_follows_linked_worktree_only(self):
    main = self.home / '主仓库' / 'shared'
    worktree = self.home / '.codex' / 'worktrees' / '1f33' / 'shared'
    worktree.mkdir(parents=True)
    git = worktree / '.git'
    forward = str(main).replace('\\', '/')
    for text, expected in [
        (f'gitdir: {forward}/.git/worktrees/wt1\n', main),
        (f'gitdir: {forward}/.git/worktrees/wt1\r\n', main),
        (f'gitdir: {forward}/.git/worktrees/wt1', main),
        (f'gitdir: ../../../../主仓库/shared/.git/worktrees/wt1\n', main),
        (f'gitdir: {forward}/.git/modules/sub\n', worktree),
        (f'gitdir: {forward}/worktrees/wt1\n', worktree),
        (f'gitdir: {forward}/.git/worktrees/wt1\nextra\n', worktree),
        ('', worktree),
        ('x' * 5000 + f'\ngitdir: {forward}/.git/worktrees/wt1\n', worktree),
    ]:
        git.write_text(text, encoding='utf-8')
        self.assertEqual(observer.project_path(worktree), expected, text[:40])
    git.write_bytes(b'\xff\xfe gitdir: x')
    self.assertEqual(observer.project_path(worktree), worktree)
    git.unlink()
    self.assertEqual(observer.project_path(worktree), worktree)
    git.mkdir()
    self.assertEqual(observer.project_path(worktree), worktree)
    git.rmdir()
    worktree.rmdir()
    self.assertEqual(observer.project_path(worktree), worktree)
    (main / '.git').mkdir(parents=True)
    self.assertEqual(observer.project_path(main / 'sub'), main / 'sub')

def test_discover_reports_project(self):
    self.cwd = str(self.home / '.codex' / 'worktrees' / '1f33' / 'shared')
    Path(self.cwd).mkdir(parents=True)
    (Path(self.cwd) / '.git').write_text(
        'gitdir: %s\n' % str(self.home / 'main' / '.git' / 'worktrees' / 'wt1').replace('\\', '/'))
    self.codex()
    self.file.write_bytes(lines(self.header))
    row, = observer.discover()
    self.assertEqual(row['root'], self.cwd)
    self.assertEqual(row['project'], str(self.home / 'main'))
```

同时把 `test_discovery_without_body_and_archive_move` 里的键集合断言改为含 `'project'`，并加一行 `self.assertEqual(row['project'], row['root'])`（夹具目录没有 `.git`）。

- [ ] **Step 2: 运行确认失败**

Run: `python -m unittest tests.test_desktop_observer`
Expected: FAIL/ERROR，`AttributeError: module 'link.desktop_observer' has no attribute 'project_path'`，键集合断言失败。

- [ ] **Step 3: 实现 `project_path` 并在 `_candidate` 里带上 `project`**

在 `link/desktop_observer.py` 的 `_candidate` 之前新增：

```python
def project_path(root: Path) -> Path:
```

规则（Global Constraints 第 1、2、3 条）：打开 `root / '.git'` 读前 4096 字节，`except (OSError, UnicodeDecodeError)` 回退 `root`；用 `re.fullmatch` 匹配单行 `gitdir: <路径>`（允许尾部空白与 `\r\n`），不匹配回退 `root`；`gitdir = native_path(匹配组)`，不绝对则 `root / gitdir`；`parts = gitdir.parts`，当 `len(parts) >= 3 and parts[-3] == '.git' and parts[-2] == 'worktrees'` 时返回 `Path(*parts[:-3])`，否则返回 `root`。

`_candidate` 的返回字典新增 `project=str(project_path(root))`（`root` 已是 `native_path` 后的 Path，Codex 与 DSH 两条路径都经过它）。

相对路径会带 `..` 段而 `Path` 的相等比较不会消掉它：绝对与相对两种情况都再经 `Path(os.path.normpath(...))` 做词法规范化（不走文件系统、不改大小写），然后才取 `parts`。

- [ ] **Step 4: 运行确认通过**

Run: `python -m unittest tests.test_desktop_observer`
Expected: OK

- [ ] **Step 5: Commit**

```bash
git add link/desktop_observer.py tests/test_desktop_observer.py
git commit -m "发现候选时把 linked worktree 解析为主仓库路径"
```

---

### Task 2: 监控索引持久化 `project`

**Files:**
- Modify: `link/desktop_monitor.py:54-75`（迁移与 `saved` 查询）、`link/desktop_monitor.py:115-124`（`add`）
- Test: `tests/test_desktop_monitor.py`

**Interfaces:**
- Consumes: Task 1 的候选字段 `project: str`、`desktop_observer.project_path(root: Path) -> Path`。
- Produces: `sessions` 表新增列 `project TEXT`（迁移后非空）；`snapshot()` / `detail()` / `add()` 返回的公开行都含 `project: str`。

- [ ] **Step 1: 写失败测试**

修改 `test_migration_rollback_and_order`：在 `self.monitor.close()` 之后建一个 worktree 目录，并让行 `z` 的 `root` 指向它；成功启动后多断言两件事。

```python
    worktree = self.home / 'worktrees' / 'wt'
    worktree.mkdir()
    (worktree / '.git').write_text(
        'gitdir: %s\n' % str(self.home / 'main' / '.git' / 'worktrees' / 'wt').replace('\\', '/'))
    # 原 INSERT 改为：
    db.executemany("""INSERT INTO sessions(key, runtime, home, sid, root, updated, inputs)
                      VALUES (?, 'codex', ?, ?, ?, 1, 7)""",
                   [(key, str(self.home), key, str(worktree if key == 'z' else self.home))
                    for key in ('z', 'a')])
    # 原 DROP TRIGGER / start() 之后追加：
    self.assertIn('project', [row['name'] for row in db.execute('PRAGMA table_info(sessions)')])
    self.assertEqual(db.execute('SELECT key, project FROM sessions ORDER BY key').fetchall(),
                     [('a', str(self.home)), ('z', str(self.home / 'main'))])
```

新增用例：

```python
def test_project_persisted_after_worktree_removal(self):
    worktree = self.home / 'worktrees' / 'wt'
    worktree.mkdir()
    (worktree / '.git').write_text(
        'gitdir: %s\n' % str(self.home / 'main' / '.git' / 'worktrees' / 'wt').replace('\\', '/'))
    self.cwd = str(worktree)
    self.db.execute('UPDATE threads SET cwd=?', (self.cwd,))
    self.db.commit()
    self.file.write_bytes(lines(dict(self.header, payload=dict(self.header['payload'], cwd=self.cwd))))
    candidate = next(r for r in self.monitor.discover() if r['runtime'] == 'codex')
    self.assertEqual(candidate['project'], str(self.home / 'main'))
    added = self.monitor.add(candidate['key'])
    self.assertEqual((added['root'], added['project']), (str(worktree), str(self.home / 'main')))
    self.assertEqual(self.monitor.detail(candidate['key'])['project'], str(self.home / 'main'))
    (worktree / '.git').unlink()
    self.monitor.close()
    self.start_monitor()
    kept = next(r for r in self.monitor.snapshot() if r['key'] == candidate['key'])
    self.assertEqual(kept['project'], str(self.home / 'main'))
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m unittest tests.test_desktop_monitor`
Expected: FAIL——`'project' not in [...]`（迁移未加列）；`KeyError: 'project'`（`add` 的 INSERT 未带列 / 快照无字段）。

- [ ] **Step 3: 实现迁移、查询与写入**

`link/desktop_monitor.py` 的 `start()`：在 `number` 迁移块之后、`CREATE UNIQUE INDEX` 之前加：

```python
if 'project' not in columns:
    db.execute('ALTER TABLE sessions ADD COLUMN project TEXT')
    db.executemany('UPDATE sessions SET project=? WHERE key=?',
                   ((str(desktop_observer.project_path(native_path(row['root']))), row['key'])
                    for row in db.execute('SELECT key, root FROM sessions').fetchall()))
```

（`from link.transcript_decoder import native_path` 加到文件顶部导入区；回填在同一 `BEGIN IMMEDIATE` 事务内，触发器中止时整笔回滚。）

`saved` 的 SELECT 列表追加 `project`；`add()` 的 INSERT 列表与 `VALUES` 各追加 `project` / `:project`。

- [ ] **Step 4: 运行确认通过**

Run: `python -m unittest tests.test_desktop_monitor`
Expected: OK

- [ ] **Step 5: Commit**

```bash
git add link/desktop_monitor.py tests/test_desktop_monitor.py
git commit -m "监控索引持久化项目路径并为旧库回填"
```

---

### Task 3: 工作台按项目路径分组

**Files:**
- Modify: `link/static/desktop_observer.js:101-104`（`matches`）、`127-146`（`project_labels`）、`165-180`（`tree`）、`201-207`（`show_info`）、`219`（`render`）、`433`（`change` 的 add 分支）
- Modify: `link/static/workspace.html`（详情弹窗 `<dl>`）
- Test: `tests/test_ui_page.py`

**Interfaces:**
- Consumes: Task 2 的快照/详情行字段 `project: str`（旧数据缺省时页面回退 `root`）。
- Produces: 页面内 `function project(row)` 返回 `row.project || row.root`；DOM 新增 `#cwd_row`（含 `#cwd`）。

- [ ] **Step 1: 写失败的页面测试**

在 `tests/test_ui_page.py` 的 `PageTest` 里新增（文件顶部补 `from pathlib import Path`）：

```python
def test_worktree_sessions_join_project_group(self):
    main = self.home / 'alpha' / 'shared'
    main.mkdir(parents=True)
    (main / '.git').mkdir()
    worktree = self.home / '.codex' / 'worktrees' / '1f33' / 'shared'
    worktree.mkdir(parents=True)
    (worktree / '.git').write_text(
        'gitdir: %s\n' % str(main / '.git' / 'worktrees' / 'wt1').replace('\\', '/'))
    self.cwd = str(worktree)
    self.codex()
    self.file.write_bytes(lines(self.header))
    self.cwd = str(main)
    self.dsh()
    self.file.write_bytes(zstd.compress(lines(self.header)))
    self.open_workspace()
    for row in self.server.monitor.discover():
        self.server.monitor.add(row['key'])
    self.wait("document.querySelectorAll('#sessions button[aria-pressed]').length === 2")
    self.assertEqual(self.js("document.querySelectorAll('#sessions [aria-expanded]').length"), 1)
    self.assertEqual(self.js("""(() => { const b = document.querySelector('#sessions [aria-expanded]');
        return [b.querySelector('span').textContent, b.title]; })()"""), ['shared', str(main)])
    self.assertEqual(self.js("['codex','dsh'].map(n => document.querySelectorAll('#sessions button.session svg.' + n).length)"), [1, 1])
    self.js("Array.from(sessions.querySelectorAll('button.session')).find(b => b.querySelector('svg.codex')).click()")
    self.wait("document.querySelector('#sessions button.session svg.codex').closest('button').getAttribute('aria-pressed') === 'true'")
    self.click('#info')
    self.assertEqual(self.js("[document.querySelector('#path').textContent, document.querySelector('#cwd_row').hidden, document.querySelector('#cwd').textContent]"),
                     [str(main), False, str(worktree)])
    self.click('#close')
    self.js("Array.from(sessions.querySelectorAll('button.session')).find(b => b.querySelector('svg.dsh')).click()")
    self.wait("document.querySelector('#sessions button.session svg.dsh').closest('button').getAttribute('aria-pressed') === 'true'")
    self.click('#info')
    self.assertEqual(self.js("[document.querySelector('#path').textContent, document.querySelector('#cwd_row').hidden]"),
                     [str(main), True])
    self.click('#close')
    for query, count in [('alpha', 2), ('1f33', 1)]:
        self.js("document.querySelector('#search').value='%s'" % query)
        self.js("document.querySelector('#search').dispatchEvent(new Event('input'))")
        self.assertEqual(self.js("document.querySelectorAll('#sessions button[aria-pressed]').length"), count)
```

- [ ] **Step 2: 运行确认失败**

Run: `python -m unittest tests.test_ui_page.PageTest.test_worktree_sessions_join_project_group`
Expected: FAIL——侧栏有 2 个 `[aria-expanded]` 组（worktree 与主检出被拆开）。

- [ ] **Step 3: 实现页面改动**

`link/static/desktop_observer.js`：

- 在 `project_key` 之前新增 `function project(row) { return row.project || row.root; }`，注释一行：linked worktree 由服务端指回主仓库，旧数据回退会话目录。
- `matches`：匹配列表加入 `project(row)`。
- `project_labels`：`const path = project(row); const key = project_key(path); projects.set(key, path.split(/[\\/]+/).filter(Boolean));`。
- `tree`：分组键 `project_key(project(row))`；组按钮 `button.title = project(group[0])`。
- `render`：`by_id('project').textContent = labels.get(project_key(project(active)))`。
- `show_info`：`const path = project(row); by_id('path').textContent = path; by_id('cwd').textContent = row.root; by_id('cwd_row').hidden = row.root === path;`。
- `change` 的 add 分支：`collapsed.delete(project_key(project(result)))`。

`link/static/workspace.html`：在 `<dt>项目路径</dt><dd id="path"></dd>` 之后加 `<div id="cwd_row" hidden><dt>会话目录</dt><dd id="cwd"></dd></div>`。

- [ ] **Step 4: 运行确认通过并做语法检查**

Run: `python -m unittest tests.test_ui_page` 与 `node --check link/static/desktop_observer.js`
Expected: OK（含原有 `test_project_names_and_edit` 的同名目录消歧仍通过）；node 无输出。

- [ ] **Step 5: Commit**

```bash
git add link/static/desktop_observer.js link/static/workspace.html tests/test_ui_page.py
git commit -m "工作台按项目路径分组：worktree 会话并入主仓库并显示会话目录"
```

---

### Task 4: 回归、真机核验与验收记录

**Files:**
- Modify: `docs/superpowers/specs/2026-12-30-desktop-project-grouping-design.md`（文末追加「验收记录」）
- Temporary: `verify_grouping.py`（仓库根目录，用完删除，不提交）

**Interfaces:**
- Consumes: Task 1–3 的全部产出；`link.ui.make_server(data_root, token, port=0)`、`tests.uichrome`（`find_chrome`、`free_port`、`http_get`、`seed_os_password_cache`）、`tests.cdp`（`find_page`、`CDPPage`）。

- [ ] **Step 1: 回归与静态检查**

Run: `python -m unittest tests.test_desktop_observer tests.test_desktop_monitor tests.test_ui_page tests.test_ui tests.test_workspace`，然后 `node --check link/static/desktop_observer.js` 与 `git diff --check`。
Expected: 基线 28 个用例 + 新增 4 个 = 32 个用例 OK（1 个跳过照旧）；后两条无输出。

- [ ] **Step 2: 真机核验（临时监控库，真实原生记录）**

写 `verify_grouping.py`：用 `tempfile.mkdtemp()` 做数据根起 `DesktopMonitor` 并 `discover()`；按 `root` 末尾挑三条候选——`Documents\project\link_anything`（DSH）、`.codex\worktrees\1f33\link_anything`（Codex）、`Documents\默认位置`（DSH）——打印各自的 `root` 与 `project` 并 `add()`；用 `ui.make_server(数据根, token='tok-verify', port=0)` 起服务；按 `tests/uichrome.py` 的方式拉起无头 Chrome，`cdp.find_page` 后 `CDPPage` 导航到 `server.url`，等待 `#sessions [aria-expanded]` 出现，用 `Page.captureScreenshot` 存 PNG 到 `$env:TEMP\la-grouping.png`，并打印 `sessions.innerText` 与点开 Codex 会话详情后的 `#path`、`#cwd` 文本；最后关闭 Chrome、服务与监控，删除脚本。
Expected: 候选打印里 Codex 那条 `project` = `C:\Users\kang\Documents\project\link_anything`；侧栏文本恰有两组 `link_anything`（下挂 2 条，DSH 与 Codex）与 `默认位置`（1 条）；详情「项目路径」为主仓库路径、「会话目录」为 worktree 路径。正式清单与原生会话未被触碰（脚本只读它们）。

- [ ] **Step 3: 记录验收并提交**

在设计文末追加「验收记录（2026-12-30）」：自动测试结果（用例数）、真机核验结果（两组与详情文案）、截图路径。操作者步骤：从本分支重启托盘（`start.cmd`）后，正式清单里的「在 dsh 中连接阿里云服务…」与「你再总结一个orca有的东西…」应同在 `link_anything` 组。

```bash
git add docs/superpowers/specs/2026-12-30-desktop-project-grouping-design.md
git commit -m "记录按项目路径归组的验收结果"
```
