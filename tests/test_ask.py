"""ask.py 测试：能力项、清单、提问与回答的路由、等待与再取；对照《按需提问设计.md》第 9 节单元测试 1–10。"""
import json
import unittest
from pathlib import Path
from unittest import mock

from link import ask
from link.ported import write_json
from link.router import run_once
from tests.test_cli import _CliTestBase


class _AskTest(_CliTestBase):
    """A 与 B、C 双向接着；B 声明“查合同”，C 声明“翻译”；D 只注册、不接线。"""

    def setUp(self):
        super().setUp()
        store = self.store
        store.register('A', 'sid-A', 'local', '提问方')
        store.register('B', 'sid-B', 'local', '回答合同')
        store.register('C', 'sid-C', 'local', '回答翻译')
        store.register('D', 'sid-D', 'local', '没接线')
        store.add_edge('A', 'B')
        store.add_edge('A', 'C')
        store.set_caps('B', [{'name': '查合同', 'desc': '能查合同台账'}])
        store.set_caps('C', [{'name': '翻译', 'desc': '法文互译'}])

    def _files(self, name):
        return sorted(p.name for p in self.store.inbox_dir(name).glob('*.json'))


class TestCaps(_AskTest):

    def test_set_caps_roundtrip_and_delete(self):
        path = self.store.caps_dir / 'B.json'
        self.assertTrue(path.exists())
        self.assertEqual(self.store.caps('B'), [{'name': '查合同', 'desc': '能查合同台账'}])
        self.assertEqual(sorted(self.store.all_caps()), ['B', 'C'])
        self.store.set_caps('B', [])
        self.assertFalse(path.exists())
        self.assertEqual(self.store.caps('B'), [])
        self.assertEqual(self.store.caps('没这个人'), [])

    def test_caps_survive_heartbeat(self):
        # agent 记录被心跳不持锁地读改写：能力项不放进去才不会被覆盖
        self.store.heartbeat('B')
        self.store.touch_poll('B')
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['查合同'])
        self.assertNotIn('caps', self.store.agent('B'))

    def test_enqueue_caps_and_reclaim(self):
        req = self.store.enqueue_caps('B', 'sid-B', [('审预算', '能审预算')], ['查合同'])
        self.assertEqual((req['kind'], req['name'], req['session_id']), ('caps', 'B', 'sid-B'))
        self.assertEqual(req['add'], [{'name': '审预算', 'desc': '能审预算'}])
        self.assertEqual(req['remove'], ['查合同'])
        pending = self.store.pending('caps')
        self.assertEqual([p.name for p in pending], [req['id'] + '.json'])
        self.assertEqual(self.store.claim(pending[0]), req)
        self.assertEqual(self.store.reclaim_processing(), 1)
        self.assertEqual([p.name for p in self.store.pending('caps')], [req['id'] + '.json'])

    def test_valid_cap_name(self):
        for good in ('查合同', 'a-b_1', 'x', '文' * 40):
            self.assertTrue(ask.valid_cap_name(good), good)
        for bad in ('', '-开头', 'a b', 'a,b', 'a"b', "a'b", 'a=b', 'a.b', 'a/b', '文' * 41, None, 5):
            self.assertFalse(ask.valid_cap_name(bad), bad)

    def test_parse_cap_and_change(self):
        self.assertEqual(ask.parse_cap('查合同=能查=台账'), ('查合同', '能查=台账'))
        self.assertEqual(ask.parse_cap(' 名 = 说 明 '), ('名', '说 明'))
        for bad in ('查合同', '=说明', '名字=', '', None):
            self.assertIsNone(ask.parse_cap(bad), bad)
        self.assertEqual(ask.parse_caps_change([' 名 = 说 明 ', '乙=说明二'], ['丙', '丙', ' 名 ']),
                         ([('名', '说 明'), ('乙', '说明二')], ['丙', '名']))
        for adds, removes, word in ((['没有等号'], [], '名字=说明'), (['-坏=说明'], [], '不合法'),
                                    (['名='], [], '说明'), (['名=' + '长' * 201], [], '200'),
                                    ([], ['-坏'], '不合法')):
            with self.assertRaises(ValueError) as cm:
                ask.parse_caps_change(adds, removes)
            self.assertIn(word, str(cm.exception))

    def _req(self, name, sid, add=(), remove=()):
        return self.store.enqueue_caps(name, sid, list(add), list(remove))

    def test_process_caps_add_update_remove_with_receipt(self):
        req = self._req('B', 'sid-B', add=[('审预算', '能审预算')], remove=['查合同'])
        ask.process_caps(req, self.store)
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['审预算'])
        got = self.store.poll_inbox('B')
        self.assertEqual([(m['kind'], m['id'], m['from']) for m in got],
                         [('notice', 'caps-' + req['id'], 'link')])
        self.assertIn('能力已更新', got[0]['body'])
        self.assertIn('审预算', got[0]['body'])
        ask.process_caps(req, self.store)                      # 崩溃重放：结果不变
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['审预算'])

    def test_process_caps_rejects_taken_name_atomically(self):
        req = self._req('C', 'sid-C', add=[('校对', '能校对'), ('查合同', '想占用')])
        ask.process_caps(req, self.store)
        self.assertEqual([c['name'] for c in self.store.caps('C')], ['翻译'])    # 整条被拒
        got = self.store.poll_inbox('C')
        self.assertEqual(got[0]['id'], 'caps-' + req['id'])
        self.assertIn('被拒', got[0]['body'])
        self.assertIn('已被占用：查合同', got[0]['body'])
        self.assertNotIn('B', got[0]['body'])                   # 不告诉它占用者是谁

    def test_process_caps_treats_orphan_as_occupied(self):
        write_json(self.store.caps_dir / 'Z.json',
                   {'name': 'Z', 'caps': [{'name': '占位', 'desc': '孤儿'}], 'ts': 1})
        req = self._req('A', 'sid-A', add=[('占位', '想用')])
        ask.process_caps(req, self.store)
        self.assertEqual(self.store.caps('A'), [])
        self.assertIn('已被占用：占位', self.store.poll_inbox('A')[0]['body'])

    def test_process_caps_rejects_invalid_and_over_limit(self):
        bad = self._req('B', 'sid-B', add=[('-坏名', '说明'), ('好名', '')])
        ask.process_caps(bad, self.store)
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['查合同'])
        self.assertIn('被拒', self.store.poll_inbox('B')[0]['body'])
        many = self._req('B', 'sid-B', add=[('能力%d' % i, '说明') for i in range(20)])
        ask.process_caps(many, self.store)                     # 已有 1 项，再加 20 项 = 21
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['查合同'])
        self.assertIn('20', self.store.poll_inbox('B')[0]['body'])

    def test_process_caps_wrong_session_or_unknown_agent_spools(self):
        for name, sid in (('B', 'sid-别的'), ('没这个人', 'sid-x')):
            ask.process_caps(self._req(name, sid, add=[('审预算', '能审预算')]), self.store)
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['查合同'])
        for sid in ('sid-别的', 'sid-x'):
            self.assertEqual(self.store.poll_spool(sid)[0]['kind'], 'rejection')
        self.assertEqual(self.store.poll_inbox('B'), [])


class TestCapsCli(_AskTest):

    def test_caps_mine_lists_own(self):
        rc, out, _ = self._run(['caps', '--mine'], sid='sid-B')
        self.assertEqual(rc, 0)
        self.assertIn('查合同', out)
        self.assertIn('能查合同台账', out)
        self.assertNotIn('翻译', out)

    def test_caps_add_enqueues_and_warns_router_down(self):
        rc, out, _ = self._run(['caps', '--add', '审预算=能审预算', '--remove', '查合同'], sid='sid-B')
        self.assertEqual(rc, 0)
        self.assertIn('已入队', out)
        self.assertIn('不在线', out)
        req = json.loads(self.store.pending('caps')[0].read_text(encoding='utf-8'))
        self.assertEqual((req['name'], req['add'], req['remove']),
                         ('B', [{'name': '审预算', 'desc': '能审预算'}], ['查合同']))
        run_once(self.store)
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['审预算'])

    def test_caps_requires_session_and_registration(self):
        self.assertEqual(self._run(['caps', '--mine'], sid=None)[0], 1)
        self.assertEqual(self._run(['caps', '--mine'], sid='sid-ghost')[0], 1)
        self.assertEqual(self._run(['caps', '--add', 'x=y'], sid='sid-ghost')[0], 1)
        self.assertEqual(self.store.pending('caps'), [])

    def test_caps_add_rejects_malformed_locally(self):
        rc, out, err = self._run(['caps', '--add', '没有等号', '--add', '好=说明'], sid='sid-B')
        self.assertEqual(rc, 1)
        self.assertIn('名字=说明', err)
        self.assertEqual(self.store.pending('caps'), [])         # 整条不入队
