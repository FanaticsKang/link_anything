# link_anything Harness 跨机器 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让本机的 link 能经 ssh 在另一台 Windows 电脑上新建、同步、删除一个 zcode harness（守护会话在那台电脑自己的 ZCode 里跑），并把本机的代码与数据迁到 `~/.link_anything`。

**Architecture:** 部门 ID＝守护会话登记文件名（本机 `zcode` 一个字不迁，对面 `<机器>__zcode`）。代码装在 `~/.link_anything`（`link/` 代码、`data/` 数据根、`install.json` 记 python 与 cli 路径）；数据根里有 `machine.json` 的那份就是对面。中心 router 给每台对面机器一个同步线程：一轮 ssh、一行 JSON 请求、一行 JSON 应答，状态全从「对面上次报的清单」推出来。新建／删除 harness 是界面进程里的流程线程，两头各有一段贴给 ZCode 会话的话。

**Tech Stack:** Python ≥3.10 标准库（json、subprocess、hashlib、zipfile、threading、base64）；Windows 系统 OpenSSH（`C:\Windows\System32\OpenSSH\ssh.exe`）与对面 PowerShell（`-NoProfile -EncodedCommand`）；无第三方依赖。

**Spec:** `docs/superpowers/specs/2026-12-02-link-anything-remote-harness-design.md`（已批准，2026-12-03）

## Global Constraints

- 纯标准库；写法保持 Python 3.10 可用。测试命令 `python -m pytest tests/ -q`（PATH 上是 conda 3.13.7＋pytest 9.2.0；`Python312` 那个解释器没装 pytest）。
- 基线 main@d1e4730＝648 passed＋126 subtests。没有 `data/machine.json` 时现有行为逐字不变：现有测试除本计划点名要改的以外一个不许动。
- 部门 ID：本机 `zcode`（`doorkeepers/zcode.json` 不迁）；对面 `<机器>__<harness>`。agent 记录的 `machine` 缺失或为空按本机。
- 机器名＝对面 `COMPUTERNAME` 规范化：非字母数字换成 `-`、连续的并成一个、不超过 64 字；不许是 `local`、`link`，不许含 `__`。中心自己固定记 `local`。
- 安装目录两台机器相同：`%USERPROFILE%\.link_anything`。`install.json`＝`{"python", "cli", "installed_at"}`，路径存正斜杠形式。`HOOK_PY`、`HOOK_CLI` 常量取消。
- 机器记录 `data/machines/<机器名>.json`：`phase`（界面写）与 `sync`（router 写）互不越界；每次写持 `machines/` 目录锁、整份读改写、只动归自己的字段。
- 对面只镜像自己机器的 `agents/`、`inbox/`、`spool/`、`queue/wake/`、`requests/pending/`；`edges/`、`caps/` 全镜像；`asks/` 只推提问方所在的机器。
- 协议 `{"v": 1, …}`，一轮一条请求一行、一条应答一行。请求与应答里任何一条路径校验不过，这一轮整份拒收、什么都不写。`purge` 的前缀只能落在 `archive/`、`outbox/`、`wakestate/` 之下。
- 节奏常数：`PUSH_CHECK=0.5`、`MIN_CYCLE=1.0`、`ACTIVE_INTERVAL=3.0`、`IDLE_INTERVAL=15.0`、`ACTIVE_WINDOW=120.0`、`CYCLE_TIMEOUT=20.0`、`BACKOFF=(5.0, 10.0, 20.0, 40.0, 60.0)`、`CLOCK_WARN=300.0`；对面 `router_alive()` 按 45 秒过期。
- 同步用的 ssh 一律 `BatchMode=yes`＋`StrictHostKeyChecking=yes`＋`ConnectTimeout=10`。密钥部署弹窗用 `PubkeyAuthentication=no`、`PreferredAuthentications=keyboard-interactive,password`、`NumberOfPasswordPrompts=3`、`StrictHostKeyChecking=ask`。link 不读、不传、不存密码；`~/.ssh` 里 askpass／hop 一类的密码文件不读。
- 两段话只带受控值：机器名、harness、令牌、那台机器的 python 与 cli 路径、过了 `valid_key` 的会话 ID。新建那段话的首句含「部门的守护会话。」。
- ZCode 配置 `config.json` 的写法沿用 `_patch_config`（备份 `.link-bak`、临时文件替换、回读校验、不回显内容——里面有 API 密钥）。
- 操作者命令在会话内一律拒绝（`require_operator_terminal`）；`doorkeeper-join`、`doorkeeper-leave`、`sync-probe` 是会话侧或 ssh 侧命令，不进 `operator_cmds`。
- 生产数据（主检出的 `data/`、`~/.link_anything`、`~/.ssh`、`~/.zcode/cli/config.json`）在 Task 1–14 里一个字节都不碰：测试把它们全部 patch 到临时目录，外部进程（ssh、ssh-keygen）全部 patch。真机操作只在 Task 5、Task 15 做，按 spec §5.5、§9 的步骤。
- 提交前缀 `feat(rh)`／`test(rh)`／`refactor(rh)`／`docs(rh)`；只提交不推送（推送等用户说）。
- 用户的 AGENTS.md：改到文件的 50% 以上时先备份再整写——Task 13 的 `index.html` 适用，动它之前先提醒用户他自己记的那件事（把 index.html 按功能拆成多个文件，见 spec 引用）。

## Review Focus

spec 说得出、但光看任务的测试名容易漏掉的五种输入。每条都钉在拥有那段代码的任务里：

1. **路径里带 `..`、反斜杠、绝对路径或不在允许范围的首段**—— reasonable 的人会期望这一轮整份拒收、两边一个文件都不写，而不是跳过那一条继续（Task 7 `test_serve_remote_rejects_whole_round_on_one_bad_path`）。
2. **对面时钟比中心快两分钟**——并入的 `last_seen`、`last_patrol` 应落在中心时钟的附近，不能是「未来」；差超过 300 秒要能被界面读出来（Task 8 `test_clock_offset_corrects_merged_heartbeat`）。
3. **对面已经应用了推送、应答却丢了**——下一轮重推时，对面已经读完归档的收件箱文件不能被重投，中心那份也只留一份归档（Task 8 `test_lost_response_does_not_redeliver_consumed_inbox_file`）。
4. **推过去的那一轮里对面就把文件消费了**——中心应当同一轮就把自己那份删掉，下一轮不再推（Task 8 `test_file_consumed_within_push_cycle_is_not_pushed_again`）。
5. **对面的 python 装在带空格的路径下**——远端命令行要原样带过去（Task 4 `test_quote_cmd_quotes_each_part_and_wraps_once`，Task 6 `test_sync_command`）。

---

## 文件地图

| 文件 | 职责 |
|---|---|
| `link/dept.py`（新） | 部门 ID 的拼与拆；纯函数 |
| `link/machines.py`（新） | 机器记录（`data/machines/`）、机器名规则、同步状态文件（`data/sync/`）的读写 |
| `link/remote.py`（新） | 安装目录与 `install.json`；ssh 命令行；密钥部署弹窗；探环境；对面安装与卸载 |
| `link/sync.py`（新） | 归属表、路径校验、清单与哈希、协议、对面侧应答、中心侧对账、同步线程与总管 |
| `link/flows.py`（新） | 新建／删除 harness 的流程线程、步骤视图、界面启动时续做 |
| `link/store.py` | 部门键；对面身份（`machine.json`、`hb/`、每机器项目注册表）；请求记录带机器与原地改写 |
| `link/cli.py` | 钩子路径读 `install.json`；`install`／`sync`／`sync-probe`／`doorkeeper-join`／`doorkeeper-leave`；开场白判定 |
| `link/wake.py` | 部门键；两段话模板；去掉 harness 待办段 |
| `link/ops.py` | `request_harness` 新校验；`harness_delete`／`force`／`cancel`／`retry`；`delete_agent(archive=False)` |
| `link/router.py` | `serve()` 挂同步总管 |
| `link/ui.py`、`link/static/index.html` | 快照新字段、五条 POST、⋯ 菜单、表单与对话框 |

测试命令缩写：`pytest tests/<文件>.py -q` 都指 `python -m pytest tests/<文件>.py -q`；「全量」指 `python -m pytest tests/ -q`，期望 `0 failed`。

---

### Task 1: 部门键——`dept.py` 与各调用点

**Files:**
- Create: `link/dept.py`
- Test: `tests/test_dept.py`（新）、`tests/test_store.py`
- Modify: `link/store.py:90-96`（`_request_claimable_by`）、`:408-455`（`claim_wake`）、`:473-521`（守护会话四个方法）、`:748-818`（`write_request` 盖 `machine`、`claim_requests`／`claimable_requests`）；`link/wake.py:94-173, 233-301`（`is_doorkeeper`／`claim`／`wait`／`gate`／`patrol_stale`）；`link/ops.py:254-312, 427-末`（`request_agent` 的部门参数、`delete_agent` 写的归档请求带 `machine`）；`link/ui.py:206-222`（`_doorkeeper`）；`link/cli.py:880-900`（`_cmd_doorkeeper` 的 help 文案）
- Test（更新四条现有测试）：`tests/test_store.py::test_claim_requests_filters_by_harness`、`tests/test_wake.py::test_gate_archive_only_and_harness_only_do_not_wait`、`tests/test_ops.py::test_harness_without_doorkeeper_is_invalid`、`tests/test_ui.py::test_doorkeeper_harness_with_agents_elsewhere_gets_no_empty_local_block`

**Interfaces:**
- Produces（`link/dept.py`，纯函数、不 import store——store 要 import 它，反向会成环）:
  - `LOCAL = 'local'`
  - `norm_machine(value: object) -> str`——非空字符串原样，其余 `'local'`
  - `dept_id(machine: object, harness: str) -> str`——本机给 `'zcode'`（就是 harness 名），对面给 `'<机器>__<harness>'`
  - `dept_split(dept: str) -> tuple[str, str]`——`('local' | 机器名, harness)`
  - `dept_of_record(rec: dict) -> str`——`harness` 缺失或不是非空字符串按 `'zcode'`（内联，不 import store）
- Produces（改签名，名字不变）: `Store.doorkeeper_of(dept)`、`set_harness_doorkeeper(dept, session_id)`、`update_harness_doorkeeper(dept, **fields)`、`claim_wake(dept=None)`、`claim_requests(dept)`、`claimable_requests(dept)`、`_request_claimable_by(rec, dept)`；`list_doorkeepers()` 每条多一个 `machine`（`'local'` 或机器名，从文件名拆）；`doorkeeper_by_session(sid)` 返回部门 ID；`wake.claim(store, ts=None, dept=None)`、`wake.patrol_stale(store, dept, ts=None)`；`ops.request_agent(store, dept, …)` 第 2 个参数是部门 ID。

- [ ] **Step 1: 写失败测试** `tests/test_dept.py`

```python
import unittest

from link import dept


class TestDept(unittest.TestCase):

    def test_local_keeps_legacy_file_name(self):
        self.assertEqual(dept.dept_id('local', 'zcode'), 'zcode')
        self.assertEqual(dept.dept_id('', 'zcode'), 'zcode')
        self.assertEqual(dept.dept_id(None, 'zcode'), 'zcode')

    def test_remote_joins_machine_and_harness(self):
        self.assertEqual(dept.dept_id('OFFICE-PC', 'zcode'), 'OFFICE-PC__zcode')

    def test_split_round_trips(self):
        self.assertEqual(dept.dept_split('zcode'), ('local', 'zcode'))
        self.assertEqual(dept.dept_split('OFFICE-PC__zcode'), ('OFFICE-PC', 'zcode'))

    def test_dept_of_record_defaults(self):
        self.assertEqual(dept.dept_of_record({}), 'zcode')
        self.assertEqual(dept.dept_of_record({'harness': 'wb'}), 'wb')
        self.assertEqual(dept.dept_of_record({'machine': 'OFFICE-PC', 'harness': 'zcode'}),
                         'OFFICE-PC__zcode')
```

`tests/test_store.py` 里加两条（放在现有 `test_claim_requests_filters_by_harness` 旁边的那个类里，夹具同它）：

```python
    def test_remote_doorkeeper_is_a_different_department(self):
        self.store.register('bob', 'sid-bob', 'OFFICE-PC', '', harness='zcode')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        self.assertIsNone(self.store.doorkeeper_of('zcode'))
        self.assertEqual(self.store.doorkeeper_by_session('sess-dk-remote'), 'OFFICE-PC__zcode')
        self.assertEqual([(r['harness'], r['machine']) for r in self.store.list_doorkeepers()],
                         [('zcode', 'OFFICE-PC')])
        self.store.request_wake('bob', 'sid-bob')
        self.assertEqual(self.store.claim_wake('zcode'), [])
        self.assertEqual([r['name'] for r in self.store.claim_wake('OFFICE-PC__zcode')], ['bob'])

    def test_write_request_stamps_machine_local_by_default(self):
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'zoe'})
        self.assertEqual(rec['machine'], 'local')
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'rex',
                                        'machine': 'OFFICE-PC'})
        self.assertEqual(rec['machine'], 'OFFICE-PC')
```

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_dept.py tests/test_store.py -q`
Expected: `test_dept.py` 全部 ERROR（`ModuleNotFoundError: link.dept`）；store 的两条 FAIL（`list_doorkeepers` 没有 `machine`、记录没有 `machine`）。

- [ ] **Step 3: 实现 `link/dept.py`**

四个函数各一两行；`dept_split` 按 `split('__', 1)`，没有 `__` 就是本机。

- [ ] **Step 4: 改调用点（行为对本机逐字不变）**

- `store.py`：`_request_claimable_by(rec, dept)`＝`dept.dept_of_record(rec) == dept`（这一步先保留 `kind == 'harness'` 的认领——Task 10 才改道）；`claim_wake(dept)` 里原来比 `harness` 的地方改比 `dept.dept_of_record(rec)`；`list_doorkeepers()` 用 `dept.dept_split(文件名)` 加 `machine`；`write_request` 给没有 `machine` 键的记录补上 `'local'`；显式写了 `None` 的原样留着（新机器的建 harness 请求在探到机器名之前就是 `None`，Task 10 用）。
- `wake.py`：`claim`／`wait`／`gate`／`patrol_stale`／`is_doorkeeper` 里的 `harness` 形参改名 `dept`，内部对 `doorkeeper_of`／`update_harness_doorkeeper` 的调用照传部门 ID；`gate` 从 `doorkeeper_by_session(sid)` 拿到的本来就是部门 ID。
- `ops.py`：`request_agent` 的 `harness` 形参改名 `dept`，校验照旧 `store.doorkeeper_of(dept)`，项目校验暂时照旧查全局 `store.projects()`（Task 2 给它加机器参数），请求里落的 `harness` 字段改成 `dept_split(dept)[1]`、另落 `machine`＝`dept_split(dept)[0]`（留给闸门注入用，和 agent 记录同一套字段）；`delete_agent` 写的 `kind=archive` 请求带 `machine`（从被删 agent 的记录取，缺失按本机）。
- `ui.py`：`_doorkeeper(store, key, ts, errors)` 里 `key[0]` 改成 `dept.dept_id(key[1], key[0])`（`key` 是 `(harness, machine)`）；报错文案里的文件名也用部门 ID。`_doorkeeper_harnesses(store, errors)` 改名 `_doorkeeper_depts(store, errors) -> list[tuple[str, str]]`：每个登记文件用 `dept.dept_split` 拆成 `(harness, machine)`（`snapshot` 里推导部门的那一处跟着改）。
- `cli.py`：`_cmd_doorkeeper` 的 help 把「部门名」改成「部门 ID（本机 zcode 就是 zcode）」，默认值不变。

- [ ] **Step 5: 更新四条现有测试**（都是把字面的 `harness` 参数换成部门 ID——本机的部门 ID 就是 `zcode`／`wb`，所以多数只是改名与断言里多出的 `machine` 键）：`test_claim_requests_filters_by_harness` 加一句「带 `machine='OFFICE-PC'` 的 agent 请求只被 `'OFFICE-PC__zcode'` 认领」；`test_gate_archive_only_and_harness_only_do_not_wait`、`test_harness_without_doorkeeper_is_invalid`、`test_doorkeeper_harness_with_agents_elsewhere_gets_no_empty_local_block` 跑一遍，红了就照新签名改参数，断言的期望值不改。

- [ ] **Step 6: 全量跑通**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`（比基线多 6 条左右）。

- [ ] **Step 7: Commit**

```bash
git add link/dept.py link/store.py link/wake.py link/ops.py link/ui.py link/cli.py tests/test_dept.py tests/test_store.py tests/test_wake.py tests/test_ops.py tests/test_ui.py
git commit -m "refactor(rh): 部门键从 harness 变成部门 ID（机器__harness）——本机 zcode 零迁移"
```

---

### Task 2: 对面身份——`machine.json`、心跳写 `hb/`、每台机器一份项目注册表

**Files:**
- Modify: `link/store.py:97-195`（目录、`heartbeat`／`touch_poll`／`_touch`）、`:369-377`（`router_alive`）、`:871-896`（项目注册表读法）；`link/cli.py:33-35`（`CONFIG_PATH`）、`:224-230`（节流读 `last_poll`）、`:281-331`（两处注册写机器名）
- Test: `tests/test_remote_identity.py`（新）

**Interfaces:**
- Consumes: Task 1 的 `dept.norm_machine`。
- Produces:
  - `Store.machine_token() -> str | None`——读 `<数据根>/machine.json`：文件在、是对象、`machine` 是非空字符串就给它；文件不在、读不出、不成形都给 `None`（当成中心，宁可少做事）。
  - `Store.is_remote() -> bool`——`machine_token() is not None`。
  - `Store.heartbeat(name)`、`Store.touch_poll(name)`——对面改写 `hb/<名字>.json`（`write_json`；前者只改 `last_seen`、后者只改 `last_poll`，另一个键保留），不动 `agents/`；中心照旧改 agent 记录。
  - `Store.last_poll(name) -> float`——中心读记录的 `last_poll`，对面读 `hb/`；都没有给 `0.0`。
  - `Store.router_alive(stale=None)`——`stale` 缺省时对面 45.0、中心 5.0。
  - `Store.projects(machine=None) -> list[dict]`、`Store.project_by_title(title, machine=None) -> dict | None`——`machine` 缺省取本机身份；机器是 `'local'` 读 `projects.json`，别的读 `machines/<机器>/projects.json`。宽容读法与现在相同。
  - 新目录属性：`store.hb_dir`、`store.machines_dir`、`store.sync_dir`。
  - `cli.CONFIG_PATH = Path(os.environ.get('USERPROFILE') or Path.home()) / '.zcode' / 'cli' / 'config.json'`。
  - `cli.hook` 的 PostToolUse 节流改读 `store.last_poll(rec['name'])`。

- [ ] **Step 1: 写失败测试** `tests/test_remote_identity.py`

```python
import json
import tempfile
import unittest
from pathlib import Path

from link.ported import now, write_json
from link.store import Store

MACHINE = {'machine': 'OFFICE-PC', 'installed_at': 1.0}


class _Base(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def remote(self):
        write_json(self.store.root / 'machine.json', MACHINE)


class TestMachineToken(_Base):

    def test_center_without_file(self):
        self.assertIsNone(self.store.machine_token())
        self.assertFalse(self.store.is_remote())

    def test_file_makes_it_remote(self):
        self.remote()
        self.assertEqual(self.store.machine_token(), 'OFFICE-PC')
        self.assertTrue(self.store.is_remote())

    def test_corrupt_file_fails_closed(self):
        (self.store.root / 'machine.json').write_text('{not json', encoding='utf-8')
        self.assertIsNone(self.store.machine_token())


class TestHeartbeat(_Base):

    def test_center_writes_record_only(self):
        self.store.register('bob', 'sid-bob')
        self.store.heartbeat('bob')
        self.store.touch_poll('bob')
        self.assertFalse(self.store.hb_dir.exists())
        self.assertGreater(self.store.agent('bob')['last_seen'], 0)
        self.assertEqual(self.store.last_poll('bob'), self.store.agent('bob')['last_poll'])

    def test_remote_writes_hb_only(self):
        self.remote()
        self.store.register('bob', 'sid-bob')
        self.store.heartbeat('bob')
        self.store.touch_poll('bob')
        self.assertNotIn('last_seen', self.store.agent('bob'))
        hb = json.loads((self.store.hb_dir / 'bob.json').read_text(encoding='utf-8'))
        self.assertEqual(sorted(hb), ['last_poll', 'last_seen'])
        self.assertEqual(self.store.last_poll('bob'), hb['last_poll'])

    def test_router_alive_threshold_5_center_45_remote(self):
        write_json(self.store.root / 'router.heartbeat', {'pid': 1, 'ts': now() - 40})
        self.assertFalse(self.store.router_alive())
        self.assertTrue(self.store.router_alive(stale=60.0))
        self.remote()
        self.assertTrue(self.store.router_alive())
        self.assertFalse(self.store.router_alive(stale=30.0))


class TestProjectsPerMachine(_Base):

    def test_each_machine_reads_its_own_registry(self):
        write_json(self.store.projects_path, {'projects': [
            {'title': '本机项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2',
             'source_server_id': 'local'}]})
        write_json(self.store.machines_dir / 'OFFICE-PC' / 'projects.json', {'projects': [
            {'title': '对面项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f3',
             'source_server_id': 'local'}]})
        self.assertEqual([p['title'] for p in self.store.projects()], ['本机项目'])
        self.assertEqual([p['title'] for p in self.store.projects('OFFICE-PC')], ['对面项目'])
        self.assertIsNone(self.store.project_by_title('对面项目'))
        self.assertEqual(self.store.project_by_title('对面项目', 'OFFICE-PC')['title'], '对面项目')
```

`tests/test_cli.py` 加一条（放 `TestCliAgent` 里，用 `_run`）：

```python
    def test_register_on_remote_stamps_machine_name(self):
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        rc, out, _err = self._run(['register', '--name', 'bob'], sid='sess-bob')
        self.assertEqual((rc, self.store.agent('bob')['machine']), (0, 'OFFICE-PC'))
```

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_remote_identity.py tests/test_cli.py -q -k "MachineToken or Heartbeat or ProjectsPerMachine or register_on_remote"`
Expected: 全部 FAIL／ERROR（没有 `machine_token`、`hb_dir`、`machines_dir`）。

- [ ] **Step 3: 实现**（`store.py`、`cli.py`）。要点：`machine_token()` 每次都读文件（钩子每几秒起一个新进程，不缓存）；对面 `_touch` 写 `hb/` 时先读旧文件再改一个键（两个键都在）；`projects(machine)` 读 `machines/<机器>/projects.json`，对面的守护会话照旧往自己的 `projects.json` 写，回到中心怎么换地方存是 Task 8 的事；`_cmd_register` 与 `_register_from_request` 的 `machine` 参数都传本机的 `machine_token() or 'local'`。两处调用跟着传机器：`ops.request_agent` 的项目校验查 `store.projects(dept.dept_split(dept)[0])`；`wake._job_blocks` 里建 agent 请求的项目行查 `store.project_by_title(proj, <这个部门的机器>)`（部门从请求记录 `dept.dept_of_record(rec)` 拆出来）。

- [ ] **Step 4: 全量跑通**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`。现有测试没有任何一条要改——它们的数据根里都没有 `machine.json`。

- [ ] **Step 5: Commit**

```bash
git add link/store.py link/cli.py tests/test_remote_identity.py tests/test_cli.py
git commit -m "feat(rh): 数据根里有 machine.json 的那份知道自己是对面——注册带机器名、心跳写 hb/、router_alive 45 秒、每机器项目注册表"
```

---

### Task 3: 安装目录与钩子路径——`install.json`、`install` 命令、结构性匹配

**Files:**
- Create: `link/remote.py`（本任务只写安装那一段）
- Modify: `link/cli.py:31-35`（去 `HOOK_PY`／`HOOK_CLI`，`CONFIG_PATH` 已在 Task 2 改）、`:594-667`（`_our_matcher`、`hooks_on`、`hooks_off`）、`:866-879`（`_cmd_hooks`）、`:958-1041`（`main`：`install` 子命令与 `operator_cmds`）
- Test: `tests/test_remote.py`（新，本任务建文件）、`tests/test_cli.py:22-23`（删 `HOOK_PY`／`HOOK_CLI` 两个常量）及用到它们的钩子测试（约 392–471、947–968 行）

**Interfaces:**
- Produces（`link/remote.py`）:
  - `install_root() -> Path`——`Path(os.environ.get('USERPROFILE') or Path.home()) / '.link_anything'`
  - `hook_paths() -> tuple[str, str] | None`——读 `install_root()/install.json`；`python`、`cli` 都是非空字符串才给 `(python, cli)`，否则 `None`
  - `install_code(dest: Path, source: Path | None = None) -> list[str]`——把 `source/link/`（缺省是正在跑的这个包目录）拷到 `dest/link/`，跳过 `__pycache__` 与 `*.pyc`；返回拷了的相对路径
  - `write_install_record(root: Path, python: str, cli: str, ts: float | None = None) -> dict`——写 `install.json`（路径存 `Path(...).as_posix()`），返回记录
  - `install_local(config_path=None) -> dict`——安装三步：拷代码到 `install_root()`、写 `install.json`（`python`＝`sys.executable`，`cli`＝装好的 `cli.py`）、`hooks_on(config_path or cli.CONFIG_PATH)`；返回安装记录
- Produces（`link/cli.py`）:
  - `is_ours(entry: object, event: str) -> bool`——结构判定：`entry` 是字典、`type == 'process'`、`args` 是列表且最后两项是 `['hook', event]`；不看路径
  - `hook_cmd(event: str) -> dict`——`{'type': 'process', 'command': python, 'args': [cli, 'hook', event], 'timeoutMs': 10000}`，两个路径取 `remote.hook_paths()`；没有安装记录抛 `RuntimeError('没有安装记录：先运行 install')`
  - `hooks_on(config_path)`——每个事件下：没有我们的条目就加 `hook_cmd(event)`；有旧路径的条目（`is_ours` 为真但不等于新条目）换成新的；`hooks_off` 摘掉所有 `is_ours` 的条目，不看路径
  - 新操作者命令 `install`（`_cmd_install(args)`，`--config` 可选）：就是 `remote.install_local(args.config)`，打印「已安装到 <目录>」

- [ ] **Step 1: 写失败测试** `tests/test_remote.py`

```python
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link import cli, remote

USER_HOOK = {'type': 'process', 'command': 'user-tool', 'args': ['x'],
             'timeoutMs': 5000}


class _Home(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / 'home' / '.link_anything'
        patcher = mock.patch('link.remote.install_root', return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = self.tmp / 'config.json'
        self.cfg.write_text(json.dumps({'apiKey': 'SECRET', 'hooks': {'events': {
            'PreToolUse': [USER_HOOK]}}}), encoding='utf-8')

    def config(self):
        return json.loads(self.cfg.read_text(encoding='utf-8'))


class TestInstall(_Home):

    def test_hook_paths_none_without_record(self):
        self.assertIsNone(remote.hook_paths())

    def test_install_local_copies_code_writes_record_points_hooks_at_it(self):
        rec = remote.install_local(self.cfg)
        self.assertTrue((self.home / 'link' / 'cli.py').is_file())
        self.assertEqual(rec['cli'], (self.home / 'link' / 'cli.py').as_posix())
        self.assertEqual(rec['python'], Path(sys.executable).as_posix())
        self.assertEqual(remote.hook_paths(), (rec['python'], rec['cli']))
        entries = self.config()['hooks']['events']['PreToolUse']
        self.assertEqual(entries, [USER_HOOK, cli.hook_cmd('PreToolUse')])
        self.assertEqual(entries[1]['command'], rec['python'])
        self.assertTrue(self.cfg.with_name('config.json.link-bak').is_file())
        self.assertNotIn('SECRET', json.dumps(rec))

    def test_install_never_echoes_config(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            remote.install_local(self.cfg)
        self.assertNotIn('SECRET', out.getvalue())


class TestIsOurs(_Home):

    def test_structural_match_ignores_paths(self):
        legacy = {'type': 'process', 'command': 'C:/old/python.exe',
                  'args': ['C:/old/link/cli.py', 'hook', 'PreToolUse'], 'timeoutMs': 10000}
        self.assertTrue(cli.is_ours(legacy, 'PreToolUse'))
        self.assertFalse(cli.is_ours(legacy, 'UserPromptSubmit'))
        self.assertFalse(cli.is_ours(USER_HOOK, 'PreToolUse'))
        self.assertFalse(cli.is_ours('hook', 'PreToolUse'))

    def test_hooks_on_replaces_legacy_and_off_removes_any_path(self):
        legacy = {'type': 'process', 'command': 'C:/old/python.exe',
                  'args': ['C:/old/link/cli.py', 'hook', 'PreToolUse'], 'timeoutMs': 10000}
        cfg = self.config()
        cfg['hooks']['events']['PreToolUse'].insert(0, legacy)
        self.cfg.write_text(json.dumps(cfg), encoding='utf-8')
        with mock.patch('link.remote.hook_paths', return_value=('py', 'C:/new/cli.py')):
            cli.hooks_on(self.cfg)
            ours = [e for e in self.config()['hooks']['events']['PreToolUse']
                    if cli.is_ours(e, 'PreToolUse')]
            self.assertEqual(ours, [{'type': 'process', 'command': 'py',
                                     'args': ['C:/new/cli.py', 'hook', 'PreToolUse'],
                                     'timeoutMs': 10000}])
            cli.hooks_off(self.cfg)
        self.assertEqual(self.config()['hooks']['events']['PreToolUse'], [USER_HOOK])

    def test_hooks_on_without_record_errors(self):
        with self.assertRaises(RuntimeError):
            cli.hooks_on(self.cfg)
        self.assertIn('apiKey', self.config())  # 没写坏
```

`tests/test_cli.py`：删掉文件头的 `HOOK_PY`、`HOOK_CLI` 两行常量；凡断言配置里钩子条目的测试，改成在 `with mock.patch('link.remote.hook_paths', return_value=('py', 'C:/x/cli.py')):` 里调 `hooks_on`，断言对象换成 `cli.hook_cmd(event)`（**断言要在 `with` 块里面**——出了块 patch 就没了）。再加一条：

```python
    def test_install_is_an_operator_command(self):
        rc, _out, err = self._run(['install'], sid='sess-in-session')
        self.assertEqual(rc, 2)
        self.assertIn('操作者命令', err)
```

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_remote.py -q`
Expected: 全部 ERROR（`ModuleNotFoundError: link.remote`）。

- [ ] **Step 3: 实现 `link/remote.py` 的安装段与 `cli.py` 的改动**。`remote.py` 顶部 `import` 只放标准库与 `link.ported`，**不 import `link.cli`**（`cli` import `remote`，反向会成环）；`install_local` 里要调 `hooks_on` 就在函数内 `from link import cli`。`install_code` 用 `shutil.copytree(..., dirs_exist_ok=True, ignore=...)`。`install` 进 `operator_cmds`。

- [ ] **Step 4: 全量跑通**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`。

- [ ] **Step 5: Commit**

```bash
git add link/remote.py link/cli.py tests/test_remote.py tests/test_cli.py
git commit -m "feat(rh): 代码装到 ~/.link_anything，install.json 记钩子用的 python 与 cli；hooks on/off 按结构认自己的条目"
```

---

### Task 4: 机器记录、ssh 命令行、密钥部署弹窗、探环境（都不连真机）

**Files:**
- Create: `link/machines.py`
- Modify: `link/remote.py`（ssh 一段）
- Test: `tests/test_machines.py`（新）、`tests/test_remote.py`（追加）

**Interfaces:**
- Produces（`link/machines.py`）:
  - `PHASES = ('awaiting_password', 'deploying', 'ready', 'idle')`
  - `MACHINE_FIELDS = ('machine', 'host', 'port', 'key', 'computer', 'python', 'cli', 'config', 'hooks_installed', 'phase', 'created_at', 'deployed_at', 'python_version')`——界面进程的字段
  - `SYNC_FIELDS = ('sync', 'reason', 'last_sync', 'clock_offset')`——router 的字段
  - `machine_slug(name: str) -> str`——非字母数字换 `-`、合并、去首尾 `-`、截到 64
  - `slug_problem(slug, host, center_name, store) -> str | None`——按 spec §5.1：`local`／`link`／含 `__`／空 → `'机器名不合法'`；同名记录存在且 `host` 不同 → `'已有同名机器，请改那台电脑的计算机名'`；与 `center_name` 不分大小写相同 → 同一句；都没问题 `None`
  - `new_machine_record(store, machine, host, port=None, key=None) -> dict`——`host`／`port`／`key` 照给；`phase='awaiting_password'`、`hooks_installed=False`、`sync='none'`、`reason=None`、`last_sync=None`、`clock_offset=0.0`、`created_at=now()`；`MACHINE_FIELDS` 里其余字段都是 `None`（记录里每个字段都在，界面不用判键在不在）
  - `list_machines(store) -> list[dict]`、`get_machine(store, machine) -> dict | None`
  - `update_machine(store, machine, **fields) -> dict`——持 `locked(store.machines_dir)` 整份读改写；出现不在 `MACHINE_FIELDS` 里的键抛 `ValueError`
  - `update_sync(store, machine, **fields) -> dict`——同上，只许 `SYNC_FIELDS`
  - `delete_machine(store, machine) -> bool`
  - `sync_state(store, machine) -> dict`——读 `sync/<机器>.json`，缺省 `{'listing': {}, 'pending_del': [], 'pending_purge': [], 'last_ok': None, 'failures': 0, 'offset': 0.0, 'best_rtt': None}`；读不出也给缺省
  - `set_sync_state(store, machine, state: dict) -> None`
  - `queue_purge(store, machine, prefixes: list[str]) -> None`——并进 `pending_purge`（去重）
- Produces（`link/remote.py`）:
  - `class SshError(Exception)`——带 `.reason`（给界面看的原因，中文）
  - `ssh_exe() -> str`——`C:\Windows\System32\OpenSSH\ssh.exe` 在就用它，否则 `'ssh'`
  - `quote_cmd(parts: list[str]) -> str`——每段加 `"`，整体再包一层 `"`：`'"' + ' '.join('"%s"' % p for p in parts) + '"'`
  - `ssh_argv(host, port=None, key=None, command, batch=True) -> list[str]`——`[ssh_exe(), '-p', 端口, '-i', 密钥, '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=10', host, command]`，端口与密钥缺了就不带那两个参数
  - `run_ssh(host, port=None, key=None, command, stdin: bytes | None = None, timeout: float = 20.0) -> tuple[int, str, str]`——`subprocess.run(..., input=stdin, capture_output=True, timeout=timeout)`；超时杀进程并抛 `SshError('超时')`；输出按 UTF-8 解码（`errors='replace'`）
  - `test_login(host, port=None, key=None, timeout=10.0) -> bool`——远端命令 `echo LINK_OK`，`BatchMode=yes`，退出码 0 才是真
  - `encoded_ps(script: str) -> str`——脚本的 UTF-16LE 字节做 base64
  - `PROBE_SCRIPT`、`parse_probe(out: str) -> dict`、`probe(host, port=None, key=None) -> dict`——键 `computer`、`userprofile`、`python`、`pyver`、`config`；探不到 python 抛 `SshError('对面没找到 3.10 以上的 Python')`，没有配置文件抛 `SshError('没找到 ZCode 的配置文件，确认用的是登录 ZCode 的那个账户')`
  - `KEY_DEPLOY_SCRIPT`——`.format(pubkey=…)` 后的 PowerShell 脚本，只含 ASCII
  - `read_pubkey(name: str) -> str`、`pubkey_choices() -> list[str]`——本机 `~/.ssh/*.pub` 的文件名（不含 `.pub`）；`ssh_dir() -> Path`＝`Path.home() / '.ssh'`，这三个与界面拼密钥路径都从它取
  - `new_key() -> str`——没有 `link_ed25519` 就跑 `ssh-keygen -t ed25519 -N "" -f <~/.ssh/link_ed25519>`，返回 `link_ed25519`
  - `pop_key_deploy(host, port, pubkey, title) -> subprocess.Popen`——`Popen([COMSPEC, '/k', ssh_exe(), …, host, 'powershell -NoProfile -EncodedCommand …'], creationflags=CREATE_NEW_CONSOLE, env={'LINK_TITLE': title}→用 `STARTUPINFO` 设标题)`
- Consumes: Task 2 的 `store.machines_dir`、`store.sync_dir`。

- [ ] **Step 1: 写失败测试** `tests/test_machines.py`

```python
import tempfile
import unittest
from pathlib import Path

from link import machines
from link.store import Store


class TestSlug(unittest.TestCase):

    def test_rules(self):
        self.assertEqual(machines.machine_slug('OFFICE-PC'), 'OFFICE-PC')
        self.assertEqual(machines.machine_slug('office pc'), 'office-pc')
        self.assertEqual(machines.machine_slug('a__b'), 'a-b')
        self.assertEqual(machines.machine_slug('  x  '), 'x')
        self.assertEqual(machines.machine_slug('a' * 70), 'a' * 64)

    def test_rejections(self):
        store = Store(Path(tempfile.mkdtemp()))
        bad = '机器名不合法'
        self.assertEqual(machines.slug_problem('local', None, 'ZHUANZ', store), bad)
        self.assertEqual(machines.slug_problem('link', None, 'ZHUANZ', store), bad)
        self.assertEqual(machines.slug_problem('A__B', None, 'ZHuanz', store), bad)
        self.assertEqual(machines.slug_problem('ZHUANZ', None, 'zhuanz', store),
                         '已有同名机器，请改那台电脑的计算机名')


class TestMachineRecord(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def test_same_name_other_host_rejected_same_host_adopted(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        self.assertIsNone(machines.slug_problem('OFFICE-PC', 'kang@office-pc', 'ZHUANZ', self.store))
        self.assertEqual(machines.slug_problem('OFFICE-PC', 'kang@other', 'ZHUANZ', self.store),
                         '已有同名机器，请改那台电脑的计算机名')

    def test_fields_are_partitioned(self):
        rec = machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        self.assertEqual((rec['phase'], rec['hooks_installed'], rec['sync']),
                         ('awaiting_password', False, 'none'))
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True)
        machines.update_sync(self.store, 'OFFICE-PC', sync='online', last_ok=5.0)
        rec = machines.get_machine(self.store, 'OFFICE-PC')
        self.assertEqual((rec['phase'], rec['sync'], rec['last_ok']), ('ready', 'online', 5.0))
        with self.assertRaises(ValueError):
            machines.update_machine(self.store, 'OFFICE-PC', sync='offline')
        with self.assertRaises(ValueError):
            machines.update_sync(self.store, 'OFFICE-PC', phase='idle')

    def test_sync_state_defaults_and_purge_queue(self):
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC'),
                         {'listing': {}, 'pending_del': [], 'pending_purge': [],
                          'last_ok': None, 'failures': 0, 'offset': 0.0, 'best_rtt': None})
        machines.queue_purge(self.store, 'OFFICE-PC', ['archive/a/'])
        machines.queue_purge(self.store, 'OFFICE-PC', ['archive/a/', 'outbox/a/'])
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_purge'],
                         ['archive/a/', 'outbox/a/'])
```

`tests/test_remote.py` 追加（文件头补 `import subprocess`）：

```python
class TestSsh(unittest.TestCase):

    def test_quote_cmd_quotes_each_part_and_wraps_once(self):
        self.assertEqual(remote.quote_cmd(['C:/Program Files/py.exe', 'C:/x/cli.py', 'hooks', 'on']),
                         '""C:/Program Files/py.exe" "C:/x/cli.py" hooks on"')

    def test_ssh_argv(self):
        base = [remote.ssh_exe(), '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                '-o', 'ConnectTimeout=10']
        self.assertEqual(remote.ssh_argv('kang@office-pc', command='CMD'), base + ['kang@office-pc', 'CMD'])
        self.assertEqual(remote.ssh_argv('kang@office-pc', 2222, 'C:/k/id', 'CMD'),
                         base[:1] + ['-p', '2222', '-i', 'C:/k/id'] + base[1:] + ['kang@office-pc', 'CMD'])

    def test_run_ssh_passes_stdin_and_decodes(self):
        fake = mock.Mock(returncode=0, stdout=b'{"ok": true}\n', stderr=b'')
        with mock.patch('subprocess.run', return_value=fake) as run:
            self.assertEqual(remote.run_ssh('h', command='CMD', stdin=b'x', timeout=3.0),
                             (0, '{"ok": true}\n', ''))
        self.assertEqual((run.call_args.kwargs['input'], run.call_args.kwargs['timeout']),
                         (b'x', 3.0))

    def test_run_ssh_timeout_becomes_ssh_error(self):
        with mock.patch('subprocess.run',
                        side_effect=subprocess.TimeoutExpired('ssh', 0.5)):
            with self.assertRaisesRegex(remote.SshError, '超时'):
                remote.run_ssh('h', command='CMD', timeout=0.5)

    def test_encoded_ps_is_utf16le_base64(self):
        import base64
        self.assertEqual(base64.b64decode(remote.encoded_ps('Write-Output 1')).decode('utf-16-le'),
                         'Write-Output 1')

    def test_parse_probe(self):
        out = ('LINK_PROBE computer=OFFICE-PC\n'
               'LINK_PROBE userprofile=C:/Users/kang\n'
               'LINK_PROBE python=C:/py/python.exe\n'
               'LINK_PROBE pyver=3.12.9\n'
               'LINK_PROBE config=C:/Users/kang/.zcode/cli/config.json\n')
        self.assertEqual(remote.parse_probe(out), {
            'computer': 'OFFICE-PC', 'userprofile': 'C:/Users/kang',
            'python': 'C:/py/python.exe', 'pyver': '3.12.9',
            'config': 'C:/Users/kang/.zcode/cli/config.json'})

    def test_probe_failures(self):
        no_py = 'LINK_PROBE computer=OFFICE-PC\nLINK_PROBE userprofile=C:/u\nLINK_PROBE python=\n'
        with mock.patch('link.remote.run_ssh', return_value=(0, no_py, '')):
            with self.assertRaisesRegex(remote.SshError, '对面没找到 3.10 以上的 Python'):
                remote.probe('kang@office-pc')
        no_cfg = ('LINK_PROBE computer=OFFICE-PC\nLINK_PROBE userprofile=C:/u\n'
                  'LINK_PROBE python=C:/py/python.exe\nLINK_PROBE pyver=3.12.9\nLINK_PROBE config=\n')
        with mock.patch('link.remote.run_ssh', return_value=(0, no_cfg, '')):
            with self.assertRaisesRegex(remote.SshError, '没找到 ZCode 的配置文件'):
                remote.probe('kang@office-pc')

    def test_key_deploy_script_is_ascii_and_marks_result(self):
        script = remote.KEY_DEPLOY_SCRIPT.format(pubkey='ssh-ed25519 AAAA link')
        self.assertTrue(script.isascii())
        for needle in ('ssh-ed25519 AAAA link', 'authorized_keys', 'administrators_authorized_keys',
                       'icacls', 'LINK_KEY_OK', 'LINK_KEY_FAIL'):
            self.assertIn(needle, script)

    def test_pop_key_deploy_opens_new_console_without_pubkey_auth(self):
        with mock.patch('subprocess.Popen') as popen:
            remote.pop_key_deploy('kang@office-pc', None, 'ssh-ed25519 AAAA', 'OFFICE-PC')
        argv = popen.call_args.args[0]
        self.assertEqual(argv[:2], [remote.COMSPEC, '/k'])
        for flag in ('PubkeyAuthentication=no', 'PreferredAuthentications=keyboard-interactive,password',
                     'NumberOfPasswordPrompts=3', 'StrictHostKeyChecking=ask'):
            self.assertIn(flag, argv)
        self.assertTrue(popen.call_args.kwargs['creationflags'] & subprocess.CREATE_NEW_CONSOLE)
        self.assertIn('powershell -NoProfile -EncodedCommand', ' '.join(argv))
        self.assertIn('ssh-ed25519 AAAA', remote.KEY_DEPLOY_SCRIPT.format(pubkey='ssh-ed25519 AAAA'))

    def test_test_login(self):
        with mock.patch('link.remote.run_ssh', return_value=(0, 'LINK_OK', '')):
            self.assertTrue(remote.test_login('kang@office-pc'))
        with mock.patch('link.remote.run_ssh', return_value=(255, '', 'Permission denied')):
            self.assertFalse(remote.test_login('kang@office-pc'))
```

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_machines.py tests/test_remote.py -q`
Expected: `test_machines.py` 全部 ERROR（`link.machines` 不在）；`TestSsh` 全部 ERROR。

- [ ] **Step 3: 实现 `link/machines.py`**（`import`：`link.ported` 的 `locked`／`read_json`／`write_json`／`now`、`link.dept`）。

- [ ] **Step 4: 实现 `link/remote.py` 的 ssh 段**。`PROBE_SCRIPT` 的骨架（Task 5 的 S3 实测后可改）：

```powershell
$ErrorActionPreference = 'SilentlyContinue'
Write-Output ('LINK_PROBE computer=' + $env:COMPUTERNAME)
Write-Output ('LINK_PROBE userprofile=' + $env:USERPROFILE)
$code = 'import sys;print(sys.executable);print("%d.%d" % sys.version_info[:2])'
$cands = @()
if (Get-Command py -ErrorAction SilentlyContinue) { $cands += ,@('py', '-3') }
if (Get-Command python -ErrorAction SilentlyContinue) { $cands += ,@('python') }
if (Get-Command python3 -ErrorAction SilentlyContinue) { $cands += ,@('python3') }
$found = ''
foreach ($c in $cands) {
  if ($c.Count -eq 2) { $out = & $c[0] $c[1] -c $code 2>$null } else { $out = & $c[0] -c $code 2>$null }
  if ($LASTEXITCODE -eq 0 -and $out -and @($out).Count -ge 2 -and [version](@($out)[1]) -ge [version]'3.10') {
    $found = @($out)[0]; Write-Output ('LINK_PROBE python=' + $found); Write-Output ('LINK_PROBE pyver=' + @($out)[1]); break
  }
}
if ($found -eq '') { Write-Output 'LINK_PROBE python=' }
$cfg = Join-Path $env:USERPROFILE '.zcode\cli\config.json'
if (Test-Path $cfg) { Write-Output ('LINK_PROBE config=' + $cfg) } else { Write-Output 'LINK_PROBE config=' }
```

`KEY_DEPLOY_SCRIPT` 的逻辑（全 ASCII）：把 `{pubkey}` 那一行追加到 `$env:USERPROFILE\.ssh\authorized_keys`（没有就建目录与文件；已含同一行就不重复）；当前账户在 Administrators 组里（`([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('Administrators')`）时同时追加到 `C:\ProgramData\ssh\administrators_authorized_keys`，并 `icacls … /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F"`；全部成功 `Write-Output 'LINK_KEY_OK'`，任一步失败 `Write-Output ('LINK_KEY_FAIL ' + 原因)`。`pop_key_deploy` 的窗口标题用 `STARTUPINFO(lpTitle='link：部署公钥到 <title>')`，`COMSPEC` 取 `os.environ.get('COMSPEC', 'cmd.exe')`。

- [ ] **Step 5: 全量跑通**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`。

- [ ] **Step 6: Commit**

```bash
git add link/machines.py link/remote.py tests/test_machines.py tests/test_remote.py
git commit -m "feat(rh): 机器记录（phase/sync 分治）、ssh 命令行、探环境脚本、公钥部署弹窗"
```

---

### Task 5: 真机 spike S1–S3（主会话做；要用户在弹出的窗口里输一次密码）

> **2026-12-04 已做完。** 免密已通（对面另装了微软 OpenSSH 10.4、走 2222 端口；公钥手工部署）；结论与实测记录表在 spec §9 的 S1–S3 三行与「S1–S3 实测记录」；代码修订是 Task 5b 的提交（`quote_cmd` 不再整体包引号、`PROBE_SCRIPT` 查便携版位置与注册表并定编码、`clean_stderr` 跳过 CLIXML）。最重要的三条改动写进了 Task 6／8／9 开头的「执行期修订」：送文件走反向隧道、同步请求经隧道取而应答走标准输出、对面没有 Python 就送便携版。下面的原文保留作记录，其中与修订块冲突的地方以修订块为准。

不是 TDD 任务：拿真机把 Task 4 里只能靠推测的三件事钉死，结果写回 spec §9，脚本和常数照实修订。全程用**临时数据根与临时安装目录**（一个一次性的脚本里把 `LINK_DATA` 与 `link.remote.install_root` 指到临时目录，脚本不进仓库），不碰本机生产数据。对面的真实 ZCode 配置这一轮不动——装钩子后对面新会话里钩子会不会跑，留到 S5 全链路里看。

**Files:** Modify（视实测结果）`link/remote.py`、对应测试；`docs/superpowers/specs/2026-12-02-link-anything-remote-harness-design.md` §9

- [ ] **Step 1: S1 密钥部署弹窗**。向用户要 ssh 目标（`user@host`）。跑 `remote.pop_key_deploy(host, None, remote.read_pubkey('id_ed25519'), 'spike')`，告诉用户窗口在哪、要输的是对面的登录密码。每 2 秒 `remote.test_login(host)` 一次直到为真，记下从弹窗到免密转通的秒数。请用户看一眼窗口里有没有 `LINK_KEY_OK`；对面账户是不是管理员也问一句（决定 `administrators_authorized_keys` 那一支走没走到）。
- [ ] **Step 2: S3 对面环境**。免密通了以后跑 `remote.probe(host)`，原样记下输出（计算机名、`USERPROFILE`、选中的 python 与版本、配置文件在不在）。再各跑一次 `quote_cmd` 出来的命令行（python 路径原样）与 `encoded_ps` 包的一条 `WriteAllText`，确认：对面 cmd 没吃掉引号、写下来的文件内容逐字一致。
- [ ] **Step 3: S2 一轮往返的耗时**。连跑 5 次 `run_ssh(host, command=quote_cmd([python, cli_of_a_throwaway, 'sync-probe']))`（对面还没装，用 `py -3 -c "pass"` 代替也行），记下中位数；目标 2 秒以内。超过就把 `IDLE_INTERVAL` 往上调，写进 spec §9。
- [ ] **Step 4: 照实测修订**。弹窗里密码提问没走控制台、`icacls` 那一支报错、引号被吃、python 探测顺序不对——哪条不符就改 `link/remote.py` 里对应的脚本或函数，并同步改 Task 4 的测试字面量；全量跑通。把每条结论写进 spec §9 的 S1–S3 行（带数字与时间），并注明 S3 里「装钩子后对面新会话里钩子会跑」那半条挪到 S5 一起看。
- [ ] **Step 5: Commit**

```bash
git add link/remote.py tests/test_remote.py docs/superpowers/specs/2026-12-02-link-anything-remote-harness-design.md
git commit -m "docs(rh): spike S1–S3 实测结果；脚本照实修订"
```

---

### Task 6: 对面安装与卸载（经免密 ssh）

> **执行期修订（2026-12-04，依 Task 5 真机实测；本块优先于下文原字）**
>
> 实测事实（spec §9 的表）：对面的 sshd 上**标准输入不可用**（卡死、截断、殃及后续会话），**scp／sftp 也不通**；可靠的是「中心 → 对面：反向隧道」与「对面 → 中心：命令的标准输出」。另外对面可能**没有任何 Python**。Task 5b 已经改掉了 `quote_cmd`（不再整体包引号）、`PROBE_SCRIPT`（查便携版位置与注册表、定编码）、`clean_stderr`。
>
> **新增接口（`link/remote.py`）**
> - `class FileServer`——`with FileServer() as fs:`：在中心的 `127.0.0.1` 随机端口起一个临时 HTTP 服务（`http.server.ThreadingHTTPServer`，守护线程），只提供 `fs.add(name, bytes)` 加进来的文件：路径是 `fs.url_path(name)`＝`/<token_urlsafe(16)>/<name>`，其它一律 404、不列目录；`fs.port` 是中心端口；退出 with 停服务。模块顶层仍不 import `http.server`（在方法里 import）。
> - `tunnel_argv(host, port=None, key=None, remote_port, center_port, command) -> list[str]`——`ssh_argv(...)` 的参数之外多两项 `-o ExitOnForwardFailure=yes`、`-R 127.0.0.1:<remote_port>:127.0.0.1:<center_port>`，都放在 host 之前。
> - `run_tunnel_ssh(host, port=None, key=None, remote_port, center_port, command, timeout=20.0) -> tuple[int, str, str]`——同 `run_ssh`，但 argv 用 `tunnel_argv`、不带标准输入；超时同样抛 `SshError('超时')`。
> - **取文件的命令（2026-12-04 第二次真机修订——PowerShell 的 .NET 下载在对面上被安全软件掐掉、对面 Python 会走系统代理，见 spec §9）**，两种，按对面有没有 Python 选：①有 Python：模块常量 `PY_FETCH_CODE`（一行；`urllib.request.build_opener(urllib.request.ProxyHandler({}))` 禁代理下载、`os.makedirs` 建目录、打印内容的 SHA-256），命令＝`quote_cmd([python, '-c', PY_FETCH_CODE, url, dest])`，标准输出就是哈希；②没有 Python（只在送便携版包本身时发生）：先一条 `EncodedCommand` 用 `[IO.Directory]::CreateDirectory('<dir>')` 建 dest 的上级目录（中心按 `dest.rsplit('/', 1)[0]` 算；**不要用 `Split-Path -Parent -LiteralPath`**，PowerShell 5.1 里是冲突的参数组合），再 `curl.exe -s -S --max-time <秒> -o "<dest>" "<url>" && powershell -NoProfile -EncodedCommand <关进度＋打印 LINK_SHA ＋ Get-FileHash>`。不要出现 `Net.WebClient`／`Invoke-WebRequest`／`certutil -urlcache`（真机上都被拦）。
> - `fetch_file(host, port=None, key=None, name, data, dest, timeout=120.0, remote_port=None, python=None) -> int`——把 `data`（bytes）经隧道送到对面存成 `dest`（正斜杠路径）：`FileServer` 里 `add(name, data)`，`run_tunnel_ssh` 跑上面两种取文件命令之一（给了 `python` 走①，没给走②），URL＝`'http://127.0.0.1:<remote_port>' + fs.url_path(name)`；成功以「标准输出里能找到与本地 `hashlib.sha256(data).hexdigest()` 相同的 64 位十六进制串」为准，不符 → `SshError('对面收到的文件不完整：<name>')`；退出码非 0 → `SshError(clean_stderr(stderr) or '对面取文件失败：<name>')`；stderr 含 `forwarding failed`（对面的端口被占）→ 换 `remote_port + 1` 再试一次，还不行抛 `SshError('对面的端口 <remote_port> 被占用')`；返回实际用上的对面上端口。`remote_port` 缺省 `20000 + zlib.crc32(name.encode('utf-8')) % 20000`。
> - `BUNDLED_PYTHON = {'file': 'python-3.12.10-embed-amd64.zip', 'sha256': '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3', 'url': 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip', 'dir': 'python'}`；`vendor_dir() -> Path`＝`install_root()/vendor`。
> - `UNZIP_PYTHON_SCRIPT`（纯 ASCII）——把 `<userprofile>\.link_anything\<file>` 解到 `<userprofile>\.link_anything\python\`（`Expand-Archive -Force`），删 zip，成功打印 `LINK_PY_OK`。
> - `ensure_python(store, machine, host=None, port=None, key=None, info=None, timeout=120.0) -> dict`——`info['python']` 非空：原样返回。为空：本机 `vendor_dir()/<file>` 在且 SHA-256 等于 `BUNDLED_PYTHON['sha256']` → `fetch_file(...)` 到 `<userprofile>/.link_anything/<file>`（`<userprofile>` 取 `info['userprofile']` 的正斜杠形式）→ `run_ssh(..., 'powershell -NoProfile -EncodedCommand ' + encoded_ps(UNZIP_PYTHON_SCRIPT.format(...)))`（这一步不需要隧道），输出没有 `LINK_PY_OK` 抛 `SshError('对面解不开便携版 Python')` → 跑 `quote_cmd([python, '-c', 'import sys;print("%d.%d" % sys.version_info[:2])'])` 得到版本（非 0 或不是 `数字.数字` 抛 `SshError('对面的便携版 Python 跑不起来')`）→ 返回 `dict(info, python=<正斜杠路径>, pyver=<版本>)`。本机没有包、或哈希不对 → `SshError('对面没找到 3.10 以上的 Python：把官方便携包放到本机 ~/.link_anything/vendor/ 后重试（' + BUNDLED_PYTHON['url'] + '）')`，什么都不送。
>
> **`install_remote` 的改动**
> - 第 1 步之后插入 **1b**：`info = ensure_python(store, machine, host, port, key, info)`。
> - 第 3 步「解包」改成两件事：`fetch_file(host, port, key, 'link-code.zip', zip_link_dir(), '<userprofile>/.link_anything/link-code.zip')`；再 `run_ssh(..., 'powershell -NoProfile -EncodedCommand ' + encoded_ps(UNZIP_SCRIPT.format(...)))`。`UNZIP_SCRIPT` 不再读标准输入：第一行关进度，解 `<userprofile>\.link_anything\link-code.zip` 到 `<userprofile>\.link_anything`（`Expand-Archive -Force`），删 zip，成功打印 `LINK_UNZIP_OK`、失败打印 `LINK_UNZIP_FAIL ` 加原因（try／catch，**try 块里第一行 `$ErrorActionPreference = 'Stop'`**——PowerShell 5.1 的 `Expand-Archive` 报的是非终止性错误，不加会假报成功）。`zip_link_dir()` 不变。
> - 第 6 步那条 `quote_cmd([python, cli, 'hooks', 'on'])` 之后把标准输出丢掉即可（中文输出是 UTF-8，见 Task 9）。
>
> **测试相应地改**
> - `_FakeSsh`：`('unzip', stdin)` 那一支删掉；`EncodedCommand` 脚本里含 `DownloadFile(` 的记成 `('fetch', 脚本)`，并**按脚本里的 URL 真去本机的 `FileServer` 取回字节**（`urllib.request.urlopen`，只连 `127.0.0.1`），回 `(0, 'LINK_SHA ' + sha256(取回的字节), '')`；`Expand-Archive` 那一支改记 `('unzip', None)`；`__call__` 多接一个 `remote_port=None, center_port=None` 关键字（`fetch_file` 走 `run_tunnel_ssh`，测试里把它 patch 成同一个 `_FakeSsh`）。
> - 调用序列变成 `['probe', 'fetch', 'unzip', 'json', 'json', 'hooks on', 'sync-probe']`；`test_zip_has_code_but_no_bytecode` 不变。
> - 新增 `TestTunnel`：`FileServer` 只认 `url_path`、别的一律 404、退出 with 后端口关掉；`tunnel_argv` 的形状（`ExitOnForwardFailure=yes` 与 `-R 127.0.0.1:20001:127.0.0.1:5001` 在 host 之前）；`fetch_file` 正常路径（patch `run_tunnel_ssh` 用上面的假取法）回传入的对面上端口、哈希不符抛 `SshError`、stderr 含 `forwarding failed` 时换端口重试一次。
> - 新增 `TestEnsurePython`：探到了不动任何东西；没探到且本机 `vendor/` 有正确的包（临时 `install_root` 里放一个字节数据、把 `BUNDLED_PYTHON['sha256']` patch 成它的哈希）→ 送、解、回填 `python` 与 `pyver`；本机没包 → 报错文案里带下载地址。
> - `sync_command` 的期望值随 Task 5b 的 `quote_cmd` 改成不带最外层引号（`'"C:/py/python.exe" "C:/l/cli.py" sync --machine OFFICE-PC'`）。
>
> **Task 4 评审留下的三条顺手小修（一并做）**：① `machines.slug_problem` 的 `local`／`link` 拒判改成不分大小写（`slug.lower() in ('local', 'link')`），`tests/test_machines.py` 加一句 `'LOCAL'` 被拒；② `tests/test_remote.py` 补三根钉子：`pop_key_deploy` 的 argv 里有 `'title'` 与 `'&'`、远端命令是单个 argv 元素、`PROBE_SCRIPT.isascii()`（Task 5b 若已加就不重复）；`sync_state` 返回值与常量互不串（就地改一次 `sync_state(...)['pending_del']`，再读一次仍是缺省）；③ `new_key` 在 `ssh-keygen` 退出码非 0 时抛 `RuntimeError('生成密钥失败：ssh-keygen 退出码 <n>')`，测试 patch `subprocess.run` 回非 0。

**Files:**
- Modify: `link/remote.py`
- Test: `tests/test_remote.py`（追加）

**Interfaces:**
- Consumes: Task 4 的 `run_ssh`、`quote_cmd`、`encoded_ps`、`probe`、`SshError`；`machines.update_machine`、`machines.new_machine_record`、`machines.slug_problem`。
- Produces（`link/remote.py`）:
  - `zip_link_dir() -> bytes`——把**正在跑的**那份 `link/` 包（`Path(__file__).parent`，不是仓库）打成 zip 的字节；条目名以 `link/` 开头；不含 `__pycache__` 与 `*.pyc`
  - `UNZIP_SCRIPT`——PowerShell：`[Console]::OpenStandardInput()` 原样拷到临时 zip，`Expand-Archive -Force` 解到 `%USERPROFILE%\.link_anything`，成功打印 `LINK_UNZIP_OK`，失败打印 `LINK_UNZIP_FAIL ` 加原因
  - `ps_write_json(path: str, obj: dict) -> str`——返回一条 `powershell -NoProfile -EncodedCommand <…>` 命令：把 `obj` 以 UTF-8（无 BOM）写到 `path`（目录不存在就建），成功打印 `LINK_JSON_OK`；路径与 JSON 里的单引号都写成两个，JSON 里的非 ASCII 转成 `\uXXXX`（整段脚本只有 ASCII，不依赖对面的代码页）
  - `sync_command(py: str, cli: str, machine: str) -> str`——`quote_cmd([py, cli, 'sync', '--machine', machine])`
  - `install_remote(store, machine, host=None, port=None, key=None, info=None) -> dict`——机器记录要先在（`new_machine_record` 已建；`host`／`port`／`key` 缺省取记录里的）。步骤与每步落的字段：
    1. `info = info or probe(host, port, key)`；`slug = machine_slug(info['computer'])`；`slug_problem(slug, host, ops.this_machine(), store)` 有就抛 `SshError(那句话)`；`slug != machine` 抛 `SshError('对面回显的机器名与预期不一致')`
    2. `update_machine(computer, python, cli, config, python_version, phase='deploying')`——`python`＝`info['python']` 的正斜杠形式；`cli`＝`<userprofile>/.link_anything/link/cli.py`；`config`＝`info['config']` 的正斜杠形式
    3. 解包：`run_ssh(…, 'powershell -NoProfile -EncodedCommand ' + encoded_ps(UNZIP_SCRIPT), stdin=zip_link_dir())`，标准输出没有 `LINK_UNZIP_OK` 抛 `SshError('对面解不开代码包：' + 首个 LINK_UNZIP_FAIL 行)`
    4. 写 `install.json`（`ps_write_json`）：`{"python", "cli", "installed_at"}`，`installed_at`＝中心的 `now()`
    5. 写 `machine.json`：`{"machine": machine, "installed_at": now()}` 到 `<userprofile>/.link_anything/data/machine.json`
    6. `quote_cmd([python, cli, 'hooks', 'on'])`——退出码非 0 抛 `SshError('对面装钩子失败：' + stderr 首行)`；成功后 `update_machine(hooks_installed=True, deployed_at=now())`
    7. `quote_cmd([python, cli, 'sync-probe'])`——标准输出不以 `LINK_SYNC_PROBE machine=<machine>` 开头抛 `SshError('对面自检失败：' + 首行)`
    8. `update_machine(phase='ready')`，返回 `get_machine`
  - `uninstall_remote(store, machine) -> bool`——`quote_cmd([python, cli, 'hooks', 'off'])`，退出码 0 为真；`SshError` 原样往上抛

- [ ] **Step 1: 写失败测试**（`tests/test_remote.py` 追加；文件头补 `import base64`、`import zipfile`，并 `from link import machines`、`from link.store import Store`）

```python
PROBE_OK = ('LINK_PROBE computer=OFFICE-PC\nLINK_PROBE userprofile=C:/Users/kang\n'
            'LINK_PROBE python=C:/py/python.exe\nLINK_PROBE pyver=3.12.9\n'
            'LINK_PROBE config=C:/Users/kang/.zcode/cli/config.json\n')


class _FakeSsh:
    """按远端命令里的标记作答，记下每一步：probe / unzip（带 stdin）/ json（带脚本）/ hooks on / sync-probe。"""

    def __init__(self, probe_out=PROBE_OK, hooks_rc=0,
                 probe_out_sync='LINK_SYNC_PROBE machine=OFFICE-PC python=3.12.9\n'):
        self.probe_out, self.hooks_rc, self.probe_out_sync = probe_out, hooks_rc, probe_out_sync
        self.calls, self.command = [], ''

    def __call__(self, host, port=None, key=None, command='', stdin=None, timeout=20.0):
        self.command = command
        if 'EncodedCommand' in command:
            script = base64.b64decode(command.split()[-1]).decode('utf-16-le')
        else:
            script = command
        if 'LINK_PROBE computer=' in script:
            self.calls.append(('probe', None))
            return 0, self.probe_out, ''
        if 'Expand-Archive' in script:
            self.calls.append(('unzip', stdin))
            return 0, 'LINK_UNZIP_OK\n', ''
        if 'WriteAllText' in script:
            self.calls.append(('json', script))
            return 0, 'LINK_JSON_OK\n', ''
        if '" hooks on"' in script:
            self.calls.append(('hooks on', None))
            return self.hooks_rc, '', 'boom' if self.hooks_rc else ''
        if '" hooks off"' in script:
            self.calls.append(('hooks off', None))
            return self.hooks_rc, '', ''
        if 'sync-probe' in script:
            self.calls.append(('sync-probe', None))
            return 0, self.probe_out_sync, ''
        raise AssertionError(command)


class TestInstallRemote(_Home):

    def setUp(self):
        super().setUp()
        self.store = Store(self.tmp / 'data')
        patcher = mock.patch('link.ops.this_machine', return_value='ZHUANZ')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_zip_has_code_but_no_bytecode(self):
        names = zipfile.ZipFile(io.BytesIO(remote.zip_link_dir())).namelist()
        self.assertIn('link/cli.py', names)
        self.assertIn('link/static/index.html', names)
        self.assertFalse([n for n in names if '__pycache__' in n or n.endswith('.pyc')])

    def test_sync_command(self):
        self.assertEqual(remote.sync_command('C:/py/python.exe', 'C:/l/cli.py', 'OFFICE-PC'),
                         '""C:/py/python.exe" "C:/l/cli.py" sync --machine OFFICE-PC"')

    def test_install_sequence_and_record(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        fake = _FakeSsh()
        with mock.patch('link.remote.run_ssh', fake):
            rec = remote.install_remote(self.store, 'OFFICE-PC')
        self.assertEqual([c[0] for c in fake.calls],
                         ['probe', 'unzip', 'json', 'json', 'hooks on', 'sync-probe'])
        self.assertEqual(fake.calls[1][1], remote.zip_link_dir())
        self.assertEqual((rec['python'], rec['cli'], rec['config'], rec['python_version']),
                         ('C:/py/python.exe', 'C:/Users/kang/.link_anything/link/cli.py',
                          'C:/Users/kang/.zcode/cli/config.json', '3.12.9'))
        self.assertEqual((rec['hooks_installed'], rec['phase']), (True, 'ready'))
        scripts = [c[1] for c in fake.calls if c[0] == 'json']
        self.assertIn('install.json', scripts[0])
        self.assertIn('machine.json', scripts[1])
        self.assertIn('OFFICE-PC', scripts[1])
        self.assertIn('link/cli.py', scripts[0])

    def test_install_stops_at_hooks_failure(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        fake = _FakeSsh(hooks_rc=1)
        with mock.patch('link.remote.run_ssh', fake):
            with self.assertRaisesRegex(remote.SshError, '对面装钩子失败：boom'):
                remote.install_remote(self.store, 'OFFICE-PC')
        self.assertEqual([c[0] for c in fake.calls][-1], 'hooks on')
        self.assertEqual(machines.get_machine(self.store, 'OFFICE-PC')['phase'], 'deploying')

    def test_install_rejects_mismatched_echo(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        fake = _FakeSsh(probe_out=PROBE_OK.replace('OFFICE-PC', 'OTHER-PC'))
        with mock.patch('link.remote.run_ssh', fake):
            with self.assertRaisesRegex(remote.SshError, '机器名与预期不一致'):
                remote.install_remote(self.store, 'OFFICE-PC')
        self.assertEqual([c[0] for c in fake.calls], ['probe'])

    def test_uninstall(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', python='C:/py/python.exe', cli='C:/l/cli.py')
        fake = _FakeSsh()
        with mock.patch('link.remote.run_ssh', fake):
            self.assertTrue(remote.uninstall_remote(self.store, 'OFFICE-PC'))
        self.assertEqual(fake.calls, [('hooks off', None)])
        self.assertIn('" hooks off"', fake.command)

    def test_ps_write_json_shape(self):
        cmd = remote.ps_write_json(str(self.tmp / 'x' / 'y.json'), '{"a": "中文 it\'s"}')
        self.assertTrue(cmd.startswith('powershell -NoProfile -EncodedCommand '))
        script = base64.b64decode(cmd.split()[-1]).decode('utf-16-le')
        self.assertIn('WriteAllText', script)
        self.assertTrue(script.isascii())      # JSON 里的中文也转成 \uXXXX：编码后不靠代码页
```

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_remote.py -q -k "InstallRemote"`
Expected: 全部 FAIL／ERROR（函数与常量都还没有）。

- [ ] **Step 3: 实现**。`ps_write_json` 的脚本骨架：`$dir = Split-Path -Parent '<path>'; [IO.Directory]::CreateDirectory($dir) | Out-Null; [IO.File]::WriteAllText('<path>', '<json>', (New-Object System.Text.UTF8Encoding $false)); Write-Output 'LINK_JSON_OK'`；JSON 用 `ensure_ascii=True` 序列化，路径与 JSON 里的单引号写成两个，整段脚本只有 ASCII。`uninstall_remote` 不改机器记录（`phase`／`hooks_installed` 是界面流程的事，Task 11）。

- [ ] **Step 4: 全量跑通**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`。

- [ ] **Step 5: Commit**

```bash
git add link/remote.py tests/test_remote.py
git commit -m "feat(rh): 对面安装（探环境→解包→install.json→machine.json→hooks on→sync-probe）与卸钩子"
```

---

### Task 7: 同步引擎（一）——归属表、路径校验、清单、协议、对面侧

**Files:**
- Create: `link/sync.py`（本任务写归属表、校验、清单、`serve_remote`）
- Test: `tests/test_sync.py`（新）

**Interfaces:**
- Consumes: Task 1 的 `dept.dept_of_record`、`dept.norm_machine`；`store` 的目录属性与方法（`list_agents`、`pending`、`archive_dir`、`write_heartbeat`）。
- Produces（`link/sync.py`）:
  - 常数：`PROTOCOL_VERSION = 1`；`CENTER_PREFIXES = ('agents/', 'edges/', 'caps/', 'asks/', 'inbox/', 'spool/', 'queue/wake/', 'requests/pending/')`；`REMOTE_ACTIVE_PREFIXES = ('requests/claimed/', 'queue/msgs/', 'queue/regs/', 'queue/caps/', 'doorkeepers/', 'wakestate/', 'hb/', 'projects.json')`；`ARCHIVE_PREFIXES = ('archive/',)`；`CONSUMABLE_PREFIXES = ('inbox/', 'spool/', 'queue/wake/', 'requests/pending/', 'asks/', 'requests/claimed/')`；`ALLOWED_TOP = {'agents', 'edges', 'caps', 'asks', 'inbox', 'spool', 'queue', 'requests', 'doorkeepers', 'wakestate', 'hb', 'archive', 'projects.json'}`；`PURGE_ROOTS = ('archive/', 'outbox/', 'wakestate/')`
  - `check_path(path: object) -> bool`——字符串；不含 `..` 段、不以 `/` 开头、不含反斜杠；每一段只含 `[A-Za-z0-9_.-]`（`\A…\Z`）；首段在 `ALLOWED_TOP` 里；`projects.json` 只许单独一条；其余以 `.json` 结尾
  - `check_purge(prefix: object) -> bool`——以 `PURGE_ROOTS` 之一开头、以 `/` 结尾、不含 `..` 与反斜杠；根目录本身（`wakestate/`）也行，少了末尾斜杠的（`archive/a`）不行
  - `hash_bytes(data: bytes) -> str`——sha1 十六进制
  - `is_consumable(path: str) -> bool`、`is_remote_owned(path: str) -> bool`（活跃或归档）
  - `machine_agents(store, machine) -> dict[str, dict]`——这台机器的 agent 记录（`dept.norm_machine(rec.get('machine')) == machine`）
  - `center_paths(store, machine) -> list[str]`——中心归属里这台机器该有的路径，按归属表过滤：`agents/`、`inbox/`、`queue/wake/` 只有自己的 agent；`spool/<会话ID>/` 只有自己的 agent 的会话；`requests/pending/` 只推 `dept_of_record(rec)` 的机器是这台的（`machine` 是 `None` 的不推）；`asks/` 只提问方（记录的 `from`）是自己 agent 的；`edges/`、`caps/` 全要
  - `center_hashes(store, machine) -> dict[str, str]`
  - `remote_paths(store) -> list[str]`——对面此刻持有的全部可同步文件（两种归属加归档）
  - `listing_hashes(store, paths) -> dict[str, str]`
  - `validate_request(request: object) -> str | None`——`v` 不是 1 给 `'不认得的协议版本'`；`machine` 不是非空字符串、`push`／`del`／`purge`／`need` 不是列表、`push` 元素不是带合法 `path` 与字符串 `body` 的对象、`ack`／`listing` 的键不是合法路径、值不是字符串，各给一句中文原因；没问题给 `None`
  - `serve_remote(store, request: dict) -> dict`——对面的应答函数（`cli sync` 子命令与测试的假传输都调它）。顺序：校验（不过就 `{'ok': False, 'machine': <自己或 None>, 'now': now(), 'error': 原因}`，什么都不动）→ `purge`（整删目录）→ `del`（删文件，没有静默）→ `push`（`inbox/` 下的文件若 `archive/<同名>/` 里已有同名文件就只删不写；其余原子写入）→ `store.write_heartbeat()` → 组 `put`：活跃的对面归属文件里哈希与 `ack` 对不上或 `ack` 没有的，加 `need` 点名的 → `listing`。成功时 `{'ok': True, 'machine': <machine_token()>, 'now': now(), 'put': […], 'listing': {…}}`

- [ ] **Step 1: 写失败测试** `tests/test_sync.py`

```python
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link import machines, remote, sync
from link.ported import now, write_json
from link.store import Store

PROJECT = {'title': '对面项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2',
           'source_server_id': 'local'}


class _Stores(unittest.TestCase):
    """中心与对面两个数据根；对面有 machine.json，中心已登记一台对面机器。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.center = Store(Path(self._tmp.name) / 'center')
        self.remote = Store(Path(self._tmp.name) / 'remote')
        write_json(self.remote.root / 'machine.json', {'machine': 'OFFICE-PC'})
        machines.new_machine_record(self.center, 'OFFICE-PC', 'kang@office-pc')
        self.center.register('main', 'sid-main')
        self.center.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='zcode')
        self.center.add_edge('main', 'r1')

    @staticmethod
    def tree(store, sub):
        """store 的 <sub>/ 目录下的 json 文件名（排序）。"""
        d = store.root / sub
        return sorted(p.name for p in d.glob('*.json')) if d.is_dir() else []

    def pump(self, n=8):
        """经 serve_remote 当传输，把两边对账到不动点；返回跑了几轮。"""
        c = sync.Center(self.center, 'OFFICE-PC', sync.DirectTransport(self.remote))
        for i in range(1, n + 1):
            if not c.cycle():
                return i
        return n


class TestOwnership(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.store.register('main', 'sid-main')
        self.store.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='zcode')
        self.store.add_edge('main', 'r1')
        self.store.deliver('main', {'id': '1-m', 'from': 'link', 'body': 'x', 'ts': 1.0})
        self.store.deliver('r1', {'id': '1-r', 'from': 'link', 'body': 'x', 'ts': 1.0})
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'r2',
                                  'machine': 'OFFICE-PC'})
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'r3'})
        self.store.write_request({'kind': 'harness', 'harness': 'zcode', 'machine': None,
                                  'token': 't', 'host': 'kang@x'})
        self.store.register_ask({'id': 'ask-r', 'ask': 'a', 'cap': 'c', 'from': 'r1'})
        self.store.register_ask({'id': 'ask-m', 'ask': 'a', 'cap': 'c', 'from': 'main'})

    def paths(self):
        return set(sync.center_paths(self.store, 'OFFICE-PC'))

    def test_only_this_machine_is_mirrored(self):
        got = self.paths()
        self.assertIn('agents/r1.json', got)
        self.assertNotIn('agents/main.json', got)
        self.assertIn('inbox/r1/1-r.json', got)
        self.assertNotIn('inbox/main/1-m.json', got)
        self.assertIn('requests/pending/%s.json' % self.rid('r2'), got)
        self.assertNotIn('requests/pending/%s.json' % self.rid('r3'), got)
        self.assertNotIn('requests/pending/%s.json' % self.rid(None), got)
        self.assertIn('asks/ask-r.json', got)
        self.assertNotIn('asks/ask-m.json', got)

    def rid(self, name):
        for rec in self.store.pending_requests():
            if name is None and rec.get('kind') == 'harness':
                return rec['id']
            if rec.get('name') == name:
                return rec['id']

    def test_edges_and_caps_go_whole(self):
        got = self.paths()
        self.assertTrue(all(p in got for p in ('edges/main__r1.json', 'edges/r1__main.json')))
        self.store.set_caps('r1', [{'name': 'c', 'desc': 'd'}])
        self.assertIn('caps/r1.json', self.paths())

    def test_queue_wake_and_spool_only_for_own_agents(self):
        self.store.request_wake('r1', 'sid-r1')
        self.store.request_wake('main', 'sid-main')
        self.store.spool('sid-r1', {'id': '1-s', 'from': 'link', 'body': 'x', 'ts': 1.0})
        self.store.spool('sid-main', {'id': '2-s', 'from': 'link', 'body': 'x', 'ts': 1.0})
        got = self.paths()
        self.assertIn('queue/wake/r1.json', got)
        self.assertNotIn('queue/wake/main.json', got)
        self.assertIn('spool/sid-r1/1-s.json', got)
        self.assertNotIn('spool/sid-main/2-s.json', got)


class TestCheck(unittest.TestCase):

    def test_check_path(self):
        for ok in ('inbox/a/1-abc.json', 'archive/spool/s/1.json', 'projects.json',
                   'doorkeepers/OFFICE-PC__zcode.json'):
            self.assertTrue(sync.check_path(ok), ok)
        for bad in ('../x.json', '/abs.json', 'inbox\\a\\1.json', 'inbox/../a/1.json',
                    'inbox/a/x.txt', 'outbox/a/1.json', 'machine.json', '', None, 3):
            self.assertFalse(sync.check_path(bad), bad)

    def test_check_purge(self):
        for ok in ('archive/a/', 'outbox/a/', 'wakestate/'):
            self.assertTrue(sync.check_purge(ok), ok)
        for bad in ('archive/', 'agents/', 'archive/a', 'outbox/../x/', 'archive/a/../../', None):
            self.assertFalse(sync.check_purge(bad), bad)


class TestServeRemote(_Stores):

    def req(self, *over):
        """一条基准请求，依次并入 over 里的字典（'del' 是关键字，当不了关键字参数）。"""
        base = {'v': 1, 'machine': 'OFFICE-PC', 'now': 100.0, 'push': [], 'del': [],
                'purge': [], 'ack': {}, 'need': []}
        for mapping in over:
            base.update(mapping)
        return base

    def test_applies_purge_del_push_and_reports_listing(self):
        write_json(self.remote.root / 'archive' / 'old' / '1.json', {})
        write_json(self.remote.root / 'queue' / 'msgs' / '1-q.json', {'from': 'r1'})
        write_json(self.remote.root / 'agents' / 'r1.json', {'stale': True})
        resp = sync.serve_remote(self.remote, self.req({
            'push': [{'path': 'agents/r1.json', 'body': '{"name": "r1"}'}],
            'del': ['queue/msgs/1-q.json'], 'purge': ['archive/old/']}))
        self.assertTrue(resp['ok'])
        self.assertFalse((self.remote.root / 'archive' / 'old').exists())
        self.assertFalse((self.remote.root / 'queue' / 'msgs' / '1-q.json').exists())
        self.assertEqual(sync.hash_bytes(b'{"name": "r1"}'), resp['listing']['agents/r1.json'])
        self.assertTrue((self.remote.root / 'router.heartbeat').is_file())

    def test_pushed_inbox_file_already_archived_is_not_rewritten(self):
        write_json(self.remote.root / 'archive' / 'r1' / '1-r.json', {'id': '1-r'})
        resp = sync.serve_remote(self.remote, self.req(
            {'push': [{'path': 'inbox/r1/1-r.json', 'body': '{"id": "1-r"}'}]}))
        self.assertFalse((self.remote.root / 'inbox' / 'r1' / '1-r.json').exists())
        self.assertNotIn('inbox/r1/1-r.json', resp['listing'])

    def test_serve_remote_rejects_whole_round_on_one_bad_path(self):
        resp = sync.serve_remote(self.remote, self.req({'push': [
            {'path': 'agents/r1.json', 'body': '{"name": "r1"}'},
            {'path': '../evil.json', 'body': '{}'}]}))
        self.assertFalse(resp['ok'])
        self.assertFalse((self.remote.root / 'agents' / 'r1.json').exists())

    def test_put_carries_changed_active_files_and_needed_archives(self):
        write_json(self.remote.root / 'hb' / 'r1.json', {'last_seen': 5.0})
        write_json(self.remote.root / 'archive' / 'r1' / '9.json', {'id': '9'})
        resp = sync.serve_remote(self.remote, self.req(
            {'ack': {'hb/r1.json': 'stale'}, 'need': ['archive/r1/9.json']}))
        self.assertEqual([p['path'] for p in resp['put']], ['hb/r1.json', 'archive/r1/9.json'])

    def test_protocol_version_mismatch(self):
        resp = sync.serve_remote(self.remote, self.req({'v': 2}))
        self.assertEqual((resp['ok'], resp['error']), (False, '不认得的协议版本'))


class TestFixpoint(_Stores):

    def test_remote_message_reaches_center_and_local_inbox(self):
        from link import router
        self.remote.enqueue_msg('r1', 'hi')
        self.pump()
        # 对面入队的消息：中心镜像一份（对面归属的文件，中心不删对面那份）
        self.assertEqual(self.tree(self.center, 'queue/msgs'), self.tree(self.remote, 'queue/msgs'))
        router.run_once(self.center)              # 中心路由：投进 main 的收件箱、记待删
        self.assertEqual(self.tree(self.center, 'queue/msgs'), [])
        self.assertEqual(len(self.tree(self.center, 'inbox/main')), 1)
        self.pump()
        self.assertEqual(self.tree(self.remote, 'queue/msgs'), [])   # 对面那份按待删名单删掉

    def test_local_message_reaches_remote_inbox_and_archive_returns(self):
        from link import router
        self.center.enqueue_msg('main', 'yo')
        router.run_once(self.center)
        self.pump()
        self.assertEqual(self.tree(self.remote, 'inbox/r1'), self.tree(self.center, 'inbox/r1'))
        self.remote.poll_inbox('r1')              # 对面的 agent 读了：进对面的归档
        self.pump()
        self.assertEqual(self.tree(self.center, 'archive/r1'), self.tree(self.remote, 'archive/r1'))
        self.assertEqual(self.tree(self.center, 'inbox/r1'), [])   # 中心那份按消费判定删掉

    def test_remote_registration_comes_back_with_its_machine(self):
        from link import router
        self.remote.enqueue_reg('r2', 'sid-r2', machine='OFFICE-PC', harness='zcode')
        self.pump()
        router.run_once(self.center)
        self.pump()
        self.assertEqual(self.center.agent('r2')['machine'], 'OFFICE-PC')
        self.assertEqual(self.remote.agent('r2')['machine'], 'OFFICE-PC')   # 镜像回到对面
```

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_sync.py -q`
Expected: 全部 ERROR（`link.sync` 不在）。

- [ ] **Step 3: 实现 Task 7 这一半**。`validate_request` 用 `\A…\Z` 的正则校验每一段。写文件统一走模块内的 `_write_body(root, path, body)`（临时文件＋`os.replace`，父目录按需建）。`serve_remote` 里对 `push` 的每一条先过 `check_path`（在 `validate_request` 里已经整份查过）。`pump` 用到的 `Center` 与 `DirectTransport` 在 Task 8 实现——所以 `TestFixpoint` 与 `_Stores.pump` 这一步先跳过（`@unittest.skip('Task 8')`），Task 8 去掉。

- [ ] **Step 4: 跑通本任务的测试**

Run: `pytest tests/test_sync.py -q`
Expected: 除 `TestFixpoint` 跳过以外全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add link/sync.py tests/test_sync.py
git commit -m "feat(rh): 对账式同步（一）——归属表、路径校验、清单哈希、对面侧应答"
```

---

### Task 8: 同步引擎（二）——中心侧对账、时钟差、消费判定、中心赢

> **执行期修订（2026-12-04，依 Task 5 真机实测；本块优先于下文原字）**
>
> 对面的 sshd 上**标准输入不可用**（spec §9）。`SshTransport` 不再往标准输入写请求：
> - `SshTransport(rec: dict, remote_port=None)`；`remote_port` 缺省 `20000 + zlib.crc32(rec['machine'].encode('ascii')) % 20000`。
> - `exchange(request, timeout) -> dict`：`body = json.dumps(request, ensure_ascii=True).encode('ascii')` → `with FileServer() as fs: fs.add('req.json', body)` → `run_tunnel_ssh(host=rec['host'], port=rec.get('port'), key=rec.get('key'), remote_port=self.remote_port, center_port=fs.port, command=remote.sync_command(rec['python'], rec['cli'], rec['machine'], 'http://127.0.0.1:%d/%s' % (self.remote_port, fs.url_path('req.json'))), timeout=timeout)`；退出码非 0 抛 `SshError(clean_stderr(stderr) or '对面的 sync 命令失败')`；stderr 含 `forwarding failed` → `self.remote_port += 1` 后原地再试一次；标准输出的第一行 `json.loads`。`FileServer`、`run_tunnel_ssh`、`clean_stderr`、`sync_command` 的 `url` 参数都来自 Task 6。
> - 测试 `test_ssh_transport_parses_first_line` 改成：patch `link.remote.run_tunnel_ssh`，用 `call_args.kwargs['command']` 里的 URL 真去本机的 `FileServer` 取请求体（`urllib.request.urlopen`，只连 `127.0.0.1`）核对等于 `{'v': 1}`，回 `(0, '{"ok": true, …}\n', '')`；断言 `remote_port`／`center_port` 关键字传了、没有 `stdin`；再加一条：stderr 含 `forwarding failed` 时 `remote_port` 加一重试一次。`test_sync_subcommand…` 那两条在 Task 9 里改。
>
> **评审后的第二条修订（2026-12-04；本段优先于上面与下文）**：①`apply_response` 的顺序改为 校验 → **时钟差** → put（并入心跳用刚算出的 `offset`）→ 新清单 → 消费 → 镜像删除 → 划掉名单（原文「先并入心跳再算时钟差」是缺陷：首轮用缺省的 0 并入，对面时钟偏两分钟时巡检会误判空闲）；②`wall` 是**应答到达时**的中心时间（`Center.cycle()` 在 exchange 之后取 `wall_end` 再传），公式保持 `sample = (wall − rtt / 2) − response['now']`（原文的 `wall` 取在 exchange 之前，与这个公式配起来每个样本偏 −rtt）；③消费候选对「`pushed` ∪ 旧清单」**整体**过「中心归属且可消费」的过滤（原文只写了旧清单那半边，被推的非消费文件瞬态缺席时会把中心正本删掉）；④状态落盘走 `machines.merge_sync_state(store, machine, state) -> dict`（`sync/` 锁内读改写：`pending_del`／`pending_purge` 取内存态与文件态的并集、去重保序，其余字段取内存态；返回合并后的状态），`Center.cycle()` 成功时调它并把 `self.state` 换成合并结果——否则一轮对账期间 router 经接线排进文件的待删会被整份覆盖掉。

**Files:**
- Modify: `link/sync.py`、`link/machines.py`（加 `queue_del`、`note_deleted`）、`link/store.py`（`resend_request`、`clear_wake_state` 记待删）、`link/router.py:154-166`（`_handle_one` 处理完记待删）、`link/wake.py:55-93`（`sweep` 清零时记待删）
- Test: `tests/test_sync.py`（追加、去掉跳过）、`tests/test_machines.py`（追加两条）

**Interfaces:**
- Consumes: Task 7 全部；Task 4 的 `machines.sync_state`／`set_sync_state`／`queue_purge`。`sync.SshError` 就是 `remote.SshError`（`sync.py` 里 `from link.remote import SshError` 转出口，测试与调用方只认 `sync.SshError`）。
- Produces（`link/machines.py` 追加）:
  - `queue_del(store, machine, paths: list[str]) -> None`——并进 `pending_del`（去重）
  - `note_deleted(store, path: str) -> None`——中心删掉了一个文件之后调：`sync/` 里每份状态的上次清单含有这个路径的，就把路径记进那份的 `pending_del`；`sync/` 目录里没有文件直接返回
- Produces（`link/sync.py` 追加）:
  - `center_path(machine: str, path: str) -> str`——对面的路径在中心落在哪：`projects.json` → `machines/<机器>/projects.json`，其余原样
  - `build_request(store, machine, state: dict, wall: float) -> dict`——`push`＝中心归属里这台机器该有、而 `state['listing']` 里没有或哈希对不上的；`del`＝`state['pending_del']` ∪ 上次清单里属于中心归属、中心此刻已没有的路径；`purge`＝`state['pending_purge']`；`ack`＝中心此刻持有的活跃对面归属文件（经 `center_path`）的哈希；`need`＝上次清单里的归档路径中中心没有的
  - `apply_response(store, machine, state: dict, response: dict, pushed: dict[str, str], wall: float, rtt: float) -> dict`——返回新的状态字典（不落盘）。校验不过抛 `ValueError`（调用方按失败算、什么都不写）。做这些事，按序：
    1. `put` 逐条：路径在 `pending_del` 里或落在 `pending_purge` 之下的不收；`hb/<名字>.json` 并入 `agents/<名字>.json` 的 `last_seen`／`last_poll`（对面的时间戳加 `offset`，记录不在就跳过；文件照留）；`projects.json` 存到 `center_path`；其余按 `center_path` 落盘
    2. 时钟差：`sample = (wall − rtt / 2) − response['now']`；`best_rtt` 为空或 `rtt < best_rtt` 时 `offset = sample`、`best_rtt = rtt`
    3. 新清单＝`response['listing']`
    4. 消费：中心归属、可消费的路径 `p`，`pushed` 或旧清单里有、新清单里没有、中心此刻的哈希等于当时那个 → 删中心那份
    5. 镜像删除：中心持有、属于对面归属（活跃或归档）的路径，新清单里没有 → 删中心那份
    6. `pending_del`／`pending_purge` 里新清单已经不含的划掉；`last_ok = wall`；`failures = 0`
  - `merge_heartbeat(store, name: str, hb: dict, offset: float) -> None`
  - `classify_failure(exc_or_text) -> str`——超时 → `'超时'`；stderr 含 `Permission denied` → `'认证失败'`；含 `Host key verification failed` → `'host key 对不上'`；含 `Connection refused`／`Connection timed out`／`Connection reset` → `'连接被拒'`；应答 `ok` 为假且 `error` 含「协议」→ `'对面的 link 版本旧，删掉重新新建'`，别的 `ok` 为假 → `'对面回的错误：' + error`；其余给 stderr（或异常文字）的首行
  - `class DirectTransport`——`DirectTransport(remote_store)`；`exchange(request, timeout=None) -> dict` 直接调 `serve_remote`（测试与假 ssh 用）
  - `class SshTransport`——`SshTransport(rec: dict)`（机器记录）；`exchange(request, timeout) -> dict`：`remote.run_ssh(host=rec['host'], port=rec.get('port'), key=rec.get('key'), command=remote.sync_command(rec['python'], rec['cli'], rec['machine']), stdin=一行 JSON 的 UTF-8 字节, timeout=timeout)`；退出码非 0 抛 `SshError(stderr 首行)`；标准输出的第一行 `json.loads`
  - `class Center`——`Center(store, machine, transport, clock=time.monotonic, wall=time.time)`；`.state`（启动时 `machines.sync_state`）；`.cycle() -> bool`：起一轮，成功就把新状态 `set_sync_state`（其中 `last_ok=wall`）、`update_sync(sync='online', reason=None, last_sync=wall, clock_offset=offset)`，返回「这一轮有没有改动」（推送、删除、落盘、消费、镜像删除、划掉名单任一非空）；失败抛 `SshError`／`ValueError`
  - `due(store, machine, state) -> bool`——`build_request` 里 `push`／`del`／`purge` 任一非空
- Produces（接线）: `Store.resend_request(rid)` 对非本机机器的请求改完名后 `machines.queue_del(store, machine, ['requests/claimed/<rid>.json'])`；`Store.clear_wake_state(name)` 删掉了文件就 `machines.note_deleted(store, 'wakestate/<name>.json')`；`router._handle_one` 在 `_delete` 之前，`subdir` 是 `msgs`／`regs`／`caps` 时 `machines.note_deleted(store, 'queue/%s/%s' % (subdir, path.name))`。

- [ ] **Step 1: 写失败测试**（`tests/test_sync.py` 追加；`TestFixpoint` 去掉跳过）

```python
class _Via:
    """把 exchange 换成给定函数的传输（测试里制造丢应答、抢读、时钟偏）。"""

    def __init__(self, fn):
        self.exchange = fn


class TestCenter(_Stores):

    def setUp(self):
        super().setUp()
        self.c = sync.Center(self.center, 'OFFICE-PC', sync.DirectTransport(self.remote))

    def test_lost_response_does_not_redeliver_consumed_inbox_file(self):
        self.center.deliver('r1', {'id': '1-r', 'from': 'main', 'body': 'x', 'ts': 1.0})
        direct = sync.DirectTransport(self.remote)

        def drop_once(request, timeout=None):
            direct.exchange(request)             # 对面已经应用了推送……
            raise sync.SshError('超时')            # ……应答没回来
        self.c.transport = _Via(drop_once)
        with self.assertRaises(sync.SshError):
            self.c.cycle()
        self.assertEqual(self.tree(self.remote, 'inbox/r1'), ['1-r.json'])
        self.remote.poll_inbox('r1')              # 断线期间对面把信读了
        self.pump()
        self.assertEqual(self.tree(self.center, 'archive/r1'), ['1-r.json'])
        self.assertEqual(self.tree(self.remote, 'archive/r1'), ['1-r.json'])
        self.assertEqual((self.tree(self.center, 'inbox/r1'), self.tree(self.remote, 'inbox/r1')),
                         ([], []))

    def test_file_consumed_within_push_cycle_is_not_pushed_again(self):
        self.center.deliver('r1', {'id': '2-r', 'from': 'main', 'body': 'x', 'ts': 1.0})

        def eat_then_list(request, timeout=None):
            resp = sync.serve_remote(self.remote, request)
            self.remote.poll_inbox('r1')          # 推过去的那一轮里就读完了：清单里已经没有它
            resp['listing'] = sync.listing_hashes(self.remote, sync.remote_paths(self.remote))
            return resp
        self.c.transport = _Via(eat_then_list)
        self.assertTrue(self.c.cycle())
        self.assertEqual((self.tree(self.center, 'inbox/r1'), self.tree(self.remote, 'archive/r1')),
                         ([], ['2-r.json']))
        self.assertFalse(self.c.cycle())          # 下一轮没有东西可推

    def test_clock_offset_corrects_merged_heartbeat(self):
        direct = sync.DirectTransport(self.remote)

        def ahead(request, timeout=None):        # 对面时钟快 120 秒
            resp = direct.exchange(request)
            resp['now'] += 120.0
            return resp
        self.c.transport = _Via(ahead)
        self.c.cycle()
        self.assertAlmostEqual(self.c.state['offset'], -120.0, delta=5.0)
        self.remote.heartbeat('r1')               # 对面写的心跳带着对面时钟
        hb = self.remote.hb_dir / 'r1.json'
        rec_hb = json.loads(hb.read_text(encoding='utf-8'))
        write_json(hb, {k: v + 120.0 for k, v in rec_hb.items()})
        self.c.cycle()
        last_seen = self.center.agent('r1')['last_seen']
        self.assertLess(abs(last_seen - now()), 5.0)      # 修正后落在中心时钟附近，不是「未来」

    def test_center_wins_pending_del_and_purge(self):
        self.remote.enqueue_msg('r1', 'queued')
        self.pump()
        name = self.tree(self.center, 'queue/msgs')[0]
        (self.center.root / 'queue' / 'msgs' / name).unlink()      # 中心先删了自己那份
        machines.note_deleted(self.center, 'queue/msgs/' + name)
        machines.queue_purge(self.center, 'OFFICE-PC', ['archive/r1/'])
        write_json(self.remote.root / 'archive' / 'r1' / 'z.json', {'id': 'z'})
        req = sync.build_request(self.center, 'OFFICE-PC',
                                 machines.sync_state(self.center, 'OFFICE-PC'), 1.0)
        self.assertEqual((req['del'], req['purge']), (['queue/msgs/' + name], ['archive/r1/']))
        self.pump()
        self.assertFalse((self.remote.root / 'queue' / 'msgs' / name).exists())
        self.assertFalse((self.remote.root / 'archive' / 'r1').exists())
        state = machines.sync_state(self.center, 'OFFICE-PC')
        self.assertEqual((state['pending_del'], state['pending_purge']), ([], []))

    def test_stale_put_on_pending_del_is_not_accepted(self):
        machines.queue_del(self.center, 'OFFICE-PC', ['queue/msgs/1-x.json'])
        state = machines.sync_state(self.center, 'OFFICE-PC')
        resp = {'ok': True, 'machine': 'OFFICE-PC', 'now': 1.0, 'put': [
            {'path': 'queue/msgs/1-x.json', 'body': '{"from": "r1"}'}], 'listing': {}}
        sync.apply_response(self.center, 'OFFICE-PC', state, resp, {}, 1.0, 0.1)
        self.assertFalse((self.center.root / 'queue' / 'msgs' / '1-x.json').exists())

    def test_bad_response_is_rejected_wholesale(self):
        state = machines.sync_state(self.center, 'OFFICE-PC')
        bad = {'ok': True, 'machine': 'OFFICE-PC', 'now': 1.0, 'put': [
            {'path': 'hb/r1.json', 'body': '{"last_seen": 1}'},
            {'path': 'agents/main.json', 'body': '{}'}],      # 中心归属的路径：对面不该推
            'listing': {}}
        with self.assertRaises(ValueError):
            sync.apply_response(self.center, 'OFFICE-PC', state, bad, {}, 1.0, 0.1)
        self.assertNotIn('last_seen', self.center.agent('r1'))   # 前面那条合法的也没落盘
        self.assertEqual(self.center.agent('main')['machine'], 'local')

    def test_classify_failure(self):
        cf = sync.classify_failure
        self.assertEqual(cf(sync.SshError('超时')), '超时')
        self.assertEqual(cf('ssh: Permission denied (password)'), '认证失败')
        self.assertEqual(cf('Host key verification failed.'), 'host key 对不上')
        self.assertEqual(cf('ssh: connect to host x port 22: Connection refused'), '连接被拒')
        self.assertEqual(cf({'ok': False, 'error': '不认得的协议版本'}),
                         '对面的 link 版本旧，删掉重新新建')
        self.assertEqual(cf({'ok': False, 'error': '路径不合法'}), '对面回的错误：路径不合法')

    def test_ssh_transport_parses_first_line(self):
        rec = dict(machines.get_machine(self.center, 'OFFICE-PC'),
                   python='C:/py/python.exe', cli='C:/l/cli.py')
        with mock.patch('link.remote.run_ssh', return_value=(
                0, '{"ok": true, "machine": "OFFICE-PC", "now": 1, "put": [], "listing": {}}\n', '')) as ssh:
            resp = sync.SshTransport(rec).exchange({'v': 1}, timeout=3.0)
        self.assertTrue(resp['ok'])
        self.assertEqual(ssh.call_args.kwargs['command'],
                         remote.sync_command('C:/py/python.exe', 'C:/l/cli.py', 'OFFICE-PC'))
        self.assertEqual(json.loads(ssh.call_args.kwargs['stdin'].decode('utf-8')), {'v': 1})
        self.assertEqual(ssh.call_args.kwargs['timeout'], 3.0)
```

`tests/test_machines.py` 追加：

```python
    def test_note_deleted_marks_every_listing_that_had_it(self):
        machines.set_sync_state(self.store, 'OFFICE-PC',
                                dict(machines.sync_state(self.store, 'OFFICE-PC'),
                                     listing={'queue/msgs/1.json': 'h'}))
        machines.note_deleted(self.store, 'queue/msgs/1.json')
        machines.note_deleted(self.store, 'queue/msgs/2.json')   # 没人清单里有：不动
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_del'],
                         ['queue/msgs/1.json'])
        machines.queue_del(self.store, 'OFFICE-PC', ['queue/msgs/1.json', 'queue/msgs/3.json'])
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_del'],
                         ['queue/msgs/1.json', 'queue/msgs/3.json'])
```

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_sync.py tests/test_machines.py -q`
Expected: `TestCenter` 全部 ERROR，`TestFixpoint` 的跳过去掉后 ERROR；machines 那条 FAIL。

- [ ] **Step 3: 实现**。`apply_response` 里判「中心此刻的哈希等于当时那个」用 `pushed.get(p)`，没有再取旧清单的哈希。`SshTransport.exchange` 以关键字参数调 `remote.run_ssh(host=…, port=…, key=…, command=…, stdin=…, timeout=…)`。`Center.cycle()` 的失败处理留给 Task 9 的线程（本任务里 `cycle()` 只负责抛）。

- [ ] **Step 4: 跑通**

Run: `pytest tests/test_sync.py tests/test_machines.py tests/test_store.py tests/test_router.py tests/test_wake.py -q`
Expected: `0 failed`。

- [ ] **Step 5: 全量**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`。

- [ ] **Step 6: Commit**

```bash
git add link/sync.py link/machines.py link/store.py link/router.py link/wake.py tests/test_sync.py tests/test_machines.py
git commit -m "feat(rh): 对账式同步（二）——中心侧推送/消费/镜像删除、中心赢的待删名单、心跳并入与时钟差"
```

---

### Task 9: 挂进 router、节奏、`sync`／`sync-probe` 子命令

> **执行期修订（2026-12-04，依 Task 5 真机实测；本块优先于下文原字）**
>
> - 子命令 `sync --machine <名> --url <http://127.0.0.1:端口/令牌/req.json>`（两个参数都必填；会话侧／ssh 侧，不进 `operator_cmds`）：不是对面、或 `machine_token()` 不等于 `--machine` → stderr「只有那台机器能跑 sync」退出 2（不变）；否则 `urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=60).read()` 取请求的 UTF-8 字节 → `json.loads` → `serve_remote` → `print(json.dumps(应答, ensure_ascii=True))`。**必须用带 `ProxyHandler({})` 的 opener**（spec §9：对面配着系统代理，Windows 上的 Python 会把连 `127.0.0.1` 的请求也发给代理）；加一根钉子：`inspect.getsource` 里含 `ProxyHandler({})`，或 patch `urllib.request.urlopen` 保证它**没被**调用而 `build_opener` 被调了。**不再读标准输入**（取不到请求 → stderr 一句原因、退出 1）。
> - `remote.sync_command(py, cli, machine, url=None)`：`quote_cmd([py, cli, 'sync', '--machine', machine])`，给了 `url` 再接 `' --url ' + url`。
> - `cli.main()` 开头：把 `sys.stdout`／`sys.stderr` 重新配置成 UTF-8（`stream.reconfigure(encoding='utf-8')`；对象没有 `reconfigure`、或已经关闭就跳过）——远端命令里 link 自己打印的中文（`hooks on` 的提示等）才不会被中心当成 GBK 解坏。现有 `_run` 测试夹具把 stdout 换成了 `StringIO`（没有 `reconfigure`），所以必须带 `hasattr` 判断。
> - 测试：`test_sync_subcommand_answers_one_line` 改成 patch `urllib.request.urlopen`（回一个 `read()` 给请求体字节的假对象），`self._run(['sync', '--machine', 'OFFICE-PC', '--url', 'http://127.0.0.1:20001/t/req.json'])`，断言只输出一行、`out.isascii()`；`test_sync_refused_on_center_or_other_machine` 的命令行补上 `--url`；加一条 `test_sync_without_url_or_unreachable_fails`（没有 `--url` 退出 2；`urlopen` 抛 `URLError` 退出 1、stderr 有原因）。
> - 节奏常数不动（实测一轮 `echo` 0.63 秒、PowerShell 0.97 秒，spec §9 的 S2）。
> - **Task 8 评审带来的四条（随本任务做）**：①`router._handle_one` 里 `machines.note_deleted(...)` 的调用包一层 `try/except OSError`（它抛错不许逃出 `_handle_one`，否则已认领的文件滞留 `processing/`）；②`SshTransport` 的换端口重试只在 `rc != 0` 且 stderr 含 `forwarding failed` 时做（OpenSSH 对转发失败默认只是警告、命令照跑，成功的一轮不该重跑）；③`due()` 只看 `push`／`del`／`purge`——只有归档等着回中心（`need`）时不触轮，由周期轮兜底，节奏不变；④Task 6 评审留下的 Minor：`ensure_python` 在 `python` 已有时返回 `dict(info)`（新字典）；无 Python 时「先建目录」那条 `run_ssh` 的退出码要核（非 0 抛 `SshError`）；`PY_FETCH_CODE` 的下载超时用 `fetch_file` 的 `timeout` 形参（格式化注入）；`FileServer.do_GET` 遍历 `list(server._files.items())`；`_FakeSsh` 的裸 PowerShell 守卫扩到 `Expand-Archive`／`WriteAllText`／`Get-FileHash`；fetch 链测试里连本机 `FileServer` 的 `urlopen` 一律改用禁代理的 opener（中心也配着不放 `127.*` 例外的系统代理——Task 8 的实现者实测裸 `urlopen` 连 `127.0.0.1` 被拒）。

**Files:**
- Modify: `link/sync.py`（`next_delay`、`SyncThread`、`Supervisor`、`LINK_MODULES`）、`link/router.py:247-290`（`serve()` 挂总管）、`link/cli.py:958-末`（`main` 两个子命令与分发）
- Test: `tests/test_sync.py`（追加）、`tests/test_cli.py`（追加）、`tests/test_router.py`（追加一条）

**Interfaces:**
- Consumes: Task 8 的 `Center`、`due`、`classify_failure`、`SshTransport`；Task 6 的 `remote.sync_command`。
- Produces（`link/sync.py`）:
  - 节奏常数（值见 Global Constraints）：`PUSH_CHECK`、`MIN_CYCLE`、`ACTIVE_INTERVAL`、`IDLE_INTERVAL`、`ACTIVE_WINDOW`、`CYCLE_TIMEOUT`、`BACKOFF`、`CLOCK_WARN`
  - `next_delay(state: dict, now: float, last_cycle: float | None, last_change: float | None) -> float`——从没成功过（`last_ok` 为空且没失败）给 0；失败过给 `BACKOFF[min(failures, 5) − 1]`；两个方向最近 `ACTIVE_WINDOW` 内有过变化给 `ACTIVE_INTERVAL`，否则 `IDLE_INTERVAL`；再减掉离上一轮已经过去的时间，最小 0
  - `SyncThread(store, machine, clock=time.monotonic, wall=time.time, sleep=time.sleep, transport=None)`——守护线程；`.start()`／`.stop()`／`.run_once_if_ready() -> bool`。`run_once_if_ready`：读机器记录，`phase` 不是 `ready` 或钩子没装就返回 False、什么都不写；合格就跑一轮——成功 `update_sync(sync='online', reason=None, last_sync=…, clock_offset=…)`，失败把状态里的 `failures` 加一并 `update_sync(sync='offline', reason=classify_failure(e))`；机器记录里的 `last_sync` 就是状态里的 `last_ok`（同一个中心时钟）。`stop()` 能打断等待；`transport` 缺省 `SshTransport(机器记录)`（测试必须注入，不许连真 ssh）
  - `Supervisor(store, sleep=time.sleep, transport_factory=None)`——`.start() -> threading.Thread`（守护线程，每 2 秒 `rescan()` 一次）、`.rescan()`、`.stop()`、`.threads: dict[str, SyncThread]`；`rescan`：`phase == 'ready'` 且钩子已装的机器各起一个 `SyncThread`（传输由 `transport_factory(机器记录)` 造，缺省 `SshTransport`），其余的 `stop()` 并从 `threads` 里摘掉
  - `LINK_MODULES = ('ported', 'dept', 'store', 'wake', 'ask', 'ops', 'machines', 'remote', 'sync', 'router', 'cli', 'ui')`——`sync-probe` 要 import 的模块（桥那一族不在对面跑，不列）
- Produces（`link/cli.py`）: 子命令 `sync --machine <名>`（会话侧／ssh 侧，不进 `operator_cmds`）：不是对面、或 `machine_token()` 不等于 `--machine` → stderr「只有那台机器能跑 sync」退出 2；否则 `sys.stdin.readline()` 一行请求 → 打印一行 `json.dumps(serve_remote(...), ensure_ascii=False)`。子命令 `sync-probe`：逐个 `importlib.import_module('link.' + 名)`，全部成功打印 `LINK_SYNC_PROBE machine=<machine_token() 或 local> python=<主.次>`，任一失败把模块名与异常打印到 stderr、退出 1。
- Produces（`link/router.py`）: `serve()` 在 `_mount` 之后 `syncer = sync.Supervisor(store)`、`syncer.start()`，`finally` 里 `syncer.stop()`（在网关与桥之前停）。`sync` 在这里才 import（钩子热路径不付重链）。

- [ ] **Step 1: 写失败测试**

`tests/test_sync.py` 追加：

```python
class TestPacing(unittest.TestCase):

    def test_next_delay(self):
        nd = sync.next_delay
        self.assertEqual(nd({'failures': 0, 'last_ok': None}, 100.0, None, None), 0.0)
        self.assertEqual(nd({'failures': 1, 'last_ok': 1.0}, 100.0, 100.0, None), 5.0)
        self.assertEqual(nd({'failures': 3, 'last_ok': 1.0}, 100.0, 100.0, None), 20.0)
        self.assertEqual(nd({'failures': 9, 'last_ok': 1.0}, 100.0, 100.0, None), 60.0)
        self.assertEqual(nd({'failures': 0, 'last_ok': 1.0}, 200.0, 199.5, 195.0), 2.5)
        self.assertEqual(nd({'failures': 0, 'last_ok': 1.0}, 400.0, 399.0, 10.0), 14.0)
```

`tests/test_cli.py` 追加（放 `_CliTestBase` 的某个子类里）：

```python
    def test_sync_subcommand_answers_one_line(self):
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        req = {'v': 1, 'machine': 'OFFICE-PC', 'now': 1.0, 'push': [], 'del': [],
               'purge': [], 'ack': {}, 'need': []}
        with mock.patch('sys.stdin', io.StringIO(json.dumps(req) + '\n')):
            rc, out, _err = self._run(['sync', '--machine', 'OFFICE-PC'])
        resp = json.loads(out)
        self.assertEqual((rc, resp['ok'], resp['machine']), (0, True, 'OFFICE-PC'))
        self.assertNotIn('\n', out.rstrip('\n'))

    def test_sync_refused_on_center_or_other_machine(self):
        rc, _out, _err = self._run(['sync', '--machine', 'OFFICE-PC'])
        self.assertEqual(rc, 2)
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        rc, _out, _err = self._run(['sync', '--machine', 'HOME-PC'])
        self.assertEqual(rc, 2)
```

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_sync.py tests/test_cli.py -q -k "Pacing or sync_subcommand or sync_refused"`
Expected: 全部 FAIL／ERROR。

- [ ] **Step 3: 实现 `next_delay`、`SyncThread`、`Supervisor`**。`SyncThread.run()` 的骨架：`while not stopped: if not self.run_once_if_ready(): break`。`run_once_if_ready` 在记录合格时先看 `due()` 与 `MIN_CYCLE`：该跑就跑一轮并返回 True；不该跑就 `sleep(min(PUSH_CHECK, next_delay 给的秒数))`、同样返回 True。每轮新起一个 `Center`（状态从盘上读，线程不攒状态）；`except (SshError, ValueError, OSError) as e:` 记失败，其它异常照旧往上抛（线程死掉比带着错状态继续跑安全）。

`tests/test_sync.py` 再追加线程与总管的测试（文件头补 `import threading`、`import time`）：

```python
class _Sleeper:
    """替掉 time.sleep：最多等 50 毫秒就回来看一眼，stop() 一调就醒——测试不真等。"""

    def __init__(self):
        self.event = threading.Event()

    def __call__(self, seconds):
        self.event.wait(min(seconds, 0.05))

    def stop(self):
        self.event.set()


class _DeadTransport:

    def __init__(self, message):
        self.message = message

    def exchange(self, request, timeout=None):
        raise sync.SshError(self.message)


def wait_sync(store, machine, wanted, timeout=5.0):
    """等到机器记录的 sync 变成 wanted（最多 timeout 秒）；返回等没等到。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if machines.get_machine(store, machine)['sync'] == wanted:
            return True
        time.sleep(0.01)
    return False


class TestSyncThread(_Stores):

    def ready(self, phase='ready', hooks=True):
        machines.update_machine(self.center, 'OFFICE-PC', phase=phase, hooks_installed=hooks)

    def test_thread_marks_online_and_exits_when_not_ready(self):
        self.ready()
        t = sync.SyncThread(self.center, 'OFFICE-PC', sleep=_Sleeper(),
                            transport=sync.DirectTransport(self.remote))
        t.start()
        self.assertTrue(wait_sync(self.center, 'OFFICE-PC', 'online'))
        machines.update_machine(self.center, 'OFFICE-PC', phase='idle')   # 不再是 ready：自己退出
        t.join(5)
        self.assertFalse(t.is_alive())

    def test_thread_records_offline_reason(self):
        self.ready()
        sleeper = _Sleeper()
        t = sync.SyncThread(self.center, 'OFFICE-PC', sleep=sleeper,
                            transport=_DeadTransport('ssh: Permission denied'))
        t.start()
        self.assertTrue(wait_sync(self.center, 'OFFICE-PC', 'offline'))
        t.stop()
        sleeper.stop()
        t.join(5)
        rec = machines.get_machine(self.center, 'OFFICE-PC')
        self.assertEqual((rec['sync'], rec['reason']), ('offline', '认证失败'))

    def test_unready_machine_runs_nothing(self):
        self.ready(phase='idle')
        t = sync.SyncThread(self.center, 'OFFICE-PC', sleep=_Sleeper(),
                            transport=sync.DirectTransport(self.remote))
        self.assertFalse(t.run_once_if_ready())
        self.assertEqual(machines.get_machine(self.center, 'OFFICE-PC')['sync'], 'none')

    def test_supervisor_spawns_only_ready_machines_and_stops_on_request(self):
        self.ready()
        sup = sync.Supervisor(self.center, sleep=_Sleeper(),
                              transport_factory=lambda rec: sync.DirectTransport(self.remote))
        sup.start()
        sup.rescan()                                  # 不等 2 秒：直接扫一次
        self.assertEqual(sorted(sup.threads), ['OFFICE-PC'])
        self.assertTrue(wait_sync(self.center, 'OFFICE-PC', 'online'))
        machines.update_machine(self.center, 'OFFICE-PC', phase='idle')
        sup.rescan()
        self.assertEqual(sup.threads, {})
        sup.stop()
```

- [ ] **Step 4: `router.serve` 挂总管的测试**（`tests/test_router.py` 追加一条，patch 手法照该文件现有 `serve()` 用例——假 `Supervisor` 记下 `start`／`stop` 各被调一次，serve 因停止标记退出时 `stop` 必须调到）。

- [ ] **Step 5: 全量跑通**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`。

- [ ] **Step 6: Commit**

```bash
git add link/sync.py link/router.py link/cli.py tests/test_sync.py tests/test_cli.py tests/test_router.py
git commit -m "feat(rh): 同步线程与总管挂进 router；节奏 0.5/1/3/15 秒、退避到 60 秒；sync 与 sync-probe 子命令"
```

---

### Task 10: 新建 harness——请求校验、流程线程、贴话之一、`doorkeeper-join`

**Files:**
- Create: `link/flows.py`
- Modify: `link/ops.py:315-345`（`request_harness` 重写，加 `harness_cancel`／`harness_retry`）；`link/wake.py:396-434, 473-495`（去掉 harness 待办段，模板换新）；`link/cli.py:45-48, 136-146, 402-422, 984-987`（开场白判定、`doorkeeper-join`）；`link/store.py:782-818, 820-830`（`claim_requests`／`claimable_requests` 只认 agent／archive；加 `update_request`、`request_any`）；`link/remote.py`（加 `key_has_passphrase`）
- Test: `tests/test_flows.py`（新）、`tests/test_ops.py`（`request_harness` 两条旧用例改写）、`tests/test_wake.py::test_render_jobs_harness_block_and_opening_prompt_harness_template`、`tests/test_cli.py`（约 918 行开场白 harness 版、`test_doorkeeper_join_*` 三条）、`tests/test_store.py::test_claim_requests_filters_by_harness`

**Interfaces:**
- Consumes: Task 4 的 `machines.*`、`remote.probe`／`test_login`／`pop_key_deploy`；Task 6 的 `remote.install_remote`／`uninstall_remote`；Task 9 的 `machines.update_sync` 写的 `last_sync`。
- Produces（`link/ops.py`）:
  - `HARNESS_TYPES = ('zcode',)`
  - `request_harness(store, machine, harness, host=None, port=None, key=None) -> dict`——`machine` 是 `'local'`、`'new'` 或已有机器的机器名；`key` 是私钥文件路径（`None`＝ssh 默认那把）。校验不过抛 `Invalid`、什么都不写：
    - `harness` 不在 `HARNESS_TYPES` → `'暂不支持这种 harness：只支持 zcode'`
    - `'local'`：本机已有这种 harness（agent 记录 ∪ 本机登记 `doorkeepers/<harness>.json` ∪ 在途的建 harness 请求里 `machine` 是 `'local'` 的）→ `'本机已有 zcode，要先删除才能新建'`
    - `'new'`：`host` 空 → `'请填 ssh 目标'`；已有一条 `machine` 为 `None` 的建 harness 请求 → `'已有一台新电脑在连接，等它完成或取消'`
    - 已有机器：没有记录 → `'没有这台机器的记录'`；那台机器上已有这种 harness（同上三处，按机器名比对）→ `'那台电脑上已经有 zcode 了'`
  - 写下的记录：`{'kind': 'harness', 'machine': <机器名或 None>, 'harness', 'token': token_urlsafe(24), 'host', 'port', 'key', 'step': 'paste'（本机）或 'key'（对面）, 'note': ''}`；`host`／`port`／`key` 缺了取机器记录里的
  - `harness_cancel(store, rid) -> bool`、`harness_retry(store, rid) -> bool`——都先确认 `request_any(rid)` 是 `kind=harness` 且在途；cancel 调 `flows.cancel`，retry 清掉 `failed` 后调 `flows.start_create`
- Produces（`link/store.py`）:
  - `_request_claimable_by(rec, dept)`＝`rec.get('kind') in ('agent', 'archive') and dept.dept_of_record(rec) == dept`（建与删 harness 的请求不再被闸门当成待办）
  - `request_any(rid) -> dict | None`——pending 与 claimed 里找
  - `update_request(rid, **fields) -> dict | None`——持 `locked(self.requests_dir)` 整份读改写、原地原子替换（文件不动窝）；记录的 `kind` 不是 `harness`／`harness-delete` 抛 `ValueError`；找不到给 `None`
- Produces（`link/wake.py`）:
  - `opening_prompt_harness(label, machine, harness, token, py, cli) -> str`（逐字模板见 Step 3）
  - `_job_blocks` 删掉 `kind == 'harness'` 那一支（认不出的 kind 整块跳过：只剩一条建 harness 请求时 `render_jobs` 给「有 0 项操作待执行」）
- Produces（`link/cli.py`）: `OPENING_HARNESS_MARK = '部门的守护会话。'`；`doorkeeper-join` 的参数改成 `--machine`（必填）、`--harness`（必填）、`--token`（必填）：扫 `pending_requests() + claimed_requests()`，`kind == 'harness'` 且 `harness`、`dept.norm_machine(rec.get('machine'))`、`token` 三样都对上才 `set_harness_doorkeeper(dept_id(machine, harness), sid)`、`consume_request(rid)`、打印「已登记守护会话（部门 <部门 ID>）。」退出 0；对不上 stderr「错误：部门或令牌对不上（没有待登记的建 harness 请求）」退出 1，什么都不写
- Produces（`link/remote.py`）: `key_has_passphrase(key_path: str) -> bool`——`ssh-keygen -y -P "" -f <key>` 退出码非 0 即有口令
- Produces（`link/flows.py`）:
  - `CREATE_STEPS = ('key', 'deploy', 'sync', 'paste', 'join')`；`STEP_LABELS = {'key': '连接', 'deploy': '部署', 'sync': '同步', 'paste': '贴话', 'join': '就位'}`；`KEY_WAIT = 600.0`、`KEY_POLL = 2.0`
  - `machine_label(machine) -> str`——`'local'` 给 `ops.this_machine()`，别的原样
  - `hook_paths_for(store, machine) -> tuple[str, str]`——本机取 `remote.hook_paths()`（没有就抛 `RuntimeError('本机还没安装 link：在仓库里运行 install')`），对面取机器记录的 `python`、`cli`
  - `opening_text(store, machine, harness, token) -> str`——`wake.opening_prompt_harness(machine_label(machine), machine, harness, token, *hook_paths_for(store, machine))`
  - `set_step(store, rid, step, note='')`、`fail(store, rid, step, note)`——都走 `update_request`；`fail` 另写 `failed=<step>`，`set_step` 把 `failed` 去掉
  - `start_create(store, rid, deps=None) -> threading.Thread`——起守护线程 `link-harness-create-<rid>` 跑 `run_create`，异常只记日志
  - `run_create(store, rid, deps=None) -> str`——返回停在的那一步（`'paste'` 或 `'failed'`；请求中途没了给 `'gone'`）。`deps` 是可注入的依赖字典，键与缺省值：`test_login=remote.test_login`、`pop_key_deploy=remote.pop_key_deploy`、`probe=remote.probe`、`install_remote=remote.install_remote`、`uninstall_remote=remote.uninstall_remote`、`new_key=remote.new_key`、`key_has_passphrase=remote.key_has_passphrase`、`sleep=time.sleep`、`now=time.time`。步骤：
    1. `rec = request_any(rid)`；本机（`norm_machine(rec['machine']) == 'local'`）→ `set_step(rid, 'paste')`，返回 `'paste'`
    2. 对面①连接。机器记录已是 `ready` 且钩子已装（重试从③接上）→ 直接跳到第 6 步。否则先定下密钥：`key` 没给时 `~/.ssh` 里有 `.pub` 就用第一把（`id_ed25519` 优先），一把都没有就 `deps.new_key()` 现建 `link_ed25519`，选定后 `update_request(rid, key=<私钥路径>)`。`deps.test_login(host, port, key)` 为假——`key_has_passphrase(key)` → `fail(rid, 'key', '这把密钥有口令，换一把或去掉口令')`；否则 `pop_key_deploy(host, port, read_pubkey(<密钥名>), title=host)` 弹窗，每 `KEY_POLL` 秒测一次免密，`KEY_WAIT` 秒仍不通 → `fail(rid, 'key', '窗口被关掉或密码没输对：点「再弹一次」')`
    3. 新机器（`rec['machine'] is None`）：`info = deps.probe(...)`（`SshError` → `fail(rid, 'key', str(e))`）→ `slug = machine_slug(info['computer'])` → `slug_problem(slug, host, ops.this_machine(), store)` 有就 `fail(rid, 'deploy', 那句话)` → 记录不在就 `new_machine_record(store, slug, host, port, key)` → `update_request(rid, machine=slug)`。连过的机器：`info` 同样探一次（部署要用）
    4. 那台机器上已有这种 harness（`ops.request_harness` 的同一条判据，不算本条）→ `fail(rid, 'deploy', '那台电脑上已经有 zcode 了')`
    5. 对面②部署：`set_step(rid, 'deploy')`；`deps.install_remote(store, machine, info=info)`（`SshError` → `fail(rid, 'deploy', str(e))`）
    6. 对面③同步：`set_step(rid, 'sync')`；等到机器记录 `last_sync` 不早于 `deployed_at`（每秒看一眼；`store.router_alive()` 为假时 note 写「router 不在线」，一直等，不超时）；请求没了就返回 `'gone'`
    7. `set_step(rid, 'paste')`，返回 `'paste'`
  - `cancel(store, rid, deps=None) -> bool`——请求是 `kind=harness` 才算：删请求；机器记录在且不是本机：`deps.uninstall_remote(store, machine)`（失败只记日志）、`update_machine(phase='idle', hooks_installed=False)`；返回 True

- [ ] **Step 1: 写失败测试** `tests/test_flows.py`

```python
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link import cli, flows, machines, ops, remote, wake
from link.store import Store

PROBE = {'computer': 'OFFICE-PC', 'userprofile': 'C:/Users/kang', 'python': 'C:/py/python.exe',
         'pyver': '3.12.9', 'config': 'C:/Users/kang/.zcode/cli/config.json'}


class _Flow(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        patcher = mock.patch('link.ops.this_machine', return_value='ZHUANZ')
        patcher.start()
        self.addCleanup(patcher.stop)

    def deps(self, **override):
        base = {'test_login': mock.Mock(return_value=True),
                'pop_key_deploy': mock.Mock(),
                'probe': mock.Mock(return_value=PROBE),
                'install_remote': mock.Mock(side_effect=self._installed),
                'uninstall_remote': mock.Mock(return_value=True),
                'new_key': mock.Mock(return_value='link_ed25519'),
                'key_has_passphrase': mock.Mock(return_value=False),
                'sleep': mock.Mock(), 'now': __import__('time').time}
        base.update(override)
        return base

    @staticmethod
    def _installed(store, machine, info=None):
        machines.update_machine(store, machine, hooks_installed=True, phase='ready', deployed_at=1.0)
        machines.update_sync(store, machine, sync='online', last_sync=2.0)
        return machines.get_machine(store, machine)


class TestOpeningText(_Flow):

    def test_local_text_and_command(self):
        with mock.patch('link.remote.hook_paths', return_value=('C:/py/python.exe', 'C:/l/cli.py')):
            text = flows.opening_text(self.store, 'local', 'zcode', 'tok')
        self.assertTrue(text.startswith(
            '你是 link_anything ZHUANZ 机器上 zcode 部门的守护会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。'))
        self.assertIn('"C:/py/python.exe" "C:/l/cli.py" doorkeeper-join --machine local --harness zcode --token tok', text)
        self.assertTrue(cli._is_opening_prompt(text))

    def test_remote_text_uses_that_machine_paths(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', python='C:/py/python.exe', cli='C:/l/cli.py')
        text = flows.opening_text(self.store, 'OFFICE-PC', 'zcode', 'tok')
        self.assertTrue(text.startswith('你是 link_anything OFFICE-PC 机器上 zcode 部门的守护会话。你不是 agent'))
        self.assertIn('doorkeeper-join --machine OFFICE-PC --harness zcode --token tok', text)

    def test_old_harness_mark_is_no_longer_an_opening(self):
        self.assertFalse(cli._is_opening_prompt(
            '你是 link_anything wb 部门的值守会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。\n'
            '现在只做下面三步，不做任何别的事。'))

    def test_render_jobs_ignores_harness_requests(self):
        jobs = [{'id': '1-a', 'kind': 'harness', 'harness': 'zcode', 'token': 't', 'machine': 'local'}]
        self.assertTrue(wake.render_jobs(jobs, 'py', 'cli').startswith('【link 值守】有 0 项操作待执行：'))


class TestRunCreate(_Flow):

    def test_local_stops_at_paste(self):
        rec = ops.request_harness(self.store, 'local', 'zcode')
        self.assertEqual((rec['step'], rec['machine']), ('paste', 'local'))
        self.assertEqual(flows.run_create(self.store, rec['id'], self.deps()), 'paste')
        self.assertEqual(self.store.request_any(rec['id'])['step'], 'paste')

    def test_new_machine_is_probed_named_and_rewritten_in_place(self):
        deps = self.deps(test_login=mock.Mock(side_effect=[False, False, True]))
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc', port=2222)
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'paste')
        deps['pop_key_deploy'].assert_called_once()
        deps['install_remote'].assert_called_once()
        again = self.store.request_any(rec['id'])
        self.assertEqual((again['machine'], again['id'], again['step']), ('OFFICE-PC', rec['id'], 'paste'))
        m = machines.get_machine(self.store, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed'], m['host'], m['port']),
                         ('ready', True, 'kang@office-pc', 2222))

    def test_duplicate_name_with_other_host_fails_at_deploy(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@other')
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc')
        self.assertEqual(flows.run_create(self.store, rec['id'], self.deps()), 'failed')
        again = self.store.request_any(rec['id'])
        self.assertEqual((again['failed'], again['note']), ('deploy', '已有同名机器，请改那台电脑的计算机名'))

    def test_install_failure_is_recorded_on_the_request(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        boom = remote.SshError('对面没找到 3.10 以上的 Python')
        self.assertEqual(flows.run_create(self.store, rec['id'], self.deps(install_remote=mock.Mock(side_effect=boom))), 'failed')
        again = self.store.request_any(rec['id'])
        self.assertEqual((again['failed'], again['note']), ('deploy', '对面没找到 3.10 以上的 Python'))

    def test_passphrase_key_fails_before_any_popup(self):
        deps = self.deps(test_login=mock.Mock(return_value=False), key_has_passphrase=mock.Mock(return_value=True))
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc', key='C:/k/id')
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'failed')
        deps['pop_key_deploy'].assert_not_called()
        self.assertEqual(self.store.request_any(rec['id'])['note'], '这把密钥有口令，换一把或去掉口令')

    def test_retry_after_interrupt_resumes_at_sync(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True, deployed_at=1.0)
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        self.store.update_request(rec['id'], step='sync', failed='sync', note='中断了，点「重试」接着做')
        machines.update_sync(self.store, 'OFFICE-PC', sync='online', last_sync=2.0)
        deps = self.deps()
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'paste')
        deps['install_remote'].assert_not_called()
        deps['pop_key_deploy'].assert_not_called()

    def test_cancel_releases_the_machine(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True)
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        deps = self.deps()
        self.assertTrue(flows.cancel(self.store, rec['id'], deps))
        deps['uninstall_remote'].assert_called_once()
        self.assertIsNone(self.store.request_any(rec['id']))
        self.assertEqual((machines.get_machine(self.store, 'OFFICE-PC')[k] for k in ('phase', 'hooks_installed')),
                         ('idle', False))
```

`tests/test_ops.py`（`request_harness` 的两条旧用例改成下面这条的形状）：

```python
    def test_request_harness_rules(self):
        bad = ops.Invalid
        with self.assertRaisesRegex(bad, '暂不支持这种 harness'):
            ops.request_harness(self.store, 'local', 'chatgpt')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        with self.assertRaisesRegex(bad, '本机已有 zcode，要先删除才能新建'):
            ops.request_harness(self.store, 'local', 'zcode')
        with self.assertRaisesRegex(bad, '请填 ssh 目标'):
            ops.request_harness(self.store, 'new', 'zcode')
        first = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc')
        self.assertEqual((first['machine'], first['step'], first['host']), (None, 'key', 'kang@office-pc'))
        with self.assertRaisesRegex(bad, '已有一台新电脑在连接'):
            ops.request_harness(self.store, 'new', 'zcode', host='kang@b')
        with self.assertRaisesRegex(bad, '没有这台机器的记录'):
            ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-2')
        with self.assertRaisesRegex(bad, '那台电脑上已经有 zcode 了'):
            ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
```

`tests/test_cli.py`（三条 `test_doorkeeper_join_*` 改成下面两条的形状）：

```python
    def test_doorkeeper_join_consumes_pending_request_for_its_machine(self):
        self.store.write_request({'kind': 'harness', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                  'token': 'tok', 'host': 'kang@office-pc'})
        rc, out, _err = self._run(['doorkeeper-join', '--machine', 'OFFICE-PC', '--harness', 'zcode',
                                   '--token', 'tok'], sid='sess-dk')
        self.assertEqual((rc, self.store.pending_requests()), (0, []))
        self.assertIn('已登记守护会话（部门 OFFICE-PC__zcode）。', out)
        self.assertEqual(self.store.doorkeeper_of('OFFICE-PC__zcode')['session_id'], 'sess-dk')
        self.assertIsNone(self.store.doorkeeper_of('zcode'))

    def test_doorkeeper_join_wrong_token_or_machine_writes_nothing(self):
        self.store.write_request({'kind': 'harness', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                  'token': 'tok', 'host': 'kang@office-pc'})
        for machine, token in (('OFFICE-PC', 'nope'), ('local', 'tok')):
            rc, _out, _err = self._run(['doorkeeper-join', '--machine', machine, '--harness', 'zcode',
                                        '--token', token], sid='sess-dk')
            self.assertEqual(rc, 1)
        self.assertEqual(self.store.list_doorkeepers(), [])
        self.assertEqual(len(self.store.pending_requests()), 1)
```

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_flows.py tests/test_ops.py tests/test_cli.py tests/test_wake.py tests/test_store.py -q -k "OpeningText or RunCreate or request_harness or doorkeeper_join or render_jobs_harness or claim_requests_filters"`
Expected: `test_flows.py` 全部 ERROR（`link.flows` 不在）；其余 FAIL。

- [ ] **Step 3: 实现**。两处逐字模板（`link/wake.py`）：

```python
def opening_prompt_harness(label, machine, harness, token, py, cli):
    return '\n'.join([
        '你是 link_anything %s 机器上 %s 部门的守护会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。' % (label, harness),
        '现在只做下面三步，不做任何别的事。',
        '',
        '第 1 步：用 Bash 运行下面这条命令：',
        '"%s" "%s" doorkeeper-join --machine %s --harness %s --token %s' % (py, cli, machine, harness, token),
        '',
        '第 2 步：调用 CronCreate 新建定时任务，只用下面四个参数，必须原样使用：',
        'title="link 值守巡检 每分钟"',
        'cron="* * * * *"',
        'recurring=true',
        'prompt="%s"' % PATROL_PROMPT,
        '',
        '第 3 步：只回复「已就绪」，然后结束本轮。',
        '',
        '之后的规则：每分钟会收到一条以「%s」开头的提示。上下文里没有「【link 值守】」的名单时，'
        '只回复 OK，不要调用任何工具；有名单时，严格按名单下方的说明执行。' % PATROL_MARKER,
    ])
```

第 2、3 步与「之后的规则」一段取自现行 `opening_prompt`（抽成模块内的 `_opening_tail(py, cli)`，两版共用）。`flows.py` 顶部只 import 标准库与 `link.dept`、`link.machines`；`link.ops`、`link.remote`、`link.wake` 在函数内 import（`ops` 要 import `flows`，反向会成环）。`run_create` 里凡是 `deps.*` 抛 `SshError`，都落到那一步的 `fail`；`ValueError`／`OSError` 以外的异常不吞。与 spec §5.3 的一处出入（Task 14 同步回 spec）：第②步失败的请求**不删**，留在原处带 `failed` 给对话框显示原因，用户关掉对话框即取消——照 spec 写的「请求删掉」，对话框会无故消失。

- [ ] **Step 4: 全量跑通**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`。

- [ ] **Step 5: Commit**

```bash
git add link/flows.py link/ops.py link/wake.py link/cli.py link/store.py link/remote.py tests/test_flows.py tests/test_ops.py tests/test_cli.py tests/test_wake.py tests/test_store.py
git commit -m "feat(rh): 新建 harness 改成贴话——请求校验、五步流程线程、新开场白、doorkeeper-join 认 pending 与 claimed"
```

---

### Task 11: 删除 harness——请求、`doorkeeper-leave`、删除面、监视线程

> **执行期修订（2026-12-04；本块优先于下文原字）**
>
> - **对面上 `doorkeeper-leave` 是在对面的 ZCode 会话里跑的**（那段话贴给守护会话）——它读写的请求是中心推过去的镜像（`requests/pending/<编号>.json`，中心归属、可消费），对面上 `cancel_request` 之后中心那份按消费判定自动删；`doorkeepers/<机器>__zcode.json` 是对面归属，对面上删掉之后中心那份按镜像删除自动删。与 Task 10 的 `doorkeeper-join` 同一条链（真机已验证：`smoke_join.py`）。`doorkeeper-leave` 的三个参数都必填（`--machine`、`--harness`、`--token`），机器名两边过 `dept.norm_machine` 比对。
> - **Task 8 评审留下的一条（T8-M4）**：`ops.delete_agent` 现在只有 `archive=False` 才给远端 agent 排待删名单。请让两种模式都处理：agent 的机器不是本机时，`archive=True` 也排 `machines.queue_purge(store, machine, ['outbox/<名>/', 'wakestate/<名>/'])`（归档留着，与本机删除的语义一致）；`archive=False` 照简报原文三样都排。`Store.clear_wake_state` 已接 `note_deleted`（Task 8），`delete_agent` 里删 wakestate 文件的那条路径（`_unlink_retry`）若走的是别的删除方式，同样补一句 `machines.note_deleted(self, 'wakestate/<名>.json')`（只在对面上有那份时才有意义，无害）。加一条测试。
> - **Task 10 评审带来的、落在本任务范围内的**：`wake.gate` 的文档串里留着「kind=harness 的建部门请求没有自己的值守，哪个部门先巡到哪个认领」的旧半句——删掉；`kind=harness-delete` 的请求同样不被闸门当成待办（`_request_claimable_by` 已只认 agent／archive，确认 `render_jobs` 对它是「0 项」）。
> - 简报的 `test_delete_removes_agents_and_writes_leave_request` 等测试代码没有被被执行过——与真实夹具对不上时先查清楚，测试写错了改测试（期望值不许迁就实现），需求有歧义问控制者。

**Files:**
- Modify: `link/flows.py`、`link/ops.py:427-末`（`delete_agent` 加 `archive` 参数与远端整删）、`link/wake.py`（`leave_prompt_harness`）、`link/cli.py`（`doorkeeper-leave` 子命令）、`link/store.py:473-521`（`clear_harness_doorkeeper`）
- Test: `tests/test_flows.py`（追加）、`tests/test_ops.py`（追加）、`tests/test_cli.py`（追加）

**Interfaces:**
- Consumes: Task 10 的 `flows.hook_paths_for`／`machine_label`、`store.update_request`／`request_any`；Task 8 的 `machines.queue_purge`／`note_deleted`。
- Produces（`link/store.py`）: `clear_harness_doorkeeper(dept) -> bool`——持登记那把锁删 `doorkeepers/<dept>.json`；文件不在给 False
- Produces（`link/ops.py`）:
  - `delete_agent(store, name, archive=True)`——`archive=False`：不写归档会话的请求、不留注销通知；agent 的机器不是本机时另做 `machines.queue_purge(store, machine, ['archive/<名>/', 'outbox/<名>/', 'wakestate/<名>/'])`
  - `harness_delete(store, machine, harness) -> dict`——部门 ID 由 `dept_id(machine, harness)` 得；没有登记抛 `NotFound('这个 harness 没有守护会话登记')`。按序：记下部门里每个 agent 的会话 ID（只留过了 `valid_key` 的，排序）→ 逐个 `delete_agent(store, 名, archive=False)` → 写 `{'kind': 'harness-delete', 'machine', 'harness', 'token': token_urlsafe(24), 'sessions', 'doorkeeper_sid': <登记里的 session_id，不合法给 None>}` 进 pending，返回记录。登记本身不动（留给守护会话自己注销）
  - `harness_delete_force(store, rid) -> bool`——`request_any(rid)` 是 `harness-delete` 才算：`clear_harness_doorkeeper(dept)`、`cancel_request(rid)`，返回 True；找不到或类型不对 False
- Produces（`link/wake.py`）: `leave_prompt_harness(label, machine, harness, token, py, cli, sessions, doorkeeper_sid) -> str`（逐字模板见 Step 3）
- Produces（`link/cli.py`）: 子命令 `doorkeeper-leave --machine --harness --token`（会话侧，不进 `operator_cmds`）：扫 pending 与 claimed，`kind == 'harness-delete'` 且机器、harness、令牌都对上才 `clear_harness_doorkeeper(dept)`、`consume_request(rid)`、`_write_marker(sid)`（注销后它不再是登记会话，归档自己那一步的自动放行靠这个标记）、打印「已注销守护会话（部门 <部门 ID>）。」退出 0；对不上 stderr 一句、退出 1
- Produces（`link/flows.py`）:
  - `DELETE_STEPS = ('leave', 'uninstall', 'stop')`；`WATCH_POLL = 2.0`
  - `leave_text(store, machine, harness, token, sessions, doorkeeper_sid) -> str`——`sessions` 只留过了 `valid_key` 的
  - `start_delete_watch(store, rid, deps=None) -> threading.Thread`、`run_delete_watch(store, rid, deps=None) -> str`——每 `WATCH_POLL` 秒看一眼（`deps['sleep']`、`deps['uninstall_remote']`、`deps['now']`）：登记与请求都没了才算完（返回 `'done'`；请求被兜底删掉、登记还在也继续等）；本机部门到此为止；对面部门再 `deps.uninstall_remote(store, machine)`（`SshError` 只记日志，下一轮再看——按 spec §7 卸钩子可以推迟到界面下次打开）、`update_machine(phase='idle', hooks_installed=False)`。不超时
  - `resume(store, deps=None) -> list[str]`——`link ui` 启动时调，两件事：每条在途的 `harness-delete` 请求重新起监视线程（返回这些编号）；`kind=harness`、`step` 是 `key`／`deploy`／`sync` 且没有 `failed` 的请求——上次界面进程退出时流程线程跟着没了——`update_request(rid, failed=step, note='中断了，点「重试」接着做')`

- [ ] **Step 1: 写失败测试**

`tests/test_flows.py` 追加：

```python
class TestHarnessDelete(_Flow):

    def seed(self):
        self.store.register('main', 'sess-main')
        self.store.register('timer', 'sess-timer')
        self.store.add_edge('main', 'timer')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')

    def test_delete_removes_agents_and_writes_leave_request(self):
        self.seed()
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        self.assertEqual((rec['kind'], rec['machine'], rec['harness'], rec['sessions'], rec['doorkeeper_sid']),
                         ('harness-delete', 'local', 'zcode', ['sess-main', 'sess-timer'], 'sess-dk'))
        self.assertEqual((self.store.list_agents(), self.store.pending_requests()), ([], [rec]))
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')   # 留给守护会话自己注销
        self.assertEqual(self.store.pending('msgs'), [])                              # 没留注销通知

    def test_force_clears_registration_and_request(self):
        self.seed()
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        self.assertTrue(ops.harness_delete_force(self.store, rec['id']))
        self.assertEqual((self.store.doorkeeper_of('zcode'), self.store.pending_requests()), (None, []))
        self.assertFalse(ops.harness_delete_force(self.store, rec['id']))

    def test_delete_agent_without_archive_purges_remote_copy(self):
        self.store.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='zcode')
        ops.delete_agent(self.store, 'r1', archive=False)
        self.assertEqual(self.store.pending_requests(), [])
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_purge'],
                         ['archive/r1/', 'outbox/r1/', 'wakestate/r1/'])

    def test_leave_text_template(self):
        text = wake.leave_prompt_harness('OFFICE-PC', 'OFFICE-PC', 'zcode', 'tok', 'C:/py/python.exe',
                                         'C:/l/cli.py', ['sess-a', 'sess-b'], 'sess-dk')
        self.assertEqual(text.split('\n'), [
            '你是 link_anything OFFICE-PC 机器上 zcode 部门的守护会话，操作者要删除这个 harness。请按下面的步骤收尾，不做任何别的事。',
            '',
            '第 1 步：对下面每一个会话各调用一次 SetSessionArchived（archived 填 true）：',
            '- sess-a',
            '- sess-b',
            '第 2 步：调用 CronList，把标题是「link 值守巡检 每分钟」的每一条定时任务都用 CronDelete 删除。',
            '第 3 步：用 Bash 运行下面这条命令（报错也继续做第 4 步）：',
            '"C:/py/python.exe" "C:/l/cli.py" doorkeeper-leave --machine OFFICE-PC --harness zcode --token tok',
            '第 4 步：对会话 sess-dk 调用 SetSessionArchived（archived 填 true）——这就是你自己的会话。'])
        empty = wake.leave_prompt_harness('ZHUANZ', 'local', 'zcode', 'tok', 'py', 'cli', [], None)
        self.assertIn('（一个都没有就跳过这一步。）', empty)
        self.assertIn('第 4 步：对你自己这个会话调用 SetSessionArchived（archived 填 true）。', empty)
        self.assertNotIn('- ', empty.split('\n')[3])

    def test_watch_local_finishes_when_registration_and_request_are_gone(self):
        self.seed()
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        deps = self.deps()

        def doorkeeper_leaves_while_we_wait(_seconds):      # 贴了那段话之后中心这边的样子
            self.store.clear_harness_doorkeeper('zcode')
            self.store.cancel_request(rec['id'])
        deps['sleep'].side_effect = doorkeeper_leaves_while_we_wait
        self.assertEqual(flows.run_delete_watch(self.store, rec['id'], deps), 'done')
        self.assertEqual(deps['sleep'].call_count, 1)        # 看一眼、等一次、再看一眼就完

    def test_watch_remote_uninstalls_after_leave_comes_back(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True,
                                python='C:/py/python.exe', cli='C:/l/cli.py')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        rec = ops.harness_delete(self.store, 'OFFICE-PC', 'zcode')
        deps = self.deps()

        def leave_comes_back_over_sync(_seconds):            # 对面注销后经对账回到中心
            self.store.clear_harness_doorkeeper('OFFICE-PC__zcode')
            self.store.cancel_request(rec['id'])
        deps['sleep'].side_effect = leave_comes_back_over_sync
        self.assertEqual(flows.run_delete_watch(self.store, rec['id'], deps), 'done')
        deps['uninstall_remote'].assert_called_once()
        self.assertEqual((machines.get_machine(self.store, 'OFFICE-PC')[k] for k in ('phase', 'hooks_installed')),
                         ('idle', False))

    def test_resume_restarts_watchers_and_marks_interrupted_creates(self):
        self.seed()
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        create = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')     # step 是 key：线程跟着上次的界面进程没了
        with mock.patch('link.flows.start_delete_watch') as start:
            self.assertEqual(flows.resume(self.store), [rec['id']])
        start.assert_called_once_with(self.store, rec['id'])
        again = self.store.request_any(create['id'])
        self.assertEqual((again['failed'], again['note']), ('key', '中断了，点「重试」接着做'))
```

`tests/test_cli.py` 追加：

```python
    def test_doorkeeper_leave_unregisters_consumes_and_marks(self):
        rec = self.store.write_request({'kind': 'harness-delete', 'machine': 'local', 'harness': 'zcode',
                                        'token': 'tok', 'sessions': ['sess-a'], 'doorkeeper_sid': 'sess-dk'})
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        rc, out, _err = self._run(['doorkeeper-leave', '--machine', 'local', '--harness', 'zcode',
                                   '--token', 'tok'], sid='sess-dk')
        self.assertEqual((rc, self.store.doorkeeper_of('zcode'), self.store.pending_requests()), (0, None, []))
        self.assertIn('已注销守护会话（部门 zcode）。', out)
        self.assertTrue((self.store.root / 'preagents' / 'sess-dk.json').is_file())

    def test_doorkeeper_leave_wrong_token_writes_nothing(self):
        self.store.write_request({'kind': 'harness-delete', 'machine': 'local', 'harness': 'zcode',
                                  'token': 'tok', 'sessions': [], 'doorkeeper_sid': 'sess-dk'})
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        rc, _out, _err = self._run(['doorkeeper-leave', '--machine', 'local', '--harness', 'zcode',
                                    '--token', 'nope'], sid='sess-dk')
        self.assertEqual((rc, self.store.doorkeeper_of('zcode')['session_id']), (1, 'sess-dk'))
        self.assertFalse((self.store.root / 'preagents' / 'sess-dk.json').exists())
```

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_flows.py tests/test_cli.py tests/test_ops.py -q -k "HarnessDelete or doorkeeper_leave or without_archive"`
Expected: 全部 FAIL／ERROR。

- [ ] **Step 3: 实现**。逐字模板（`link/wake.py`）：

```python
def leave_prompt_harness(label, machine, harness, token, py, cli, sessions, doorkeeper_sid):
    lines = [
        '你是 link_anything %s 机器上 %s 部门的守护会话，操作者要删除这个 harness。请按下面的步骤收尾，不做任何别的事。' % (label, harness),
        '',
        '第 1 步：对下面每一个会话各调用一次 SetSessionArchived（archived 填 true）：',
    ]
    lines += ['- %s' % sid for sid in sessions] or ['（一个都没有就跳过这一步。）']
    last = ('第 4 步：对会话 %s 调用 SetSessionArchived（archived 填 true）——这就是你自己的会话。' % doorkeeper_sid
            if isinstance(doorkeeper_sid, str) and valid_key(doorkeeper_sid) else
            '第 4 步：对你自己这个会话调用 SetSessionArchived（archived 填 true）。')
    lines += [
        '第 2 步：调用 CronList，把标题是「link 值守巡检 每分钟」的每一条定时任务都用 CronDelete 删除。',
        '第 3 步：用 Bash 运行下面这条命令（报错也继续做第 4 步）：',
        '"%s" "%s" doorkeeper-leave --machine %s --harness %s --token %s' % (py, cli, machine, harness, token),
        last,
    ]
    return '\n'.join(lines)
```

- [ ] **Step 4: 全量跑通**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`（现有删 agent 的端到端用例走 `archive=True` 默认值，不用改）。

- [ ] **Step 5: Commit**

```bash
git add link/flows.py link/ops.py link/wake.py link/cli.py link/store.py tests/test_flows.py tests/test_ops.py tests/test_cli.py
git commit -m "feat(rh): 删除 harness——确认即删身份、写 harness-delete 请求、贴话给守护会话、doorkeeper-leave、界面监视线程与启动续做"
```

---

### Task 12: 界面服务——快照新字段、五条 POST、启动续做

> **执行期修订（2026-12-04，分支已合并 main 之后；本块优先于下文原字）**
>
> **合并后的现状（与下文原文字不一样的地方）**：`link/ui.py` 现在是第五期的三页签结构（1324 行左右）。`snapshot(store, ts=None)` 已经滤掉桥的服务身份（`_is_service`）、末尾多一段 `'bridge': _bridge_section(store, errors)`，返回 `{'now', 'router_alive', 'errors', 'departments', 'groups', 'requests', 'projects', 'bridge'}`；`departments[]` 每项现在是 `{'harness', 'machine', 'name', 'renamed', 'logo', 'doorkeeper', 'agents'}`（`machine` 是显示名：本机记录显示成 `ops.this_machine()`）。`POST_ROUTES` 是一个**元组**（10 条，最后一条是 `/api/bridge/toggle`），`do_POST` 里**另有一张** `route = {'/api/department/name': self._rename, …}.get(path)` 映射表——加路由两处都要加；`_Handler` 的类 docstring 里数着「十四个请求」「十条 POST」「七个收 JSON 请求体的写接口」，数字同步改。`MAX_BODY = 8192` 对新建 harness 的表单够用，不动。CSP（已收紧到 `'self'`）不动。`GET /static/<名字>` 有白名单（`STATIC_TYPES`）——Task 13 若新增静态文件要同步登记。`run(data_root, port)`：`make_server` → 打印地址 → `webbrowser.open` → `server.serve_forever()`，`finally` 里 `server.server_close()`。`_rename` 的 `known` 集合现在把每条值守登记都映射到本机（见下面带入项）。`_harness_create` 是 Task 10 留下的过渡版（请求体 `{harness, machine?}`，`Invalid` 回「参数不合法」）——**本任务整条重写**。测试夹具：`tests/test_ui.py` 的 `_SnapshotTest`／`_ServerTest` 还在（`_ServerTest._write(path, body) -> (status, rec)`），`tests/test_ui_page.py` 是无头 Chrome 的页面行为测试（Task 13 用）。
>
> **本任务的改动（按优先级）**
> - 快照新增（原文字照做，多两处）：`machines`（按 `machine` 排序，每项 `{machine, host, port, phase, sync, reason, last_sync, clock_offset}`——**多带 `port`**，页面「连过的机器」要显示）；`harness_flows`（`flow_views`）；`departments[]` 每项多 `machine_id`（`'local'` 或机器名）、`sync`（本机 `None`；对面 `{'state', 'reason', 'last_sync', 'clock_offset'}`——**多带 `clock_offset`**）、`projects`（`[p['title'] for p in store.projects(machine_id) if 标题是字符串]`）；顶层多 `clock_warn = sync.CLOCK_WARN`（页面判「请校时」用这个数，不把常数抄进页面；`sync` 在函数里 import 或顶层 import 都行——`ui` 不在钩子热路径上）。`_requests` 不再包含两类 harness 请求（它们走 `harness_flows`）。
> - `POST_ROUTES` 与 `do_POST` 的映射表各加四条：`'/api/harness/delete'`、`'/api/harness/delete/force'`、`'/api/harness/cancel'`、`'/api/harness/retry'`；类 docstring 的数字同步。
> - `/api/harness/create`（重写）：请求体 `{machine: 'local' | 'new' | <机器名>, harness, host?, port?, key?, machine_id?}`。`machine_id` 有就以它当机器；`key`：缺或 `null`＝不传；`'new'`＝私钥路径 `~/.ssh/link_ed25519`（正斜杠形式，`remote.ssh_dir()` 拼出来）；别的名字必须在 `remote.pubkey_choices()` 里，否则 400 `'没有这把密钥'`，路径 `~/.ssh/<名字>`。校验过了 `ops.request_harness(store, 机器, harness, host, port, key)`、`flows.start_create(store, rid)`，回 `{'ok': True, 'id': rid}`。**五条 harness 路由的错误约定（不沿用那句固定的「参数不合法」——spec §5.3、§7 要求界面给出具体原因）**：缺必备键 → 400 `'请求体不是 JSON 对象'`（同现有写接口）；`ops.Invalid` → 400 `{'error': str(exc)}`（`request_harness` 的 `Invalid` 消息全是写死的字面，不回显输入）；`ops.NotFound` → 404 `{'error': str(exc)}`；编号找不到 → 404 `{'error': '没有这个请求'}`；其它异常 500 固定句、原因进终端（同 `_rename` 的兜底）。
> - 其余四条（原文字照做）：`/api/harness/delete` `{machine, harness}` → `ops.harness_delete` → `flows.start_delete_watch(store, rid)` → `{'ok': True, 'id': rid}`（R35：同部门的删除已在途时 `harness_delete` 抛 `Invalid` → 照约定 400 带原因）；`/api/harness/delete/force` `{id}` → **R34 之后 `harness_delete_force` 的 False 有两种原因**（请求不在或不是删 harness 请求；登记文件被占着没删成）——路由先 `store.request_any(id)`，None → 404 `{'error': '没有这个请求'}`；再调 force，False → **409** `{'error': '守护会话的登记没删掉（文件被占用），稍后再试'}`，True → `{'ok': True}`；`/api/harness/cancel` `{id}` → `ops.harness_cancel` → `{'ok': True}`／404；`/api/harness/retry` `{id}` → `ops.harness_retry` → `{'ok': True}`／404。
> - `/api/agent/create`（改）：请求体多认可选的 `machine`（缺省 `'local'`），部门 ID＝`dept.dept_id(machine, harness)`，再传给 `ops.request_agent`；这条照旧回「参数不合法」。
> - `run()`：`make_server` 成功之后、`serve_forever` 之前 `rids = flows.resume(server.store)`；返回的编号打一行「续做：<编号们>」（为空不打）。`flows` 在 `run()` 里 import。
>
> **带入的Minor（都做）**
> - R3 的兜底：`flow_views` 里 `opening_text`／`leave_text` 抛 `RuntimeError`（本机还没 `install`）时 `text=None`、当前步的 `note` 给异常文字——快照不能因此 500；加测试。
> - Task 1 评审留下：`_rename` 的 `known.update(...)` 把每条登记都映射到本机——改成 `(rec['harness'], ops.this_machine() if rec['machine'] in (dept.LOCAL, '') else rec['machine'])`（`list_doorkeepers()` 每条带 `machine`）；加测试：登记了 `doorkeepers/OFFICE-PC__zcode.json` 之后给 `('zcode', 'OFFICE-PC')` 改名成功、给 `('zcode', <本机名>)` 改名 404。
> - Task 10 评审留下（都在 `flows.py`／`ops.py`，同一片代码）：①`update_request` 只看 pending 而 `request_any` 认 claimed——`harness_retry` 要挡掉 claimed 里的请求（或让 `update_request` 两处都找），加测试；②等同步循环 router 不在线时每秒重写一次 `note`——没变就不写；③`set_step` 清 `failed` 没有测试（补一行断言）；④令牌形状断言消失（补 `token_urlsafe(24)` 的形状断言）；⑤`hook_paths_for` 对面记录缺失时返回 `(None, None)` 会拼出 `"None" "None"`——记录缺失抛 `RuntimeError('机器记录里没有对面的安装信息：<机器>')`；⑥半套密钥（有 `.pub` 没私钥）报「这把密钥有口令」文案误导——`key_has_passphrase` 之前先查私钥文件在不在，不在就 `fail('key', '只有公钥没有私钥：<名字>')`；⑦`request_harness` 对非字符串 `machine`：不是字符串 → `Invalid('请选择机器')`；⑧`flows.cancel` 不打断在跑的线程（弹窗开着时取消，线程可能继续走完安装）——`cancel` 的 docstring 记一句已知竞态；`run_create` 在每个会写机器记录的步骤之前再查一次 `request_any(rid)`，没了就返回 `'gone'`（把窗口缩到一步之内）；⑨`wake.gate` 文档串的旧半句若 Task 11 没删干净，删掉；⑩`test_harness_create_route` 重写后 200 路径要有覆盖。
> - Task 11 评审与控制者冒烟留下（都在 `link/flows.py`）：⑪`run_delete_watch` 对面卸钩子失败时别打整段栈——一行日志到 stderr（`删除监视 <编号>：对面卸钩子没成（<机器>）：<原因>`，`SshError` 取 `str(exc)`），重试间隔从 `WATCH_POLL` 放宽到 30 秒（机器不在线时每次 ssh 先等 `ConnectTimeout` 10 秒，2 秒一轮没有意义；模块常数给个名字）；⑫`resume` 加第三件事——机器记录 `hooks_installed` 为 True、那台机器却一个值守登记都没有（`doorkeepers/<机器>__*.json` 一个不在）、一个 agent 都没有（`dept_of_record` 落在那台机器上的）、也没有在途的新建请求（`kind=harness`、`norm_machine(machine)` 是它）：这是上次删除的收尾（卸钩子）没做完就退了界面——起一个一次性线程补做。卸钩子＋放回 idle 这两步抽成一个小函数（`uninstall_remote` → 成功才 `update_machine(phase='idle', hooks_installed=False)`；失败只记一行日志、机器记录不动），`run_delete_watch` 的收尾与这里共用。加测试：`resume` 起了补做（假 `uninstall_remote` 被调、记录回 idle）；四种不做的情形各一条（登记还在／agent 还在／新建在途／`hooks_installed` 本来就是 False）。
> - 测试：简报里的 `TestHarnessSnapshot(_SnapshotTest)`／`TestHarnessRoutes(_ServerTest)` 照原文字（期望值按「多带 port／clock_offset／clock_warn」相应调整，其余不变）；`test_harness_create_route`（过渡版）改成 `test_create_new_machine_starts_the_flow` 的形状。

**Files:**
- Modify: `link/ui.py:225-266`（`_requests` 排除两类 harness 请求）、`:269-292`（Task 1 已改）、`:312-411`（`snapshot`）、`:432-437`（`POST_ROUTES`）、`:767-814`（`_agent_create`、`_harness_create` 与四条新路由的处理方法）、`:987-末`（`run`）；`link/flows.py`（`flow_views`）
- Test: `tests/test_ui.py`（追加一个快照用例类、一个路由用例类；`test_harness_create_route` 改写）

**Interfaces:**
- Consumes: Task 10／11 的 `ops.*`、`flows.*`；Task 2 的 `store.projects(machine)`。
- Produces（`link/flows.py`）: `flow_views(store, ts=None) -> list[dict]`——对 `pending_requests() + claimed_requests()` 里 `kind` 是 `harness`／`harness-delete` 的每条：`{'id', 'kind', 'machine', 'harness', 'steps': [{'key', 'state', 'note'}], 'text'}`。新建：`machine` 是 `'local'` 给 `('paste', 'join')` 两步，否则 `CREATE_STEPS` 五步；当前 `step` 之前是 `done`、之后是 `todo`，当前那步 `failed` 等于它就是 `failed`、否则 `now`；`text` 在 `step == 'paste'` 且没失败时是 `opening_text`，其余 `None`。删除：本机 `('leave',)`，对面 `DELETE_STEPS`；`leave` 是 `now`，后面 `todo`；`text` 是 `leave_text(…, rec['sessions'], rec['doorkeeper_sid'])`。按 `id` 排序
- Produces（`link/ui.py`）:
  - 快照多出：`machines`（按机器名排序的 `[{machine, host, phase, sync, reason, last_sync, clock_offset}]`，取自 `machines.list_machines`）；`departments[]` 每项多 `machine_id`（`'local'` 或机器名）、`sync`（本机 `None`；对面 `{'state', 'reason', 'last_sync'}`）、`projects`（`[p['title'] for p in store.projects(machine_id) if 标题是字符串]`）；`harness_flows`（`flow_views`）。`_requests` 不再包含两类 harness 请求
  - `POST_ROUTES` 多四条：`'/api/harness/delete'`、`'/api/harness/delete/force'`、`'/api/harness/cancel'`、`'/api/harness/retry'`
  - `/api/harness/create`（改）：请求体 `{machine: 'local' | 'new', harness, host?, port?, key?, machine_id?}`。`machine_id` 有就以它当机器（没有记录 → 400 `'没有这台机器的记录'`）。`key`：缺或 `null`＝不传；`'new'`＝私钥路径 `~/.ssh/link_ed25519`（正斜杠形式）；别的名字必须在 `remote.pubkey_choices()` 里，否则 400 `'没有这把密钥'`，路径 `~/.ssh/<名字>`。校验过了 `ops.request_harness(store, 机器, harness, host, port, key)`、`flows.start_create(store, rid)`，回 `{'ok': True, 'id': rid}`
  - 五条 harness 路由的错误约定（**不沿用 `_agent_create` 那句固定的「参数不合法」**——spec §5.3、§7 要求界面给出具体原因）：缺必备键 → 400 `'请求体不是 JSON 对象'`（同现有写接口）；`ops.Invalid` → 400 `{'error': str(exc)}`（`request_harness` 的 `Invalid` 消息全是写死的字面，不回显输入）；`ops.NotFound` → 404 `{'error': str(exc)}`；编号找不到 → 404 `{'error': '没有这个请求'}`；其它异常 500 固定句、原因进终端（同 `_rename` 的兜底）
  - `/api/harness/delete` `{machine, harness}` → `ops.harness_delete` → `flows.start_delete_watch(store, rid)` → `{'ok': True, 'id': rid}`
  - `/api/harness/delete/force` `{id}` → `ops.harness_delete_force`，True 回 `{'ok': True}`，False 回 404
  - `/api/harness/cancel` `{id}` → `ops.harness_cancel` → `{'ok': True}`／404
  - `/api/harness/retry` `{id}` → `ops.harness_retry` → `{'ok': True}`／404
  - `/api/agent/create`（改）：请求体多认 `machine`（缺省 `'local'`），部门 ID＝`dept.dept_id(machine, harness)`；这条照旧回「参数不合法」
  - `run()`：服务起来之后 `flows.resume(store)`，返回的编号打一行日志

- [ ] **Step 1: 写失败测试**（`tests/test_ui.py` 追加；文件头按需补 `from link import remote`、`from link.ported import write_json`）

```python
class TestHarnessSnapshot(_SnapshotTest):

    def test_machines_departments_and_flows(self):
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        write_json(self.store.machines_dir / 'OFFICE-PC' / 'projects.json', {'projects': [
            {'title': '对面项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2',
             'source_server_id': 'local'}]})
        self.store.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='zcode')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        rec = self.store.write_request({'kind': 'harness', 'machine': 'local', 'harness': 'zcode',   # 直接写一条本机的建 harness 请求（夹具里本机已有 agent，走校验会被拒）
                                        'token': 'tok', 'host': None, 'step': 'paste', 'note': ''})
        with mock.patch('link.remote.hook_paths', return_value=('C:/py/python.exe', 'C:/l/cli.py')):
            snap = ui.snapshot(self.store)
        self.assertEqual(snap['machines'], [{
            'machine': 'OFFICE-PC', 'host': 'kang@office-pc', 'phase': 'awaiting_password',
            'sync': 'none', 'reason': None, 'last_sync': None, 'clock_offset': 0.0}])
        by_machine = {d['machine_id']: d for d in snap['departments']}
        self.assertEqual(by_machine['OFFICE-PC']['projects'], ['对面项目'])
        self.assertEqual(by_machine['OFFICE-PC']['sync'], {'state': 'none', 'reason': None, 'last_sync': None})
        self.assertIsNone(by_machine['local']['sync'])
        [flow] = snap['harness_flows']
        self.assertEqual((flow['id'], flow['kind'], flow['machine'], flow['harness']),
                         (rec['id'], 'harness', 'local', 'zcode'))
        self.assertEqual(flow['steps'], [{'key': 'paste', 'state': 'now', 'note': ''},
                                         {'key': 'join', 'state': 'todo', 'note': ''}])
        self.assertIn('doorkeeper-join --machine local', flow['text'])
        self.assertEqual(snap['requests'], [])

    def test_remote_create_flow_shows_five_steps_and_failure(self):
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        self.store.update_request(rec['id'], step='deploy', failed='deploy', note='对面没找到 3.10 以上的 Python')
        [flow] = ui.snapshot(self.store)['harness_flows']
        self.assertEqual([s['key'] for s in flow['steps']], ['key', 'deploy', 'sync', 'paste', 'join'])
        self.assertEqual([s['state'] for s in flow['steps']], ['done', 'failed', 'todo', 'todo', 'todo'])
        self.assertIsNone(flow['text'])


class TestHarnessRoutes(_ServerTest):

    def setUp(self):
        super().setUp()
        for name in ('start_create', 'start_delete_watch'):
            patcher = mock.patch('link.flows.' + name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def test_create_local_refused_when_local_zcode_exists(self):
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        self.assertEqual(self._write('/api/harness/create', {'machine': 'local', 'harness': 'zcode'}),
                         (400, {'error': '本机已有 zcode，要先删除才能新建'}))

    def test_create_new_machine_starts_the_flow(self):
        status, body = self._write('/api/harness/create', {
            'machine': 'new', 'harness': 'zcode', 'host': 'kang@office-pc', 'port': 2222})
        self.assertEqual(status, 200)
        rec = self.store.request_any(body['id'])
        self.assertEqual((rec['machine'], rec['host'], rec['port'], rec['step']),
                         (None, 'kang@office-pc', 2222, 'key'))
        self.start_create.assert_called_once_with(self.store, body['id'])

    def test_create_known_machine_takes_host_from_record(self):
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc', port=2200)
        status, body = self._write('/api/harness/create', {
            'machine': 'new', 'machine_id': 'OFFICE-PC', 'harness': 'zcode'})
        rec = self.store.request_any(body['id'])
        self.assertEqual((status, rec['machine'], rec['host'], rec['port']), (200, 'OFFICE-PC', 'kang@office-pc', 2200))

    def test_create_key_must_exist_and_new_means_link_key(self):
        ssh = remote.ssh_dir()
        with mock.patch('link.remote.pubkey_choices', return_value=['id_ed25519']):
            status, body = self._write('/api/harness/create', {
                'machine': 'new', 'harness': 'zcode', 'host': 'h', 'key': 'nope'})
            self.assertEqual((status, body['error']), (400, '没有这把密钥'))
            _status, body = self._write('/api/harness/create', {
                'machine': 'new', 'harness': 'zcode', 'host': 'h', 'key': 'new'})
            self.assertEqual(self.store.request_any(body['id'])['key'], (ssh / 'link_ed25519').as_posix())
            ops.harness_cancel(self.store, body['id'])        # 新机器同一时刻只许一个在途
            _status, body = self._write('/api/harness/create', {
                'machine': 'new', 'harness': 'zcode', 'host': 'h', 'key': 'id_ed25519'})
            self.assertEqual(self.store.request_any(body['id'])['key'], (ssh / 'id_ed25519').as_posix())

    def test_delete_force_cancel_retry(self):
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        status, body = self._write('/api/harness/delete', {'machine': 'local', 'harness': 'zcode'})
        self.assertEqual((status, self.store.pending_requests()[0]['kind']), (200, 'harness-delete'))
        self.start_delete_watch.assert_called_once_with(self.store, body['id'])
        self.assertEqual(self._write('/api/harness/delete', {'machine': 'local', 'harness': 'zcode'}),   # R35：同部门的删除已在途
                         (400, {'error': '这个 harness 的删除已经在进行中'}))
        self.assertEqual(self._write('/api/harness/delete/force', {'id': 'no-such'}), (404, {'error': '没有这个请求'}))
        with mock.patch.object(Store, 'clear_harness_doorkeeper', return_value=False):                 # R34：登记被占着没删成（patch 类：服务端有自己的 Store 实例）
            self.assertEqual(self._write('/api/harness/delete/force', {'id': body['id']}),
                             (409, {'error': '守护会话的登记没删掉（文件被占用），稍后再试'}))
        self.assertIsNotNone(self.store.request_any(body['id']))                                            # 请求留在原地
        self.assertEqual(self._write('/api/harness/delete/force', {'id': body['id']}), (200, {'ok': True}))
        self.assertEqual(self._write('/api/harness/delete/force', {'id': body['id']}), (404, {'error': '没有这个请求'}))
        rec = self.store.write_request({'kind': 'harness', 'machine': 'local', 'harness': 'zcode',   # 绕开"本机已有 zcode"的校验：夹具里本来就有本机 agent
                                        'token': 't', 'host': None, 'step': 'paste', 'note': ''})
        self.assertEqual(self._write('/api/harness/cancel', {'id': rec['id']}), (200, {'ok': True}))
        self.assertEqual(self._write('/api/harness/retry', {'id': rec['id']})[0], 404)
```

`test_harness_create_route`（约 1029 行）改成上面 `test_create_new_machine_starts_the_flow` 的形状（旧断言「写进 pending、kind 是 harness」保留，多出「起了流程线程」）。

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_ui.py -q -k "HarnessSnapshot or HarnessRoutes or harness_create_route"`
Expected: 全部 FAIL／ERROR（快照没有 `machines`、路由 404）。

- [ ] **Step 3: 实现**。五条路由的骨架照 `_agent_create`／`_request_cancel`：`_read_json_body` → 缺键 400 → 调 ops／flows → 按 Task 12 接口里那张错误约定回。`run()` 里 `flows.resume` 放在 `UiServer` 构造之后、进服务循环之前。

- [ ] **Step 4: 全量跑通**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`。

- [ ] **Step 5: Commit**

```bash
git add link/ui.py link/flows.py tests/test_ui.py
git commit -m "feat(rh): 界面服务——快照多 machines／harness_flows／部门机器与同步、五条 harness POST、启动续做"
```

---

### Task 13: 页面——⋯ 菜单、新建表单、进度对话框、横带行、删除对话框

> **执行期修订（2026-12-04；本块优先于下文原字）**
>
> **页面已经拆分了**（main@27d802c，用户另一个会话做的；本分支已合并）——下文「动 `index.html` 之前先停下来跟用户说一声」那段**作废**，也不用再问拆不拆。现在的文件与各自的职责：
> - `link/static/index.html`（105 行）：壳。`#new-dept` 按钮的文案「＋ 新建部门」在这里（改成「＋ 新建 harness」）；三个页签 `#tab-contacts`／`#tab-workflow`／`#tab-bridge`；对话框 `#modal`、提示 `#notice`、「进行中的操作」横带 `#ops`／`#ops-rows`、通讯录 `#contacts`。
> - `link/static/app.js`（323 行）：状态 `state`、唯一的 `request()`／`post()`、`REQ_KIND`（`'agent' → '创建 agent'`、`'harness' → '建部门'`、`'archive' → '归档会话'`——横带行与虚框行的文案前缀）、`newDeptEl`／`opsEl`／`opsRowsEl` 等元素引用。
> - `link/static/contacts.js`（396 行）：部门渲染（`.harness-head`、改名铅笔、`harness-health`）、改名 POST、进行中请求的虚框行（`agentRequestsOf(harness)`）。
> - `link/static/forms.js`（382 行）：`buildForm(标题, 副标题, 字段, 提交文案, doSubmit)`／`sendForm(path, body, parts)`／`formError(parts, msg)`；现在的「新建部门」表单（`harnessProblem`，POST `/api/harness/create {harness}`）在「---- 新建部门 ----」一段；「添加成员」表单（POST `/api/agent/create {harness, name, desc, project, caps_mode, caps}`）在它前面；「新建工作流」表单在后面。
> - `boot.js`（52 行）：启动；`workflow.js`、`bridge.js`：另两个页签；`ui.css`（377 行）。
>
> **改动落点**（不再有单文件的 `index.html` 可整写）：壳只动按钮文案与确实缺的元素；新建 harness 表单、删除确认与删除对话框、状态对话框、进度对话框放 `forms.js`；⋯ 菜单、虚框部门行、部门状态放 `contacts.js`；`REQ_KIND` 与横带行文案、`state.harness_flows`／`state.machines` 的取用放 `app.js`；样式进 `ui.css`。新增静态文件的话同步 `ui.STATIC_TYPES` 与壳里的引用。**`tests/test_ui.py::TestPage::test_page_files_stay_under_800_lines` 钉着每个页面文件不超过 800 行**——`forms.js`／`contacts.js` 若长过线，按功能再拆一个文件（比如 `harness.js`），别硬塞。
>
> **页面行为验收全部自动化**（用户要求能自动做的验收由我们做；不再由控制者手工截图）：`tests/test_ui_page.py`＋`tests/uichrome.py` 是 main 带来的**无头 Chrome 页面行为测试**——`UiChromeCase`（`start_ui()` 起真界面服务、`open_ui()` 打开页面、`click(sel)`、`wait(js, timeout=…)`、`js(expr)`、`texts(sel)`；夹具会跳过没有 Chrome 的机器）。照 `TestBridgeView` 的写法新开 `TestHarnessView(UiChromeCase)`，一条用例验一处，断言只对着页面契约里的 id 与 class：⋯ 菜单出现与两项、「状态…」对话框（本机「—」；对面「正常 · N 秒前」与红字「断开 · <原因>」；时钟差超 `state.clock_warn` 多一行「请校时」）、新建表单（机器下拉：本机／`phase == 'idle'` 的连过的机器各带 ssh 目标／「另一台电脑」；本机已有 zcode 时提交灰＋红字）、提交后虚框行与横带行「建 harness：… － <当前步文案>」、进度对话框按 `harness_flows[].steps` 画（五步＋那段话＋「复制这段话」）、失败那步的「重试」「取消」、提交被 400 拒时表单下面的红字（`textContent`）、删除确认框（列出 agent 名、写明三件事）→ 删除对话框（那段话＋「复制这段话」＋「守护会话不在了，直接删记录」→ 再 `confirm` 一次）。
>
> **现有防线一条不松**：全页只有一处 `fetch(`、不出现 `innerHTML` 等写 HTML 的调用、`/api/` 路径都在白名单里（`test_page_fetches_only_known_api_paths`）、中文串里只用全角逗号（`test_page_copy_uses_full_width_commas`）。用户的 AGENTS.md 的 50% 规则对 `forms.js`／`contacts.js` 适用：改到一半以上时先 `cp` 一个 `.bak` 再整写，全量通过后删备份。
>
> **原文字里仍然有效的**：页面的行为清单（对照 spec §5.10 与已批准的草图）、「＋ 添加成员」的项目下拉按部门的 `projects` 下发、`/api/agent/create` 的请求体带上该部门的 `machine`。`TestPage` 那几条钉子按现在的文件名改（`'新建 harness'` 在 index.html、`'建 harness：'` 在 app.js 等）。
>
> **Task 11 之后补的三处页面行为（R34、R35 与「界面重启后删除还在途」）**：
> - **删除在途的样子**：`harness_flows[]` 里 `kind == 'harness-delete'` 的那条（`machine`、`harness`、`text`）——横带多一行「删 harness：<机器> · <harness> － 等守护会话收尾」，点它（或点 ⋯ → 删除 harness）**直接回到删除对话框**（那段话＋「复制这段话」＋「守护会话不在了，直接删记录」），**不再 POST `/api/harness/delete`**（后端对同部门的第二条请求回 400，R35）。页面加载时若已有在途的删除，对话框自动打开一次（界面重启后续做）；那条从 `harness_flows` 里消失（登记与请求都没了）对话框自关。
> - **兜底按钮的失败**：POST `/api/harness/delete/force` 回 409（登记文件被占用没删成，R34）→ 把应答的 `error` 用 `textContent` 显示在对话框里，对话框不关；回 404 → 对话框关（请求已经不在了）。
> - **删除被拒**：⋯ → 删除 harness → 确认 → POST `/api/harness/delete` 回 400（没有守护会话登记、或删除已在途）→ 关闭对话框，把 `error` 显示在 `#notice`（现有的提示条），不弹第二次确认。
> 这三处各一条 `TestHarnessView` 用例（在途的删除：预置一条 `harness-delete` 请求后开页，断言对话框自动出现、点兜底按钮前没有发过 `/api/harness/delete`——`UiChromeCase` 里给 `window.fetch` 包一层计数即可）。
>
> **Task 12 之后控制者补的两处数据缺口（计划原来漏了页面从哪拿这两样）**
> - **R36——密钥下拉的名字**：`ui.snapshot` 顶层多一个 `pubkeys`（`sorted(remote.pubkey_choices())`：`~/.ssh/*.pub` 的文件名去掉 `.pub`，**只有名字、没有密钥内容**；`remote` 在函数里 import——它顶层拖着 subprocess）。测试放 `tests/test_ui.py::TestHarnessSnapshot`：patch `link.remote.pubkey_choices` → `['id_ed25519']`，断言 `snap['pubkeys'] == ['id_ed25519']`。页面：密钥下拉＝「自动（link 挑第一把）」＋每个名字＋「新建一把」；提交体里 `key` 分别是**省略**／名字／`'new'`。
> - **R37——连接中的那台机器显示 ssh 目标**：`flows.flow_views` 每块多带 `host`（请求记录里的 ssh 目标，没有给 `None`）——新电脑还在连接时机器名没出来（`machine` 是 `null`），虚框行与横带行按计划显示 `<host> · 连接中`。顺手带上 Task 12 评审的 Minor：`machine` 钉型（`None` 或非空字符串，别的类型按 `None`——请求文件手改成 `NaN` 不能让整份快照 500）。测试：`tests/test_flows.py::TestFlowViews` 里补断言（新电脑那条 `machine is None`、`host` 是填的 ssh 目标；手改 `machine` 成数字／NaN 的那条块里 `machine is None`）。
> - Task 12 已经落地的形状（页面按它取值）：`machines[]`＝`{machine, host, port, phase, sync, reason, last_sync, clock_offset}`（`sync` 是原值 `'none'/'online'/'offline'`）；`departments[]` 每项多 `machine_id`（`'local'` 或机器名）、`sync`（本机 `null`；对面 `{state, reason, last_sync, clock_offset}`）、`projects`（标题数组）；`harness_flows[]`＝`{id, kind, machine, harness, steps: [{key, state, note}], text}`（R37 后多 `host`）；顶层 `clock_warn`。`/api/harness/create` 的**必备键是 `harness` 与 `machine`**（页面永远两个都发）；`/api/harness/delete` `{machine, harness}` → `{ok, id}`；`/api/harness/delete/force` `{id}` → 200 `{ok: true}`／404／409；`/api/harness/cancel`、`/retry` `{id}` → `{ok: true}`／404。

> **动 `index.html` 之前先停下来跟用户说一声**：他记过一件事——要把 `index.html` 按功能拆成多个文件、他单独做一次（第五期 spec §8 里也写了）。问他现在先拆还是这一期先在单文件上接着改（第五期界面重做时他选的是「在单文件页面上接着长」）。这一任务还和第五期（worktree 30a8 的 `index.html`）会冲突，合并时谁后谁手工对。

**Files:**
- Modify: `link/static/index.html`
- Test: `tests/test_ui.py::TestPage`（几条钉页面结构的用例跟着改）

**Interfaces:**
- Consumes: Task 12 的快照字段与五条 POST。
- Produces（页面行为，对照 spec §5.10 与已批准的草图）:
  - 部门标题栏右侧 ⋯（鼠标不在标题栏上时不显示，和改名铅笔同一规矩）：`zcode` 类型的部门给「状态…」「删除 harness」；`workbuddy` 部门不给「删除 harness」。状态对话框：机器、守护会话（在线／失联、最近巡检——对面部门的 `last_patrol` 加 `clock_offset` 再比）、成员数、同步（本机「—」；对面「正常 · N 秒前」或红字「断开 · <原因>」；`abs(clock_offset) > 300` 多一行「对面时钟差 X 秒，请校时」）
  - 「＋ 新建部门」→「＋ 新建 harness」。表单：机器（本机／`phase == 'idle'` 的连过的机器各带 ssh 目标／「另一台电脑」）、ssh 目标、端口、密钥（`~/.ssh/*.pub` 的名字＋「新建一把」）、harness 类型（只有 zcode）。本机已有 zcode → 提交灰＋红字「本机已有 zcode，要先删除才能新建」。提交体按 Task 12 的形状（连过的机器带 `machine_id`）
  - 提交那一刻出虚框的部门行（机器名没出来显示 `<host> · 连接中`；点它回到进度对话框）；「进行中的操作」横带多一行「建 harness：<机器或 host> － <当前步文案>」；进度对话框按 `harness_flows[].steps` 画，每一步的 `note` 非空就显示在那一步旁边（③等 router 时是「router 不在线」、失败时是原因），`text` 非空时显示那段话与「复制这段话」按钮，失败那步带「重试」「取消」；提交被 400 拒了把应答里的 `error` 用 `textContent` 显示在表单下面；`harness_flows` 里没有这条了对话框自关
  - 删除：⋯ → 删除 harness → `confirm`（列出一并删掉的 agent 名，写明「会话归档、记录清掉；对面电脑上的代码和数据留着，钩子配置会卸掉」）→ POST `/api/harness/delete` → 对话框给出删除那段话＋「复制这段话」＋「守护会话不在了，直接删记录」（点了再 `confirm` 一次：那几个 ZCode 会话要你自己归档）
  - 「＋ 添加成员」的项目下拉按部门的 `projects` 下发；`/api/agent/create` 的请求体带上该部门的 `machine`
  - 现有防线一条不松：全页只有一处 `fetch(`、不出现 `innerHTML` 等写 HTML 的调用、`/api/` 路径都在白名单里、中文串里只用全角逗号

- [ ] **Step 1: 更新 `TestPage`**（先改测试，跑红）

```python
    def test_page_fetches_only_known_api_paths(self):
        allowed = {'/api/state', '/api/department/name', '/api/router/start', '/api/router/stop',
                   '/api/agent/create', '/api/harness/create', '/api/group/create',
                   '/api/agent/delete', '/api/request/cancel', '/api/request/resend',
                   '/api/harness/delete', '/api/harness/delete/force', '/api/harness/cancel',
                   '/api/harness/retry'}
        # ……后面照旧：fetch 只有一处、hits 都在 allowed 里、POLL_MS = 2000……

    def test_page_has_harness_menu_forms_and_dialogs(self):
        for needle in ('新建 harness', '另一台电脑', '新建一把', '本机已有 zcode，要先删除才能新建',
                       '复制这段话', '守护会话不在了，直接删记录', '删除 harness', '状态…',
                       '建 harness：', '连接中', '请校时', 'state.harness_flows', 'state.machines'):
            self.assertIn(needle, self.html, msg=needle)
        self.assertNotIn('新建部门', self.html)
```

`test_page_has_the_write_forms_and_double_confirm` 里的 `'新建部门'` 换成 `'新建 harness'`；`test_page_requests_strip_and_ghost_rows` 里的 `'建部门'` 换成 `'建 harness'`（横带那行的文案前缀）。

- [ ] **Step 2: 跑，确认失败**

Run: `pytest tests/test_ui.py -q -k TestPage`
Expected: 新加与改过的几条 FAIL。

- [ ] **Step 3: 实现页面**。按用户 AGENTS.md 的 50% 规则：先 `cp link/static/index.html link/static/index.html.bak`，改完全量通过后删备份。数据一律 `textContent` 落到节点上，对话框与菜单照现有弹层的做法（遮罩上按下才关、IME 组合中的回车不提交）。

- [ ] **Step 4: 全量＋浏览器核对**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`。
再用 control-browser 技能起一个临时数据根的界面（`LINK_DATA` 指到临时目录，预置一台 `idle` 的机器、一条停在 `paste` 的流程、一条 `harness-delete` 请求），逐项截图为证：⋯ 菜单、状态对话框、新建表单（本机已有 zcode 时提交灰）、进度对话框（五步＋那段话＋复制按钮）、横带行、删除确认与删除对话框。

- [ ] **Step 5: Commit**

```bash
git add link/static/index.html tests/test_ui.py
git commit -m "feat(rh): 页面——⋯ 菜单、新建 harness 表单、进度对话框、横带行、删除对话框"
```

---

### Task 14: 端到端全链路（两个数据根、假 ssh）＋ spec 回写

> **执行期修订（2026-12-04／05；本块优先于下文原字）**
> - **下文 Interfaces 里 `FakeSsh` 的描述是 R20 之前的（「把 stdin 的 zip 解进…」）——作废**，照下面做。夹具放 `tests/fakessh.py`（R6：把 `tests/test_remote.py` 里的 `_FakeSsh` 及其帮手 `_decode_ps`／`_BANNED_REMOTE`／`PROBE_OK`／`_OPENER` 搬过去，三处共用，`test_remote.py` 改成 import，行为不变）：
>   - `FakeSsh(remote_home)`：在 `_FakeSsh`（按远端命令里的标记作答、真机钉子保留）的基础上让几条分支**真做**，模拟「对面的临时用户目录」`remote_home`：`fetch` 真去中心的 FileServer 取字节（已有）并把取到的 zip 记下来；`unzip` 把最近取到的 zip 解到脚本里的目标目录（命令是 `remote.UNZIP_SCRIPT.format(zip=…, dest=…)` 生成的，从解码后的脚本里取 dest），解完回 `LINK_UNZIP_OK`；`json` 从脚本里取出 `[IO.File]::WriteAllText('<path>', '<json>')` 的路径与内容、真写到那个路径（于是 `install.json` 与 `data/machine.json` 落在 `remote_home/.link_anything/` 下；`data/machine.json` 写完后 `self.remote_store = Store(<那个 data 目录>)`）；`hooks on`／`hooks off`／`sync-probe` 在本进程里跑**真的** `cli.main`：`hooks on`／`off` 调 `cli.main(['hooks', 'on', '--config', <对面临时用户目录>/.zcode/cli/config.json])`（**`--config` 必须显式传**——`cli.CONFIG_PATH` 是模块导入时按 USERPROFILE 算好的常量，事后改环境变量改不动它），调用期间 `mock.patch.dict(os.environ, {'USERPROFILE': str(remote_home)})`——`remote.install_root()`（读 `install.json`，`hooks on` 要它的 python 与 cli）是调用时才读 USERPROFILE 的；`sync-probe` 调 `cli.main(['sync-probe'])`，期间把 `LINK_DATA` 指到对面的数据根。返回 `(rc, 捕获的 stdout, 捕获的 stderr)`（`cli.main` 直接返回退出码；stdout 用 `contextlib.redirect_stdout` 接）。夹具预先在 `<remote_home>/.zcode/cli/config.json` 放一份带用户自己钩子的配置（真实形状：`hooks.events.<事件>` 是组的数组，`hooks.enabled` 为真）。`pyver` 回 `3.12`（探测报有 Python，不走送便携版那一步）。其余分支照 `_FakeSsh`。
>   - `Chain`：`center`（`Store(<tmp>/center-data)`）、`fake = FakeSsh(<tmp>/remote-home)`；起的时候 patch `link.remote.run_ssh`／`run_tunnel_ssh` 成 `fake`、`link.remote.ssh_dir` 成一个放了假私钥的临时目录（照 `tests/test_flows.py::_Flow`）；`deps()`＝`flows._deps({...})`——`test_login`／`pop_key_deploy`／`new_key`／`key_has_passphrase`／`sleep` 是 mock（`sleep` 不能真睡：它的 side effect＝`center.write_heartbeat()` 加一次 `pump()`——`run_create` 等同步那一步靠每「睡」一次推进一轮同步，机器记录的 `last_sync` 才会追上 `deployed_at`），`probe`／`install_remote`／`uninstall_remote` 是**真函数**（ssh 边界已被 patch）；`pump()`＝`sync.Center(center, 'OFFICE-PC', sync.DirectTransport(fake.remote_store)).cycle()` 到不动点，再 `router.run_once(center)`；`remote_cli(argv, sid)`＝在本进程里以对面身份跑真的 `cli.main(argv)`（`LINK_DATA`＝对面数据根、`ZCODE_SESSION_ID`＝sid、`USERPROFILE`＝`remote_home`），返回 `cli.main` 的返回值。
>   - **生产数据隔离**：一切落在临时目录（`remote_home`、中心的临时数据根、对面的临时 config）；**不 patch `USERPROFILE` 到任何真实路径**；不连真 ssh（`FileServer` 只监听 127.0.0.1，取字节用禁代理的 opener）。
> - **第 1 步「机器记录 `OFFICE-PC` 已在、免密已通（夹具预置）」改成**：`machines.new_machine_record(center, 'OFFICE-PC', 'kang@office-pc', port=2222)`，其余照原文字——`flows.run_create(center, rec['id'], chain.deps())` 这一步真的走 `remote.probe` → `remote.install_remote`（经 FakeSsh 在对面临时用户目录里落出 `link/`、`install.json`、`data/machine.json`，再跑真的 `hooks on`），机器名由探测输出里的 `COMPUTERNAME=OFFICE-PC` 来。多两条断言：流程返回 `'paste'` 之后对面临时 config 里有 link 的 3 条钩子、用户的钩子还在；`install.json` 的 python 与 cli 路径是正斜杠形式。
> - **R40（2026-12-05，控制者真机预演抓到的缺陷，随本任务修）——建 harness 的请求会「复活」**：请求推到对面之后，中心这边又改过它（`run_create` 的最后一步把 `step` 换成 `paste`，发生在最后一次对账之后），而对面在下一轮对账之前就跑了 `doorkeeper-join` 把自己那份销账——下一轮 `build_request` 见「清单里的哈希对不上」把改过的请求又推了回去，`apply_response` 见「对面清单里还有」就留着。请求两边都复活、永远收不了尾：界面上那条建 harness 的流程永远停在贴话，`harness_taken` 从此说「那台电脑上已经有 zcode 了」，这时点「取消」还会把一个已经在跑的 harness 的钩子卸掉。生产里的触发窗口是「改请求」到「下一轮对账」之间（活跃期 3 秒以内；router 不在、退避中、拔网线时在对面贴话就会撞上）。修法两处：
>   ①`link/sync.py` 加 `reap_joined_requests(store, machine) -> int`，`Center.cycle()` 开头调：pending 与 claimed 里 `kind == 'harness'`、`norm_machine(machine)` 是这台机器、而那个部门（`dept.dept_id`）**已经有值守登记**的请求——对面上早就 `doorkeeper-join` 办完了——`store.cancel_request(id)` 删掉中心这份，再 `machines.note_deleted(store, 'requests/pending/<id>.json')` 让对面那份下一轮照单删（清单里有它的那些状态才记得上，同 `note_deleted` 的既有语义）。删到了就算这一轮有改动——`cycle()` 不能因为它提前返回 False。
>   ②`link/flows.py` 的 `cancel`：要取消的建 harness 请求，那个部门已经有值守登记时**只删请求**——不卸对面的钩子、不把机器记录放回 idle（那是「取消一个其实已经就位的 harness」）。
>   测试：`tests/test_sync.py` 里照真机的顺序复现（两个数据根、`DirectTransport`）：请求以 `step=sync` 推到对面并到不动点 → 中心 `update_request(step='paste')`（**不**对账）→ 对面在自己的数据根上照 `doorkeeper-join` 的做法登记并销账（直接调 `link.cli.main` 或 store 的方法都行）→ 对账到不动点后：两边都没有这条请求、中心有那份登记、两边一致（`TestFixpoint` 的判法）；`tests/test_flows.py`：`cancel` 对已登记的部门不调 `uninstall_remote`、机器记录不动、请求照删；端到端用例类里加一条同样顺序的（见下面第 2 步的说明）。
> - **第 7 步按 Task 11 的最终形态多三行断言**：`ops.harness_delete` 之后同部门再调一次抛 `ops.Invalid`（R35）；`flows.run_delete_watch` 收尾时经 `deps['uninstall_remote']` 卸钩子——夹具的假 ssh 让 `hooks off` 真的在对面那份**临时** config 上摘掉我们的条目，断言里面不再有 link 的钩子、用户的其它钩子原样在。
> - 这一任务的全链路用假 ssh，**不替代**控制者的真机冒烟：Task 13 之后控制者在对面的临时安装上复跑 `smoke_sync.py`／`smoke_join.py`／`smoke_delete.py`（SDD 工作区，不进仓库）。
> - spec 回写多三处（都是执行期裁定，设计不变）：§5.9 删 harness 补「同部门的删除请求在途时不再写第二条」「登记文件被占用没删成时请求留在原地，由兜底重试」；§5.12／§7 的边界里写明对面 `inbox/<名>/.lock` 这类锁文件不在同步范围、agent 删除后可能留在对面（零字节、无害）；§5.3 新建流程补一句「建 harness 的请求以那个部门的守护会话登记在了为准收尾（对账每轮开头收掉已登记却还在的请求；中心改过的请求不再因对账重推而复活）」。§5.10 状态对话框补一句「对面部门的在线／失联按补了时钟差的巡检时间判」（R38）。

**Files:**
- Test: `tests/test_e2e.py`（追加一个用例类）
- Modify: `docs/superpowers/specs/2026-12-02-link-anything-remote-harness-design.md`（§5.3、§6 两处与实现对齐）

**Interfaces:**
- Consumes: Task 1–12 全部。
- Produces: 测试里的总夹具 `FakeSsh`（`tests/test_sync.py` 里已有的 `_FakeSsh`、`DirectTransport` 搬到 `tests/fakessh.py`，`test_remote.py`／`test_sync.py`／`test_e2e.py` 共用）：`FakeSsh(remote_store)`——`run_ssh` 的替身：解包那一步把 stdin 的 zip 解进 `remote_store.root` 的旁边（`<remote>/../home/.link_anything/link/`），`hooks on`／`off`／`sync-probe`／`sync` 四条命令直接在远端数据根上调本进程的 `cli.main`（patch `LINK_DATA` 与 `install_root`），其余照 `_FakeSsh` 的标记作答；`exchange(request)`＝`sync.serve_remote(remote_store, request)`。

- [ ] **Step 1: 写端到端用例**（`tests/test_e2e.py` 追加；断言按序，每步都看得见）

`tests/test_e2e.py` 追加用例类 `TestRemoteHarnessChain`，一个用例 `test_full_chain` 走完下面七步（夹具来自 `tests/fakessh.py`；`chain.pump()`＝对账到不动点再 `router.run_once(center)`；`chain.remote_cli(argv, sid)`＝在对面数据根上调本进程的 `cli.main`）。每一步的断言都要落成代码，不许只写注释；断言里的值就是下面这些：

1. **新建**：机器记录 `OFFICE-PC` 已在、免密已通（夹具预置）。`rec = ops.request_harness(center, 'OFFICE-PC', 'zcode')` → `flows.run_create(center, rec['id'], chain.deps())` 返回 `'paste'`；`chain.pump()` 之后对面数据根里有 `agents/r1.json`、`edges/`。
2. **就位**：`chain.remote_cli(['doorkeeper-join', '--machine', 'OFFICE-PC', '--harness', 'zcode', '--token', rec['token']], sid='sess-dk-remote')` 返回 0；`chain.pump()` 之后 `center.doorkeeper_of('OFFICE-PC__zcode')['session_id'] == 'sess-dk-remote'`、`center.request_any(rec['id']) is None`。
3. **添加成员**：对面注册表里有「对面项目」（夹具写进对面的 `projects.json`）并已 `pump`（中心存成 `machines/OFFICE-PC/projects.json`）。`job = ops.request_agent(center, 'OFFICE-PC__zcode', 'r2', '对面的 agent', 'auto', None, project='对面项目')` 不抛；`chain.pump()` 之后对面的 `pending_requests()` 里有 `job['id']`；`wake.gate(remote, 'sess-dk-remote', wake.PATROL_PROMPT, py, cli)` 返回的文本里有 `job['id']`。
4. **注册**：`chain.remote_cli(['register', '--request', job['id']], sid='sid-r2')` 返回 0；`chain.pump()` 之后 `center.agent('r2')['machine'] == 'OFFICE-PC'`，对面的 `remote.agent('r2')` 也在（镜像回来的）。
5. **互发**：`center.add_edge('main', 'r2')`、`chain.pump()`；对面 `remote_cli(['send', '--body', 'hi'], sid='sid-r2')`、`chain.pump()` → 中心 `inbox/main/` 恰好一个文件；中心 `center.enqueue_msg('main', 'yo')`、`chain.pump()` → 对面 `inbox/r2/` 恰好一个文件。
6. **叫醒**：`wake.sweep(center, ts=now() + 3600.0)`（把 r2 看成空闲）→ 中心写出 `queue/wake/r2.json`；`chain.pump()`；对面 `remote.claim_wake('OFFICE-PC__zcode')` 返回的名单里有一个名字 `r2`；`chain.pump()` → `center.wake_state('r2')['claims'] == 1`、中心与对面的 `queue/wake/` 都空、两边的 `archive/wake/` 各有那一个文件。
7. **删除**：`leave = ops.harness_delete(center, 'OFFICE-PC', 'zcode')` → `leave['sessions'] == ['sid-r2']`、`leave['doorkeeper_sid'] == 'sess-dk-remote'`；`chain.pump()`；对面 `remote_cli(['doorkeeper-leave', …, '--token', leave['token']], sid='sess-dk-remote')` 返回 0；`chain.pump()`；`flows.run_delete_watch(center, leave['id'], chain.deps())` 返回 `'done'` → `center.doorkeeper_of('OFFICE-PC__zcode') is None`、`center.pending_requests() == []`、`center.list_agents()` 里没有 r2、`machines.get_machine(center, 'OFFICE-PC')` 的 `phase == 'idle'` 且 `hooks_installed is False`。

- [ ] **Step 2: 跑，确认失败**——哪一步红就是哪一段没接上，回去补那一段（不许改断言迁就实现）。

Run: `pytest tests/test_e2e.py -q -k RemoteHarnessChain`

- [ ] **Step 3: spec 回写**（只改与实现不一致的句子，不改设计）：§5.3「请求删掉」→ 失败的请求留着带 `failed` 给对话框显示原因；§6 请求记录多 `failed` 字段、`/api/harness/create` 的请求体说明 `machine_id` 优先于 `machine`、`key` 取值 `null｜.pub 名｜'new'`；§5.6 归属表下补一句「对面归属的文件从清单里消失时中心也删自己那份（镜像删除）」与「router 处理完 `queue/{msgs,regs,caps}`、巡检清零唤醒计数时把路径记进待删名单」。

- [ ] **Step 4: 全量跑通**

Run: `python -m pytest tests/ -q`
Expected: `0 failed`。

- [ ] **Step 5: Commit**

```bash
git add tests/fakessh.py tests/test_e2e.py tests/test_remote.py tests/test_sync.py docs/superpowers/specs/2026-12-02-link-anything-remote-harness-design.md
git commit -m "test(rh): 远端 harness 全链路端到端；spec 与实现对齐"
```

---

### Task 15: 本机迁移＋真机全链路验收（主会话做）

不是 TDD 任务。按 spec §5.5「本机的迁移」十步与 §10 第 8–13 条做，每一步以数据为证，结果写进 spec §10 的「验收记录」。**每一步动生产数据之前都先跟用户说一句、等他点头**——这一轮动的是正在跑的 router、界面、守护会话和 `~/.zcode/cli/config.json`。

**Files:** Modify（只回写）`docs/superpowers/specs/2026-12-02-link-anything-remote-harness-design.md` §10

- [ ] **Step 1: 迁移前清点**。只读地数仓库 `data/` 的文件数与关键记录数（agent、边、`doorkeepers/`、`archive/` 各多少），记下来。
- [ ] **Step 2: 停 router 与界面**（界面上的按钮；停不了再 `router.stop`），确认进程退出。
- [ ] **Step 3: 复制数据**。`data/` → `%USERPROFILE%\.link_anything\data\`，两边文件数一致；仓库里那份原样留着当备份。
- [ ] **Step 4: `install`**。在仓库里跑 `python link/cli.py install`；核对 `install.json` 与 `config.json` 里的钩子命令指向装好的那份（不回显 `config.json` 的内容——只 grep 钩子那几行）。
- [ ] **Step 5: 从装好的那份起界面与 router**（`& <python> $env:USERPROFILE\.link_anything\link\cli.py ui`，PowerShell 要 `&`）；核对界面里 agent、边、`workbuddy` 部门的两个服务身份、归档数目与第 1 步一致。
- [ ] **Step 6: 删本机 zcode**。界面 ⋯ → 删除 harness → 确认；把删除那段话贴进**旧的**守护会话（它归档 main、timer 和自己；`doorkeeper-leave` 在旧数据目录里找不到请求会报错，模板写了照做）；点「守护会话不在了，直接删记录」。
- [ ] **Step 7: 重新新建本机 zcode**。界面「＋ 新建 harness」选本机，把那段话贴进一个新会话；核对新的守护会话登记出现、定时任务在跑（`wake.patrol_stale` 为假）；新会话第一次工具调用被自动放行（应用日志里 `hook.run` 的来源路径是装好的那份）。
- [ ] **Step 8: 需要的话重加 main、timer**（界面「＋ 添加成员」）。
- [ ] **Step 9: 真机全链路（S5）**。界面提交新建另一台电脑的 harness：弹窗输密码 → 免密通 → 部署 → 同步 → 那段话出现，每步的界面状态与耗时记下来；贴话后那一行自己变在线；添加成员（带那台机器的项目）；两边 agent 互发；对面的空闲 agent 被叫醒并回信；提问；删 harness（对面会话归档、钩子卸掉、同步停、部门消失）；拔网线再插，断开期间的消息不丢不重；本机 harness 删了能重新新建。
- [ ] **Step 10: 回写与收尾**。结果写进 spec §10；用户确认后删仓库里的 `data/`（备份已完成使命）。
- [ ] **Step 11: Commit**

```bash
git add docs/superpowers/specs/2026-12-02-link-anything-remote-harness-design.md
git commit -m "docs(rh): 本机迁移与真机全链路验收记录"
```

---

## 执行期裁定

（执行中发现的、只有用户能答或偏离 spec 的事，记在这里：编号、问题或决定、时间、谁定的。）

- **R20（2026-12-04，控制者裁定，依 Task 5 真机实测）**：对面的 sshd 上标准输入不可用、scp／sftp 不通，反向隧道与标准输出可靠。送文件（代码包、便携版 Python）改走反向隧道，同步协议改成「请求经隧道用 HTTP 取、应答走标准输出」。偏离 spec §5.5／§5.6 原文，已回写 spec；Task 6／8／9 开头的修订块是执行依据。
- **R21（2026-12-04，用户要求的待办）**：「ssh 之后对面没有 Python」的处理策略——探测顺序改成便携版位置 → 机器级 PATH → 注册表；没有 Python 时由中心把官方便携版（钉死 SHA-256）经隧道送过去解到 `~/.link_anything/python/`；本机没有这个包就停下并给出下载地址与放置路径。已回写 spec §5.5 的 1b。
- **R22（2026-12-04，控制者）**：对面的 sshd 以微软版 OpenSSH 为前提（用户名写法、管理员账户读的公钥文件、远端命令行都按它来；老版 MSYS2 系的 sshd 与产品不兼容）。真机这一台是手工装的，弹窗部署公钥的机制没有在真机上验证，留到 S5。
- **R23（2026-12-04，事故记录）**：给对面的一个脚本把目录联接当成了专用目录，改了操作者真实主目录与 `.ssh` 的权限、弄断了其 scp；已恢复原状。整改：对面上任何修改之前先单独做只读勘察（联接、目录内容、权限现状）并备份权限；这条写进了长期记忆。
- **R34（2026-12-04，控制者裁定，Task 11 评审）**：删守护会话登记时文件被占用删不掉，不算注销成功——`doorkeeper-leave` 报错退出、请求留在原地，兜底返回失败、不销账；登记文件本来就不在算成功。否则会留下「登记还在、请求没了」、谁也收不了尾的状态。
- **R35（2026-12-04，控制者裁定，Task 11 真机冒烟）**：同一个 harness 的删除请求在途时，再点删除不写第二条请求（回「这个 harness 的删除已经在进行中」）——第二条的令牌没人用，会永远留在待办里。界面上在途的删除直接回到原来的对话框（Task 13）。
- **R36（2026-12-04，控制者裁定，Task 13 派发前）**：计划漏写了新建表单「密钥」下拉的数据来源——快照顶层多一个 `pubkeys`（本机现有公钥的名字，不含密钥内容）。
- **R37（2026-12-04，控制者裁定，Task 13 派发前）**：新建流程的视图多带 ssh 目标——新电脑还在连接时机器名没出来，页面要显示 `<host> · 连接中`。
- **R38（2026-12-05，控制者裁定，Task 13 评审）**：对面部门的值守「在线／失联」判定要补对面的时钟差——巡检章是对面机器按自己的时钟盖的；改在快照一侧（`wake.patrol_stale` 多一个 `clock_offset` 参数），页面不抄阈值常数。
- **R39（2026-12-05，控制者裁定，Task 13 评审期间发现）**：`link status` 里对面部门的失联判定要把部门 ID 拼对（`<机器>__<harness>`），并同样补时钟差。
- **R40（2026-12-05，控制者裁定，真机预演抓到）**：建 harness 的请求以「那个部门的守护会话登记在了」为准收尾——对账每轮开头把已登记却还在的建 harness 请求收掉（中心删、对面照单删）；取消一个已登记的建 harness 请求时不动钩子与机器记录。原因：中心改过的请求会在对面销账之后被对账再推回去、两边都复活。

- **R41（2026-12-05，控制者裁定，真机预演抓到）**：「对面没有 Python」时探测不抛错——把结果原样交给送便携版那一步（原实现一看到没有 Python 就停，送便携版那段成了死代码）；配置文件找不到照旧停下报原因。
- **R42（2026-12-05，控制者裁定，真机预演抓到）**：router 发给 agent 的欢迎信，命令行里的 python 与 cli 按 agent 所在的机器取（原来一律用中心自己的路径，对面机器上不存在）。
- **R43（2026-12-05，控制者裁定，Task 14 修复轮发现）**：登记令牌的首字符保证是字母或数字——贴话里是 `--token <值>` 的空格写法，以 `-` 开头的值会被命令行参数解析当成选项（约 1.6% 的新建／删除会在对面上失败）。
- **R44（2026-12-07，控制者裁定，Task 15 真机验收抓到）**：跨机清单判据不要求对端的注册记录——对面镜像盘上只有本机自己的 agent 记录（会话 ID 不外送），edges/ 与 caps/ 全镜像；`_peer_caps` 原来要求「注册记录还在」，远端 agent 的能力清单因此恒为空、永远不知道能问谁（main2 看不见 timer 的报时）。判据改为＝双向边＋caps 文件在（正常删除路径连 caps 与边一起删，孤儿 caps 只可能来自手改）；清单与路由继续共用这一个判据。
- **R45（2026-12-07，控制者裁定，Task 15 真机验收抓到）**：同步的 ssh 带 `CREATE_NO_WINDOW`——同步线程跑在无控制台的 router（DETACHED_PROCESS）里，Windows 会给它起的每条 ssh 配一个新控制台窗口，活跃期每 3 秒一弹；预演没暴露是因为中心代码当时跑在带控制台的冒烟脚本里。`pop_key_deploy` 的弹窗是给操作者输密码的，故意不动。
- **R46（2026-12-07，控制者裁定，Task 15 收尾真机抓到）**：同步线程的自举死角——`next_delay` 在线程还没有属于自己的上一轮（`_last_cycle=None`）时照搬整段间隔，`delay` 永远到不了 0；若重启那一刻盘面恰好无差异（`due` 为假），线程从此空转、同步不再跑。17:39 一次空闲中的 router 重启让同步停了 80 分钟才被发现（心跳正常、零失败计数、零报错——线程压根没出手；此前每次重启都赶上活跃期，`due`＝真掩盖了死角；测试夹具的盘面永远是冷启动，同样复现不了）。修＝线程没有自己的上一轮时给 0：开局先对一轮账（重启落在退避期内时也只多试一次 ssh，之后 BACKOFF 照常倒数）。

### 其余执行期裁定（任务执行中记在台账里的，收尾时补记；编号沿用台账）

- **R1（Task 4）**：`last_ok` 是同步状态文件的键、机器记录里叫 `last_sync`——一条测试的字段名改正。
- **R2（Task 10）**：流程测试把 `~/.ssh` patch 到临时目录并放一把假公钥（测试不碰真实的 `~/.ssh`）。
- **R3（Task 10／12）**：本机新建先确认装了 link（没装就停在贴话并写原因）；贴话生成失败时快照不 500、原因挂在当前步。
- **R4（Task 9）**：同步线程的等待走注入的 sleep、每段不超过 0.5 秒（`stop()` 半秒内生效）。
- **R5（Task 8）**：镜像删除只看上次清单里有的对面归属路径（中心自己的归档从没进过清单，碰不到）。
- **R6（Task 14）**：假 ssh 夹具搬到 `tests/fakessh.py`；`DirectTransport` 留在 `link/sync.py`（计划写反了文件）。
- **R7（Task 1）**：界面快照里部门的 ID 按（harness, 机器）拼，本机的显示名换回 local；两条钉旧语义的测试按新语义改期望。
- **R8（Task 1）**：接受点名之外的机械改动（`wake.claim` 的参数名、断言补 `machine: 'local'`）。
- **R9（Task 1）**：harness 名含 `__` 会让部门 ID 拆错——不处理（harness 类型是封闭集合，只有 zcode）。
- **R10（Task 2）**：项目注册表——machine 是 `local` 或等于本数据根自己的机器名时读根目录的 `projects.json`，别的读 `machines/<机器>/projects.json`。
- **R11（Task 2）**：对面的 `register` 不落活跃字段（只归心跳文件）。
- **R12（Task 2）**：一条测试中间补一步 router 裁决（注册只入队、记录由 router 落）。
- **R13（Task 2）**：一次提交多带两个计划点名要改的文件。
- **R14（Task 3）**：欢迎信里的命令路径读安装记录，没有记录才退回常量。
- **R15（Task 3）**：`remote.py` 顶层只 import 轻量模块（钩子每次冷导入都付这份钱）。
- **R16（Task 3）**：ZCode 钩子配置是「组」结构——`hook_cmd` 返回内层条目、`hooks on` 在组内增换、`hooks off` 跨组摘、用户自己的钩子保留。
- **R17（Task 4）**：公钥相关三个小函数各补一条测试。
- **R18／R19（Task 4）**：远端命令行各段加引号、不整体再包一层（真机实测推翻了「整体包一层」）；弹窗标题经 `cmd /k title … & ssh …` 链（标准库的 subprocess 传不了窗口标题）。
- **R24（Task 5b）**：传给对面 python 的 `-c` 代码只用单引号（PowerShell 5.1 传参时吃掉内层双引号）。
- **R25（流程）**：凡改远端命令的任务，交回后控制者都在对面上只读实测一遍（mock 的 ssh 比真机宽容）；后来发展成「生产代码整条路＋真线程」的真机预演——把对面的用户目录指到 `%TEMP%` 下的临时目录，真实的安装目录与 ZCode 配置不碰——R40–R42 都是它抓到的。
- **R26（Task 7）**：清单里路径不合法的本地文件跳过（不让一个手改的怪文件名把每一轮对账都卡死）。
- **R27（Task 8）**：`sync_command` 的 url 参数由 Task 8 先加（计划把它排在后面的任务）。
- **R28（Task 8）**：对面的心跳文件每轮重发——接受（几百字节一轮，不影响节奏）。
- **R29（Task 8）**：一轮对账结束时的状态落盘改成锁内合并（待删名单取并集、其余取本轮），不整份覆盖。
- **R30（Task 8）**：应答的处理顺序定为 校验→时钟差→收文件→换清单→消费→镜像删除→划掉。
- **R31（Task 8）**：时钟公式在往返之后取中心时间：(中心时间 − 半个往返) − 对面时间。
- **R32（Task 8→9）**：收对面的文件之前，抑制名单要在锁内重读一次盘上的（并上内存里的）。
- **R33（Task 10）**：「那台电脑上已有 zcode」的判定里，机器名还不知道的在途请求不算任何一台的。

### 终审后明确不修、记录在案的（2026-12-05，整分支终审＋一轮修复之后）

- `_router_start`／`_bridge_toggle` 的错误回应先于释放锁发出（毫秒级窗口、语义仍真；测试改成限时轮询，产品侧未动——要不要修由用户定）。
- `_patch_config` 与 ZCode 应用并发写 `config.json` 的丢更新窗口（毫秒级；跨进程锁不在这一期）。
- 空闲稳态下同步线程每 0.5 秒把中心归属的文件全量算一遍哈希（spec 的节奏要求；规模大了再优化）；归档清单每轮全量带（§8 已列「改增量」为后续）。
- `is_remote_owned` 不按机器收窄（可信对端模型下的纵深防御）；`Supervisor.stop()` 不 join 线程。
- `quote_cmd` 的段内 `%VAR%` 会被 cmd 展开（探测输出含 `%` 的路径极罕见）；`fetch_file` 的 120 秒超时在慢网下偏紧（重试可过）。
- `is_ours` 按结构判定、不看路径（R16 的取舍：理论上会误摘用户自己的 `type=process` 且参数尾两项恰为 `['hook', <事件>]` 的条目）。
- `cancel` 与「登记还在对账路上」的窗口（页面上取消只在失败步出现，从页面走不到）。
- `harness_delete` 成员删除没有部分失败语义（再点一次能补齐）；`machines.delete_machine` 是没有调用点的预留能力。
- 对面写的时间戳（`wakestate.claimed_at` 等）在中心参与比较时没补时钟差（差几秒无碍，差到分钟级才错；界面有「请校时」）。
- 修复波复审记的三条：页面的在途守卫是模块级的（长取消期间别的流程对话框的重试／取消也点不动）；host 白名单含一个字面空格（host 只进 argv、无注入面）；「正在取消…」的提示可能被周期重画冲掉。
- 真机上仍未验证（留本机迁移之后）：密钥部署弹窗、对面真实 ZCode 配置上的那一次 `hooks on`、真实 ZCode 会话里照贴话执行的 `doorkeeper-join`／`doorkeeper-leave`、拔网线、长时间运行。
