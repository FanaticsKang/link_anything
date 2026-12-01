# link_anything 可视化界面（第二期：部门折叠、图标、改名与 router 启停）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 满足《2026-11-30-link-anything-ui-2-design.md》第 8 节验收 1–11：通讯录的部门标题栏变成“logo + 部门名”、可折叠、可改名（默认名是机器名 ZHUANZ），顶栏的 router 状态变成按钮，不在线时点一下把 router 拉起来、在线时点一下停掉。

**Architecture:** 新增 `link/ops.py` 放界面替操作者做的写操作（部门名的读写与校验、拉起 router、写停止标记），不碰 http；`link/ui.py` 的快照从“按 harness 分组”改成“按部门（某台机器上的一个 harness）分组”，http 服务多一个 logo 路径和三个带令牌的 POST。`router.serve()` 只多“认停止标记”一件事。页面改通讯录标题栏和顶栏。

**Tech Stack:** Python 3.12.9 纯标准库（`http.server`、`subprocess`、`threading`、`platform`；unittest）。页面是手写的单个 HTML 文件，无框架、无构建、无 node。

**Spec:** `docs/superpowers/specs/2026-11-30-link-anything-ui-2-design.md`（已批准，2026-11-30）；它是《2026-11-29-link-anything-ui-design.md》的增补，两者都要读。背景约束见 `docs/superpowers/specs/2026-11-28-link-anything-design.md` 第 3、7 节。执行者必须同时读 spec 与本计划。

**项目根：** `C:\Users\kang\.zcode\worktrees\8929\link_anything`（下文相对路径都基于它）。
主检出 `C:\Users\kang\Documents\project\link_anything` 是活代码——所有会话的钩子按绝对路径调用它的 `link/cli.py`。**不得在主检出里改任何文件、跑任何会写文件的命令，也不得读写它的 `data/`。** 测试和冒烟一律用临时目录。

**分支：** 执行开始时先在当前 worktree 里执行 `git switch -c ui-2`（现在是不带分支的 HEAD，指向 main 的 `6a4e716`）。

## Global Constraints

- 纯 Python 标准库，不引入第三方包；解释器绝对路径 `C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe`（下文写作 `<PY>`）。语法保持 Python 3.10 可用：不用 3.11 以后才有的语法与标准库模块。
- 页面不引用 CDN、没有构建步骤、不用 node；断网可用。
- 新代码不写死绝对路径：`cli.py`、`logos/`、页面的位置都由模块自己的位置推出。
- **不再只读，但只写这三处**：`data/departments.json`（改名时）、`data/router.stop`（停止 router 时）、`data/log/router-stderr.log`（拉起的 router 自己写的，外加拉起时 `ops` 以追加方式打开它）。其余照旧：不改名、不删除别的文件；绝不调用 `poll_inbox`、`poll_spool`、`claim`、`claim_wake`、`reclaim_processing`。
- router 的裁决、投递、唤醒巡检一行不变；`serve()` 只多“认停止标记”。
- **防线**：只监听 `127.0.0.1`；令牌只存在服务进程内存里；`Host` 头不是 `127.0.0.1:<端口>` 或 `localhost:<端口>` 的 403；`Authorization` 头不是恰好一行 `Bearer <令牌>` 的 403；路径只有 GET `/`、`/api/state`、`/logo/<harness>.png` 与 POST `/api/department/name`、`/api/router/start`、`/api/router/stop`，其余 404；PUT、DELETE、PATCH、HEAD 一律 405；**不实现 `OPTIONS`**（标准库回 501）；不返回任何 CORS 头；响应带 `Cache-Control: no-store`；页面响应带 CSP（原有各项加 `img-src 'self'`）。**拿不准一律拒绝。**
- **验过令牌之后、发出任何回应之前，把声明的请求体读完**（最多 64 KiB）。实测不读完就关连接，客户端有 3% 到 10% 的概率收不到回应。
- 生产代码拉起 router 时继承本进程的环境变量，**不去掉 `ZCODE_SESSION_ID`**。
- 常数：`NAME_MAX = 40`、`MAX_BODY = 4096`、`DRAIN_MAX = 65536`、`START_WAIT = 8.0`、`STOP_WAIT = 8.0`、`WAIT_STEP = 0.1`；轮询间隔 `POLL_MS = 2000` 不变；心跳每秒一次、5 秒内算在线；router 每轮 0.3 秒。
- 页面：动态文本一律用 `textContent` 或 DOM 创建，不用 `innerHTML`、`outerHTML`、`insertAdjacentHTML`、`document.write`、`eval`；**整个页面只有一处 `fetch(`**；中文用全角标点；列举项分行、左对齐。
- 测试框架用 unittest，不用 pytest。全量回归：`<PY> -m unittest discover -s tests`（执行前 155 个全绿，约 22 秒）。
- **测试和冒烟里真拉起 router 时，必须在去掉了 `ZCODE_SESSION_ID` 的环境里跑**；不得调用 `link.ui.run`、`link.cli` 的 `ui` 子命令或 `webbrowser.open`（它们会打开用户的默认浏览器）——夹具服务只经 `ui.make_server` 起。
- 中文与 UTF-8 全链路不得乱码。

## 预检结论（接口与格式，写任务前已在真实环境里对撞）

- **名字进文件名**：部门名不进文件名（它是 `departments.json` 里的内层键），harness 与 machine 是任意字符串都安全。logo 路径里只有 harness 进路径，且限定 `\A[A-Za-z0-9_-]{1,64}\Z`；名字里有别的字符的 harness 永远没有 logo。
- **`Content-Length` 的解析**：`int()` 接受 `'5_0'` 与全角数字，`str.isdigit()` 也接受全角数字——只能用 `\A[0-9]+\Z` 判（`$` 会放过尾随换行）。
- **Windows 上不能用 `os.kill(pid, 0)` 探活**——那是终止进程。测试里用 `OpenProcess(SYNCHRONIZE)` 加 `WaitForSingleObject(h, 0)`（已实测：对自己为真、对不存在的 pid 为假）。
- **子进程的环境**：实测带着 `ZCODE_SESSION_ID` 时 `cli.py serve` 退出 2（“操作者命令，请在自己的终端执行。”）；去掉后拉起，0.23 秒写出第一份心跳。stderr 接到以 `'ab'` 打开的文件可行。
- **验收时限与机制常数**：启动 = 解释器起来（实测 0.23 秒）加一次请求，验收“3 秒以内”可达。停止 = router 最多 0.3 秒后看到标记并退出，它的心跳在最后一次写入 5 秒后变旧（最后一次写入最晚在退出前 1 秒），最坏约 6.3 秒，小于 `STOP_WAIT` 的 8 秒；验收“8 秒以内”与它对得上。
- **不读请求体就关连接**：实测客户端收不到回应的概率——请求体 5000 字节 30 次里 1 次，20000 字节 30 次里 3 次，头和体一次发出时也有。所以读的时机不能靠碰运气，必须显式读完。
- **`locked(<数据根>)`** 会在 `data/` 下留一个 `.lock` 文件（与 `agents/.lock` 等一致）；没有代码枚举 `data/*`，不受影响。
- **图标的缩图**：系统自带的 PowerShell `System.Drawing` 把 1024×1024 缩到 64×64，实测 2377 字节，小尺寸下清楚。
- **现有测试会被碰到的断言**：`tests/test_ui.py` 里 `['harnesses']` 19 处、`test_only_two_get_paths_exist` 的第一条；`tests/test_router.py` 的 `test_serve_sweeps_after_routing_every_round`（`Store` 是 `mock.Mock()`）。`test_cli.py` 没有断言 `ui` 的帮助文字，`test_e2e.py` 不经过 `serve()`。

## 纪律条目落点（spec 里每条纪律在哪个测试里被钉住）

| spec 条目 | 落点 |
|---|---|
| 5.1 改名不挪动部门的位置 | Task 3 `test_rename_department_through_http`（改成一个按显示名会排到前面的名字，顺序不变） |
| 5.3 文件损坏时拒绝写；写时持目录锁、读—改—写 | Task 3 `test_corrupt_file_refuses_to_write`、`test_lock_timeout_propagates` |
| 5.3 名字的长度、控制字符、孤立代理项；只作用于去空白后的值 | Task 3 `test_forty_chars_ok_forty_one_rejected_and_default_kept`、`test_invalid_names_are_rejected` |
| 5.3 恢复默认名时删空的层、文件留成 `{}`；内容没变不写 | Task 3 `test_save_and_restore_default`、`test_restore_when_never_renamed_writes_nothing` |
| 5.3 部门名可以重复；名字只用于显示 | Task 3 `test_save_and_restore_default`（不查重）；`link agents` 的输出不变由全量回归里既有的 `test_graph_output` 旁证 |
| 5.4 在线时不再拉起；启动一次只拉一个 | Task 5 `test_start_when_alive_does_not_spawn`、`test_router_start_refuses_second_start_and_bodies` |
| 5.4 残留的停止标记在开局清掉；看到标记就退出并删掉 | Task 1 `test_serve_clears_stale_stop_flag_on_start`、`test_serve_exits_when_stop_requested`；Task 5 `test_start_wait_and_stop_a_real_router` |
| 5.4 `LINK_DATA` 传绝对路径；stderr 进日志文件 | Task 5 `test_spawn_command_env_and_stderr_log` |
| 5.4 router 不依赖界面进程 | Task 5 `test_router_outlives_the_process_that_started_it` |
| 5.5 Host、令牌、路径、方法、无 CORS、无 `OPTIONS` | Task 3 `test_rename_requires_token_and_host`、`test_post_routes_and_methods`；Task 5 `test_router_posts_require_token` |
| 5.5 请求体读完再回应；415 / 413 / 400 | Task 3 `test_rename_rejects_bad_requests`、`test_rename_without_content_length_is_rejected`、`test_oversized_body_is_drained_so_the_reply_arrives` |
| 5.5 logo 路径白名单；`img-src 'self'` | Task 4 `test_logo_route`、`test_page_served_locally_only_with_headers` |
| 5.6 logo 是入库的小图；运行时不读安装目录 | Task 4 `test_zcode_logo_is_a_small_64px_png`；评审时 grep `AppData` |
| 5.7 不写死绝对路径；3.10 语法 | Task 5 `test_spawn_command_env_and_stderr_log`（路径由模块位置推出）；评审时 grep `C:/Users` 与 3.11+ 语法 |
| §6 只写三处；不调收取类函数 | Task 2 `test_snapshot_changes_nothing_on_disk`（快照前后逐字节比较）；Task 3 `test_rename_rejects_bad_requests`（被拒时什么都没写）；评审时 grep `link/ops.py` 与 `link/ui.py` 里的 `write_json`、`unlink`、`open(` |
| §6 坏数据不拖垮页面 | Task 2 `test_corrupt_departments_file_shows_default_names`；Task 3 `test_corrupt_file_refuses_to_write` |
| 5.2 内容一律当纯文本；只有一处 `fetch(` | Task 6 `test_page_keeps_data_as_text`（改名后的 `test_page_never_renders_data_as_html`）、`test_page_posts_through_the_one_request_function` + 冒烟第 10 项 |

## Review Focus

1. **写接口自己出错时的失败方向**（写文件到一半、锁超时、`departments.json` 损坏）→ 一律拒绝：名字不变、不留半截文件、不冲掉别的部门 → Task 3 `test_corrupt_file_refuses_to_write`、`test_lock_timeout_propagates`。
2. **请求体没读完就回应**（太大、类型不对、没带长度）→ 客户端必须收到状态码，而不是连接被中止 → Task 3 `test_oversized_body_is_drained_so_the_reply_arrives`（连续 30 次）。
3. **停止标记没人消费**（router 在看到之前崩了；操作者手工建了标记忘了删）→ 下一次启动不被它误杀 → Task 1 `test_serve_clears_stale_stop_flag_on_start`、Task 5 `test_start_wait_and_stop_a_real_router`。
4. **在 zcode 会话里跑的实现者**（环境里有 `ZCODE_SESSION_ID`）→ 拉起的 router 被拒、8 秒后“启动失败” → Task 5 `TestRealRouter.setUp` 明确去掉它；生产代码不去（`test_spawn_command_env_and_stderr_log` 断言环境是继承来的）。
5. **改名时轮询到达**（值守状态翻转、有 agent 上线）→ 输入框、文字、焦点都还在；回车提交后失焦不会把刚保存的名字闪回 → Task 6 冒烟第 5、9 项。

---

### Task 1: router 认停止标记

**Files:**
- Modify: `link/store.py:253-262`（“路由器心跳”一节：加常量与两个方法）
- Modify: `link/router.py:183-203`（`serve`）、`link/router.py:1-6`（模块 docstring 补一句“认停止标记”）
- Test: `tests/test_store.py`、`tests/test_router.py`

**Interfaces:**
- Consumes: 无（第一个任务）。
- Produces（Task 5 依赖）:
  - `store.STOP_FILE = 'router.stop'`
  - `Store.stop_requested() -> bool`：`<数据根>/router.stop` 存在为真。
  - `Store.clear_stop() -> None`：删掉它；不存在时静默；别的 `OSError` 原样抛出。
  - `router.serve()`：构造 `Store` 之后、`reclaim_processing()` 之前调一次 `store.clear_stop()`；`while True` 的每一轮第一句是 `if store.stop_requested(): store.clear_stop(); break`，放在内层 `try` 之外（退出不是错误，不进日志）。

- [ ] **Step 0: 建分支，提交文档**

```bash
git switch -c ui-2
git add docs/superpowers/specs/2026-11-30-link-anything-ui-2-design.md docs/superpowers/plans/2026-11-30-link-anything-ui-2.md
git commit -m "docs(ui): 第二期设计文档与实施计划"
```

- [ ] **Step 1: 写失败测试**

`tests/test_store.py`：把导入改成 `from link.ported import locked, write_json` 与 `from link.store import MAX_BODY, STOP_FILE, Store`；在 `test_router_alive_heartbeat` 之后加：

```python
    def test_stop_flag_roundtrip(self):
        self.assertFalse(self.store.stop_requested())
        write_json(self.store.root / STOP_FILE, {})
        self.assertTrue(self.store.stop_requested())
        self.store.clear_stop()
        self.assertFalse(self.store.stop_requested())
        self.store.clear_stop()                       # 没有标记时再清一次不出错
```

`tests/test_router.py`：把导入改成 `from link.ported import write_json` 与 `from link.store import STOP_FILE, Store`。`test_serve_sweeps_after_routing_every_round` 里的 `mock.Mock()` 改成配好的 Mock，否则它对 `stop_requested()` 返回的 Mock 是真值，循环第一轮就退出：

```python
        store = mock.Mock()
        store.stop_requested.return_value = False
        with mock.patch.object(router, 'Store', return_value=store), \
```

在同一节末尾加两条：

```python
    def test_serve_clears_stale_stop_flag_on_start(self):
        # 上一次没被消费的停止标记：新进程开局就清掉，不会一启动就退出
        self.store.write_heartbeat()
        write_json(self.store.root / STOP_FILE, {})
        with mock.patch.object(router, 'Store', return_value=self.store), \
                mock.patch.object(router, 'run_once'), \
                mock.patch.object(router, 'maybe_sweep'), \
                mock.patch.object(router.time, 'sleep', side_effect=KeyboardInterrupt):
            router.serve()
        self.assertEqual(router.run_once.call_count, 1)     # 路由了一轮：标记没让它退出
        self.assertFalse(self.store.stop_requested())

    def test_serve_exits_when_stop_requested(self):
        store = mock.Mock()
        store.stop_requested.side_effect = [False, False, True]
        rounds = []
        with mock.patch.object(router, 'Store', return_value=store), \
                mock.patch.object(router, 'run_once', side_effect=lambda s: rounds.append(1)), \
                mock.patch.object(router, 'maybe_sweep'), \
                mock.patch.object(router.time, 'sleep'):
            router.serve()
        self.assertEqual(len(rounds), 2)                   # 第三轮开头看到标记，不再路由
        self.assertEqual(store.clear_stop.call_count, 2)   # 开局一次，退出前一次
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_store tests.test_router -v`
Expected: `test_stop_flag_roundtrip`、`test_serve_clears_stale_stop_flag_on_start`、`test_serve_exits_when_stop_requested` FAIL（`AttributeError`：`stop_requested` 不存在）；其余 PASS。

- [ ] **Step 3: 实现**

`store.py` 的“路由器心跳”一节加 `STOP_FILE` 与两个方法（只吞 `FileNotFoundError`）。`router.py` 的 `serve()` 按 Interfaces 一节改；模块 docstring 补一句。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_store tests.test_router -v` → 全部 PASS；再 `<PY> -m unittest discover -s tests` → 全绿（此时 158 个）。

- [ ] **Step 5: Commit**

```bash
git add link/store.py link/router.py tests/test_store.py tests/test_router.py
git commit -m "feat(router): serve 认停止标记——开局清残留，每轮看到就退出"
```

---

### Task 2: 快照按部门分组，带显示名

**Files:**
- Create: `link/ops.py`（本任务只写：模块 docstring、常量、`this_machine`、`department_of`、`load_departments`、`display_name`、`_parse_names`）
- Modify: `link/ui.py:7-12`（docstring 里的快照字段）、`:36-39`（常量）、`:157-175`（`_doorkeeper`）、`:206-239`（`snapshot` 的分组）
- Test: `tests/test_ops.py`（新建）、`tests/test_ui.py`（`_SnapshotTest`）

**Interfaces:**
- Consumes: `Store.root`；`ported.read_text_retry`；Task 1 无关。
- Produces（Task 3、4、6 依赖）:

```python
ops.DEFAULT_HARNESS = 'zcode'
ops.LOCAL_MACHINE = 'local'
ops.NAMES_FILE = 'departments.json'
ops.this_machine() -> str          # 环境变量 COMPUTERNAME；没有就用 platform.node()；再没有就用 'local'
ops.department_of(rec: dict) -> tuple[str, str]      # (harness, machine)
ops.load_departments(store, errors: list | None = None) -> dict
    # {harness: {machine: 名字}}。文件不存在：{}。读不出、不是 JSON、不是对象、内层不是对象、名字不是字符串：
    # 返回 {}，errors 不是 None 时追加 'departments.json'
ops.display_name(names: dict, harness: str, machine: str) -> tuple[str, bool]     # (显示名, 是否改过名)
```

  推导规则（spec 5.1）：`harness` 字段缺失、为空或不是字符串 → `'zcode'`；`machine` 字段缺失、为空、不是字符串或等于 `'local'` → `this_machine()`。

  `ui.snapshot(store, ts=None) -> dict`：顶层 `harnesses` 改名 `departments`，按 `(harness, machine)` 排序，每块是 `{'harness', 'machine', 'name', 'renamed', 'doorkeeper', 'agents'}`（`logo` 由 Task 4 加）。agent 的字段不变（`harness` 仍是推导后的值）。值守记录只算 `(DEFAULT_HARNESS, this_machine())` 这个部门的。`ui.DEFAULT_HARNESS` 删除，改用 `ops.DEFAULT_HARNESS`。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_ops.py`（文件头说明：“ops.py 测试：部门的推导、部门名的读写与校验、router 的启动与停止”）：

```python
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link import ops
from link.ported import write_json
from link.store import Store


class TestDepartment(unittest.TestCase):

    def test_this_machine_prefers_computername(self):
        with mock.patch.dict(os.environ, {'COMPUTERNAME': 'BOX1'}):
            self.assertEqual(ops.this_machine(), 'BOX1')
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch('link.ops.platform.node', return_value='node1'):
                self.assertEqual(ops.this_machine(), 'node1')
            with mock.patch('link.ops.platform.node', return_value=''):
                self.assertEqual(ops.this_machine(), 'local')

    def test_department_of_derives_harness_and_machine(self):
        cases = [({}, ('zcode', 'ZHUANZ')),                                        # 两个字段都没有
                 ({'harness': 'chatgpt', 'machine': 'local'}, ('chatgpt', 'ZHUANZ')),
                 ({'harness': '', 'machine': 7}, ('zcode', 'ZHUANZ')),             # 空串、非字符串按没有
                 ({'harness': 'zcode', 'machine': '171docker'}, ('zcode', '171docker'))]
        with mock.patch('link.ops.this_machine', return_value='ZHUANZ'):
            for rec, key in cases:
                with self.subTest(rec=rec):
                    self.assertEqual(ops.department_of(rec), key)

    def test_display_name(self):
        names = {'zcode': {'ZHUANZ': '研发部'}}
        self.assertEqual(ops.display_name(names, 'zcode', 'ZHUANZ'), ('研发部', True))
        self.assertEqual(ops.display_name(names, 'zcode', 'BOX2'), ('BOX2', False))
        self.assertEqual(ops.display_name({}, 'chatgpt', 'BOX3'), ('BOX3', False))


class _NamesFileTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def _path(self):
        return self.store.root / 'departments.json'


class TestLoadDepartments(_NamesFileTest):

    def test_missing_file_means_no_renames(self):
        errors = []
        self.assertEqual(ops.load_departments(self.store, errors), {})
        self.assertEqual(errors, [])

    def test_well_formed_file_is_returned(self):
        write_json(self._path(), {'zcode': {'ZHUANZ': '研发部', 'other': 'X'}})
        self.assertEqual(ops.load_departments(self.store),
                         {'zcode': {'ZHUANZ': '研发部', 'other': 'X'}})

    def test_bad_file_is_reported_and_treated_as_empty(self):
        for text in ('不是 JSON', '[]', '{"zcode": ["ZHUANZ"]}', '{"zcode": {"ZHUANZ": 5}}', ''):
            with self.subTest(text=text):
                self._path().write_text(text, encoding='utf-8')
                errors = []
                self.assertEqual(ops.load_departments(self.store, errors), {})
                self.assertEqual(errors, ['departments.json'])

    def test_unreadable_file_is_reported_not_fatal(self):
        self._path().write_text('{}', encoding='utf-8')
        errors = []
        with mock.patch('link.ops.read_text_retry', side_effect=PermissionError):
            self.assertEqual(ops.load_departments(self.store, errors), {})
        self.assertEqual(errors, ['departments.json'])
```

`tests/test_ui.py` 的 `_SnapshotTest`：导入加 `from link import ops`；`setUp` 末尾加

```python
        patcher = mock.patch('link.ops.this_machine', return_value='ZHUANZ')   # 快照里的机器名不随机器变
        patcher.start()
        self.addCleanup(patcher.stop)
```

把文件里所有 `['harnesses']` 改成 `['departments']`（19 处，机械替换）。`test_harness_field_wins_and_groups_cross_harnesses` 的两条断言改成：

```python
        self.assertEqual([(d['harness'], d['machine'], [a['name'] for a in d['agents']])
                          for d in snap['departments']],
                         [('chatgpt', 'ZHUANZ', ['C']), ('zcode', 'ZHUANZ', ['A'])])
        self.assertEqual([d['doorkeeper']['registered'] for d in snap['departments']], [False, True])
```

`test_snapshot_changes_nothing_on_disk` 里 `before = self._tree()` 之前加一行（读名字不持目录锁、不建 `.lock`）：

```python
        write_json(Path(self._tmp.name) / 'departments.json', {'zcode': {'ZHUANZ': '研发部'}})
```

末尾加三条：

```python
    def test_departments_are_harness_on_a_machine(self):
        self.store.register('B', 'sid-B', '171docker', '')            # zcode 在另一台机器上
        rec = self.store.agent('C')
        rec['harness'] = 'chatgpt'
        write_json(self.store.agents_dir / 'C.json', rec)
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['harness'], d['machine'], d['name'], d['renamed'], [a['name'] for a in d['agents']])
                          for d in snap['departments']],
                         [('chatgpt', 'ZHUANZ', 'ZHUANZ', False, ['C']),
                          ('zcode', '171docker', '171docker', False, ['B']),
                          ('zcode', 'ZHUANZ', 'ZHUANZ', False, ['A'])])
        self.store.set_doorkeeper('sess_dk')                          # 值守记录只算 zcode@这台机器 的
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([d['doorkeeper']['registered'] for d in snap['departments']], [False, False, True])

    def test_department_names_come_from_departments_json(self):
        write_json(Path(self._tmp.name) / 'departments.json', {'zcode': {'ZHUANZ': '研发部'}})
        d = ui.snapshot(self.store, ts=1000.0)['departments'][0]
        self.assertEqual((d['harness'], d['machine'], d['name'], d['renamed']),
                         ('zcode', 'ZHUANZ', '研发部', True))

    def test_corrupt_departments_file_shows_default_names(self):
        (Path(self._tmp.name) / 'departments.json').write_text('坏了', encoding='utf-8')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['name'], d['renamed']) for d in snap['departments']], [('ZHUANZ', False)])
        self.assertEqual(snap['errors'], ['departments.json'])
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_ops tests.test_ui -v`
Expected: `tests.test_ops` 整个报错（没有 `link.ops`）；`test_ui` 里 `AttributeError: module 'link.ui' has no attribute ...` 之类，`test_departments_are_harness_on_a_machine` 等三条 FAIL。

- [ ] **Step 3: 实现 `ops.py` 的本任务部分，改 `ui.snapshot`**

`_parse_names(text) -> dict`：`json.loads` 之后验形状（对象；每个值是对象；内层的每个值是字符串），不合形状抛 `ValueError`——Task 3 的严格读法要靠它区分“损坏”。`load_departments` 只捕 `FileNotFoundError`（返回 `{}`）与别的 `OSError`、`ValueError`（报错并返回 `{}`）。

`ui.snapshot`：先 `names = ops.load_departments(store, errors)`，再按 `ops.department_of(rec)` 分组；`_doorkeeper` 的签名改成 `(store, key, ts, errors)`，`key` 不等于 `(ops.DEFAULT_HARNESS, ops.this_machine())` 时直接返回“未登记”。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_ops tests.test_ui -v` → 全部 PASS；再 `<PY> -m unittest discover -s tests` → 全绿（此时 168 个）。

- [ ] **Step 5: Commit**

```bash
git add link/ops.py link/ui.py tests/test_ops.py tests/test_ui.py
git commit -m "feat(ui): 快照按部门（某台机器上的一个 harness）分组，带显示名"
```

---

### Task 3: 部门改名——`departments.json` 与带令牌的 POST 接口

**Files:**
- Modify: `link/ops.py`（异常类、`NAME_MAX`、`save_department_name`、`_read_strict`）
- Modify: `link/ui.py:256-326`（`_Handler`：`do_POST`、请求体、改名路由、JSON 回应；`do_PUT` 等别名拆开）、`:13-18` 与 `:256-258`（docstring）
- Test: `tests/test_ops.py`、`tests/test_ui.py`（`_ServerTest`）

**Interfaces:**
- Consumes: Task 2 的 `ops.department_of`、`ops.load_departments`、`ops.NAMES_FILE`；`ui._agent_records(store, errors)`；`ported.locked`、`write_json`。
- Produces（Task 5、6 依赖）:

```python
ops.NAME_MAX = 40
ops.Invalid(Exception)      # 接口回 400
ops.NotFound(Exception)     # 接口回 404
ops.Corrupt(Exception)      # 接口回 500：departments.json 已存在但读不出或形状不对
ops.save_department_name(store, harness, machine, name, known: Iterable[tuple[str, str]]) -> dict
    # 返回 {'name': <显示名>, 'renamed': <是否改过名>}。校验的顺序：
    #   1. harness、machine 不都是字符串，或 (harness, machine) 不在 known 里 → NotFound
    #   2. name 不是字符串 → Invalid
    #   3. clean = name.strip()；len(clean) > 40 → Invalid；clean 里有码点 < 0x20 或 == 0x7f 的字符 → Invalid；
    #      clean.encode('utf-8') 抛 UnicodeEncodeError（孤立的代理项）→ Invalid
    #   4. 持 locked(store.root)：严格读现有文件（Task 2 的 _parse_names；坏 → Corrupt）；
    #      clean 非空就写入，为空就删掉这一项（内层空了删内层）；内容没变不写；write_json 原子写
    # 其它 OSError 原样抛出（锁超时、磁盘）
```

```python
ui.MAX_BODY = 4096
ui.DRAIN_MAX = 65536
ui.POST_ROUTES = ('/api/department/name',)        # Task 5 再加两个
```

  `_Handler` 的新成员（签名固定，页面与 Task 5 依赖它们的行为）：

```python
def do_POST(self)                 # Host 不对 403；路径不在 POST_ROUTES 404；令牌不对 403；然后 self.close_connection = True，按路径分派
def _reject(self)                 # PUT、DELETE、PATCH、HEAD 走它：Host 不对 403，否则 405
do_PUT = do_DELETE = do_PATCH = do_HEAD = _reject
def _auth_ok(self) -> bool        # Authorization 恰好一行且等于 'Bearer <令牌>'（从 _state 里抽出来共用）
def _read_body(self) -> tuple[bytes | None, int | None, str | None]
    # 返回 (正文, 声明的长度, 问题)。没有问题时读完声明的字节（最多 DRAIN_MAX）。
    #   Content-Length 缺失：(b'', None, None)，不读——改名路由据此回 400，start 与 stop 放行
    #   Content-Length 恰好一行且匹配 \A[0-9]+\Z：(正文, n, None)；n > MAX_BODY 时读满 min(n, DRAIN_MAX)
    #     丢掉，给 (None, n, 'too_large')
    #   Content-Length 重复、不是 \A[0-9]+\Z、或带了 Transfer-Encoding：(None, None, 'length')，不读
def _json(self, status: int, obj: dict) -> None    # application/json; charset=utf-8，走 _reply
def _rename(self) -> None
```

  改名路由的回应（spec 5.3 的表）：

| 情况 | 回应 |
|---|---|
| `_read_body` 的问题是 `'length'`，或声明的长度是 None（没带 `Content-Length`） | 400 `{"error": "请求体不合法"}` |
| 问题是 `'too_large'` | 413 `{"error": "请求体太大"}` |
| `Content-Type` 去掉参数、转小写后不是 `application/json` | 415 `{"error": "只接受 JSON"}` |
| 正文不是 UTF-8、不是 JSON、不是对象 | 400 `{"error": "请求体不是 JSON 对象"}` |
| `ops.NotFound` | 404 `{"error": "没有这个部门"}` |
| `ops.Invalid` | 400 `{"error": "名字不合法"}` |
| `ops.Corrupt` | 500 `{"error": "保存失败，稍后重试"}`，并经 `server.report_state_error` 往终端留一行 |
| 其它 `OSError` | 同上一行 |
| 成功 | 200 `{"ok": true, "name": …, "renamed": …}` |

  现有部门用 `_agent_records(server.store, [])` 现算：`known = {ops.department_of(rec) for _f, rec in …}`。

- [ ] **Step 1: 写失败测试**

`tests/test_ops.py` 导入不变。末尾加：

```python
class TestSaveDepartmentName(_NamesFileTest):

    def setUp(self):
        super().setUp()
        self.known = [('zcode', 'ZHUANZ'), ('zcode', 'BOX2')]

    def test_save_and_restore_default(self):
        self.assertEqual(ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '  研发部  ', self.known),
                         {'name': '研发部', 'renamed': True})
        self.assertEqual(json.loads(self._path().read_text(encoding='utf-8')),
                         {'zcode': {'ZHUANZ': '研发部'}})
        ops.save_department_name(self.store, 'zcode', 'BOX2', '测试机', self.known)      # 部门名可以重复，不查重
        self.assertEqual(json.loads(self._path().read_text(encoding='utf-8')),
                         {'zcode': {'ZHUANZ': '研发部', 'BOX2': '测试机'}})
        self.assertEqual(ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '  ', self.known),
                         {'name': 'ZHUANZ', 'renamed': False})           # 清空 = 恢复默认名，只删这一项
        self.assertEqual(json.loads(self._path().read_text(encoding='utf-8')),
                         {'zcode': {'BOX2': '测试机'}})
        ops.save_department_name(self.store, 'zcode', 'BOX2', '', self.known)   # 最后一个也恢复：留成空对象
        self.assertEqual(json.loads(self._path().read_text(encoding='utf-8')), {})

    def test_restore_when_never_renamed_writes_nothing(self):
        self.assertEqual(ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '', self.known),
                         {'name': 'ZHUANZ', 'renamed': False})
        self.assertFalse(self._path().exists())

    def test_forty_chars_ok_forty_one_rejected_and_default_kept(self):
        ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '甲' * 40, self.known)
        self.assertEqual(ops.load_departments(self.store), {'zcode': {'ZHUANZ': '甲' * 40}})
        with self.assertRaises(ops.Invalid):
            ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '甲' * 41, self.known)
        self.assertEqual(ops.load_departments(self.store), {'zcode': {'ZHUANZ': '甲' * 40}})   # 被拒时不落盘

    def test_invalid_names_are_rejected(self):
        for bad in ('a\nb', 'a\tb', 'a\x00', 'a\x7f', 'a\ud800b', 5, None, ['x']):
            with self.subTest(bad=bad), self.assertRaises(ops.Invalid):
                ops.save_department_name(self.store, 'zcode', 'ZHUANZ', bad, self.known)
        self.assertFalse(self._path().exists())
        # 首尾的换行与制表符算空白，会被去掉，不算控制字符
        self.assertEqual(
            ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '\n研发\t', self.known)['name'], '研发')

    def test_unknown_department_or_bad_keys_are_not_found(self):
        for h, m in (('zcode', 'NOWHERE'), ('nope', 'ZHUANZ'), (None, 'ZHUANZ'), ('zcode', 7)):
            with self.subTest(h=h, m=m), self.assertRaises(ops.NotFound):
                ops.save_department_name(self.store, h, m, 'x', self.known)
        self.assertFalse(self._path().exists())

    def test_corrupt_file_refuses_to_write(self):
        self._path().write_text('{"zcode": {"ZHUANZ": "研发"', encoding='utf-8')      # 截断的 JSON
        with self.assertRaises(ops.Corrupt):
            ops.save_department_name(self.store, 'zcode', 'BOX2', '测试机', self.known)
        self.assertEqual(self._path().read_text(encoding='utf-8'), '{"zcode": {"ZHUANZ": "研发"')   # 原样
        self.assertEqual(list(self.store.root.glob('*.tmp')), [])                        # 不留半截文件

    def test_lock_timeout_propagates(self):
        with mock.patch('link.ops.locked', side_effect=OSError('锁超时')), self.assertRaises(OSError):
            ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '研发部', self.known)
        self.assertFalse(self._path().exists())
```

`tests/test_ui.py` 的 `_ServerTest`：导入加 `from link import ops`。`test_only_two_get_paths_exist` 改名 `test_only_listed_get_paths_exist`，第一条断言改成 `self._post('/api/state', b'', auth)[0] == 404`（POST 只认 `POST_ROUTES`）。加三个辅助方法与五条测试：

```python
    def _post(self, path, data=b'', headers=None):
        req = urllib.request.Request(self.base + path, data=data, headers=headers or {}, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def _post_json(self, path, headers):
        status, _h, body = self._post(path, b'', headers)
        return status, json.loads(body.decode('utf-8'))

    def _json_headers(self):
        return {'Authorization': 'Bearer tok123', 'Content-Type': 'application/json'}
```

```python
    def test_rename_department_through_http(self):
        body = {'harness': 'zcode', 'machine': ops.this_machine(), 'name': '研发部'}
        status, headers, raw = self._post('/api/department/name', json.dumps(body).encode('utf-8'),
                                          self._json_headers())
        self.assertEqual((status, json.loads(raw.decode('utf-8'))),
                         (200, {'ok': True, 'name': '研发部', 'renamed': True}))
        self.assertTrue(headers['Content-Type'].startswith('application/json'))
        self.assertNotIn('Access-Control-Allow-Origin', headers)
        dept = ui.snapshot(self.server.store)['departments'][0]
        self.assertEqual((dept['name'], dept['renamed']), ('研发部', True))
        # 改名不挪动部门的位置：部门按 (harness, machine) 排序，不按显示名
        self.store.register('Zed', 'sid-Zed', 'BOX2', '')
        body['name'] = 'AAA'                      # 按显示名排，它会跑到 BOX2 的前面
        self.assertEqual(self._rename(body)[0], 200)
        self.assertEqual([d['machine'] for d in ui.snapshot(self.server.store)['departments']],
                         ['BOX2', ops.this_machine()])

    def test_rename_requires_token_and_host(self):
        raw = json.dumps({'harness': 'zcode', 'machine': 'x', 'name': 'y'}).encode('utf-8')
        self.assertEqual(self._post('/api/department/name', raw)[0], 403)
        self.assertEqual(self._post('/api/department/name', raw,
                                    {'Authorization': 'Bearer wrong'})[0], 403)
        self.assertEqual(self._post('/api/department/name', raw,
                                    {**self._json_headers(), 'Host': 'evil.example'})[0], 403)
        self.assertFalse((self.server.store.root / 'departments.json').exists())

    def test_rename_rejects_bad_requests(self):
        ok = {'harness': 'zcode', 'machine': ops.this_machine()}
        self.assertEqual(self._rename({**ok, 'machine': 'NOWHERE', 'name': 'x'})[0], 404)
        self.assertEqual(self._rename({**ok, 'name': 'x' * 41})[0], 400)
        self.assertEqual(self._rename({**ok, 'name': 'a\nb'})[0], 400)
        self.assertEqual(self._rename({**ok, 'name': 5})[0], 400)
        self.assertEqual(self._post('/api/department/name',
                                    json.dumps({**ok, 'name': 'a\ud800b'}).encode('utf-8'),
                                    self._json_headers())[0], 400)             # 孤立的代理项
        self.assertEqual(self._rename(['不是', '对象'])[0], 400)
        raw = json.dumps({**ok, 'name': 'x'}).encode('utf-8')
        self.assertEqual(self._post('/api/department/name', raw,
                                    {'Authorization': 'Bearer tok123',
                                     'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self._post('/api/department/name', b'{', self._json_headers())[0], 400)
        self.assertEqual(self._post('/api/department/name', '"字符串"'.encode('utf-8'),
                                    self._json_headers())[0], 400)
        self.assertEqual(self._post('/api/department/name', b'\xff\xfe', self._json_headers())[0], 400)
        self.assertFalse((self.server.store.root / 'departments.json').exists())   # 全被拒：什么都没写

    def _rename(self, body):
        return self._post('/api/department/name', json.dumps(body).encode('utf-8'), self._json_headers())

    def test_rename_without_content_length_is_rejected(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.putrequest('POST', '/api/department/name')
            conn.putheader('Authorization', 'Bearer tok123')
            conn.putheader('Content-Type', 'application/json')
            conn.putheader('Transfer-Encoding', 'chunked')
            conn.endheaders(message_body=b'10\r\n{"harness": "z"}\r\n0\r\n\r\n')   # 头和体一次发出
            res = conn.getresponse()
            res.read()
            self.assertEqual(res.status, 400)
        finally:
            conn.close()
        self.assertFalse((self.server.store.root / 'departments.json').exists())

    def test_oversized_body_is_drained_so_the_reply_arrives(self):
        # 不读完请求体就关连接，客户端有一定概率收不到回应：连发 30 次都必须拿到 413
        raw = b'{"name": "' + b'x' * 5000 + b'"}'
        for _ in range(30):
            self.assertEqual(self._post('/api/department/name', raw, self._json_headers())[0], 413)

    def test_post_routes_and_methods(self):
        auth = {'Authorization': 'Bearer tok123'}
        self.assertEqual(self._post('/api/state', b'', auth)[0], 404)             # POST 只认列出的路径
        self.assertEqual(self._post('/', b'', auth)[0], 404)
        self.assertEqual(self._post('/api/nope', b'', auth)[0], 404)
        self.assertEqual(self._get('/api/department/name', auth, method='PUT')[0], 405)
        self.assertEqual(self._get('/api/department/name', auth)[0], 404)          # GET 不认 POST 路径
        status, headers, _b = self._get('/api/department/name', auth, method='OPTIONS')
        self.assertEqual(status, 501)                                             # 不实现 OPTIONS
        self.assertNotIn('Access-Control-Allow-Origin', headers)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_ops tests.test_ui -v`
Expected: `TestSaveDepartmentName` 7 条 FAIL（`AttributeError`）；`test_rename_department_through_http` 等 FAIL（现在是 405）；`test_oversized_body_is_drained_so_the_reply_arrives` FAIL（405 不是 413）。

- [ ] **Step 3: 实现**

`ops.py`：按 Interfaces 写 `_read_strict(store)`（文件不存在 `{}`；`_parse_names` 抛 `ValueError` 时转成 `Corrupt`）与 `save_department_name`。“内容没变不写”：先深拷贝一份现有的，改完后相等就不写。

`ui.py`：`do_POST` 从 `do_PUT` 等别名里拆出来；`_state` 里的令牌校验抽成 `_auth_ok`；`Content-Length` 用 `\A[0-9]+\Z` 判；模块 docstring 与 `_Handler` 的 docstring 按 Task 8 的清单一起改（本任务只改与 POST、请求体有关的句子）。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_ops tests.test_ui -v` → 全部 PASS；再 `<PY> -m unittest discover -s tests` → 全绿（此时 181 个）。

- [ ] **Step 5: Commit**

```bash
git add link/ops.py link/ui.py tests/test_ops.py tests/test_ui.py
git commit -m "feat(ui): 部门改名——departments.json 与带令牌的 POST 接口"
```

---

### Task 4: 部门图标

**Files:**
- Create: `link/static/logos/zcode.png`
- Modify: `link/ui.py`（`LOGO_DIR`、`LOGO_PATH_RE`、`logo_url`、`do_GET` 的 logo 分支、`CSP`、`snapshot` 的 `logo` 字段、docstring）
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: Task 2 的部门块。
- Produces（Task 6 依赖）:

```python
ui.LOGO_DIR = Path(__file__).resolve().parent / 'static' / 'logos'
ui.LOGO_PATH_RE = re.compile(r'\A/logo/([A-Za-z0-9_-]{1,64})\.png\Z')
ui.logo_url(harness: object) -> str | None      # harness 是匹配 \A[A-Za-z0-9_-]{1,64}\Z 的字符串且 LOGO_DIR/<harness>.png 是文件：'/logo/<harness>.png'；否则 None
```

  `GET /logo/<harness>.png`：匹配 `LOGO_PATH_RE` 且文件存在 → 200 `image/png`、`Cache-Control: no-store`；否则 404。不需要令牌（不含任何数据）。快照每个部门多一个字段 `logo`。

- [ ] **Step 1: 生成图标（一次性，脚本不进仓库）**

源文件是本机 ZCode 安装目录里的 `resources/icon_windows.png`（满幅的那张）。在仓库外的临时目录写一个 `.ps1`：

```powershell
Add-Type -AssemblyName System.Drawing
$src = [System.Drawing.Image]::FromFile('<ZCode 安装目录>\resources\icon_windows.png')
$bmp = New-Object System.Drawing.Bitmap 64, 64
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
$g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
$g.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighQuality
$g.DrawImage($src, 0, 0, 64, 64)
$bmp.Save('<项目根>\link\static\logos\zcode.png', [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose(); $src.Dispose()
```

`<ZCode 安装目录>` 是 `C:\Users\kang\AppData\Local\Programs\ZCode`（只在这一个一次性脚本里出现，不进任何入库的文件）。执行 `powershell -NoProfile -ExecutionPolicy Bypass -File <脚本>`，然后删掉脚本。

- [ ] **Step 2: 写失败测试**

`tests/test_ui.py` 导入加 `import struct`。`_SnapshotTest` 加一条，`_ServerTest` 加两条，文件末尾加一个类：

```python
    def test_department_logo_in_snapshot(self):
        rec = self.store.agent('C')
        rec['harness'] = 'a b'                                     # 名字里有别的字符：永远没有 logo
        write_json(self.store.agents_dir / 'C.json', rec)
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['harness'], d['logo']) for d in snap['departments']],
                         [('a b', None), ('zcode', '/logo/zcode.png')])
```

```python
    def test_logo_route(self):
        status, headers, body = self._get('/logo/zcode.png')
        self.assertEqual((status, headers['Content-Type'], headers['Cache-Control']),
                         (200, 'image/png', 'no-store'))
        self.assertEqual(body, (ui.LOGO_DIR / 'zcode.png').read_bytes())
        for bad in ('/logo/nope.png', '/logo/zcode.txt', '/logo/zcode.png/x', '/logo/..%2Fcli',
                    '/logo/..%2F..%2Fcli.py.png', '/logo/' + 'a' * 65 + '.png', '/logo/a%20b.png',
                    '/logo/', '/logo/.png'):
            self.assertEqual(self._get(bad)[0], 404, msg=bad)
```

`test_page_served_locally_only_with_headers` 末尾加 `self.assertIn("img-src 'self'", headers['Content-Security-Policy'])`。在 `if __name__ == '__main__'` 之前加一个类：

```python
class TestLogoAsset(unittest.TestCase):

    def test_zcode_logo_is_a_small_64px_png(self):
        data = (ui.LOGO_DIR / 'zcode.png').read_bytes()
        self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual(struct.unpack('>II', data[16:24]), (64, 64))
        self.assertLess(len(data), 16384)
```

- [ ] **Step 3: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_ui -v`
Expected: `test_department_logo_in_snapshot`、`test_logo_route`、`test_zcode_logo_is_a_small_64px_png`（Step 1 做了就 PASS，它是资产的存在性检查）、`test_page_served_locally_only_with_headers` 里新加的断言 FAIL。

- [ ] **Step 4: 实现**

`ui.py`：三个名字、`do_GET` 的一个分支、`CSP` 加 `img-src 'self'`、`snapshot` 里每个部门加 `'logo': logo_url(h)`。路径匹配用 `do_GET` 里已经去掉 `#`、`?` 的 `path`，不做百分号解码。

- [ ] **Step 5: 跑测试确认通过，Commit**

Run: `<PY> -m unittest tests.test_ui -v` → 全部 PASS；再 `<PY> -m unittest discover -s tests` → 全绿（此时 184 个）。

```bash
git add link/static/logos/zcode.png link/ui.py tests/test_ui.py
git commit -m "feat(ui): 部门图标——logos 目录、/logo/<harness>.png、通用图标"
```

---

### Task 5: 从界面启动与停止 router

**Files:**
- Modify: `link/ops.py`（`spawn_router`、`start_router`、`stop_router`、三个常数）
- Modify: `link/ui.py`（`POST_ROUTES`、`_router_start`、`_router_stop`、`UiServer.start_lock`、docstring）
- Test: `tests/test_ops.py`、`tests/test_ui.py`（`_ServerTest`）

**Interfaces:**
- Consumes: Task 1 的 `Store.stop_requested` / `clear_stop` / `STOP_FILE`；`Store.router_alive()`、`Store.log_dir`、`Store.root`；Task 3 的 `_auth_ok`、`_read_body`、`_json`、`_reject`。
- Produces（Task 7 依赖）:

```python
ops.START_WAIT = 8.0
ops.STOP_WAIT = 8.0
ops.WAIT_STEP = 0.1
ops.STDERR_LOG = 'log/router-stderr.log'
ops.spawn_router(store) -> subprocess.Popen
    # 命令 [sys.executable, str(<link>/cli.py), 'serve']（cli.py 的位置由 ops.py 自己的位置推出）
    # cwd = 项目根；env = dict(os.environ) 加 LINK_DATA=<数据根的绝对路径>（环境原样继承，不去任何变量）
    # stdin、stdout → DEVNULL；stderr → <数据根>/log/router-stderr.log（'ab'，打不开就用 DEVNULL）
    # Windows：creationflags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP；其它平台：start_new_session = True
ops.start_router(store, wait=START_WAIT, step=WAIT_STEP) -> str
    # 'already_running'：一进来 router_alive() 就为真，不拉起
    # 否则 spawn_router（OSError 原样抛出），然后每 step 秒看一次 router_alive()，最多 wait 秒：
    # 等到 → 'started'；没等到 → 'no_heartbeat'
ops.stop_router(store, wait=STOP_WAIT, step=WAIT_STEP) -> str
    # router_alive() 为假 → 'not_running'，不写标记
    # 否则 write_json(<数据根>/STOP_FILE, {})，然后每 step 秒看一次，最多 wait 秒：
    # 变旧 → 'stopped'；仍是新的 → 'still_running'
```

```python
ui.POST_ROUTES = ('/api/department/name', '/api/router/start', '/api/router/stop')
UiServer.start_lock: threading.Lock       # 构造时建
```

  两个新路由（都不接收请求体）：

| 情况 | 回应 |
|---|---|
| `_read_body` 的问题不是 None（长度非法、带了 `Transfer-Encoding`、声明得太大），或读到的正文不是空的 | 400 `{"error": "不接收请求体"}`。没带 `Content-Length`、或长度是 0，都放行 |
| `/api/router/start`：`start_lock` 被占着 | 409 `{"error": "starting"}`，不调 `ops.start_router` |
| `ops.start_router` 抛 `OSError` | 500 `{"error": "spawn_failed"}`，终端留一行 |
| `/api/router/start`：`'started'`、`'already_running'` | 200 `{"outcome": …}` |
| `/api/router/start`：`'no_heartbeat'` | 500 `{"error": "no_heartbeat"}`，终端留一行 |
| `/api/router/stop`：`'stopped'`、`'not_running'` | 200 `{"outcome": …}` |
| `/api/router/stop`：`'still_running'` | 500 `{"error": "still_running"}` |
| `ops.stop_router` 抛 `OSError` | 500 `{"error": "stop_failed"}`，终端留一行 |

  `start_lock` 在 `try/finally` 里释放，`ops.start_router` 抛错也不会留着不放。

- [ ] **Step 1: 写失败测试**

`tests/test_ops.py` 导入改成：

```python
import contextlib
import ctypes
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from link import ops
from link.ported import read_json, write_json
from link.store import STOP_FILE, Store
```

文件开头（类定义之前）加两个模块级的辅助函数：

```python
def _pid_alive(pid):
    """进程还在不在。Windows 上不能用 os.kill(pid, 0)——那是终止进程。"""
    if os.name == 'nt':
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k.OpenProcess(0x00100000, False, pid)          # SYNCHRONIZE
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) == 0x102    # WAIT_TIMEOUT：还没结束
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _kill(pid):
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True)
    else:
        os.kill(pid, signal.SIGKILL)
    for _ in range(50):
        if not _pid_alive(pid):
            return
        time.sleep(0.1)
```

末尾加：

```python
class TestRouterControl(_NamesFileTest):

    def setUp(self):
        super().setUp()
        patcher = mock.patch('link.ops.time.sleep')       # 等待循环不真睡
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_start_when_alive_does_not_spawn(self):
        with mock.patch.object(self.store, 'router_alive', return_value=True), \
                mock.patch('link.ops.spawn_router') as spawn:
            self.assertEqual(ops.start_router(self.store), 'already_running')
        spawn.assert_not_called()

    def test_start_spawns_once_and_waits_for_heartbeat(self):
        with mock.patch.object(self.store, 'router_alive', side_effect=[False, False, False, True]), \
                mock.patch('link.ops.spawn_router') as spawn:
            self.assertEqual(ops.start_router(self.store), 'started')
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(self.store.router_alive.call_count, 4)     # 等了两轮心跳
        self.assertEqual(ops.time.sleep.call_count, 2)

    def test_start_gives_up_without_heartbeat(self):
        with mock.patch.object(self.store, 'router_alive', return_value=False), \
                mock.patch('link.ops.spawn_router'):
            self.assertEqual(ops.start_router(self.store, wait=0.0), 'no_heartbeat')

    def test_spawn_failure_propagates(self):
        with mock.patch.object(self.store, 'router_alive', return_value=False), \
                mock.patch('link.ops.spawn_router', side_effect=OSError('起不来')), \
                self.assertRaises(OSError):
            ops.start_router(self.store)

    def test_stop_when_not_alive_writes_nothing(self):
        with mock.patch.object(self.store, 'router_alive', return_value=False):
            self.assertEqual(ops.stop_router(self.store), 'stopped' if False else 'not_running')
        self.assertFalse(self.store.stop_requested())

    def test_stop_writes_flag_and_waits_for_stale_heartbeat(self):
        with mock.patch.object(self.store, 'router_alive', side_effect=[True, True, False]):
            self.assertEqual(ops.stop_router(self.store), 'stopped')
        self.assertTrue(self.store.stop_requested())
        self.assertEqual(ops.time.sleep.call_count, 1)

    def test_stop_reports_still_running(self):
        with mock.patch.object(self.store, 'router_alive', return_value=True):
            self.assertEqual(ops.stop_router(self.store, wait=0.0), 'still_running')
        self.assertTrue(self.store.stop_requested())            # 标记已经写了，留给 router 下一轮

    def test_spawn_command_env_and_stderr_log(self):
        here = Path(__file__).resolve().parent.parent
        with mock.patch('link.ops.subprocess.Popen') as popen:
            ops.spawn_router(self.store)
        args, kwargs = popen.call_args
        self.assertEqual(args[0], [sys.executable, str(here / 'link' / 'cli.py'), 'serve'])
        self.assertEqual(kwargs['cwd'], str(here))
        self.assertEqual(kwargs['env']['LINK_DATA'], str(self.store.root.resolve()))
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(kwargs['stdout'], subprocess.DEVNULL)
        self.assertEqual(Path(kwargs['stderr'].name), self.store.log_dir / 'router-stderr.log')
        self.assertTrue(kwargs['stderr'].closed)                 # 父进程这边传完就关
        if os.name == 'nt':
            self.assertEqual(kwargs['creationflags'],
                             subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            self.assertTrue(kwargs['start_new_session'])
        # 数据根是相对路径时，交给子进程的仍要是绝对路径
        with contextlib.chdir(self._tmp.name):
            with mock.patch('link.ops.subprocess.Popen') as popen:
                ops.spawn_router(Store('rel-data'))
            self.assertEqual(popen.call_args.kwargs['env']['LINK_DATA'],
                             str(Path('rel-data').resolve()))
            self.assertTrue(os.path.isabs(popen.call_args.kwargs['env']['LINK_DATA']))
```

```python
class TestRealRouter(unittest.TestCase):
    """真拉起一个 router（cli.py serve，数据根是临时目录）。停止要等心跳变旧，每条约 7 秒。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        # 子进程继承本进程的环境：会话变量会让 serve 被操作者防线拒绝
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._kill_leftover)

    def _heartbeat(self):
        for _ in range(50):                      # router 每秒重写一次这个文件：读不到就稍后再读
            rec = read_json(self.store.root / 'router.heartbeat')
            if rec:
                return rec
            time.sleep(0.02)
        self.fail('router 没有写出心跳')

    def _kill_leftover(self):
        # 断言失败时也不能把 router 留在机器上
        if self.store.router_alive() and self._heartbeat():
            _kill(self._heartbeat()['pid'])

    def test_start_wait_and_stop_a_real_router(self):
        (self.store.root / STOP_FILE).write_text('', encoding='utf-8')      # 残留的停止标记
        t0 = time.monotonic()
        self.assertEqual(ops.start_router(self.store), 'started')
        self.assertLess(time.monotonic() - t0, 3.0)                         # 验收 4：实测约 0.3 秒
        self.assertFalse((self.store.root / STOP_FILE).exists())            # 开局清掉了残留标记
        self.assertTrue((self.store.log_dir / 'router-stderr.log').exists())
        pid = self._heartbeat()['pid']
        self.assertTrue(_pid_alive(pid))
        self.assertEqual(ops.start_router(self.store), 'already_running')   # 在线时不再拉起
        self.assertEqual(self._heartbeat()['pid'], pid)
        time.sleep(1.2)                                                      # 残留标记没让它退出
        self.assertTrue(self.store.router_alive())
        t1 = time.monotonic()
        self.assertEqual(ops.stop_router(self.store), 'stopped')
        self.assertLess(time.monotonic() - t1, 8.0)                         # 验收 5：最坏约 6.3 秒
        self.assertFalse((self.store.root / STOP_FILE).exists())            # router 退出前删掉了标记
        self.assertFalse(_pid_alive(pid))
        self.assertEqual(ops.stop_router(self.store), 'not_running')

    def test_router_outlives_the_process_that_started_it(self):
        # 验收 10：把启动它的进程强杀掉（不是让它正常退出），router 仍在
        code = ('import sys, time; from link import ops; from link.store import Store; '
                'print(ops.start_router(Store(sys.argv[1])), flush=True); time.sleep(60)')
        starter = subprocess.Popen([sys.executable, '-c', code, str(self._tmp.name)],
                                   cwd=str(Path(__file__).resolve().parent.parent), stdout=subprocess.PIPE)
        self.addCleanup(starter.kill)
        try:
            self.assertEqual(starter.stdout.readline().decode().strip(), 'started')
            starter.kill()
            starter.wait(timeout=10)
        finally:
            starter.stdout.close()
        pid = self._heartbeat()['pid']
        ts = self._heartbeat()['ts']
        time.sleep(1.3)
        self.assertGreater(self._heartbeat()['ts'], ts)       # 还在写心跳
        self.assertTrue(_pid_alive(pid))
```

`tests/test_ui.py` 的 `_ServerTest` 末尾加四条（另有一个辅助方法）：

```python
    def test_router_start_and_stop_routes(self):
        auth = {'Authorization': 'Bearer tok123'}
        with mock.patch('link.ops.start_router', return_value='started') as start:
            self.assertEqual(self._post_json('/api/router/start', auth), (200, {'outcome': 'started'}))
        start.assert_called_once_with(self.server.store)
        with mock.patch('link.ops.stop_router', return_value='stopped') as stop:
            self.assertEqual(self._post_json('/api/router/stop', auth), (200, {'outcome': 'stopped'}))
        stop.assert_called_once_with(self.server.store)

    def test_router_start_outcomes_and_errors(self):
        auth = {'Authorization': 'Bearer tok123'}
        for outcome, expected in (('already_running', (200, {'outcome': 'already_running'})),
                                  ('no_heartbeat', (500, {'error': 'no_heartbeat'}))):
            with self.subTest(outcome=outcome), mock.patch('link.ops.start_router', return_value=outcome), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self._post_json('/api/router/start', auth), expected)
        with mock.patch('link.ops.start_router', side_effect=OSError('起不来')), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self._post_json('/api/router/start', auth), (500, {'error': 'spawn_failed'}))
        self.assertIn('起不来', err.getvalue())

    def test_router_stop_outcomes_and_errors(self):
        auth = {'Authorization': 'Bearer tok123'}
        for outcome, expected in (('stopped', (200, {'outcome': 'stopped'})),
                                  ('not_running', (200, {'outcome': 'not_running'})),
                                  ('still_running', (500, {'error': 'still_running'}))):
            with self.subTest(outcome=outcome), mock.patch('link.ops.stop_router', return_value=outcome):
                self.assertEqual(self._post_json('/api/router/stop', auth), expected)
        with mock.patch('link.ops.stop_router', side_effect=OSError('写不了标记')), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self._post_json('/api/router/stop', auth), (500, {'error': 'stop_failed'}))
        self.assertIn('写不了标记', err.getvalue())

    def _raw_post(self, path, headers=(('Authorization', 'Bearer tok123'),), body=None):
        """绕开 urllib 发一个 POST：可以不带 Content-Length。返回 (状态码, 正文)。"""
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.putrequest('POST', path, skip_host=True, skip_accept_encoding=True)
            conn.putheader('Host', '127.0.0.1:%d' % self.port)
            for name, value in headers:
                conn.putheader(name, value)
            conn.endheaders(message_body=body)
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def test_router_start_refuses_second_start_and_bodies(self):
        auth = {'Authorization': 'Bearer tok123'}
        self.assertTrue(self.server.start_lock.acquire(blocking=False))
        try:
            with mock.patch('link.ops.start_router') as start:
                self.assertEqual(self._post_json('/api/router/start', auth), (409, {'error': 'starting'}))
            start.assert_not_called()
        finally:
            self.server.start_lock.release()
        chunked = (('Authorization', 'Bearer tok123'), ('Transfer-Encoding', 'chunked'))
        for path in ('/api/router/start', '/api/router/stop'):
            with self.subTest(path=path):
                self.assertEqual(self._post(path, b'{}', self._json_headers())[0], 400)   # 带了请求体
                self.assertEqual(self._raw_post(path, chunked, b'0\r\n\r\n')[0], 400)     # 没有长度
        with mock.patch('link.ops.start_router', return_value='started') as start:
            status, body = self._raw_post('/api/router/start')
            self.assertEqual((status, json.loads(body)), (200, {'outcome': 'started'}))
        start.assert_called_once_with(self.server.store)          # 不带 Content-Length 照常放行
        self.assertEqual(self._raw_post('/api/router/start', headers=())[0], 403)   # 没有令牌
        self.assertEqual(self._post('/api/router/stop')[0], 403)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_ops tests.test_ui -v`
Expected: `TestRouterControl`、`TestRealRouter` 全部 FAIL 或 ERROR（`AttributeError`：`start_router` 不存在）；`test_router_start_and_stop_routes` 等 FAIL（404）。

- [ ] **Step 3: 实现**

`ops.py` 按 Interfaces 写。`ui.py`：`POST_ROUTES` 加两项，`UiServer.__init__` 建 `start_lock`，加 `_router_start`、`_router_stop`。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_ops tests.test_ui -v` → 全部 PASS（`TestRealRouter` 两条合计约 9 秒）；再 `<PY> -m unittest discover -s tests` → 全绿（此时 198 个）。

跑完后确认机器上没有留下测试拉起的 router（只数从这个 worktree 拉起的；操作者自己的 router 跑在主检出里，不在这个计数里）：

```bash
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { \$_.CommandLine -like '*worktrees*cli.py*serve*' } | Measure-Object | Select-Object -ExpandProperty Count"
```

Expected: `0`。

- [ ] **Step 5: Commit**

```bash
git add link/ops.py link/ui.py tests/test_ops.py tests/test_ui.py
git commit -m "feat(ui): 从界面启动与停止 router"
```

---

### Task 6: 页面——部门标题栏（折叠、图标、改名）

**Files:**
- Modify: `link/static/index.html`（样式；脚本里的请求函数、状态、通讯录一节）
- Test: `tests/test_ui.py`（`TestPage`）

**Interfaces:**
- Consumes: Task 2 的 `state.departments[*]`（`harness`、`machine`、`name`、`renamed`、`agents`、`doorkeeper`），Task 3 的 `POST /api/department/name` 与它的回应，Task 4 的 `logo`。
- Produces（Task 7 依赖）:

```js
// 页面里唯一的 fetch 调用；轮询与三个 POST 都走它。headers 里自动带 Authorization
async function request(path, options = {}) -> Promise<Response>
// POST 一个 JSON 对象。网络错误不抛：返回 {ok: false, status: 0, data: null}
async function post(path, body) -> Promise<{ok: boolean, status: number, data: object | null}>
const COLLAPSED_KEY = 'link_collapsed'      // localStorage；值是 JSON 数组，元素是 [harness, machine]
function deptKey(d) -> string                // JSON.stringify([d.harness, d.machine])
```

  页面状态（模块级）：`collapsed`（`Set<string>`，元素是 `deptKey`）、`editingKey`（正在改名的部门的 `deptKey`，没有在改时是 `null`）。

  DOM（冒烟脚本按这些选择器取元素，名字固定）：

```
div.harness-head[data-dept=<deptKey>]
  button.dept-toggle[aria-expanded]     点它折叠/展开；里面有 span.caret（"▾" 或 "▸"）、图标、span.dept-name、失联时的 .chip.stuck
  button.dept-rename                    文字 "✎"，title="改名"；鼠标不在标题栏上时不显示
  div.harness-health                    值守那一行（折叠时整个不渲染）
图标：logo 不为空是 img.dept-logo（src=logo，alt=""，title="harness：<harness>"）；
      为空是 span.dept-logo.fallback（文字是 harness 的第一个字符，ASCII 字母转大写，title 同上）
改名：input.dept-edit[type=text] 取代 span.dept-name；出错时它后面有 span.dept-error
```

- [ ] **Step 1: 写失败测试**

`tests/test_ui.py` 的 `TestPage`：把 `test_page_never_renders_data_as_html` 改名 `test_page_keeps_data_as_text`（内容不变），加两条：

```python
    def test_page_posts_through_the_one_request_function(self):
        self.assertEqual(self.html.count('fetch('), 1)
        for needle in ('/api/department/name', "method: 'POST'"):
            self.assertIn(needle, self.html)

    def test_page_remembers_collapsed_departments_in_the_browser(self):
        self.assertIn("'link_collapsed'", self.html)
        self.assertIn('aria-expanded', self.html)
        for needle in ('dept-toggle', 'dept-rename', 'dept-edit', 'dept-logo'):
            self.assertIn(needle, self.html)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_ui -v`
Expected: 两条新测试 FAIL（`AssertionError`）。

- [ ] **Step 3: 改页面**

下面每一条都是必须做到的行为，布局细节由实现者定：

1. **请求**：`poll()` 改用 `request()`；三个 POST 用 `post()`。页面里 `fetch(` 只出现一次。
2. **标题栏**：`buildHarnessHead` 换成 `buildDepartmentHead(d)`，结构按 Interfaces。标题里只有图标和 `d.name`，没有 `harness` 名、没有 `（N）`。图标 20 像素见方。
3. **折叠**：
   - 点 `button.dept-toggle` 切换 `collapsed` 里的这个键，写回 localStorage，再 `render()`。`aria-expanded` 跟着变。
   - 折叠时这一块只渲染标题栏：agent 行不进名单，`div.harness-health` 不渲染；`doorkeeper.stale` 为真时标题栏里保留一个 `chip stuck`“失联”。
   - `loadCollapsed()` / `saveCollapsed()`：localStorage 不可用（抛异常）时退到只在内存里记，页面照常。
   - 每次取到快照后，把 `collapsed` 里已不在 `state.departments` 里的键删掉。
   - 右栏不受折叠影响；展开后 `markPicked` 照旧把选中的行标出来。
   - 折叠与展开只靠 `syncList` 增删行，不要清空容器再重建（会丢名单的滚动位置）。
4. **名单的重画判据**：标题栏这一行的 key 是 `'d:' + deptKey(d)`；sig 是 `JSON.stringify([d.name, d.renamed, d.logo, 折叠与否, d.agents.length, dk.registered, isTime(dk.last_patrol), dk.stale])`；留下的行用 `retime` 刷新“最近巡检”（同第一期）。
5. **改名**：
   - 点 `button.dept-rename`：`editingKey = deptKey(d)`，把 `span.dept-name` 换成 `input.dept-edit`（值是当前的显示名），全选，聚焦。
   - 输入框开着时轮询到了：这一行沿用上一轮的 sig（不重画），也不调它的 `refresh`。
   - 回车：先立一个“提交中”的标记（输入框随后的失焦不再触发取消），`post('/api/department/name', {harness, machine, name: 输入框的值})`。
     - `ok`：结束编辑，取一次快照。
     - `status === 400`：不结束编辑，输入框后面显示 `span.dept-error`（“名字不合法：最长 40 个字，不能有换行”之类的固定文案）。
     - 其它（404、500、网络错误）：结束编辑，右栏上方或标题栏下显示一行“没保存成功”，取一次快照。
   - Esc 或失焦（点到别处）：取消。
   - 结束编辑（保存、取消、失败都一样）时把这一行从名单里删掉再 `render()`，让它按新状态重建。
6. **右栏找 agent**：`renderAgentDetail` 改成在 `state.departments.flatMap((d) => d.agents)` 里找。
7. `updateAgo`、`showList`、`markPicked`、`syncList` 的行为不变。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_ui -v` → 全部 PASS。

- [ ] **Step 5: 浏览器冒烟（用测试数据，由执行者用自动化完成）**

1. 在**仓库外**写一个一次性脚本并后台运行。脚本第一句 `os.environ.pop('ZCODE_SESSION_ID', None)`；然后：建临时数据目录和 `Store`；注册 A、C（`machine='local'`）、`B`（`machine='171docker'`）、`X`（`harness='chatgpt'`）；`set_doorkeeper` 后把 `last_patrol` 设成很久以前（让值守“失联”）；写 `departments.json` 为 `{"zcode": {"171docker": "<img src=x onerror=window.__x=1>"}}`；起一个线程每秒 `write_heartbeat()` 一次；`ui.make_server(数据目录, token='smoketoken')` 后 `serve_forever()`；把带令牌的地址打印一行。
2. 用 browser-use 技能（control-browser）打开带令牌的地址，逐项核对，每项留一张截图到仓库外：
   1. 三个部门的标题依次是 `chatgpt`（通用图标，字母 `C`）、`zcode` 上的 `<img …>` 原样文字、`ZHUANZ`（`img.dept-logo` 的 `naturalWidth` 是 64，`title` 是 `harness：zcode`）；页面上没有“（2）”“（1）”这样的人数，也没有 `window.__x`（是 `undefined`）。
   2. 点 `ZHUANZ` 的标题栏：A、C 两行和“值守”那一行都不在了，`aria-expanded="false"`，标题栏里有“失联”；`localStorage.link_collapsed` 里有它；右栏不变。
   3. 展开，点 A（右栏是 A 的详情），再折叠：右栏还是 A；再展开：A 行带 `selected`。
   4. 刷新页面：`ZHUANZ` 仍是折叠的。
   5. 鼠标移到 `ZHUANZ` 标题栏上出现“✎”；点它，输入框的值是 `ZHUANZ`，全选。输入“研发部”回车：从回车到标题变成“研发部”，记录秒数（应在 2 秒以内）；临时目录里 `departments.json` 是 `{"zcode": {"171docker": "<img src=x onerror=window.__x=1>", "ZHUANZ": "研发部"}}`。另开一个无痕上下文、用同一个带令牌的地址打开：`ZHUANZ` 这个部门的标题是“研发部”（名字存在服务端，不在这个浏览器里）。
   6. 再改名成 41 个字回车：输入框还在、后面有 `.dept-error`、标题还是“研发部”、文件内容没变。按 Esc：输入框没了，标题还是“研发部”。
   7. 再改名成全是空格回车：标题回到 `ZHUANZ`，文件里不再有 `ZHUANZ` 这一项。
   8. 把 `departments.json` 改坏（写一句不是 JSON 的话），等两轮轮询：各部门显示机器名，页面底部有“读不出的记录：departments.json”；这时改名（输入“abc”回车）：标题不变，页面上有“没保存成功”；把文件改回去，再改名成功。
   9. 点“✎”，输入“abc”不回车；在临时数据目录上用 `Store.heartbeat('A')` 推进 A 的最近活动、`update_doorkeeper(last_patrol=now())` 改变值守状态；等 5 秒（至少两轮轮询）：输入框还在，值还是“abc”，`document.activeElement` 还是它。按 Esc。
3. 执行者没有浏览器自动化工具时，如实报告“浏览器冒烟未做”，由主会话补做；不得写成已通过。
4. 结束后停掉脚本，删除脚本与临时数据目录。

- [ ] **Step 6: Commit**

```bash
git add link/static/index.html tests/test_ui.py
git commit -m "feat(ui): 部门标题栏——折叠、图标、改名"
```

---

### Task 7: 页面——顶栏 router 按钮

**Files:**
- Modify: `link/static/index.html`（顶栏；`renderStatus` 一节）
- Test: `tests/test_ui.py`（`TestPage`）

**Interfaces:**
- Consumes: Task 5 的 `POST /api/router/start`、`/api/router/stop`；Task 6 的 `request`、`post`。
- Produces:

```js
// <span id="router"> 换成 <button id="router" type="button">，里面仍是 span.dot 与 span#router-text
let routerBusy = ''        // '' | 'starting' | 'stopping'：请求进行中；期间按钮 disabled，文案不被轮询冲掉
let routerNote = ''        // 启动或停止失败时的一句，下一次点击清掉
function renderRouter()    // 取代 renderStatus 里管 router 的那几行
async function routerClick()
```

  文案（spec 5.4）：

| 条件 | 文字 | 可点 |
|---|---|---|
| 还没取到第一份快照 | router 未知 | 否 |
| `routerBusy === 'starting'` | 正在启动 router… | 否 |
| `routerBusy === 'stopping'` | 正在停止 router… | 否 |
| `router_alive` 为真、没有失败提示 | router 在线 | 是（点了先确认） |
| `router_alive` 为假、没有失败提示 | router 不在线 · 点击启动 | 是 |
| 上次启动失败 | router 不在线 · 启动失败 | 是 |
| 上次停止失败 | router 在线 · 停止失败 | 是 |
| 启动接口回了 409（别的窗口正在启动） | router 不在线 · 另一个窗口正在启动 | 是 |

  点一下：在线 → `confirm('停止 router？')`，确认才继续；不在线 → 直接启动。请求结束后 `routerBusy = ''`，按结果设 `routerNote`，取一次快照。`routerNote` 在下一次点击时清掉；快照里的 `router_alive` 变成与提示相反的状态时也清掉（比如提示“另一个窗口正在启动”之后 router 上线了）。

- [ ] **Step 1: 写失败测试**

```python
    def test_router_status_is_a_button_that_asks_before_stopping(self):
        self.assertRegex(self.html, r'<button[^>]*id="router"')
        self.assertIn("confirm('停止 router？')", self.html)
        for needle in ('/api/router/start', '/api/router/stop', '正在启动 router', '正在停止 router', '点击启动'):
            self.assertIn(needle, self.html)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_ui -v` → 这一条 FAIL。

- [ ] **Step 3: 改页面**

按 Interfaces。`#router` 仍是 `renderStatus` 里设 class 的那个元素（`router on` / `router off`），样式补上按钮的取消默认外观、`cursor: pointer`、`disabled` 时变灰。`#failure`（连接断开 / 读取失败）保持是 `span`，不加点击处理。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_ui -v` → 全部 PASS。

- [ ] **Step 5: 浏览器冒烟（用测试数据，由执行者用自动化完成）**

另写一个仓库外的一次性脚本（同样第一句去掉 `ZCODE_SESSION_ID`，临时数据目录里只注册 A），**不起写心跳的线程**，其余同 Task 6。用 MutationObserver 或每 100 毫秒读一次 `#router-text` 来计时：

  1. 初始：红点，“router 不在线 · 点击启动”。点它：从点击到变成“router 在线”的秒数（应在 3 秒以内）；临时目录里 `router.heartbeat` 是新的。
  2. 把页面的 `window.confirm` 换成记下调用并返回 `false` 的函数，点按钮：确认框被调用了一次，router 仍在线。再换成返回 `true`，点按钮：“正在停止 router…”期间按钮是 `disabled` 的；从点击到“router 不在线”的秒数（应在 8 秒以内）；`router.stop` 不存在。
  3. 在脚本里把 `link.ops.spawn_router` 换成“先睡 3 秒再调原来的”：点按钮，3 秒内至少跨过一次轮询，文字一直是“正在启动 router…”、按钮 `disabled`；连点三下只拉起一个 router（脚本里数调用次数）。这 3 秒内在第二个标签页里点同一个按钮：它显示“router 不在线 · 另一个窗口正在启动”；router 上线后两个标签页都显示“router 在线”。停下它（再点一次按钮并确认）。
  4. 把 `spawn_router` 换成抛 `OSError('模拟失败')`：点按钮，“router 不在线 · 启动失败”；脚本所在的终端多了一行原因。换回原样，再点一次成功；停下它。
  5. 停掉脚本（关掉服务）：顶栏出现“连接断开”，它不是一个按钮（`tagName` 不是 `BUTTON`）。

- [ ] **Step 6: Commit**

```bash
git add link/static/index.html tests/test_ui.py
git commit -m "feat(ui): 顶栏 router 按钮"
```

---

### Task 8: 文档对齐、帮助文字、验收记录

**Files:**
- Modify: `link/cli.py:425-429`（`_cmd_ui` 的 docstring）、`:488`（`ui` 的 help）
- Modify: `link/ui.py:1-19`（模块 docstring）、`link/ops.py:1-` （模块 docstring）
- Modify: `2026-11-29-link-anything-ui-design.md`（开头加一行指向增补；四处说法加注）
- Modify: `2026-11-30-link-anything-ui-2-design.md`（末尾加“验收记录”一节）
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: 前面七个任务的全部产出。
- Produces: 文档与代码一致；`link ui --help` 不再写“只看”。

- [ ] **Step 1: 写失败测试**

`tests/test_cli.py` 的 `TestCliUi`：

```python
    def test_ui_help_does_not_say_read_only(self):
        rc, out, _err = self._run(['ui', '--help'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('打开可视化界面', out)
        self.assertNotIn('只看', out)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_cli -v` → 这一条 FAIL（现在的帮助文字带“（只看）”）。

- [ ] **Step 3: 改文字**

1. `link/cli.py`：`ui` 的 help 改成 `（操作者）打开可视化界面`；`_cmd_ui` 的 docstring 把“（只看）”换成“可以改部门名、启停 router”。
2. `link/ui.py` 模块 docstring：
   - “只读”那一段改成：快照只读；写操作只在三个 POST 里，经 `link.ops` 写 `departments.json`、`router.stop`，拉起的 router 自己写 `log/router-stderr.log`；仍然不调用任何收取类函数。
   - “只有两个路径”改成 Task 5 之后的实情：GET 三个、POST 三个；`do_POST` 的检查顺序；其余方法 405、`OPTIONS` 与 `TRACE` 501。
   - 快照字段那一段按 Task 2、4 之后的实情写（`departments`，每块七个字段）。
   - CSP 一句加上 `img-src 'self'`。
3. `link/ops.py` 模块 docstring：它写哪几处文件、拉起的 router 的命令与环境、等待的两个上限。
4. `2026-11-29-link-anything-ui-design.md`：
   - 开头“>”引用块里加一行：`> 第二期的增补见《2026-11-30-link-anything-ui-2-design.md》（已批准，2026-11-30）。本文里的“只看不操作”“只读”“只接受 GET”“只有两个路径”从第二期起以它为准。`
   - 四处说法各在句末加“（第二期起以增补为准）”：第 1 节“第一期的边界：**只看不操作**”那一句；第 4 节表里 `link/ui.py` 那一格的“只处理两个请求：页面本身和 `/api/state`，其余一律拒绝”；第 5.6 节的“只接受 GET；只提供两个路径”；第 6 节的“**只读**”那一条。第 9 节“第一期不做”里的“修改任何数据”后面也加“（第二期起可以改部门名、启停 router）”。
5. `link/router.py` 模块 docstring 与 `link/store.py`“路由器心跳”一节的注释已在 Task 1 写过，这里只核对。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_cli -v` → 全部 PASS；再 `<PY> -m unittest discover -s tests` → 全绿（此时 202 个），记下用例数与耗时。

- [ ] **Step 5: 在第二期文档末尾加“## 12. 验收记录”**

逐条列第 8 节验收 1–11 的结论与证据（自动化项写断言名或截图文件名）。写明实测数字：从点击到“在线”的秒数、从确认到“不在线”的秒数。留给操作者的两项写“待操作者执行”，并写清操作与以什么为证：

- 在 PowerShell 里执行 `& <PY> <主检出的 link\cli.py> ui`（合并之后），走一遍第 1 到 5 条；
- 让 router 在线时直接关掉这个 PowerShell 窗口，再执行 `& <PY> <主检出的 link\cli.py> status`——以它打印的“router：在线”为证。

- [ ] **Step 6: Commit**

```bash
git add link/cli.py link/ui.py link/ops.py docs/superpowers/specs/2026-11-29-link-anything-ui-design.md docs/superpowers/specs/2026-11-30-link-anything-ui-2-design.md tests/test_cli.py
git commit -m "docs(ui): 第二期文档对齐与验收记录"
```

---

## 收尾（整分支）

- [ ] `<PY> -m unittest discover -s tests` → 全绿，记录用例数。
- [ ] 机器上没有留下测试或冒烟拉起的 router（Task 5 Step 4 的那条命令输出 `0`）。
- [ ] `git status --short` → 只剩 `?? .zcode/`（客户端生成，不入库）。
- [ ] `git log --oneline main..ui-2` → 十四个提交（一个文档、八个任务、五个执行期裁定产生的加固 / 修复 / 文档提交；见“执行期裁定”一节）。
- [ ] 整分支终审时专门过一遍：`grep -n "C:/Users\|AppData" link/*.py link/static/index.html` 没有命中；`grep -c "fetch(" link/static/index.html` 是 1；`grep -n "write_json\|unlink\|open(" link/ops.py link/ui.py` 的每一处都能对上 Global Constraints“只写这三处”。
- [ ] 按 spec 第 8 节留给操作者的两项请操作者执行；结果补进第二期文档的“验收记录”。

## 执行期裁定（2026-11-30，Subagent-driven 执行）

执行中由主会话裁定或实现者自查发现并接受的偏离，逐条列在这里（详情在各任务报告 `.superpowers/sdd/2026-11-30-link-anything-ui-2/task-N-report.md`）：

- **Task 1**：`test_serve_clears_stale_stop_flag_on_start` 的断言缩进进 `with` 块（补丁撤掉后 `run_once` 已是真函数）、`test_serve_exits_when_stop_requested` 的 sleep 补丁加 `side_effect`（停止检查坏掉时快速失败，不挂死）；Step 2 的红是 `ImportError`（测试在模块顶层导入 `STOP_FILE`，一条用例都没跑起来），裁定为合格的红。评审停放的三条（注释改准、两条 `OSError` 透传测试、长行注释挪行）在 Task 8 补上。
- **Task 2**：`tests/test_ui.py` 第 50 行那条断言改取 `d['harness']`；`snapshot` 里读部门名的局部变量叫 `dept_names`。
- **Task 3**：**排空规则**——拒绝的请求（`do_POST` 的三道拒绝与 `_reject` 的 405/403）在回应发出之后、关连接之前，把“声明了却没读完”的请求体限时读掉（只丢不解析）：总时长不超过 `DRAIN_SECONDS = 0.5` 秒、字节不超过 `DRAIN_MAX`；没声明请求体不碰套接字；已读完不再排空；`OSError` 吞掉并恢复套接字超时。服务按 HTTP/1.0 一问一答即关（没设 `protocol_version`），排空才是保证拒绝能到达客户端的机制——Windows 上带着没读的数据关连接会发 RST，实测丢回应率 3% 到 10%（5000 字节 30 次里 1 次、20000 字节 30 次里 3 次），两条简报测试因此概率性失败。另有 5 处实现细节：`_declared()` 里 `Transfer-Encoding` 先看；超 10 位的 `Content-Length` 不交给 `int()`；解析请求体时接住 `RecursionError`；改名成功后清 `last_state_error`；`_path()` 从 `do_GET` 抽出共用。补两条测试（`test_put_with_body_is_drained_so_the_405_arrives`、`test_rename_reports_save_failure`），全量 181 → 183。
- **Task 4**：简报的测试之外补三条防线测试（没图的 harness 也没有 logo、坏 Host 打 logo 是 403、读图遇 `OSError` 回 404），全量 186 → 187。
- **Task 5**：前置加固单列一个提交（`ad86659`：排空结束时还有没读的就关连接、`do_POST` 分派补 `else`、排空硬边界测试 5 条）；`contextlib.chdir` 是 3.11 才有的，换成 `_Chdir` 辅助类（`os.chdir`）；测试里 `'stopped' if False else 'not_running'` 改成直接写 `'not_running'`；`test_router_outlives_the_process_that_started_it` 的睡眠 1.3 → 1.6 秒；`router_alive` 的补丁用 `as alive` 接住以断言调用次数；`start_router` 里用 `warnings.catch_warnings()` 定向忽略 `ResourceWarning`（Popen 一放手就回收，unittest 会告警）；**统一异常**——三条 POST 的处理函数里 `ops` 抛的任何异常都回 500 固定正文并经 `report_state_error` 留一行，不枚举类型（心跳文件坏了时 `router_alive()` 抛的不是 `OSError`），另成一个提交（`eee8cda`）并补坏心跳两条测试。
- **Task 6**：改名输入框加 IME 组合回车守卫（`isComposing` 时回车是确认候选，不提交）、`saveFailedKey` 只清本部门的失败提示——两处都是评审发现，另成一个提交（`2888505`）。
- **Task 7**：无代码修订。冒烟改用自起的无头 Chrome 经 CDP——会话里的浏览器桥接对子代理不可用（上游拒绝），夹具与做法照旧（仓库外临时目录、`make_server`、去掉 `ZCODE_SESSION_ID`）。
- **测试数**：计划预期走到 202，实际（含本任务）**217**——各任务的裁定与加固各带测试。
- **提交数**：计划预期 9 个，实际 **14 个**（`git log --oneline main..ui-2`）——裁定产生的加固 / 修复各成一个提交（`ad86659`、`eee8cda`、`072c039`、`2888505`、Task 8 的透传测试各一）。
- 收束：计划的步骤、接口、文案、测试意图全部保留；偏离都在上列裁定里，每条都可指到提交。
