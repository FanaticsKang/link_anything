# agent 运行异常（读应用日志）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让界面把"某个 agent 跑不动了"显示出来，原因**照抄 ZCode 应用日志里的原文**（如 `429 rate_limited`＋提供方那句中文），运行中的挂到 agent 行、创建中的挂到"进行中的操作"行。

**Architecture:** 路由器每 5 秒增量 tail 本机 ZCode 日志（`~/.zcode/cli/log/zcode-<日期>.jsonl`），按 `sessionId` 认出属于本机 agent／待完成创建请求的失败记录，把原因写进那台机器的 `doorkeepers/<部门 ID>.json` 的 `failed` 映射；快照读这本账，页面用既有红芯片＋一行原因呈现。**只观察、不改投递行为。**

**Tech Stack:** Python 3.12（只用标准库，不新增依赖）＋ 原生 JS／CSS（`link/static/`）＋ `unittest` 测试。

**Spec:** `docs/superpowers/specs/2026-12-14-link-anything-agent-anomaly-design.md`（本计划只做 §5.1／§5.2／§5.5／§5.6 与 §5.4 的 `last_tool` 原料；§5.3「值守报告」与 §5.4 的 R1／R2 推断是第二批，见文末）

## Global Constraints

- **只用标准库**，不新增依赖。
- **注释与 docstring 一律中文**，并写"为什么"（不是复述代码）——这个仓库的惯例，逐字照做。
- 测试是 `unittest` 风格（没有 pytest fixture）：每个类在 `setUp` 里 `self._tmp = tempfile.TemporaryDirectory(); self.store = Store(Path(self._tmp.name))`。
- **一个坏记录不能拖垮整轮／整页**：读不出、不是 JSON、字段类型不对——一律跳过并继续（仓库通用纪律）。
- **不写 `requests/`**：`store.update_request` 只认 harness 类、只找 `requests/pending/`（`store.py:949-974`），且 `requests/claimed/` 在同步表里是"对面是正本、中心只收"（`sync.py:44-45`）。账只写 `doorkeepers/<部门 ID>.json`，走 `store.update_harness_doorkeeper`。
- **原因文本是用户可见文本**：去控制字符、截 `REASON_MAX`（200）字符；页面一律 `textContent` 渲染（`el()`／`chip()` 已是，`app.js:51`）——不准出现 `innerHTML`。
- **时间**：日志的 `timestamp` 是 UTC ISO（`2026-12-14T06:38:15.235Z`），转成 epoch 秒（`datetime.fromisoformat(...).timestamp()`）后与 `now()` 比较；跨机比较一律补差（本批只涉及本机，不做跨机）。
- 只在**本机**的 agent／请求上记账：记录里的机器不是本机的（对面镜像过来的），一律跳过。

## Review Focus

最容易咬到用户、而 spec 没逐条写的五类输入——每条都要有测试钉在拥有它的任务里：

1. **日志被轮转／清理／变短**（跨零点一天两个文件、文件突然变小或消失）→ 不重复报、不崩、不空转。
2. **半行**（进程正在写、读到没有换行结尾的尾部）→ 半行**不算已消费**（下次还要读），坏行跳过。
3. **`statusMessage` 又长又带怪字符**（提供方原话，可能几十上百字、带换行）→ 截断、去控制字符、行内不撑破（`overflow-wrap: anywhere`）。
4. **同一会话反复失败**（实测 11 次重试、跨多轮）→ 只记一笔，不刷屏。
5. **认得出会话但不该在本机报**：对面 agent 的记录也在本机盘上、`reason='cancelled'`（人手动打断／换模型）——都不能变成异常。

---

### Task 1: `link/applog.py` 的增量读与原因映射

**Files:**
- Create: `link/applog.py`
- Test: `tests/test_applog.py`

**Interfaces:**
- Consumes: 无（纯函数，不碰 store）。
- Produces:
  - `LOG_DIR: Path` — 默认 `Path(os.environ.get('LINK_ZCODE_LOG_DIR') or (Path(os.environ.get('USERPROFILE') or Path.home()) / '.zcode' / 'cli' / 'log'))`（照 `cli.py:34` 的 `CONFIG_PATH` 写法）。
  - `REASON_MAX = 200`
  - `LOG_NAME_FMT = 'zcode-%s.jsonl'`（`%s` 是 `%Y-%m-%d`）
  - `def read_new(path: Path, offset: int) -> tuple[list[dict], int | None]`（**实现期裁定后的契约**：第二个值是"新的消费位置"，`None` 表示**这一次读不出位置**——`stat()` 失败时不能把调用方的好游标归零，也不能给一个不存在的文件凭空落下 `0`；调用方遇到 `None` 保持已存的条目不动）
  - `def reason_text(rec: dict) -> str | None`

- [ ] **Step 1: 写失败的测试（`tests/test_applog.py`）**

```python
class TestReadNew(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.p = self.dir / 'zcode-2026-12-14.jsonl'

    def _write(self, text):
        with open(self.p, 'a', encoding='utf-8') as f:
            f.write(text)

    def test_reads_complete_lines_and_resumes_from_offset(self):
        self._write('{"a": 1}\n{"b": 2}\n')
        recs, off = applog.read_new(self.p, 0)
        self.assertEqual(recs, [{'a': 1}, {'b': 2}])
        self._write('{"c": 3}\n')
        recs, off2 = applog.read_new(self.p, off)
        self.assertEqual(recs, [{'c': 3}])
        self.assertGreater(off2, off)

    def test_half_line_is_not_consumed(self):
        self._write('{"a": 1}\n{"half"')
        recs, off = applog.read_new(self.p, 0)
        self.assertEqual(recs, [{'a': 1}])
        self._write(': 2}\n')                      # 补完这一行
        recs, _ = applog.read_new(self.p, off)
        self.assertEqual(recs, [{'half': 2}])

    def test_shrunk_file_restarts_from_zero(self):
        self._write('{"a": 1}\n{"b": 2}\n')
        recs, off = applog.read_new(self.p, 0)
        self.p.write_text('{"x": 9}\n', encoding='utf-8')   # 轮转/清空
        recs, off2 = applog.read_new(self.p, off)
        self.assertEqual(recs, [{'x': 9}])

    def test_bad_lines_are_skipped(self):
        self.p.write_bytes(b'{"a": 1}\n\xff\xfe not utf8\nnot json\n{"b": 2}\n')
        recs, _ = applog.read_new(self.p, 0)
        self.assertEqual(recs, [{'a': 1}, {'b': 2}])

    def test_missing_file_is_empty(self):
        self.assertEqual(applog.read_new(self.dir / 'nope.jsonl', 0), ([], None))


class TestReasonText(unittest.TestCase):
    def _rec(self, event='model.request.failed', **ctx):
        return {'event': event, 'sessionId': 'sess_x',
                'timestamp': '2026-12-14T06:39:16.743Z', 'context': ctx}

    def test_cancelled_is_not_an_anomaly(self):
        self.assertIsNone(applog.reason_text(self._rec(reason='cancelled')))

    def test_other_events_are_ignored(self):
        self.assertIsNone(applog.reason_text(self._rec(event='turn.failed')))
        self.assertIsNone(applog.reason_text(self._rec(event='model.request.started')))

    def test_quota_exhausted_uses_provider_wording(self):
        rec = self._rec(reason='rate_limited', statusCode=429,
                        statusMessage='您本月百炼TokenPlan消费已达个人限额（150037/150000credits）')
        self.assertEqual(
            applog.reason_text(rec),
            '套餐／额度用尽：您本月百炼TokenPlan消费已达个人限额（150037/150000credits）')

    def test_auth_is_named(self):
        rec = self._rec(reason='auth', statusCode=401, statusMessage='unauthorized')
        self.assertTrue(applog.reason_text(rec).startswith('凭据或权限被拒：'))

    def test_other_reason_keeps_reason_and_status(self):
        rec = self._rec(reason='timeout', statusCode=504, statusMessage='gateway timeout')
        self.assertEqual(applog.reason_text(rec), 'timeout（HTTP 504）：gateway timeout')

    def test_long_message_is_truncated_and_control_chars_stripped(self):
        rec = self._rec(reason='rate_limited', statusCode=429,
                        statusMessage='限' * 400 + '\n\t尾巴')
        text = applog.reason_text(rec)
        self.assertLessEqual(len(text), applog.REASON_MAX + len('套餐／额度用尽：'))
        self.assertNotIn('\n', text)
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `python -m unittest tests.test_applog -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'link.applog'`）

- [ ] **Step 3: 实现 `link/applog.py`**

`read_new`：按二进制从 `offset` 读到 EOF；**只取到最后一个 `\n` 为止**（尾巴上没写完的那截不算），逐行 `json.loads`，坏行跳过（不是 JSON／解不成 UTF-8）；`path.stat().st_size < offset` → 从 0 重来；**`stat()` 本身失败 → 返回 `None`**（读不出位置：既不能把好游标归零，也不能凭空落一个 0，见上）。返回 `(records, offset + 已消费字节数)` 或 `(records, None)`。

`reason_text`：`event != 'model.request.failed'` → `None`；`reason == 'cancelled'` → `None`；否则按下表拼一句话。**截断口径**：`statusMessage` 先去控制字符、`strip()`，再截到 `REASON_MAX`（截断加 `…`）；分类前缀（`套餐／额度用尽：` 等）另计、不占这 200 字符。

| 条件 | 文本 |
|---|---|
| `reason == 'rate_limited'` 或 `statusCode == 429` | `套餐／额度用尽：<statusMessage>`（没有原文就 `套餐／额度用尽（HTTP 429）`） |
| `statusCode in (401, 403)` 或 `reason in ('auth', 'forbidden', 'unauthorized', 'authentication')` | `凭据或权限被拒：<statusMessage>` |
| 其它 | `<reason>（HTTP <statusCode>）：<statusMessage>`；没有 `statusMessage` 就省掉冒号后半段 |

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m unittest tests.test_applog -v`
Expected: PASS（12 个用例）

- [ ] **Step 5: 提交**

```bash
git add link/applog.py tests/test_applog.py
git commit -m "feat(applog): ZCode 日志的增量读取与模型失败原因映射"
```

---

### Task 2: 会话 → agent／请求 的对应

**Files:**
- Modify: `link/cli.py`（`_write_marker` 152-169、`_pre_register` 172-179、常量区 44-47 附近）
- Modify: `link/applog.py`
- Test: `tests/test_applog.py`、`tests/test_cli.py`

**Interfaces:**
- Consumes: `applog`（Task 1）。
- Produces:
  - `link/cli.py`：`def _write_marker(sid, request=None)` — 非空字符串 `request` 时写进标记：`{"ts": <now>, "request": "<请求编号>"}`；`_pre_register` 用 `REQUEST_MARK_RE = re.compile(r'register --request ([A-Za-z0-9_-]+)')` 从 prompt 里取编号（取不到就 `None`），只在 `_is_opening_prompt` 为真时调用。
  - `link/applog.py`：`def preagents_dir(store) -> Path`（`store.root / 'preagents'`）；`def targets(store, machine: str) -> dict[str, tuple[str, str]]` —— 会话 ID → `('agent', 名字)` 或 `('request', 请求编号)`。

- [ ] **Step 1: 写失败的测试**

`tests/test_applog.py` 追加：

```python
class TestTargets(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sess_a', machine='local')

    def _marker(self, sid, **extra):
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / (sid + '.json'), dict({'ts': 1000.0}, **extra))
        return d / (sid + '.json')

    def test_agent_session_maps_to_agent(self):
        self.assertEqual(applog.targets(self.store, 'local')['sess_a'], ('agent', 'A'))

    def test_other_machine_agents_are_skipped(self):
        self.store.register('B', 'sess_b', machine='OTHER')
        self.assertNotIn('sess_b', applog.targets(self.store, 'local'))

    def test_marker_with_request_maps_unregistered_session_to_request(self):
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
                                  'name': 'new', 'id': 'r1', 'ts': 1.0})
        self._marker('sess_new', request='r1')
        self.assertEqual(applog.targets(self.store, 'local')['sess_new'], ('request', 'r1'))

    def test_marker_without_request_field_is_not_mapped(self):
        self._marker('sess_old')                       # 升级前写的旧标记
        self.assertNotIn('sess_old', applog.targets(self.store, 'local'))

    def test_marker_request_that_no_longer_exists_is_not_mapped(self):
        self._marker('sess_gone', request='gone')
        self.assertNotIn('sess_gone', applog.targets(self.store, 'local'))

    def test_agent_mapping_wins_over_request_mapping(self):
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
                                  'name': 'A', 'id': 'r2', 'ts': 1.0})
        self._marker('sess_a', request='r2')           # 注册成功后旧标记还在
        self.assertEqual(applog.targets(self.store, 'local')['sess_a'], ('agent', 'A'))
```

`tests/test_cli.py` 追加（放在 `_CliTestBase` 的子类里，用它的 `self.store`）：

```python
def test_pre_register_records_the_request_id(self):
    prompt = ('你是 link_anything 的 agent。用 Bash 运行 "py" "cli" register --request r7，'
              '注册完成后按输出里「建议：」开头的那一行调用 RenameSession 工具改本会话标题，'
              '然后结束本轮，不要做别的。')
    with mock.patch.dict(os.environ, {'ZCODE_SESSION_ID': 'sess_zz'}):
        cli._pre_register({'prompt': prompt, 'session_id': 'sess_zz'})
    rec = json.loads((self.store.root / 'preagents' / 'sess_zz.json').read_text(encoding='utf-8'))
    self.assertEqual(rec['request'], 'r7')

def test_pre_register_without_request_id_writes_no_field(self):
    with mock.patch.dict(os.environ, {'ZCODE_SESSION_ID': 'sess_yy'}):
        cli._pre_register({'prompt': cli.OPENING_DOORKEEPER_PREFIX + '…', 'session_id': 'sess_yy'})
    rec = json.loads((self.store.root / 'preagents' / 'sess_yy.json').read_text(encoding='utf-8'))
    self.assertNotIn('request', rec)
```

（`_pre_register` 用的是 `_data_root()`；测试里把它指向 `self.store.root`——用 `mock.patch('link.cli._data_root', return_value=self.store.root)`，同文件已有的写法照抄。）

- [ ] **Step 2: 跑测试，确认失败**

Run: `python -m unittest tests.test_applog tests.test_cli -v`
Expected: FAIL（`targets` 不存在；标记里没有 `request`）

- [ ] **Step 3: 实现**

- `link/cli.py`：`_write_marker(sid, request=None)` 多写一个 `request` 键（只在 `request` 是非空字符串时）；`_pre_register(payload)` 在 `_is_opening_prompt` 为真后取编号（`REQUEST_MARK_RE.search(prompt)`，第 1 组）并传下去；第 542 行的那次 `_write_marker` 调用不传（保持不写 `request`）。
- `link/applog.py::targets(store, machine)`：先遍历 `store.list_agents()`，凡 `norm_machine(rec.get('machine')) == norm_machine(machine)` 且 `session_id` 是合法键的，记 `('agent', rec['name'])`；再扫 `preagents_dir(store)`，标记里 `request` 是非空字符串、`store.request_any(request)` 还在、且这个 `session_id` 还没被上面的 agent 映射占住时，记 `('request', request)`。坏文件名／坏标记跳过。

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m unittest tests.test_applog tests.test_cli -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add link/cli.py link/applog.py tests/test_applog.py tests/test_cli.py
git commit -m "feat(applog): 预登记标记带请求编号，日志里的会话对得上 agent 或请求"
```

---

### Task 3: 那本账（`link/anomaly.py`：写入／读取／清除）

**Files:**
- Create: `link/anomaly.py`
- Test: `tests/test_anomaly.py`

**Interfaces:**
- Consumes: `store.doorkeeper_of(dept)`、`store.update_harness_doorkeeper(dept, **fields)`、`store.agent(name)`、`store.request_any(rid)`。
- Produces:
  - `ANOMALY_TTL = 86400.0`
  - `def record(store, dept: str, key: str, kind: str, source: str, reason: str, ts: float) -> None`——`kind` 是 `'agent'` 或 `'request'`，`source` 是 `'applog'`／`'doorkeeper'`／`'inferred'`。
  - `def detect(store, ts: float) -> dict[str, dict[str, dict]]`——`{'agent': {名字: 条目}, 'request': {编号: 条目}}`，条目是 `{'text', 'ts', 'kind', 'source'}`（`text` 就是给页面看的那句原因）。
  - `def dept_of(rec: dict) -> str`——记录（agent 或请求，都带 `harness`／`machine`）→ 部门 ID，就是 `dept.dept_of_record(rec)`。**调用方一律用它求部门，不要手写 `'zcode'`**（本机／对外的部门 ID 算法在 `link/dept.py` 里）。

- [ ] **Step 1: 写失败的测试（`tests/test_anomaly.py`）**

```python
class TestRecordAndDetect(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sess_a', machine='local')
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')

    def test_record_then_detect_for_agent(self):
        anomaly.record(self.store, 'zcode', 'A', 'agent', 'applog', '套餐／额度用尽：x', 1000.0)
        got = anomaly.detect(self.store, 1001.0)
        self.assertEqual(got['agent']['A']['text'], '套餐／额度用尽：x')
        self.assertEqual(got['agent']['A']['source'], 'applog')

    def test_expired_entry_is_not_reported(self):
        anomaly.record(self.store, 'zcode', 'A', 'agent', 'applog', 'x', 1000.0)
        self.assertNotIn('A', anomaly.detect(self.store, 1000.0 + anomaly.ANOMALY_TTL + 1)['agent'])

    def test_agent_activity_after_the_failure_clears_it(self):
        anomaly.record(self.store, 'zcode', 'A', 'agent', 'applog', 'x', 1000.0)
        rec = self.store.agent('A')
        rec['last_tool'] = 1005.0
        write_json(self.store.agents_dir / 'A.json', rec)
        self.assertNotIn('A', anomaly.detect(self.store, 1010.0)['agent'])

    def test_request_entry_clears_when_the_request_is_gone(self):
        anomaly.record(self.store, 'zcode', 'r1', 'request', 'applog', 'x', 1000.0)
        self.assertNotIn('r1', anomaly.detect(self.store, 1001.0)['request'])
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
                                  'name': 'n', 'id': 'r1', 'ts': 1.0})
        self.assertIn('r1', anomaly.detect(self.store, 1001.0)['request'])

    def test_same_reason_is_not_rewritten_with_a_newer_ts(self):
        anomaly.record(self.store, 'zcode', 'A', 'agent', 'applog', 'same', 1000.0)
        anomaly.record(self.store, 'zcode', 'A', 'agent', 'applog', 'same', 1030.0)
        self.assertEqual(anomaly.detect(self.store, 1031.0)['agent']['A']['ts'], 1000.0)

    def test_different_reason_replaces_the_entry(self):
        anomaly.record(self.store, 'zcode', 'A', 'agent', 'applog', 'first', 1000.0)
        anomaly.record(self.store, 'zcode', 'A', 'agent', 'applog', 'second', 1030.0)
        got = anomaly.detect(self.store, 1031.0)['agent']['A']
        self.assertEqual((got['text'], got['ts']), ('second', 1030.0))

    def test_stale_entries_are_dropped_on_write(self):
        anomaly.record(self.store, 'zcode', 'A', 'agent', 'applog', 'old', 1000.0)
        anomaly.record(self.store, 'zcode', 'B', 'agent', 'applog', 'new',
                       1000.0 + anomaly.ANOMALY_TTL + 10)
        failed = self.store.doorkeeper_of('zcode')['failed']
        self.assertNotIn('A', failed)
        self.assertIn('B', failed)

    def test_bad_ledger_record_is_ignored(self):
        write_json(self.store.doorkeepers_dir / 'zcode.json',
                   {'session_id': 'sess_dk', 'failed': 'not a dict'})
        self.assertEqual(anomaly.detect(self.store, 1001.0), {'agent': {}, 'request': {}})

    def test_missing_doorkeeper_record_writes_nothing(self):
        anomaly.record(self.store, 'nosuch', 'A', 'agent', 'applog', 'x', 1000.0)
        self.assertFalse((self.store.doorkeepers_dir / 'nosuch.json').exists())
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `python -m unittest tests.test_anomaly -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'link.anomaly'`）

- [ ] **Step 3: 实现 `link/anomaly.py`**

`record`：`rec = store.doorkeeper_of(dept)`，没有就**什么都不写**（不凭一条失败造出一个部门）；`failed = _prune(rec.get('failed'), ts)`（不是 dict 按 `{}`）；新条目 reason 与旧条目一致时**保留旧 `ts`**（同一场故障的 11 次重试只记第一笔）；否则写 `{'kind','source','reason','ts'}`；最后 `store.update_harness_doorkeeper(dept, failed=failed)`。

`_prune(failed, ts)`：丢掉 `ts - 条目['ts'] > ANOMALY_TTL` 的；**并且**丢掉"agent 类、且那个 agent 的 `last_tool` 已经晚于条目 `ts`"的（`store.agent(name)` 读不到就留着，让读时过滤兜底）。

`detect(store, ts)`：读 `store.doorkeepers_dir.glob('*.json')` 的每一份（坏记录跳过），把 `failed` 里的条目按 `kind` 收进两个桶；过滤：过期（`> ANOMALY_TTL`）、agent 类且 `last_tool > 条目 ts`、request 类且 `store.request_any(id)` 为 None。同 key 撞车（同一 agent 出现在两个部门）时**保留 `ts` 新的**。`text` 直接取 `reason`。

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m unittest tests.test_anomaly -v`
Expected: PASS（9 个用例）

- [ ] **Step 5: 提交**

```bash
git add link/anomaly.py tests/test_anomaly.py
git commit -m "feat(anomaly): 部门账（写入、读时清除、TTL）"
```

---

### Task 4: 新原料 `last_tool`（"它出活了没有"）

**Files:**
- Modify: `link/store.py`（`heartbeat` 210-211、`_touch` 216-234）
- Modify: `link/cli.py`（227 那处无条件 `store.heartbeat(rec['name'])`）
- Modify: `link/sync.py`（`merge_heartbeat` 457-480 的键表）
- Test: `tests/test_store.py`、`tests/test_cli.py`、`tests/test_sync.py`

**Interfaces:**
- Produces: `store.heartbeat(name, tool: bool = False) -> None`——`last_seen` 照旧；`tool=True` 时同一次写盘里把 `last_tool` 也写上。对面机器（`is_remote()`）写 `hb/<名字>.json`，本机写 agent 记录，两条分支都**一次读改写**。
- Produces: `sync.merge_heartbeat` 的合并键从 `('last_seen', 'last_poll')` 变成 `('last_seen', 'last_poll', 'last_tool')`。

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_store.py（TestStore 里）
def test_heartbeat_with_tool_writes_both_fields_in_one_go(self):
    self.store.register('A', 'sess_a')
    self.store.heartbeat('A', tool=True)
    rec = self.store.agent('A')
    self.assertIsInstance(rec['last_seen'], float)
    self.assertIsInstance(rec['last_tool'], float)

def test_heartbeat_without_tool_leaves_last_tool_alone(self):
    self.store.register('A', 'sess_a')
    self.store.heartbeat('A', tool=True)
    first = self.store.agent('A')['last_tool']
    self.store.heartbeat('A')
    self.assertEqual(self.store.agent('A')['last_tool'], first)

def test_heartbeat_with_tool_on_remote_writes_hb_file(self):
    ...  # 照 test_store 里现成的 is_remote 用例写法（写了 machine.json 的那个），断言 hb/A.json 里 last_seen 与 last_tool 都在

# tests/test_cli.py
def test_post_tool_use_hook_records_last_tool(self):
    ...  # 注册一个 agent、mock.patch.dict(ZCODE_SESSION_ID)，跑 cli.hook('PostToolUse', {'session_id': 'sess_a'})，
        # 断言 agent 记录里有 last_tool；再跑 cli.hook('UserPromptSubmit', ...) 断言它没变

# tests/test_sync.py
def test_merge_heartbeat_carries_last_tool(self):
    ...  # 照该文件现成的 merge_heartbeat 用例，hb 里给 {'last_seen': 5.0, 'last_tool': 6.0}，断言并进 agent 记录
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `python -m unittest tests.test_store tests.test_cli tests.test_sync -v`
Expected: FAIL（`heartbeat() got an unexpected keyword argument 'tool'`）

- [ ] **Step 3: 实现**

`heartbeat(name, tool=False)`：本机分支读 agent 记录 → 置 `last_seen`（+`last_tool`）→ 一次 `write_json`；对面分支读 `hb/<名字>.json`（容错读，坏 JSON 按 `{}`）→ 同样一次写。原 `_touch` 不动（`touch_poll` 还在用它）。`cli.py` 第 227 行改成 `store.heartbeat(rec['name'], tool=(event == 'PostToolUse'))`。`sync.py` 键表加 `'last_tool'`。

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m unittest tests.test_store tests.test_cli tests.test_sync -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add link/store.py link/cli.py link/sync.py tests/test_store.py tests/test_cli.py tests/test_sync.py
git commit -m "feat(store): last_tool——只在 PostToolUse 写，区分钩子活着与模型活着"
```

---

### Task 5: 路由器接线（`applog.scan`）——到这里真机就能出账

**Files:**
- Modify: `link/applog.py`（加 `scan`）
- Modify: `link/router.py`（`maybe_notify` 226-238 之后加 `maybe_scan`，循环 269-271 里调用）
- Test: `tests/test_applog.py`、`tests/test_router.py`

**Interfaces:**
- Consumes: Task 1／2／3 的全部；`router.SWEEP_INTERVAL`（`wake.SWEEP_INTERVAL` 的值）、`router._log_router_error(store, note)`。
- Produces:
  - `applog.OFFSETS_NAME = 'applog.state.json'`、`def scan(store, ts: float, log_dir: Path | None = None) -> int`
  - `router.maybe_scan(store, state, ts=None) -> int`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_applog.py
class TestScan(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = Store(self.root)
        self.store.register('A', 'sess_a', machine='local')
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.logs = self.root / 'zlogs'; self.logs.mkdir()
        self.today = applog.LOG_NAME_FMT % time.strftime('%Y-%m-%d')

    def _line(self, sid, **ctx):
        return json.dumps({'timestamp': '2026-12-14T06:39:16.743Z', 'level': 'warn',
                           'event': 'model.request.failed', 'sessionId': sid,
                           'context': dict({'reason': 'rate_limited', 'statusCode': 429,
                                            'statusMessage': '额度用尽'}, **ctx)}) + '\n'

    def test_failure_for_a_known_agent_lands_in_the_ledger(self):
        (self.logs / self.today).write_text(self._line('sess_a'), encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)
        self.assertIn('A', self.store.doorkeeper_of('zcode')['failed'])

    def test_second_scan_does_not_double_report(self):
        (self.logs / self.today).write_text(self._line('sess_a'), encoding='utf-8')
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertEqual(applog.scan(self.store, 2001.0, log_dir=self.logs), 0)

    def test_unknown_session_is_ignored(self):
        (self.logs / self.today).write_text(self._line('sess_other'), encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 0)

    def test_create_session_failure_lands_on_the_request(self):
        # 注意：不要用 store.write_request——它会把传入的 id 换成 new_id()（store.py:844），
        # 钉不住 'r1'。直接按它在盘上的形状写文件（Task 2／3 的实现者都踩过这个坑）。
        write_json(self.store.requests_dir / 'pending' / 'r1.json',
                   {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
                    'name': 'new', 'id': 'r1', 'ts': 1.0})
        write_json(self.store.root / 'preagents' / 'sess_new.json', {'ts': 2.0, 'request': 'r1'})
        (self.logs / self.today).write_text(self._line('sess_new'), encoding='utf-8')
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertIn('r1', self.store.doorkeeper_of('zcode')['failed'])

    def test_first_sight_of_today_reads_from_the_start(self):
        (self.logs / self.today).write_text(self._line('sess_a') * 3, encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)  # 三笔同一原因＝一笔

    def test_offsets_survive_a_restart(self):
        (self.logs / self.today).write_text(self._line('sess_a'), encoding='utf-8')
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertEqual(applog.scan(Store(self.root), 2001.0, log_dir=self.logs), 0)

    def test_bad_offsets_file_starts_over_without_crashing(self):
        (self.root / applog.OFFSETS_NAME).write_text('{ not json', encoding='utf-8')
        (self.logs / self.today).write_text(self._line('sess_a'), encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)

# tests/test_router.py
def test_maybe_scan_is_throttled(self):
    ...  # 照现成的 TestMaybeNotify 写法：同一 ts 连调两次，第二次返回 0（还没到 SWEEP_INTERVAL）
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `python -m unittest tests.test_applog tests.test_router -v`
Expected: FAIL（`applog.scan` 不存在）

- [ ] **Step 3: 实现**

`scan(store, ts, log_dir=None)`：
1. `log_dir = log_dir or LOG_DIR`；待读文件名 = 今天与昨天，**日期取真实时钟**（`time.strftime('%Y-%m-%d')` 与前一天），**不用传进来的 `ts`**（`ts` 只管账里的 TTL 与比较；测试用 `ts=2000.0` 那种假时刻，文件名仍按真实今天）。
2. 读 `store.root / OFFSETS_NAME`（容错：坏 JSON／不是 dict 按 `{}`）→ `{文件名: 已消费字节}`；那份文件不在 offsets 里就是"首次见到"。
3. 今天那份**首次见到从 0 读**（安装前当天早些时候的失败也算），昨天那份**首次见到从文件末尾读**（不翻旧账）。
4. `targets(store, store.machine_token() or dept.LOCAL)` 只算一次（**不要用 `ops.this_machine()`**：那是显示用的 COMPUTERNAME（`ZHUANZ`），而本机 agent 记录里写的是 `local`／空，`norm_machine` 比不过去——会把本机 agent 全跳过；仓库的机器身份规矩就是 `machine_token() or LOCAL`，见 `sync.py:217`、`store.py:1062`）；**先读一次账**（`anomaly.detect(store, ts)`）当"已经报过什么"的底，再加一个本次扫描自己的 `seen` 集合（`(kind, key, 原因文本)`）；逐条记录：`sid = rec.get('sessionId')`；`text = reason_text(rec)`；两者都有映射目标才处理；`dept, key` 按目标取（agent：`store.agent(名字)` 与 `anomaly.dept_of(rec)`；request：`store.request_any(编号)` 与 `anomaly.dept_of(rec)`）；底里已有同 key 同原因的、或本次 `seen` 里刚记过的，**跳过且不计数**（同一场故障的 11 次重试只算一笔）；否则 `anomaly.record(...)`、进 `seen`、计数。
5. 记录时间用日志自己的 `timestamp`（解析失败退回 `ts`）。
6. 最后把 offsets 写回。返回写了多少笔。

`router.maybe_scan(store, state, ts=None)`：照 `maybe_notify` 的样子——`ts = now() if ts is None else ts`；`state` 是同一个节流小对象（`{'last': 0.0}`）；没到 `SWEEP_INTERVAL` 直接返回 0；`try/except` 包住 `applog.scan`，出错 `_log_router_error(store, '应用日志扫描异常（已继续）')` 并返回 0。循环里在 `maybe_notify(store, notify_state)` 之后加 `maybe_scan(store, scan_state)`。

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m unittest tests.test_applog tests.test_router -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add link/applog.py link/router.py tests/test_applog.py tests/test_router.py
git commit -m "feat(router): 每轮增量扫应用日志，把本机 agent/创建请求的模型失败记进账"
```

---

### Task 6: 快照把它们带出来（`link/ui.py`）

**Files:**
- Modify: `link/ui.py`（`snapshot` 481-600、`_requests` 的结果后处理）
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: `anomaly.detect(store, ts)`（Task 3）。
- Produces: 快照里每个 agent 多一个键 `anomaly`（`null` 或 `{'text','ts','kind','source'}`）；`requests` 里每行多 `failed`（`null` 或一句原因）与 `failed_ts`（`null` 或浮点）。

- [ ] **Step 1: 写失败的测试（加进 `tests/test_ui.py::_SnapshotTest` 的子类）**

```python
def test_agent_anomaly_reaches_the_snapshot(self):
    dept = anomaly.dept_of(self.store.agent('A'))       # 不要手写部门名：本机/对外算法在 dept.py
    self.store.set_harness_doorkeeper(dept, 'sess_dk')
    anomaly.record(self.store, dept, 'A', 'agent', 'applog', '套餐／额度用尽：额度用尽', 1000.0)
    state = ui.snapshot(self.store, ts=1001.0)
    agent = [a for d in state['departments'] for a in d['agents'] if a['name'] == 'A'][0]
    self.assertEqual(agent['anomaly']['text'], '套餐／额度用尽：额度用尽')
    self.assertEqual(agent['anomaly']['source'], 'applog')

def test_agent_without_anomaly_is_null(self):
    state = ui.snapshot(self.store, ts=1001.0)
    agent = [a for d in state['departments'] for a in d['agents'] if a['name'] == 'A'][0]
    self.assertIsNone(agent['anomaly'])

def test_request_failure_reaches_the_snapshot(self):
    rec = {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
           'name': 'n', 'id': 'r9', 'ts': 900.0}
    write_json(self.store.requests_dir / 'claimed' / 'r9.json', rec)
    dept = anomaly.dept_of(rec)
    self.store.set_harness_doorkeeper(dept, 'sess_dk')
    anomaly.record(self.store, dept, 'r9', 'request', 'applog', '套餐／额度用尽：x', 1000.0)
    state = ui.snapshot(self.store, ts=1001.0)
    self.assertEqual([r for r in state['requests'] if r['id'] == 'r9'][0]['failed'],
                     '套餐／额度用尽：x')

def test_request_without_failure_has_null_failed(self):
    ...  # 同一份快照里，没记账的请求行 failed 是 None、failed_ts 是 None
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `python -m unittest tests.test_ui -v`
Expected: FAIL（`KeyError: 'anomaly'` / `'failed'`）

- [ ] **Step 3: 实现**

`snapshot` 开头算一次 `led = anomaly.detect(store, ts)`（整个函数只算一次，别每行重算）。**快照这边不需要算部门 ID**：`detect` 已经把各本账并成一个按名字／编号索引的映射，直接 `led['agent'].get(name)` 放进 agent 的 `'anomaly'`；`requests = _requests(store, errors)` 之后遍历一遍，逐行 `item['failed'] = led['request'].get(item['id'])` 的 `text`／`item['failed_ts']` 取它的 `ts`，没有就 `None`。`_requests` 本身**不动**（保住它现有的测试）。

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m unittest tests.test_ui -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add link/ui.py tests/test_ui.py
git commit -m "feat(ui): 快照带上 agent 的 anomaly 与请求的失败原因"
```

---

### Task 7: 前端露出来（红芯片＋原因行）

**Files:**
- Modify: `link/static/contacts.js`（`buildAgentRow` 202-214、`buildGhostRow` 264-273、`buildOpRow` 303-321、`buildDepartmentHead` 376-413）
- Modify: `link/static/ui.css`（`.op-row` 208、`.msg-file` 276 附近）
- Test: `tests/test_ui_page.py`

**Interfaces:**
- Consumes: Task 6 的快照字段（`agent.anomaly.text`、`req.failed`）。
- Produces: 页面上——异常 agent 行多一枚红芯片 `异常` 与一行原因；部门头在 `失联` 旁多 `异常 N`；操作行／幽灵行多红芯片 `创建失败` 与一行原因，且 `重发` 对已记账的请求也解禁。

- [ ] **Step 1: 写失败的测试（`tests/test_ui_page.py`，`UiChromeCase` 子类里）**

```python
def test_agent_anomaly_shows_chip_and_reason(self):
    dept = anomaly.dept_of(self.store.agent('A'))
    self.store.set_harness_doorkeeper(dept, 'sess_dk')
    anomaly.record(self.store, dept, 'A', 'agent', 'applog', '套餐／额度用尽：额度用尽', time.time())
    self.open_ui()
    self.wait("document.querySelectorAll('#contacts .row').length >= 2")
    self.assertIn('异常', ' '.join(self.texts('#contacts .row .chip')))
    self.assertIn('套餐／额度用尽：额度用尽', ' '.join(self.texts('#contacts .row')))

def test_department_head_counts_anomalous_agents(self):
    dept = anomaly.dept_of(self.store.agent('A'))
    self.store.set_harness_doorkeeper(dept, 'sess_dk')
    anomaly.record(self.store, dept, 'A', 'agent', 'applog', 'x', time.time())
    self.open_ui()
    self.assertIn('异常 1', ' '.join(self.texts('#contacts .harness-head')))

def test_failed_request_shows_reason_and_resend_enabled(self):
    rec = {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
           'name': 'new', 'id': 'r9', 'ts': time.time()}
    write_json(self.store.requests_dir / 'claimed' / 'r9.json', rec)
    dept = anomaly.dept_of(rec)
    self.store.set_harness_doorkeeper(dept, 'sess_dk')
    anomaly.record(self.store, dept, 'r9', 'request', 'applog', '套餐／额度用尽：x', time.time())
    self.open_ui()
    self.wait("document.querySelectorAll('#ops-rows .op-row').length === 1")
    self.assertIn('创建失败', ' '.join(self.texts('#ops-rows .op-row')))
    self.assertIn('套餐／额度用尽：x', ' '.join(self.texts('#ops-rows .op-row')))
    self.assertEqual(self.js("document.querySelector('#ops-rows .op-row .op-btn:last-child').disabled"), False)
```

（`self.store` 与 `open_ui()` 都来自 `tests/uichrome.py::UiChromeCase`；`anomaly.record` 要在 `open_ui()` **之前**调用。选中 `异常 N` 的部门头选择器按实际 DOM 名调整——用现成的 `.harness-head` 或 `buildDepartmentHead` 里真实的类名，跑一次再定。）

- [ ] **Step 2: 跑测试，确认失败**

Run: `python -m unittest tests.test_ui_page -v`
Expected: FAIL（找不到 `异常` 芯片／原因文字）

- [ ] **Step 3: 实现（`contacts.js`）**

- `buildAgentRow`：`if (agent.stuck) …chip('stuck','叫不醒')` 之后加 `if (agent.anomaly) top.append(chip('stuck', '异常'));`；`row.append(top, bottom);` 之后加一句 `if (agent.anomaly) row.append(el('span', 'row-line row-anomaly', agent.anomaly.text));`。
- `buildOpRow`：`chip(...)` 之后 `if (req.failed) row.append(chip('stuck', '创建失败'));`；`row.append(resend)` 之前 `if (req.failed) row.append(el('span', 'op-anomaly', req.failed));`；`resend.disabled = req.state !== 'claimed' && !req.failed;`。
- `buildGhostRow`：`'创建请求在途'` 那一句在有 `req.failed` 时换成 `req.failed`（还是那行 `row-sub`，不加新结构）。
- `buildDepartmentHead`：`if (dk.stale) …` 那一行之后加 `const n = (d.agents || []).filter((a) => a.anomaly).length; if (n > 0) toggle.append(chip('stuck', '异常 ' + n));`。

`ui.css`：加三条——`.row-line.row-anomaly { font-size: 12px; color: var(--bad); overflow-wrap: anywhere; }`、`.op-row { flex-wrap: wrap; }`（并进 208 那句）、`.op-anomaly { flex-basis: 100%; font-size: 12px; color: var(--bad); overflow-wrap: anywhere; }`。

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m unittest tests.test_ui_page -v`
Expected: PASS（Chrome 不在的机器上整类自动跳过，属正常）

- [ ] **Step 5: 全量测试 + 提交**

Run: `python -m unittest discover -s tests -v`（或仓库现成的跑法）
Expected: 全绿

```bash
git add link/static/contacts.js link/static/ui.css tests/test_ui_page.py
git commit -m "feat(ui): 异常芯片与原因行、部门头计数、创建失败的重发解禁"
```

---

### Task 8: 合进 main，在跑着的界面上验收

**Files:** 无代码改动（合并 + 真机验收）。

- [ ] **Step 1: 合并到 main（工作树里做完再合，主检出是活代码）**

```bash
git checkout main && git merge --ff-only <分支名> && git log --oneline -1
```

- [ ] **Step 2: 请用户在终端做两步（缺一不可）**

1. **更新"装好份"**：跑一次 `link install`（操作者命令，用 Python312 全路径在项目根跑）。**为什么必须**：ZCode 的钩子调的是装好份那份 CLI（`~/.zcode/cli/config.json` 里三条 hook 都指向 `C:/Users/kang/.link_anything/link/cli.py`），而本计划 Task 4 改的正是钩子要写的 `last_tool`——不更新，账里的"它出活了就清掉异常"永远不触发，异常会一直挂到 24 小时 TTL。
2. **重启托盘**（Python 在内存里，不重启看不到新的扫描与快照）：打开项目根的 `C:\Users\kang\Documents\project\link_anything\start.cmd`；托盘起来后界面地址会变（新端口），点托盘图标或看 `~/.link_anything/data/log/tray.log` 最后一行拿地址。

- [ ] **Step 3: 真机验收（三条，以数据为证）**

1. **创建的坏 agent**：让用户照上次那样再建一个 `main`（模型仍是额度用尽那个）。预期：会话被起起来后 **1 分钟内**，"进行中的操作"那一行出现红芯片 `创建失败` 与那句 429 原文（形如 `套餐／额度用尽：您本月百炼TokenPlan消费已达个人限额（…），2027-01-01 00:00 重置…`）。
2. **恢复后自己消失**：把那个 agent 的模型换成能用的、让它出活（`link inbox`／`link me` 任一工具调用即可）→ 异常在下一轮快照里消失。
3. **`cancelled` 不报**：故意在某个 agent 的会话里打断一轮（或换模型）→ 页面上**不出现**异常。

- [ ] **Step 4: 记一笔**

把验收结果（时间、截图路径、那次失败的原因原文）追加进 spec 的 §7。

---

## 第二批（另立计划，不在本计划内）

spec 的这两节**故意留在后面**：主通道（日志）先让人看见带原文的结论，这两条是"日志读不到时也别装死"的兜底，它们的价值只在主通道失效时才体现，现在做等于先把钱花在备份上。

- **spec §5.3「值守报告」**：新增 `link wake-fail --name … --reason …`（值守身份校验、写进同一本账，`source='doorkeeper'`）＋ `wake.DELIVER_CHECKS` 加一条注入（`tests/test_wake.py` 的两处逐字字面量一起改）。
- **spec §5.4「沉默推断」**：`wake.sweep` 算 `substantial` 布尔随唤醒请求归档、`link/anomaly.py` 的 R1（被唤醒后 300 秒零工具活动，两个可观察形状分开写）与 R2（创建请求超过 300 秒没完成）、快照里 `source='inferred'` 的优先级低于 `applog`。`last_tool` 这条原料在本计划 Task 4 已经备好。

回看本计划没覆盖的 spec 条款：只有上面这两条。
