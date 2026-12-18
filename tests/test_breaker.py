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


class TestRollout(unittest.TestCase):

    def test_breaker_is_in_the_remote_self_check_list(self):
        # 对面机器装完代码后的自检逐个 import sync.LINK_MODULES；wake 顶层 import 了 breaker，清单里必须有它
        from link import sync
        self.assertIn('breaker', sync.LINK_MODULES)
