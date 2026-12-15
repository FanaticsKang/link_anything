import inspect
import json
import re
import tempfile
import threading
import time
import unittest
import urllib.request
import zlib
from pathlib import Path
from urllib.parse import urlsplit
from unittest import mock

from link import machines, remote, sync
from link.ported import now, write_json
from link.store import Store

PROJECT = {'title': '对面项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2',
           'source_server_id': 'local'}

# 本机的系统代理不放 127.* 的例外（真机实测的坑，与 remote.PY_FETCH_CODE 同一个）：
# 取 FileServer 一律用禁了代理的 opener，只连 127.0.0.1
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _fetch_via(center_port, url):
    """假隧道那一段：命令行里 URL 的端口是对面的上端口，经反向隧道转回中心的
    FileServer——假传输按 center_port 取同一路径，等于把隧道两头都真跑了一遍
    （路径里的令牌不对，FileServer 会 404）。"""
    return _OPENER.open('http://127.0.0.1:%d%s' % (center_port, urlsplit(url).path),
                        timeout=5).read()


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
        # 尾随换行也在内（Task 7 评审）：正则若把 \Z 写成 $ 会放过它
        for bad in ('../x.json', '/abs.json', 'inbox\\a\\1.json', 'inbox/../a/1.json',
                    'inbox/./a.json', 'inbox/a/./b.json', 'inbox/a/x.txt',
                    'agents/a.json\n', 'outbox/a/1.json', 'machine.json', '', None, 3):
            self.assertFalse(sync.check_path(bad), bad)

    def test_check_path_rejects_windows_reserved_device_names(self):
        # F3：名叫 con／aux／nul 的 agent 会让 inbox/con/ 在 Win32 上建不出目录（OSError），
        # serve_remote 当场崩、没有应答，这台机器的同步从此 offline——路径段里不放行保留名
        for bad in ('inbox/con/1.json', 'agents/aux.json', 'agents/nul.json',
                    'agents/COM1.json', 'spool/con/1.json'):
            self.assertFalse(sync.check_path(bad), bad)
        self.assertTrue(sync.check_path('agents/console.json'), 'console')
        self.assertTrue(sync.check_path('agents/con-1.json'), 'con-1')

    def test_check_purge(self):
        for ok in ('archive/a/', 'outbox/a/', 'wakestate/'):
            self.assertTrue(sync.check_purge(ok), ok)
        for bad in ('archive/', 'agents/', 'archive/a', 'outbox/../x/', 'archive/a/../../',
                    'archive/./', 'outbox/./', None):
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
            'push': [{'path': 'agents/r1.json',
                      'body': '{"name": "r1", "machine": "OFFICE-PC"}'}],
            'del': ['queue/msgs/1-q.json'], 'purge': ['archive/old/']}))
        self.assertTrue(resp['ok'])
        self.assertFalse((self.remote.root / 'archive' / 'old').exists())
        self.assertFalse((self.remote.root / 'queue' / 'msgs' / '1-q.json').exists())
        self.assertEqual(sync.hash_bytes(b'{"name": "r1", "machine": "OFFICE-PC"}'),
                         resp['listing']['agents/r1.json'])
        self.assertTrue((self.remote.root / 'router.heartbeat').is_file())

    def test_pushed_inbox_file_already_archived_is_not_rewritten(self):
        write_json(self.remote.root / 'archive' / 'r1' / '1-r.json', {'id': '1-r'})
        resp = sync.serve_remote(self.remote, self.req(
            {'push': [{'path': 'inbox/r1/1-r.json', 'body': '{"id": "1-r"}'}]}))
        self.assertFalse((self.remote.root / 'inbox' / 'r1' / '1-r.json').exists())
        self.assertNotIn('inbox/r1/1-r.json', resp['listing'])

    def test_one_unwritable_push_does_not_sink_the_round(self):
        # F3：单条落盘的 OSError（Windows 保留名建不出目录之类）接住——那一条退化成
        # 「一个文件不同步」，整轮照常应答，其余条目照写
        real = sync._write_body

        def failing(root, path, body):
            if path == 'agents/r1.json':
                raise OSError('目录建不出')
            return real(root, path, body)

        with mock.patch('link.sync._write_body', side_effect=failing):
            resp = sync.serve_remote(self.remote, self.req({'push': [
                {'path': 'agents/r1.json', 'body': '{"name": "r1"}'},
                {'path': 'edges/main__r1.json', 'body': '{"from": "main"}'}]}))
        self.assertTrue(resp['ok'])
        self.assertFalse((self.remote.root / 'agents' / 'r1.json').exists())
        self.assertTrue((self.remote.root / 'edges' / 'main__r1.json').is_file())

    def test_serve_remote_rejects_whole_round_on_one_bad_path(self):
        resp = sync.serve_remote(self.remote, self.req({'push': [
            {'path': 'agents/r1.json', 'body': '{"name": "r1"}'},
            {'path': '../evil.json', 'body': '{}'}]}))
        self.assertFalse(resp['ok'])
        self.assertFalse((self.remote.root / 'agents' / 'r1.json').exists())

    def test_purge_dot_segment_is_rejected_whole_round(self):
        # 评审钉子：archive/./ 经 pathlib 收敛就是整根 archive/——被拒轮次里 purge
        # 目标与心跳必须原封不动
        write_json(self.remote.root / 'archive' / 'old' / '1.json', {})
        resp = sync.serve_remote(self.remote, self.req({'purge': ['archive/./']}))
        self.assertFalse(resp['ok'])
        self.assertTrue(resp['error'])
        self.assertTrue((self.remote.root / 'archive' / 'old' / '1.json').is_file())
        self.assertFalse((self.remote.root / 'router.heartbeat').exists())

    def test_put_carries_changed_active_files_and_needed_archives(self):
        write_json(self.remote.root / 'hb' / 'r1.json', {'last_seen': 5.0})
        write_json(self.remote.root / 'archive' / 'r1' / '9.json', {'id': '9'})
        resp = sync.serve_remote(self.remote, self.req(
            {'ack': {'hb/r1.json': 'stale'}, 'need': ['archive/r1/9.json']}))
        self.assertEqual([p['path'] for p in resp['put']], ['hb/r1.json', 'archive/r1/9.json'])

    def test_need_cannot_fetch_center_owned_paths(self):
        # 评审钉子：中心归属的镜像文件（agents/）不许经 need 取走
        write_json(self.remote.root / 'agents' / 'r1.json',
                   {'name': 'r1', 'machine': 'OFFICE-PC'})
        resp = sync.serve_remote(self.remote, self.req({'need': ['agents/r1.json']}))
        self.assertNotIn('agents/r1.json', [p['path'] for p in resp['put']])

    def test_undecodable_file_is_skipped_not_raised(self):
        # 评审钉子：解不出 UTF-8 的文件不进清单也不进 put，整轮照常成功
        self.remote.hb_dir.mkdir(parents=True, exist_ok=True)
        (self.remote.root / 'hb' / 'r1.json').write_bytes(b'\xff\xfe\x00bad')
        resp = sync.serve_remote(self.remote, self.req())
        self.assertTrue(resp['ok'])
        self.assertNotIn('hb/r1.json', resp['listing'])
        self.assertNotIn('hb/r1.json', [p['path'] for p in resp['put']])

    def test_bad_local_filenames_are_skipped_not_synced(self):
        # 评审钉子：手改的怪文件名不进清单——不然每轮都被对面整份拒收，同步卡死。
        # 中心的记录写成 OFFICE-PC 的 agent：没有路径过滤它就会进 center_paths，
        # 钉的是 check_path 这一道，不是归属表那道
        write_json(self.center.root / 'agents' / 'bad name.json',
                   {'name': 'bad name', 'machine': 'OFFICE-PC'})
        write_json(self.remote.root / 'archive' / 'r1' / '坏名字.json', {})
        self.assertNotIn('agents/bad name.json', sync.center_paths(self.center, 'OFFICE-PC'))
        self.assertNotIn('archive/r1/坏名字.json', sync.remote_paths(self.remote))
        resp = sync.serve_remote(self.remote, self.req())
        self.assertTrue(resp['ok'])
        self.assertNotIn('archive/r1/坏名字.json', resp['listing'])

    def test_protocol_version_mismatch(self):
        resp = sync.serve_remote(self.remote, self.req({'v': 2}))
        self.assertEqual((resp['ok'], resp['error']), (False, '不认得的协议版本'))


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

    def test_lost_response_does_not_re_awake_a_claimed_wake(self):
        # F3：queue/wake 推过去、对面已认领（唤醒已发），应答丢了——下一轮按旧清单重推
        # 时对面不再落盘（archive/wake 的孪生查重推广到收件箱之外），值守再认领是空名单
        self.center.request_wake('r1', 'sid-r1')
        direct = sync.DirectTransport(self.remote)

        def drop_once(request, timeout=None):
            direct.exchange(request)             # 对面已经应用了推送……
            raise sync.SshError('超时')            # ……应答没回来
        self.c.transport = _Via(drop_once)
        with self.assertRaises(sync.SshError):
            self.c.cycle()
        self.assertEqual(len(self.remote.claim_wake()), 1)   # 断线期间值守把唤醒认领走了
        self.pump()
        self.assertEqual(self.tree(self.remote, 'queue/wake'), [])
        self.assertEqual(self.remote.claim_wake(), [])       # 不重复叫醒
        self.assertEqual(self.tree(self.remote, 'archive/wake'), ['r1.json'])

    def test_lost_response_does_not_redeliver_a_claimed_request(self):
        # F3：建 agent 请求推过去、对面闸门已认领，应答丢了——重推不得再落一份，
        # 不然闸门二次认领会多建一个 ZCode 会话
        rid = self.center.write_request({'kind': 'agent', 'harness': 'zcode',
                                         'machine': 'OFFICE-PC', 'name': 'r2',
                                         'desc': 'd', 'caps_mode': 'auto'})['id']
        direct = sync.DirectTransport(self.remote)

        def drop_once(request, timeout=None):
            direct.exchange(request)
            raise sync.SshError('超时')
        self.c.transport = _Via(drop_once)
        with self.assertRaises(sync.SshError):
            self.c.cycle()
        self.remote.claim_requests('OFFICE-PC__zcode')       # 断线期间对面闸门认领了
        self.assertEqual(self.tree(self.remote, 'requests/claimed'), [rid + '.json'])
        self.pump()
        self.assertEqual(self.tree(self.remote, 'requests/pending'), [])   # 不再落盘
        self.assertEqual(self.remote.claim_requests('OFFICE-PC__zcode'), [])  # 不二次认领

    def test_lost_response_does_not_redeliver_a_consumed_spool_notice(self):
        # F3：spool 的重投会让拒绝消息显示两遍——同一条查重规则
        self.center.spool('sid-r1', {'id': '1-s', 'from': 'link', 'kind': 'rejection',
                                     'body': 'x', 'ts': 1.0})
        direct = sync.DirectTransport(self.remote)

        def drop_once(request, timeout=None):
            direct.exchange(request)
            raise sync.SshError('超时')
        self.c.transport = _Via(drop_once)
        with self.assertRaises(sync.SshError):
            self.c.cycle()
        self.remote.poll_spool('sid-r1')                     # 断线期间会话把通知收走了
        self.pump()
        self.assertEqual(self.tree(self.remote, 'spool/sid-r1'), [])
        self.assertEqual(self.remote.poll_spool('sid-r1'), [])

    def test_a_new_wake_with_a_new_body_is_still_delivered(self):
        # F3 的另一半：孪生查重只在「正文哈希一致」时跳过——新的唤醒带新的 ts，
        # 是新的内容，照写
        self.center.request_wake('r1', 'sid-r1')
        self.pump()
        self.remote.claim_wake()
        self.assertEqual(self.tree(self.remote, 'queue/wake'), [])
        self.center.request_wake('r1', 'sid-r1')             # 同名文件、新的 ts
        self.pump()
        self.assertEqual(self.tree(self.remote, 'queue/wake'), ['r1.json'])
        self.assertEqual(len(self.remote.claim_wake()), 1)

    def test_non_finite_now_is_not_a_clock_sample(self):
        # F3：json.loads 接受 NaN／Infinity——对面回 now: NaN 不能让 offset 变 NaN
        # （写进状态与机器记录之后，心跳并入从此静默失效）
        state = machines.sync_state(self.center, 'OFFICE-PC')
        resp = {'ok': True, 'machine': 'OFFICE-PC', 'now': float('nan'),
                'put': [], 'listing': {}}
        new_state = sync.apply_response(self.center, 'OFFICE-PC', state, resp, {}, 1.0, 0.1)
        self.assertEqual((new_state['offset'], new_state['best_rtt']), (0.0, None))
        resp['now'] = float('inf')
        new_state = sync.apply_response(self.center, 'OFFICE-PC', state, resp, {}, 1.0, 0.1)
        self.assertEqual((new_state['offset'], new_state['best_rtt']), (0.0, None))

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
        # 归档经 need 晚一轮回到中心（对面侧的 put 只带活跃文件，归档要点名取）
        self.assertTrue(self.c.cycle())
        self.assertEqual(self.tree(self.center, 'archive/r1'), ['2-r.json'])
        self.assertFalse(self.c.cycle())          # 第三轮到不动点：没有东西可推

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
        rec = self.center.agent('r1')
        rec['last_seen'] = now() - 3600.0        # 记录置陈旧：合并必须真的写入，钉子才有效
        write_json(self.center.root / 'agents' / 'r1.json', rec)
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

    def test_put_suppressed_by_del_queued_while_cycle_runs(self):
        # R32：抑制集在 put 循环之前重读一次盘上状态——一轮对账进行中 router 经接线
        # 排进文件的新待删（内存态还没有），本轮迟到的 put 不得把它复活；名单照留
        def queue_mid_cycle(request, timeout=None):
            machines.queue_del(self.center, 'OFFICE-PC', ['queue/msgs/1-x.json'])
            return {'ok': True, 'machine': 'OFFICE-PC', 'now': 1.0, 'put': [
                {'path': 'queue/msgs/1-x.json', 'body': '{"from": "r1"}'}], 'listing': {}}
        c = sync.Center(self.center, 'OFFICE-PC', _Via(queue_mid_cycle))
        c.cycle()
        self.assertFalse((self.center.root / 'queue' / 'msgs' / '1-x.json').exists())
        self.assertIn('queue/msgs/1-x.json',
                      machines.sync_state(self.center, 'OFFICE-PC')['pending_del'])

    def test_bad_response_is_rejected_wholesale(self):
        state = machines.sync_state(self.center, 'OFFICE-PC')
        bad = {'ok': True, 'machine': 'OFFICE-PC', 'now': 1.0, 'put': [
            {'path': 'hb/r1.json', 'body': '{"last_seen": 1}'},
            {'path': 'agents/main.json', 'body': '{}'}],      # 中心归属的路径：对面不该推
            'listing': {}}
        with self.assertRaises(ValueError):
            sync.apply_response(self.center, 'OFFICE-PC', state, bad, {}, 1.0, 0.1)
        # 前面那条合法的也没落盘：register 在中心落过 last_seen=now，若被并入会变成 1
        self.assertNotEqual(self.center.agent('r1')['last_seen'], 1)
        self.assertEqual(self.center.agent('r1')['last_poll'], 0.0)
        self.assertEqual(self.center.agent('main')['machine'], '')   # register 落盘的 machine 原样是空串

    def test_mirror_delete_leaves_center_local_archives_alone(self):
        # R5 钉子：镜像删除只看上次清单——中心自己的本机 agent 归档从没进过任何清单，
        # 一轮「对面清单为空」的应答绝不能把它删掉
        write_json(self.center.root / 'archive' / 'main' / '1.json', {'id': '1'})
        state = machines.sync_state(self.center, 'OFFICE-PC')
        resp = {'ok': True, 'machine': 'OFFICE-PC', 'now': 1.0, 'put': [], 'listing': {}}
        sync.apply_response(self.center, 'OFFICE-PC', state, resp, {}, 1.0, 0.1)
        self.assertTrue((self.center.root / 'archive' / 'main' / '1.json').is_file())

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
        seen = {}

        def fake_tunnel(host, port=None, key=None, **kwargs):
            seen.update(kwargs, host=host)
            url = re.search(r'http://\S+', kwargs['command']).group(0)
            # 请求体经反向隧道让对面用 HTTP 取：真去 FileServer 取来核对
            self.assertEqual(json.loads(_fetch_via(kwargs['center_port'], url).decode('ascii')),
                             {'v': 1})
            return 0, '{"ok": true, "machine": "OFFICE-PC", "now": 1, "put": [], "listing": {}}\n', ''

        with mock.patch('link.remote.run_tunnel_ssh', side_effect=fake_tunnel):
            resp = sync.SshTransport(rec).exchange({'v': 1}, timeout=3.0)
        self.assertTrue(resp['ok'])
        self.assertEqual(seen['remote_port'],
                         20000 + zlib.crc32('OFFICE-PC'.encode('ascii')) % 20000)
        self.assertEqual(seen['host'], 'kang@office-pc')
        self.assertIn('center_port', seen)
        self.assertNotIn('stdin', seen)
        self.assertEqual(seen['timeout'], 3.0)

    def test_ssh_transport_uses_posix_quoting_for_source_machine(self):
        rec = {'machine': '171docker', 'host': 'triton-docker', 'port': None, 'key': None,
               'python': '/usr/bin/python3', 'cli': '/root/.link_anything/link/cli.py',
               'kind': 'source'}
        seen = {}

        def fake_tunnel(host, port=None, key=None, **kwargs):
            seen.update(kwargs)
            url = re.search(r'http://\S+', kwargs['command']).group(0)
            _fetch_via(kwargs['center_port'], url)
            return 0, '{"ok": true, "machine": "171docker", "now": 1, "put": [], "listing": {}}\n', ''

        with mock.patch('link.remote.run_tunnel_ssh', side_effect=fake_tunnel):
            resp = sync.SshTransport(rec).exchange({'v': 1}, timeout=3.0)
        self.assertTrue(resp['ok'])
        self.assertTrue(seen['command'].startswith(
            '/usr/bin/python3 /root/.link_anything/link/cli.py sync --machine 171docker --url '))
        self.assertNotIn('"', seen['command'])

    def test_ssh_transport_retries_when_forwarding_fails(self):
        rec = dict(machines.get_machine(self.center, 'OFFICE-PC'),
                   python='C:/py/python.exe', cli='C:/l/cli.py')
        ports = []

        def fake_tunnel(host, port=None, key=None, **kwargs):
            ports.append(kwargs['remote_port'])
            if len(ports) == 1:
                return 1, '', 'open failed: forwarding failed'
            url = re.search(r'http://\S+', kwargs['command']).group(0)
            _fetch_via(kwargs['center_port'], url)   # 重开的 FileServer 也真取得到
            return 0, '{"ok": true, "machine": "OFFICE-PC", "now": 1, "put": [], "listing": {}}\n', ''

        transport = sync.SshTransport(rec)
        with mock.patch('link.remote.run_tunnel_ssh', side_effect=fake_tunnel):
            self.assertTrue(transport.exchange({'v': 1}, timeout=3.0)['ok'])
        self.assertEqual(ports[1], ports[0] + 1)

    def test_non_consumable_push_missing_from_listing_is_kept(self):
        # 消费候选要整体过「中心归属、可消费」：被推的 agents/（非消费）若对面清单里
        # 瞬态缺席（对面读清单时被占等），中心这份正本绝不能被当「已消费」删掉，
        # 下一轮还会再推
        body = (self.center.root / 'agents' / 'r1.json').read_text(encoding='utf-8')
        state = machines.sync_state(self.center, 'OFFICE-PC')
        resp = {'ok': True, 'machine': 'OFFICE-PC', 'now': 1.0, 'put': [], 'listing': {}}
        new_state = sync.apply_response(self.center, 'OFFICE-PC', state, resp,
                                        {'agents/r1.json': sync.hash_bytes(body.encode('utf-8'))},
                                        1.0, 0.1)
        self.assertTrue((self.center.root / 'agents' / 'r1.json').is_file())
        req = sync.build_request(self.center, 'OFFICE-PC', new_state, 2.0)
        self.assertIn('agents/r1.json', [item['path'] for item in req['push']])

    def test_cycle_merges_entries_queued_while_it_runs(self):
        # R29：构造 Center 之后、cycle 之前，别的写者（note_deleted／queue_del／
        # queue_purge）排进 sync 文件的条目不能被整份覆盖冲掉——落盘必须锁内合并
        c = sync.Center(self.center, 'OFFICE-PC', sync.DirectTransport(self.remote))
        machines.queue_del(self.center, 'OFFICE-PC', ['queue/msgs/9.json'])
        machines.queue_purge(self.center, 'OFFICE-PC', ['archive/r1/'])
        c.cycle()
        state = machines.sync_state(self.center, 'OFFICE-PC')
        self.assertIn('queue/msgs/9.json', state['pending_del'])
        self.assertIn('archive/r1/', state['pending_purge'])

    def test_clock_offset_precedes_heartbeat_merge(self):
        # R30：冷启动首轮 offset 还是 0.0，put 里的 hb 就来了（对面活跃时很常见）——
        # 必须先用这一轮刚算出的 offset 并入；对面慢 120 秒时不能把「过去」写进记录
        state = machines.sync_state(self.center, 'OFFICE-PC')
        now_center = now()
        rec = self.center.agent('r1')
        rec['last_seen'] = now_center - 3600.0   # 记录置陈旧：合并必须真的写入，钉子才有效
        write_json(self.center.root / 'agents' / 'r1.json', rec)
        resp = {'ok': True, 'machine': 'OFFICE-PC', 'now': now_center - 120.0,
                'put': [{'path': 'hb/r1.json',
                         'body': json.dumps({'last_seen': now_center - 120.0})}],
                'listing': {}}
        sync.apply_response(self.center, 'OFFICE-PC', state, resp, {}, now_center, 0.04)
        self.assertLess(abs(self.center.agent('r1')['last_seen'] - now_center), 5.0)

    def test_clock_sample_uses_arrival_time(self):
        # R31：wall 取在 exchange 之前会让每个样本带 −rtt 的系统偏差；样本按
        # 「应答到达时刻」算——对面打戳发生在 wall_start + rtt/2 = wall_end − rtt/2
        times = iter([1000.0, 100.0, 100.5, 1000.5])   # wall_start, clock×2（rtt=0.5）, wall_end
        c = sync.Center(self.center, 'OFFICE-PC', _Via(
            lambda request, timeout=None: {'ok': True, 'machine': 'OFFICE-PC',
                                           'now': 1000.25, 'put': [], 'listing': {}}),
            clock=lambda: next(times), wall=lambda: next(times))
        c.cycle()
        self.assertAlmostEqual(c.state['offset'], 0.0, places=6)

    def test_unchanged_heartbeat_does_not_rewind_record(self):
        # 「值没变就不重写」的钉子：hb 的 put 每轮都来，但记录只在首次被写入（偏差
        # 进了 _HB_EPSILON 之内就不再动）——pump 到不动点后 last_seen 落在
        # 「对面时间戳 ＋ offset」上，agent 记录的 mtime 不再前进，再跑一轮仍是 False
        self.remote.heartbeat('r1')
        hb = json.loads((self.remote.hb_dir / 'r1.json').read_text(encoding='utf-8'))
        rec = self.center.agent('r1')
        rec['last_seen'] = now() - 3600.0        # 记录置陈旧：首轮合并必须真的写入
        write_json(self.center.root / 'agents' / 'r1.json', rec)
        self.pump()
        rec = self.center.agent('r1')
        offset = machines.sync_state(self.center, 'OFFICE-PC')['offset']
        self.assertAlmostEqual(rec['last_seen'] - hb['last_seen'], offset, delta=1.0)
        mtime = (self.center.agents_dir / 'r1.json').stat().st_mtime
        self.assertFalse(sync.Center(self.center, 'OFFICE-PC',
                                     sync.DirectTransport(self.remote)).cycle())
        self.assertEqual((self.center.agents_dir / 'r1.json').stat().st_mtime, mtime)

    def test_merge_heartbeat_carries_last_tool(self):
        # 对面 hb 里的 last_tool 随心跳并进中心记录：异常判定在中心读的是 agent 记录，
        # 对面机器上的工具活动只有并过来才看得见
        rec = self.center.agent('r1')
        rec['last_seen'] = now() - 3600.0        # 记录置陈旧：合并必须真的写入
        write_json(self.center.root / 'agents' / 'r1.json', rec)
        self.assertTrue(sync.merge_heartbeat(
            self.center, 'r1', {'last_seen': 5.0, 'last_tool': 6.0}, 0.0))
        rec = self.center.agent('r1')
        self.assertEqual(rec['last_seen'], 5.0)
        self.assertEqual(rec['last_tool'], 6.0)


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


class TestReapJoinedRequests(_Stores):
    """R40（真机预演抓到的缺陷）：建 harness 的请求会「复活」——请求推到对面之后中心
    又改过它（run_create 的最后一步把 step 换成 paste，发生在最后一次对账之后），对面
    在下一轮对账之前就跑了 doorkeeper-join 把自己那份销账；下一轮 build_request 见
    「清单里的哈希对不上」把改过的请求又推了回去，apply_response 见「对面清单里还有」
    就留着——请求两边都复活、永远收不了尾。修法是 Center.cycle 每轮开头把「部门已有
    值守登记却还在」的建 harness 请求收掉（sync.reap_joined_requests）。这里照真机的
    顺序复现：两个数据根、DirectTransport。"""

    def test_modified_create_request_does_not_revive_after_remote_join(self):
        rec = self.center.write_request({'kind': 'harness', 'harness': 'zcode',
                                         'machine': 'OFFICE-PC', 'token': 't',
                                         'step': 'sync', 'note': ''})
        self.pump()                                     # 请求以 step=sync 推到对面、到不动点
        self.center.update_request(rec['id'], step='paste')   # 中心又改过它：不对账
        # 对面照 doorkeeper-join 的做法登记并销账（贴话发生在下一轮对账之前——真机顺序）
        self.remote.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        self.remote.cancel_request(rec['id'])
        self.pump()
        self.assertEqual(self.tree(self.center, 'requests/pending'),
                         self.tree(self.remote, 'requests/pending'))   # 两边一致，且都
        self.assertEqual(self.tree(self.center, 'requests/pending'), [])   # 没有这条请求
        self.assertIsNone(self.center.request_any(rec['id']))
        self.assertIsNone(self.remote.request_any(rec['id']))
        self.assertEqual(self.center.doorkeeper_of('OFFICE-PC__zcode')['session_id'],
                         'sess-dk-remote')              # 中心留着那份登记

    def test_reaped_round_counts_as_changed(self):
        # 删到了就算这一轮有改动：没有别的东西可推（build_request 全空）时 cycle 也返回
        # True——不然节奏层把这一轮当「没动静」，对面那份要等下一轮空闲对账才删得掉
        self.center.write_request({'kind': 'harness', 'harness': 'zcode',
                                   'machine': 'OFFICE-PC', 'token': 't',
                                   'step': 'key', 'note': ''})
        self.center.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        c = sync.Center(self.center, 'OFFICE-PC', sync.DirectTransport(self.remote))
        self.assertTrue(c.cycle())                      # 收掉了：这一轮算有改动
        self.assertEqual(self.center.pending_requests(), [])


# ---- Task 9：节奏、同步线程与总管 ----

class TestPacing(unittest.TestCase):

    def test_next_delay(self):
        nd = sync.next_delay
        self.assertEqual(nd({'failures': 0, 'last_ok': None}, 100.0, None, None), 0.0)
        self.assertEqual(nd({'failures': 1, 'last_ok': 1.0}, 100.0, 100.0, None), 5.0)
        self.assertEqual(nd({'failures': 3, 'last_ok': 1.0}, 100.0, 100.0, None), 20.0)
        self.assertEqual(nd({'failures': 9, 'last_ok': 1.0}, 100.0, 100.0, None), 60.0)
        self.assertEqual(nd({'failures': 0, 'last_ok': 1.0}, 200.0, 199.5, 195.0), 2.5)
        self.assertEqual(nd({'failures': 0, 'last_ok': 1.0}, 400.0, 399.0, 10.0), 14.0)
        # R46：线程自己还没有过一轮（last_cycle=None）时给 0——开局先对一轮账。
        # 照搬整段间隔的话，重启时盘面恰好无差异（due 为假）的机器永远到不了时刻，
        # 同步从此不再跑（真机 2026-12-07 17:39 一次空闲中的重启停了 80 分钟）
        self.assertEqual(nd({'failures': 0, 'last_ok': 1.0}, 100.0, None, None), 0.0)
        self.assertEqual(nd({'failures': 9, 'last_ok': 1.0}, 100.0, None, None), 0.0)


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

    def test_backoff_gates_due_driven_retries(self):
        # 退避期内就算有该送的东西（due 为真）也不抢跑：按 BACKOFF 的节奏重试——
        # 否则一台连不上的机器会被每半秒捶一遍，退避就失去了意义
        self.ready()
        calls = []
        now_holder = [1000.0]

        def clock():
            return now_holder[0]

        def failing(request, timeout=None):
            calls.append(now_holder[0])
            raise sync.SshError('ssh: Connection refused')

        t = sync.SyncThread(self.center, 'OFFICE-PC', clock=clock, wall=clock,
                            sleep=lambda s: None, transport=_Via(failing))
        self.assertTrue(t.run_once_if_ready())               # 冷启动先跑一轮：失败
        self.assertEqual(calls, [1000.0])
        for _ in range(8):                                    # 4.8 秒内：退避 5 秒未满，不重试
            now_holder[0] += 0.6
            self.assertTrue(t.run_once_if_ready())
        self.assertEqual(calls, [1000.0])
        now_holder[0] += 0.6                                  # 过了退避：重试一次
        self.assertTrue(t.run_once_if_ready())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], 1000.0)
        self.assertAlmostEqual(calls[1], 1005.4, places=6)    # 9×0.6 的浮点累积，按近似比

    def test_restart_with_freshly_synced_state_opens_cadence(self):
        # R46（真机 2026-12-07 抓到）：router 重启时盘面刚对平、没有任何该送的东西——
        # 线程自己还没有过一轮（_last_cycle=None），若 next_delay 照搬整段间隔，delay
        # 永远到不了 0、due 又为假：线程从此空转，同步再不跑（17:39 一次空闲中的重启
        # 让同步停了 80 分钟）。修＝线程没有属于自己的上一轮时给 0：开局先对一轮账，
        # _last_cycle 随之立起来，节奏照旧
        self.ready()
        now_holder = [1000.0]

        def clock():
            return now_holder[0]

        calls = []

        class Counting:
            def __init__(self, inner):
                self.inner = inner

            def exchange(self, request, timeout=None):
                calls.append(now_holder[0])
                return self.inner.exchange(request, timeout=timeout)

        first = sync.SyncThread(self.center, 'OFFICE-PC', clock=clock, wall=clock,
                                sleep=lambda s: None,
                                transport=Counting(sync.DirectTransport(self.remote)))
        state = machines.sync_state(self.center, 'OFFICE-PC')
        for _ in range(5):                                    # 对到不动点（冒烟同款：2–3 轮）
            self.assertTrue(first.run_once_if_ready())
            now_holder[0] += 20.0                             # 每轮之间隔过空闲期
            state = machines.sync_state(self.center, 'OFFICE-PC')
        request = sync.build_request(self.center, 'OFFICE-PC', state, now_holder[0])
        self.assertFalse(request['push'] or request['del'] or request['purge'])   # 已对平
        base = len(calls)
        # 「重启」：新线程继承盘面上刚对平的状态（last_ok 新鲜、due 为假）
        second = sync.SyncThread(self.center, 'OFFICE-PC', clock=clock, wall=clock,
                                 sleep=lambda s: None,
                                 transport=Counting(sync.DirectTransport(self.remote)))
        self.assertTrue(second.run_once_if_ready())           # 线程没有自己的上一轮：开局先对一轮
        self.assertEqual(len(calls), base + 1)
        now_holder[0] += 30.0                                 # 之后照常进空闲节奏
        self.assertTrue(second.run_once_if_ready())
        self.assertEqual(len(calls), base + 2)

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


class TestSupervisorObservability(_Stores):
    """Task 9 评审的四条 Minor（B 组）：①扫描不重起同名活线程的钉子；②CYCLE_TIMEOUT
    真的接到 SshTransport.exchange 上；③stop() 与并发的 rescan() 不死锁；④意外不再
    静默——router 错误日志（连续相同只记一次）加重起风暴的护栏。日志经
    router._log_router_error 落在中心数据根的 log/router-errors.log；sync 只能在函数里
    import router（router 顶层 import sync）。"""

    def ready(self, phase='ready', hooks=True):
        machines.update_machine(self.center, 'OFFICE-PC', phase=phase, hooks_installed=hooks)

    def log_text(self):
        path = self.center.log_dir / 'router-errors.log'
        return path.read_text(encoding='utf-8') if path.is_file() else ''

    def wait_until(self, fn, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if fn():
                return True
            time.sleep(0.01)
        return False

    def test_rescan_keeps_the_same_live_thread(self):
        # ①钉子：ready 且钩子已装的机器连扫两遍，同名活线程不重起——transport_factory
        # 只调一次、线程只 start 一次（把 is_alive 那个判断删掉这条必红：扫描每 2 秒
        # 一轮，不能每次新建）
        self.ready()
        started = []
        real_start = sync.SyncThread.start

        class Counting(sync.SyncThread):

            def start(self):
                started.append(self.machine)
                return real_start(self)

        factory = mock.Mock(side_effect=lambda rec: sync.DirectTransport(self.remote))
        sup = sync.Supervisor(self.center, sleep=_Sleeper(), transport_factory=factory)
        with mock.patch.object(sync, 'SyncThread', Counting):
            sup.rescan()
            first = sup.threads['OFFICE-PC']
            sup.rescan()
        self.assertIs(sup.threads['OFFICE-PC'], first)
        factory.assert_called_once()
        self.assertEqual(started, ['OFFICE-PC'])
        sup.stop()
        for t in sup.threads.values():   # 起出来的线程收干净：临时目录清理时文件不被占着
            t.join(5.0)

    def test_exchange_default_timeout_is_cycle_timeout(self):
        # ②钉子：exchange 的缺省超时就是模块常数 CYCLE_TIMEOUT（原来两边各写一个 20.0，
        # 常数定义了没人用）——按源码钉住接线本身
        self.assertIn('timeout=CYCLE_TIMEOUT',
                      inspect.getsource(sync.SshTransport.exchange))
        default = inspect.signature(sync.SshTransport.exchange).parameters['timeout'].default
        self.assertEqual(default, sync.CYCLE_TIMEOUT)

    def test_stop_returns_promptly_while_a_rescan_is_in_flight(self):
        # ③钉子：stop() 与另一线程正跑到一半的 rescan() 并发，1 秒内返回——锁内只拷
        # 名单、锁外逐个 stop（SyncThread.stop() 只设事件，不会回头拿总管的锁）
        self.ready()
        entered, release = threading.Event(), threading.Event()
        real = machines.list_machines

        def slow(store_):
            entered.set()
            release.wait(5.0)
            return real(store_)

        sup = sync.Supervisor(self.center, sleep=_Sleeper(),
                              transport_factory=lambda rec: sync.DirectTransport(self.remote))
        with mock.patch.object(machines, 'list_machines', side_effect=slow):
            worker = threading.Thread(target=sup.rescan, daemon=True)
            worker.start()
            self.assertTrue(entered.wait(2.0))         # rescan 卡在半路（锁外的那一段）
            began = time.monotonic()
            sup.stop()                                  # 拿锁、停线程、返回——不死锁
            elapsed = time.monotonic() - began
            # 放行前把记录改回 idle：rescan 收尾时不会再起线程
            machines.update_machine(self.center, 'OFFICE-PC', phase='idle')
            release.set()
        worker.join(5.0)
        self.assertFalse(worker.is_alive())
        self.assertLess(elapsed, 1.0)
        self.assertEqual(sup.threads, {})

    def test_loop_logs_scan_failures_deduped_until_text_changes_or_a_clean_scan(self):
        # ④a：扫描异常不再静默——日志记一条（在 except 里调才带 traceback）；连续相同
        # 的文本只记第一次，文本变了（或中间成功扫过一轮）再记
        self.ready()
        seq = ['炸了甲', '炸了甲', None, '炸了乙']
        state = {'i': -1}

        def fake_rescan():
            state['i'] += 1
            if state['i'] < len(seq):
                item = seq[state['i']]
                if item is not None:
                    raise RuntimeError(item)
            return None                                 # 之后的轮次都成功：不再刷日志

        sup = sync.Supervisor(self.center, sleep=_Sleeper(),
                              transport_factory=lambda rec: sync.DirectTransport(self.remote))
        sup.rescan = mock.Mock(side_effect=fake_rescan)
        sup.start()
        try:
            self.assertTrue(self.wait_until(
                lambda: self.log_text().count('同步总管扫描异常') == 2))
        finally:
            sup.stop()
        text = self.log_text()
        self.assertEqual(text.count('同步总管扫描异常（已继续）'), 2)
        self.assertEqual(text.count('炸了甲'), 1)       # 连着两轮同一个错：只一条
        self.assertIn('炸了乙', text)                    # 文本变了：再一条
        self.assertIn('RuntimeError', text)              # 带着异常本身，不只是说明

    def test_unexpected_exception_in_a_sync_thread_logs_and_exits(self):
        # ④b：循环体抛出非预期异常——先往 router 日志记一条（带机器名与 traceback），
        # 然后照旧把异常抛出去：线程退出的语义不变（吞了异常线程会继续转，join 等不到它退）
        self.ready()
        t = sync.SyncThread(self.center, 'OFFICE-PC', sleep=_Sleeper(),
                            transport=sync.DirectTransport(self.remote))
        with mock.patch.object(t, 'run_once_if_ready',
                               side_effect=RuntimeError('线程里炸了')), \
                mock.patch('threading.excepthook'):      # 异常照旧抛出；只吞 excepthook 的打印，输出保持干净
            t.start()
            t.join(5.0)
        self.assertFalse(t.is_alive())
        text = self.log_text()
        self.assertEqual(text.count('意外退出'), 1)
        self.assertIn('同步线程 OFFICE-PC', text)
        self.assertIn('RuntimeError', text)

    def test_restart_storm_guard_pauses_and_logs_once_per_window(self):
        # ④c：一起就死的线程——60 秒窗口内只重起到第 4 次，第 5 次被护栏拦下并记一条
        # 日志（每个窗口只一条）；时钟推过窗口后恢复重起
        self.ready()
        now = [1000.0]
        factory = mock.Mock(side_effect=lambda rec: sync.DirectTransport(self.remote))

        class Dying(sync.SyncThread):

            def start(self):
                return None                              # 「一起就死」：不起真线程，is_alive() 恒 False

        sup = sync.Supervisor(self.center, sleep=_Sleeper(), transport_factory=factory,
                              clock=lambda: now[0])
        with mock.patch.object(sync, 'SyncThread', Dying):
            for _ in range(4):
                sup.rescan()                             # 窗口内第 1–4 次：照常起
            self.assertEqual(factory.call_count, 4)
            sup.rescan()                                 # 第 5 次：护栏拦下＋记一条
            sup.rescan()                                 # 还在窗口里：不重起、不再记
            self.assertEqual(factory.call_count, 4)
        text = self.log_text()
        self.assertEqual(text.count('一分钟内反复退出'), 1)
        self.assertIn('同步线程 OFFICE-PC', text)
        now[0] += 61.0                                   # 窗口过去：恢复重起
        with mock.patch.object(sync, 'SyncThread', Dying):
            sup.rescan()
            sup.rescan()                                 # 新窗口：又允许起
        self.assertEqual(factory.call_count, 6)


class TestTransportRetry(_Stores):
    """SshTransport 的换端口重试（Task 8 评审钉子）：OpenSSH 对转发失败默认只是警告、
    命令照跑——只有退出码非 0 且 stderr 含 forwarding failed 才换端口重跑。"""

    def rec(self):
        return dict(machines.get_machine(self.center, 'OFFICE-PC'),
                    python='C:/py/python.exe', cli='C:/l/cli.py')

    def test_no_retry_when_command_succeeded_despite_warning(self):
        ports = []

        def fake_tunnel(host, port=None, key=None, **kwargs):
            ports.append(kwargs['remote_port'])
            return 0, '{"ok": true, "machine": "OFFICE-PC", "now": 1, "put": [], "listing": {}}\n', \
                'warning: administratively prohibited: forwarding failed'

        with mock.patch('link.remote.run_tunnel_ssh', side_effect=fake_tunnel):
            resp = sync.SshTransport(self.rec()).exchange({'v': 1}, timeout=3.0)
        self.assertTrue(resp['ok'])
        self.assertEqual(len(ports), 1)               # 成功的一轮不重跑

    def test_failure_without_forwarding_failed_raises_without_retry(self):
        ports = []

        def fake_tunnel(host, port=None, key=None, **kwargs):
            ports.append(kwargs['remote_port'])
            return 255, '', 'ssh: Permission denied'

        with mock.patch('link.remote.run_tunnel_ssh', side_effect=fake_tunnel):
            with self.assertRaises(sync.SshError):
                sync.SshTransport(self.rec()).exchange({'v': 1}, timeout=3.0)
        self.assertEqual(len(ports), 1)               # 不是转发失败：不换端口
