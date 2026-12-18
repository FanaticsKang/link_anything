"""ui 测试：快照导出（只读）、http 服务与防线、页面静态约束。"""
import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import socket
import struct
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from link import anomaly, blobs, ops, remote, sync, ui, wake
from link.ported import now, read_json, valid_key, write_json
from link.store import Store


def msg(mid, sender, body, ts, **extra):
    m = {'id': mid, 'from': sender, 'body': body, 'ts': ts}
    m.update(extra)
    return m


UUID1 = '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2'   # 项目注册表测试项的 projectId（与 test_store.py 同一值）
UUID2 = 'dcba5422-c725-477f-a536-d5c489df5b84'   # 第二个项目（与 test_store.py 的 UUID2 同值）


class _SnapshotTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sid-A', 'local', '验收提问方')
        self.store.register('C', 'sid-C', 'local', '验收回答方')
        self.store.add_edge('A', 'C')                  # 双向：A ⇄ C
        patcher = mock.patch('link.ops.this_machine', return_value='ZHUANZ')   # 快照里的机器名不随机器变
        patcher.start()
        self.addCleanup(patcher.stop)

    def _tree(self):
        root = Path(self._tmp.name)
        return {str(p.relative_to(root)): p.read_bytes()
                for p in sorted(root.rglob('*')) if p.is_file()}

    def test_contacts_grouped_by_harness_with_doorkeeper(self):
        t0 = now()
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.update_harness_doorkeeper('zcode', last_patrol=t0 - 3)
        snap = ui.snapshot(self.store, ts=t0)
        self.assertEqual(snap['now'], t0)
        self.assertEqual(snap['router_alive'], False)
        self.store.write_heartbeat()
        self.assertTrue(ui.snapshot(self.store, ts=t0)['router_alive'])
        self.assertEqual([h['harness'] for h in snap['departments']], ['zcode'])
        dk = snap['departments'][0]['doorkeeper']
        self.assertEqual((dk['registered'], dk['last_patrol'], dk['stale']),
                         (True, t0 - 3, False))
        agents = snap['departments'][0]['agents']
        self.assertEqual([a['name'] for a in agents], ['A', 'C'])
        a = agents[0]
        self.assertEqual((a['harness'], a['desc'], a['session_id']), ('zcode', '验收提问方', 'sid-A'))
        self.assertEqual((a['channel'], a['pending'], a['stuck'], a['groups']),
                         ('both', 0, False, ['A,C']))
        self.assertEqual(a['enrolled_at'], self.store.agent('A')['enrolled_at'])

    def test_requests_pending_and_claimed_merged(self):
        # 快照下发 requests（进行中的操作）：pending 与 claimed 合并、按 id 排序；
        # agent 请求带 name，archive 请求（删 agent 时写的）同样照记录带字段
        arch = self.store.write_request({'kind': 'archive', 'harness': 'zcode',
                                         'name': 'A', 'session_id': 'sid-A'})
        self.store.claim_requests('zcode')                   # 交到值守手里：进 claimed
        agent = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': '张三'})
        snap = ui.snapshot(self.store, ts=1000.0)
        by_id = {r['id']: r for r in snap['requests']}
        self.assertEqual(sorted(by_id), sorted([agent['id'], arch['id']]))    # 恰好两项
        self.assertEqual(by_id[agent['id']],
                         {'id': agent['id'], 'kind': 'agent', 'harness': 'zcode', 'name': '张三',
                          'state': 'pending', 'ts': agent['ts'],
                          'failed': None, 'failed_ts': None})
        self.assertEqual(by_id[arch['id']],
                         {'id': arch['id'], 'kind': 'archive', 'harness': 'zcode', 'name': 'A',
                          'state': 'claimed', 'ts': arch['ts'],
                          'failed': None, 'failed_ts': None})
        self.assertEqual([r['id'] for r in snap['requests']], sorted(by_id))  # 按 id 排序

    def test_requests_without_optional_fields_keep_page_tolerance(self):
        # 裁定：记录里没有 harness 按 '' 下发（不推导成 zcode——请求还没有 agent）；
        # 没有 name 就不带这个键；没有可用的 id 按文件名（requests/ 里它就叫这个名字）；
        # ts 不是有限数字按 None（照 _time_or_none 防一道，不下发 NaN/Infinity）
        write_json(self.store.requests_dir / 'pending' / 'a.json', {'kind': 'agent', 'ts': float('nan')})
        write_json(self.store.requests_dir / 'pending' / 'b.json', {'kind': 'agent', 'ts': 5.0})
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(snap['requests'],
                         [{'id': 'a', 'kind': 'agent', 'harness': '', 'state': 'pending', 'ts': None,
                           'failed': None, 'failed_ts': None},
                          {'id': 'b', 'kind': 'agent', 'harness': '', 'state': 'pending', 'ts': 5.0,
                           'failed': None, 'failed_ts': None}])

    def test_requests_name_field_is_coerced_to_a_string(self):
        # 手改的请求文件里 name 不是字符串（JSON 的 NaN 读成 float）：照 _text 转成字符串再下发，
        # 整份快照仍是合法 JSON——不然 /api/state 的 allow_nan=False 会把整页打成 500
        (self.store.requests_dir / 'pending' / 'nan.json').write_text(
            '{"id": "nan", "kind": "agent", "name": NaN}', encoding='utf-8')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(snap['requests'],
                         [{'id': 'nan', 'kind': 'agent', 'harness': '', 'name': 'nan',
                           'state': 'pending', 'ts': None,
                           'failed': None, 'failed_ts': None}])
        json.dumps(snap, allow_nan=False)               # 合法 JSON，不会 500

    def test_corrupt_request_files_are_reported_not_fatal(self):
        # 坏请求文件（读不出、读出来不是对象）只报 'requests/<文件名>' 进 errors 后跳过：
        # 好的照常下发、其余照常——不让一个坏文件拖垮整页
        good = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': '张三'})
        (self.store.requests_dir / 'pending' / 'bad.json').write_text('根本不是 JSON', encoding='utf-8')
        write_json(self.store.requests_dir / 'claimed' / 'worse.json', [1])   # 读得出但不是对象
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([r['id'] for r in snap['requests']], [good['id']])
        self.assertEqual(sorted(snap['errors']), ['requests/bad.json', 'requests/worse.json'])
        self.assertEqual([a['name'] for a in snap['departments'][0]['agents']], ['A', 'C'])

    def test_snapshot_includes_projects_and_agent_project(self):
        # 第四期：顶层 projects（注册表标题、注册表顺序）；agent 记录带了 project 就下发
        self.store.projects_add('link_anything=%s=local' % UUID1)
        self.store.projects_commit()
        # register 的 project 形参要到后面 Task 7 才加：照本类既有样式直接写记录文件
        write_json(self.store.agents_dir / 'x.json',
                   {'name': 'x', 'session_id': 'sess_x', 'machine': 'local', 'desc': 'd',
                    'enrolled_at': 1.0, 'last_seen': 1.0, 'last_poll': 0.0, 'project': 'link_anything'})
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(snap['projects'], ['link_anything'])
        agent = [a for d in snap['departments'] for a in d['agents'] if a['name'] == 'x'][0]
        self.assertEqual(agent['project'], 'link_anything')

    def test_snapshot_projects_keeps_registry_order(self):
        # 终审补测④：顶层 projects 按注册表插入序（commit 暂存序）下发——两项也照序
        self.store.projects_add('link_anything=%s=local' % UUID1)
        self.store.projects_add('changan=%s=local' % UUID2)
        self.store.projects_commit()
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(snap['projects'], ['link_anything', 'changan'])

    def test_snapshot_agent_project_none_when_absent(self):
        self.store.register('old', 'sess_old', 'local', 'd')   # 老记录：无 project 字段
        snap = ui.snapshot(self.store, ts=1000.0)
        agent = [a for d in snap['departments'] for a in d['agents'] if a['name'] == 'old'][0]
        self.assertIsNone(agent['project'])
        self.assertEqual(snap['projects'], [])                  # 注册表未建：空数组，不报 errors
        self.assertEqual(snap['errors'], [])

    def test_agent_flags_pending_and_stuck(self):
        self.store.deliver('A', msg('m1', 'C', '在吗', 1))
        self.store.set_wake_state('A', {'claims': wake.MAX_ATTEMPTS, 'claimed_at': 1.0})
        a, c = ui.snapshot(self.store, ts=1000.0)['departments'][0]['agents']
        self.assertEqual((a['pending'], a['stuck']), (1, True))
        self.assertEqual((c['pending'], c['stuck']), (0, False))

    def test_doorkeeper_absent_stale_and_never_patrolled(self):
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(snap['departments'][0]['doorkeeper'],
                         {'registered': False, 'last_patrol': None, 'stale': False,
                          'breaker': None, 'probe': True})
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.update_harness_doorkeeper('zcode', ts=1000.0)          # 登记后从没巡检过
        dk = ui.snapshot(self.store, ts=1000.0 + wake.PATROL_STALE_SECONDS + 1)['departments'][0]['doorkeeper']
        self.assertEqual((dk['registered'], dk['last_patrol'], dk['stale']), (True, None, True))
        self.store.update_harness_doorkeeper('zcode', last_patrol=2000.0)  # 巡检过：从那次算起
        fresh = ui.snapshot(self.store, ts=2000.0 + wake.PATROL_STALE_SECONDS)
        self.assertEqual(fresh['departments'][0]['doorkeeper']['stale'], False)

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
        lone = snap['departments'][0]['agents'][2]
        # 通道方向和 link me 看到的一致：同 store.channel。这个夹具里手写的悬空边、自环会让它不是 none，
        # 所以不断言具体值，只断言"同 store.channel"
        self.assertEqual((lone['name'], lone['channel'], lone['groups']),
                         ('L', self.store.channel('L'), []))

    def test_agent_create_dedups_against_the_whole_registry(self):
        # 建 agent 的查重对着的是整份注册表：别的部门里已占用的名字也不能再用
        # （原为服务身份排除用例的尾巴；2026-12-09 桥移除后服务过滤随之拆除，改名保留）
        self.store.register('helper', 'sid-helper', 'local', '帮手', harness='other')
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        with self.assertRaises(ops.Invalid):
            ops.request_agent(self.store, 'zcode', 'helper', '说明', 'manual', None)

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

    def test_ask_and_answer_messages_show_as_plain_lines(self):
        self.store.deliver('C', msg('s1', 'A', '现在几点？', 100.0, kind='ask', ask='q1', cap='翻译'))
        self.store.poll_inbox('C')                            # 问题留在提供方的归档里
        self.store.deliver('A', msg('a1', 'C', '10 点', 110.0, kind='answer', ask='q1', reply_to='s1',
                                     cap='翻译', question='现在几点？'))
        g = ui.snapshot(self.store, ts=1000.0)['groups'][0]
        self.assertEqual([(m['id'], m['kind'], m['from'], m['body']) for m in g['messages']],
                         [('s1', 'ask', 'A', '现在几点？'), ('a1', 'answer', 'C', '10 点')])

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
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        # requests 两态、门部门∪值守的值守文件也都要读得到：快照只读，读多少都不改盘
        self.store.set_harness_doorkeeper('wb', 'sess_wb')
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': '张三'})
        self.store.claim_requests('zcode')                   # 一条进 claimed
        self.store.write_request({'kind': 'agent', 'harness': 'wb', 'name': '李四'})   # 留在 pending
        self.store.deliver('C', msg('m1', 'A', '待收', 100.0))
        self.store.request_wake('C', 'sid-C')
        write_json(Path(self._tmp.name) / 'departments.json', {'zcode': {'ZHUANZ': '研发部'}})
        before = self._tree()
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(self._tree(), before)
        self.assertEqual(len(list(self.store.inbox_dir('C').glob('*.json'))), 1)   # 信还在收件箱
        self.assertEqual(len(snap['requests']), 2)           # 新读的两处确实读到了东西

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
        # 值守记录按部门存（ui3 Task 3）后 zcode 部门的登记在 doorkeepers/zcode.json，
        # 旧的根下 doorkeeper.json 构造时已迁移；坏记录（last_patrol 不是数字）种到现行位置
        write_json(self.store.doorkeepers_dir / 'zcode.json',
                   {'session_id': 'sess_dk', 'last_patrol': 'abc'})
        (self.store.wake_state_dir / 'A.json').write_text('重试状态坏了', encoding='utf-8')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([a['name'] for a in snap['departments'][0]['agents']], ['A', 'E'])
        self.assertEqual(snap['groups'], [])               # C 的记录坏了：A、C 不再成群
        e = snap['departments'][0]['agents'][1]
        self.assertEqual((e['session_id'], e['last_seen'], e['desc'], e['channel']), (None, None, '', 'none'))
        self.assertEqual(snap['departments'][0]['doorkeeper'],
                         {'registered': False, 'last_patrol': None, 'stale': False,
                          'breaker': None, 'probe': True})
        self.assertEqual(sorted(snap['errors']),
                         ['agents/C.json', 'agents/D.json', 'agents/F.json',
                          'doorkeepers/zcode.json', 'wakestate'])
        self.assertEqual(snap['departments'][0]['agents'][0]['stuck'], False)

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
        write_json(self.store.agents_dir / 'G.json', {'name': 'a\x00b', 'session_id': 'sid-G'})
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(sorted(snap['errors']),
                         ['agents/G.json', 'router.heartbeat', 'wakestate'])
        self.assertEqual([a['name'] for a in snap['departments'][0]['agents']], ['A', 'C'])

    def test_harness_field_wins_and_groups_cross_harnesses(self):
        rec = self.store.agent('C')
        rec['harness'] = 'chatgpt'
        write_json(self.store.agents_dir / 'C.json', rec)
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['harness'], d['machine'], [a['name'] for a in d['agents']])
                          for d in snap['departments']],
                         [('chatgpt', 'ZHUANZ', ['C']), ('zcode', 'ZHUANZ', ['A'])])
        self.assertEqual([d['doorkeeper']['registered'] for d in snap['departments']], [False, True])
        self.assertEqual(snap['groups'][0]['members'], ['A', 'C'])

    def test_snapshot_normalizes_agent_and_doorkeeper_fields(self):
        # 手写或损坏的 agent 记录、值守记录：时间字段不是有限数字（NaN、Infinity、别的类型）按空值，
        # 能力描述不是字符串的转成字符串——整份快照是合法 JSON，页面也不必再防
        rec = self.store.agent('A')
        rec.update(last_seen=float('nan'), enrolled_at='x', desc={'a': 1})
        write_json(self.store.agents_dir / 'A.json', rec)
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.update_harness_doorkeeper('zcode', last_patrol=float('inf'))
        snap = ui.snapshot(self.store, ts=1000.0)
        a = snap['departments'][0]['agents'][0]
        self.assertEqual((a['last_seen'], a['enrolled_at'], a['desc']), (None, None, "{'a': 1}"))
        dk = snap['departments'][0]['doorkeeper']
        self.assertEqual((dk['registered'], dk['last_patrol']), (True, None))
        json.dumps(snap, allow_nan=False)                 # 整份快照是合法 JSON

    def test_snapshot_huge_message_ts_is_zero(self):
        # 任意大的整数是合法 JSON，但浏览器会把它读成 Infinity，时间显示成 NaN-NaN NaN:NaN：按 0.0
        write_json(self.store.inbox_dir('C') / 'm1.json',
                   {'id': 'm1', 'from': 'A', 'body': 'huge', 'ts': 10**400})
        g = ui.snapshot(self.store, ts=1000.0)['groups'][0]
        self.assertEqual([(m['id'], m['ts']) for m in g['messages']], [('m1', 0.0)])

    def test_snapshot_survives_unreadable_doorkeeper_file(self):
        # 值守文件读不出（比如正被别的进程占着）：只报错、按未登记处理，不让这一轮整页"读取失败"
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        with mock.patch.object(self.store, 'doorkeeper_of', side_effect=PermissionError):
            snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(snap['departments'][0]['doorkeeper'],
                         {'registered': False, 'last_patrol': None, 'stale': False,
                          'breaker': None, 'probe': True})
        self.assertEqual(sorted(snap['errors']), ['doorkeepers/zcode.json'])
        self.assertEqual([a['name'] for a in snap['departments'][0]['agents']], ['A', 'C'])

    def test__doorkeeper_reads_own_harness(self):
        # ui3：部门标题栏的值守栏读本部门（harness）的记录——zcode 的值守不算 wb 部门的
        rec = self.store.agent('C')
        rec['harness'] = 'wb'
        write_json(self.store.agents_dir / 'C.json', rec)
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.update_harness_doorkeeper('zcode', last_patrol=900.0)
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['harness'], d['doorkeeper']) for d in snap['departments']],
                         [('wb', {'registered': False, 'last_patrol': None, 'stale': False,
                                  'breaker': None, 'probe': True}),
                          ('zcode', {'registered': True, 'last_patrol': 900.0, 'stale': False,
                                     'breaker': None, 'probe': True})])

    def test_doorkeeper_only_harness_is_a_department(self):
        # 门部门∪值守：登记了值守、还没有 agent 的 harness 也出一块——machine 取本机、
        # agents 空数组、值守栏照读该部门的登记（registered=True）
        self.store.set_harness_doorkeeper('wb', 'sess_wb')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['harness'], d['machine'], [a['name'] for a in d['agents']])
                          for d in snap['departments']],
                         [('wb', 'ZHUANZ', []), ('zcode', 'ZHUANZ', ['A', 'C'])])
        wb = snap['departments'][0]
        self.assertEqual((wb['name'], wb['renamed'], wb['logo']), ('ZHUANZ', False, None))
        self.assertEqual(wb['doorkeeper'],
                         {'registered': True, 'last_patrol': None, 'stale': False,
                          'breaker': None, 'probe': True})
        self.assertEqual(snap['errors'], [])

    def test_doorkeeper_only_department_is_a_block_even_if_that_harness_has_agents_elsewhere(self):
        # 部门＝某台机器上的一个 harness：本机登记了 wb 的值守、wb 的 agent 都在 171docker 上时，
        # 本机的 wb 是一个真的部门——照样出一块空块（agents 空）。171docker 的 wb 是另一个部门，
        # 本机没有 171docker__wb.json 的登记，它的值守栏按未登记算；本机 wb 那块读到 wb.json
        rec = self.store.agent('C')
        rec.update(harness='wb', machine='171docker')
        write_json(self.store.agents_dir / 'C.json', rec)
        self.store.set_harness_doorkeeper('wb', 'sess_wb')             # 本机的登记：doorkeepers/wb.json
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['harness'], d['machine'], len(d['agents'])) for d in snap['departments']],
                         [('wb', '171docker', 1), ('wb', 'ZHUANZ', 0), ('zcode', 'ZHUANZ', 1)])
        self.assertEqual([(d['harness'], d['machine'], d['doorkeeper']['registered'])
                          for d in snap['departments']],
                         [('wb', '171docker', False), ('wb', 'ZHUANZ', True), ('zcode', 'ZHUANZ', False)])

    def test_unreadable_doorkeeper_files_report_no_department(self):
        # 值守文件读不出或不成（手改过、写一半）：报 'doorkeepers/<文件名>' 进 errors 后跳过，
        # 该 harness 出不了部门块；其余照常
        (self.store.doorkeepers_dir / 'wb.json').write_text('不是 JSON', encoding='utf-8')
        write_json(self.store.doorkeepers_dir / 'worse.json', [1])   # 读得出但不是对象
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['harness'], d['machine']) for d in snap['departments']],
                         [('zcode', 'ZHUANZ')])
        self.assertEqual(sorted(snap['errors']), ['doorkeepers/wb.json', 'doorkeepers/worse.json'])

    def test_departments_are_harness_on_a_machine(self):
        self.store.register('B', 'sid-B', '171docker', '')            # zcode 在另一台机器上
        rec = self.store.agent('C')
        rec['harness'] = 'chatgpt'
        write_json(self.store.agents_dir / 'C.json', rec)
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['harness'], d['machine'], d['name'], d['renamed'], [a['name'] for a in d['agents']])
                          for d in snap['departments']],
                         [('chatgpt', 'ZHUANZ', 'ZHUANZ', False, ['C']),
                          ('zcode', '171docker', '171docker', False, ['B']),
                          ('zcode', 'ZHUANZ', 'ZHUANZ', False, ['A'])])
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')                          # 值守记录按部门存：zcode.json 只算本机 zcode 部门的
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([d['doorkeeper']['registered'] for d in snap['departments']], [False, False, True])

    def test_department_names_come_from_departments_json(self):
        write_json(Path(self._tmp.name) / 'departments.json', {'zcode': {'ZHUANZ': '研发部'}})
        d = ui.snapshot(self.store, ts=1000.0)['departments'][0]
        self.assertEqual((d['harness'], d['machine'], d['name'], d['renamed']),
                         ('zcode', 'ZHUANZ', '研发部', True))

    def test_corrupt_departments_file_shows_default_names(self):
        (Path(self._tmp.name) / 'departments.json').write_text('坏了', encoding='utf-8')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['name'], d['renamed']) for d in snap['departments']], [('ZHUANZ', False)])
        self.assertEqual(snap['errors'], ['departments.json'])

    def test_department_logo_in_snapshot(self):
        rec = self.store.agent('C')
        rec['harness'] = 'a b'                                     # 名字里有别的字符：永远没有 logo
        write_json(self.store.agents_dir / 'C.json', rec)
        self.store.register('B', 'sid-B', 'local', '')
        rec = self.store.agent('B')
        rec['harness'] = 'chatgpt'                                 # 名字合法，但目录里没有它的图
        write_json(self.store.agents_dir / 'B.json', rec)
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(d['harness'], d['logo']) for d in snap['departments']],
                         [('a b', None), ('chatgpt', None), ('zcode', '/logo/zcode.png')])


class _RecordingLock:
    """记录型假锁（次序钉子用）：只实现服务真正调用的 acquire(blocking=False) 与 release，
    带「现在是否持有」的标记与逐次调用记录——回应发出时锁是不是还持有，看的不是时序而是次序。"""

    def __init__(self):
        self.held = False
        self.log = []                       # 逐次记录：('acquire', 是否取到)／('release',)

    def acquire(self, blocking=False):
        got = not self.held
        if got:
            self.held = True
        self.log.append(('acquire', got))
        return got

    def release(self):
        self.held = False
        self.log.append(('release',))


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
        self.assertIn("img-src 'self'", headers['Content-Security-Policy'])
        # 拆分后脚本与样式走本服务的 /static/ 外部文件：CSP 相应收紧，不再有 'unsafe-inline'
        self.assertIn("script-src 'self'", headers['Content-Security-Policy'])
        self.assertIn("style-src 'self'", headers['Content-Security-Policy'])
        self.assertNotIn('unsafe-inline', headers['Content-Security-Policy'])

    def test_logo_route(self):
        status, headers, body = self._get('/logo/zcode.png')
        self.assertEqual((status, headers['Content-Type'], headers['Cache-Control']),
                         (200, 'image/png', 'no-store'))
        self.assertEqual(body, (ui.LOGO_DIR / 'zcode.png').read_bytes())
        for bad in ('/logo/nope.png', '/logo/zcode.txt', '/logo/zcode.png/x', '/logo/..%2Fcli',
                    '/logo/..%2F..%2Fcli.py.png', '/logo/' + 'a' * 65 + '.png', '/logo/a%20b.png',
                    '/logo/', '/logo/.png'):
            self.assertEqual(self._get(bad)[0], 404, msg=bad)
        self.assertEqual(self._get('/logo/zcode.png', {'Host': 'evil.example'})[0], 403)   # Host 照旧先验

    def test_logo_unreadable_is_404(self):
        # 判过"是文件"之后、读之前文件刚好被删了，或者被占用读不出：拿不准一律拒绝，回 404
        with mock.patch.object(Path, 'read_bytes', side_effect=OSError('读不出')):
            self.assertEqual(self._get('/logo/zcode.png')[0], 404)

    def test_static_route(self):
        # 拆分后壳引用的样式与脚本：名字只在 STATIC_TYPES 名单里精确匹配（大小写也算错）才 200，
        # 正文与盘上字节相等；越界名一律 404；Host 照旧先验
        for name, ctype in ui.STATIC_TYPES.items():
            status, headers, body = self._get('/static/' + name)
            self.assertEqual((status, headers['Content-Type'], headers['Cache-Control']),
                             (200, ctype, 'no-store'), msg=name)
            self.assertEqual(body, (ui.STATIC_DIR / name).read_bytes())
        for bad in ('/static/index.html', '/static/nope.js', '/static/ui.css/x', '/static/',
                    '/static/..%2Fui.py', '/static/a%20b.js', '/static/' + 'a' * 65 + '.js',
                    '/static/.js', '/static/Ui.CSS', '/static/App.js'):
            self.assertEqual(self._get(bad)[0], 404, msg=bad)
        self.assertEqual(self._get('/static/ui.css', {'Host': 'evil.example'})[0], 403)   # Host 照旧先验

    def test_static_unreadable_is_404(self):
        # 判过"在名单里"之后、读之前文件刚好被删了，或者被占用读不出：拿不准一律拒绝，回 404
        with mock.patch.object(Path, 'read_bytes', side_effect=OSError('读不出')):
            self.assertEqual(self._get('/static/app.js')[0], 404)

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

    def test_only_listed_get_paths_exist(self):
        auth = {'Authorization': 'Bearer tok123'}
        self.assertEqual(self._post('/api/state', b'', auth)[0], 404)
        self.assertEqual(self._get('/', auth, method='PUT')[0], 405)
        for path in ('/index.html', '/static/index.html', '/data/agents/A.json',
                     '/api/', '/api/state/x', '//'):
            self.assertEqual(self._get(path, auth)[0], 404, msg=path)
        for path in ui.POST_ROUTES:                      # 十五条 POST 路径都不是 GET 路径：GET 一律 404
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

    def _raw_get(self, path, headers):
        """绕开 urllib 发一个 GET：headers 是 [(名字, [值, …]), …]，每个值单独一行头（urllib 发不出重复的头）。
        同名头要发两行必须调两次 putheader：putheader(名字, 值1, 值2) 发出的是一行折叠的头，不是重复的头。"""
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.putrequest('GET', path, skip_host=True, skip_accept_encoding=True)
            for name, values in headers:
                for value in values:
                    conn.putheader(name, value)
            conn.endheaders()
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def test_duplicate_host_and_authorization_headers_rejected(self):
        # 重复的 Host 或 Authorization 头：第一个对了也不放行（拿不准一律拒绝）
        host = ['127.0.0.1:%d' % self.port]
        auth = ['Bearer tok123']
        self.assertEqual(self._raw_get('/api/state', [('Host', host + ['evil.example']),
                                                      ('Authorization', auth)])[0], 403)
        self.assertEqual(self._raw_get('/api/state', [('Host', host),
                                                      ('Authorization', auth + auth)])[0], 403)
        # 各只有一个且都对时这条路照常放行：上面的 403 确实是因为头重复了
        self.assertEqual(self._raw_get('/api/state', [('Host', host), ('Authorization', auth)])[0], 200)

    def test_empty_token_is_refused(self):
        # 空令牌时 "Bearer "（尾随空格）就能通过校验：服务不许用空令牌构造
        self.assertRaises(ValueError, ui.UiServer, self._tmp.name, '')

    def test_run_rejects_out_of_range_and_port_80(self):
        # 越界的端口会从 bind() 抛 OverflowError；80 上浏览器发的 Host 头不带端口号，服务的 Host 校验会拒绝
        # 所有请求。都在起服务之前拦下：只往 stderr 报一行原因，不打印地址、不开浏览器
        for port, reason in ((-1, '65535'), (99999, '65535'), (80, 'Host')):
            with self.subTest(port=port), \
                    mock.patch('link.ui.webbrowser.open') as opened, \
                    mock.patch.object(ui.UiServer, 'serve_forever', side_effect=KeyboardInterrupt):
                # serve_forever 一进去就停：万一校验没了（回归），这条测试是失败，而不是挂在 80 端口上不退出
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(ui.run(self._tmp.name, port=port), 1)
                opened.assert_not_called()
                self.assertEqual(out.getvalue(), '')
                self.assertEqual(err.getvalue().count('\n'), 1, repr(err.getvalue()))
                self.assertIn(reason, err.getvalue())

    def test_port_problem_is_one_rule_for_ui_and_tray(self):
        # link ui 与 link tray 共用这一条：合法是 None；不合法给一句以"错误：--port"开头的原因
        self.assertIsNone(ui.port_problem(0))
        self.assertIsNone(ui.port_problem(8765))
        for port, reason in ((-1, '65535'), (99999, '65535'), ('8765', '65535'), (True, '65535'), (80, 'Host')):
            with self.subTest(port=port):
                problem = ui.port_problem(port)
                self.assertTrue(problem.startswith('错误：--port'), repr(problem))
                self.assertIn(reason, problem)

    def test_run_warns_when_browser_does_not_open(self):
        # 浏览器没打开（返回 False，或抛异常——消息里有换行也只占一行）：往 stderr 留一行、带着地址，
        # 照常服务，退出码仍是 0
        for opened, why in (({'return_value': False}, ''),
                            ({'side_effect': OSError('x')}, '（OSError: x）'),
                            ({'side_effect': OSError('第一行\n第二行')}, '（OSError: 第一行 第二行）')):
            with self.subTest(opened=opened), \
                    mock.patch('link.ui.webbrowser.open', **opened), \
                    mock.patch.object(ui.UiServer, 'serve_forever', side_effect=KeyboardInterrupt):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(ui.run(self._tmp.name), 0)
                url = out.getvalue()[len('link 界面：'):-len('（Ctrl+C 停止）\n')]
                self.assertEqual(err.getvalue().count('\n'), 1, repr(err.getvalue()))
                self.assertEqual(err.getvalue(), '没能自动打开浏览器%s，请手动访问：%s\n' % (why, url))

    def _post(self, path, data=b'', headers=None):
        req = urllib.request.Request(self.base + path, data=data, headers=headers or {}, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def _post_json(self, path, headers):
        status, _h, body = self._post(path, b'', headers)
        return status, json.loads(body.decode('utf-8'))

    def _json_headers(self):
        return {'Authorization': 'Bearer tok123', 'Content-Type': 'application/json'}

    def test_rename_department_through_http(self):
        body = {'harness': 'zcode', 'machine': ops.this_machine(), 'name': '研发部'}
        status, headers, raw = self._post('/api/department/name', json.dumps(body).encode('utf-8'),
                                          self._json_headers())
        self.assertEqual((status, json.loads(raw.decode('utf-8'))),
                         (200, {'ok': True, 'name': '研发部', 'renamed': True}))
        self.assertTrue(headers['Content-Type'].startswith('application/json'))
        self.assertNotIn('Access-Control-Allow-Origin', headers)
        dept = ui.snapshot(self.server.store)['departments'][0]
        self.assertEqual((dept['name'], dept['renamed']), ('研发部', True))
        # 改名不挪动部门的位置：部门按 (harness, machine) 排序，不按显示名
        self.store.register('Zed', 'sid-Zed', 'BOX2', '')
        body['name'] = 'AAA'                      # 按显示名排，它会跑到 BOX2 的前面
        self.assertEqual(self._rename(body)[0], 200)
        self.assertEqual([d['machine'] for d in ui.snapshot(self.server.store)['departments']],
                         sorted(['BOX2', ops.this_machine()]))

    def test_rename_requires_token_and_host(self):
        raw = json.dumps({'harness': 'zcode', 'machine': 'x', 'name': 'y'}).encode('utf-8')
        self.assertEqual(self._post('/api/department/name', raw)[0], 403)
        self.assertEqual(self._post('/api/department/name', raw,
                                    {'Authorization': 'Bearer wrong'})[0], 403)
        self.assertEqual(self._post('/api/department/name', raw,
                                    {**self._json_headers(), 'Host': 'evil.example'})[0], 403)
        self.assertFalse((self.server.store.root / 'departments.json').exists())

    def test_rename_rejects_bad_requests(self):
        ok = {'harness': 'zcode', 'machine': ops.this_machine()}
        self.assertEqual(self._rename({**ok, 'machine': 'NOWHERE', 'name': 'x'})[0], 404)
        self.assertEqual(self._rename({**ok, 'name': 'x' * 41})[0], 400)
        self.assertEqual(self._rename({**ok, 'name': 'a\nb'})[0], 400)
        self.assertEqual(self._rename({**ok, 'name': 5})[0], 400)
        self.assertEqual(self._post('/api/department/name',
                                    json.dumps({**ok, 'name': 'a\ud800b'}).encode('utf-8'),
                                    self._json_headers())[0], 400)             # 孤立的代理项
        self.assertEqual(self._rename(['不是', '对象'])[0], 400)
        raw = json.dumps({**ok, 'name': 'x'}).encode('utf-8')
        self.assertEqual(self._post('/api/department/name', raw,
                                    {'Authorization': 'Bearer tok123',
                                     'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self._post('/api/department/name', b'{', self._json_headers())[0], 400)
        self.assertEqual(self._post('/api/department/name', '"字符串"'.encode('utf-8'),
                                    self._json_headers())[0], 400)
        self.assertEqual(self._post('/api/department/name', b'\xff\xfe', self._json_headers())[0], 400)
        self.assertFalse((self.server.store.root / 'departments.json').exists())   # 全被拒：什么都没写

    def _rename(self, body):
        return self._post('/api/department/name', json.dumps(body).encode('utf-8'), self._json_headers())

    def test_rename_without_content_length_is_rejected(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.putrequest('POST', '/api/department/name')
            conn.putheader('Authorization', 'Bearer tok123')
            conn.putheader('Content-Type', 'application/json')
            conn.putheader('Transfer-Encoding', 'chunked')
            conn.endheaders(message_body=b'10\r\n{"harness": "z"}\r\n0\r\n\r\n')   # 头和体一次发出
            res = conn.getresponse()
            res.read()
            self.assertEqual(res.status, 400)
        finally:
            conn.close()
        self.assertFalse((self.server.store.root / 'departments.json').exists())

    def test_oversized_body_is_drained_so_the_reply_arrives(self):
        # 不读完请求体就关连接，客户端有一定概率收不到回应：连发 30 次都必须拿到 413
        # （体要超过 MAX_BODY=8192：第三期把上限从 4096 提到 8192，放得下一张顶格的表单）
        raw = b'{"name": "' + b'x' * 9000 + b'"}'
        for _ in range(30):
            self.assertEqual(self._post('/api/department/name', raw, self._json_headers())[0], 413)

    def test_post_routes_and_methods(self):
        auth = {'Authorization': 'Bearer tok123'}
        # POST 只认列出的十六条，一条不多、一条不少（跨机器那期加四条 harness 流程路由，连线那期加
        # 两条连线／拆线，熔断那期加一条值守「刷新」）
        self.assertEqual(ui.POST_ROUTES,
                         ('/api/department/name', '/api/router/start', '/api/router/stop',
                          '/api/agent/create', '/api/harness/create', '/api/group/create',
                          '/api/agent/delete', '/api/request/cancel', '/api/request/resend',
                          '/api/harness/delete', '/api/harness/delete/force', '/api/harness/cancel',
                          '/api/harness/retry', '/api/wire/create', '/api/wire/delete',
                          '/api/doorkeeper/probe'))
        self.assertEqual(self._post('/api/state', b'', auth)[0], 404)             # POST 只认列出的路径
        self.assertEqual(self._post('/', b'', auth)[0], 404)
        self.assertEqual(self._post('/api/nope', b'', auth)[0], 404)
        self.assertEqual(self._get('/api/department/name', auth, method='PUT')[0], 405)
        self.assertEqual(self._get('/api/department/name', auth)[0], 404)          # GET 不认 POST 路径
        status, headers, _b = self._get('/api/department/name', auth, method='OPTIONS')
        self.assertEqual(status, 501)                                             # 不实现 OPTIONS
        self.assertNotIn('Access-Control-Allow-Origin', headers)

    def _put(self, path, data):
        req = urllib.request.Request(self.base + path, data=data, method='PUT')
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_put_with_body_is_drained_so_the_405_arrives(self):
        # PUT 带着请求体回 405 时同样要先读完请求体再关连接：连发 30 次都必须拿到 405
        for _ in range(30):
            self.assertEqual(self._put('/api/department/name', b'x' * 5000)[0], 405)

    def test_rename_reports_save_failure(self):
        # departments.json 坏了：写接口自己出错时一律拒绝——500，页面只看到固定的一句，原因在终端留一行，
        # 坏文件原样留着、不留半截文件；文件修好后改名照常
        body = {'harness': 'zcode', 'machine': ops.this_machine(), 'name': '研发部'}
        path = self.server.store.root / 'departments.json'
        broken = '{"zcode": {"ZHUANZ": "研发"'                          # 截断的 JSON
        path.write_text(broken, encoding='utf-8')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status, headers, raw = self._rename(body)
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(raw.decode('utf-8')), {'error': '保存失败，稍后重试'})
        self.assertEqual(headers['Content-Type'], 'application/json; charset=utf-8')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertNotIn('Access-Control-Allow-Origin', headers)
        self.assertEqual(err.getvalue().count('\n'), 1)        # 终端留一行，带着原因
        self.assertIn('Corrupt', err.getvalue())
        self.assertEqual(path.read_text(encoding='utf-8'), broken)                # 原样
        self.assertEqual(list(self.server.store.root.glob('*.tmp')), [])          # 不留半截文件
        path.write_text('{}', encoding='utf-8')                # 操作者把文件修好
        self.assertEqual(self._rename(body)[0], 200)

    def test_rename_reports_known_set_failure(self):
        # known 集合的计算也在统一兜底之内：_agent_records 抛的不只是 OSError（agent 记录嵌套得太深时
        # json.loads 抛 RecursionError），同样回 500 固定正文、原因只打到终端——不能让连接就这么断掉
        body = {'harness': 'zcode', 'machine': ops.this_machine(), 'name': '研发部'}
        err = io.StringIO()
        with mock.patch('link.ui._agent_records', side_effect=RecursionError('嵌套太深')), \
                contextlib.redirect_stderr(err):
            status, headers, raw = self._rename(body)
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(raw.decode('utf-8')), {'error': '保存失败，稍后重试'})
        self.assertEqual(headers['Content-Type'], 'application/json; charset=utf-8')
        self.assertEqual(err.getvalue().count('\n'), 1)        # 终端留一行，带着原因
        self.assertIn('RecursionError', err.getvalue())

    def test_post_route_without_handler_is_404(self):
        # POST_ROUTES 里出现了没有处理函数的路径：要回 404，不能不回应就让连接关掉
        with mock.patch('link.ui.POST_ROUTES', ui.POST_ROUTES + ('/api/nope',)):
            self.assertEqual(self._post('/api/nope', b'', {'Authorization': 'Bearer tok123'})[0], 404)

    def test_router_start_and_stop_routes(self):
        auth = {'Authorization': 'Bearer tok123'}
        with mock.patch('link.ops.start_router', return_value='started') as start:
            self.assertEqual(self._post_json('/api/router/start', auth), (200, {'outcome': 'started'}))
        start.assert_called_once_with(self.server.store)
        with mock.patch('link.ops.stop_router', return_value='stopped') as stop:
            self.assertEqual(self._post_json('/api/router/stop', auth), (200, {'outcome': 'stopped'}))
        stop.assert_called_once_with(self.server.store)

    def test_router_start_outcomes_and_errors(self):
        auth = {'Authorization': 'Bearer tok123'}
        for outcome, expected in (('already_running', (200, {'outcome': 'already_running'})),
                                  ('no_heartbeat', (500, {'error': 'no_heartbeat'}))):
            with self.subTest(outcome=outcome), mock.patch('link.ops.start_router', return_value=outcome), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self._post_json('/api/router/start', auth), expected)
        with mock.patch('link.ops.start_router', side_effect=OSError('起不来')), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self._post_json('/api/router/start', auth), (500, {'error': 'spawn_failed'}))
        self.assertIn('起不来', err.getvalue())

    def test_router_stop_outcomes_and_errors(self):
        auth = {'Authorization': 'Bearer tok123'}
        for outcome, expected in (('stopped', (200, {'outcome': 'stopped'})),
                                  ('not_running', (200, {'outcome': 'not_running'})),
                                  ('still_running', (500, {'error': 'still_running'}))):
            with self.subTest(outcome=outcome), mock.patch('link.ops.stop_router', return_value=outcome):
                self.assertEqual(self._post_json('/api/router/stop', auth), expected)
        with mock.patch('link.ops.stop_router', side_effect=OSError('写不了标记')), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self._post_json('/api/router/stop', auth), (500, {'error': 'stop_failed'}))
        self.assertIn('写不了标记', err.getvalue())

    def _raw_post(self, path, headers=(('Authorization', 'Bearer tok123'),), body=None):
        """绕开 urllib 发一个 POST：可以不带 Content-Length。返回 (状态码, 正文)。"""
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.putrequest('POST', path, skip_host=True, skip_accept_encoding=True)
            conn.putheader('Host', '127.0.0.1:%d' % self.port)
            for name, value in headers:
                conn.putheader(name, value)
            conn.endheaders(message_body=body)
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def test_router_start_refuses_second_start_and_bodies(self):
        auth = {'Authorization': 'Bearer tok123'}
        self.assertTrue(self.server.start_lock.acquire(blocking=False))
        try:
            with mock.patch('link.ops.start_router') as start:
                self.assertEqual(self._post_json('/api/router/start', auth), (409, {'error': 'starting'}))
            start.assert_not_called()
        finally:
            self.server.start_lock.release()
        chunked = (('Authorization', 'Bearer tok123'), ('Transfer-Encoding', 'chunked'))
        for path in ('/api/router/start', '/api/router/stop'):
            with self.subTest(path=path):
                self.assertEqual(self._post(path, b'{}', self._json_headers())[0], 400)   # 带了请求体
                self.assertEqual(self._raw_post(path, chunked, b'0\r\n\r\n')[0], 400)     # 没有长度
        with mock.patch('link.ops.start_router', return_value='started') as start:
            status, body = self._raw_post('/api/router/start')
            self.assertEqual((status, json.loads(body)), (200, {'outcome': 'started'}))
        start.assert_called_once_with(self.server.store)          # 不带 Content-Length 照常放行
        self.assertEqual(self._raw_post('/api/router/start', headers=())[0], 403)   # 没有令牌
        self.assertEqual(self._post('/api/router/stop')[0], 403)

    def test_router_start_without_heartbeat_leaves_a_line(self):
        # 没等到心跳：页面只看到固定的一句，终端留一行、指到 log/router-stderr.log
        err = io.StringIO()
        with mock.patch('link.ops.start_router', return_value='no_heartbeat'), \
                contextlib.redirect_stderr(err):
            status, body = self._post_json('/api/router/start', {'Authorization': 'Bearer tok123'})
        self.assertEqual((status, body), (500, {'error': 'no_heartbeat'}))
        self.assertEqual(err.getvalue().count('\n'), 1)
        self.assertIn('router-stderr.log', err.getvalue())

    def test_router_start_lock_is_released_after_a_failure(self):
        # ops.start_router 抛错之后锁也要放开：留着不放的话，这一次启动失败之后怎么点都是 409
        auth = {'Authorization': 'Bearer tok123'}
        with mock.patch('link.ops.start_router', side_effect=OSError('起不来')), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self._post_json('/api/router/start', auth), (500, {'error': 'spawn_failed'}))
        self.assertTrue(self.server.start_lock.acquire(blocking=False))
        self.server.start_lock.release()

    def _pin_start_lock_replies(self):
        """次序钉子的夹具：把启停锁换成记录型假锁，再给 _Handler._reply（所有回应的出口，_json 也走它）
        包一层——发每次回应之前记下「此刻启停锁是否还被持有」。返回假锁；记录在 self._pinned_replies
        （(状态码, 回应发出时锁是否被持有) 的列表），违约由调用方在请求回来之后断言——包裹层若直接抛，
        服务线程会把连接掐断，客户端反而收不到回应。"""
        lock = _RecordingLock()
        self.server.start_lock = lock
        real_reply = ui._Handler._reply
        self._pinned_replies = replies = []

        def reply(handler, status, body, content_type='text/plain; charset=utf-8', csp=False):
            replies.append((status, lock.held))     # 先记后发：进入这一行时锁必须已经放开
            return real_reply(handler, status, body, content_type, csp)

        patcher = mock.patch.object(ui._Handler, '_reply', reply)
        patcher.start()
        self.addCleanup(patcher.stop)
        return lock

    def test_replies_go_out_after_start_lock_is_released(self):
        # 次序钉子（确定性：只认次序、不认时序）：启停路由（router 的启动）在失败路径上
        # 原先在锁内就把 500 发出去——操作者拿到回应立刻重试（或页面下一轮轮询）会撞上还没放开的锁、
        # 得到一个假的 409 'starting'。每一回发回应之前，锁都必须已经放开；/api/router/stop 不用这把锁，不在钉上。
        lock = self._pin_start_lock_replies()
        auth = {'Authorization': 'Bearer tok123'}
        for name, kwargs, want in (
                ('失败', dict(side_effect=OSError('起不来')), (500, {'error': 'spawn_failed'})),
                ('成功', dict(return_value='started'), (200, {'outcome': 'started'})),
                ('没等到心跳', dict(return_value='no_heartbeat'), (500, {'error': 'no_heartbeat'}))):
            with self.subTest(route='router/start', case=name), \
                    mock.patch('link.ops.start_router', **kwargs), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self._post_json('/api/router/start', auth), want)
        for i, (status, held) in enumerate(self._pinned_replies):
            self.assertFalse(held, '第 %d 条回应（状态码 %s）发出时启停锁还被持有' % (i, status))
        # 三条请求各自恰好取到并放开了锁：不多占、不漏放
        self.assertEqual(lock.log, [('acquire', True), ('release',)] * 3)

    def test_router_posts_report_a_broken_heartbeat_as_a_500(self):
        # 心跳文件坏了：router_alive() 抛的不是 OSError。页面仍要拿到固定的一句，终端留一行原因；
        # 拉起进程与写标记都排在它后面，所以什么都没做
        (self.server.store.root / 'router.heartbeat').write_text('{"pid": 1, "ts": ', encoding='utf-8')   # 截断的 JSON
        auth = {'Authorization': 'Bearer tok123'}
        for path, body in (('/api/router/start', {'error': 'spawn_failed'}),
                           ('/api/router/stop', {'error': 'stop_failed'})):
            with self.subTest(path=path):
                # 同一个坏文件、同一个异常：report_state_error 的去重（连续相同只打一次）会把第二行吞掉，
                # 先清掉它——这里验的是每个端点各自把错误送进终端，去重本身另有测试
                self.server.last_state_error = None
                err = io.StringIO()
                with mock.patch('link.ops.spawn_router') as spawn, contextlib.redirect_stderr(err):
                    self.assertEqual(self._post_json(path, auth), (500, body))
                spawn.assert_not_called()
                self.assertEqual(err.getvalue().count('\n'), 1)
                self.assertIn('JSONDecodeError', err.getvalue())
        self.assertFalse(self.server.store.stop_requested())

    def test_rename_reports_any_save_error_as_a_500(self):
        # save_department_name 抛的任何异常都一样处理（嵌套太深的 departments.json 会让 json.loads 抛 RecursionError）：
        # 页面只看到固定的一句，终端留一行原因
        err = io.StringIO()
        with mock.patch('link.ops.save_department_name', side_effect=RecursionError('嵌套太深')), \
                contextlib.redirect_stderr(err):
            status, _h, raw = self._rename({'harness': 'zcode', 'machine': ops.this_machine(), 'name': '研发部'})
        self.assertEqual((status, json.loads(raw.decode('utf-8'))), (500, {'error': '保存失败，稍后重试'}))
        self.assertEqual(err.getvalue().count('\n'), 1)
        self.assertIn('RecursionError', err.getvalue())

    def test_rename_covers_doorkeeper_only_departments(self):
        # 门部门∪值守（Task 10）：只有值守登记、还没有 agent 的部门也改得名——known 除了 agent 记录
        # 推导的部门，还要并上每个值守登记的部门（本机登记按本机、对面登记按登记文件名拆出的机器）；
        # 不认识的 harness 仍然 404
        self.store.set_harness_doorkeeper('wb', 'sess-wb')
        body = {'harness': 'wb', 'machine': ops.this_machine(), 'name': '值守部'}
        self.assertEqual(self._rename(body)[0], 200)
        dept = [d for d in ui.snapshot(self.server.store)['departments'] if d['harness'] == 'wb'][0]
        self.assertEqual((dept['name'], dept['renamed']), ('值守部', True))
        self.assertEqual(self._rename({'harness': 'nope', 'machine': ops.this_machine(),
                                       'name': 'x'})[0], 404)

    def test_rename_keeps_the_machine_of_a_remote_doorkeeper(self):
        # Task 1 评审带入：对面值守的登记（OFFICE-PC__wb）不再被映射到本机——known 里它是
        # (harness, 登记文件名拆出的机器)，给 ('wb', 'OFFICE-PC') 改名成功；('wb', 本机名)
        # 不在 known 里仍然 404（用 wb 而不是 zcode：夹具里本机 zcode 本来就有 agent A，
        # ('zcode', 本机名) 永远在 known 里，404 断言无从谈起）
        self.store.set_harness_doorkeeper('OFFICE-PC__wb', 'sess-dk-remote')
        self.assertEqual(self._rename({'harness': 'wb', 'machine': 'OFFICE-PC', 'name': '对面部'})[0], 200)
        dept = [d for d in ui.snapshot(self.server.store)['departments'] if d['machine_id'] == 'OFFICE-PC'][0]
        self.assertEqual((dept['name'], dept['renamed']), ('对面部', True))
        self.assertEqual(self._rename({'harness': 'wb', 'machine': ops.this_machine(),
                                       'name': 'x'})[0], 404)

    # ---- 六条写接口（第三期：建 agent/建部门/建群、删 agent、取消与重发请求） ----

    def _write(self, path, body):
        """POST 一个 JSON 对象到写接口，返回 (状态码, 解析后的 JSON)。"""
        status, _h, raw = self._post(path, json.dumps(body).encode('utf-8'), self._json_headers())
        return status, json.loads(raw.decode('utf-8'))

    def test_agent_create_writes_a_pending_request(self):
        self.store.set_harness_doorkeeper('wb', 'sess-wb')
        form = {'harness': 'wb', 'name': 'zhang3', 'desc': '表单里的说明', 'caps_mode': 'manual',
                'caps': [{'name': '查合同', 'desc': '能查合同台账'}]}
        status, headers, raw = self._post('/api/agent/create', json.dumps(form).encode('utf-8'),
                                          self._json_headers())
        rec = json.loads(raw.decode('utf-8'))
        self.assertEqual((status, sorted(rec), rec['ok'], valid_key(rec['id'])),
                         (200, ['id', 'ok'], True, True))
        self.assertTrue(headers['Content-Type'].startswith('application/json'))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        pending = self.server.store.pending_requests()
        self.assertEqual([r['id'] for r in pending], [rec['id']])          # 写进 pending 的就是这一条
        # 部门参数是部门 ID：请求里落 harness 与 machine 两个字段（dept_split('wb')＝('local','wb')）
        self.assertEqual(pending[0], {'kind': 'agent', **form, 'machine': 'local',
                                      'id': rec['id'], 'ts': pending[0]['ts']})

    def test_agent_create_reports_invalid_forms(self):
        self.store.set_harness_doorkeeper('wb', 'sess-wb')
        ok = {'harness': 'wb', 'name': 'zhang3', 'desc': '说明', 'caps_mode': 'auto', 'caps': None}
        for body in ({**ok, 'name': 'A'},                        # 名字被注册占住
                     {**ok, 'harness': 'nope'},                  # 部门没值守
                     {**ok, 'caps_mode': 'both'},                # 能力档不对
                     {**ok, 'caps_mode': 'manual', 'caps': 5}):  # manual 时 caps 不是列表
            with self.subTest(body=body):
                self.assertEqual(self._write('/api/agent/create', body), (400, {'error': '参数不合法'}))
        self.assertEqual(self.server.store.pending_requests(), [])         # 一条都没写

    def test_agent_create_accepts_a_full_size_form(self):
        # MAX_BODY 是 8192：一张顶格的表单（20 项能力、说明 500 字，JSON 约 6KB）要收得下，
        # 不能因为超过旧的 4096 上限把整张表单 413 顶回去
        self.store.set_harness_doorkeeper('wb', 'sess-wb')
        caps = [{'name': 'cap-%02d' % i, 'desc': 'd' * 200} for i in range(20)]
        form = {'harness': 'wb', 'name': 'zhang3', 'desc': 'x' * 500,
                'caps_mode': 'manual', 'caps': caps}
        self.assertGreater(len(json.dumps(form).encode('utf-8')), 4096)
        self.assertLess(len(json.dumps(form).encode('utf-8')), 8192)
        status, rec = self._write('/api/agent/create', form)
        self.assertEqual((status, rec['ok']), (200, True))
        self.assertEqual(len(self.server.store.pending_requests()[0]['caps']), 20)

    def test_agent_create_post_with_project(self):
        # 第四期：表单的可选 project——在注册表里才收得下，不在 400 参数不合法；缺席或空串当没填
        self.store.set_harness_doorkeeper('wb', 'sess-wb')
        self.store.projects_add('link_anything=%s=local' % UUID1)
        self.store.projects_commit()
        form = {'harness': 'wb', 'name': 'zhang3', 'desc': '说明', 'caps_mode': 'auto', 'caps': None}
        # ① 带项目：200，写下的请求记录里 rec['project'] == 'link_anything'
        #（auto 档 caps 不落请求——与 test_auto_mode_ignores_caps 同一条规矩）
        status, rec = self._write('/api/agent/create', {**form, 'project': 'link_anything'})
        pending = self.server.store.pending_requests()
        self.assertEqual((status, rec['ok']), (200, True))
        self.assertEqual([r['id'] for r in pending], [rec['id']])
        self.assertEqual(pending[0], {'kind': 'agent', 'harness': 'wb', 'machine': 'local',
                                      'name': 'zhang3',
                                      'desc': '说明', 'caps_mode': 'auto',
                                      'project': 'link_anything',
                                      'id': rec['id'], 'ts': pending[0]['ts']})
        # ② 项目不在清单里：400 参数不合法，一条都不写（pending 里还是只有 ① 那一条）
        self.assertEqual(self._write('/api/agent/create', {**form, 'name': 'li4', 'project': '不存在'}),
                         (400, {'error': '参数不合法'}))
        self.assertEqual([r['name'] for r in self.server.store.pending_requests()], ['zhang3'])
        # ③ 不带 project 键或给空串：都当没填，记录里没有 project 键
        for body in ({**form, 'name': 'wang5'},                      # 缺席
                     {**form, 'name': 'zhao6', 'project': ''}):      # 空串
            with self.subTest(body=body):
                self.assertEqual(self._write('/api/agent/create', body)[0], 200)
        by_name = {r['name']: r for r in self.server.store.pending_requests()}
        self.assertEqual(sorted(by_name), ['wang5', 'zhang3', 'zhao6'])
        self.assertEqual(by_name['zhang3']['project'], 'link_anything')
        self.assertNotIn('project', by_name['wang5'])
        self.assertNotIn('project', by_name['zhao6'])

    def test_harness_create_route(self):
        # Task 12 重写后的拒绝路径：缺必备键（machine）与 harness 不支持都 400、带具体原因
        # （五条 harness 路由的错误约定——Invalid 不再收成一句固定的「参数不合法」），一条都不写；
        # 200 路径由 TestHarnessRoutes.test_create_new_machine_starts_the_flow 覆盖
        for body, error in (({'harness': 'wb'}, '请求体不是 JSON 对象'),
                            ({'machine': 'local', 'harness': 'wb'}, '暂不支持这种 harness：只支持 zcode'),
                            ({'machine': 'local'}, '请求体不是 JSON 对象')):
            with self.subTest(body=body):
                self.assertEqual(self._write('/api/harness/create', body), (400, {'error': error}))
        self.assertEqual(self.server.store.pending_requests(), [])

    def test_harness_create_rejects_unexpected_field_types(self):
        # F1：host／port／key／harness 的非预期类型（数字、对象、数组）经 ops 的校验回 400
        # 带原因——不要让 TypeError 落成 500
        for body, error in (({'machine': 'new', 'harness': 'zcode', 'host': 5},
                             'ssh 目标只能写 用户@主机、主机名或 ~/.ssh/config 里的别名'),
                            ({'machine': 'new', 'harness': 'zcode', 'host': ['kang@h']},
                             'ssh 目标只能写 用户@主机、主机名或 ~/.ssh/config 里的别名'),
                            ({'machine': 'new', 'harness': 'zcode', 'host': 'kang@h', 'port': '22'},
                             '端口要是 1 到 65535 的整数'),
                            ({'machine': 'new', 'harness': 'zcode', 'host': 'kang@h', 'port': True},
                             '端口要是 1 到 65535 的整数'),
                            ({'machine': 'new', 'harness': 'zcode', 'host': 'kang@h',
                              'key': {'name': 'x'}}, '没有这把密钥'),
                            ({'machine': 'new', 'harness': 'zcode', 'host': 'kang@h', 'key': 5},
                             '没有这把密钥'),
                            ({'machine': 'local', 'harness': 5}, '暂不支持这种 harness：只支持 zcode'),
                            ({'machine': 'local', 'harness': ['zcode']},
                             '暂不支持这种 harness：只支持 zcode')):
            with self.subTest(body=body):
                self.assertEqual(self._write('/api/harness/create', body)[0], 400)
        self.assertEqual(self.server.store.pending_requests(), [])

    def test_harness_delete_route_rejects_unexpected_field_types(self):
        # F1：machine／harness 非字符串经 ops 的目标校验回 400（machine=5 原本会被归一成
        # 本机、误删本机部门——类型不对的第一道就拦下）
        self.store.register('a1', 'sid-a1')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        for body in ({'machine': 5, 'harness': 'zcode'}, {'machine': '../..', 'harness': 'zcode'},
                     {'machine': 'local', 'harness': 5}, {'machine': 'local', 'harness': ['zcode']}):
            with self.subTest(body=body):
                self.assertEqual(self._write('/api/harness/delete', body)[0], 400)
        names = [r['name'] for r in self.server.store.list_agents()]   # 夹具里的 A 原样在：什么都没删
        self.assertEqual([n for n in names if n != 'A'], ['a1'])
        self.assertEqual(self.server.store.pending_requests(), [])

    def test_agent_create_rejects_unexpected_harness_and_machine_types(self):
        # F1：harness／machine 非字符串回那句固定的「参数不合法」400（machine=5 原本会被
        # 归一成本机，对着本机部门写下一条创建请求）
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        form = {'harness': 'zcode', 'name': 'zhang3', 'desc': '说明', 'caps_mode': 'auto',
                'caps': None}
        for body in ({**form, 'harness': 5}, {**form, 'harness': ['zcode']},
                     {**form, 'machine': 5}, {**form, 'machine': ['OFFICE-PC']}):
            with self.subTest(body=body):
                self.assertEqual(self._write('/api/agent/create', body),
                                 (400, {'error': '参数不合法'}))
        self.assertEqual(self.server.store.pending_requests(), [])

    def test_group_create_route(self):
        self.store.register('B', 'sid-B', 'local', '')
        # 成员没注册：404 没有这个 agent，一条边、一条 topo 事件都不落
        self.assertEqual(self._write('/api/group/create', {'members': ['A', 'ghost']}),
                         (404, {'error': '没有这个 agent'}))
        self.assertEqual(list(self.server.store.edges_dir.glob('*.json')), [])
        # 去重后不足两人：400 参数不合法
        self.assertEqual(self._write('/api/group/create', {'members': ['A', 'A']}),
                         (400, {'error': '参数不合法'}))
        # 成功：成员去重排序、两两双向落边＋一条 topo 事件
        self.assertEqual(self._write('/api/group/create', {'members': ['B', 'A', 'B']}),
                         (200, {'ok': True, 'members': ['A', 'B'], 'pairs': 1}))
        self.assertEqual(sorted(p.name for p in self.server.store.edges_dir.glob('*.json')),
                         ['A__B.json', 'B__A.json'])
        self.assertEqual([read_json(p)['names'] for p in self.server.store.pending('topo')], [['A', 'B']])

    def test_wire_routes(self):
        self.store.register('B', 'sid-B', 'local', '')
        # 请求体缺 a／b：400（与建群缺 members 同一句）
        self.assertEqual(self._write('/api/wire/create', {'a': 'A'}),
                         (400, {'error': '请求体不是 JSON 对象'}))
        # 同一个名字、不是字符串、空串：400 参数不合法，什么都不落
        for body in ({'a': 'A', 'b': 'A'}, {'a': 5, 'b': 'B'}, {'a': 'A', 'b': ''}):
            with self.subTest(body=body):
                self.assertEqual(self._write('/api/wire/create', body), (400, {'error': '参数不合法'}))
        # 没注册：404，一条边、一条 topo 都不落
        for path in ('/api/wire/create', '/api/wire/delete'):
            with self.subTest(path=path):
                self.assertEqual(self._write(path, {'a': 'A', 'b': 'ghost'}),
                                 (404, {'error': '没有这个 agent'}))
        self.assertEqual(list(self.server.store.edges_dir.glob('*.json')), [])
        self.assertEqual(self.server.store.pending('topo'), [])
        # 连线：两个方向都落边
        self.assertEqual(self._write('/api/wire/create', {'a': 'A', 'b': 'B'}),
                         (200, {'ok': True, 'from': 'A', 'to': 'B'}))
        self.assertEqual(sorted(p.name for p in self.server.store.edges_dir.glob('*.json')),
                         ['A__B.json', 'B__A.json'])
        # 拆线：两条边都删；边不在也照回 200（幂等）
        self.assertEqual(self._write('/api/wire/delete', {'a': 'A', 'b': 'B'}),
                         (200, {'ok': True, 'from': 'A', 'to': 'B'}))
        self.assertEqual(list(self.server.store.edges_dir.glob('*.json')), [])
        self.assertEqual(self._write('/api/wire/delete', {'a': 'A', 'b': 'B'}),
                         (200, {'ok': True, 'from': 'A', 'to': 'B'}))

    def test_agent_delete_route(self):
        status, rec = self._write('/api/agent/delete', {'name': 'A'})
        self.assertEqual((status, rec), (200, {'ok': True, 'name': 'A', 'session_id': 'sid-A',
                                               'leftovers': []}))
        self.assertFalse((self.server.store.agents_dir / 'A.json').exists())   # 盘上的身份文件没了
        # 归档请求留下来（交给值守去归档 ZCode 会话）
        self.assertEqual([(r['kind'], r['name'], r['session_id'])
                          for r in self.server.store.pending_requests()],
                         [('archive', 'A', 'sid-A')])
        # 没这个 agent：404
        self.assertEqual(self._write('/api/agent/delete', {'name': 'ghost'}),
                         (404, {'error': '没有这个 agent'}))

    def test_request_cancel_route(self):
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': '张三'})
        # 没这个请求：404
        self.assertEqual(self._write('/api/request/cancel', {'id': 'nope'}),
                         (404, {'error': '没有这个请求'}))
        # pending 里的一条：取消成功，文件没了
        self.assertEqual(self._write('/api/request/cancel', {'id': rec['id']}),
                         (200, {'ok': True, 'archived': None}))
        self.assertEqual(self.server.store.pending_requests(), [])
        # claimed 里的一条同样取消得掉（值守已认领、还没执行）
        other = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': '李四'})
        self.store.claim_requests('zcode')
        self.assertEqual(self._write('/api/request/cancel', {'id': other['id']}),
                         (200, {'ok': True, 'archived': None}))
        self.assertEqual(self.server.store.claimed_requests(), [])
        # 编号不是字符串：按没有这条请求回 404，不拿去拼路径
        self.assertEqual(self._write('/api/request/cancel', {'id': 5}),
                         (404, {'error': '没有这个请求'}))
        # 已经建出来的会话：取消时顺手写一条归档请求，回执里带会话 ID
        third = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': '王五'})
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / 'sess-new.json', {'ts': now(), 'request': third['id']})
        self.assertEqual(self._write('/api/request/cancel', {'id': third['id']}),
                         (200, {'ok': True, 'archived': 'sess-new'}))
        [areq] = self.store.pending_requests()
        self.assertEqual((areq['kind'], areq['session_id']), ('archive', 'sess-new'))
        # 没有建出来的会话：回执里 archived 是 None
        fourth = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': '赵六'})
        self.assertEqual(self._write('/api/request/cancel', {'id': fourth['id']}),
                         (200, {'ok': True, 'archived': None}))

    def test_request_resend_route(self):
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': '张三'})
        # 还在 pending（没被认领过）：不在 claimed，404，文件不动
        self.assertEqual(self._write('/api/request/resend', {'id': rec['id']}),
                         (404, {'error': '没有这个请求'}))
        self.assertEqual(len(self.server.store.pending_requests()), 1)
        # 认领进 claimed 之后：挑回 pending
        self.store.claim_requests('zcode')
        self.assertEqual(self._write('/api/request/resend', {'id': rec['id']}), (200, {'ok': True}))
        self.assertEqual([r['id'] for r in self.server.store.pending_requests()], [rec['id']])
        self.assertEqual(self.server.store.claimed_requests(), [])
        # 没这个请求与编号不是字符串：都是 404
        for rid in ('nope', 5):
            with self.subTest(rid=rid):
                self.assertEqual(self._write('/api/request/resend', {'id': rid}),
                                 (404, {'error': '没有这个请求'}))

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
        # harness 不合法（路径穿越一类）：valid_key 这道闸在拼 doorkeepers/<dept>.json 之前拦下，
        # 当没有这个值守——数据根一个文件都不许多出
        before = sorted(p.name for p in self.store.doorkeepers_dir.iterdir())
        self.assertEqual(self._write('/api/doorkeeper/probe',
                                     {'harness': '../../x', 'machine': ops.this_machine()}),
                         (404, {'error': '没有这个值守'}))
        self.assertEqual(sorted(p.name for p in self.store.doorkeepers_dir.iterdir()), before)

    def test_write_routes_require_all_fields(self):
        # 请求体是 JSON 对象、但缺了接口要的字段：400（与体不是对象同一句），不进 ops
        ok = {'harness': 'wb', 'name': 'zhang3', 'desc': '说明', 'caps_mode': 'auto', 'caps': None}
        for key in ('harness', 'name', 'desc', 'caps_mode', 'caps'):
            with self.subTest(key=key):
                body = {k: v for k, v in ok.items() if k != key}
                self.assertEqual(self._write('/api/agent/create', body),
                                 (400, {'error': '请求体不是 JSON 对象'}))
        # create 的两个必备键也逐一核一遍（F6）
        ok_create = {'machine': 'local', 'harness': 'zcode'}
        for key in ('machine', 'harness'):
            with self.subTest(key=key):
                body = {k: v for k, v in ok_create.items() if k != key}
                self.assertEqual(self._write('/api/harness/create', body),
                                 (400, {'error': '请求体不是 JSON 对象'}))
        for path in ('/api/harness/create', '/api/group/create', '/api/agent/delete',
                     '/api/request/cancel', '/api/request/resend',
                     '/api/harness/delete', '/api/harness/delete/force',
                     '/api/harness/cancel', '/api/harness/retry',
                     '/api/wire/create', '/api/wire/delete', '/api/doorkeeper/probe'):
            with self.subTest(path=path):
                self.assertEqual(self._write(path, {}), (400, {'error': '请求体不是 JSON 对象'}))
        self.assertEqual(self.server.store.pending_requests(), [])

    def test_write_routes_share_the_defense_lines(self):
        # 写接口（旧的六条加跨机器那期的四条 harness 流程路由，连线那期再加两条）与改名同一条防线：
        # 错令牌 403、错 Host 403、超大体 413、非 JSON 415、体不是对象 400
        raw = json.dumps({'harness': 'wb'}).encode('utf-8')
        for path in ('/api/agent/create', '/api/harness/create', '/api/group/create',
                     '/api/agent/delete', '/api/request/cancel', '/api/request/resend',
                     '/api/harness/delete', '/api/harness/delete/force',
                     '/api/harness/cancel', '/api/harness/retry',
                     '/api/wire/create', '/api/wire/delete', '/api/doorkeeper/probe'):
            with self.subTest(path=path):
                self.assertEqual(self._post(path, raw)[0], 403)                          # 没带令牌
                self.assertEqual(self._post(path, raw, {'Authorization': 'Bearer wrong'})[0], 403)
                self.assertEqual(self._post(path, raw, {**self._json_headers(),
                                                        'Host': 'evil.example'})[0], 403)
                self.assertEqual(self._post(path, b'x' * 9000, self._json_headers())[0], 413)
                self.assertEqual(self._post(path, raw, {'Authorization': 'Bearer tok123',
                                                        'Content-Type': 'text/plain'})[0], 415)
                self.assertEqual(self._post(path, b'[1, 2]', self._json_headers())[0], 400)  # 体不是对象
        self.assertEqual(self.server.store.pending_requests(), [])       # 全被拒：什么都没写

    def test_write_routes_report_ops_failures_as_a_500(self):
        # 处理函数里 ops/store 抛的任何异常：500 固定的一句，原因经 report_state_error 在终端留一行
        #（body 带 machine：缺必备键在进 ops 之前就 400 了，压不到这里的兜底）
        err = io.StringIO()
        with mock.patch('link.ops.request_harness', side_effect=RecursionError('嵌套太深')), \
                contextlib.redirect_stderr(err):
            status, rec = self._write('/api/harness/create', {'machine': 'local', 'harness': 'wb'})
        self.assertEqual((status, rec), (500, {'error': '处理失败，稍后重试'}))
        self.assertEqual(err.getvalue().count('\n'), 1)
        self.assertIn('RecursionError', err.getvalue())


class _FakeSocket:
    """_drain_left 用的假 connection：gettimeout 给回当前的超时，settimeout 记下每次收到的值。"""

    def __init__(self, timeout=None):
        self.timeout = timeout
        self.timeouts = []                 # settimeout 收到的值，按调用顺序

    def gettimeout(self):
        return self.timeout

    def settimeout(self, value):
        self.timeouts.append(value)
        self.timeout = value


class _FakeReader:
    """_drain_left 用的假 rfile：数据按脚本（可迭代）一份一份地到——字节就是读到的，异常就地抛；脚本走完就是对端关了。
    read1 每次只收一份（真 read1 每次至多向套接字读一次，对端慢慢发时循环才守得住总时长），read 凑够字节数才停
    （真 read 是这样：对端不停手就一直读）。sizes 记下每次读取被要的字节数，got 记下每次读到的。"""

    def __init__(self, script):
        self.script = iter(script)
        self.pending = b''                 # 到了、还没被读走的字节
        self.sizes = []                    # 每次读取被要的字节数
        self.got = []                      # 每次读到的字节（读到对端关了的那次 b'' 不算）

    def _take(self, size):
        self.sizes.append(size)
        while not self.pending:
            try:
                chunk = next(self.script)
            except StopIteration:
                return b''                 # 对端关了
            if isinstance(chunk, Exception):
                raise chunk
            self.pending = chunk
        got, self.pending = self.pending[:size], self.pending[size:]
        self.got.append(got)
        return got

    def read(self, size):
        got = b''
        while len(got) < size:
            chunk = self._take(size - len(got))
            if not chunk:
                break
            got += chunk
        return got

    def read1(self, size):
        return self._take(size)


class _FakeClock:
    """假的 time.monotonic：现在几点由测试拨（patch 到 link.ui.time.monotonic 上）。"""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


def _slow_sender(clock, pace=0.05):
    """对端每 pace 秒发 1 字节、不停手：单次读永远等得到数据，不会超时。
    排空若跟着它一直读，读满 2000 份之后由这里打断——测试是失败，不是挂死。"""
    for _ in range(2000):
        yield b'x'
        clock.now += pace
    raise AssertionError('排空没有在时限内停住')


class TestDrainLeft(unittest.TestCase):
    """_drain_left 的硬边界：假套接字加假时钟，不真读也不真睡。真实连接上的表现见 _ServerTest 的两条排空用例。
    close_connection 的断言是防御性不变量：服务按 HTTP/1.0 一问一答即关，那句置真现在没有作用；留着它，将来升级
    HTTP/1.1 时带残余请求体的连接也不会被复用。"""

    def _handler(self, raw_headers, script=(), timeout=None):
        """绕过 __init__ 造一个 _Handler，只带 _read_body 与 _drain_left 用到的几样：头（原样的字节，按服务同样的方式
        解析）、connection、rfile；还没读过请求体（_body_read 为 0），close_connection 先置假。生产里到不了长连接
        （服务按 HTTP/1.0 一问一答即关），先置假再断言排空把它变真，测的是防御性不变量。
        返回 (handler, 假 connection, 假 rfile)。"""
        handler = object.__new__(ui._Handler)
        handler.headers = http.client.parse_headers(io.BytesIO(raw_headers))
        handler._body_read = 0
        handler.connection = conn = _FakeSocket(timeout)
        handler.rfile = rfile = _FakeReader(script)
        handler.close_connection = False
        return handler, conn, rfile

    def test_drain_touches_no_socket_when_nothing_is_left(self):
        # 没声明请求体、长度是 0、_read_body 已经读完：不设超时、不读任何字节，旗标也不动
        for name, raw in (('没有 Content-Length', b'\r\n'), ('长度是 0', b'Content-Length: 0\r\n\r\n')):
            with self.subTest(name=name):
                handler, conn, rfile = self._handler(raw)
                handler._drain_left()
                self.assertEqual((conn.timeouts, rfile.sizes), ([], []))
                self.assertFalse(handler.close_connection)
        handler, conn, rfile = self._handler(b'Content-Length: 7\r\n\r\n', script=[b'{"a":1}'])
        self.assertEqual(handler._read_body(), (b'{"a":1}', 7, None))
        handler._drain_left()
        self.assertEqual((conn.timeouts, rfile.sizes), ([], [7]))       # 只有 _read_body 那一次读
        self.assertFalse(handler.close_connection)

    def test_drain_reads_the_rest_and_restores_the_timeout(self):
        for original in (None, 7.5):
            with self.subTest(original=original):
                handler, conn, rfile = self._handler(b'Content-Length: 50\r\n\r\n', [b'x' * 50], timeout=original)
                handler._drain_left()
                self.assertEqual(rfile.sizes, [50])                      # 只读剩下的那 50 字节
                self.assertEqual(len(conn.timeouts), 2)                  # 读之前设，读完恢复
                self.assertGreater(conn.timeouts[0], 0)
                self.assertLessEqual(conn.timeouts[0], ui.DRAIN_SECONDS)
                self.assertEqual(conn.timeout, original)
                self.assertFalse(handler.close_connection)               # 读完了：旗标不动
        # 'too_large'：_read_body 读了 DRAIN_MAX，排空只再读声明里超出的那一段
        handler, conn, rfile = self._handler(b'Content-Length: 100000\r\n\r\n', [b'x' * 40000, b'x' * 60000])
        self.assertEqual(handler._read_body(), (None, 100000, 'too_large'))
        handler._drain_left()
        # 排空只要剩下的 34464；加上 _read_body 读的，声明的 100000 字节都读完了
        self.assertEqual((rfile.sizes[-1], sum(map(len, rfile.got))), (34464, 100000))
        self.assertEqual(conn.timeout, None)
        self.assertFalse(handler.close_connection)

    def test_drain_restores_the_timeout_after_a_read_error(self):
        for error in (TimeoutError('读超时'), ConnectionResetError('对端断了')):
            with self.subTest(error=type(error).__name__):
                handler, conn, _rfile = self._handler(b'Content-Length: 50\r\n\r\n', [error], timeout=7.5)
                handler._drain_left()                                     # 错被吞掉，不外抛
                self.assertEqual(len(conn.timeouts), 2)
                self.assertEqual(conn.timeout, 7.5)                      # 恢复成原值
                self.assertTrue(handler.close_connection)                # 一个字节都没读到：旗标要置真

    def test_drain_stops_at_the_time_limit_against_an_endless_sender(self):
        clock = _FakeClock()
        handler, conn, rfile = self._handler(b'Content-Length: 1000000000\r\n\r\n', _slow_sender(clock))
        with mock.patch('link.ui.time.monotonic', clock):
            handler._drain_left()
        # 在时限内停住（多出的 0.05 是最后那次读等到数据用的时间），而且是读了几轮才停的
        self.assertLessEqual(clock.now - 1000.0, ui.DRAIN_SECONDS + 0.05)
        self.assertGreater(len(rfile.sizes), 1)
        self.assertEqual(conn.timeout, None)
        self.assertTrue(handler.close_connection)

    def test_drain_closes_the_connection_when_bytes_are_left(self):
        # 排空结束时还有没读的请求体就得把 close_connection 置真：服务按 HTTP/1.0 一问一答即关，这现在没有作用——
        # 防御性不变量，将来升级 HTTP/1.1 时带残余请求体的连接不被复用
        cases = (('长度不明，对端发了一点就关', b'Transfer-Encoding: chunked\r\n\r\n', [b'5\r\nhello\r\n']),
                 ('Content-Length 重复，按长度不明算', b'Content-Length: 5\r\nContent-Length: 5\r\n\r\n', [b'abcde']),
                 ('声明的没发完，对端就关了', b'Content-Length: 50\r\n\r\n', [b'x' * 20]))
        for name, raw, script in cases:
            with self.subTest(name=name):
                handler, conn, rfile = self._handler(raw, script)
                handler._drain_left()
                self.assertEqual(b''.join(rfile.got), b''.join(script))   # 对端发的都读走了，读到对端关才停
                self.assertEqual(conn.timeout, None)
                self.assertTrue(handler.close_connection)
        # 声明的比 DRAIN_MAX 多、对端也发得起：读满 DRAIN_MAX 就停，不跟着对端一直读；没读完，旗标照样置真
        handler, conn, rfile = self._handler(b'Content-Length: 100000\r\n\r\n', [b'x' * 8192] * 20)
        handler._drain_left()
        self.assertEqual((len(rfile.got), sum(map(len, rfile.got))), (8, ui.DRAIN_MAX))
        self.assertEqual(conn.timeout, None)
        self.assertTrue(handler.close_connection)


class TestPage(unittest.TestCase):
    # 页面拆分后（2026-12-03）：壳＋样式＋七个脚本拼起来当"页面全文"钉字符串——钉子语义与单文件时代一致
    JS_FILES = ('app.js', 'contacts.js', 'workflow.js', 'forms.js', 'wire.js', 'boot.js')

    def setUp(self):
        parts = [ui.INDEX.read_text(encoding='utf-8'),
                 (ui.STATIC_DIR / 'ui.css').read_text(encoding='utf-8')]
        parts += [(ui.STATIC_DIR / name).read_text(encoding='utf-8') for name in self.JS_FILES]
        self.html = '\n'.join(parts)

    def test_page_refs_only_local_static_files(self):
        # 拆分后页面引用自己的样式与脚本：src/href 恰好是 /static/ 名单里的文件、文件真实存在、服务端名单
        # 与壳对得上（壳里多写一个、名单里少一个都是坏引用）；外部 URL、@import、cdn 照旧一律禁止
        refs = re.findall(r'(?:src|href)\s*=\s*["\']([^"\']+)["\']', self.html)
        allowed = {'/static/ui.css'} | {'/static/' + n for n in self.JS_FILES}
        self.assertEqual(set(refs), allowed)   # 引用的恰好是名单里的文件：不多一个、不少一个
        self.assertEqual(set(ui.STATIC_TYPES), {'ui.css'} | set(self.JS_FILES))   # 服务端名单与壳对得上
        for ref in refs:
            self.assertTrue((ui.STATIC_DIR / ref[len('/static/'):]).is_file(), msg=ref)
        for needle in ('@import', 'url(http', 'cdn.'):
            self.assertNotIn(needle, self.html.lower())

    def test_page_files_stay_under_800_lines(self):
        # 用户给拆分定的硬约束（2026-12-03）：每个静态文件不超过 799 行
        for path in [ui.INDEX, ui.STATIC_DIR / 'ui.css'] + [ui.STATIC_DIR / n for n in self.JS_FILES]:
            self.assertLess(len(path.read_text(encoding='utf-8').splitlines()), 800, msg=str(path))

    def test_page_keeps_data_as_text(self):
        for needle in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval('):
            self.assertNotIn(needle, self.html)

    def test_page_posts_through_the_one_request_function(self):
        self.assertEqual(self.html.count('fetch('), 1)
        for needle in ('/api/department/name', "method: 'POST'"):
            self.assertIn(needle, self.html)
        self.assertIn('isComposing', self.html)   # 改名框：输入法组合中的回车不当提交

    def test_page_remembers_collapsed_departments_in_the_browser(self):
        self.assertIn("'link_collapsed'", self.html)
        self.assertIn('aria-expanded', self.html)
        for needle in ('dept-toggle', 'dept-rename', 'dept-edit', 'dept-logo'):
            self.assertIn(needle, self.html)

    def test_page_closes_modal_only_when_press_started_on_backdrop(self):
        # 验收发现（2026-12-02）：在输入框里按下、拖选文字、在遮罩上松开——浏览器把 click 派发到
        # 两者的公共祖先（遮罩），若只看 click 落点就当成"点遮罩＝取消"，表单会凭空关闭。
        # 关闭必须同时要求按下也在遮罩上（mousedown 记下的标记）
        self.assertIn("modalEl.addEventListener('mousedown'", self.html)
        self.assertIn('modalDownOnBackdrop', self.html)

    def test_page_fetches_only_known_api_paths(self):
        # fetch 仍然只有一处（全走 request()，自动带 Authorization 头）；页面里出现的每条 /api/ 路径
        # 都对得上白名单——多写一个字母也算打错路。第三期把 GET 轮询扩成轮询＋六条写接口，
        # 跨机器那期页面再添四条 harness 流程路由（删、强删、取消、重试）；连线那期添两条
        # 接线路由（连线、拆线）
        self.assertEqual(self.html.count('fetch('), 1)
        allowed = {'/api/state', '/api/department/name', '/api/router/start', '/api/router/stop',
                   '/api/agent/create', '/api/harness/create', '/api/group/create',
                   '/api/agent/delete', '/api/request/cancel', '/api/request/resend',
                   '/api/harness/delete', '/api/harness/delete/force', '/api/harness/cancel',
                   '/api/harness/retry', '/api/wire/create', '/api/wire/delete',
                   '/api/doorkeeper/probe'}
        hits = set(re.findall(r'/api/[A-Za-z0-9/_-]+', self.html))
        self.assertTrue(hits)                     # 数得出目标：页面确实指着这些路发请求
        self.assertEqual(hits - allowed, set())   # 每一个都在白名单内
        for path in ('/api/agent/create', '/api/harness/create', '/api/group/create',
                     '/api/agent/delete', '/api/request/cancel', '/api/request/resend',
                     '/api/harness/delete', '/api/harness/delete/force', '/api/harness/cancel',
                     '/api/harness/retry', '/api/wire/create', '/api/wire/delete',
                     '/api/doorkeeper/probe'):
            self.assertIn(path, self.html, msg=path)    # 写接口页面上都有
        self.assertIn('POLL_MS = 2000', self.html)      # 2 秒一轮；验收"5 秒内出现"靠它
        for needle in ('sessionStorage', 'Authorization', 'document.hidden', 'token='):
            self.assertIn(needle, self.html)

    def test_page_has_harness_menu_forms_and_dialogs(self):
        # 跨机器那期（Task 13）的页面契约：⋯ 菜单两项、新建 harness 表单（机器下拉、密钥、
        # 本机已有 zcode 的红字）、进度与删除对话框（那段话＋复制＋兜底）、横带行与虚框行
        for needle in ('新建 harness', '另一台电脑', '新建一把', '本机已有 zcode，要先删除才能新建',
                       '复制这段话', '守护会话不在了，直接删记录', '删除 harness', '状态…',
                       '建 harness：', '连接中', '请校时', 'state.harness_flows', 'state.machines',
                       '本 ZCode 的 ssh 项目源', '例如 171docker'):
            self.assertIn(needle, self.html, msg=needle)
        self.assertNotIn('新建部门', self.html)

    def test_page_has_the_write_forms_and_double_confirm(self):
        # 三张表单的入口文案：部门块上的"添加成员"、通讯录底部的"新建 harness"、工作流页的"新建工作流"
        for needle in ('添加成员', '新建 harness', '新建工作流', '手填', '自动', '仓库代言人',
                       '名字=说明', '这会把这些成员并成一个', '删除'):
            self.assertIn(needle, self.html, msg=needle)
        self.assertGreaterEqual(self.html.count('isComposing'), 2)   # 改名框与弹层表单都带 IME 守卫
        self.assertRegex(self.html, r"confirm\('删除")               # 删除是危险动作：原生 confirm 二次确认

    def test_page_requests_strip_and_ghost_rows(self):
        # 操作横带与幽灵行都从快照 requests 派生：kind 文案、两态芯片、取消与重发；
        # harness 流程另从 harness_flows 派生横带行与虚框部门行（Task 13），前缀「建 harness」
        for needle in ('进行中的操作', '创建 agent', '建 harness', '归档会话', '待值守', '已交值守',
                       '取消', '重发', 'state.requests', 'ghost'):
            self.assertIn(needle, self.html, msg=needle)

    def test_page_op_row_actions_guard_inflight_per_row(self):
        # 横带上每行的取消/重发带在途守卫：该行已有动作在途时忽略再点（双击不出第二条 404 提示）；
        # 标记落在行元素上，快照重画换掉这行后自然清零
        for needle in ("async function requestAction(path, id, row)",
                       'row.dataset.busy', 'delete row.dataset.busy',
                       "requestAction('/api/request/cancel', req.id, row)",
                       "requestAction('/api/request/resend', req.id, row)"):
            self.assertIn(needle, self.html, msg=needle)

    def test_page_has_two_tabs_and_a_workflow_view(self):
        # 第五期建了三页签，桥移除后是两个（通讯录｜工作流）；群聊那一节改名工作流——列表 #flows、
        # 右栏 #pane-workflow；会话记录只滤掉 link 的欢迎信与通知（bounce／rejection／代答照旧显示）
        for needle in ('id="tab-contacts"', 'id="tab-workflow"', '>工作流</button>',
                       'id="flows"', 'id="pane-workflow"', 'id="flow-messages"', 'id="flow-canvas"',
                       "HIDDEN_KINDS = new Set(['welcome', 'notice'])", 'function visibleMessages(',
                       'function flowEntries(', 'function renderFlows(', 'function renderFlowDetail(',
                       '两两互接成一个工作流；已在工作流里的成员会一起并进来', '建工作流至少要两名成员',
                       ' 人工作流：', '所在的工作流：', '更早的消息没有显示'):
            self.assertIn(needle, self.html, msg=needle)
        for gone in ('群聊', 'tab-groups', 'pane-group', 'new-group', 'group-messages'):
            self.assertNotIn(gone, self.html, msg=gone)       # 改名要改干净：页面上不再有"群聊"

    def test_page_draws_the_diagram_with_three_arrow_states(self):
        # 第五期：排布图是页面里现画的 SVG（createElementNS，不拼 HTML）；箭头三种样子由 class 切换；
        # 亮 3 秒、只给 10 秒内的新消息——两个常数钉在这里，验收的"3 秒后暗成留痕"对着它
        for needle in ('createElementNS(SVG_NS, tag)', 'dg-arrow', 'dg-box', 'dg-packet', '.dg-arrow.lit', '.dg-arrow.trail',
                       'LIT_MS = 3000', 'FRESH_S = 10', 'function diagramLayout(', 'function arrowEnds(',
                       'function buildDiagram(', 'function wireShift(', 'function trailKeys(', 'function lightArrow(',
                       'function applyArrowStates(',
                       "m.from === 'link' || state.now - m.ts >= FRESH_S"):
            self.assertIn(needle, self.html, msg=needle)

    def test_page_modal_enter_leaves_buttons_alone(self):
        # 弹层表单的回车提交不抢按钮的活：焦点在取消/提交按钮上按 Enter 走按钮原生行为（click）
        self.assertIn("event.target.tagName !== 'TEXTAREA'", self.html)
        self.assertIn("event.target.tagName !== 'BUTTON'", self.html)

    def test_page_copy_uses_full_width_commas(self):
        # 中文语境用全角逗号：抽查"进行中的操作"一带——含中文的字符串字面量里不许混进半角逗号
        bad = [literal for literal in re.findall(r"'([^'\n]*)'", self.html)
               if re.search(r'[\u4e00-\u9fff]', literal) and ',' in literal]
        self.assertEqual(bad, [])

    def test_router_status_is_a_button_that_asks_before_stopping(self):
        self.assertRegex(self.html, r'<button[^>]*id="router"')
        self.assertIn("confirm('停止 router？')", self.html)
        for needle in ('/api/router/start', '/api/router/stop', '正在启动 router', '正在停止 router', '点击启动'):
            self.assertIn(needle, self.html)

    def test_page_shows_the_doorkeeper_breaker_and_refreshes_through_the_one_post(self):
        # 熔断那期：标题芯片、原因两行、本机部门的「刷新」——都走页面唯一的那个 post()
        for needle in ("chip('stuck', '模型故障')", "'模型故障：' + dk.breaker.reason", "'已暂停派活 '",
                       "post('/api/doorkeeper/probe'", '已安排：下一轮巡检（1 分钟内）放一条试探',
                       'function breakerSig(b)', 'function probeDoorkeeper(d, btn)', 'probeDoorkeeper(d, probe)'):
            self.assertIn(needle, self.html, msg=needle)


class TestHarnessSnapshot(_SnapshotTest):
    """快照的 harness 新字段（Task 12）：machines（连过的机器）、harness_flows（在建与在删的
    流程）、部门的 machine_id／sync／projects、顶层的 clock_warn；requests 不再包含两类
    harness 请求（它们走 harness_flows）。"""

    def test_machines_departments_and_flows(self):
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        write_json(self.store.machines_dir / 'OFFICE-PC' / 'projects.json', {'projects': [
            {'title': '对面项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2',
             'source_server_id': 'local'}]})
        self.store.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='zcode')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        rec = self.store.write_request({'kind': 'harness', 'machine': 'local', 'harness': 'zcode',
                                        # 直接写一条本机的建 harness 请求（夹具里本机已有 agent，走校验会被拒）
                                        'token': 'tok', 'host': None, 'step': 'paste', 'note': ''})
        with mock.patch('link.remote.hook_paths', return_value=('C:/py/python.exe', 'C:/l/cli.py')):
            snap = ui.snapshot(self.store)
        self.assertEqual(snap['machines'], [{
            'machine': 'OFFICE-PC', 'host': 'kang@office-pc', 'port': None, 'phase': 'awaiting_password',
            'kind': None, 'sync': 'none', 'reason': None, 'last_sync': None, 'clock_offset': 0.0}])
        by_machine = {d['machine_id']: d for d in snap['departments']}
        self.assertEqual(by_machine['OFFICE-PC']['projects'], ['对面项目'])
        self.assertEqual(by_machine['OFFICE-PC']['sync'],
                         {'state': 'none', 'reason': None, 'last_sync': None, 'clock_offset': 0.0})
        self.assertIsNone(by_machine['local']['sync'])
        [flow] = snap['harness_flows']
        self.assertEqual((flow['id'], flow['kind'], flow['machine'], flow['harness']),
                         (rec['id'], 'harness', 'local', 'zcode'))
        self.assertEqual(flow['steps'], [{'key': 'paste', 'state': 'now', 'note': ''},
                                         {'key': 'join', 'state': 'todo', 'note': ''}])
        self.assertIn('doorkeeper-join --machine local', flow['text'])
        self.assertEqual(snap['requests'], [])            # harness 请求走 harness_flows，不进 requests
        self.assertEqual(snap['clock_warn'], sync.CLOCK_WARN)   # 页面判「请校时」用这个数，不把常数抄进页面

    def test_remote_create_flow_shows_five_steps_and_failure(self):
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        self.store.update_request(rec['id'], step='deploy', failed='deploy', note='对面没找到 3.10 以上的 Python')
        [flow] = ui.snapshot(self.store)['harness_flows']
        self.assertEqual([s['key'] for s in flow['steps']], ['key', 'deploy', 'sync', 'paste', 'join'])
        self.assertEqual([s['state'] for s in flow['steps']], ['done', 'failed', 'todo', 'todo', 'todo'])
        self.assertIsNone(flow['text'])                   # 失败了不再贴开场白

    def test_snapshot_carries_pubkey_names_for_the_create_form(self):
        # R36：新建表单的密钥下拉——快照顶层 pubkeys 只是 ~/.ssh/*.pub 的文件名（去掉 .pub），
        # 没有密钥内容；读数 patch 掉，测试不碰这台机器真实的 ~/.ssh
        with mock.patch('link.remote.pubkey_choices', return_value=['id_ed25519']):
            snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(snap['pubkeys'], ['id_ed25519'])

    def test_remote_doorkeeper_stale_corrects_for_clock_offset(self):
        # R38：对面部门的登记是对面写的正本，巡检章按对面时钟盖——失联判定把那台机器记录里
        # 的 clock_offset（中心 − 对面）补上再比；last_patrol 照原值下发（页面的相对时间自己
        # 补差，不能双重修正）。对面时钟慢 700 秒、其实 30 秒前刚巡检：不补差会误判失联
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        self.store.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='zcode')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        self.store.update_harness_doorkeeper('OFFICE-PC__zcode', last_patrol=1000.0 - 730)
        machines.update_sync(self.store, 'OFFICE-PC', sync='online', last_sync=1000.0 - 3,
                             clock_offset=700.0)
        [d] = [d for d in ui.snapshot(self.store, ts=1000.0)['departments']
               if d['machine_id'] == 'OFFICE-PC']
        self.assertFalse(d['doorkeeper']['stale'])
        self.assertEqual(d['doorkeeper']['last_patrol'], 1000.0 - 730)   # 原值，不双重修正
        # 反方向：对面时钟快 1200 秒、其实半小时前——补差后判失联（不补差会漏判）
        self.store.update_harness_doorkeeper('OFFICE-PC__zcode', last_patrol=1000.0 - 500)
        machines.update_sync(self.store, 'OFFICE-PC', clock_offset=-1200.0)
        [d] = [d for d in ui.snapshot(self.store, ts=1000.0)['departments']
               if d['machine_id'] == 'OFFICE-PC']
        self.assertTrue(d['doorkeeper']['stale'])


class TestAnomalySnapshot(_SnapshotTest):
    """快照把部门账带出来（Task 6）：agent 多一个 anomaly 键（没有就是 None），requests 每行
    多 failed／failed_ts（没有就是 None）——前端据此显示红芯片与原因行。"""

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
        self.assertEqual([r for r in state['requests'] if r['id'] == 'r9'][0]['failed_ts'], 1000.0)

    def test_request_without_failure_has_null_failed(self):
        # 同一份快照里既有记了账的请求行、也有没记账的：没记账的那两列都是 None
        write_json(self.store.requests_dir / 'claimed' / 'r0.json',
                   {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
                    'name': 'n', 'id': 'r0', 'ts': 900.0})
        rec = {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
               'name': 'n', 'id': 'r9', 'ts': 900.0}
        write_json(self.store.requests_dir / 'claimed' / 'r9.json', rec)
        dept = anomaly.dept_of(rec)
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        anomaly.record(self.store, dept, 'r9', 'request', 'applog', '套餐／额度用尽：x', 1000.0)
        state = ui.snapshot(self.store, ts=1001.0)
        by_id = {r['id']: r for r in state['requests']}
        self.assertIsNone(by_id['r0']['failed'])
        self.assertIsNone(by_id['r0']['failed_ts'])
        self.assertEqual(by_id['r9']['failed'], '套餐／额度用尽：x')

    def test_non_finite_ledger_ts_never_breaks_the_page(self):
        # 手改坏的账里 ts 是 NaN／Infinity：快照必须照常组装、照常发得成严格 JSON——/api/state
        # 用 allow_nan=False，一个坏账把 ValueError 抛出来就是整页 500（本任务绑定约束禁止的事）。
        # 这样的账不是可用时刻，按不成形丢掉（anomaly 侧已收紧；即便漏过来，下面还有第二道）
        rec = {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
               'name': 'n', 'id': 'r9', 'ts': 900.0}
        write_json(self.store.requests_dir / 'claimed' / 'r9.json', rec)
        dept = anomaly.dept_of(rec)
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        write_json(self.store.doorkeepers_dir / (dept + '.json'),
                   {'session_id': 'sess_dk', 'failed': {
                       'A': {'kind': 'agent', 'source': 'applog', 'reason': 'x', 'ts': float('nan')},
                       'C': {'kind': 'agent', 'source': 'applog', 'reason': 'y', 'ts': float('inf')},
                       'r9': {'kind': 'request', 'source': 'applog', 'reason': 'z', 'ts': float('nan')}}})
        state = ui.snapshot(self.store, ts=1001.0)
        json.dumps(state, allow_nan=False)              # 核心断言：这一句抛了就是整页 500
        agent = [a for d in state['departments'] for a in d['agents'] if a['name'] == 'A'][0]
        self.assertIsNone(agent['anomaly'])             # 不成形的账不显示
        self.assertIsNone([r for r in state['requests'] if r['id'] == 'r9'][0]['failed'])

    def test_ledger_ts_is_pinned_before_it_reaches_the_page(self):
        # 第二道：账的 ts 到了快照这一层也照本文件自己的规矩走 _time_or_none——即便上游哪天把
        # 非有限的时刻放进来（这里直接塞给 detect 模拟），下发出去的也是 None，不是 NaN
        rec = {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
               'name': 'n', 'id': 'r9', 'ts': 900.0}
        write_json(self.store.requests_dir / 'claimed' / 'r9.json', rec)
        led = {'agent': {'A': {'text': 'x', 'ts': float('nan'), 'kind': 'agent', 'source': 'applog'}},
               'request': {'r9': {'text': 'y', 'ts': float('inf'), 'kind': 'request',
                                  'source': 'applog'}}}
        with mock.patch('link.ui.anomaly.detect', return_value=led):
            state = ui.snapshot(self.store, ts=1001.0)
        agent = [a for d in state['departments'] for a in d['agents'] if a['name'] == 'A'][0]
        self.assertIsNone(agent['anomaly']['ts'])       # 形状不变（text 还在），只有时刻被钉住
        self.assertEqual(agent['anomaly']['text'], 'x')
        self.assertIsNone([r for r in state['requests'] if r['id'] == 'r9'][0]['failed_ts'])
        self.assertEqual([r for r in state['requests'] if r['id'] == 'r9'][0]['failed'], 'y')
        json.dumps(state, allow_nan=False)

    def test_broken_ledger_read_keeps_the_page_alive(self):
        # 账读崩了（detect 外抛）：只报 'anomaly' 进 errors，agent 的 anomaly 与请求的 failed
        # 按"没有账"下发，整份快照照常出、照常发得成严格 JSON
        rec = {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
               'name': 'n', 'id': 'r9', 'ts': 900.0}
        write_json(self.store.requests_dir / 'claimed' / 'r9.json', rec)
        with mock.patch('link.ui.anomaly.detect', side_effect=RuntimeError('boom')):
            state = ui.snapshot(self.store, ts=1001.0)
        self.assertIn('anomaly', state['errors'])
        agent = [a for d in state['departments'] for a in d['agents'] if a['name'] == 'A'][0]
        self.assertIsNone(agent['anomaly'])
        self.assertIsNone([r for r in state['requests'] if r['id'] == 'r9'][0]['failed'])
        json.dumps(state, allow_nan=False)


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


class TestHarnessRoutes(_ServerTest):
    """五条 harness 路由（Task 12）：新建（重写）、删除、强删、取消、重试——错误约定是
    缺键 400 固定句、Invalid 400 带原因、NotFound／编号找不到 404、登记没删成 409。"""

    def setUp(self):
        super().setUp()
        for name in ('start_create', 'start_delete_watch'):
            patcher = mock.patch('link.flows.' + name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def test_create_local_refused_when_local_zcode_exists(self):
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        self.assertEqual(self._write('/api/harness/create', {'machine': 'local', 'harness': 'zcode'}),
                         (400, {'error': '本机已有 zcode，要先删除才能新建'}))

    def test_create_new_machine_starts_the_flow(self):
        status, body = self._write('/api/harness/create', {
            'machine': 'new', 'harness': 'zcode', 'host': 'kang@office-pc', 'port': 2222})
        self.assertEqual(status, 200)
        rec = self.store.request_any(body['id'])
        self.assertEqual((rec['machine'], rec['host'], rec['port'], rec['step']),
                         (None, 'kang@office-pc', 2222, 'key'))
        self.assertEqual(rec['kind'], 'harness')          # 写进 pending 的就是这条建 harness 请求
        # 服务端传它自己的 Store 实例（与 self.store 同一个临时目录、两个对象，见 _ServerTest）
        self.start_create.assert_called_once_with(self.server.store, body['id'])

    def test_create_known_machine_takes_host_from_record(self):
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc', port=2200)
        status, body = self._write('/api/harness/create', {
            'machine': 'new', 'machine_id': 'OFFICE-PC', 'harness': 'zcode'})
        rec = self.store.request_any(body['id'])
        self.assertEqual((status, rec['machine'], rec['host'], rec['port']), (200, 'OFFICE-PC', 'kang@office-pc', 2200))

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

    def test_create_key_must_exist_and_new_means_link_key(self):
        ssh = remote.ssh_dir()
        with mock.patch('link.remote.pubkey_choices', return_value=['id_ed25519']):
            status, body = self._write('/api/harness/create', {
                'machine': 'new', 'harness': 'zcode', 'host': 'h', 'key': 'nope'})
            self.assertEqual((status, body['error']), (400, '没有这把密钥'))
            _status, body = self._write('/api/harness/create', {
                'machine': 'new', 'harness': 'zcode', 'host': 'h', 'key': 'new'})
            self.assertEqual(self.store.request_any(body['id'])['key'], (ssh / 'link_ed25519').as_posix())
            ops.harness_cancel(self.store, body['id'])        # 新机器同一时刻只许一个在途
            _status, body = self._write('/api/harness/create', {
                'machine': 'new', 'harness': 'zcode', 'host': 'h', 'key': 'id_ed25519'})
            self.assertEqual(self.store.request_any(body['id'])['key'], (ssh / 'id_ed25519').as_posix())

    def test_delete_force_cancel_retry(self):
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        status, body = self._write('/api/harness/delete', {'machine': 'local', 'harness': 'zcode'})
        self.assertEqual((status, self.store.pending_requests()[0]['kind']), (200, 'harness-delete'))
        self.start_delete_watch.assert_called_once_with(self.server.store, body['id'])
        self.assertEqual(self._write('/api/harness/delete', {'machine': 'local', 'harness': 'zcode'}),
                         # R35：同部门的删除已在途
                         (400, {'error': '这个 harness 的删除已经在进行中'}))
        self.assertEqual(self._write('/api/harness/delete/force', {'id': 'no-such'}), (404, {'error': '没有这个请求'}))
        with mock.patch.object(Store, 'clear_harness_doorkeeper', return_value=False):
            # R34：登记被占着没删成（patch 类：服务端有自己的 Store 实例）
            self.assertEqual(self._write('/api/harness/delete/force', {'id': body['id']}),
                             (409, {'error': '守护会话的登记没删掉（文件被占用），稍后再试'}))
        self.assertIsNotNone(self.store.request_any(body['id']))                  # 请求留在原地
        self.assertEqual(self._write('/api/harness/delete/force', {'id': body['id']}), (200, {'ok': True}))
        self.assertEqual(self._write('/api/harness/delete/force', {'id': body['id']}), (404, {'error': '没有这个请求'}))
        rec = self.store.write_request({'kind': 'harness', 'machine': 'local', 'harness': 'zcode',
                                        # 绕开"本机已有 zcode"的校验：夹具里本来就有本机 agent
                                        'token': 't', 'host': None, 'step': 'paste', 'note': ''})
        self.assertEqual(self._write('/api/harness/cancel', {'id': rec['id']}), (200, {'ok': True}))
        self.assertEqual(self._write('/api/harness/retry', {'id': rec['id']})[0], 404)


class TestLogoAsset(unittest.TestCase):

    def test_zcode_logo_is_a_small_64px_png(self):
        data = (ui.LOGO_DIR / 'zcode.png').read_bytes()
        self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual(struct.unpack('>II', data[16:24]), (64, 64))
        self.assertLess(len(data), 16384)


def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


class TestMessagesFiles(_SnapshotTest):
    """快照里的取件单、进度与失败原因（设计 §5.11）：坏类型钉成安全形状，一条坏消息不拖垮整份快照。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def entry(self, sha, **override):
        item = {'sha': sha, 'name': 'qr.png', 'size': 24, 'type': 'image/png'}
        item.update(override)
        return item

    def snap_msgs(self, ts=1000.0):
        snap = ui.snapshot(self.store, ts=ts)
        [group] = snap['groups']
        return {m['id']: m for m in group['messages']}

    def test_delivered_message_carries_the_manifest(self):
        sha = _sha_of(self.PNG)
        self.store.deliver('C', msg('m1', 'A', '二维码在附件里', 100.0,
                                    files=[self.entry(sha)]))
        got = self.snap_msgs()['m1']
        self.assertEqual(got['files'], [{'name': 'qr.png', 'size': 24, 'type': 'image/png'}])
        self.assertIsNone(got['transit'])
        self.assertIsNone(got['failed'])

    def test_bad_manifests_are_pinned_to_safe_shapes(self):
        sha = _sha_of(self.PNG)
        self.store.deliver('C', msg('m1', 'A', 'x', 100.0, files=[self.entry(sha, size='24')]))
        self.store.deliver('C', msg('m2', 'A', 'x', 101.0, files='junk'))
        self.store.deliver('C', msg('m3', 'A', 'x', 102.0))
        got = self.snap_msgs()
        self.assertEqual(got['m1']['files'], [{'name': 'qr.png', 'size': 0, 'type': 'image/png'}])
        self.assertEqual(got['m2']['files'], [])
        self.assertEqual(got['m3']['files'], [])

    def test_held_message_shows_the_waiting_target_and_progress(self):
        self.store.register('R', 'sid-R', 'OFFICE-PC', '在对面')          # 等文件的目标得是群成员
        self.store.add_edge('A', 'R')
        sha = _sha_of(self.PNG)
        held = {'msg': msg('m1', 'A', '给对面的', 100.0, files=[self.entry(sha)]),
                'ts': 100.0, 'from_machine': 'local', 'targets': {},
                'failed': {}, 'failed_ts': 100.0}
        self.store.deliver('C', dict(held['msg'], id='copy'))   # 让 A、C 成群（暂存的目标在对面）
        held['targets']['R'] = {'machine': 'OFFICE-PC', 'got': []}
        write_json(self.store.root / 'holding' / 'msgs' / 'm1.json', held)
        write_json(self.store.root / 'holding' / 'progress.json',
                   {'OFFICE-PC/' + sha: {'size': 24, 'done': 10, 'dir': 'push', 'since': 100.0}})
        got = self.snap_msgs()['m1']
        self.assertEqual(got['to'], ['R'])
        self.assertEqual(got['transit'], {'done': 10, 'total': 24})
        self.assertIsNone(got['failed'])

    def test_failed_message_shows_the_reason_and_no_progress(self):
        self.store.register('R', 'sid-R', 'OFFICE-PC', '在对面')          # 失败也要让人看见：R 得在群里
        self.store.add_edge('A', 'R')
        held = {'msg': msg('m1', 'A', '给对面的', 100.0, files=[self.entry(_sha_of(self.PNG))]),
                'ts': 100.0, 'from_machine': 'local', 'targets': {}, 'failed': {},
                'failed_ts': 100.0}
        held['targets'] = {}
        held['failed'] = {'R': '附件没送到 R：那台电脑的磁盘空间不够'}
        write_json(self.store.root / 'holding' / 'msgs' / 'm1.json', held)
        self.store.deliver('C', msg('copy', 'A', '给本机的', 101.0))
        got = self.snap_msgs()['m1']
        self.assertEqual(got['failed'], '附件没送到 R：那台电脑的磁盘空间不够')
        self.assertIsNone(got['transit'])
        self.assertEqual(got['to'], ['R'])

    def test_corrupted_holding_record_does_not_take_down_the_snapshot(self):
        self.store.register('R', 'sid-R', 'OFFICE-PC', '在对面')          # 失败也要让人看见：R 得在群里
        self.store.add_edge('A', 'R')
        held = {'msg': msg('m1', 'A', '给对面的', 100.0, files=[self.entry(_sha_of(self.PNG))]),
                'ts': 100.0, 'from_machine': 'local', 'targets': 5,       # 手改坏：targets 不是字典
                'failed': {'R': 5}, 'failed_ts': 100.0}
        write_json(self.store.root / 'holding' / 'msgs' / 'm1.json', held)
        got = self.snap_msgs()['m1']
        self.assertEqual(got['to'], ['R'])          # 坏 targets 按没有算，失败的目标仍在 to 里
        self.assertIsNone(got['transit'])
        self.assertIsNone(got['failed'])            # 非字符串的原因跳过：不炸整份快照

    def test_local_targets_that_already_have_the_file_do_not_count(self):
        sha = self.put_blob()
        held = {'msg': msg('m1', 'A', '给本机的', 100.0, files=[self.entry(sha)]),
                'ts': 100.0, 'from_machine': 'local', 'targets': {'C': {'machine': 'local', 'got': []}},
                'failed': {}}
        write_json(self.store.root / 'holding' / 'msgs' / 'm1.json', held)
        got = self.snap_msgs()['m1']
        self.assertIsNone(got['transit'])       # 本机文件库里就有：不欠传送

    def test_pull_progress_is_counted_under_the_sender_machine(self):
        self.store.register('R', 'sid-R', 'OFFICE-PC', '在对面')
        self.store.add_edge('A', 'R')
        # 取（pull）那段记在发件人机器名下（plan 的 Job('pull', 发件人机器, …)）：对面发文件给本机时
        # 目标的 machine 是 local，进度得按发件人那台查——不然界面上永远「传输中 0 B」
        held = {'msg': msg('m1', 'A', '给对面的', 100.0, files=[self.entry(_sha_of(self.PNG))]),
                'ts': 100.0, 'from_machine': 'OFFICE-PC',
                'targets': {'C': {'machine': 'local', 'got': []}}, 'failed': {}}
        write_json(self.store.root / 'holding' / 'msgs' / 'm1.json', held)
        write_json(self.store.root / 'holding' / 'progress.json',
                   {'OFFICE-PC/' + _sha_of(self.PNG): {'size': 24, 'done': 10, 'dir': 'pull', 'since': 100.0}})
        got = self.snap_msgs()['m1']
        self.assertEqual(got['transit'], {'done': 10, 'total': 24})

    def test_pull_progress_also_for_a_remote_target(self):
        self.store.register('R', 'sid-R', 'OFFICE-PC', '在对面')
        self.store.register('Q', 'sid-Q', 'OTHER-PC', '在另一台')
        self.store.add_edge('A', 'R')
        self.store.add_edge('A', 'Q')
        # 两台对面之间先取再送：取的那段同样记在发件人机器名下
        held = {'msg': msg('m1', 'A', '转交', 100.0, files=[self.entry(_sha_of(self.PNG))]),
                'ts': 100.0, 'from_machine': 'OFFICE-PC',
                'targets': {'Q': {'machine': 'OTHER-PC', 'got': []}}, 'failed': {}}
        write_json(self.store.root / 'holding' / 'msgs' / 'm1.json', held)
        write_json(self.store.root / 'holding' / 'progress.json',
                   {'OFFICE-PC/' + _sha_of(self.PNG): {'size': 24, 'done': 10, 'dir': 'pull', 'since': 100.0}})
        got = self.snap_msgs()['m1']
        self.assertEqual(got['transit'], {'done': 10, 'total': 24})

    def put_blob(self):
        from link import blobs
        folder = blobs.dir_of(self.store)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _sha_of(self.PNG)).write_bytes(self.PNG)
        return _sha_of(self.PNG)


if __name__ == '__main__':
    unittest.main()
