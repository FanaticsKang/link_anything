"""ui 测试：快照导出（只读）、http 服务与防线、页面静态约束。"""
import contextlib
import io
import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from link import ui, wake
from link.ported import now, write_json
from link.store import Store


def msg(mid, sender, body, ts, **extra):
    m = {'id': mid, 'from': sender, 'body': body, 'ts': ts}
    m.update(extra)
    return m


class _SnapshotTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sid-A', 'local', '验收提问方')
        self.store.register('C', 'sid-C', 'local', '验收回答方')
        self.store.add_edge('A', 'C')                  # 双向：A ⇄ C

    def _tree(self):
        root = Path(self._tmp.name)
        return {str(p.relative_to(root)): p.read_bytes()
                for p in sorted(root.rglob('*')) if p.is_file()}

    def test_contacts_grouped_by_harness_with_doorkeeper(self):
        t0 = now()
        self.store.set_doorkeeper('sess_dk')
        self.store.update_doorkeeper(last_patrol=t0 - 3)
        snap = ui.snapshot(self.store, ts=t0)
        self.assertEqual(snap['now'], t0)
        self.assertEqual(snap['router_alive'], False)
        self.store.write_heartbeat()
        self.assertTrue(ui.snapshot(self.store, ts=t0)['router_alive'])
        self.assertEqual([h['name'] for h in snap['harnesses']], ['zcode'])
        dk = snap['harnesses'][0]['doorkeeper']
        self.assertEqual((dk['registered'], dk['last_patrol'], dk['stale']),
                         (True, t0 - 3, False))
        agents = snap['harnesses'][0]['agents']
        self.assertEqual([a['name'] for a in agents], ['A', 'C'])
        a = agents[0]
        self.assertEqual((a['harness'], a['desc'], a['session_id']), ('zcode', '验收提问方', 'sid-A'))
        self.assertEqual((a['channel'], a['pending'], a['stuck'], a['groups']),
                         ('both', 0, False, ['A,C']))
        self.assertEqual(a['enrolled_at'], self.store.agent('A')['enrolled_at'])

    def test_agent_flags_pending_and_stuck(self):
        self.store.deliver('A', msg('m1', 'C', '在吗', 1))
        self.store.set_wake_state('A', {'claims': wake.MAX_ATTEMPTS, 'claimed_at': 1.0})
        a, c = ui.snapshot(self.store, ts=1000.0)['harnesses'][0]['agents']
        self.assertEqual((a['pending'], a['stuck']), (1, True))
        self.assertEqual((c['pending'], c['stuck']), (0, False))

    def test_doorkeeper_absent_stale_and_never_patrolled(self):
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(snap['harnesses'][0]['doorkeeper'],
                         {'registered': False, 'last_patrol': None, 'stale': False})
        self.store.set_doorkeeper('sess_dk')
        self.store.update_doorkeeper(ts=1000.0)          # 登记后从没巡检过
        dk = ui.snapshot(self.store, ts=1000.0 + wake.PATROL_STALE_SECONDS + 1)['harnesses'][0]['doorkeeper']
        self.assertEqual((dk['registered'], dk['last_patrol'], dk['stale']), (True, None, True))
        self.store.update_doorkeeper(last_patrol=2000.0)  # 巡检过：从那次算起
        fresh = ui.snapshot(self.store, ts=2000.0 + wake.PATROL_STALE_SECONDS)
        self.assertEqual(fresh['harnesses'][0]['doorkeeper']['stale'], False)

    def test_group_is_the_connected_set_with_wires(self):
        self.store.register('B', 'sid-B', 'local', '')
        (self.store.edges_dir / 'C__A.json').unlink()    # 拆掉 C → A，只剩 A → C
        self.store.add_edge('A', 'B', one_way=True)
        self.assertEqual(len(ui.snapshot(self.store, ts=1000.0)['groups']), 1)   # A、B、C 连在一起
        g = ui.snapshot(self.store, ts=1000.0)['groups'][0]
        self.assertEqual((g['id'], g['members']), ('A,B,C', ['A', 'B', 'C']))
        self.assertEqual(g['wires'], [{'from': 'A', 'to': 'B'}, {'from': 'A', 'to': 'C'}])

    def test_unwired_agent_is_in_no_group_and_dangling_wires_ignored(self):
        self.store.register('L', 'sid-L', 'local', '')   # 没接线
        write_json(self.store.edges_dir / 'L__Ghost.json', {'from': 'L', 'to': 'Ghost'})  # 对端不在注册表
        write_json(self.store.edges_dir / 'L__L.json', {'from': 'L', 'to': 'L'})          # 自己接自己
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([g['id'] for g in snap['groups']], ['A,C'])
        lone = snap['harnesses'][0]['agents'][2]
        # 通道方向和 link me 看到的一致：同 store.channel。这个夹具里手写的悬空边、自环会让它不是 none，
        # 所以不断言具体值，只断言"同 store.channel"
        self.assertEqual((lone['name'], lone['channel'], lone['groups']),
                         ('L', self.store.channel('L'), []))

    def test_messages_merged_from_both_sides_deduped_and_sorted(self):
        self.store.deliver('C', msg('m1', 'A', '现在几点？', 100.0))
        self.store.poll_inbox('C')                        # C 收走了 → 归档
        self.store.deliver('C', msg('notice-1-C', 'link', '你的通道现在是：双向', 90.0, kind='notice'))
        self.store.deliver('A', msg('m2', 'C', '10 点 02 分', 110.0))   # A 还没收：待收
        g = ui.snapshot(self.store, ts=1000.0)['groups'][0]
        self.assertEqual([(m['id'], m['ts'], m['from'], m['kind']) for m in g['messages']],
                         [('notice-1-C', 90.0, 'link', 'notice'),
                          ('m1', 100.0, 'A', 'msg'),
                          ('m2', 110.0, 'C', 'msg')])
        by_id = {m['id']: m for m in g['messages']}
        self.assertEqual(by_id['m1']['body'], '现在几点？')
        self.assertEqual((by_id['m1']['to'], by_id['m1']['unread']), (['C'], []))
        self.assertEqual((by_id['m2']['to'], by_id['m2']['unread']), (['A'], ['A']))
        self.assertEqual(by_id['notice-1-C']['to'], ['C'])
        self.assertEqual(g['truncated'], False)

    def test_fanout_copies_are_one_message(self):
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('A', 'B', one_way=True)
        m = msg('m9', 'A', '广播', 100.0)
        self.store.deliver('C', m)
        self.store.deliver('B', m)
        self.store.poll_inbox('B')                        # B 收走了，C 还没有
        hits = [m for m in ui.snapshot(self.store, ts=1000.0)['groups'][0]['messages'] if m['id'] == 'm9']
        self.assertEqual([(m['to'], m['unread']) for m in hits], [(['B', 'C'], ['C'])])

    def test_only_latest_200_messages_per_group(self):
        for i in range(ui.MAX_MESSAGES + 50):
            self.store.deliver('C', msg('m%04d' % i, 'A', '第 %d 条' % i, float(i)))
        g = ui.snapshot(self.store, ts=1000.0)['groups'][0]
        self.assertEqual(len(g['messages']), ui.MAX_MESSAGES)
        self.assertEqual((g['truncated'], g['messages'][0]['id'], g['messages'][-1]['id']),
                         (True, 'm0050', 'm0249'))

    def test_snapshot_changes_nothing_on_disk(self):
        self.store.set_doorkeeper('sess_dk')
        self.store.deliver('C', msg('m1', 'A', '待收', 100.0))
        self.store.request_wake('C', 'sid-C')
        before = self._tree()
        ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(self._tree(), before)
        self.assertEqual(len(list(self.store.inbox_dir('C').glob('*.json'))), 1)   # 信还在收件箱

    def test_unreadable_or_temp_files_are_ignored(self):
        self.store.deliver('C', msg('m1', 'A', '正文', 100.0))
        inbox = self.store.inbox_dir('C')
        (inbox / 'm1.json.abc12345.tmp').write_text('写了一半', encoding='utf-8')
        (inbox / 'm2.json').write_text('{', encoding='utf-8')
        (inbox / 'm3.json').write_text('"不是字典"', encoding='utf-8')
        g = ui.snapshot(self.store, ts=1000.0)['groups'][0]
        self.assertEqual([m['id'] for m in g['messages']], ['m1'])

    def test_snapshot_normalizes_message_fields(self):
        # 手写或损坏的消息文件：字段类型不对也要给出合法的 JSON——文字转成字符串，时间不是有限数字按 0
        inbox = self.store.inbox_dir('C')
        write_json(inbox / 'm1.json', {'id': 'm1', 'from': 123, 'body': 456, 'ts': 7})
        write_json(inbox / 'm2.json', {'id': 'm2', 'from': None, 'body': None, 'ts': float('nan')})
        write_json(inbox / 'm3.json', {'id': 'm3', 'from': 'C', 'body': 'x', 'ts': float('inf'), 'kind': 9})
        msgs = ui.snapshot(self.store, ts=1000.0)['groups'][0]['messages']
        self.assertEqual([(m['id'], m['from'], m['body'], m['kind'], m['ts']) for m in msgs],
                         [('m2', '', '', 'msg', 0.0), ('m3', 'C', 'x', '9', 0.0),
                          ('m1', '123', '456', 'msg', 7.0)])
        json.dumps(msgs, allow_nan=False)               # 整份快照是合法 JSON

    def test_bad_records_are_reported_not_fatal(self):
        (self.store.agents_dir / 'C.json').write_text('根本不是 JSON', encoding='utf-8')
        write_json(self.store.agents_dir / 'D.json', {'name': '../evil', 'session_id': 'sid-D'})
        write_json(self.store.agents_dir / 'E.json', {'name': 'E'})
        write_json(self.store.agents_dir / 'F.json', {'name': 'A', 'session_id': 'sid-A'})
        write_json(Path(self._tmp.name) / 'doorkeeper.json',
                   {'session_id': 'sess_dk', 'last_patrol': 'abc'})
        (self.store.wake_state_dir / 'A.json').write_text('重试状态坏了', encoding='utf-8')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([a['name'] for a in snap['harnesses'][0]['agents']], ['A', 'E'])
        self.assertEqual(snap['groups'], [])               # C 的记录坏了：A、C 不再成群
        e = snap['harnesses'][0]['agents'][1]
        self.assertEqual((e['session_id'], e['last_seen'], e['desc'], e['channel']), (None, None, '', 'none'))
        self.assertEqual(snap['harnesses'][0]['doorkeeper'],
                         {'registered': False, 'last_patrol': None, 'stale': False})
        self.assertEqual(sorted(snap['errors']),
                         ['agents/C.json', 'agents/D.json', 'agents/F.json', 'doorkeeper.json', 'wakestate'])
        self.assertEqual(snap['harnesses'][0]['agents'][0]['stuck'], False)

    def test_corrupt_heartbeat_reports_router_down(self):
        (Path(self._tmp.name) / 'router.heartbeat').write_text('坏', encoding='utf-8')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual((snap['router_alive'], snap['errors']), (False, ['router.heartbeat']))

    def test_wrong_shaped_wake_state_and_heartbeat_are_reported_not_fatal(self):
        # 读得出但形状不对、或名字含文件名非法字符：同样只报错，不往外抛
        write_json(self.store.wake_state_dir / 'A.json', {'claims': '3'})
        write_json(Path(self._tmp.name) / 'router.heartbeat', [1])
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual((snap['router_alive'], sorted(snap['errors'])),
                         (False, ['router.heartbeat', 'wakestate']))
        (self.store.wake_state_dir / 'A.json').unlink()
        write_json(self.store.agents_dir / 'G.json', {'name': 'a<b', 'session_id': 'sid-G'})
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(sorted(snap['errors']),
                         ['agents/G.json', 'router.heartbeat', 'wakestate'])
        self.assertEqual([a['name'] for a in snap['harnesses'][0]['agents']], ['A', 'C'])

    def test_harness_field_wins_and_groups_cross_harnesses(self):
        rec = self.store.agent('C')
        rec['harness'] = 'chatgpt'
        write_json(self.store.agents_dir / 'C.json', rec)
        self.store.set_doorkeeper('sess_dk')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(h['name'], [a['name'] for a in h['agents']]) for h in snap['harnesses']],
                         [('chatgpt', ['C']), ('zcode', ['A'])])
        self.assertEqual([h['doorkeeper']['registered'] for h in snap['harnesses']], [False, True])
        self.assertEqual(snap['groups'][0]['members'], ['A', 'C'])


class _ServerTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sid-A', 'local', '')
        self.server = ui.make_server(self._tmp.name, token='tok123', port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = 'http://127.0.0.1:%d' % self.server.server_address[1]
        self.port = self.server.server_address[1]

    def _get(self, path, headers=None, method='GET'):
        req = urllib.request.Request(self.base + path, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_page_served_locally_only_with_headers(self):
        self.assertEqual(self.server.socket.getsockname()[0], '127.0.0.1')
        self.assertEqual(self.server.url, self.base + '/#token=tok123')
        status, headers, body = self._get('/')
        self.assertEqual(status, 200)
        self.assertEqual(body, ui.INDEX.read_bytes())
        self.assertTrue(headers['Content-Type'].startswith('text/html'))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertIn("default-src 'none'", headers['Content-Security-Policy'])
        self.assertNotIn('Access-Control-Allow-Origin', headers)

    def test_state_requires_token(self):
        self.assertEqual(self._get('/api/state')[0], 403)
        self.assertEqual(self._get('/api/state', {'Authorization': 'Bearer wrong'})[0], 403)
        with mock.patch('link.ui.now', return_value=1000.0):
            status, headers, body = self._get('/api/state', {'Authorization': 'Bearer tok123'})
            expected = ui.snapshot(self.server.store)
        self.assertEqual((status, json.loads(body.decode('utf-8'))), (200, expected))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertTrue(headers['Content-Type'].startswith('application/json'))
        self.assertEqual(self._get('/api/state', {'Authorization': 'Bearer tok123',
                                                  'Host': 'localhost:%d' % self.port})[0], 200)

    def test_state_500_logs_one_line_and_hides_exception(self):
        # 快照出错：页面只看到固定文案；终端上要留下原因，连续相同的消息只打一次
        auth = {'Authorization': 'Bearer tok123'}
        err = io.StringIO()
        with mock.patch('link.ui.snapshot', side_effect=RuntimeError('数据目录读不了')), \
                contextlib.redirect_stderr(err):
            status, _h, body = self._get('/api/state', auth)
            self._get('/api/state', auth)
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(body.decode('utf-8')), {'error': '读取数据失败，稍后重试'})
        self.assertNotIn('数据目录读不了', body.decode('utf-8'))
        self.assertEqual(err.getvalue().count('\n'), 1)        # 两轮只打一行
        self.assertIn('RuntimeError', err.getvalue())
        self.assertIn('数据目录读不了', err.getvalue())

    def test_state_non_finite_number_is_a_500_not_invalid_json(self):
        # 快照里混进 NaN/Infinity 时不能回"200 + 非法 JSON"（浏览器整份解析失败），要走 500
        auth = {'Authorization': 'Bearer tok123'}
        with mock.patch('link.ui.snapshot', return_value={'x': float('nan')}), \
                contextlib.redirect_stderr(io.StringIO()):
            status, _h, body = self._get('/api/state', auth)
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(body.decode('utf-8')), {'error': '读取数据失败，稍后重试'})

    def test_malformed_auth_and_host_headers_rejected(self):
        auth = 'Bearer tok123'
        for bad in ({'Authorization': 'tok123'}, {'Authorization': 'bearer tok123'},   # 不带 Bearer；小写不容错
                    {'Authorization': ''}, {'Authorization': auth, 'Host': 'evil.example'},
                    {'Authorization': auth, 'Host': 'evil.example:%d' % self.port}):
            self.assertEqual(self._get('/api/state', bad)[0], 403, msg=repr(bad))
        self.assertEqual(self._get('/', {'Host': 'evil.example'})[0], 403)   # Host 不对时连页面也不给

    def test_only_two_get_paths_exist(self):
        auth = {'Authorization': 'Bearer tok123'}
        self.assertEqual(self._get('/api/state', auth, method='POST')[0], 405)
        self.assertEqual(self._get('/', auth, method='PUT')[0], 405)
        for path in ('/index.html', '/static/index.html', '/data/agents/A.json',
                     '/api/', '/api/state/x', '//'):
            self.assertEqual(self._get(path, auth)[0], 404, msg=path)

    def test_no_access_log_noise(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self._get('/api/state', {'Authorization': 'Bearer tok123'})
            self._get('/nope')
        self.assertEqual(err.getvalue(), '')        # 每 2 秒一条访问日志会刷屏

    def test_handle_error_quiet_on_disconnect_one_line_otherwise(self):
        # 操作者关掉标签页时客户端会中途断开：终端不能冒出整段 traceback
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                raise ConnectionResetError
            except ConnectionResetError:
                self.server.handle_error(None, None)
        self.assertEqual(err.getvalue(), '')
        with contextlib.redirect_stderr(err):
            try:
                raise RuntimeError('处理出错了')
            except RuntimeError:
                self.server.handle_error(None, None)
        self.assertEqual(err.getvalue().count('\n'), 1)        # 只打一行
        self.assertIn('RuntimeError', err.getvalue())
        self.assertNotIn('Traceback', err.getvalue())

    def test_explicit_port_in_use_fails_loudly(self):
        with self.assertRaises(OSError):
            ui.make_server(self._tmp.name, port=self.port)        # self.server 正占着它
        with mock.patch('link.ui.webbrowser.open') as opened, \
                contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(ui.run(self._tmp.name, port=self.port), 1)
        opened.assert_not_called()
        self.assertEqual(out.getvalue(), '')
        self.assertIn('占用', err.getvalue())

    def test_run_prints_url_opens_browser_and_stops_cleanly(self):
        out = io.StringIO()
        with mock.patch('link.ui.webbrowser.open') as opened, \
                mock.patch.object(ui.UiServer, 'serve_forever', side_effect=KeyboardInterrupt), \
                contextlib.redirect_stdout(out):
            self.assertEqual(ui.run(self._tmp.name), 0)
        line = out.getvalue()
        self.assertTrue(re.fullmatch(r'link 界面：http://127\.0\.0\.1:\d+/#token=[A-Za-z0-9_-]{43}（Ctrl\+C 停止）\n',
                                     line), repr(line))
        opened.assert_called_once_with(line[len('link 界面：'):-len('（Ctrl+C 停止）\n')])

    def test_token_is_random_and_not_on_disk(self):
        a = ui.make_server(self._tmp.name, port=0)
        b = ui.make_server(self._tmp.name, port=0)
        for s in (a, b):
            s.server_close()
        self.assertNotEqual(a.token, b.token)
        self.assertTrue(re.fullmatch(r'[A-Za-z0-9_-]{43}', a.token))
        hits = [p for p in Path(self._tmp.name).rglob('*')
                if p.is_file() and b'tok123' in p.read_bytes()]
        self.assertEqual(hits, [])                 # 令牌不写进任何文件


class TestPage(unittest.TestCase):

    def setUp(self):
        self.html = ui.INDEX.read_text(encoding='utf-8')

    def test_page_uses_no_external_resources(self):
        self.assertEqual(re.findall(r'\b(?:src|href)\s*=\s*["\'](?:https?:)?//', self.html), [])
        for needle in ('@import', 'url(http', 'cdn.'):
            self.assertNotIn(needle, self.html.lower())

    def test_page_never_renders_data_as_html(self):
        for needle in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval('):
            self.assertNotIn(needle, self.html)

    def test_page_polls_only_the_state_api_with_token(self):
        self.assertEqual(self.html.count('fetch('), 1)
        self.assertIn('/api/state', self.html)
        self.assertIn('POLL_MS = 2000', self.html)        # 2 秒一轮；验收"5 秒内出现"靠它
        for needle in ('sessionStorage', 'Authorization', 'document.hidden', 'token='):
            self.assertIn(needle, self.html)


if __name__ == '__main__':
    unittest.main()
