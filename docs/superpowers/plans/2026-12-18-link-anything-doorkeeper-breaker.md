# 值守熔断（闸门跳闸）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 值守会话自己的模型连续失败时，闸门把巡检全部拦下（不卡死、不堆队列、不烧认领），定时放一条空巡检去试探，模型恢复后自动接上；页面与 `status` 说得出原因，本机部门可以点「刷新」立刻试探。

**Architecture:** 路由器的应用日志扫描（`applog.scan`，已有）多认一类记录——本机值守会话的 `turn.failed`／`turn.completed`／`session.model.updated`——把结果记在该部门值守登记的新键 `breaker` 上；`wake.gate` 在认领与拼装之前先问 `link/breaker.py` 的 `admit`；界面快照与一条新 POST 把这笔记录带出来。**只动 link 自己的闸门，不动 ZCode，不读写它的数据库。**

**Tech Stack:** Python 3.12（只用标准库）＋ 原生 JS／CSS（`link/static/`）＋ `unittest`（页面行为用无头 Chrome＋CDP）。

**Spec:** `docs/superpowers/specs/2026-12-18-link-anything-doorkeeper-breaker-design.md`（§1–§7；§8「清行」已裁定不做）。

## Global Constraints

- **执行前先建隔离工作区**（superpowers:using-git-worktrees，分支名 `doorkeeper-breaker`）。主检出就是正在跑的托盘、router 与页面静态文件的来源，不能就地改。
- **只用标准库**，不新增依赖；**不读写 `~/.zcode/cli/db/`**，不调用任何 ZCode 内部接口。
- **注释与 docstring 一律中文**，写"为什么"而不是复述代码——仓库惯例，逐字照做。
- 测试是 `unittest` 风格：每个类在 `setUp` 里 `self._tmp = tempfile.TemporaryDirectory(); self.addCleanup(self._tmp.cleanup)`。
- Python 解释器与测试命令（工作区根目录下）：
  - 解释器：`C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe`（下文记作 `python`）
  - 单个文件：`python -m unittest tests.test_breaker -v`
  - 全量：`python -m unittest discover -s tests -t . -q`（基线 main：**1299 tests OK，skipped=1**；完成时不少于它加上本计划新增的用例数）
- **自身出错一律放行**（设计反目标「误拦」）：熔断记录不成形、登记换了会话、试探结果等不回来——都当作没有熔断，行为与今天逐字相同。
- **一个坏记录不能拖垮整轮／整页**：读不出、不是 JSON、字段类型不对——一律跳过并继续。
- 熔断记录**只**写 `doorkeepers/<部门 ID>.json` 的 `breaker` 键，一律经 `store.update_harness_doorkeeper`（持目录锁读改写）；不新建目录，不写 `requests/`。
- 页面文字只经 `textContent` 进页面（`el()`／`chip()`／`setText()`），**不准出现 `innerHTML`**；每个静态文件 <800 行（有守门测试）。
- 原因文本一律用 `applog.reason_text` 的原句，不加工、不翻译。
- 本计划对既有文件都是小改（远低于各文件的 50%）；用户规则里「改动超过 50% 就备份重写」不适用于这里的新增函数与新文件。
- 提交信息用中文、带类型前缀，如 `feat(breaker): 值守熔断记录与闸门裁决`。

## Review Focus

最容易咬到用户、而设计没有逐条写的输入——每条都要有测试钉在拥有它的任务里：

1. **值守换了会话**（登记里的 `session_id` 变了）→ 旧熔断作废，不许拦新会话（Task 1、Task 3）。
2. **熔断记录被手改坏**（每种键的类型各坏一次）→ 当作没有熔断；页面把登记文件名报进 errors（Task 1、Task 5）。
3. **试探放出去后日志读不到**（应用日志被清、router 停过又起）→ `PROBE_RESULT_WAIT` 之后自动放行（Task 1、Task 3）。
4. **熔断期间有东西在等**（待唤醒的 agent、创建请求、过期的项目清单）→ 一个都不认领（Task 3）。
5. **别处的失败**（对面机器的值守会话、agent 会话、人手动打断的 `cancelled`、同一轮里没有模型失败原句的 `turn.failed`）→ 不开熔断（Task 2）。
6. **页面**：「刷新」只在本机部门；在途时再点不出第二条提示；折叠时芯片仍可见；别处的请求体（缺字段、类型不对）不 500（Task 5、Task 6）。

---

### Task 1: `link/breaker.py`——熔断记录、闸门裁决、开关与查看

**Files:**
- Create: `link/breaker.py`
- Test: `tests/test_breaker.py`

**Interfaces:**
- Consumes: `store.doorkeeper_of(dept)`、`store.update_harness_doorkeeper(dept, **fields)`（已有）。
- Produces（后续任务按这些名字用）：
  - 常量 `PROBE_FIRST = 600.0`、`PROBE_INTERVAL = 1800.0`、`PROBE_RESULT_WAIT = 900.0`、`KEY = 'breaker'`、`TIMES`、`FIELDS`、`CONTINUE = 'continue'`、`PROBE = 'probe'`、`BLOCK = 'block'`、`IN_FLIGHT_TEXT`、`OK`／`NO_DOORKEEPER`／`NO_BREAKER`
  - `valid(b) -> bool`、`of(store, dept) -> dict | None`、`malformed(store, dept) -> bool`
  - `admit(store, dept, sid, ts) -> tuple[str, str]`——`(CONTINUE, '')`／`(PROBE, '')`／`(BLOCK, 原因)`
  - `note_failure(store, dept, reason, ts) -> bool`、`note_success(store, dept) -> bool`、`note_model_changed(store, dept) -> bool`
  - `request_probe(store, dept) -> str`、`view(store, dept, clock_offset=0.0) -> dict | None`、`summary(b, ts, clock_offset=0.0) -> str`

- [ ] **Step 1: 写失败的测试（`tests/test_breaker.py`，整份新建）**

```python
"""breaker.py 的测试：熔断记录的校验、闸门裁决（拦下／放空巡检／当作没有熔断）、开与关、「刷新」，
以及给页面和 status 看的那两份。"""
import tempfile
import unittest
from pathlib import Path

from link import breaker
from link.store import Store


def rec(**over):
    """一笔成形的熔断记录；用例按需覆盖个别键。"""
    out = {'session_id': 'sess_dk', 'since': 900.0, 'fails': 1, 'reason': 'server_error（HTTP 500）：x',
           'failed_at': 1000.0, 'next_probe': 1600.0, 'probe_now': False, 'probe_sent': None}
    out.update(over)
    return out


class _BreakerTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')

    def open(self, **over):
        """把一笔熔断直接写进登记（绕过 note_failure：闸门用例只关心「已经是这个状态时怎么裁」）。"""
        self.store.update_harness_doorkeeper('zcode', breaker=rec(**over))

    def current(self):
        return self.store.doorkeeper_of('zcode').get('breaker')


class TestValid(unittest.TestCase):

    def test_accepts_the_full_shape(self):
        self.assertTrue(breaker.valid(rec()))

    def test_rejects_every_malformed_shape(self):
        bad = [None, 'x', [], {},
               rec(session_id=''), rec(session_id=5), rec(reason=None),
               rec(fails=0), rec(fails=True), rec(fails='3'), rec(probe_now=1),
               rec(since=float('nan')), rec(since=float('inf')), rec(since=True), rec(since=10 ** 400),
               rec(failed_at=None), rec(next_probe='1600'), rec(probe_sent='1000')]
        for b in bad:
            with self.subTest(b=type(b).__name__):
                self.assertFalse(breaker.valid(b))


class TestRead(_BreakerTest):

    def test_no_record_means_no_breaker(self):
        self.assertIsNone(breaker.of(self.store, 'zcode'))
        self.assertFalse(breaker.malformed(self.store, 'zcode'))

    def test_malformed_record_reads_as_none_and_is_flagged(self):
        self.store.update_harness_doorkeeper('zcode', breaker={'fails': 'many'})
        self.assertIsNone(breaker.of(self.store, 'zcode'))
        self.assertTrue(breaker.malformed(self.store, 'zcode'))

    def test_valid_record_is_not_flagged(self):
        self.open()
        self.assertFalse(breaker.malformed(self.store, 'zcode'))

    def test_unreadable_registration_raises_for_the_caller(self):
        # 读不出登记原样抛：闸门那边本来就把「读登记出错」当闸门出错处理，这里不替它吞
        (self.store.doorkeepers_dir / 'zcode.json').write_text('{ not json', encoding='utf-8')
        with self.assertRaises(ValueError):
            breaker.of(self.store, 'zcode')


class TestAdmit(_BreakerTest):

    def admit(self, ts, sid='sess_dk'):
        return breaker.admit(self.store, 'zcode', sid, ts)

    def test_no_breaker_continues(self):
        self.assertEqual(self.admit(1005.0), (breaker.CONTINUE, ''))
        # 没有熔断：这一步不盖章（往下走的 patrol_text 自己盖）
        self.assertIsNone(self.store.doorkeeper_of('zcode')['last_patrol'])

    def test_malformed_record_continues(self):
        self.store.update_harness_doorkeeper('zcode', breaker={'fails': 'many'})
        self.assertEqual(self.admit(1005.0), (breaker.CONTINUE, ''))

    def test_blocks_before_the_probe_time_and_stamps_the_patrol(self):
        self.open()
        self.assertEqual(self.admit(1005.0),
                         (breaker.BLOCK, '[link] 值守巡检：值守模型故障，本轮拦下（下次试探在 9 分钟后）。'))
        self.assertEqual(self.store.doorkeeper_of('zcode')['last_patrol'], 1005.0)   # 巡检章照盖
        self.assertEqual(self.current(), rec())                                       # 记录一个字没动

    def test_probe_at_the_appointed_time_passes_bare(self):
        self.open()
        self.assertEqual(self.admit(1600.0), (breaker.PROBE, ''))
        self.assertEqual(self.current(), rec(next_probe=1600.0 + breaker.PROBE_INTERVAL, probe_sent=1600.0))
        self.assertEqual(self.store.doorkeeper_of('zcode')['last_patrol'], 1600.0)

    def test_probe_now_releases_early_and_is_consumed(self):
        self.open(probe_now=True)
        self.assertEqual(self.admit(1005.0), (breaker.PROBE, ''))
        self.assertEqual(self.current(), rec(next_probe=1005.0 + breaker.PROBE_INTERVAL, probe_sent=1005.0))

    def test_probe_in_flight_blocks_and_keeps_probe_now(self):
        self.open(probe_sent=1000.0, next_probe=2800.0, probe_now=True)
        self.assertEqual(self.admit(1010.0), (breaker.BLOCK, breaker.IN_FLIGHT_TEXT))
        self.assertEqual(self.current(), rec(probe_sent=1000.0, next_probe=2800.0, probe_now=True))
        self.assertEqual(self.store.doorkeeper_of('zcode')['last_patrol'], 1010.0)

    def test_probe_that_never_reports_clears_the_breaker(self):
        self.open(probe_sent=1000.0, next_probe=2800.0)
        self.assertEqual(self.admit(1000.0 + breaker.PROBE_RESULT_WAIT), (breaker.BLOCK, breaker.IN_FLIGHT_TEXT))
        self.assertEqual(self.admit(1000.0 + breaker.PROBE_RESULT_WAIT + 1.0), (breaker.CONTINUE, ''))
        self.assertIsNone(self.current())

    def test_breaker_of_a_previous_session_is_discarded(self):
        self.open(session_id='sess_old')
        self.assertEqual(self.admit(1005.0), (breaker.CONTINUE, ''))
        self.assertIsNone(self.current())

    def test_wait_time_is_worded_without_a_timezone(self):
        cases = [(59, '不到 1 分钟'), (60, '1 分钟'), (599, '9 分钟'), (3600, '1 小时 0 分钟'),
                 (5400, '1 小时 30 分钟'), (-5, '不到 1 分钟')]
        for seconds, words in cases:
            with self.subTest(seconds=seconds):
                self.assertEqual(breaker._in_words(seconds), words)


class TestNotes(_BreakerTest):

    def test_failure_with_evidence_opens_the_breaker(self):
        self.assertTrue(breaker.note_failure(self.store, 'zcode', 'server_error（HTTP 500）：x', 1000.0))
        self.assertEqual(self.current(), rec(since=1000.0))       # 这场故障从这一笔算起

    def test_failure_without_evidence_does_not_open(self):
        self.assertFalse(breaker.note_failure(self.store, 'zcode', None, 1000.0))
        self.assertIsNone(self.current())

    def test_second_failure_extends_the_same_outage(self):
        breaker.note_failure(self.store, 'zcode', 'server_error（HTTP 500）：x', 1000.0)
        self.assertTrue(breaker.note_failure(self.store, 'zcode', 'server_error（HTTP 500）：y', 2000.0))
        self.assertEqual(self.current(), rec(since=1000.0, fails=2, reason='server_error（HTTP 500）：y',
                                             failed_at=2000.0, next_probe=2000.0 + breaker.PROBE_INTERVAL))

    def test_failure_without_new_wording_keeps_the_old_reason(self):
        breaker.note_failure(self.store, 'zcode', 'server_error（HTTP 500）：x', 1000.0)
        breaker.note_failure(self.store, 'zcode', None, 2000.0)
        self.assertEqual((self.current()['reason'], self.current()['fails']), ('server_error（HTTP 500）：x', 2))

    def test_failed_probe_clears_probe_sent_and_keeps_probe_now(self):
        self.open(probe_sent=1500.0, next_probe=3300.0, probe_now=True)
        breaker.note_failure(self.store, 'zcode', None, 1800.0)
        self.assertEqual(self.current(), rec(fails=2, failed_at=1800.0,
                                             next_probe=1800.0 + breaker.PROBE_INTERVAL, probe_now=True))

    def test_failure_of_another_session_starts_a_new_record(self):
        self.open(session_id='sess_old')
        breaker.note_failure(self.store, 'zcode', 'server_error（HTTP 500）：新', 2000.0)
        self.assertEqual(self.current(), rec(since=2000.0, failed_at=2000.0,
                                             next_probe=2000.0 + breaker.PROBE_FIRST,
                                             reason='server_error（HTTP 500）：新'))

    def test_without_a_registration_nothing_is_written(self):
        self.assertFalse(breaker.note_failure(self.store, 'nope', 'x', 1000.0))
        self.assertIsNone(self.store.doorkeeper_of('nope'))

    def test_success_closes_the_breaker(self):
        self.open()
        self.assertTrue(breaker.note_success(self.store, 'zcode'))
        self.assertIsNone(self.current())

    def test_success_without_a_breaker_is_a_no_op(self):
        self.assertFalse(breaker.note_success(self.store, 'zcode'))

    def test_model_change_schedules_a_probe(self):
        self.open()
        self.assertTrue(breaker.note_model_changed(self.store, 'zcode'))
        self.assertEqual(self.current(), rec(probe_now=True))

    def test_model_change_without_a_breaker_is_a_no_op(self):
        self.assertFalse(breaker.note_model_changed(self.store, 'zcode'))


class TestRequestProbe(_BreakerTest):

    def test_sets_probe_now_once(self):
        self.open()
        self.assertEqual(breaker.request_probe(self.store, 'zcode'), breaker.OK)
        self.assertEqual(self.current(), rec(probe_now=True))
        self.assertEqual(breaker.request_probe(self.store, 'zcode'), breaker.OK)   # 再点：已经是 True，记录不变
        self.assertEqual(self.current(), rec(probe_now=True))

    def test_without_a_registration(self):
        self.assertEqual(breaker.request_probe(self.store, 'nope'), breaker.NO_DOORKEEPER)

    def test_without_a_breaker(self):
        self.assertEqual(breaker.request_probe(self.store, 'zcode'), breaker.NO_BREAKER)
        self.store.update_harness_doorkeeper('zcode', breaker={'fails': 'many'})
        self.assertEqual(breaker.request_probe(self.store, 'zcode'), breaker.NO_BREAKER)


class TestViewAndSummary(_BreakerTest):

    def test_view_without_a_breaker_is_none(self):
        self.assertIsNone(breaker.view(self.store, 'zcode'))

    def test_view_shifts_only_the_times_by_the_clock_offset(self):
        self.open(probe_sent=1000.0)
        self.assertEqual(breaker.view(self.store, 'zcode', clock_offset=5.0),
                         {'since': 905.0, 'failed_at': 1005.0, 'next_probe': 1605.0, 'probe_sent': 1005.0,
                          'fails': 1, 'reason': 'server_error（HTTP 500）：x', 'probe_now': False})

    def test_view_keeps_a_missing_probe_sent_as_none(self):
        self.open()
        self.assertIsNone(breaker.view(self.store, 'zcode', clock_offset=5.0)['probe_sent'])

    def test_summary_wordings(self):
        head = 'server_error（HTTP 500）：x，已暂停派活 3 分钟，'
        self.assertEqual(breaker.summary(rec(), 1120.0), head + '下次试探在 8 分钟后')
        self.assertEqual(breaker.summary(rec(probe_now=True), 1120.0), head + '下一轮巡检就试探')
        self.assertEqual(breaker.summary(rec(probe_sent=1100.0), 1120.0), head + '试探在途')

    def test_summary_applies_the_clock_offset(self):
        # 对面时钟慢 180 秒（本机 − 对面＝180）：对面写进记录的时刻都补 180 秒再算
        self.assertEqual(breaker.summary(rec(), 1120.0, clock_offset=180.0),
                         'server_error（HTTP 500）：x，已暂停派活 不到 1 分钟，下次试探在 11 分钟后')
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m unittest tests.test_breaker -v`
Expected: 全部 ERROR，`ImportError: cannot import name 'breaker' from 'link'`。

- [ ] **Step 3: 写 `link/breaker.py`（整份新建）**

```python
"""breaker：值守熔断——值守会话自己的模型连续失败时，让闸门把巡检全部拦下、定时放一条空巡检去试探。

为什么要有它（2026-12-18 真机）：值守是全部唤醒与代建操作的唯一执行者，它的模型一坏整条链就停摆；
而每分钟的巡检定时任务照旧往会话里送提示，带活的那一轮要重试约 6 分钟才失败，期间后到的巡检在
会话里排成行、失败后大多不补送（一场六小时的故障 35 轮失败，库里三天积了 3870 条排队行）。
熔断让值守在故障期间安静地停着：巡检照到、钩子照跑（不报失联），但什么都不认领、什么都不送进模型，
只在排定的时刻放一条不带活的空巡检去试——模型回了 OK 就解除，下一分钟的巡检照常带活。

三件事各在一处：
- 谁开谁关：路由器的应用日志扫描（applog.scan）看到本机值守会话 turn.failed 就记一笔、
  turn.completed 就解除、session.model.updated 就把试探提前到下一轮（note_failure／note_success／
  note_model_changed）。
- 闸门怎么用：wake.gate 在认领与拼装之前先问 admit——拦下，或放一条空巡检。
- 操作者怎么看、怎么提前试：页面的「模型故障」芯片与「刷新」按钮、status 的那一句（view／summary／
  request_probe）。

熔断记录挂在值守登记 doorkeepers/<部门 ID>.json 的 breaker 键上：钩子写、路由器写、随现有同步走，
与 last_patrol／failed 同一把目录锁（store.update_harness_doorkeeper）。

自身出错一律放行（设计反目标「误拦」）：记录不成形、登记换了会话、试探结果等不回来——都当作没有
熔断，退回没有这个功能时的行为。
"""
import math

# 打开后第一次试探的等待（秒）：短故障多在十分钟内自愈，先试一次再说
PROBE_FIRST = 600.0
# 之后每轮失败后到下一次试探的间隔（秒）：与 wake.STUCK_RETRY_SECONDS 同一个量级
PROBE_INTERVAL = 1800.0
# 放出试探后多久没等到结果就当作日志不可信（秒）：实测失败的一轮 342–403 秒，留了余量
PROBE_RESULT_WAIT = 900.0

# 熔断记录在值守登记里的键
KEY = 'breaker'
# 时刻的量级上限（秒）：1e15 秒≈三千万年，比这大的数看着像数字、其实不是时刻。同一个上限定在
# anomaly._is_num 与 ui._time_or_none，三处是同一条规矩（这里内联一份：闸门不该为一个判数函数去依赖界面的账）
_TS_MAX = 1e15

# admit 的三种裁决
CONTINUE, PROBE, BLOCK = 'continue', 'probe', 'block'
# 试探在途时闸门拦下的那一句（ZCode 会话里显示为 hooks_prompt_block 横幅）
IN_FLIGHT_TEXT = '[link] 值守巡检：值守模型故障，本轮拦下（放出去的试探还没有结果）。'

# view 下发的七个键：前四个是时刻（对面部门的要补差成本机时钟），后三个原样
TIMES = ('since', 'failed_at', 'next_probe', 'probe_sent')
FIELDS = TIMES + ('fails', 'reason', 'probe_now')

# request_probe 的三种结果
OK, NO_DOORKEEPER, NO_BREAKER = 'ok', 'no_doorkeeper', 'no_breaker'


def _num(v) -> bool:
    """是不是可用的时刻：数值、有限、量级不离谱，且不是布尔（布尔不算时刻）。
    int 与 float 分开问：拿一个手改出来的超大整数去问 math.isfinite 反而会溢出。"""
    if type(v) is int:
        return abs(v) < _TS_MAX
    return type(v) is float and math.isfinite(v) and abs(v) < _TS_MAX


def valid(b) -> bool:
    """一笔熔断记录成不成形：是字典，八个键的类型都对（设计 §5.1）。任何一项不对就整笔不成形——
    读的一方按「没有熔断」处理，不让半个坏记录把值守拦在门外。"""
    if not isinstance(b, dict):
        return False
    return (isinstance(b.get('session_id'), str) and bool(b['session_id'])
            and isinstance(b.get('reason'), str)
            and type(b.get('fails')) is int and b['fails'] >= 1
            and type(b.get('probe_now')) is bool
            and _num(b.get('since')) and _num(b.get('failed_at')) and _num(b.get('next_probe'))
            and (b.get('probe_sent') is None or _num(b.get('probe_sent'))))


def of(store, dept):
    """某个部门当前有效的熔断记录；没有、不成形返回 None。登记读不出原样抛（OSError／ValueError）：
    闸门那边本来就把「读登记出错」当闸门出错处理，这里不替它吞。"""
    rec = store.doorkeeper_of(dept)
    b = rec.get(KEY) if isinstance(rec, dict) else None
    return b if valid(b) else None


def malformed(store, dept) -> bool:
    """登记里有 breaker 这个键、却不成形：True。页面据此把这个登记文件报进 errors（按没有熔断显示）。"""
    rec = store.doorkeeper_of(dept)
    return isinstance(rec, dict) and rec.get(KEY) is not None and not valid(rec.get(KEY))


def _in_words(seconds: float) -> str:
    """一段时间的人话：不到一分钟「不到 1 分钟」，不到一小时「N 分钟」，再长「N 小时 M 分钟」。
    负数按 0（时钟回拨、手改的记录不该让页面上出现「-3 分钟」）。"""
    s = max(0, int(seconds))
    if s < 60:
        return '不到 1 分钟'
    if s < 3600:
        return '%d 分钟' % (s // 60)
    return '%d 小时 %d 分钟' % (s // 3600, s % 3600 // 60)


def admit(store, dept, sid, ts) -> tuple[str, str]:
    """闸门在熔断期间的裁决（设计 §5.3）。返回 (动作, 原因)：
    - (CONTINUE, '')：没有熔断，或这笔已经作废——照旧往下走 patrol_text；
    - (PROBE, '')：放一条空巡检——不注入、不认领，模型只看到巡检提示原句、回一句 OK；
    - (BLOCK, 原因)：拦下。
    sid 是收到这条巡检的会话：熔断记的 session_id 与它不同，说明登记换了值守会话，这笔作废。
    拦下与放试探都先盖巡检章（last_patrol）——熔断期间巡检提示照样到，wake.patrol_stale 不报失联。
    """
    rec = store.doorkeeper_of(dept)
    b = rec.get(KEY) if isinstance(rec, dict) else None
    if b is None:
        return CONTINUE, ''
    if not valid(b):
        return CONTINUE, ''            # 不成形：当作没有熔断（反目标「误拦」）；页面会把这份登记报进 errors
    if b['session_id'] != sid:
        store.update_harness_doorkeeper(dept, **{KEY: None})       # 换了值守会话：这笔作废
        return CONTINUE, ''
    store.update_harness_doorkeeper(dept, last_patrol=ts)          # 巡检章照盖
    sent = b['probe_sent']
    if sent is not None:
        if ts - sent > PROBE_RESULT_WAIT:
            store.update_harness_doorkeeper(dept, **{KEY: None})   # 试探结果一直没回到日志：日志不可信，别拦
            return CONTINUE, ''
        return BLOCK, IN_FLIGHT_TEXT    # 试探在途：一律拦下，probe_now 原样留着（等结果回来再生效）
    if b['probe_now'] or ts >= b['next_probe']:
        store.update_harness_doorkeeper(dept, **{KEY: dict(b, probe_now=False,
                                                           next_probe=ts + PROBE_INTERVAL, probe_sent=ts)})
        return PROBE, ''
    return BLOCK, ('[link] 值守巡检：值守模型故障，本轮拦下（下次试探在 %s后）。'
                   % _in_words(b['next_probe'] - ts))


def note_failure(store, dept, reason, ts) -> bool:
    """应用日志里值守会话的一轮失败了（turn.failed）。已有有效熔断就记一笔（fails 加一、排下一次
    试探、probe_sent 清空，probe_now 不动）；没有就新开一笔——但要有证据：reason 是这一轮的模型失败
    原句。没有熔断又没有原句就不开（人手动打断那一类不该让值守停 10 分钟）。新开的 session_id 取
    登记里现在的值守会话；记的是别的会话的旧熔断不续，按新的开。
    登记不在、不成形、写不进去都返回 False：这本是给闸门看的附注，不能让路由器这一轮出错。"""
    try:
        rec = store.doorkeeper_of(dept)
    except (OSError, ValueError):
        return False
    if not isinstance(rec, dict):
        return False                    # 登记已经没了（注销、删除）：不凭一条失败造出一个部门
    sid = rec.get('session_id')
    if not isinstance(sid, str) or not sid:
        return False                    # 登记本身不成形：轮不到熔断来管
    old = rec.get(KEY)
    old = old if valid(old) and old['session_id'] == sid else None
    if old is None and not isinstance(reason, str):
        return False                    # 没有熔断、又没有证据：不开
    if old is None:
        new = {'session_id': sid, 'since': ts, 'fails': 1, 'reason': reason, 'failed_at': ts,
               'next_probe': ts + PROBE_FIRST, 'probe_now': False, 'probe_sent': None}
    else:
        new = dict(old, fails=old['fails'] + 1, failed_at=ts, next_probe=ts + PROBE_INTERVAL, probe_sent=None)
        if isinstance(reason, str):
            new['reason'] = reason      # 新的一轮有原句就用新的；没有就留着上一句
    try:
        store.update_harness_doorkeeper(dept, **{KEY: new})
    except (OSError, ValueError):
        return False
    return True


def note_success(store, dept) -> bool:
    """值守会话的一轮成功了（turn.completed）：熔断解除。没有有效熔断、写不进去都返回 False。
    值守会话的回合是串行的，失败之后出现的成功回合只能是试探、或操作者手动聊的一句。"""
    try:
        if of(store, dept) is None:
            return False
        store.update_harness_doorkeeper(dept, **{KEY: None})
    except (OSError, ValueError):
        return False
    return True


def note_model_changed(store, dept) -> bool:
    """值守会话换了模型（session.model.updated）：下一轮巡检就放试探，不等排定的时间。"""
    try:
        b = of(store, dept)
        if b is None or b['probe_now']:
            return False                # 没有熔断，或者已经排上了：不白写一次盘
        store.update_harness_doorkeeper(dept, **{KEY: dict(b, probe_now=True)})
    except (OSError, ValueError):
        return False
    return True


def request_probe(store, dept) -> str:
    """操作者点「刷新」：下一轮巡检就放试探。登记在、熔断有效才改（返回 OK）；登记不在或读不出
    返回 NO_DOORKEEPER；登记在但没有有效熔断返回 NO_BREAKER。写不进去把 OSError／ValueError 抛给
    调用方（页面那头回 500）——操作者点了按钮，不能悄悄当成功。"""
    try:
        rec = store.doorkeeper_of(dept)
    except (OSError, ValueError):
        return NO_DOORKEEPER
    if not isinstance(rec, dict) or not rec:
        return NO_DOORKEEPER
    b = rec.get(KEY)
    if not valid(b):
        return NO_BREAKER
    if not b['probe_now']:
        store.update_harness_doorkeeper(dept, **{KEY: dict(b, probe_now=True)})
    return OK


def view(store, dept, clock_offset=0.0) -> dict | None:
    """给页面看的熔断：FIELDS 那七个键，没有有效熔断返回 None。四个时刻补上 clock_offset
    （本机时钟 − 写记录的那台机器的时钟）：对面部门的熔断是对面时钟写的，页面按本机时钟算相对时间；
    本机部门补差是 0。probe_sent 是 None 时原样是 None。"""
    b = of(store, dept)
    if b is None:
        return None
    out = {}
    for key in FIELDS:
        value = b[key]
        out[key] = value + clock_offset if key in TIMES and value is not None else value
    return out


def summary(b, ts, clock_offset=0.0) -> str:
    """status 那一句的正文（不含「模型故障」四个字与括号）：<原因>，已暂停派活 <多久>，<下次试探何时>。
    b 是有效的熔断记录；clock_offset 同 view。"""
    paused = ts - (b['since'] + clock_offset)
    wait = b['next_probe'] + clock_offset - ts
    if b['probe_now']:
        when = '下一轮巡检就试探'
    elif b['probe_sent'] is not None:
        when = '试探在途'
    else:
        when = '下次试探在 %s后' % _in_words(wait)
    return '%s，已暂停派活 %s，%s' % (b['reason'], _in_words(paused), when)
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m unittest tests.test_breaker -v`
Expected: 34 条全部 OK（Task 3 会再加 1 条）。

- [ ] **Step 5: 提交**

```bash
git add link/breaker.py tests/test_breaker.py
git commit -m "feat(breaker): 值守熔断记录、闸门裁决、开关与查看"
```

---

### Task 2: 应用日志扫描多认值守会话自己的回合

**Files:**
- Modify: `link/applog.py`（import 一行；`scan` 里加一处调用；新增 `_watch_doorkeeper`）
- Test: `tests/test_applog.py`（import 一行；新增 `TestDoorkeeperScan`）

**Interfaces:**
- Consumes: Task 1 的 `breaker.note_failure(store, dept, reason, ts)`、`note_success(store, dept)`、`note_model_changed(store, dept)`；本文件已有的 `reason_text`、`_record_ts`、`_FAILED_EVENTS`。
- Produces: `applog._watch_doorkeeper(store, recs: list[dict], ts: float) -> int`（返回改了几笔熔断记录；模块私有，`scan` 每轮调一次）。`scan` 的返回值含义不变（仍是记进部门账的笔数）。

- [ ] **Step 1: 写失败的测试（`tests/test_applog.py` 末尾追加；文件头的 import 改成 `from link import applog, breaker`）**

```python
class TestDoorkeeperScan(unittest.TestCase):
    """扫一轮应用日志：本机值守会话自己的回合结果交给熔断（link.breaker）——失败有证据才开、成功就关、
    换模型就提前试探；别处的失败不碰熔断。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.store = Store(self.root)
        self.store.register('A', 'sess_a', machine='local')
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.logs = self.root / 'zlogs'; self.logs.mkdir()
        # 文件名按真实时钟取：scan 也按真实今天找文件
        self.today = applog.LOG_NAME_FMT % time.strftime('%Y-%m-%d')

    def _ev(self, sid, event, qid='q1', at='2026-12-18T00:19:52.293Z', **ctx):
        return json.dumps({'timestamp': at, 'level': 'warn', 'event': event, 'sessionId': sid,
                           'context': dict({'queryId': qid}, **ctx)}) + '\n'

    def _fail(self, sid='sess_dk', qid='q1', at='2026-12-18T00:19:40.000Z', reason='server_error',
              message='litellm.InternalServerError'):
        return self._ev(sid, 'model.request.failed', qid, at, reason=reason, statusCode=500,
                        statusMessage=message)

    def _write(self, text):
        (self.logs / self.today).write_text(text, encoding='utf-8')

    def _append(self, text):
        with open(self.logs / self.today, 'a', encoding='utf-8') as f:
            f.write(text)

    def breaker(self, dept='zcode'):
        return breaker.of(self.store, dept)

    def test_failed_turn_with_evidence_opens_the_breaker(self):
        self._write(self._fail() + self._ev('sess_dk', 'turn.failed'))
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 0)   # 返回值仍是「账」的笔数
        at = datetime.fromisoformat('2026-12-18T00:19:52.293Z').timestamp()
        self.assertEqual(self.breaker(), {
            'session_id': 'sess_dk', 'since': at, 'fails': 1,
            'reason': 'server_error（HTTP 500）：litellm.InternalServerError', 'failed_at': at,
            'next_probe': at + breaker.PROBE_FIRST, 'probe_now': False, 'probe_sent': None})

    def test_failed_turn_without_evidence_does_not_open(self):
        self._write(self._ev('sess_dk', 'turn.failed'))
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertIsNone(self.breaker())

    def test_evidence_of_another_turn_does_not_count(self):
        self._write(self._fail(qid='q1') + self._ev('sess_dk', 'turn.failed', qid='q2'))
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertIsNone(self.breaker())

    def test_a_cancelled_turn_is_not_evidence(self):
        self._write(self._fail(reason='cancelled') + self._ev('sess_dk', 'turn.failed'))
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertIsNone(self.breaker())

    def test_evidence_in_an_earlier_batch_does_not_open(self):
        # 设计写明的降级：最后一次模型失败与 turn.failed 被扫描恰好隔开——这一场不开
        self._write(self._fail())
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self._append(self._ev('sess_dk', 'turn.failed'))
        applog.scan(self.store, 2001.0, log_dir=self.logs)
        self.assertIsNone(self.breaker())

    def test_second_failed_turn_extends_the_outage(self):
        self._write(self._fail() + self._ev('sess_dk', 'turn.failed'))
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        first = self.breaker()['since']
        self._append(self._fail(at='2026-12-18T00:26:10.000Z', message='still down')
                     + self._ev('sess_dk', 'turn.failed', at='2026-12-18T00:26:16.000Z'))
        applog.scan(self.store, 2001.0, log_dir=self.logs)
        b = self.breaker()
        at = datetime.fromisoformat('2026-12-18T00:26:16.000Z').timestamp()
        self.assertEqual((b['since'], b['fails'], b['reason'], b['failed_at'], b['next_probe']),
                         (first, 2, 'server_error（HTTP 500）：still down', at, at + breaker.PROBE_INTERVAL))

    def test_completed_turn_closes_the_breaker(self):
        self._write(self._fail() + self._ev('sess_dk', 'turn.failed') + self._ev('sess_dk', 'turn.completed'))
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertIsNone(self.breaker())

    def test_model_change_schedules_a_probe(self):
        self._write(self._fail() + self._ev('sess_dk', 'turn.failed'))
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertFalse(self.breaker()['probe_now'])
        self._append(self._ev('sess_dk', 'session.model.updated', qid='', at='2026-12-18T00:27:00.000Z'))
        applog.scan(self.store, 2001.0, log_dir=self.logs)
        self.assertTrue(self.breaker()['probe_now'])

    def test_remote_doorkeeper_session_is_not_watched(self):
        self.store.set_harness_doorkeeper('BOX__zcode', 'sess_box')
        self._write(self._fail('sess_box') + self._ev('sess_box', 'turn.failed'))
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertIsNone(self.breaker('BOX__zcode'))

    def test_agent_sessions_do_not_touch_the_breaker(self):
        self._write(self._fail('sess_a') + self._ev('sess_a', 'turn.failed'))
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertIsNone(self.breaker())

    def test_a_bad_record_does_not_stop_the_watch(self):
        self._write('[1, 2]\nnot json\n' + self._fail() + self._ev('sess_dk', 'turn.failed'))
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertEqual(self.breaker()['fails'], 1)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m unittest tests.test_applog.TestDoorkeeperScan -v`
Expected: 全部 FAIL／ERROR（`self.breaker()` 返回 None，`assertIsNone` 之外的断言失败；成功关掉的那条是因为本来就没打开）。

- [ ] **Step 3: 改 `link/applog.py`**

(a) import 一行：

```python
from link import anomaly, breaker, dept
```

(b) `scan` 的 for 循环之后、`finally:` 之前加调用（8 个空格缩进，与 `for` 对齐）：

```python
        # 熔断：本机值守会话自己的回合结果（同一条游标、同一批记录）。放在记账之后——它出任何错都不能
        # 让前面的账少记；改了几笔也不计进返回值（那是账的笔数，路由器与测试都按它核对）
        _watch_doorkeeper(store, recs, ts)
    finally:
```

(c) `scan` 之后新增函数：

```python
def _watch_doorkeeper(store, recs: list[dict], ts: float) -> int:
    """这一批新记录里，本机值守会话自己的回合结果交给熔断（link.breaker）。返回改了几笔熔断记录。

    只认本机登记的值守会话（list_doorkeepers 里 machine 是本机的那些）——本机应用日志里只会出现本机
    session，对面部门的会话 ID 不进这张表。四种记录：
    - model.request.failed／model.network.failed 带原因原句：记在 (会话, queryId) 上，只在本批内有效；
    - turn.failed：breaker.note_failure。已有熔断照记；没有熔断要有同一 queryId 的原句才开——人手动
      打断那一类不该让值守停 10 分钟。原句与 turn.failed 被扫描恰好隔开时这一场不开，下一场照开；
    - turn.completed：breaker.note_success（值守会话的回合是串行的，失败之后出现的成功回合就是试探
      成功了，或操作者手动聊了一句）；
    - session.model.updated：breaker.note_model_changed（换了模型，下一轮巡检就试）。
    单条记录出错只丢这一条：一条坏记录不能拖垮整轮扫描（仓库通用纪律）。"""
    local = {}
    for rec in store.list_doorkeepers():
        if rec.get('machine') == dept.LOCAL and isinstance(rec.get('session_id'), str):
            local[rec['session_id']] = dept.dept_id(rec['machine'], rec['harness'])
    reasons = {}
    changed = 0
    for rec in recs:
        try:
            sid = rec.get('sessionId')
            if not isinstance(sid, str) or sid not in local:
                continue
            event = rec.get('event')
            ctx = rec.get('context')
            qid = ctx.get('queryId') if isinstance(ctx, dict) else None
            if event in _FAILED_EVENTS:
                text = reason_text(rec)
                if text is not None and isinstance(qid, str):
                    reasons[(sid, qid)] = text
            elif event == 'turn.failed':
                changed += breaker.note_failure(store, local[sid], reasons.get((sid, qid)),
                                                _record_ts(rec, ts))
            elif event == 'turn.completed':
                changed += breaker.note_success(store, local[sid])
            elif event == 'session.model.updated':
                changed += breaker.note_model_changed(store, local[sid])
        except Exception:
            continue                # 这一条没记上：丢它一条，不让后面的记录跟着漏掉
    return changed
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m unittest tests.test_applog -v`
Expected: 全部 OK（原有用例一条不变，新增 11 条）。

- [ ] **Step 5: 提交**

```bash
git add link/applog.py tests/test_applog.py
git commit -m "feat(breaker): 应用日志扫描认出值守会话自己的回合结果，开关熔断"
```

---

### Task 3: 闸门接上熔断

**Files:**
- Modify: `link/wake.py`（import 一行；模块 docstring 一句；`gate` 改写）
- Modify: `link/sync.py:818-819`（`LINK_MODULES` 加 `'breaker'`）
- Test: `tests/test_wake.py`（import 一行；新增 `TestGateBreaker`）、`tests/test_cli.py`（`TestCliWake` 加两条钩子用例）、`tests/test_breaker.py`（加一条上线清单用例）

**Interfaces:**
- Consumes: Task 1 的 `breaker.admit(store, dept, sid, ts) -> (动作, 原因)` 与三个动作常量。
- Produces: `wake.gate(store, sid, prompt, py, cli, ts=None)` 签名不变；熔断期间返回 `None`（空巡检放行）或 `wake.Blocked`。

- [ ] **Step 1: 写失败的测试**

`tests/test_wake.py`：import 改成 `from link import breaker, wake`；`TestGate` 类之后追加：

```python
class TestGateBreaker(_WakeTest):
    """熔断：值守自己的模型连续失败时，闸门在认领与拼装之前先问 breaker.admit——拦下（照盖巡检章、
    什么都不认领），或到了试探时刻放一条不带活的空巡检。"""

    PY, CLI = 'C:/py.exe', 'C:/cli.py'

    def setUp(self):
        super().setUp()
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.projects_add('a=%s=local' % UUID1)       # 新鲜的项目注册表：同步块不到期（同 TestGate.setUp）
        self.store.projects_commit()

    def gate(self, ts, prompt=wake.PATROL_PROMPT, sid='sess_dk'):
        return wake.gate(self.store, sid, prompt, self.PY, self.CLI, ts=ts)

    def breaker(self, **over):
        rec = {'session_id': 'sess_dk', 'since': 900.0, 'fails': 1, 'reason': 'server_error（HTTP 500）：x',
               'failed_at': 1000.0, 'next_probe': 1600.0, 'probe_now': False, 'probe_sent': None}
        rec.update(over)
        self.store.update_harness_doorkeeper('zcode', breaker=rec)
        return self.store.doorkeeper_of('zcode')

    def request_for_a(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 1)

    def test_blocks_and_claims_nothing_while_the_model_is_down(self):
        self.request_for_a()                                             # A 在等唤醒
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'new'})   # 创建请求在等
        self.store.projects_path.unlink()                                # 项目清单也过期了（同步块本该注入）
        self.breaker()
        verdict = self.gate(1005.0)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertEqual(verdict.reason, '[link] 值守巡检：值守模型故障，本轮拦下（下次试探在 9 分钟后）。')
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])         # 名单没被认领
        self.assertEqual(len(self.store.pending_requests()), 1)                        # 请求没被认领
        self.assertIsNone(self.store.doorkeeper_of('zcode')['wait_started'])           # 没放行：不起算预算
        self.assertEqual(self.store.doorkeeper_of('zcode')['last_patrol'], 1005.0)     # 巡检章照盖（不报失联）
        self.assertFalse(self.store.projects_attempt_path.exists())                    # 同步也没被触发

    def test_bare_probe_goes_out_at_the_appointed_time(self):
        self.request_for_a()
        self.breaker()
        self.assertIsNone(self.gate(1600.0))                 # 不注入任何文本：模型只看到巡检提示原句
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])         # 试探不认领
        dk = self.store.doorkeeper_of('zcode')
        self.assertIsNone(dk['wait_started'])
        self.assertEqual(dk['last_patrol'], 1600.0)
        self.assertEqual((dk['breaker']['probe_sent'], dk['breaker']['next_probe'], dk['breaker']['probe_now']),
                         (1600.0, 1600.0 + breaker.PROBE_INTERVAL, False))

    def test_refresh_releases_a_probe_early(self):
        self.breaker(probe_now=True)
        self.assertIsNone(self.gate(1005.0))
        self.assertFalse(self.store.doorkeeper_of('zcode')['breaker']['probe_now'])

    def test_probe_in_flight_blocks(self):
        self.breaker(probe_sent=1000.0, next_probe=2800.0)
        verdict = self.gate(1010.0)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertIn('试探还没有结果', verdict.reason)

    def test_a_probe_that_never_reports_falls_back_to_todays_behavior(self):
        self.request_for_a()
        self.breaker(probe_sent=1000.0, next_probe=2800.0)
        text = self.gate(1000.0 + breaker.PROBE_RESULT_WAIT + 1.0)
        self.assertIsInstance(text, str)                     # 当作没有熔断：照旧认领并注入名单
        self.assertIn('有 1 个 agent 待唤醒', text)
        self.assertEqual(self.store.pending_wake(), [])
        self.assertIsNone(self.store.doorkeeper_of('zcode')['breaker'])

    def test_breaker_of_a_previous_session_is_discarded(self):
        self.breaker(session_id='sess_old')
        verdict = self.gate(1005.0)
        self.assertIsInstance(verdict, wake.Blocked)         # 没有待办：走的是原来的「安静轮」那一句
        self.assertIn('没有待唤醒的 agent', verdict.reason)
        self.assertIsNone(self.store.doorkeeper_of('zcode')['breaker'])

    def test_malformed_breaker_does_not_block(self):
        self.store.update_harness_doorkeeper('zcode', breaker={'fails': 'many'})
        verdict = self.gate(1005.0)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertIn('没有待唤醒的 agent', verdict.reason)  # 拦它的是「没有活」，不是熔断

    def test_ordinary_prompts_are_untouched_while_tripped(self):
        self.breaker()
        self.assertIsNone(self.gate(1005.0, prompt='你好'))
        self.assertIsNone(self.store.doorkeeper_of('zcode')['last_patrol'])   # 不是巡检：熔断这一段根本不跑
```

`tests/test_cli.py`：`TestCliWake` 的 `test_status_shows_wake_state` 之后追加（走真实的 `cli.hook`）：

```python
    def _tripped(self, next_probe):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.update_harness_doorkeeper('zcode', breaker={
            'session_id': 'sess_dk', 'since': now() - 1200.0, 'fails': 1, 'reason': 'x',
            'failed_at': now() - 600.0, 'next_probe': next_probe, 'probe_now': False, 'probe_sent': None})

    def test_hook_blocks_a_patrol_while_the_breaker_is_tripped(self):
        self._tripped(now() + 600.0)
        text = self._hook('UserPromptSubmit', {'session_id': 'sess_dk', 'prompt': wake.PATROL_PROMPT})
        self.assertIsInstance(text, wake.Blocked)
        self.assertIn('值守模型故障', text.reason)

    def test_hook_passes_a_bare_probe_while_the_breaker_is_tripped(self):
        # 熔断期间到点的巡检：钩子放行且不注入任何文本——模型只看到巡检提示原句
        self._tripped(now() - 1.0)
        self.assertIsNone(self._hook('UserPromptSubmit', {'session_id': 'sess_dk', 'prompt': wake.PATROL_PROMPT}))
        b = self.store.doorkeeper_of('zcode')['breaker']
        self.assertEqual((b['probe_now'], b['probe_sent'] is not None), (False, True))
```

`tests/test_breaker.py` 末尾追加：

```python
class TestRollout(unittest.TestCase):

    def test_breaker_is_in_the_remote_self_check_list(self):
        # 对面机器装完代码后的自检逐个 import sync.LINK_MODULES；wake 顶层 import 了 breaker，清单里必须有它
        from link import sync
        self.assertIn('breaker', sync.LINK_MODULES)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m unittest tests.test_wake.TestGateBreaker tests.test_breaker.TestRollout -v`
Expected: `TestGateBreaker` 里「拦下」「空巡检」「在途」「试探不回报」各条 FAIL（熔断没接上，闸门照旧认领并注入名单）；`TestRollout` FAIL（`'breaker' not found`）。

- [ ] **Step 3: 改代码**

`link/wake.py`——import 加一行（放在 `from link.dept import …` 之前）：

```python
from link import breaker
```

模块 docstring 第 1 行里的 `闸门（gate）、` 换成：

```python
闸门（gate；熔断期间先问 breaker.admit：拦下或放一条不带活的空巡检，不认领）、
```

`gate` 整个函数换成：

```python
def gate(store, sid, prompt, py, cli, ts=None):
    """UserPromptSubmit 的闸门。不是巡检返回 None，其余 prompt 的行为完全不变。

    认领与拼装在 `patrol_text`，闸门只判提示与拦下。
    巡检落在未登记的会话：拦下，请求原地不动。
    落在登记的值守会话（doorkeeper_by_session 反查它属于哪个部门）：先过熔断（breaker.admit）——
    值守自己的模型连续失败时，这里就拦下（照盖巡检章、什么都不认领），或到了试探时刻放一条不带活
    的空巡检（直接返回 None，不注入任何文本）；没有熔断才交给 patrol_text 认领本部门的唤醒名单与
    创建请求、记巡检时间并拼装注入文本；三段全空才拦。
    返回 str（注入文本）或 Blocked，由 cli 的 IO 层分别放行、退出 2。
    """
    if not is_patrol(prompt):
        return None
    dept = store.doorkeeper_by_session(sid)
    if dept is None:
        return Blocked('[link] 值守巡检：本会话不是登记的值守会话，本轮拦下。')
    action, why = breaker.admit(store, dept, sid, now() if ts is None else ts)
    if action == breaker.PROBE:
        return None                     # 空巡检：不注入、不认领，模型只看到巡检提示原句、回一句 OK
    if action == breaker.BLOCK:
        return Blocked(why)
    text = patrol_text(store, dept, py, cli, ts=ts)
    if text is None:
        return Blocked('[link] 值守巡检：没有待唤醒的 agent，也没有待执行的操作，本轮拦下。')
    return text
```

`link/sync.py`：

```python
LINK_MODULES = ('ported', 'dept', 'store', 'wake', 'ask', 'blobs', 'ops', 'machines', 'remote',
                'sync', 'transfer', 'router', 'cli', 'ui', 'breaker')
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m unittest tests.test_wake tests.test_breaker tests.test_cli -v`
Expected: 全部 OK；原有用例一条不变。

- [ ] **Step 5: 提交**

```bash
git add link/wake.py link/sync.py tests/test_wake.py tests/test_cli.py tests/test_breaker.py
git commit -m "feat(breaker): 闸门在认领前先过熔断——拦下或放空巡检"
```

---

### Task 4: `link status` 每个部门一行带熔断

**Files:**
- Modify: `link/cli.py:1036-1038`（`_cmd_status` 里 print 之前）
- Test: `tests/test_cli.py`（`TestCliWake` 加一条）

**Interfaces:**
- Consumes: Task 1 的 `breaker.of(store, dept)`、`breaker.summary(b, ts, clock_offset)`。
- Produces: `status` 输出里熔断有效时行尾多一段 `；模型故障（…）`。

- [ ] **Step 1: 写失败的测试（`tests/test_cli.py` 的 `TestCliWake`，上一任务加的两条钩子用例之后）**

```python
    def test_status_reports_the_breaker_per_department(self):
        t0 = now()
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.update_harness_doorkeeper('zcode', last_patrol=t0, breaker={
            'session_id': 'sess_dk', 'since': t0 - 1250.0, 'fails': 2,
            'reason': 'server_error（HTTP 500）：litellm.InternalServerError', 'failed_at': t0 - 650.0,
            'next_probe': t0 + 650.0, 'probe_now': False, 'probe_sent': None})
        self.store.set_harness_doorkeeper('wb', 'sess_wb')            # 对照：没有熔断的部门那一行一字不加
        self.store.update_harness_doorkeeper('wb', last_patrol=t0)
        rc, out, _ = self._run(['status'], sid=None)
        zcode_line = [l for l in out.splitlines() if l.startswith('值守 zcode：')][0]
        wb_line = [l for l in out.splitlines() if l.startswith('值守 wb：')][0]
        self.assertTrue(zcode_line.endswith(
            '；模型故障（server_error（HTTP 500）：litellm.InternalServerError，已暂停派活 20 分钟，'
            '下次试探在 10 分钟后）'), zcode_line)
        self.assertNotIn('模型故障', wb_line)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m unittest tests.test_cli.TestCliWake.test_status_reports_the_breaker_per_department -v`
Expected: FAIL（那一行结尾没有「；模型故障」）。

- [ ] **Step 3: 改 `link/cli.py`**

`_cmd_status` 的部门循环里，把

```python
            if wake.patrol_stale(store, dept.dept_id(machine, harness), clock_offset=offset):
                line += '；失联（超过 10 分钟没有巡检）'
            print(line)
```

改成

```python
            if wake.patrol_stale(store, dept.dept_id(machine, harness), clock_offset=offset):
                line += '；失联（超过 10 分钟没有巡检）'
            # 熔断（值守自己的模型连续失败）：熔断的时刻是写登记的那台机器的时钟，对面部门补差后再算
            # 「已暂停多久／多久后试探」；不成形的熔断 breaker.of 当作没有，这里不显示
            from link import breaker   # 函数内 import（模块头纪律：不加重顶层依赖）
            tripped = breaker.of(store, dept.dept_id(machine, harness))
            if tripped is not None:
                line += '；模型故障（%s）' % breaker.summary(tripped, now(), offset)
            print(line)
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m unittest tests.test_cli.TestCliWake -v`
Expected: 全部 OK（原有 status 用例的行尾断言 `endswith('；失联…')` 不受影响——它们没有熔断）。

- [ ] **Step 5: 提交**

```bash
git add link/cli.py tests/test_cli.py
git commit -m "feat(breaker): status 每个部门一行带熔断原因与下次试探"
```

---

### Task 5: 快照带出熔断，`POST /api/doorkeeper/probe`

**Files:**
- Modify: `link/ui.py`（模块 docstring 第 2–6 行的路由清单；`:95` import；`_doorkeeper`（约 336–356）；`POST_ROUTES`（约 665–669）；`do_POST` 的 route 字典（约 728–742）；`_request_resend` 之后加 `_doorkeeper_probe`）
- Test: `tests/test_ui.py`（三处路由清单；`_ServerTest` 加一条路由用例；新增 `TestBreakerSnapshot`；`TestPage` 的路径白名单）

**Interfaces:**
- Consumes: Task 1 的 `breaker.view(store, dept, clock_offset)`、`breaker.malformed(store, dept)`、`breaker.request_probe(store, dept)`、`breaker.NO_DOORKEEPER`／`NO_BREAKER`。
- Produces: `/api/state` 每个部门的 `doorkeeper` 多两个键——`breaker`（`{since, failed_at, next_probe, probe_sent, fails, reason, probe_now}` 或 None）与 `probe`（布尔）；新路由 `POST /api/doorkeeper/probe`，请求体 `{"harness": …, "machine": …}`，200 `{"ok": true}`／404 `{"error": "没有这个值守"}`／409 `{"error": "值守没有在熔断，不需要刷新"}` 或 `{"error": "对面机器上的值守请在那台机器上刷新"}`。

- [ ] **Step 1: 写失败的测试**

`tests/test_ui.py`：

(1) `_ServerTest.test_post_routes_and_methods` 里的元组与注释：

```python
        # POST 只认列出的十六条，一条不多、一条不少（跨机器那期加四条 harness 流程路由，连线那期加
        # 两条连线／拆线，熔断那期加一条值守「刷新」）
        self.assertEqual(ui.POST_ROUTES,
                         ('/api/department/name', '/api/router/start', '/api/router/stop',
                          '/api/agent/create', '/api/harness/create', '/api/group/create',
                          '/api/agent/delete', '/api/request/cancel', '/api/request/resend',
                          '/api/harness/delete', '/api/harness/delete/force', '/api/harness/cancel',
                          '/api/harness/retry', '/api/wire/create', '/api/wire/delete',
                          '/api/doorkeeper/probe'))
```

(2) `test_write_routes_require_all_fields` 与 `test_write_routes_share_the_defense_lines` 两个路径元组末尾都加 `'/api/doorkeeper/probe'`。

(3) `_ServerTest` 里 `test_request_resend_route` 之后加：

```python
    def test_doorkeeper_probe_route(self):
        local = {'harness': 'zcode', 'machine': ops.this_machine()}
        self.assertEqual(self._write('/api/doorkeeper/probe', local), (404, {'error': '没有这个值守'}))
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.assertEqual(self._write('/api/doorkeeper/probe', local),
                         (409, {'error': '值守没有在熔断，不需要刷新'}))
        self.store.update_harness_doorkeeper('zcode', breaker={
            'session_id': 'sess_dk', 'since': 1.0, 'fails': 1, 'reason': 'x', 'failed_at': 2.0,
            'next_probe': 3.0, 'probe_now': False, 'probe_sent': None})
        self.assertEqual(self._write('/api/doorkeeper/probe', local), (200, {'ok': True}))
        self.assertTrue(self.store.doorkeeper_of('zcode')['breaker']['probe_now'])
        # 对面机器上的部门：那边的登记是对面的正本，这边写不进去
        self.store.set_harness_doorkeeper('BOX__zcode', 'sess_box')
        self.assertEqual(self._write('/api/doorkeeper/probe', {'harness': 'zcode', 'machine': 'BOX'}),
                         (409, {'error': '对面机器上的值守请在那台机器上刷新'}))
        # 字段不是字符串：当没有这个值守；缺字段：400
        self.assertEqual(self._write('/api/doorkeeper/probe', {'harness': 5, 'machine': 'BOX'}),
                         (404, {'error': '没有这个值守'}))
        self.assertEqual(self._write('/api/doorkeeper/probe', {'machine': 'BOX'}),
                         (400, {'error': '请求体不是 JSON 对象'}))
```

(4) `TestAnomalySnapshot` 之后加：

```python
class TestBreakerSnapshot(_SnapshotTest):
    """快照把熔断带出来：doorkeeper 多 breaker（没有就是 None）与 probe（本机部门才为 True）。"""

    def breaker_rec(self, sid, **over):
        rec = {'session_id': sid, 'since': 1000.0, 'fails': 2, 'reason': 'server_error（HTTP 500）：x',
               'failed_at': 1500.0, 'next_probe': 3000.0, 'probe_now': False, 'probe_sent': None}
        rec.update(over)
        return rec

    def view_of(self, sid, **over):
        """快照里的 breaker 不带 session_id（页面用不到它）：七个键。"""
        return {k: v for k, v in self.breaker_rec(sid, **over).items() if k != 'session_id'}

    def dept_of_snapshot(self, state, machine):
        return [d for d in state['departments'] if (d['harness'], d['machine']) == ('zcode', machine)][0]

    def test_local_breaker_reaches_the_snapshot_with_the_refresh_flag(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.update_harness_doorkeeper('zcode', breaker=self.breaker_rec('sess_dk'))
        dk = self.dept_of_snapshot(ui.snapshot(self.store, ts=2000.0), ops.this_machine())['doorkeeper']
        self.assertEqual(dk['breaker'], self.view_of('sess_dk'))
        self.assertTrue(dk['probe'])

    def test_remote_breaker_has_no_refresh_flag(self):
        self.store.set_harness_doorkeeper('BOX__zcode', 'sess_box')
        self.store.update_harness_doorkeeper('BOX__zcode', breaker=self.breaker_rec('sess_box'))
        dk = self.dept_of_snapshot(ui.snapshot(self.store, ts=2000.0), 'BOX')['doorkeeper']
        self.assertEqual(dk['breaker'], self.view_of('sess_box'))      # 没有机器记录：补差 0，原值
        self.assertFalse(dk['probe'])

    def test_without_a_breaker_the_field_is_none(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        dk = self.dept_of_snapshot(ui.snapshot(self.store, ts=2000.0), ops.this_machine())['doorkeeper']
        self.assertIsNone(dk['breaker'])
        self.assertTrue(dk['probe'])

    def test_malformed_breaker_reads_as_none_and_is_reported(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.update_harness_doorkeeper('zcode', breaker={'fails': 'many'})
        state = ui.snapshot(self.store, ts=2000.0)
        dk = self.dept_of_snapshot(state, ops.this_machine())['doorkeeper']
        self.assertIsNone(dk['breaker'])
        self.assertIn('doorkeepers/zcode.json', state['errors'])
```

(5) `TestPage.test_page_fetches_only_known_api_paths`：只把 `allowed` 集合加上 `'/api/doorkeeper/probe'`（页面里出现这个路径的字符串要等 Task 6，所以断言「页面里都有」的那个循环留到 Task 6 再加——本任务做完时这条用例仍然是绿的）。

(6) **既有用例跟着两个新键走**：`_SnapshotTest` 里有六处断言把整个 `doorkeeper` 字典逐键钉死（分属五条用例）——现在多出 `breaker` 与 `probe`。都是本机部门（`probe` 为 True），把期望值补上两个键（各处只改等号右边）：

```python
# 四处：test_doorkeeper_absent_stale_and_never_patrolled、test_bad_records_are_reported_not_fatal、
# test_snapshot_survives_unreadable_doorkeeper_file、test__doorkeeper_reads_own_harness 的第一处：
{'registered': False, 'last_patrol': None, 'stale': False, 'breaker': None, 'probe': True}
# test__doorkeeper_reads_own_harness 第一处元组列表的另一半：
{'registered': True, 'last_patrol': 900.0, 'stale': False, 'breaker': None, 'probe': True}
# test_doorkeeper_only_harness_is_a_department：
{'registered': True, 'last_patrol': None, 'stale': False, 'breaker': None, 'probe': True}
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m unittest tests.test_ui._ServerTest.test_doorkeeper_probe_route tests.test_ui.TestBreakerSnapshot tests.test_ui._ServerTest.test_post_routes_and_methods -v`
Expected: 全部 FAIL／ERROR（路由 404、`'breaker'` 键不存在、`POST_ROUTES` 元组不等）。

- [ ] **Step 3: 改 `link/ui.py`**

(a) 模块 docstring 第 2 行「十五条 POST」改「十六条 POST」；第 6 行

```python
/api/wire/delete，一条值守熔断「刷新」的 /api/doorkeeper/probe），run 是 link ui 的入口。
```

(b) import：

```python
from link import anomaly, blobs, breaker, dept, machines, ops, remote, router, transfer, wake
```

(c) `_doorkeeper` 换成：

```python
def _doorkeeper(store, key, ts, errors, clock_offset=0.0) -> dict:
    """部门标题栏的字段：registered、last_patrol、stale、breaker、probe；key 是部门的键 (harness, machine)。

    值守登记按部门 ID 存（doorkeeper_of）：key 里的 machine 是显示名，本机（machine 就是这台
    机器的名字）部门的 ID 是 harness 名，对面是 机器__harness。last_patrol 不是时间戳
    （_time_or_none）按空值。读登记、判失联出错（文件读不出、不是 JSON、记录不是字典、
    last_patrol 不是数字）时只报 'doorkeepers/<部门 ID>.json'，按未登记处理。clock_offset
    是对面机器的时钟差（中心 − 对面）：登记是对面写的正本、巡检章按对面时钟盖，失联判定
    先补差（R38）；last_patrol 照原值下发——页面的相对时间自己补差，不双重修正。

    breaker（值守自己的模型连续失败时的熔断）：有效的那笔由 breaker.view 给出，四个时刻已按
    clock_offset 补成本机时钟；登记里有这笔却不成的按没有熔断显示，并把登记文件名报进 errors。
    probe 为 True 才渲染「刷新」按钮：登记是本机写的才改得动，对面部门的正本在那台机器上。"""
    info = {'registered': False, 'last_patrol': None, 'stale': False, 'breaker': None, 'probe': False}
    # 部门 ID 从 (harness, machine) 拼：本机的 machine 在 key 里是显示名，先归回 'local'
    did = dept.dept_id(dept.LOCAL if key[1] == ops.this_machine() else key[1], key[0])
    try:
        rec = store.doorkeeper_of(did)
        if isinstance(rec, dict) and rec:
            # 先把三样都算出来再改 info：任何一步抛错时 info 还是"未登记"，不会被改了一半
            stale = wake.patrol_stale(store, did, ts, clock_offset)
            tripped = breaker.view(store, did, clock_offset)
            broken = tripped is None and breaker.malformed(store, did)
            info.update(registered=True, last_patrol=_time_or_none(rec.get('last_patrol')), stale=stale,
                        breaker=tripped)
            if broken:
                errors.append('doorkeepers/%s.json' % did)
    except (OSError, ValueError, TypeError, AttributeError):
        errors.append('doorkeepers/%s.json' % did)
    info['probe'] = key[1] == ops.this_machine()
    return info
```

(d) `POST_ROUTES` 元组末尾加 `'/api/doorkeeper/probe'`；`do_POST` 的 route 字典加一行：

```python
                     '/api/wire/delete': self._wire_delete,
                     '/api/doorkeeper/probe': self._doorkeeper_probe}.get(path)
```

(e) `_request_resend` 之后加：

```python
    def _doorkeeper_probe(self) -> None:
        """POST /api/doorkeeper/probe：让本机某个部门的值守下一轮巡检就放一条试探（页面上的「刷新」）。
        请求体 {harness, machine}（与改名同一个部门键）。200 回 {'ok': True}；这个部门没有值守登记
        404 '没有这个值守'；登记在但没有熔断 409 '值守没有在熔断，不需要刷新'；对面机器上的部门
        409 '对面机器上的值守请在那台机器上刷新'（那边的登记是对面的正本，这边写不进去）。
        没有 ops 包装，处理函数直接调 breaker.request_probe。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if 'harness' not in req or 'machine' not in req:
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        harness, machine = req['harness'], req['machine']
        if not (isinstance(harness, str) and isinstance(machine, str)):
            self._json(404, {'error': '没有这个值守'})
            return
        if machine != ops.this_machine():
            self._json(409, {'error': '对面机器上的值守请在那台机器上刷新'})
            return
        try:
            outcome = breaker.request_probe(self.server.store, dept.dept_id(dept.LOCAL, harness))
        except Exception as e:  # noqa: BLE001  接任何异常，同其余写接口
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        if outcome == breaker.NO_DOORKEEPER:
            self._json(404, {'error': '没有这个值守'})
        elif outcome == breaker.NO_BREAKER:
            self._json(409, {'error': '值守没有在熔断，不需要刷新'})
        else:
            self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
            self._json(200, {'ok': True})
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m unittest tests.test_ui._ServerTest tests.test_ui.TestBreakerSnapshot tests.test_ui._SnapshotTest tests.test_ui.TestPage -v`
Expected: 全部 OK（含原有的三条路由清单用例；`_SnapshotTest` 的六处期望值已补上两个新键）。

- [ ] **Step 5: 提交**

```bash
git add link/ui.py tests/test_ui.py
git commit -m "feat(breaker): 快照带出熔断，POST /api/doorkeeper/probe 立刻试探"
```

---

### Task 6: 页面——「模型故障」芯片、原因两行、「刷新」按钮

**Files:**
- Modify: `link/static/contacts.js`（`buildDoorkeeperLine`（385–393）、`buildDepartmentHead` 里失联芯片那行（406）、它的调用处（435）、`renderContacts` 的 sig（453–456）；新增 `breakerWhen`、`breakerSig`、`probeDoorkeeper`）
- Modify: `link/static/ui.css:138` 之后加三条规则
- Test: `tests/test_ui.py`（`TestPage` 加一条）、`tests/test_ui_page.py`（末尾加 `TestBreakerView`）

**Interfaces:**
- Consumes: Task 5 快照里的 `d.doorkeeper.breaker`（七个键）与 `d.doorkeeper.probe`；`app.js` 的 `el`、`chip`、`ago`、`clock`、`isTime`、`state`、`post`、`poll`；`forms.js` 的 `setNotice`。
- Produces: 页面契约——部门标题 `.chip.stuck` 文字「模型故障」；`.harness-breaker` 里三条 `.harness-health`（第三条含 `.op-btn` 「刷新」，仅本机部门）；点击发 `POST /api/doorkeeper/probe` `{harness, machine}`。

- [ ] **Step 1: 写失败的测试**

`tests/test_ui.py` 的 `TestPage` 加：

```python
    def test_page_shows_the_doorkeeper_breaker_and_refreshes_through_the_one_post(self):
        # 熔断那期：标题芯片、原因两行、本机部门的「刷新」——都走页面唯一的那个 post()
        for needle in ("chip('stuck', '模型故障')", "'模型故障：' + dk.breaker.reason", "'已暂停派活 '",
                       "post('/api/doorkeeper/probe'", '已安排：下一轮巡检（1 分钟内）放一条试探',
                       'function breakerSig(b)', 'function probeDoorkeeper(d, btn)', 'probeDoorkeeper(d, probe)'):
            self.assertIn(needle, self.html, msg=needle)
```

`tests/test_ui_page.py` 末尾加：

```python
class TestBreakerView(UiChromeCase):
    """熔断那期：值守自己的模型连续失败时，部门标题出「模型故障」芯片，值守行多出原因与「已暂停派活」
    两行，本机部门带「刷新」、对面部门没有。熔断记录要在 open_ui() 之前写进值守登记。"""

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '验收提问方')

    def breaker(self, dept, sid, **over):
        rec = {'session_id': sid, 'since': time.time() - 1560.0, 'fails': 2,
               'reason': 'server_error（HTTP 500）：litellm.InternalServerError',
               'failed_at': time.time() - 60.0, 'next_probe': time.time() + 600.0,
               'probe_now': False, 'probe_sent': None}
        rec.update(over)
        self.store.update_harness_doorkeeper(dept, breaker=rec)

    def test_chip_reason_and_refresh_button_for_the_local_department(self):
        dept = anomaly.dept_of(self.store.agent('A'))
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        self.breaker(dept, 'sess_dk')
        self.open_ui()
        self.wait("document.querySelector('#contacts .harness-breaker') !== null")
        self.assertIn('模型故障', self.texts('#contacts .harness-head .chip'))
        lines = self.texts('#contacts .harness-breaker .harness-health')
        self.assertEqual(lines[1], '模型故障：server_error（HTTP 500）：litellm.InternalServerError')
        self.assertTrue(lines[2].startswith('已暂停派活 26 分钟，下次试探 '), lines[2])
        self.assertEqual(self.texts('#contacts .harness-breaker .op-btn'), ['刷新'])

    def test_remote_department_shows_the_chip_but_no_button(self):
        self.store.set_harness_doorkeeper('BOX__zcode', 'sess_box')
        self.breaker('BOX__zcode', 'sess_box')
        self.open_ui()
        self.wait("document.querySelector('#contacts .harness-breaker') !== null")
        self.assertIn('模型故障', self.texts('#contacts .harness-head .chip'))
        self.assertEqual(self.texts('#contacts .harness-breaker .op-btn'), [])

    def test_refresh_posts_and_the_live_page_shows_the_scheduled_probe(self):
        dept = anomaly.dept_of(self.store.agent('A'))
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        self.breaker(dept, 'sess_dk')
        self.open_ui()
        self.wait("document.querySelector('#contacts .harness-breaker .op-btn') !== null")
        self.click('#contacts .harness-breaker .op-btn')
        self.wait("!document.getElementById('notice').hidden && "
                  "document.getElementById('notice').textContent.includes('已安排')")
        # 不刷新页面：下一份快照把「下一轮巡检就试探」带上来（重画判据里带了熔断字段）
        self.wait("document.querySelector('#contacts .harness-breaker').textContent.includes('下一轮巡检就试探')")
        self.assertTrue(self.store.doorkeeper_of(dept)['breaker']['probe_now'])
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m unittest tests.test_ui.TestPage.test_page_shows_the_doorkeeper_breaker_and_refreshes_through_the_one_post tests.test_ui_page.TestBreakerView -v`
Expected: 全部 FAIL（页面里没有那些字符串与元素）。

- [ ] **Step 3: 改 `link/static/contacts.js`，并补上 Task 5 留下的那半处测试**

`tests/test_ui.py` 的 `TestPage.test_page_fetches_only_known_api_paths`：下面那个「写接口页面上都有」的路径循环末尾加 `'/api/doorkeeper/probe'`。

(a) `buildDoorkeeperLine` 整个函数换成下面四个函数：

```js
// 值守那一行（折叠时整个不渲染）：登记与最近巡检；失联时文字变红，标记在标题栏里。
// 值守自己的模型连续失败（熔断）时多出两行：原因原句、「已暂停派活 …，下次试探 …」，本机部门带「刷新」
function buildDoorkeeperLine(d) {
  const dk = d.doorkeeper;
  const health = el('div', 'harness-health');
  if (!dk.registered) health.textContent = '值守：未登记';
  else if (!isTime(dk.last_patrol)) health.textContent = '值守：还没巡检过';
  else health.append('值守：最近巡检 ', agoLabel(dk.last_patrol));
  if (dk.stale) health.classList.add('stale');
  if (!dk.breaker) return health;
  const box = el('div', 'harness-breaker');
  box.append(health);
  // 原因是 ZCode 应用日志里那句原话：可能很长，自成一行、可折行
  box.append(el('div', 'harness-health stale', '模型故障：' + dk.breaker.reason));
  const line = el('div', 'harness-health stale breaker-line');
  // ago() 给的是「N 分钟前」，这里要的是时长：去掉那个「前」
  line.append('已暂停派活 ' + ago(state.now - dk.breaker.since).replace('前', '') + '，' + breakerWhen(dk.breaker));
  if (dk.probe) {
    const probe = el('button', 'op-btn', '刷新');
    probe.type = 'button';
    probe.title = '让值守下一轮巡检（1 分钟内）就放一条试探，不等排定的时间';
    probe.addEventListener('click', () => probeDoorkeeper(d, probe));
    line.append(probe);
  }
  box.append(line);
  return box;
}

// 下次试探什么时候：点了刷新等下一轮；放出去了还没结果；否则是排定的时刻（按浏览器本地时区）
function breakerWhen(b) {
  if (b.probe_now) return '下一轮巡检就试探';
  if (isTime(b.probe_sent)) return '试探在途';
  return '下次试探 ' + clock(b.next_probe);
}

// 熔断那几行的重画判据：原因、失败轮数、下一轮就试探、试探在途与否、排定的时刻，以及「已暂停派活」的
// 分钟数（它跟着快照走，每过一分钟要换一次字）。没有熔断是 null
function breakerSig(b) {
  return b ? [b.reason, b.fails, b.probe_now, isTime(b.probe_sent), b.next_probe,
              Math.floor((state.now - b.since) / 60)] : null;
}

// 「刷新」：成败都刷一轮快照——熔断那行以快照为准；失败的那句进底部提示行。在途时忽略再点（双击不出
// 第二条提示）：在途标记落在按钮上，快照重画把它换掉之后标记自然没了
async function probeDoorkeeper(d, btn) {
  if (btn.dataset.busy) return;
  btn.dataset.busy = '1';
  try {
    const res = await post('/api/doorkeeper/probe', { harness: d.harness, machine: d.machine });
    if (!res.ok) setNotice(res.data && res.data.error ? res.data.error : '没成功，稍后再试');
    else setNotice('已安排：下一轮巡检（1 分钟内）放一条试探');
    poll();
  } finally {
    delete btn.dataset.busy;
  }
}
```

(b) `buildDepartmentHead` 里失联芯片那行之后加：

```js
  if (dk.breaker) toggle.append(chip('stuck', '模型故障'));
```

(c) 它的调用处（原 `if (!isFolded) head.append(buildDoorkeeperLine(dk));`）改成：

```js
  if (!isFolded) head.append(buildDoorkeeperLine(d));
```

(d) `renderContacts` 的 sig 末尾加一项：

```js
    const sig = JSON.stringify([d.name, d.renamed, d.logo, folded, d.agents.length,
                                dk.registered, isTime(dk.last_patrol), dk.stale,
                                (d.agents || []).filter((a) => a.anomaly).length, breakerSig(dk.breaker)]);
```

`link/static/ui.css` 第 138 行（`.harness-health.stale`）之后加：

```css
.harness-breaker { width: 100%; }
/* 熔断的第二行：文字与「刷新」同一行，按钮靠右；原因与「已暂停」都是红字（沿用 harness-health.stale） */
.harness-health.breaker-line { display: flex; flex-wrap: wrap; align-items: center; column-gap: 6px; }
.breaker-line .op-btn { margin-left: auto; }
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m unittest tests.test_ui tests.test_ui_page -v`
Expected: 全部 OK（含 Task 5 留下的 `test_page_fetches_only_known_api_paths`、`test_page_files_stay_under_800_lines`：`contacts.js` 约 585 行、`ui.css` 约 455 行）。

- [ ] **Step 5: 全量**

Run: `python -m unittest discover -s tests -t . -q`
Expected: `Ran 1401 tests`，`OK (skipped=1)`。来历：基线 1299；本计划新增 66 条自己的用例（breaker 35、applog 11、wake 8、cli 3、ui 接口与快照 6、页面 3）；`TestBreakerSnapshot` 继承 `_SnapshotTest`，基类的用例会再跑一遍。这个数字是 2026-12-18 把本计划的代码块落到仓库外副本上实跑得到的。

- [ ] **Step 6: 提交**

```bash
git add link/static/contacts.js link/static/ui.css tests/test_ui.py tests/test_ui_page.py
git commit -m "feat(breaker): 页面出「模型故障」芯片、原因两行与本机部门的「刷新」"
```

---

### Task 7: 上线与真机验收

**Files:**
- 不改代码。按 superpowers:finishing-a-development-branch 把 `doorkeeper-breaker` 并入 `main`，再上线、验收。

**背景（执行者必须知道）：**
- 生产有**两份**代码。托盘、router、页面静态文件跑的是**主检出**（`C:\Users\kang\Documents\project\link_anything`，由项目根 `start.cmd` 拉起，常驻进程不会自动重载）；ZCode 的三个钩子跑的是**装好份** `C:/Users/kang/.link_anything/link/cli.py`（`python link/cli.py install` 拷过去的，2026-12-18 核对时还停在 12-14 的版本）。所以两份都要更新，缺一份熔断就不生效。
- 新旧混跑是安全方向：钩子装了新代码而 router 还是旧的 → 闸门读不到熔断记录 → 行为与今天相同。

- [ ] **Step 1: 并入 main**

工作区全量绿之后按 finishing-a-development-branch 的流程合并（`--no-ff`，中文 merge 提交）。

- [ ] **Step 2: 更新钩子用的装好份**

在主检出执行（整目录拷贝 `link/`，并把本机钩子指到装好的那份——幂等）：

```bash
cd /c/Users/kang/Documents/project/link_anything
"C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe" link/cli.py install
ls "C:/Users/kang/.link_anything/link/breaker.py"
```
Expected: 第二条列出 `breaker.py`。**不要把 `~/.zcode/cli/config.json` 的内容回显出来**（里面有 API 密钥）。

- [ ] **Step 3: 重启托盘与 router**

托盘退出只能用户在托盘菜单上点：**请用户退出托盘**。之后：

```bash
cd /c/Users/kang/Documents/project/link_anything
"C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe" -c "from pathlib import Path; from link.store import Store; from link import ops; print(ops.stop_router(Store(Path('C:/Users/kang/.link_anything/data'))))"
powershell -NoProfile -Command "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine='cmd.exe /c start.cmd'; CurrentDirectory='C:\Users\kang\Documents\project\link_anything'} | Select-Object ReturnValue, ProcessId"
```
（单独拉起的 `serve` 在托盘退出后仍活着、跑旧代码，必须先 `stop_router`；从 WMI 拉起才不会随工具命令结束被回收。）

验证：

```bash
tail -5 "C:/Users/kang/.link_anything/data/log/tray.log"
cat "C:/Users/kang/.link_anything/data/router.heartbeat"
```
Expected: tray.log 有新的「已启动…界面服务 http://127.0.0.1:<新端口>」与「启动 router：started」；心跳里的 `pid` 是新进程（与重启前不同）。页面地址每次重启都换端口，**告诉用户从托盘重新打开页面**。

- [ ] **Step 4: 拿今天的真日志回放（自动验收，只读生产日志）**

```bash
cd /c/Users/kang/Documents/project/link_anything
"C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe" - <<'EOF'
import json, tempfile, time
from pathlib import Path
from link import applog, breaker
from link.store import Store

sid = 'sess_e066e770-47e5-4df4-ad6b-4ddd68856d75'          # 2026-12-18 出故障的那个值守会话
src = Path.home() / '.zcode' / 'cli' / 'log' / 'zcode-2026-12-18.jsonl'
# 期望值：日志里这个会话最后一次成功之后连续失败的回合数
expected = 0
for line in src.open(encoding='utf-8', errors='replace'):
    if sid not in line or '"event":"turn.' not in line:
        continue
    event = json.loads(line).get('event')
    if event == 'turn.failed':
        expected += 1
    elif event == 'turn.completed':
        expected = 0
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    logs = root / 'logs'; logs.mkdir()
    # 副本改名为运行当天的文件名：applog._day_files 只按真实的今天／昨天找文件（评审裁定①）
    (logs / (applog.LOG_NAME_FMT % time.strftime('%Y-%m-%d'))).write_bytes(src.read_bytes())
    store = Store(root / 'data')
    store.set_harness_doorkeeper('zcode', sid)
    applog.scan(store, time.time(), log_dir=logs)
    b = breaker.of(store, 'zcode')
    print('日志里最后一场连续失败 %d 轮；熔断 fails=%s；reason=%s' % (expected, b and b['fails'], b and b['reason']))
    assert b and b['fails'] == expected and b['reason'].startswith('server_error（HTTP 500）')
    assert b['next_probe'] - b['failed_at'] == breaker.PROBE_INTERVAL
print('回放通过')
EOF
```
Expected: 末行「回放通过」；`fails` ≥ 35。若那个日志文件已不在（应用只留六七天），跳过本步并在交付说明里写明。

- [ ] **Step 5: 真机——熔断期间拦下且不报失联（先征得用户同意：这一步写生产数据）**

前置：值守的巡检定时任务在跑（2026-12-18 08:50 它被操作者暂停了；暂停期间没有巡检，本步与下一步做不了）。种一笔夹具（`session_id` 照抄登记里现在的值守会话——评审裁定③）：

```bash
cd /c/Users/kang/Documents/project/link_anything
"C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe" -c "
import time
from pathlib import Path
from link.store import Store
s = Store(Path('C:/Users/kang/.link_anything/data'))
sid = s.doorkeeper_of('zcode')['session_id']
t = time.time()
s.update_harness_doorkeeper('zcode', breaker={'session_id': sid, 'since': t, 'fails': 1, 'reason': '验收夹具：模型故障', 'failed_at': t, 'next_probe': t + 600, 'probe_now': False, 'probe_sent': None})
print(sid)
"
```
等 3 分钟以上，然后核对（值守会话近 4 分钟没有进模型、巡检章在前进、页面出芯片）：

```bash
cd /c/Users/kang/Documents/project/link_anything
"C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe" - <<'EOF'
import json, os, time
d = json.load(open('C:/Users/kang/.link_anything/data/doorkeepers/zcode.json', encoding='utf-8'))
print('巡检章距今 %.0f 秒；下次试探距今 %.0f 秒' % (time.time() - d['last_patrol'], d['breaker']['next_probe'] - time.time()))
sid, since, started = d['session_id'], time.time() - 240, 0
for line in open(os.path.expanduser('~/.zcode/cli/log/zcode-%s.jsonl' % time.strftime('%Y-%m-%d')),
                 encoding='utf-8', errors='replace'):
    if sid in line and '"event":"model.request.started"' in line:
        r = json.loads(line)
        if datetime.fromisoformat(r['timestamp']).timestamp() >= since:
            started += 1
print('值守会话近 4 分钟进模型的次数：%d' % started)
EOF
```
Expected: 「巡检章距今」< 90 秒；「进模型的次数」0。页面（请用户看一眼，或我用无头 Chrome 开托盘日志里那个带令牌的地址）：部门标题有「模型故障」芯片，值守行是「模型故障：验收夹具：模型故障」与「已暂停派活 N 分钟，下次试探 …」，带「刷新」。ZCode 里值守会话每分钟一条 `hooks_prompt_block: [link] 值守巡检：值守模型故障，本轮拦下（…）` 横幅。

- [ ] **Step 6: 真机——到点的空巡检放行并自动解除**

把下次试探拨到过去：

```bash
cd /c/Users/kang/Documents/project/link_anything
"C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe" -c "
import time
from pathlib import Path
from link.store import Store
s = Store(Path('C:/Users/kang/.link_anything/data'))
b = s.doorkeeper_of('zcode')['breaker']
b['next_probe'] = time.time() - 1
s.update_harness_doorkeeper('zcode', breaker=b)
"
```
前置：值守的模型此刻是好的（空巡检要能回出 OK）。等 2–3 分钟，核对：登记里的 `breaker` 变回 None、应用日志里这个会话在刚才那一分钟有一条 `turn.completed`、页面芯片消失。

```bash
cd /c/Users/kang/Documents/project/link_anything
"C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe" - <<'EOF'
import json, os, time
from pathlib import Path
from link.store import Store
s = Store(Path('C:/Users/kang/.link_anything/data'))
print('breaker 现在是：', s.doorkeeper_of('zcode').get('breaker'))
sid = s.doorkeeper_of('zcode')['session_id']
done = 0
for line in open(os.path.expanduser('~/.zcode/cli/log/zcode-%s.jsonl' % time.strftime('%Y-%m-%d')),
                 encoding='utf-8', errors='replace'):
    if sid in line and '"event":"turn.completed"' in line:
        r = json.loads(line)
        if datetime.fromisoformat(r['timestamp']).timestamp() >= time.time() - 300:
            done += 1
print('近 5 分钟成功的回合：%d' % done)
EOF
```
Expected: `breaker 现在是： None`；「成功的回合」≥ 1。这同时验证了 router 真的在扫真实日志、`note_success` 在真机上生效。

- [ ] **Step 7: 真机——「刷新」**

再种一次 Step 5 的夹具（`next_probe` 在将来），请用户在页面上点一次「刷新」（按钮只能点，自动化测试已覆盖同一条链路）。核对：底部提示「已安排：下一轮巡检（1 分钟内）放一条试探」；登记里 `probe_now` 为 True；一分钟内 `probe_sent` 有值；模型好的话 `breaker` 随后变回 None。结束时登记里的 `breaker` 必须是 None（不是就手工清掉：`update_harness_doorkeeper('zcode', breaker=None)`）。

- [ ] **Step 8: 收尾**

- 更新记忆 `link-anything-doorkeeper-breaker`：实现与验收结果、未做成的事。
- 向用户报告：真机验收 4–7 的结果；提醒恢复值守的巡检定时任务（若仍暂停）；已排队的行不归本功能管，手动清理步骤在设计文档 §8。

---

## 对照设计（自查记录）

| 设计章节 | 落在哪个任务 |
|---|---|
| §5.1 熔断记录与校验 | Task 1（`valid`／`of`／`malformed`，`TestValid`、`TestRead`） |
| §5.2 谁开谁关（扫描） | Task 2（`_watch_doorkeeper`，`TestDoorkeeperScan` 11 条含远端／agent／cancelled／证据隔批） |
| §5.3 闸门裁决表逐行 | Task 3（`TestGateBreaker` 8 条；`TestAdmit` 9 条）＋钩子层 2 条 |
| §5.4 试探与在途 | Task 1（`TestAdmit` 在途／不回报／`probe_now`）＋ Task 3 |
| §5.5 页面与接口 | Task 5（快照 4 条、路由 1 条、三处清单、六处既有期望值）＋ Task 6（静态 1 条、浏览器 3 条） |
| §5.6 status | Task 4 |
| §5.7 常量 | Task 1 |
| §5.8 上线 | Task 3（`LINK_MODULES`）＋ Task 7（install、重启、新旧混跑） |
| §6 验收 1（自动化） | Task 1–6；验收 2（真日志回放）＝ Task 7 Step 4；验收 3（全量）＝ Task 6 Step 5 |
| §6 验收 4–6（真机） | Task 7 Step 5–7 |
| §7 裁定 9 的三条评审问 | ① Task 7 Step 4；② Task 1 `admit` 的在途分支＋Task 3；③ Task 7 Step 5 |
| §8 清行不做 | 无任务（设计已裁定） |

## 实现期修订（2026-12-18，终审修复波）

- Task 5 的 `_doorkeeper_probe` 代码块没有 `valid_key(harness)` 那一道：终审在类型检查之后、判远端
  机器之前补上（不过回 404 '没有这个值守'，docstring 写明缘由）——harness 是外部请求字符串，按仓库
  纪律拼 doorkeepers 路径前先验；`test_doorkeeper_probe_route` 补 '../../x' 用例与 doorkeepers 目录
  文件名前后一致的断言。
- 旧文案失真不止计划点到的 ui.py 第 2、6 行：模块 docstring 正文两处「十五条」、`_Handler` 类
  docstring 一处、`POST_ROUTES` 注释的「最后两条是连线那期的连线与拆线」一并改成十六条、末条为值守
  熔断的「刷新」；test_ui.py 里一处同款行内注释顺手改了。
- Task 4 的 `test_status_reports_the_breaker_per_department` 计划与实现用的都是 `t0 - 1250.0`
  （时间余量约 10 秒，慢机器偶发假红），终审改为 `t0 - 1230.0`（余量放宽到 30 秒），断言文字不变。
