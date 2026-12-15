# ssh 项目源里的成员（171 docker 接成一台机器）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 link 界面里给本 ZCode 经 ssh 接入的项目（171 docker 的 drive2gauss／nurec／
reality_view）添加成员，和给 changan 添加一样；值守住在容器里、用后台挂等命令触发。

**Architecture:** 把 171 docker 当成 link 的一台机器（机器记录 `kind='source'`）：容器里装
一份 link（`/root/.link_anything`）＋ZCode 钩子，经现有 ssh 反向隧道协议和本机对账；
项目注册表放开 `remote:server:<uuid>` 条目；值守由用户在那台机器的项目里手动开一个会话、
贴 source 版开场白建立，由新的后台命令 `doorkeeper-wait` 兜住待办/名单（有就退出打印注入
文本、没就等）；建成员/唤醒/收发/问答/带文件全复用现有跨机机制。

**Tech Stack:** 纯 Python 标准库（3.10 兼容）、Windows 本机开发测试（unittest）、Linux 容器
（Ubuntu 24.04，python3 3.10.18）为目标对端、原生 JS 页面。

**Spec:** `docs/superpowers/specs/2026-12-15-link-anything-remote-project-agents-design.md`

## Global Constraints

- 新代码必须兼容 Python 3.10（容器是 3.10.18）：不用 3.11+ 才有的语法/库；本机 3.12 同跑。
- 机器记录新字段 `kind`：`'source'`＝本 ZCode 的 ssh 项目源；缺字段＝现有类型（Windows
  harness 机器）。容器 `data/machine.json`：`{"machine": "<机器名>", "kind": "source",
  "installed_at": <ts>}`。
- `source_server_id` 只允许 `local` 或严格格式 `remote:server:<8-4-4-4-12 小写十六进制
  UUID>`（写侧、读侧、注入三处同一规则）。
- `doorkeeper-wait` 缺省超时 `1800` 秒；轮询用现有 `wake.WAIT_POLL = 0.3`；心跳盖
  `last_patrol` 的间隔 ≤ 60 秒（取 `30.0`）；`patrol_stale` 阈值 600 秒不变。
- 既有常数不动：sync 的 `ACTIVE_INTERVAL = 3.0`／`IDLE_INTERVAL = 15.0`／
  `CYCLE_TIMEOUT = 20.0`／`BACKOFF`；blobs 的 `MAX_FILE_BYTES = 1 << 30`／`MAX_FILES = 8`／
  `BLOB_CAP = 10 << 30`。
- 值守注入文本只含受控值；项目标题与任何表单值不进注入（沿用 ui-3 §5.7／ui-4 §5.9）。
- 不改容器里 ZCode 服务进程、不杀会话；安装只碰 `~/.link_anything` 与
  `~/.zcode/cli/config.json`；`hooks on` 保留配置文件原权限位。
- Windows 路径（`quote_cmd`、`install_remote`、`probe`、`ensure_python`、`pop_key_deploy`）
  行为不变，Windows 既有测试必须保持绿。
- 测试命令是 `python -m unittest …`（没有 pytest）；全量：
  `python -m unittest discover -s tests -t .`。Linux 容器里不要求 100%（Windows 专用的
  除外，见 spec §3.7）。
- 贴话/模板里命令行一律写全 `"<py>" "<cli>" …`，不写裸 `link`（容器 `/usr/bin/link` 是
  coreutils）。

## Review Focus

读代码时最容易漏掉、但会咬人的五类输入/条件（每条在对应任务里有测试钉住）：

1. 手工改坏的注册表条目：`remote:server:` 后带引号／换行／大写／非 UUID → 收不进暂存、
   换不了正本、读不出、进不了注入（Task 2）。
2. source 请求的机器名不合法（空、`local`、`link`、`new`、含 `__`、已有同名记录）或
   `machine_kind` 是怪类型 → 400 `Invalid`，一条请求都不写（Task 3）。
3. `doorkeeper-wait` 未登记、挂等中途换值守 → 不能误认领，立即退出并给固定提示；挂等超时
   给固定重挂提示（Task 7）。
4. 待办数据坏掉（读不出、非 UTF-8 请求文件）时 `doorkeeper-wait` 不能把值守打死——
   `claim_requests` 的 `ValueError／OSError` 按 gate 的旧规矩吞掉，本轮待办按空（Task 7）。
5. 命令拼装到 POSIX 对端：含空格/引号的路径要 `shlex.quote`（`quote_sh`），host 白名单拦
   以 `-` 开头和 cmd 元字符（Task 3／4）。

---

## File Structure

- `link/store.py` — `source_server_ok()` 格式校验、`Store.machine_kind()`、`projects_add`／
  `_check_project_entry`／`project_by_title` 三处放开远端源条目。
- `link/machines.py` — `MACHINE_FIELDS` 加 `kind`。
- `link/ops.py` — `request_harness(..., machine_kind=None)` 的 source 校验与请求形状。
- `link/ui.py` — `/api/harness/create` 把 `machine_kind` 传下去；`_machines_section` 加 `kind`。
- `link/remote.py` — `quote_sh`、`POSIX_PROBE_SCRIPT`／`posix_probe`、`tar_link_dir`／
  `install_remote_posix`；`sync_command`／`blob_fetch_command`／`blob_send_command` 加
  `style` 参数；`uninstall_remote` 按 kind 选风格。
- `link/sync.py` — `SshTransport.exchange` 按 `rec['kind']` 选引用风格（协议不变）。
- `link/transfer.py` — `SshChannel.run` 的 blob 命令按 `rec['kind']` 选引用风格。
- `link/wake.py` — `patrol_text()` 从 `gate` 抽出的共用注入逻辑、`doorkeeper_wait()` 循环、
  `DOOR_WAIT_TIMEOUT`／`HEARTBEAT_INTERVAL`／`WAIT_TIMEOUT_HINT`／`WAIT_STOPPED_HINT`、
  `opening_prompt_harness_source`／`leave_prompt_harness_source`。
- `link/cli.py` — `doorkeeper-wait` 子命令与 `_cmd_doorkeeper_wait`；`_patch_config` 保留
  原文件权限位（非 Windows）。
- `link/flows.py` — `_run_create_source`（run_create 的 source 分支，含抽出的
  `_pick_key`／`_wait_for_sync`）、`opening_text`／`leave_text` 按 kind 选 source 模板。
- `link/static/forms.js` — 新建 harness 表单加「机器类型」单选、source 时显示机器名并提交
  `machine_kind`。
- `tests/` — `test_store.py`、`test_machines.py`、`test_ops.py`、`test_ui.py`、
  `test_remote.py`、`test_sync.py`、`test_transfer.py`、`test_cli.py`、`test_wake.py`、
  `test_flows.py`、`test_ui_page.py`、`test_ops.py::_pid_alive` 等。

---

### Task 1: Linux 兼容的三处测试修复

**Files:**
- Modify: `tests/test_ops.py:20-41`（`_pid_alive`）
- Modify: `tests/test_ui.py:317`（`'a<b'` → `'a/b'`）
- Modify: `tests/test_ui.py:765`（排序期望）

**Interfaces:**
- Consumes: 无。
- Produces: 无（纯测试助手与夹具修复；生产代码不改）。

- [ ] **Step 1: 改 `_pid_alive` 的 POSIX 分支认僵尸进程**

`tests/test_ops.py` 现有 POSIX 分支是 `try: os.kill(pid, 0) … return True`。改成：

```python
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open('/proc/%d/stat' % pid, 'rb') as f:
            stat = f.read().decode('ascii', 'replace')
        state = stat.rsplit(')', 1)[1].split()[0]
        return state != 'Z'
    except (OSError, IndexError):
        return True
```

- [ ] **Step 2: 改 `test_wrong_shaped_wake_state_and_heartbeat_are_reported_not_fatal` 的非法文件名**

`tests/test_ui.py:317`：`write_json(self.store.agents_dir / 'G.json', {'name': 'a<b', 'session_id': 'sid-G'})`
里的 `'a<b'` 改成 `'a/b'`（两个系统上拼 `wakestate/a/b.json` 都会 OSError；`<` 在 Linux 上
是合法文件名，所以 Linux 上不报错）。断言其余不变。

- [ ] **Step 3: 改 `test_rename_department_through_http` 的排序期望**

`tests/test_ui.py:764-765` 的

```python
        self.assertEqual([d['machine'] for d in ui.snapshot(self.server.store)['departments']],
                         ['BOX2', ops.this_machine()])
```

改为 `sorted(['BOX2', ops.this_machine()])`（容器 hostname 以数字开头，ASCII 排在 `BOX2`
之前）。

- [ ] **Step 4: 跑这两个测试文件**

Run: `python -m unittest tests.test_ops tests.test_ui -q`
Expected: OK（Windows 上）。

- [ ] **Step 5: Commit**

```bash
git add tests/test_ops.py tests/test_ui.py
git commit -m "fix(tests): Linux 兼容：僵尸 pid、非法文件名字符与机器名排序的夹具"
```

---

### Task 2: 项目注册表接受远端源条目（store.py）

**Files:**
- Modify: `link/store.py:76-87`（`_check_project_entry`）、`link/store.py:1045-1058`
  （`project_by_title`）、`link/store.py:1095-1117`（`projects_add`）、`link/store.py:150-163`
  附近（`machine_token` 旁边加 `machine_kind`）
- Test: `tests/test_store.py`（`TestProjects` 一带，现有 `test_projects_add_skips_remote`
  在 736 行附近）

**Interfaces:**
- Consumes: 现有 `Store`、`_UUID_RE`、`read_json`。
- Produces（后续任务用）:
  - 模块级 `SOURCE_ID_RE: re.Pattern`（`\A(?:local|remote:server:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\Z`）
  - `def source_server_ok(value) -> bool`
  - `Store.machine_kind(self) -> str`（读 `data/machine.json` 的 `kind`，非空字符串才给，
    否则 `''`；与 `machine_token()` 同样每次读盘、宽容）

- [ ] **Step 1: 写失败测试（tests/test_store.py 的 `TestProjects` 类里加）**

```python
    def test_source_server_ok_formats(self):
        from link.store import source_server_ok
        u = '60ac9568-9a4f-478f-859e-70617e5eb9b0'
        self.assertTrue(source_server_ok('local'))
        self.assertTrue(source_server_ok('remote:server:' + u))
        for bad in ('', 'local ', 'remote:server:', 'remote:server:XYZ', 'remote:server:' + u.upper(),
                    'remote:server:"' + u + '"', 'remote:server:' + u + '\n', None, 5):
            self.assertFalse(source_server_ok(bad), repr(bad))

    def test_projects_add_accepts_remote_source_on_source_machine(self):
        write_json(self.store.root / 'machine.json',
                   {'machine': '171docker', 'kind': 'source'})
        u = 'd1a181d7-91c0-48f1-8867-75be3aaf5d53'
        self.assertEqual(self.store.projects_add('drive2gauss=%s=remote:server:%s' % (u, U_SRC)),
                         '已暂存项目 drive2gauss')
        self.assertIn('已提交 1 个项目', self.store.projects_commit())
        [p] = self.store.projects()
        self.assertEqual(p['source_server_id'], 'remote:server:' + U_SRC)
        self.assertEqual(self.store.project_by_title('drive2gauss')['project_id'], u)

    def test_projects_add_still_skips_remote_without_source_kind(self):
        # 中心（没有 machine.json）或 kind 不是 source 的数据根：照旧跳过
        self.assertEqual(self.store.projects_add('x=%s=remote:server:%s' % (U_ID, U_SRC)),
                         '已跳过远端项目 x')
        write_json(self.store.root / 'machine.json', {'machine': '171docker'})
        self.assertEqual(self.store.projects_add('x=%s=remote:server:%s' % (U_ID, U_SRC)),
                         '已跳过远端项目 x')

    def test_project_by_title_and_commit_reject_bad_source_ids(self):
        bad = {'title': 'x', 'project_id': U_ID, 'source_server_id': 'remote:server:nope'}
        write_json(self.store.root / 'projects.json', {'projects': [bad]})
        self.assertIsNone(self.store.project_by_title('x'))
        write_json(self.store.projects_staging_path, {'projects': [bad]})
        with self.assertRaises(ValueError):
            self.store.projects_commit()
```

（夹具常量：`U_ID` 用测试文件里已有的 UUID 常量；`U_SRC` 用上面的远端源 UUID，没有就在
类里定义模块级常量 `U_SRC = '60ac9568-9a4f-478f-859e-70617e5eb9b0'`。）

- [ ] **Step 2: 跑测试看红**

Run: `python -m unittest tests.test_store -q`
Expected: FAIL（`source_server_ok` 不存在 / 「已跳过远端项目」）。

- [ ] **Step 3: 实现**

- 模块级：

```python
SOURCE_ID_RE = re.compile(
    r'\A(?:local|remote:server:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\Z')

def source_server_ok(value):
    """项目条目的 source_server_id 是否合法：'local' 或严格格式的 remote:server:<uuid>。"""
    return isinstance(value, str) and bool(SOURCE_ID_RE.match(value))
```

- `Store.machine_kind(self)`：照 `machine_token()` 读 `self.root / 'machine.json'`，取
  `rec.get('kind')`，非空字符串返回，否则 `''`。
- `projects_add`：把
  `if source_server_id != 'local': return '已跳过远端项目 %s' % title`
  改成
  `if not source_server_ok(source_server_id) or (source_server_id != 'local' and self.machine_kind() != 'source'): return '已跳过远端项目 %s' % title`。
- `_check_project_entry`：把「恰为 `'local'`」那两行改成
  `if not source_server_ok(entry.get('source_server_id')): raise ValueError('暂存里有来源不对的项目条目：%r' % (entry,))`。
- `project_by_title`：把末尾的 `and p.get('source_server_id') == 'local'` 改成
  `and source_server_ok(p.get('source_server_id'))`（docstring 同步改一句）。

- [ ] **Step 4: 跑测试看绿**

Run: `python -m unittest tests.test_store -q`
Expected: OK。

- [ ] **Step 5: Commit**

```bash
git add link/store.py tests/test_store.py
git commit -m "feat(store): 项目注册表接受远程源条目（source_server_ok；source 机器照收）"
```

---

### Task 3: 机器记录 `kind` 与 source 建 harness 请求（machines / ops / ui）

**Files:**
- Modify: `link/machines.py:17-19`（`MACHINE_FIELDS` 加 `'kind'`）
- Modify: `link/ops.py:395-447`（`request_harness` 加 `machine_kind=None`）
- Modify: `link/ui.py:1030-1082`（`_harness_create` 传 `machine_kind`）、`link/ui.py:458-478`
  （`_machines_section` 加 `kind`）
- Test: `tests/test_machines.py`、`tests/test_ops.py`、`tests/test_ui.py`

**Interfaces:**
- Consumes: Task 2 的 `source_server_ok`（不用直接调）；现有 `machines.slug_problem`、
  `ops._ssh_target_problem`、`ops.harness_taken`。
- Produces（Task 5／8／9 用）:
  - 机器记录可带 `kind`（`update_machine(..., kind='source')`）
  - `ops.request_harness(store, machine, harness, host=None, port=None, key=None, machine_kind=None) -> dict`
    的 source 请求记录：`{'kind': 'harness', 'machine': <slug>, 'machine_kind': 'source',
    'harness', 'token', 'host', 'port', 'key', 'step': 'key', 'note': ''}`
  - 快照 `machines[]` 每项多 `kind`（字符串或 None）

- [ ] **Step 1: 写失败测试**

`tests/test_machines.py` 里加：

```python
    def test_machine_record_carries_kind(self):
        rec = machines.new_machine_record(self.store, '171docker', 'triton-docker')
        self.assertIn('kind', rec)
        self.assertIsNone(rec['kind'])
        rec = machines.update_machine(self.store, '171docker', kind='source')
        self.assertEqual(rec['kind'], 'source')
        with self.assertRaises(ValueError):
            machines.update_sync(self.store, '171docker', kind='x')   # 不归 router 写
```

`tests/test_ops.py`（`TestRequestHarness` 所在类）里加：

```python
    def test_request_harness_source_records_machine_name(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        self.assertEqual((rec['machine'], rec['machine_kind'], rec['host'], rec['step']),
                         ('171docker', 'source', 'triton-docker', 'key'))
        self.assertEqual(self.store.pending_requests()[0]['machine'], '171docker')

    def test_request_harness_source_rejects_bad_input(self):
        with self.assertRaises(ops.Invalid):
            ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                machine_kind='carrier-pigeon')
        for bad_name in ('', 'local', 'link', 'new', 'a__b', 'a b'):
            with self.assertRaises(ops.Invalid, msg=bad_name):
                ops.request_harness(self.store, bad_name, 'zcode', host='triton-docker',
                                    machine_kind='source')
        with self.assertRaises(ops.Invalid):
            ops.request_harness(self.store, '171docker', 'zcode', machine_kind='source')  # 没 host
        with self.assertRaises(ops.Invalid):
            ops.request_harness(self.store, '171docker', 'zcode', host='-oProxyCommand=x',
                                machine_kind='source')
        machines.new_machine_record(self.store, 'EXISTING', 'kang@x')
        with self.assertRaises(ops.Invalid):   # 已有同名机器记录：source 不重装
            ops.request_harness(self.store, 'EXISTING', 'zcode', host='kang@x',
                                machine_kind='source')
```

`tests/test_ui.py`（harness 路由那一组，`_write('/api/harness/create', …)` 的写法）里加：

```python
    def test_harness_create_accepts_source_machine_kind(self):
        with mock.patch('link.flows.start_create') as start:
            status, body = self._write('/api/harness/create', {
                'harness': 'zcode', 'machine': '171docker', 'machine_kind': 'source',
                'host': 'triton-docker'})
        self.assertEqual(status, 200)
        [rec] = self.store.pending_requests()
        self.assertEqual((rec['machine'], rec['machine_kind'], rec['host']),
                         ('171docker', 'source', 'triton-docker'))
        self.assertTrue(start.called)
        status, _ = self._write('/api/harness/create', {
            'harness': 'zcode', 'machine': '171docker', 'machine_kind': 'nope', 'host': 'x'})
        self.assertEqual(status, 400)
```

- [ ] **Step 2: 跑测试看红**

Run: `python -m unittest tests.test_machines tests.test_ops tests.test_ui -q`
Expected: FAIL（无 `kind` 字段 / `request_harness` 不接受 `machine_kind`）。

- [ ] **Step 3: 实现**

- `machines.MACHINE_FIELDS` 末尾加 `'kind'`。
- `ops.request_harness(store, machine, harness, host=None, port=None, key=None, machine_kind=None)`：
  - `machine_kind` 不是 `None` 或 `'source'` → `raise Invalid('不支持的机器类型')`。
  - `machine_kind == 'source'` 时（在现有 `if machine == 'local'` 分支之前走）：
    - `machine` 非字符串或空 → `Invalid('机器名不合法')`；
    - `slug = machines.machine_slug(machine)`；`slug_problem(slug, host, ops.this_machine(), store)`
      非 None → `Invalid(problem)`；
    - `machines.get_machine(store, slug) is not None` → `Invalid('已有同名机器：%s' % slug)`；
    - `not host` → `Invalid('请填 ssh 目标')`；`_ssh_target_problem(host, port, key)` 非 None →
      `Invalid(problem)`；
    - `harness_taken(store, slug, harness)` → `Invalid('那台电脑上已经有 zcode 了')`；
    - `rec = {'kind': 'harness', 'machine': slug, 'machine_kind': 'source', 'harness': harness,
      'token': token, 'host': host, 'port': port, 'key': key, 'step': 'key', 'note': ''}`，写进
      pending（现有 `store.write_request(rec)`）。
  - 其余分支和校验一字不动（`machine_kind=None` 时行为与现在完全一致）。
- `ui._harness_create`：把
  `ops.request_harness(self.server.store, machine, req['harness'], req.get('host'), req.get('port'), key)`
  改成多传 `machine_kind=req.get('machine_kind')`（`_harness_create` 的 docstring 同步提一句）。
- `ui._machines_section`：每项加
  `'kind': rec.get('kind') if isinstance(rec.get('kind'), str) and rec.get('kind') else None`。

- [ ] **Step 4: 跑测试看绿**

Run: `python -m unittest tests.test_machines tests.test_ops tests.test_ui -q`
Expected: OK。

- [ ] **Step 5: Commit**

```bash
git add link/machines.py link/ops.py link/ui.py tests/test_machines.py tests/test_ops.py tests/test_ui.py
git commit -m "feat: 机器记录 kind 与 ssh 项目源的建 harness 请求校验"
```

---

### Task 4: POSIX 探环境、安装与 hooks 保留权限（remote.py / cli.py）

**Files:**
- Modify: `link/remote.py`（新函数加在 `install_remote` 之后一带；`quote_sh` 放在
  `quote_cmd` 旁）
- Modify: `link/cli.py:740-766`（`_patch_config` 保留原文件 mode）
- Test: `tests/test_remote.py`、`tests/test_cli.py`

**Interfaces:**
- Consumes: 现有 `run_ssh`、`clean_stderr`、`ssh_argv`、`SshError`、`machines.get_machine`、
  `machines.update_machine`、`machines.machine_slug`、`machines.slug_problem`、`ops.this_machine`。
- Produces（Task 8 的 flows 依赖）:
  - `remote.quote_sh(parts) -> str`
  - `remote.POSIX_PROBE_SCRIPT: str`
  - `remote.posix_probe(host, port=None, key=None) -> dict`（键：`os, user, home, python,
    pyver, config, server, host`；问题抛 `SshError` 中文原因）
  - `remote.tar_link_dir() -> bytes`
  - `remote.install_remote_posix(store, machine, host=None, port=None, key=None, info=None) -> dict`

- [ ] **Step 1: 写失败测试（tests/test_remote.py 新增 `class TestPosix(_Home)`）**

用 `mock.patch('link.remote.run_ssh', side_effect=…)` 记录命令并回假输出，不连真机：

```python
PROBE_POSIX = ['LINK_PROBE os=Linux', 'LINK_PROBE user=root', 'LINK_PROBE home=/root',
               'LINK_PROBE python=/usr/bin/python3', 'LINK_PROBE pyver=3.10.18',
               'LINK_PROBE config=/root/.zcode/cli/config.json',
               'LINK_PROBE server=/root/.zcode/server', 'LINK_PROBE host=6cc3b9a62a0b']

class TestPosix(unittest.TestCase):
    def test_quote_sh_quotes_spaces(self):
        self.assertEqual(remote.quote_sh(['/usr/bin/python3', '/root/a b/cli.py', 'x']),
                         "/usr/bin/python3 '/root/a b/cli.py' x")

    def test_posix_probe_ok(self):
        with mock.patch.object(remote, 'run_ssh',
                               return_value=(0, '\n'.join(PROBE_POSIX), '')) as rs:
            info = remote.posix_probe('triton-docker')
        self.assertEqual(info['os'], 'Linux')
        self.assertEqual(info['home'], '/root')
        self.assertEqual(info['python'], '/usr/bin/python3')
        self.assertEqual(rs.call_args[0][3], remote.POSIX_PROBE_SCRIPT)

    def test_posix_probe_reasons(self):
        def run_with(lines):
            return mock.patch.object(remote, 'run_ssh',
                                     return_value=(0, '\n'.join(lines), ''))
        with run_with([l for l in PROBE_POSIX if 'os=' not in l]):
            with self.assertRaisesRegex(remote.SshError, 'Linux'):
                remote.posix_probe('h')
        with run_with([l for l in PROBE_POSIX if 'pyver=' not in l]):
            with self.assertRaisesRegex(remote.SshError, '3.10'):
                remote.posix_probe('h')
        with run_with([l for l in PROBE_POSIX if 'config=' not in l]):
            with self.assertRaisesRegex(remote.SshError, 'ZCode'):
                remote.posix_probe('h')
        with run_with([l for l in PROBE_POSIX if 'server=' not in l]):
            with self.assertRaisesRegex(remote.SshError, 'ZCode'):
                remote.posix_probe('h')
        with mock.patch.object(remote, 'run_ssh', return_value=(255, '', 'Permission denied')):
            with self.assertRaisesRegex(remote.SshError, 'Permission denied'):
                remote.posix_probe('h')

    def test_tar_link_dir(self):
        import io, tarfile
        raw = remote.tar_link_dir()
        names = tarfile.open(fileobj=io.BytesIO(raw), mode='r:').getnames()
        self.assertIn('link/cli.py', names)
        self.assertTrue(all(n.startswith('link/') for n in names))
        self.assertFalse(any('__pycache__' in n or n.endswith('.pyc') for n in names))

    def test_install_remote_posix_sequence(self):
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        seen = []
        def fake_run(host, port, key, command, stdin=None, timeout=20.0):
            seen.append((command, stdin))
            if command.endswith('sync-probe'):
                return (0, 'LINK_SYNC_PROBE machine=171docker python=3.10', '')
            return (0, '', '')
        info = dict(zip(('os', 'user', 'home', 'python', 'pyver', 'config', 'server', 'host'),
                        ('Linux', 'root', '/root', '/usr/bin/python3', '3.10.18',
                         '/root/.zcode/cli/config.json', '/root/.zcode/server', '6cc3b9a62a0b')))
        with mock.patch.object(remote, 'run_ssh', side_effect=fake_run):
            rec = remote.install_remote_posix(self.store, '171docker', info=info)
        self.assertEqual(rec['phase'], 'ready')
        self.assertTrue(rec['hooks_installed'])
        self.assertEqual((rec['python'], rec['cli'], rec['config']),
                         ('/usr/bin/python3', '/root/.link_anything/link/cli.py',
                          '/root/.zcode/cli/config.json'))
        cmds = [c for c, _s in seen]
        self.assertTrue(cmds[0].startswith('mkdir -p /root/.link_anything'))
        self.assertIn('tar -C /root/.link_anything -xf -', cmds[1])
        self.assertIsInstance(seen[1][1], bytes)
        install = [_ for c, s in seen if '/root/.link_anything/install.json' in c][0]
        self.assertEqual(json.loads(install)['python'], '/usr/bin/python3')
        mj = [_ for c, s in seen if '/root/.link_anything/data/machine.json' in c][0]
        self.assertEqual(json.loads(mj)['kind'], 'source')
        self.assertIn('hooks on', cmds[-2])
        self.assertIn('sync-probe', cmds[-1])

    def test_install_remote_posix_failures(self):
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        info = {'os': 'Linux', 'user': 'root', 'home': '/root', 'python': '/usr/bin/python3',
                'pyver': '3.10.18', 'config': '/root/.zcode/cli/config.json',
                'server': '/root/.zcode/server', 'host': 'h'}
        with mock.patch.object(remote, 'run_ssh', return_value=(1, '', 'disk full')):
            with self.assertRaisesRegex(remote.SshError, '代码包'):
                remote.install_remote_posix(self.store, '171docker', info=info)
        def fail_hooks(host, port, key, command, stdin=None, timeout=20.0):
            if 'hooks on' in command:
                return (1, '', 'no config')
            if 'sync-probe' in command:
                return (0, 'LINK_SYNC_PROBE machine=WRONG python=3.10', '')
            return (0, '', '')
        with mock.patch.object(remote, 'run_ssh', side_effect=fail_hooks):
            with self.assertRaisesRegex(remote.SshError, '钩子'):
                remote.install_remote_posix(self.store, '171docker', info=info)
```

`tests/test_cli.py` 加一条（POSIX 才查 mode）：

```python
    def test_hooks_on_preserves_config_mode_on_posix(self):
        if os.name == 'nt':
            self.skipTest('权限位只在 POSIX 有意义')
        cfg = self.tmp / 'config.json'
        cfg.write_text('{}', encoding='utf-8')
        os.chmod(cfg, 0o600)
        cli.hooks_on(cfg)
        self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o600)
```

- [ ] **Step 2: 跑测试看红**

Run: `python -m unittest tests.test_remote tests.test_cli -q`
Expected: FAIL（函数不存在 / 权限位预期。

- [ ] **Step 3: 实现**

- `remote.quote_sh(parts)`：`' '.join(shlex.quote(p) for p in parts)`。
- `POSIX_PROBE_SCRIPT`：固定 sh 脚本（脚本内无用户输入），逐行 `printf 'LINK_PROBE k=%v\n'`：
  `os`＝`$(uname -s)`、`user`＝`$(id -un 2>/dev/null)`、`home`＝`$HOME`、
  `python`＝`$(command -v python3 2>/dev/null)`、`pyver`（有 python 时＝
  `$py -c 'import sys;print("%d.%d.%d"%sys.version_info[:3])' 2>/dev/null`）、`config`（仅
  `[ -f "$HOME/.zcode/cli/config.json" ]` 时打印该路径）、`server`（仅
  `[ -d "$HOME/.zcode/server" ]` 时打印）、`host`＝`$(uname -n 2>/dev/null)`。
- `posix_probe(host, port=None, key=None)`：`run_ssh(host, port, key, POSIX_PROBE_SCRIPT)`；
  退出码非 0 或输出无 `LINK_PROBE ` 行 → `SshError(clean_stderr(err) or '对面没有回应')`；
  解析键值；`os != 'Linux'` → `SshError('对面不是 Linux：%s' % os)`；无 python → `SshError('对面没有 python3')`；
  pyver 主次版本 < (3,10) → `SshError('对面没有 3.10 以上的 python3：%s' % pyver)`；无 config →
  `SshError('对面没有 ZCode 的配置文件：$HOME/.zcode/cli/config.json')`；无 server →
  `SshError('对面没有 ZCode 的服务目录：$HOME/.zcode/server')`；返回 8 键 dict。
- `tar_link_dir()`：构 `io.BytesIO` 上的 `tarfile.open(fileobj=buf, mode='w')`，`arcname=`
  以 `link/` 开头的相对路径逐文件 add（`link = Path(__file__).resolve().parent`；跳过
  `__pycache__` 与 `.pyc`，按排序保证确定性），返回 `buf.getvalue()`。
- `install_remote_posix(store, machine, host=None, port=None, key=None, info=None) -> dict`：
  `rec = machines.get_machine(store, machine)`（None → `SshError('机器记录不在：%s')`），
  缺省从记录取 host/port/key，`info or posix_probe(...)`；`home = info['home']`；
  `root = home + '/.link_anything'`；`py = info['python']`；`cli = root + '/link/cli.py'`；
  `slug_problem(machine_slug(info.get('host') or machine), host, ops.this_machine(), store)`
  **不**对机器名做回显核对（机器名是表单起的，不是 hostname）；`update_machine(computer=info.get('host') or '', python=py, cli=cli, config=info['config'], python_version=info.get('pyver',''), phase='deploying')`；
  `run_ssh(..., 'mkdir -p ' + shlex.quote(root))`（rc 非 0 → `SshError('对面建目录失败：…')`）；
  `run_ssh(..., 'tar -C %s -xf -' % shlex.quote(root), stdin=tar_link_dir(), timeout=120.0)`（rc
  非 0 → `SshError('代码包送不过去：…')`）；写两份 JSON（`mkdir -p` ＋ `cat > <path>` 经 ssh
  标准输入喂 `json.dumps(obj, ensure_ascii=True).encode('ascii')`；`install.json` 字段
  `{'python': py, 'cli': cli, 'installed_at': ts}`；`data/machine.json` 字段
  `{'machine': machine, 'kind': 'source', 'installed_at': ts}`；rc 非 0 → `SshError('对面写
  xxx 失败：…')`）；`run_ssh(..., quote_sh([py, cli, 'hooks', 'on']))` rc 非 0 →
  `SshError('对面装钩子失败：…')`；`update_machine(hooks_installed=True, deployed_at=now())`；
  `run_ssh(..., quote_sh([py, cli, 'sync-probe']))` 首行以
  `'LINK_SYNC_PROBE machine=' + machine` 开头否则 `SshError('对面自检失败：…')`；
  `update_machine(phase='ready')`；`return machines.get_machine(store, machine)`。
- `cli._patch_config`：在 `tmp.write_text(...)` 之后、`replace_retry(tmp, path)` 之前，若是
  POSIX 且 `path.is_file()`，`os.chmod(tmp, stat.S_IMODE(path.stat().st_mode))`（`import stat`
  放函数内或模块顶）。

- [ ] **Step 4: 跑测试看绿**

Run: `python -m unittest tests.test_remote tests.test_cli -q`
Expected: OK。

- [ ] **Step 5: Commit**

```bash
git add link/remote.py link/cli.py tests/test_remote.py tests/test_cli.py
git commit -m "feat(remote): POSIX 探环境与安装、quote_sh、hooks 保留权限位"
```

---

### Task 5: 同步与专线命令按机器 kind 选引用风格

**Files:**
- Modify: `link/remote.py:334-341`（`sync_command`）、`link/remote.py:531-541`
  （`blob_fetch_command`／`blob_send_command`）、`link/remote.py:813-826`（`uninstall_remote`）
- Modify: `link/sync.py:694-714`（`SshTransport.exchange`）
- Modify: `link/transfer.py:565-585`（`SshChannel.run`）
- Test: `tests/test_remote.py`、`tests/test_sync.py`、`tests/test_transfer.py`

**Interfaces:**
- Consumes: Task 4 的 `remote.quote_sh`；机器记录 `kind`（Task 3）。
- Produces（Task 8 的 flows 取消/删除依赖 uninstall 的 posix 支持）:
  - `remote.sync_command(py, cli, machine, url=None, style='cmd') -> str`
  - `remote.blob_fetch_command(py, cli, machine, sha, size, url, style='cmd') -> str`
  - `remote.blob_send_command(py, cli, machine, sha, url, style='cmd') -> str`
  - `style='posix'` 时三处都用 `quote_sh`，缺省 `'cmd'` 行为不变。

- [ ] **Step 1: 写失败测试**

`tests/test_remote.py` 加：

```python
    def test_sync_and_blob_commands_posix_style(self):
        cmd = remote.sync_command('/usr/bin/python3', '/root/.link_anything/link/cli.py',
                                  '171docker', 'http://127.0.0.1:1/t/req.json', style='posix')
        self.assertEqual(cmd, '/usr/bin/python3 /root/.link_anything/link/cli.py sync '
                              '--machine 171docker --url http://127.0.0.1:1/t/req.json')
        cmd = remote.blob_fetch_command('/usr/bin/python3', '/root/a b/cli.py', '171docker',
                                        'a' * 64, 10, 'http://x/y', style='posix')
        self.assertTrue(cmd.startswith("/usr/bin/python3 '/root/a b/cli.py' blob-fetch "))
```

`tests/test_sync.py`（反射 test_sync 里 fake_tunnel 的写法，加一条）待断言：给一个
`kind='source'` 的 rec（`python='/usr/bin/python3'`、`cli='/root/.link_anything/link/cli.py'`），
`SshTransport(rec).exchange(...)` 传给 `run_tunnel_ssh` 的 `command` 以
`/usr/bin/python3 /root/.link_anything/link/cli.py sync --machine 171docker --url` 开头（不含
cmd 风格的双引号）。

`tests/test_transfer.py`：沿用该文件里 `SshChannel` + 假 `runner` 的夹具，把 rec 的
`kind` 设成 `'source'`，断言 blob 命令是 posix 风格（同上的前缀）。

- [ ] **Step 2: 跑测试看红**

Run: `python -m unittest tests.test_remote tests.test_sync tests.test_transfer -q`
Expected: FAIL（`style` 参数不存在）。

- [ ] **Step 3: 实现**

- `remote.py` 三处签名加 `style='cmd'`，内部 `q = quote_sh if style == 'posix' else quote_cmd`，
  把 `quote_cmd([...])` 换成 `q([...])`。
- `sync.SshTransport.exchange`：
  `style = 'posix' if self.rec.get('kind') == 'source' else 'cmd'`，传
  `sync_command(…, style=style)`。
- `transfer.SshChannel.run`：`style = 'posix' if rec.get('kind') == 'source' else 'cmd'`，两处
  传 `style=style`。
- `remote.uninstall_remote`：`style = 'posix' if rec.get('kind') == 'source' else 'cmd'`，
  `run_ssh(..., (quote_sh if style == 'posix' else quote_cmd)([py, cli, 'hooks', 'off']))`。

- [ ] **Step 4: 跑测试看绿**

Run: `python -m unittest tests.test_remote tests.test_sync tests.test_transfer -q`
Expected: OK（既有 Windows 风格用例不变仍绿）。

- [ ] **Step 5: Commit**

```bash
git add link/remote.py link/sync.py link/transfer.py tests/test_remote.py tests/test_sync.py tests/test_transfer.py
git commit -m "feat: 同步/专线/卸载命令按机器 kind 选 POSIX 或 cmd 引用"
```

---

### Task 6: 值守 source 版两段贴话模板（wake.py）

**Files:**
- Modify: `link/wake.py:478-493` 之后（`opening_prompt_harness` 旁加
  `opening_prompt_harness_source`；`leave_prompt_harness` 旁加
  `leave_prompt_harness_source`）
- Test: `tests/test_wake.py`（`TestTemplates` 类）

**Interfaces:**
- Consumes: 现有 `leave_prompt_harness`（对照写法）、`valid_key`。
- Produces（Task 8 用）:
  - `wake.opening_prompt_harness_source(label, machine, harness, token, py, cli) -> str`
  - `wake.leave_prompt_harness_source(label, machine, harness, token, py, cli, sessions, doorkeeper_sid) -> str`

- [ ] **Step 1: 写失败测试（tests/test_wake.py 的 `TestTemplates` 里）**

模板逐字（与 spec §5.5 一致），测试断言全文相等：

```python
    def test_opening_prompt_harness_source_verbatim(self):
        text = wake.opening_prompt_harness_source(
            '171docker', '171docker', 'zcode', 'tok', '/usr/bin/python3',
            '/root/.link_anything/link/cli.py')
        self.assertEqual(text, '\n'.join([
            '你是 link_anything 171docker 机器上 zcode 部门的守护会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。',
            '现在只做下面两步，不做任何别的事。',
            '',
            '第 1 步：用 Bash 运行下面这条命令：',
            '"/usr/bin/python3" "/root/.link_anything/link/cli.py" doorkeeper-join --machine 171docker --harness zcode --token tok',
            '',
            '第 2 步：用 Bash 运行下面这条命令，并且设 run_in_background=true（后台运行，不要等它）：',
            '"/usr/bin/python3" "/root/.link_anything/link/cli.py" doorkeeper-wait --timeout 1800',
            '然后只回复「已就绪」，结束本轮。',
            '',
            '之后的规则：',
            '- 每当收到以「【link 值守】」开头的文本（来自后台任务的返回，或来自用户消息），严格按它下面的说明执行，不要做它没要求的事。',
            '- 每轮把该做的全部做完之后（包括最后一条按说明执行的命令），再用 Bash 以后台方式运行同一条 doorkeeper-wait --timeout 1800 命令一次，然后结束本轮。',
            '- 若后台任务返回的是挂等超时或出错提示：不要做别的，重新以后台方式运行同一条 doorkeeper-wait --timeout 1800 命令，然后结束本轮。',
        ]))
        self.assertNotIn('CronCreate', text)
        from link import cli
        self.assertTrue(cli._is_opening_prompt(text))

    def test_leave_prompt_harness_source_verbatim(self):
        text = wake.leave_prompt_harness_source(
            '171docker', '171docker', 'zcode', 'tok', '/usr/bin/python3',
            '/root/.link_anything/link/cli.py', ['sess-a', 'sess-b'], 'sess-dk')
        self.assertEqual(text, '\n'.join([
            '你是 link_anything 171docker 机器上 zcode 部门的守护会话，操作者要删除这个 harness。请按下面的步骤收尾，不做任何别的事。',
            '',
            '第 1 步：对下面每一个会话各调用一次 SetSessionArchived（archived 填 true）：',
            '- sess-a',
            '- sess-b',
            '',
            '第 2 步：用 Bash 运行下面这条命令（报错也继续做第 3 步）：',
            '"/usr/bin/python3" "/root/.link_anything/link/cli.py" doorkeeper-leave --machine 171docker --harness zcode --token tok',
            '',
            '第 3 步：对会话 sess-dk 调用 SetSessionArchived（archived 填 true）——这就是你自己的会话。',
        ]))
        self.assertNotIn('Cron', text)
```

外加一条空名单/坏 doorkeeper_sid 的兜底断言：`sessions=[]` 时第 1 步下是
`（一个都没有就跳过这一步。）`；`doorkeeper_sid=None` 时末步是
`第 3 步：对你自己这个会话调用 SetSessionArchived（archived 填 true）。`（措辞抄
`leave_prompt_harness` 的同两支）。

- [ ] **Step 2: 跑测试看红**

Run: `python -m unittest tests.test_wake.TestTemplates -q`
Expected: FAIL（函数不存在）。

- [ ] **Step 3: 实现**

按测试里的逐字文本实现两个函数（`sessions` 列表每项一行 `- <sid>`，空给
`（一个都没有就跳过这一步。）`；`doorkeeper_sid` 不合法（`not valid_key`）用「你自己这个
会话」那支）。

- [ ] **Step 4: 跑测试看绿**

Run: `python -m unittest tests.test_wake -q`
Expected: OK。

- [ ] **Step 5: Commit**

```bash
git add link/wake.py tests/test_wake.py
git commit -m "feat(wake): 值守 source 版开场白与收尾贴话（无 CronCreate/CronDelete、后台挂等规则）"
```

---

### Task 7: 值守触发命令 `doorkeeper-wait`（wake.py 抽取 + cli.py 子命令）

**Files:**
- Modify: `link/wake.py:234-302`（把 `gate` 的认领＋拼装抽成 `patrol_text`；`gate` 改为调用
  它）；在 `wait` 之后加 `doorkeeper_wait` 与常量
- Modify: `link/cli.py`：parser 里 `wake-wait` 旁加 `doorkeeper-wait`；`_cmd_wake_wait` 旁加
  `_cmd_doorkeeper_wait`；`main` 的 `if args.cmd == …` 表加一行
- Test: `tests/test_wake.py`、`tests/test_cli.py`

**Interfaces:**
- Consumes: 现有 `wake.gate` 里的全部步骤（`claim`、`store.claim_requests`、
  `store.update_harness_doorkeeper`、`store.should_sync_projects`、`projects_sync_block`、
  `render_jobs`／`render_wake`／`render_wait`、`_job_blocks`）、`WAIT_POLL`。
- Produces（Task 8 的模板与真机用）:
  - `wake.DOOR_WAIT_TIMEOUT = 1800.0`、`wake.HEARTBEAT_INTERVAL = 30.0`
  - `wake.WAIT_TIMEOUT_HINT`（固定句）、`wake.WAIT_STOPPED_HINT`（固定句）
  - `wake.patrol_text(store, dept, py, cli, ts=None) -> str | None`
  - `wake.doorkeeper_wait(store, sid, py, cli, timeout=DOOR_WAIT_TIMEOUT, sleep=time.sleep,
    clock=now) -> str`
  - `cli.py` 子命令 `doorkeeper-wait [--timeout 秒]`（缺省 `wake.DOOR_WAIT_TIMEOUT`）

- [ ] **Step 1: 写失败测试（tests/test_wake.py 新增 `class TestDoorWait(_WakeTest)`）**

```python
class TestDoorWait(_WakeTest):
    def test_patrol_text_equals_gate_injection(self):
        # gate 重构的回归：同样的夹具下 gate(巡检提示) 的注入文本 == patrol_text(...)。
        # 认领会把待办销账，所以两次调用各建一条待办（夹具照 TestGate 里建待办的样子）
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self._one_pending_agent_request()
        text = wake.patrol_text(self.store, 'zcode', 'py', 'cli', ts=1000.0)
        self._one_pending_agent_request()
        gate_text = wake.gate(self.store, 'sess_dk', wake.PATROL_PROMPT, 'py', 'cli', ts=1000.0)
        self.assertEqual(text, gate_text)
        self.assertEqual(wake.patrol_text(self.store, 'zcode', 'py', 'cli', ts=1001.0), None)  # 空 → None
        self.assertIsInstance(wake.gate(self.store, 'sess_dk', wake.PATROL_PROMPT, 'py', 'cli',
                                        ts=1002.0), wake.Blocked)

    def test_doorkeeper_wait_returns_jobs_text(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self._one_pending_agent_request()
        text = wake.doorkeeper_wait(self.store, 'sess_dk', 'py', 'cli', timeout=5.0)
        self.assertTrue(text.startswith('【link 值守】有 1 项操作待执行'))

    def test_doorkeeper_wait_timeout_hint_and_heartbeat(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        now = [0.0]
        text = wake.doorkeeper_wait(self.store, 'sess_dk', 'py', 'cli', timeout=35.0,
                                    sleep=lambda s: now.__setitem__(0, now[0] + s),
                                    clock=lambda: now[0])
        self.assertEqual(text, wake.WAIT_TIMEOUT_HINT)
        # 心跳：0 秒盖一次，到 30 秒又盖一次（≤ HEARTBEAT_INTERVAL），35 秒超时不再盖
        self.assertAlmostEqual(self.store.doorkeeper_of('zcode')['last_patrol'], 30.0, places=3)

    def test_doorkeeper_wait_stops_when_doorkeeper_changes(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.set_harness_doorkeeper('zcode', 'sess_other')   # 换了值守会话
        text = wake.doorkeeper_wait(self.store, 'sess_dk', 'py', 'cli', timeout=5.0,
                                    sleep=lambda s: None, clock=lambda: 0.0)
        self.assertEqual(text, wake.WAIT_STOPPED_HINT)

    def test_patrol_text_swallows_corrupt_request_file(self):
        # Review Focus 4：非 UTF-8 请求文件不能让挂等抛异常（同 gate 的旧兜底）
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        (self.store.requests_dir / 'pending' / 'bad.json').write_bytes(b'\xff\xfe')
        self.assertIsNone(wake.patrol_text(self.store, 'zcode', 'py', 'cli', ts=1000.0))
```

`tests/test_cli.py` 加：

```python
    def test_doorkeeper_wait_requires_doorkeeper_and_prints_text(self):
        rc, _out, err = self._run(['doorkeeper-wait'], sid='sess_other')
        self.assertEqual(rc, 1)
        self.assertIn('不是登记的值守会话', err)
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        with mock.patch('link.wake.doorkeeper_wait', return_value='TEXT') as dw:
            rc, out, _err = self._run(['doorkeeper-wait', '--timeout', '3'], sid='sess_dk')
        self.assertEqual((rc, out), (0, 'TEXT\n'))
        self.assertEqual(dw.call_args[0][1], 'sess_dk')
        self.assertEqual(dw.call_args[1]['timeout'], 3.0)
```

- [ ] **Step 2: 跑测试看红**

Run: `python -m unittest tests.test_wake tests.test_cli -q`
Expected: FAIL（`patrol_text`/`doorkeeper_wait`/子命令不存在）。

- [ ] **Step 3: 实现**

- `wake.patrol_text(store, dept, py, cli, ts=None) -> str | None`：把 `gate` 里从
  `ts = now() if ts is None else ts` 到 `return '\n\n'.join(parts)` 之间的逻辑整体搬进
  `patrol_text`（参数用 `dept`），空时返回 `None`；`gate` 改成：

  ```python
  def gate(store, sid, prompt, py, cli, ts=None):
      if not is_patrol(prompt):
          return None
      dept = store.doorkeeper_by_session(sid)
      if dept is None:
          return Blocked('[link] 值守巡检：本会话不是登记的值守会话，本轮拦下。')
      text = patrol_text(store, dept, py, cli, ts=ts)
      if text is None:
          return Blocked('[link] 值守巡检：没有待唤醒的 agent，也没有待执行的操作，本轮拦下。')
      return text
  ```

  `gate` 的 docstring 缩短一句「认领与拼装在 `patrol_text`，闸门只判提示与拦下」。
- 常量：

  ```python
  DOOR_WAIT_TIMEOUT = 1800.0   # doorkeeper-wait 缺省挂等秒数
  HEARTBEAT_INTERVAL = 30.0    # 挂等期间每这么久盖一次巡检章（≤60，600 秒失联阈值留足余量）
  WAIT_TIMEOUT_HINT = '【link 值守】挂等超时：没有待办。请用 Bash 以后台方式重新运行同一条 doorkeeper-wait 命令，然后结束本轮。'
  WAIT_STOPPED_HINT = '【link 值守】本会话已不是值守会话，停止挂等。'
  ```

- `doorkeeper_wait(store, sid, py, cli, timeout=DOOR_WAIT_TIMEOUT, sleep=time.sleep, clock=now) -> str`：

  ```python
  deadline = clock() + max(0.0, float(timeout))
  last_stamp = None
  while True:
      dept = store.doorkeeper_by_session(sid)
      if dept is None:
          return WAIT_STOPPED_HINT
      t = clock()
      if last_stamp is None or t - last_stamp >= HEARTBEAT_INTERVAL:
          store.update_harness_doorkeeper(dept, last_patrol=t)
          last_stamp = t
      text = patrol_text(store, dept, py, cli, ts=t)
      if text is not None:
          return text
      if t >= deadline:
          return WAIT_TIMEOUT_HINT
      sleep(WAIT_POLL)
  ```

- `cli.py`：parser（`wake-wait` 旁）：

  ```python
  dw = sub.add_parser('doorkeeper-wait',
                      help='（仅登记的值守会话，用后台方式运行）挂等本部门的待办/名单：'
                           '有事就打印注入文本并退出，超时打印重挂提示')
  dw.add_argument('--timeout', type=float, default=wake.DOOR_WAIT_TIMEOUT,
                  help='挂等秒数（默认 %.0f）' % wake.DOOR_WAIT_TIMEOUT)
  ```

  handler（`_cmd_wake_wait` 之后）：

  ```python
  def _cmd_doorkeeper_wait(args):
      sid = require_session()
      if not sid:
          return 1
      store = _store()
      if not wake.is_doorkeeper(store, sid):
          print('错误：本会话不是登记的值守会话，不能挂等。', file=sys.stderr)
          return 1
      print(wake.doorkeeper_wait(store, sid, PY, SELF, timeout=args.timeout))
      return 0
  ```

  `main` 里 `if args.cmd == 'wake-wait'` 旁加 `if args.cmd == 'doorkeeper-wait': return _cmd_doorkeeper_wait(args)`。

- [ ] **Step 4: 跑测试看绿**

Run: `python -m unittest tests.test_wake tests.test_cli -q`
Expected: OK（`gate` 的既有用例全部保持绿）。

- [ ] **Step 5: Commit**

```bash
git add link/wake.py link/cli.py tests/test_wake.py tests/test_cli.py
git commit -m "feat: doorkeeper-wait 后台挂等命令（gate 注入逻辑抽成 patrol_text 共用）"
```

---

### Task 8: 流程 source 分支与模板选择（flows.py）

**Files:**
- Modify: `link/flows.py:43-58`（`_deps` 加两个依赖）、`link/flows.py:85-90`
  （`opening_text`）、`link/flows.py:128-249`（`run_create` 分支＋抽 `_pick_key`／
  `_wait_for_sync`＋新 `_run_create_source`）、`link/flows.py:298-309`（`leave_text`）
- Test: `tests/test_flows.py`

**Interfaces:**
- Consumes: Task 3 的请求记录形状（`machine`、`machine_kind`、`host`、`port`、`key`）、
  Task 4 的 `remote.posix_probe`／`remote.install_remote_posix`、Task 6 的两个模板。
- Produces（Task 9 用）:
  - `flows.run_create` 对 `machine_kind == 'source'` 的请求走 `_run_create_source`，成功停在
    `'paste'`；`flows.opening_text`／`flows.leave_text` 在机器记录 `kind == 'source'` 时返回
    source 版模板。
  - `flows._deps()` 新增 `'posix_probe'`、`'install_remote_posix'` 两个键。

- [ ] **Step 1: 写失败测试（tests/test_flows.py）**

夹具：在 `_Flow` 类旁加常量

```python
POSIX_PROBE = {'os': 'Linux', 'user': 'root', 'home': '/root', 'python': '/usr/bin/python3',
               'pyver': '3.10.18', 'config': '/root/.zcode/cli/config.json',
               'server': '/root/.zcode/server', 'host': '6cc3b9a62a0b'}
```

`_Flow.deps()` 的 base 加 `'posix_probe': mock.Mock(return_value=POSIX_PROBE)`、
`'install_remote_posix': mock.Mock(side_effect=self._installed_posix)`，并加：

```python
    @staticmethod
    def _installed_posix(store, machine, info=None):
        machines.update_machine(store, machine, hooks_installed=True, phase='ready', deployed_at=1.0)
        machines.update_sync(store, machine, sync='online', last_sync=2.0)
        return machines.get_machine(store, machine)
```

测试（`TestRunCreate` 里加）：

```python
    def test_source_create_happy_path(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        deps = self.deps()
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'paste')
        mrec = machines.get_machine(self.store, '171docker')
        self.assertEqual((mrec['kind'], mrec['phase'], mrec['python'], mrec['cli']),
                         ('source', 'ready', '/usr/bin/python3',
                          '/root/.link_anything/link/cli.py'))
        self.assertEqual(self.store.request_any(rec['id'])['step'], 'paste')
        deps['posix_probe'].assert_called_once_with('triton-docker', None,
                                                    str(self.ssh / 'id_ed25519'))
        deps['install_remote_posix'].assert_called_once()

    def test_source_create_login_failure(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        deps = self.deps(test_login=mock.Mock(return_value=False))
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'failed')
        r = self.store.request_any(rec['id'])
        self.assertEqual((r['step'], r['failed']), ('key', 'key'))
        self.assertIn('ssh 连接不通', r['note'])
        self.assertIsNone(machines.get_machine(self.store, '171docker'))

    def test_source_create_probe_failure_reports_reason(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        deps = self.deps(posix_probe=mock.Mock(side_effect=remote.SshError(
            '对面没有 ZCode 的配置文件：$HOME/.zcode/cli/config.json')))
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'failed')
        r = self.store.request_any(rec['id'])
        self.assertIn('ZCode 的配置文件', r['note'])

    def test_source_create_name_collision_fails_at_deploy(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        machines.new_machine_record(self.store, '171docker', 'triton-docker')  # 请求写完之后出现
        self.assertEqual(flows.run_create(self.store, rec['id'], self.deps()), 'failed')
        r = self.store.request_any(rec['id'])
        self.assertEqual((r['step'], r['note']), ('deploy', '已有同名机器：171docker'))
```

`TestOpeningText` 里加：

```python
    def test_source_text_uses_source_template(self):
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        machines.update_machine(self.store, '171docker', kind='source',
                                python='/usr/bin/python3',
                                cli='/root/.link_anything/link/cli.py')
        text = flows.opening_text(self.store, '171docker', 'zcode', 'tok')
        self.assertIn('doorkeeper-wait --timeout 1800', text)
        self.assertNotIn('CronCreate', text)

    def test_source_leave_text_uses_source_template(self):
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        machines.update_machine(self.store, '171docker', kind='source',
                                python='/usr/bin/python3',
                                cli='/root/.link_anything/link/cli.py')
        text = flows.leave_text(self.store, '171docker', 'zcode', 'tok', ['sess-a'], 'sess-dk')
        self.assertIn('doorkeeper-leave --machine 171docker --harness zcode --token tok', text)
        self.assertNotIn('Cron', text)
```

`TestFlowViews` 里加一条：source 请求（machine='171docker'）在流程走完后 flow 视图的
`steps` 是 `['key','deploy','sync','paste','join']`，`text` 含 `doorkeeper-wait`。

- [ ] **Step 2: 跑测试看红**

Run: `python -m unittest tests.test_flows -q`
Expected: FAIL（source 分支未实现、没有 source 模板选择）。

- [ ] **Step 3: 实现**

- `_deps()` 加 `'posix_probe': remote.posix_probe`、`'install_remote_posix': remote.install_remote_posix`。
- `opening_text`：取到 `py, cli` 后，若 `norm_machine(machine) != LOCAL` 且
  `(machines.get_machine(store, machine) or {}).get('kind') == 'source'` → 用
  `wake.opening_prompt_harness_source(machine_label(machine), machine, harness, token, py, cli)`；
  否则原样。`leave_text` 同理用 `wake.leave_prompt_harness_source(...)`。
- `run_create`：在 `machine = rec.get('machine')` 之后加
  `if rec.get('machine_kind') == 'source': return _run_create_source(store, rid, d)`。
  同时把现有「未给密钥时挑密钥」的一段抽成 `_pick_key(store, rid, d) -> str`（现有逻辑
  原样：id_ed25519 优先、否则第一把、否则 `new_key()`；写回请求 `key`），并把它在现有分支
  里替换调用点；「等同步」循环抽成 `_wait_for_sync(store, rid, machine, d) -> str | None`
  （返回 `'gone'`／`None`，循环内容同现有第 6 步），现有分支与新分支都用。
- `_run_create_source(store, rid, d) -> str`：

  ```python
  rec = store.request_any(rid)
  if rec is None:
      return 'gone'
  machine = rec.get('machine')
  step = 'key'
  try:
      if not isinstance(machine, str) or not machine:
          fail(store, rid, 'key', '记录里没有机器名')
          return 'failed'
      host, port, key = rec.get('host'), rec.get('port'), rec.get('key')
      problem = ops._ssh_target_problem(host, port, key)
      if problem:
          fail(store, rid, 'key', problem)
          return 'failed'
      if not key:
          key = _pick_key(store, rid, d)
      if not d['test_login'](host, port, key):
          fail(store, rid, 'key', 'ssh 连接不通：请先在本机终端确认能免密 ssh 到该目标')
          return 'failed'
      info = d['posix_probe'](host, port, key)
      if store.request_any(rid) is None:
          return 'gone'
      slug = machines.machine_slug(machine)
      problem = machines.slug_problem(slug, host, ops.this_machine(), store)
      if problem:
          fail(store, rid, 'deploy', problem)
          return 'failed'
      if machines.get_machine(store, slug) is not None:
          fail(store, rid, 'deploy', '已有同名机器：%s' % slug)
          return 'failed'
      machines.new_machine_record(store, slug, host, port, key)
      machines.update_machine(store, slug, kind='source', computer=info.get('host') or '',
                              python=info['python'],
                              cli=info['home'] + '/.link_anything/link/cli.py',
                              config=info['config'], python_version=info.get('pyver') or '',
                              phase='deploying')
      step = 'deploy'
      if store.request_any(rid) is None:
          return 'gone'
      set_step(store, rid, 'deploy')
      d['install_remote_posix'](store, machine, info=info)
      step = 'sync'
      set_step(store, rid, 'sync')
      gone = _wait_for_sync(store, rid, machine, d)
      if gone:
          return gone
      set_step(store, rid, 'paste')
      return 'paste'
  except remote.SshError as e:
      fail(store, rid, step, e.reason)
      return 'failed'
  except (ValueError, OSError) as e:
      fail(store, rid, step, str(e))
      return 'failed'
  ```

  （注意 `install_remote_posix(d, machine, info=info)` 的 `store` 传入与现有
  `install_remote(store, machine, info=info)` 一致；`_pick_key` 里若 `not Path(key).is_file()`
  的处理与现有分支一致——source 分支不检查口令/不弹公钥窗口，`test_login` 不通直接失败。）

- [ ] **Step 4: 跑测试看绿**

Run: `python -m unittest tests.test_flows -q`
Expected: OK（既有 Windows 流程用例保持绿）。

- [ ] **Step 5: Commit**

```bash
git add link/flows.py tests/test_flows.py
git commit -m "feat(flows): 新建 ssh 项目源的流程分支与 source 版贴话选择"
```

---

### Task 9: 界面新建表单（forms.js）与页面契约测试

**Files:**
- Modify: `link/static/forms.js:283-383`（`openHarnessForm`：加机器类型单选、source 时隐藏
  机器下拉、显示机器名输入、提交 `machine_kind`）
- Test: `tests/test_ui_page.py:334-380` 一带（新建表单用例）、`tests/test_ui.py:1564-1572`
  （`test_page_has_harness_menu_forms_and_dialogs` 的 needle 列表）

**Interfaces:**
- Consumes: Task 3 的 `/api/harness/create`（body 带 `machine_kind`、`machine` 填机器名）与
  快照 `machines[].kind`（可不显示，只透传）。
- Produces: 表单行为——默认（另一台电脑）与现有完全一致；选「本 ZCode 的 ssh 项目源」时
  隐藏机器下拉、显示机器名输入，提交
  `{harness: 'zcode', machine: <机器名>, machine_kind: 'source', host, port?, key?}`。

- [ ] **Step 1: 写失败测试**

`tests/test_ui.py::test_page_has_harness_menu_forms_and_dialogs` 的 needle 列表加
`'本 ZCode 的 ssh 项目源'`、`'例如 171docker'`。

`tests/test_ui_page.py` 新建表单一组里加：

```python
    def test_create_form_source_kind_collects_machine_name(self):
        self.open_ui()
        self.watch_fetches()
        self.click('#new-dept')
        self.wait("!document.getElementById('modal').hidden")
        # 机器类型默认是「另一台电脑」；切成「本 ZCode 的 ssh 项目源」：机器下拉收起、出现机器名
        self.js("(() => { const r = [...document.querySelectorAll('#modal input[type=radio]')]"
                ".find((x) => x.parentElement.textContent === '本 ZCode 的 ssh 项目源');"
                "r.checked = true; r.dispatchEvent(new Event('change', {bubbles: true})); return 0; })()")
        shown = "[...document.querySelectorAll('#modal .new-machine-only')].map((f) => f.hidden)"
        self.assertEqual(self.js(shown), [False, False, False])
        modal = self.js("document.getElementById('modal').textContent")
        self.assertIn('机器名', modal)
        self.assertTrue(self.js("document.querySelectorAll('#modal select')[0].closest('.field').hidden"))
        # 填机器名与 ssh 目标，提交：请求记录带 machine_kind=source、machine=机器名
        self.js("(() => { const i = [...document.querySelectorAll('#modal input[type=\"text\"]')]"
                ".find((x) => x.placeholder === '例如 171docker'); i.value = '171docker';"
                "i.dispatchEvent(new Event('input', {bubbles: true})); return 0; })()")
        self.type_text(0, 'triton-docker')   # hostInput 仍是第一个 text input
        self.click('#modal .btn.primary')
        self.wait("document.querySelectorAll('.dept-ghost').length === 1")
        [rec] = self.store.pending_requests()
        self.assertEqual((rec['kind'], rec['machine'], rec.get('machine_kind'), rec['host']),
                         ('harness', '171docker', 'source', 'triton-docker'))
```

（现有 `test_create_form_lists_machines_keys_and_fields` 与 `test_submit_shows_ghost_row…`
要照新 DOM 调整：机器类型用**单选**（不是 `<select>`），`#modal select` 的下标不变；
hostInput 仍是第一个 `input[type=text]`——机器名输入框排在 hostInput **之后**插入，
`type_text(0, …)` 不用改。）

- [ ] **Step 2: 跑测试看红**

Run: `python -m unittest tests.test_ui_page -q`（若本机无头 Chrome 跑不起来，至少
`python -m unittest tests.test_ui.TestPage -q` 看 needle 失败）
Expected: FAIL（needle 缺、source 单选不存在）。

- [ ] **Step 3: 实现（forms.js `openHarnessForm`）**

- 顶部加机器类型两个单选（照「harness 类型」的写法规格）：
  `另一台电脑（装 ZCode）`（默认 checked，value `''`）、`本 ZCode 的 ssh 项目源`
  （value `'source'`）；radio 的 `name` 属性取 `harness-machine-kind`；包一个
  `field-label` 为「机器类型」的 field。
- 机器名输入 `nameInput`（`type=text`、`placeholder='例如 171docker'`）放在 `hostInput`
  **之后**创建（保持它是第 2 个 text input），包成 `field` 带 label「机器名」，加 class
  `source-only`（初始 hidden）。
- `sync()`：`source = kindInput.value === 'source'`；
  `machineBox.hidden = source`；三个 `.new-machine-only` 的 `hidden = source ? !source : !(which === 'new')`
  ——即 source 时显示 host/port/key（同「另一台电脑」），非 source 时按原逻辑；
  `nameBox.hidden = !source`；
  `submit.disabled = (source ? (!nameInput.value.trim() || !hostInput.value.trim()) : (原判据))`；
  `kindInput` 两个 radio 都挂 `change` 监听 `sync`。
- `doSubmit()`：
  - `source` 时：`name = nameInput.value.trim()`；空 → `formError(parts, '请填机器名')`；
    `body = { harness: 'zcode', machine: name, machine_kind: 'source' }`；host 校验照现有
    「另一台电脑」的同一段（非空、端口数字范围、key 可选），然后 `sendForm`。
  - 非 source：保持现有 body（不添 `machine_kind` 键）。

- [ ] **Step 4: 跑测试看绿**

Run: `python -m unittest tests.test_ui_page -q` 与 `python -m unittest tests.test_ui -q`
Expected: OK。

- [ ] **Step 5: Commit**

```bash
git add link/static/forms.js tests/test_ui_page.py tests/test_ui.py
git commit -m "feat(ui): 新建 harness 表单加机器类型「本 ZCode 的 ssh 项目源」"
```

---

### Task 10: 全量回归

**Files:** 不改代码；只跑测试、必要时修自家新测试。

- [ ] **Step 1: 跑 Windows 全量**

Run: `python -m unittest discover -s tests -t . -q`
Expected: 全绿（所有既有用例 + 新增用例）。

- [ ] **Step 2: 自检 spec 覆盖**

对照 spec §5.1–§5.10 核对：每个函数名、常量值（`DOOR_WAIT_TIMEOUT=1800.0`、
`HEARTBEAT_INTERVAL=30.0`、模板文本逐字）、数据形状（source 请求 `machine=<slug>`、
`machine.json` 的 `kind='source'`）与代码一致。

- [ ] **Step 3: 整分支终审前的快速复核**

Run: `git log --oneline -12`（确认提交切分清楚）；`git status -sb`（无遗留未跟踪文件，
除 spec/plan 两份文档）。

---

## 真机验收（实施完成、合并后做一次，记录写回 spec §10）

按 spec §10「真机（实施后，一次）」逐条执行：容器内全量测试基线、界面「新建 harness →
本 ZCode 的 ssh 项目源 → 171docker / triton-docker」→ 贴话 → 部门出现、项目下拉 4 项 →
添加成员（drive2gauss）→ 成员注册、收发、跨机 ask、`send --file` 小文件 → 删除 harness 收尾
→ 容器 `hooks off` 与配置还原核对。
