"""anomaly.py 的测试：部门账（doorkeepers/<部门 ID>.json 里的 failed 映射）写入一笔、
读的时候决定它还活不活着——过期、agent 又动了、请求没了，账就不再显示。"""
import tempfile
import unittest
from pathlib import Path

from link import anomaly
from link.ported import write_json
from link.store import Store


class TestRecordAndDetect(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)      # 仓库惯例：临时目录自己清（Windows 上留到 GC 会刷 ResourceWarning）
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sess_a', machine='local')
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')

    def _pending_request(self, rid):
        """直接落请求文件，而不是走 store.write_request：后者会自己 new_id() 换掉编号，
        而这里要的正是能按名字查到的固定编号。"""
        write_json(self.store.requests_dir / 'pending' / (rid + '.json'),
                   {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
                    'name': 'n', 'id': rid, 'ts': 1.0})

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
        self._pending_request('r1')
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

    def test_non_finite_ts_entries_are_not_reported(self):
        # 手改坏的账里 ts 是 NaN／Infinity（写进去是这些字面量，读回来就是 float）。它看着像数字，
        # 却对任何 TTL 比较都不成立（`nan > TTL` 为假）——这样的条目永不过期，还会带着 NaN 一路
        # 走到页面的 allow_nan=False 序列化上。它不是可用时刻，整条按不成形丢掉
        self._pending_request('r1')     # 请求在，所以"没报"只可能是 ts 这一条判出来的
        write_json(self.store.doorkeepers_dir / 'zcode.json',
                   {'session_id': 'sess_dk', 'failed': {
                       'A': {'kind': 'agent', 'source': 'applog', 'reason': 'x', 'ts': float('nan')},
                       'r1': {'kind': 'request', 'source': 'applog', 'reason': 'y',
                              'ts': float('inf')}}})
        self.assertEqual(anomaly.detect(self.store, 1001.0), {'agent': {}, 'request': {}})

    def test_non_numeric_ts_writes_nothing(self):
        # 写侧也要挡一道：NaN 不是时刻，落盘会变成裸 NaN 字面量（write_json 默认 allow_nan=True）
        # 并随同步跑到对面的机器上；只靠读侧过滤不够——那笔账已经写成"脏数据"了。
        anomaly.record(self.store, 'zcode', 'A', 'agent', 'applog', 'x', float('nan'))
        self.assertNotIn('failed', self.store.doorkeeper_of('zcode'))

    def test_huge_ts_drops_only_that_entry(self):
        # 手改出来的 400 位整数 ts 看着是数字，却会让 `ts - ets` 抛 OverflowError，把整本账那一轮
        # 全隐藏（读侧兜底接得住，但一个坏条目不该连累别的）。量级上限把它缩成"只隐掉那一条"。
        write_json(self.store.doorkeepers_dir / 'zcode.json',
                   {'session_id': 'sess_dk', 'failed': {
                       'A': {'kind': 'agent', 'source': 'applog', 'reason': 'x', 'ts': 10 ** 400},
                       'B': {'kind': 'agent', 'source': 'applog', 'reason': 'y', 'ts': 1000.0}}})
        got = anomaly.detect(self.store, 1001.0)
        self.assertNotIn('A', got['agent'])
        self.assertEqual(got['agent']['B']['text'], 'y')

    def test_missing_doorkeeper_record_writes_nothing(self):
        anomaly.record(self.store, 'nosuch', 'A', 'agent', 'applog', 'x', 1000.0)
        self.assertFalse((self.store.doorkeepers_dir / 'nosuch.json').exists())
