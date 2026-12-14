"""applog.py 的测试：增量 tail 日志只吃完整的行，失败原因归一成一句给人看的话。"""
import tempfile
import unittest
from pathlib import Path

from link import applog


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
