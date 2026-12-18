"""applog.py 的测试：增量 tail 日志只吃完整的行，失败原因归一成一句给人看的话，
日志里的 sessionId 对回我们自己的 agent 或创建请求，扫一轮就能把失败记进账。"""
import contextlib
import json
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from link import applog, breaker
from link.ported import read_json, write_json
from link.store import Store


@contextlib.contextmanager
def _stat_of_fails(path):
    """只让 `path` 自己的 stat 抛 OSError，别的文件照旧：模拟"文件在，但这一轮读不到尺寸"
    （被锁住、权限不够、句柄被占）。用来钉住"stat 失败不能把好游标归零"。"""
    real = Path.stat

    def fake(self, *a, **kw):
        if self == path:
            raise OSError('stat 失败')
        return real(self, *a, **kw)

    with mock.patch.object(Path, 'stat', fake):
        yield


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
        # 文件不在 / 刚被删：没有记录，游标也**给不出可信值**（None，不是 0）——调用方必须留着
        # 自己原来那份，别把一个凭空来的 0 落盘（见 test_stat_failure_on_first_sight_…）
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

    def test_quota_without_provider_wording_keeps_the_status_code(self):
        # 日志里只有码、没有提供方原话时，也得是句读得通的话（表格里"没有原文"那一行）
        self.assertEqual(applog.reason_text(self._rec(reason='rate_limited', statusCode=429)),
                         '套餐／额度用尽（HTTP 429）')

    def test_quota_without_any_code_is_just_the_category(self):
        # 连码都没有的 rate_limited：只报分类词。给一条没写状态码的日志硬造「（HTTP 429）」，
        # 是把日志里没有的事实当事实——排查的人会照着这个码去找，找不到。
        self.assertEqual(applog.reason_text(self._rec(reason='rate_limited')), '套餐／额度用尽')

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


class TestScan(unittest.TestCase):
    """扫一轮应用日志：认出是我们自己人的失败才记进账，同一场故障的重试只算一笔。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)      # 仓库惯例：临时目录自己清（Windows 上留到 GC 会刷 ResourceWarning）
        self.root = Path(self._tmp.name)
        self.store = Store(self.root)
        self.store.register('A', 'sess_a', machine='local')
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.logs = self.root / 'zlogs'; self.logs.mkdir()
        # 文件名按真实时钟取：scan 也按真实今天找文件，传进去的 ts 只是假时刻（2000.0 那种）
        self.today = applog.LOG_NAME_FMT % time.strftime('%Y-%m-%d')

    def _line(self, sid, event='model.request.failed', **ctx):
        return json.dumps({'timestamp': '2026-12-14T06:39:16.743Z', 'level': 'warn',
                           'event': event, 'sessionId': sid,
                           'context': dict({'reason': 'rate_limited', 'statusCode': 429,
                                            'statusMessage': '额度用尽'}, **ctx)}) + '\n'

    def _dayfile(self, days_ago):
        """days_ago 天前那份日志的文件名（0 是今天、1 是昨天）：scan 也按真实日期找文件。"""
        return applog.LOG_NAME_FMT % (date.today() - timedelta(days=days_ago)).isoformat()

    def test_failure_for_a_known_agent_lands_in_the_ledger(self):
        (self.logs / self.today).write_text(self._line('sess_a'), encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)
        self.assertIn('A', self.store.doorkeeper_of('zcode')['failed'])

    def test_network_failure_lands_in_the_ledger(self):
        # spec §5.1 把 model.network.failed 与 model.request.failed 并列当原因来源（同一套
        # reason／statusCode／statusMessage 映射）：它单独出现时也得记进账，不能只认后者
        (self.logs / self.today).write_text(self._line('sess_a', event='model.network.failed'),
                                            encoding='utf-8')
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

    def test_first_sight_of_yesterday_does_not_re_dig(self):
        # 昨天那份首次见到从末尾读：升级安装不该把前一天的旧失败一股脑翻出来当新账
        (self.logs / self._dayfile(1)).write_text(self._line('sess_a'), encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 0)

    def test_yesterday_offsets_are_resumed(self):
        # 昨天那份已经在 offsets 里（上一轮读过一段、还留着没读的）：接着读，照样记进账
        (self.logs / self._dayfile(1)).write_text(self._line('sess_a'), encoding='utf-8')
        write_json(self.root / applog.OFFSETS_NAME, {self._dayfile(1): 0})
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)
        self.assertIn('A', self.store.doorkeeper_of('zcode')['failed'])

    def test_record_keeps_the_timestamp_from_the_log_line(self):
        # 账里的时刻用日志自己那句 timestamp（2026-12-14T06:39:16.743Z），不是传进来的假 ts：
        # 页面上"从什么时候开始跑不动"要按真时刻显示
        (self.logs / self.today).write_text(self._line('sess_a'), encoding='utf-8')
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        ts = self.store.doorkeeper_of('zcode')['failed']['A']['ts']
        self.assertGreater(ts, 1_700_000_000.0)

    def test_bad_timestamp_falls_back_to_the_passed_ts(self):
        line = json.dumps({'timestamp': '不是时刻', 'level': 'warn',
                           'event': 'model.request.failed', 'sessionId': 'sess_a',
                           'context': {'reason': 'rate_limited'}}) + '\n'
        (self.logs / self.today).write_text(line, encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)
        self.assertEqual(self.store.doorkeeper_of('zcode')['failed']['A']['ts'], 2000.0)

    def test_timestamp_the_platform_cannot_convert_falls_back(self):
        # 早于 1970 的 naive ISO 值在 Windows 上 datetime.timestamp() 抛 OSError（不是 ValueError）：
        # 只兜 ValueError 时，这样一行日志会让这一条记不上（账里丢一笔），解不出时刻就该退回 fallback
        try:
            datetime.fromisoformat('1960-01-01T00:00:00').timestamp()
        except (OSError, OverflowError):
            pass                        # 这个平台（Windows）会抛：正是本用例要覆盖的路径
        else:
            self.skipTest('这个平台能转换早于 1970 的 naive 时刻，走不到 OSError 那条路')
        line = json.dumps({'timestamp': '1960-01-01T00:00:00', 'level': 'warn',
                           'event': 'model.request.failed', 'sessionId': 'sess_a',
                           'context': {'reason': 'rate_limited'}}) + '\n'
        (self.logs / self.today).write_text(line, encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)
        self.assertEqual(self.store.doorkeeper_of('zcode')['failed']['A']['ts'], 2000.0)

    def test_reason_of_a_record_is_the_page_text(self):
        # 账里那句原因就是 reason_text 归一出来的那句话（分类词＋提供方原话），页面照它显示
        (self.logs / self.today).write_text(self._line('sess_a'), encoding='utf-8')
        applog.scan(self.store, 2000.0, log_dir=self.logs)
        self.assertEqual(self.store.doorkeeper_of('zcode')['failed']['A']['reason'],
                         '套餐／额度用尽：额度用尽')

    def test_a_new_reason_is_counted_again(self):
        # 换了个原因（比如从限流变成鉴权失败）是新情况：重试去重只压同原因那一种
        (self.logs / self.today).write_text(self._line('sess_a'), encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)
        with open(self.logs / self.today, 'a', encoding='utf-8') as f:
            f.write(self._line('sess_a', reason='auth', statusCode=401,
                               statusMessage='unauthorized'))
        self.assertEqual(applog.scan(self.store, 2001.0, log_dir=self.logs), 1)

    def test_target_that_vanished_is_skipped(self):
        # 日志里有它，但我们这儿的记录已经没了（agent 被注销）：编不出部门，整条跳过
        (self.store.agents_dir / 'A.json').unlink()
        (self.logs / self.today).write_text(self._line('sess_a'), encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 0)

    def test_cancelled_record_is_not_an_anomaly(self):
        (self.logs / self.today).write_text(self._line('sess_a', reason='cancelled',
                                                       statusCode=None), encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 0)

    def test_bad_log_lines_do_not_break_the_scan(self):
        # 坏行（非 JSON、坏 UTF-8）跳过继续：一条坏记录不能把整轮观察拖垮（仓库通用纪律）
        (self.logs / self.today).write_bytes(
            b'\xff\xfe not utf8\nnot json\n' + self._line('sess_a').encode('utf-8'))
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)

    def test_missing_log_dir_is_not_an_error(self):
        # 应用还没写过日志（或日志目录还没建）：一笔都不记，也不抛
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.root / 'nope'), 0)

    def test_stat_failure_keeps_the_stored_offset(self):
        # 文件 stat 不了（被锁、句柄被占）时游标必须原样留着：归零会让下一轮从头重读整份
        # （实测 0.8 秒、几百 MB），stat 恢复后还会重报同一场失败。
        (self.logs / self.today).write_text(self._line('sess_a'), encoding='utf-8')
        self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)
        off = read_json(self.root / applog.OFFSETS_NAME)[self.today]
        self.assertGreater(off, 0)
        with _stat_of_fails(self.logs / self.today):
            self.assertEqual(applog.scan(self.store, 2000.1, log_dir=self.logs), 0)
        self.assertEqual(read_json(self.root / applog.OFFSETS_NAME)[self.today], off)
        self.assertEqual(applog.scan(self.store, 2000.2, log_dir=self.logs), 0)   # 接着读，不重报

    def test_stat_failure_on_first_sight_does_not_pin_a_zero_cursor(self):
        # 昨天那份首次见到、偏偏这一刻 stat 不了：不能落一个 0 进游标——那等于废掉"首见从末尾读"
        # 的规矩，stat 一恢复就把 24 小时前的旧失败重新记成活异常。游标文件里根本不该有它这一条。
        (self.logs / self._dayfile(1)).write_text(self._line('sess_a'), encoding='utf-8')
        with _stat_of_fails(self.logs / self._dayfile(1)):
            self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 0)
        self.assertNotIn(self._dayfile(1), read_json(self.root / applog.OFFSETS_NAME))
        self.assertEqual(applog.scan(self.store, 2000.1, log_dir=self.logs), 0)   # 恢复后仍是首见从末尾读

    def test_one_raising_record_does_not_wedge_the_cursor(self):
        # 一条记录在记账那一步抛错（账写不进去、竞态……），不能把游标卡住：游标不前进，此后每轮都
        # 重解析同一段（5 秒一轮里 0.8～1.1 秒、几百 MB）而且什么都不记——失败模式必须停在"丢一条"。
        self.store.register('B', 'sess_b', machine='local')
        (self.logs / self.today).write_text(self._line('sess_a') + self._line('sess_b'),
                                            encoding='utf-8')
        real = applog.anomaly.record

        def fake(store, dept, key, kind, source, reason, ts):
            if key == 'A':
                raise RuntimeError('记账时炸了')
            return real(store, dept, key, kind, source, reason, ts)

        with mock.patch.object(applog.anomaly, 'record', fake):
            self.assertEqual(applog.scan(self.store, 2000.0, log_dir=self.logs), 1)   # B 记下，A 丢掉
        failed = self.store.doorkeeper_of('zcode')['failed']
        self.assertIn('B', failed)
        self.assertNotIn('A', failed)
        self.assertEqual(applog.scan(self.store, 2000.1, log_dir=self.logs), 0)       # 游标前进过了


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
