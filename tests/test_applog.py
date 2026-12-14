"""applog.py 的测试：增量 tail 日志只吃完整的行，失败原因归一成一句给人看的话，
日志里的 sessionId 对回我们自己的 agent 或创建请求。"""
import tempfile
import unittest
from pathlib import Path

from link import applog
from link.ported import write_json
from link.store import Store


class TestReadNew(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)      # 仓库惯例：别让临时目录留到 GC 才清（Windows 上会刷 ResourceWarning）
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
        self.assertEqual(applog.read_new(self.dir / 'nope.jsonl', 0), ([], 0))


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

    def test_quota_without_provider_wording_keeps_the_status_code(self):
        # 日志里只有码、没有提供方原话时，也得是句读得通的话（表格里"没有原文"那一行）
        self.assertEqual(applog.reason_text(self._rec(reason='rate_limited', statusCode=429)),
                         '套餐／额度用尽（HTTP 429）')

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


class TestTargets(unittest.TestCase):
    """日志里的会话 ID → 我们自己的 actor：注册过的 agent，或建它的请求（新会话已开场白、未注册）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)      # 仓库惯例：临时目录自己清（Windows 上留到 GC 会刷 ResourceWarning）
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sess_a', machine='local')

    def _marker(self, sid, **extra):
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / (sid + '.json'), dict({'ts': 1000.0}, **extra))
        return d / (sid + '.json')

    def _pending_request(self, rid):
        """直接落请求文件，而不是走 store.write_request：后者会自己 new_id() 换掉编号，
        而这里要的正是能按名字查到的固定编号（标记里记的就是它）。"""
        write_json(self.store.requests_dir / 'pending' / (rid + '.json'),
                   {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
                    'name': 'new', 'id': rid, 'ts': 1.0})
        return rid

    def test_agent_session_maps_to_agent(self):
        self.assertEqual(applog.targets(self.store, 'local')['sess_a'], ('agent', 'A'))

    def test_other_machine_agents_are_skipped(self):
        self.store.register('B', 'sess_b', machine='OTHER')
        self.assertNotIn('sess_b', applog.targets(self.store, 'local'))

    def test_marker_with_request_maps_unregistered_session_to_request(self):
        self._pending_request('r1')
        self._marker('sess_new', request='r1')
        self.assertEqual(applog.targets(self.store, 'local')['sess_new'], ('request', 'r1'))

    def test_marker_without_request_field_is_not_mapped(self):
        self._marker('sess_old')                       # 升级前写的旧标记
        self.assertNotIn('sess_old', applog.targets(self.store, 'local'))

    def test_marker_request_that_no_longer_exists_is_not_mapped(self):
        self._marker('sess_gone', request='gone')
        self.assertNotIn('sess_gone', applog.targets(self.store, 'local'))

    def test_agent_mapping_wins_over_request_mapping(self):
        self._pending_request('r2')
        self._marker('sess_a', request='r2')           # 注册成功后旧标记还在
        self.assertEqual(applog.targets(self.store, 'local')['sess_a'], ('agent', 'A'))

    def test_bad_marker_does_not_break_the_mapping(self):
        # 手改坏／写一半的标记：读不出就跳过（全局纪律：坏记录不能把整轮观察拖垮）
        self._pending_request('r1')
        self._marker('sess_ok', request='r1')
        (self.store.root / 'preagents' / 'sess_bad.json').write_text('不是 JSON', encoding='utf-8')
        (self.store.root / 'preagents' / 'sess_list.json').write_text('[1, 2]', encoding='utf-8')
        (self.store.root / 'preagents' / 'sess_weird.json').write_text(
            '{"ts": 1.0, "request": 7}', encoding='utf-8')
        got = applog.targets(self.store, 'local')
        self.assertEqual(got['sess_ok'], ('request', 'r1'))
        self.assertEqual(got['sess_a'], ('agent', 'A'))

    def test_bad_agent_record_does_not_break_the_mapping(self):
        # agents/ 里一份坏记录同样不能让 targets 抛出去：一条坏记录不能把整轮观察拖垮。
        # store.list_agents() 是裸推导（read_json 读不出就抛），所以 agent 那一支得自己扫
        # agents/ 目录、逐文件兜住；这里用解不成 UTF-8 的字节与非对象 JSON 各钉一次。
        (self.store.root / 'agents' / 'broken.json').write_bytes(b'\xff\xfe not utf8')
        (self.store.root / 'agents' / 'notdict.json').write_text('[1, 2]', encoding='utf-8')
        got = applog.targets(self.store, 'local')
        self.assertEqual(got['sess_a'], ('agent', 'A'))
