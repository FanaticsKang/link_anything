# LA 工作台按项目路径归组：worktree 会话指回主仓库（短设计）

2026-12-30 · 小改动 · 已批准（用户，2026-12-30：方案 A 与两条准则确认）

## 意图与为什么

用户在 LA 深色工作台侧栏里看到同一个仓库的会话被拆成多组：`link_anything · project`（DSH 会话，主检出）与 `link_anything · 1f33`（Codex 会话）。原因是 Codex 桌面版为每条会话单独建一个 git worktree（`~/.codex/worktrees/<哈希>/<仓库>`），而工作台按会话的完整工作目录分组，路径不同就成了另一组；本机 link_anything 这样的 worktree 已有十余个，以后每条 Codex 会话各占一组。详情弹窗里「项目路径」一栏显示的也是 worktree 路径。

## 准则（用户，2026-12-30）

1. worktree 的会话，在文件夹分组上隶属于原始项目路径。
2. 相同路径下的会话会被放在一组，即使它们来自不同的 harness，如 codex 和 dsh。（分组从不看来源，这是现状；本次写成明确的验收项。）

不在任何仓库里的会话（如 `Documents\默认位置` 下的「摩尔线程显卡部署成本估算」）**不**并入任何项目——「不要乱统一」。

## 现状（2026-12-30 查到的事实）

- 分组键 = `row.root`（规范化、Windows 不分大小写）；组名 = 末级目录，同名时附最短可区分父路径（`link/static/desktop_observer.js` 的 `project_key`/`project_labels`）。
- `row.root` 来自原生记录：Codex 取线程索引的 cwd，DSH 取记录头 cwd（`link/desktop_observer.py` 的 `_candidate`）。
- worktree 根目录的 `.git` 是文本文件：`gitdir: C:/Users/kang/Documents/project/link_anything/.git/worktrees/link_anything15`。
- 监控索引 `desktop_monitor.sqlite3` 的 `sessions` 表只存 `root`，没有项目字段；快照与详情由 `_public` 原样带出行的全部字段。
- 详情弹窗「项目路径」= `row.root`；组按钮 tooltip = `root`；右侧顶栏项目名 = 组名。

## 方案比较（已与用户确认，2026-12-30）

- **A（选定）读会话目录下的 `.git` 文件。** 仅当它是文件且内容为单行 `gitdir: …/.git/worktrees/<名>` 时，去掉末尾三段得到主仓库路径。纯文件读取，不起子进程，与监控器「只读文件、不运行模型、不装钩子」的定位一致。
- B（否）`git rev-parse --git-common-dir`：什么布局都能算对，但要为每条会话起 git 进程、依赖 git 在 PATH 里，慢且违背只读监控的设计。
- C（否）按目录名归组：不相干的同名仓库会被合并，正是用户反对的「乱统一」。

## 设计

### 识别规则（服务端，`link/desktop_observer.py` 新增 `project_path(root)`）

| 会话目录下有什么 | 归到 |
|---|---|
| `.git` 是**文件**，`gitdir` 指向 `…/.git/worktrees/<名>` | 主仓库路径（去掉末尾三段） |
| `.git` 是**目录**（普通检出、clone） | 目录自身 |
| 没有 `.git`（如 `Documents\默认位置`） | 目录自身 |
| `.git` 文件指向 `…/.git/modules/…`（子模块）或其他内容 | 目录自身 |
| `.git` 读不到，或内容不是单行 `gitdir:` | 目录自身 |
| 会话开在仓库的某个子目录里 | 不向上找，仍按该目录（现状） |

- `gitdir` 为相对路径时相对会话目录解析；结果经 `native_path` 规范化成与 `root` 同样的绝对路径写法。只读文件前 4 KB。
- 任何异常一律回退为目录自身，不报错、不猜测。

### 存储与接口（`link/desktop_monitor.py`）

- `discover()` 产出的候选带 `project`（= `project_path(root)`）。
- `sessions` 表加列 `project TEXT`；`add()` 随 `root` 一起写入。
- 启动迁移：缺列则加列，并对已有行按 `root` 现算一次回填（worktree 已删则回填为 `root`）。在现有 `BEGIN IMMEDIATE` 事务内完成，可回滚。
- 项目路径在导入时定下并持久化：之后 worktree 被删也不影响归组；快照轮询不读文件。
- `_public` 原样带出 `project`，快照与详情接口都多一个字段。

### 工作台（`link/static/desktop_observer.js`、`link/static/workspace.html`）

- 分组键改为 `row.project || row.root`（旧数据无 `project` 时回退 `root`）；组名与同名消歧逻辑不变。
- 组按钮 tooltip、右侧顶栏项目名：显示项目路径 / 项目组名。
- 详情弹窗：「项目路径」改显示 `project`；新增「会话目录」一行显示 `root`，仅当与项目路径不同时出现（普通检出两者相同，不显示）。
- 搜索匹配加入 `project`：搜「project\link_anything」能搜到各 worktree 的会话。
- 导入弹窗候选行：本次不改。
- 一组内 Codex 与 DSH 会话各带自己的来源图标——准则 2 的可见形式。

### 不改

原生读取、标题、编号、自定义名称、归档跟随、解除监控、Markdown 渲染、只读边界、搜索以外的交互。

## 数据形状

- 候选 / 快照 / 详情行新增 `project: str`（规范化绝对路径）。
- `sessions` 表新增 `project TEXT`（迁移后非空）。

## 边界与故障

- worktree 在导入后被删：仍归主仓库（持久化的项目路径）。
- 主仓库被移动或改名：已存的项目路径不跟随（与 `root` 不跟随一致），解除后重新导入即更新。
- `.git` 文件格式异常或不可读：回退目录自身。
- 旧索引升级：迁移回填；回填失败则整笔回滚、旧库原样可用。
- 主仓库路径由 `gitdir` 文本按词法推出：若 git 记录的拼法与主检出的 cwd 不一致（8.3 短名、junction/符号链接与目标、`\\?\UNC\` 前缀），worktree 会话会落入主检出的兄弟组——`project_key` 已吸收大小写与分隔符差异。

## 验收

- 自动测试（TDD）：
  - `project_path`：linked worktree → 主仓库；`.git` 目录 → 自身；无 `.git` → 自身；子模块 → 自身；相对 `gitdir`；垃圾内容或不可读 → 自身；只读前 4 KB。
  - 监控器：旧库迁移加列并回填；`add` 写入 `project`；快照与详情含 `project`；迁移中途失败可回滚。
  - `node --check link/static/desktop_observer.js`，`git diff --check`。
- 真机：用临时监控库导入三条会话（主检出的 DSH、worktree 的 Codex、`默认位置` 的 DSH），侧栏应为 `link_anything`（含 DSH 与 Codex 两条，各带来源图标）与 `默认位置` 两组；详情「项目路径」显示主仓库路径、「会话目录」显示 worktree 路径；搜「project\link_anything」命中前两条。不碰用户的正式清单与原生会话。

## 裁定（我的决定，可推翻）

1. 项目路径在导入时解析一次并持久化，不在轮询中重算。
2. 不向上查找父目录的 `.git`：会话开在子目录仍按子目录分组。
3. 详情里保留「会话目录」一行（仅 worktree 时显示），既指向项目路径又不丢 worktree 信息。
4. 导入弹窗候选行不显示项目路径，留作后续。
5. 实施在从 `main` 新建的分支 `project-grouping` 上进行（当前工作区原先检出的旧提交 a845b80 没有这套界面）。

## 验收记录（2026-12-30）

分支 `project-grouping`（Task 1 `6fdee0a`、Task 2 `c2318b4`、Task 3 `85f0279`）。

### 自动测试

- 命令：`$env:PYTHONUTF8='1'`，`python -m unittest tests.test_desktop_observer tests.test_desktop_monitor tests.test_ui_page tests.test_ui tests.test_workspace`
  → `Ran 36 tests in 20.040s` / `OK`，**0 skipped**（按模块：observer 15、monitor 9、ui_page 5、ui 4、workspace 3）。
- 用例数说明：实施前的基线（提交 `d2af74c`）实际是 32 个（13 + 8 + 4 + 4 + 3），不是计划里写的 28；本计划新增 4 个（`test_project_path_follows_linked_worktree_only`、`test_discover_reports_project`、`test_project_persisted_after_worktree_removal`、`test_worktree_sessions_join_project_group`），32 + 4 = 36。计划里「1 个跳过照旧」在用 base 解释器时不再出现——改用 `.venv\Scripts\python.exe` 跑 `tests.test_ui_page` 实测得到 `Ran 0 tests … OK (skipped=1)`（整类被 skip，5 个页面用例一个都没跑，约 11 秒），原因见下一条。
- `node --check link/static/desktop_observer.js`、`git diff --check`：均无输出，退出码 0。
- 页面测试（无头 Chrome）须用 base 解释器 `C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe` 并设 `PYTHONPATH=<仓库根>\.venv\Lib\site-packages`：`.venv\Scripts\python.exe` 是 venvlauncher，会把子进程放进 job object，无头 Chrome 的沙箱在其中崩溃，`UiChromeCase.setUpClass` 整类 skip（表现为 `OK (skipped=1)`）。

### 真机核验（临时监控库，只读真实 `~/.codex`、`~/.dsh`）

数据根用 `tempfile.mkdtemp()`，未碰正式索引 `C:\Users\kang\.link_anything\data\desktop_observer\desktop_monitor.sqlite3`。`discover()` 共 88 个候选，三条命中：

| 来源 | 会话目录 `root` | 项目路径 `project` |
|---|---|---|
| DSH（运行中） | `C:\Users\kang\Documents\project\link_anything` | `C:\Users\kang\Documents\project\link_anything` |
| Codex（已归档） | `C:\Users\kang\.codex\worktrees\1f33\link_anything` | `C:\Users\kang\Documents\project\link_anything` |
| DSH | `C:\Users\kang\Documents\默认位置` | `C:\Users\kang\Documents\默认位置` |

- 侧栏恰两组：`link_anything`（2 条——DSH「导入会话分组展示与搜索优化 · 执行中」与 Codex「你再总结一个orca有的东西… · 已归档」，各带来源图标）与 `默认位置`（1 条——DSH「使用 dsh 连接远程 SSH」）。
- 点开 Codex 会话的详情：「项目路径」= `C:\Users\kang\Documents\project\link_anything`；「会话目录」= `C:\Users\kang\.codex\worktrees\1f33\link_anything`。
- 截图：`C:\Users\kang\AppData\Local\Temp\la-grouping.png`（1177×780）。
- 搜「project\link_anything」命中前两条一项由自动化页面用例 `test_worktree_sessions_join_project_group`（`alpha`→2、`1f33`→1）覆盖，本次未在真机上单独核验。

### 操作者步骤

从本分支重启托盘（`start.cmd`）后，正式清单里的「在 dsh 中连接阿里云服务…」与「你再总结一个orca有的东西…」应同在 `link_anything` 组（旧库由启动迁移回填 `project`）。
