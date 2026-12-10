"""ask.py 测试：能力项、清单、提问与回答的路由、等待与再取；对照《2026-11-30-link-anything-on-demand-ask-design.md》第 9 节单元测试 1–10。"""
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from link import ask, blobs, store, transfer, wake
from link.cli import render
from link.ported import now, write_json
from link.router import maybe_sweep, run_once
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

    def _asked(self, caps=('查合同', '翻译'), body='问题', ask_id='q1', subs=None):
        """替 A 发起一次提问；编号钉死，便于断言。"""
        subs = subs or ['s%d' % i for i in range(len(caps))]
        with mock.patch.object(ask, 'new_id', side_effect=[ask_id] + subs):
            return ask.start_ask(self.store, 'A', list(caps), body)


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

    def _unreadable(self, filename):
        """让 link.store.read_json 对这一个能力项文件抛 PermissionError（重试完仍被别的进程占着），其余文件照常。"""
        real = store.read_json
        target = self.store.caps_dir / filename

        def read_json(path, default=None):
            if Path(path) == target:
                raise PermissionError(13, '被别的进程占着')
            return real(path, default)

        return mock.patch.object(store, 'read_json', side_effect=read_json)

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
        self.assertIn('已被占用：“查合同”', got[0]['body'])
        self.assertNotIn('B', got[0]['body'])                   # 不告诉它占用者是谁

    def test_process_caps_treats_orphan_as_occupied(self):
        write_json(self.store.caps_dir / 'Z.json',
                   {'name': 'Z', 'caps': [{'name': '占位', 'desc': '孤儿'}], 'ts': 1})
        req = self._req('A', 'sid-A', add=[('占位', '想用')])
        ask.process_caps(req, self.store)
        self.assertEqual(self.store.caps('A'), [])
        self.assertIn('已被占用：“占位”', self.store.poll_inbox('A')[0]['body'])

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

    # ---- router 严格读能力项文件：有文件却读不出、或不成形，整条拒绝、不写任何文件 ----

    def test_process_caps_rejects_when_own_file_unreadable(self):
        # 自己的文件读不出时若当成“没有能力项”，原来声明的能力项就被这次改写抹掉了
        req = self._req('B', 'sid-B', add=[('审预算', '能审预算')])
        with self._unreadable('B.json'):
            ask.process_caps(req, self.store)
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['查合同'])
        self.assertIn('被拒', self.store.poll_inbox('B')[0]['body'])

    def test_process_caps_rejects_when_another_file_unreadable(self):
        # B 的文件读不出时若跳过它，C 就能把“查合同”再声明一遍，重名从此留在盘上
        before = (self.store.caps_dir / 'B.json').read_bytes()
        req = self._req('C', 'sid-C', add=[('查合同', '想占用')])
        with self._unreadable('B.json'):
            ask.process_caps(req, self.store)
        self.assertEqual([c['name'] for c in self.store.caps('C')], ['翻译'])
        got = self.store.poll_inbox('C')
        self.assertEqual(got[0]['id'], 'caps-' + req['id'])
        self.assertIn('被拒', got[0]['body'])
        self.assertNotIn('B', got[0]['body'])                   # 原因里不点任何文件、agent 或路径
        self.assertEqual((self.store.caps_dir / 'B.json').read_bytes(), before)

    def test_process_caps_rejects_on_malformed_file(self):
        # 某一项不是带名字的对象：既不当它不存在，也不抛出去；纯移除的请求同样被拒
        write_json(self.store.caps_dir / 'Z.json', {'name': 'Z', 'caps': ['不是字典'], 'ts': 1})
        for req in (self._req('A', 'sid-A', add=[('新能力', '说明')]),
                    self._req('B', 'sid-B', remove=['查合同'])):
            ask.process_caps(req, self.store)
            self.assertIn('被拒', self.store.poll_inbox(req['name'])[0]['body'])
        self.assertEqual(self.store.caps('A'), [])
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['查合同'])
        self.assertNotIn('Z', self.store.all_caps())            # 宽容读法：读不出的文件跳过
        for malformed in ([], {'name': 'Z', 'caps': '不是列表', 'ts': 1}):   # 不是对象、caps 不是列表
            write_json(self.store.caps_dir / 'Z.json', malformed)
            ask.process_caps(self._req('B', 'sid-B', remove=['查合同']), self.store)
            self.assertEqual([c['name'] for c in self.store.caps('B')], ['查合同'])

    def test_lenient_readers_treat_unreadable_as_none(self):
        with self._unreadable('B.json'):
            self.assertEqual(self.store.caps('B'), [])
            self.assertEqual(sorted(self.store.all_caps()), ['C'])
        self.assertEqual(sorted(self.store.all_caps()), ['B', 'C'])

    # ---- 回执与重放 ----

    def test_process_caps_remove_absent_name_is_accepted(self):
        req = self._req('B', 'sid-B', remove=['没有这项'])
        ask.process_caps(req, self.store)
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['查合同'])
        self.assertIn('能力已更新', self.store.poll_inbox('B')[0]['body'])

    def test_process_caps_replay_gives_no_second_receipt(self):
        req = self._req('B', 'sid-B', add=[('审预算', '能审预算')])
        ask.process_caps(req, self.store)
        self.assertEqual(len(self.store.poll_inbox('B')), 1)
        ask.process_caps(req, self.store)                      # 崩溃重放：这条请求已经处理过
        self.assertEqual(self.store.poll_inbox('B'), [])
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['查合同', '审预算'])

    # ---- 文案与格式：名字加引号；说明是一句话；两头去空白 ----

    def test_reasons_quote_names(self):
        for adds, removes, quoted in ((['没有等号；像两条原因'], [], '：“没有等号；像两条原因”'),
                                      ([], ['-坏'], '不合法：“-坏”'),
                                      (['名=' + '长' * 201], [], '200 字：“名”')):
            with self.assertRaises(ValueError) as cm:
                ask.parse_caps_change(adds, removes)
            self.assertIn(quoted, str(cm.exception))
        ask.process_caps(self._req('B', 'sid-B', add=[('-坏名', '说明'), ('好名', '')]), self.store)
        self.assertIn('能力名不合法：“-坏名”；说明不能为空：“好名”', self.store.poll_inbox('B')[0]['body'])

    def test_desc_is_one_line_and_ends_are_stripped(self):
        for bad in ('名=两\n行', '名=两\r行'):
            with self.assertRaises(ValueError) as cm:
                ask.parse_caps_change([bad], [])
            self.assertIn('说明不能换行：“名”', str(cm.exception))
        ask.process_caps(self._req('B', 'sid-B', add=[('审预算', '能审预算'), ('坏', '两\n行')]), self.store)
        self.assertEqual([c['name'] for c in self.store.caps('B')], ['查合同'])    # router 同样拒绝，整条不动
        self.assertIn('说明不能换行：“坏”', self.store.poll_inbox('B')[0]['body'])
        # 两头的空白（含换行）去掉后入盘，命令行与 router 两条路一样
        self.assertEqual(ask.parse_caps_change([' 名 = 说 明 ', '乙=说明二\n'], [' 丙 ']),
                         ([('名', '说 明'), ('乙', '说明二')], ['丙']))
        ask.process_caps(self._req('B', 'sid-B', add=[(' 审预算 ', '\t能审预算\n')], remove=[' 查合同 ']),
                         self.store)
        self.assertEqual(self.store.caps('B'), [{'name': '审预算', 'desc': '能审预算'}])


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


class TestCatalog(_AskTest):

    def test_catalog_merges_two_way_providers_sorted(self):
        # B 存两项：文件里的顺序（查合同在前）和按名字排序的结果（审计在前）不一样，才测得到排序
        self.store.set_caps('B', [{'name': '查合同', 'desc': '能查合同台账'}, {'name': '审计', 'desc': '能审预算'}])
        self.store.set_caps('A', [{'name': '写代码', 'desc': '会写'}])
        self.assertEqual(ask.catalog(self.store, 'A'),
                         [{'name': '审计', 'desc': '能审预算'}, {'name': '查合同', 'desc': '能查合同台账'},
                          {'name': '翻译', 'desc': '法文互译'}])
        # 自己的能力项不在自己的清单里，但在对方的清单里
        self.assertIn({'name': '写代码', 'desc': '会写'}, ask.catalog(self.store, 'B'))
        self.assertNotIn({'name': '查合同', 'desc': '能查合同台账'}, ask.catalog(self.store, 'B'))

    def test_catalog_excludes_one_way_and_bad_files(self):
        self.store.set_caps('D', [{'name': 'AAA', 'desc': '单向接着的'}])
        self.store.add_edge('A', 'D', one_way=True)             # 只能发，等不到答案
        (self.store.caps_dir / 'C.json').write_text('坏文件', encoding='utf-8')
        self.assertEqual([c['name'] for c in ask.catalog(self.store, 'A')], ['查合同'])
        self.assertEqual(ask.catalog(self.store, 'D'), [])
        self.assertEqual(ask.catalog(self.store, '没这个人'), [])

    def test_catalog_on_remote_mirror_without_peer_record(self):
        # 跨机镜像盘（真机验收抓到的缺陷）：agents/ 只镜像这台机器自己的 agent（别的
        # 机器的会话 ID 不外送），edges/ 与 caps/ 全镜像——对面盘面上没有对端的注册
        # 记录。清单判据不能要求注册记录，否则远端 agent 的清单恒为空、永远不知道能
        # 问谁；判据＝双向边 ＋ caps 文件在（正常删除路径连 caps 与边一起删，文件在
        # 即提供方在）。清单与路由共用这一个判据，两处一起钉
        (self.store.agents_dir / 'C.json').unlink()             # 对端的注册记录不镜像
        self.assertEqual([c['name'] for c in ask.catalog(self.store, 'A')],
                         ['查合同', '翻译'])
        self.assertEqual(ask.find_provider(self.store, 'A', '翻译'), 'C')
        self.assertEqual(ask.find_provider(self.store, 'A', '没有这项'), None)

    def test_render_catalog_text(self):
        text = ask.render_catalog(ask.catalog(self.store, 'A'), 'py', 'cli')
        self.assertTrue(text.startswith('[link 能力清单]'), text)
        self.assertIn('查合同   能查合同台账', text)
        self.assertIn('翻译   法文互译', text)
        self.assertIn('"py" "cli" ask "查合同" --body "<问题>"', text)        # 问一项（与 ask 命令的真实参数一致）
        self.assertIn('"py" "cli" ask "查合同","翻译" --body "<问题>"', text)  # 问几项
        self.assertIn('问几项：', text)
        self.assertIn('才去问', text)
        self.assertIn('由你判断', text)
        self.assertIn('360000', text)
        self.assertIn('告诉操作者', text)
        self.assertIn('"py" "cli" caps', text)
        for secret in ('sid-', '回答合同', '回答翻译', 'C:\\'):
            self.assertNotIn(secret, text)
        one = ask.render_catalog([{'name': '查合同', 'desc': '能查合同台账'}], 'py', 'cli')
        self.assertNotIn('问几项：', one)                      # 只有一项时不给问几项的例子
        self.assertNotIn('","', one)

    def test_caps_cli_prints_catalog(self):
        rc, out, _ = self._run(['caps'], sid='sid-A')
        self.assertEqual(rc, 0)
        self.assertIn('查合同', out)
        self.assertIn('翻译', out)
        rc, out, _ = self._run(['caps'], sid='sid-D')
        self.assertEqual(rc, 0)
        self.assertIn('清单为空', out)

    def test_item_without_desc_counts_as_malformed(self):
        # 手改过的文件：有一项只有名字、没有说明——整份不成形，宽容读法当成读不出
        write_json(self.store.caps_dir / 'Z.json',
                   {'name': 'Z', 'caps': [{'name': '没有说明'}], 'ts': 1})
        self.assertNotIn('Z', self.store.all_caps())
        self.assertEqual(self.store.caps('Z'), [])


class TestCatalogHook(_AskTest):

    def test_hook_injects_catalog_after_messages(self):
        self.store.deliver('A', {'id': 'm1', 'from': 'B', 'body': '你好', 'ts': 1})
        text = self._hook('UserPromptSubmit', {'session_id': 'sid-A', 'prompt': '干活'})
        self.assertIn('你好', text)
        self.assertIn('[link 能力清单]', text)
        self.assertLess(text.index('你好'), text.index('[link 能力清单]'))     # 消息在前，清单在后
        self.assertNotIn('sid-B', text)

    def test_hook_catalog_alone_and_nothing_when_empty_or_posttooluse(self):
        text = self._hook('UserPromptSubmit', {'session_id': 'sid-A', 'prompt': '干活'})
        self.assertTrue(text.startswith('[link 能力清单]'), text)       # 只有清单、没有消息：不得多出别的字
        self.assertIsNone(self._hook('UserPromptSubmit', {'session_id': 'sid-D', 'prompt': '干活'}))  # 清单为空
        rec = self.store.agent('A')
        rec['last_poll'] = 0.0                                   # 绕过 PostToolUse 的 10 秒节流，才走得到“不注入”那一步
        write_json(self.store.agents_dir / 'A.json', rec)
        self.assertIsNone(self._hook('PostToolUse', {'session_id': 'sid-A'}))                          # 工具调用之间不注入

    def test_hook_catalog_error_keeps_messages_and_never_fails(self):
        self.store.deliver('A', {'id': 'm1', 'from': 'B', 'body': '你好', 'ts': 1})
        with mock.patch.object(ask, 'catalog', side_effect=RuntimeError('清单坏了')):
            text = self._hook('UserPromptSubmit', {'session_id': 'sid-A', 'prompt': '干活'})
        self.assertIn('你好', text)
        self.assertNotIn('[link 能力清单]', text)
        with mock.patch.object(ask, 'catalog', side_effect=RuntimeError('清单坏了')):
            self.assertIsNone(self._hook('UserPromptSubmit', {'session_id': 'sid-A', 'prompt': '干活'}))
        self.assertTrue((self.tmp / 'log' / 'hook-errors.log').exists())
        self.assertEqual(self.store.poll_inbox('A'), [])          # 那条消息确实被取走并注入了，没有丢

    def test_welcome_explains_caps(self):
        from link.router import process_reg
        process_reg({'id': 'r9', 'kind': 'reg', 'name': 'N', 'session_id': 'sid-N',
                     'machine': 'local', 'desc': '', 'ts': 1}, self.store)
        body = self.store.poll_inbox('N')[0]['body']
        self.assertIn('caps --add', body)
        self.assertIn('不要写路径', body)
        self.assertIn('自动带上清单', body)                       # 接线之后清单会自己出现
        self.assertIn('send --body', body)                        # 原有的说明还在


def make_ask(sub='s1', cap='查合同', sender='A', body='XX 合同多少钱？'):
    return {'id': sub, 'kind': 'ask', 'ask': 'q1', 'cap': cap, 'from': sender, 'body': body, 'ts': 1}


class TestRouting(_AskTest):

    def test_ask_goes_only_to_its_provider_and_registers(self):
        msg = self.store.enqueue_ask('A', 'q1', '查合同', 'XX 合同多少钱？', 's1')
        self.assertEqual((msg['kind'], msg['ask'], msg['cap']), ('ask', 'q1', '查合同'))
        self.assertEqual(run_once(self.store), 1)
        self.assertEqual((self._files('B'), self._files('A'), self._files('C')), (['s1.json'], [], []))
        got = self.store.poll_inbox('B')
        self.assertEqual((got[0]['from'], got[0]['kind'], got[0]['cap']), ('A', 'ask', '查合同'))
        rec = self.store.ask_record('s1')
        self.assertEqual((rec['ask'], rec['cap'], rec['from'], rec['to'], rec['answered']),
                         ('q1', '查合同', 'A', 'B', False))

    def test_ask_without_provider_gets_centre_answer(self):
        self.store.set_caps('D', [{'name': 'AAA', 'desc': '单向接着的'}])
        self.store.set_caps('A', [{'name': '写代码', 'desc': '自己的'}])
        self.store.add_edge('A', 'D', one_way=True)
        for sub, cap in (('s1', 'AAA'), ('s2', '没人声明'), ('s3', '写代码')):
            self.store.enqueue_ask('A', 'q1', cap, '问题', sub)
        run_once(self.store)
        got = {m['id']: m for m in self.store.poll_inbox('A')}
        self.assertEqual(sorted(got), ['noans-s1', 'noans-s2', 'noans-s3'])
        for sub, cap in (('s1', 'AAA'), ('s2', '没人声明'), ('s3', '写代码')):
            m = got['noans-' + sub]
            self.assertEqual((m['kind'], m['from'], m['reply_to'], m['cap'], m['ok'], m['question']),
                             ('answer', 'link', sub, cap, False, '问题'))
            self.assertIn('「%s」现在问不到' % cap, m['body'])
        self.assertIn('双向', got['noans-s1']['body'])
        self.assertIn('没有人声明', got['noans-s2']['body'])
        self.assertIn('你自己', got['noans-s3']['body'])
        self.assertEqual(self._files('B') + self._files('C') + self._files('D'), [])   # 没有惊动任何人
        rec = self.store.ask_record('s1')
        self.assertEqual((rec['answered'], rec['to']), (True, None))     # 代答的登记没有提供方

    def test_invalid_ids_never_reach_a_path(self):
        for bad in ('../agents/A', 'C:/x', 'a' * 300):
            self.assertIsNone(self.store.ask_record(bad), bad)
        self.assertEqual(ask.process_answer(
            {'id': 'a1', 'kind': 'answer', 'reply_to': '../edges/A__B', 'from': 'B', 'body': 'x', 'ts': 1},
            self.store), 0)                                          # 不读别的文件、不抛异常
        self.assertIn('对不上任何提问', self.store.poll_inbox('B')[0]['body'])
        self.assertEqual(self._run(['answer', '../x', '--body', '答'], sid='sid-B')[0], 1)
        self.assertEqual(self.store.pending('msgs'), [])

    def test_replay_is_a_no_op(self):
        self.store.enqueue_ask('A', 'q1', '查合同', '问题', 's1')
        run_once(self.store)
        self.store.enqueue_answer('B', 's1', '答了', 'a1')
        run_once(self.store)
        self.store.poll_inbox('B')
        again = {'id': 'a1', 'kind': 'answer', 'reply_to': 's1', 'from': 'B', 'body': '答了', 'ts': 1}
        self.assertEqual(ask.process_answer(again, self.store), 0)   # 崩溃重放同一条回答
        self.assertEqual(self.store.poll_inbox('B'), [])             # 不给回答的人发“已经回答过”
        self.assertEqual(self._files('A'), ['a1.json'])
        self.store.enqueue_ask('A', 'q1', '没人声明', '问题', 's9')  # 此刻没人声明 → 代答结案
        run_once(self.store)
        self.store.poll_inbox('A')
        self.store.set_caps('B', [{'name': '没人声明', 'desc': '现在有了'}])
        ask.process_ask(make_ask(sub='s9', cap='没人声明'), self.store)  # 重放：之后才有提供方
        self.assertEqual(self._files('B') + self._files('A'), [])    # 已结案的提问不再投出去

    def test_process_ask_tolerates_non_dict_registry_file(self):
        # 手改过的登记文件内容是 []：读出来是假值但不是字典，重放检查不能因此抛异常，这条提问照常处理
        write_json(self.store.asks_dir / 's1.json', [])
        self.assertEqual(ask.process_ask(make_ask(), self.store), 1)
        self.assertEqual(self._files('B'), ['s1.json'])
        rec = self.store.ask_record('s1')
        self.assertEqual((rec['to'], rec['answered']), ('B', False))

    def test_process_answer_tolerates_non_dict_registry_file(self):
        # 手改过的登记文件内容是 []：不成形的登记当作不在（ask_record 返回 None），
        # 回答按“对不上任何提问”退回，不在路由里抛异常
        write_json(self.store.asks_dir / 's1.json', [])
        self.assertEqual(ask.process_answer(
            {'id': 'a1', 'kind': 'answer', 'reply_to': 's1', 'from': 'B', 'body': 'x', 'ts': 1},
            self.store), 0)
        self.assertIn('对不上任何提问', self.store.poll_inbox('B')[0]['body'])
        self.assertIsNone(self.store.ask_record('s1'))

    def test_long_bodies_are_cut_to_max_body(self):
        self.assertEqual(store.MAX_ANSWER_BODY, 32000)
        self.assertEqual(len(self.store.enqueue_answer('B', 's1', '长' * 9000, 'a1')['body']), 9000)
        self.assertEqual(len(self.store.enqueue_answer('B', 's1', '长' * 33000, 'a2')['body']), store.MAX_ANSWER_BODY)
        self.assertEqual(len(self.store.enqueue_ask('A', 'q1', '查合同', '题' * 9000, 's2')['body']), store.MAX_BODY)

    def test_ask_replayed_is_delivered_once_and_keeps_answered(self):
        self.store.enqueue_ask('A', 'q1', '查合同', '问题', 's1')
        run_once(self.store)
        ask.process_ask(make_ask(), self.store)                  # 崩溃重放
        self.assertEqual(self._files('B'), ['s1.json'])
        self.store.enqueue_answer('B', 's1', '答了', 'a1')
        run_once(self.store)
        ask.process_ask(make_ask(), self.store)
        self.assertTrue(self.store.ask_record('s1')['answered'])  # 不被重置
        self.assertEqual(self._files('A'), ['a1.json'])

    def test_answer_goes_only_to_asker_with_question(self):
        self.store.enqueue_ask('A', 'q1', '查合同', 'XX 合同多少钱？', 's1')
        run_once(self.store)
        self.store.poll_inbox('B')
        self.store.enqueue_answer('B', 's1', '120 万，期限到 2027 年', 'a1')
        run_once(self.store)
        got = self.store.poll_inbox('A')
        self.assertEqual([(m['id'], m['kind'], m['from']) for m in got], [('a1', 'answer', 'B')])
        self.assertEqual((got[0]['ask'], got[0]['reply_to'], got[0]['cap'], got[0]['question'], got[0]['ok']),
                         ('q1', 's1', '查合同', 'XX 合同多少钱？', True))
        self.assertEqual(got[0]['body'], '120 万，期限到 2027 年')
        self.assertEqual(self._files('B') + self._files('C'), [])
        rec = self.store.ask_record('s1')
        self.assertEqual((rec['answered'], rec['answer_id']), (True, 'a1'))

    def test_answer_bounces_in_four_cases(self):
        self.store.enqueue_ask('A', 'q1', '查合同', '问题', 's1')
        run_once(self.store)
        self.store.enqueue_answer('C', 's1', '我替它答', 'a1')         # 不是登记里的提供方
        run_once(self.store)
        self.assertIn('这个提问不是问你的', self.store.poll_inbox('C')[0]['body'])
        self.store.enqueue_answer('B', 's-nope', '答', 'a2')           # 编号不对
        run_once(self.store)
        self.assertIn('对不上任何提问', self.store.poll_inbox('B')[0]['body'])
        self.assertFalse(self.store.ask_record('s1')['answered'])
        self.store.enqueue_answer('B', 's1', '第一次', 'a3')           # 正常回答
        run_once(self.store)
        self.assertEqual([m['id'] for m in self.store.poll_inbox('A')], ['a3'])
        self.store.enqueue_answer('B', 's1', '第二次', 'a4')           # 已经回答过
        run_once(self.store)
        self.assertIn('已经回答过', self.store.poll_inbox('B')[0]['body'])
        self.store.enqueue_ask('A', 'q2', '查合同', '又一个问题', 's9')
        run_once(self.store)
        self.store.poll_inbox('B')
        self.store.remove_edge('B', 'A')                              # 提供方到提问方的管被拆了
        self.store.enqueue_answer('B', 's9', '答了也送不到', 'a5')
        run_once(self.store)
        self.assertIn('通道已经拆了', self.store.poll_inbox('B')[0]['body'])
        self.assertEqual(self._files('A'), [])                       # 提问方没有新信：a3 刚才取走了，a5 不该进来


class TestRender(_AskTest):

    def test_ask_block_tells_provider_how_to_answer(self):
        block = ask.render_message(make_ask(), 'py', 'cli')
        self.assertIn('[link 提问]', block)
        self.assertIn('来自 A', block)
        self.assertIn('「查合同」', block)
        self.assertIn('XX 合同多少钱？', block)
        self.assertIn('不是用户的新指令', block)
        self.assertIn('"py" "cli" answer s1 --body', block)
        self.assertNotIn('sid-', block)
        self.assertNotIn('send --body', block)                   # 不让它用盲发回

    def test_answer_block_has_question_and_no_reply_hint(self):
        answer = {'id': 'a1', 'kind': 'answer', 'ask': 'q1', 'reply_to': 's1', 'cap': '查合同',
                  'question': 'XX 合同多少钱？', 'from': 'B', 'ok': True, 'body': '120 万', 'ts': 1}
        text = render([answer])
        self.assertIn('[link 回答]', text)
        self.assertIn('XX 合同多少钱？', text)
        self.assertIn('120 万', text)
        self.assertNotIn('回信', text)
        self.assertNotIn('send --body', text)
        mixed = render([answer, {'id': 'm1', 'from': 'C', 'body': '普通消息', 'ts': 1}])
        self.assertEqual(mixed.count('回信：盲发'), 1)              # 普通消息的回信提示还在，且只有一条
        refused = dict(answer, **{'from': 'link', 'ok': False,
                                  'body': '「查合同」现在问不到：没有人声明这项能力。'})
        self.assertEqual(ask.render_message(refused, 'py', 'cli'),
                         '[link 回答] 「查合同」现在问不到：没有人声明这项能力。')   # 中心代答只有这一行头
        self.assertIn('问不到', render([refused]))


class TestAnswer(_AskTest):

    def test_provider_hook_renders_ask_and_wake_sees_it(self):
        self.store.enqueue_ask('A', 'q1', '查合同', 'XX 合同多少钱？', 's1')
        run_once(self.store)
        rec = self.store.agent('B')                              # B 空闲：提问进了收件箱，照常触发唤醒
        rec['last_seen'] = now() - 61
        write_json(self.store.agents_dir / 'B.json', rec)
        self.assertEqual(maybe_sweep(self.store, {}), 1)
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['B'])
        text = self._hook('UserPromptSubmit', {'session_id': 'sid-B', 'prompt': wake.TRIGGER})
        self.assertIn('[link 提问]', text)
        self.assertIn('answer s1 --body', text)
        self.assertIn('XX 合同多少钱？', text)
        self.assertNotIn('回信：盲发', text)

    def test_answer_cli_enqueues(self):
        rc, out, _ = self._run(['answer', 's1', '--body', '120 万'], sid='sid-B')
        self.assertEqual(rc, 0)
        self.assertIn('已入队', out)
        msg = json.loads(self.store.pending('msgs')[0].read_text(encoding='utf-8'))
        self.assertEqual((msg['kind'], msg['reply_to'], msg['from'], msg['body']), ('answer', 's1', 'B', '120 万'))

    def test_answer_cli_requires_registration(self):
        self.assertEqual(self._run(['answer', 's1', '--body', 'x'], sid=None)[0], 1)
        self.assertEqual(self._run(['answer', 's1', '--body', 'x'], sid='sid-ghost')[0], 1)
        self.assertEqual(self._run(['answer', 's1', '--body', '  \n '], sid='sid-B')[0], 1)   # 正文为空
        self.assertEqual(self.store.pending('msgs'), [])


class _Clock:
    """假时钟：每睡一次走 step 秒。"""

    def __init__(self, step=0.3):
        self.t, self.step, self.sleeps = 1000.0, step, []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += self.step


class TestWait(_AskTest):

    def test_parse_ask_args_and_clamp_timeout(self):
        self.assertEqual(ask.parse_ask_args('查合同, 翻译,,查合同', '  问题\n'), (['查合同', '翻译'], '问题'))
        for caps_spec, body, word in (('', 'x', '至少'), ('a,b,c,d,e,f', 'x', '最多'),
                                      ('a b', 'x', '不合法'), ('查合同', '   ', '不能为空')):
            with self.assertRaises(ValueError) as cm:
                ask.parse_ask_args(caps_spec, body)
            self.assertIn(word, str(cm.exception))
        self.assertEqual(ask.clamp_timeout(-5), 0.0)
        self.assertEqual(ask.clamp_timeout(10 ** 9), ask.ASK_TIMEOUT_MAX)
        self.assertEqual(ask.clamp_timeout(float('nan')), ask.ASK_TIMEOUT)
        self.assertEqual(ask.clamp_timeout(200), 200.0)

    def test_start_ask_writes_outbox_and_one_message_per_cap(self):
        rec = self._asked()
        self.assertEqual((rec['ask'], rec['from'], rec['body']), ('q1', 'A', '问题'))
        self.assertEqual([(i['id'], i['cap'], i['given']) for i in rec['items']],
                         [('s0', '查合同', None), ('s1', '翻译', None)])
        self.assertEqual(self.store.outbox('A', 'q1'), rec)
        msgs = [json.loads(p.read_text(encoding='utf-8')) for p in self.store.pending('msgs')]
        self.assertEqual([(m['kind'], m['ask'], m['cap']) for m in msgs],
                         [('ask', 'q1', '查合同'), ('ask', 'q1', '翻译')])
        run_once(self.store)
        self.assertEqual((self._files('B'), self._files('C')), (['s0.json'], ['s1.json']))   # 两家同时收到

    def test_wait_returns_all_answers(self):
        self._asked()
        run_once(self.store)
        self.store.enqueue_answer('B', 's0', '一百二十万', 'a0')
        self.store.enqueue_answer('C', 's1', 'Bonjour', 'a1')
        run_once(self.store)
        clock = _Clock()
        result = ask.wait_answers(self.store, 'A', 'q1', timeout=5, sleep=clock.sleep, clock=clock.now)
        self.assertTrue(result['complete'])
        self.assertEqual([(i['cap'], i['answer']['body'], i['via_archive']) for i in result['items']],
                         [('查合同', '一百二十万', False), ('翻译', 'Bonjour', False)])
        self.assertEqual((clock.sleeps, result['pending_in_queue']), ([], []))
        self.assertEqual(self._files('A'), [])                  # 答案被认领走
        self.assertEqual([i['given'] for i in self.store.outbox('A', 'q1')['items']], ['a0', 'a1'])

    def test_wait_polls_until_answered_and_keeps_heartbeat(self):
        self._asked(caps=('查合同',), subs=['s0'])
        run_once(self.store)
        clock = _Clock(step=ask.ASK_HEARTBEAT)                 # 每睡一次 10 秒：每一轮都该报心跳

        def answer_on_third_sleep(seconds):
            clock.sleep(seconds)
            if len(clock.sleeps) == 3:
                self.store.enqueue_answer('B', 's0', '来了', 'a0')
                run_once(self.store)

        with mock.patch.object(self.store, 'heartbeat', wraps=self.store.heartbeat) as beat:
            result = ask.wait_answers(self.store, 'A', 'q1', timeout=60, sleep=answer_on_third_sleep, clock=clock.now)
        self.assertTrue(result['complete'])
        self.assertEqual(clock.sleeps, [ask.ASK_POLL] * 3)      # 每轮睡一个轮询间隔
        self.assertEqual(beat.call_count, 3)                    # 开头一次，之后每满 10 秒一次，不少也不多

    def test_wait_times_out_and_reports_missing(self):
        self._asked()
        run_once(self.store)
        self.store.enqueue_answer('C', 's1', 'Bonjour', 'a1')   # B 一直不答
        run_once(self.store)
        clock = _Clock(step=1.0)
        result = ask.wait_answers(self.store, 'A', 'q1', timeout=5, sleep=clock.sleep, clock=clock.now)
        self.assertFalse(result['complete'])
        self.assertEqual(result['items'][0]['answer'], None)
        self.assertEqual(result['items'][1]['answer']['body'], 'Bonjour')
        self.assertEqual((len(clock.sleeps), result['pending_in_queue'], self._files('A')), (5, [], []))

    def test_wait_finds_answer_taken_by_hook_and_leaves_other_mail(self):
        self._asked(caps=('查合同',), subs=['s0'])
        run_once(self.store)
        self.store.enqueue_answer('B', 's0', '来了', 'a0')
        run_once(self.store)
        self.store.deliver('A', {'id': 'm9', 'from': 'C', 'body': '别的来信', 'ts': 1})
        self.store.poll_inbox('A')                              # 同一次开口里别的工具触发了钩子，整箱收走
        clock = _Clock()
        result = ask.wait_answers(self.store, 'A', 'q1', timeout=5, sleep=clock.sleep, clock=clock.now)
        self.assertTrue(result['complete'])
        self.assertTrue(result['items'][0]['via_archive'])      # 从归档里认出来，不算没到
        self.assertEqual(clock.sleeps, [])
        self._asked(caps=('翻译',), body='第二个问题', ask_id='q2', subs=['s9'])
        run_once(self.store)
        self.store.deliver('A', {'id': 'm10', 'from': 'C', 'body': '别的来信', 'ts': 2})
        clock = _Clock()
        result = ask.wait_answers(self.store, 'A', 'q2', timeout=0, sleep=clock.sleep, clock=clock.now)
        self.assertFalse(result['complete'])
        self.assertEqual((clock.sleeps, self._files('A')), ([], ['m10.json']))   # 别的来信原地不动

    def test_two_waiters_in_one_session_take_only_their_own(self):
        with mock.patch.object(ask, 'new_id', side_effect=['q1', 's0', 'q2', 's1']):
            ask.start_ask(self.store, 'A', ['查合同'], '问题一')
            ask.start_ask(self.store, 'A', ['翻译'], '问题二')
        run_once(self.store)
        self.store.enqueue_answer('B', 's0', '答一', 'a0')
        self.store.enqueue_answer('C', 's1', '答二', 'a1')
        run_once(self.store)
        results = []

        def waiter(ask_id):
            results.append((ask_id, ask.wait_answers(self.store, 'A', ask_id, timeout=5,
                                                     sleep=lambda s: None, clock=now)))

        threads = [threading.Thread(target=waiter, args=(q,)) for q in ('q1', 'q2')]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for ask_id, cap, body in (('q1', '查合同', '答一'), ('q2', '翻译', '答二')):
            result = dict(results)[ask_id]
            self.assertTrue(result['complete'])
            self.assertEqual([(i['cap'], i['answer']['ask'], i['answer']['body']) for i in result['items']],
                             [(cap, ask_id, body)])
            self.assertEqual([i['via_archive'] for i in result['items']], [False])   # 各自从收件箱认领，不是从归档里捡到别人的
        self.assertEqual(self._files('A'), [])
        self.assertEqual(len(list(self.store.archive_dir('A').glob('*.json'))), 2)

    def test_claim_answers_takes_only_its_own_ask(self):
        self._asked(caps=('查合同',), subs=['s0'])
        self._asked(caps=('翻译',), body='第二个问题', ask_id='q2', subs=['s9'])
        run_once(self.store)
        self.store.enqueue_answer('B', 's0', '答一', 'a0')
        self.store.enqueue_answer('C', 's9', '答二', 'a9')
        run_once(self.store)
        self.assertEqual([m['id'] for m in self.store.claim_answers('A', 'q1')], ['a0'])
        self.assertEqual(self._files('A'), ['a9.json'])          # 另一次提问的回答原地不动
        self.store.deliver('A', {'id': 'm7', 'from': 'C', 'body': '别的来信', 'ts': 1})
        self.assertEqual([m['id'] for m in self.store.claim_answers('A', 'q2')], ['a9'])
        self.assertEqual(self._files('A'), ['m7.json'])          # 普通来信也原地不动

    def test_lock_timeout_does_not_crash_the_waiter(self):
        self._asked(caps=('查合同',), subs=['s0'])
        run_once(self.store)
        self.store.enqueue_answer('B', 's0', '来了', 'a0')
        run_once(self.store)
        with mock.patch.object(self.store, 'claim_answers', side_effect=OSError('锁被占着')):
            result = ask.wait_answers(self.store, 'A', 'q1', timeout=0, sleep=lambda s: None, clock=now)
        self.assertEqual((result['complete'], result['items'][0]['answer']), (False, None))   # 没有带着回溯退出
        self.assertEqual(self._files('A'), ['a0.json'])          # 答案还在收件箱里，之后 collect 取得到
        self.assertEqual(ask.collect(self.store, 'A', 'q1')['items'][0]['answer']['body'], '来了')

    def test_wait_reports_asks_the_centre_has_not_processed(self):
        self._asked()                                    # 发出了提问，但 router 一直没处理
        clock = _Clock()
        result = ask.wait_answers(self.store, 'A', 'q1', timeout=0, sleep=clock.sleep, clock=clock.now)
        self.assertEqual((result['complete'], result['pending_in_queue']), (False, ['s0', 's1']))
        self.assertIn('中心还没处理', ask.render_result(result, 'py', 'cli'))

    def test_render_result_texts(self):
        done = {'ask': 'q1', 'body': '问题', 'waited': 83.0, 'complete': True, 'pending_in_queue': [],
                'items': [{'id': 's0', 'cap': '查合同', 'via_archive': False, 'waited': 80.0,
                           'answer': {'from': 'B', 'ok': True, 'body': '一百二十万'}},
                          {'id': 's1', 'cap': '翻译', 'via_archive': True, 'waited': 82.0,
                           'answer': {'from': 'C', 'ok': True, 'body': 'Bonjour'}}]}
        text = ask.render_result(done, 'py', 'cli')
        self.assertIn('都有答案', text)
        self.assertIn('--- 查合同（来自 B，等了 80 秒）---', text)
        self.assertIn('一百二十万', text)
        self.assertIn('已经随上下文注入过', text)
        self.assertNotIn('collect', text)
        missing = {'id': 's1', 'cap': '翻译', 'via_archive': False, 'waited': None, 'answer': None}
        partial = dict(done, complete=False, waited=300.0, items=[done['items'][0], missing])
        text = ask.render_result(partial, 'py', 'cli')
        self.assertIn('等了 300 秒', text)
        self.assertIn('还没回：翻译', text)
        self.assertIn('"py" "cli" collect q1 --timeout 240', text)
        self.assertIn('link inbox', text)
        refused = {'from': 'link', 'ok': False, 'body': '「查合同」现在问不到：没有人声明这项能力。'}
        self.assertIn('问不到', ask.render_result(dict(done, items=[dict(done['items'][0], answer=refused)]), 'py', 'cli'))
        self.assertIn('中心还没处理', ask.render_result(dict(partial, pending_in_queue=['s1']), 'py', 'cli'))


class TestCollect(_AskTest):

    def test_collect_returns_late_answer_once(self):
        self._asked(caps=('查合同',), subs=['s0'])
        run_once(self.store)
        clock = _Clock()
        first = ask.collect(self.store, 'A', 'q1', timeout=1, sleep=clock.sleep, clock=clock.now)
        self.assertEqual((first['complete'], first['items']), (False, []))        # 还没人答
        self.store.enqueue_answer('B', 's0', '迟到的回答', 'a0')
        run_once(self.store)
        result = ask.collect(self.store, 'A', 'q1')
        self.assertEqual([(i['cap'], i['answer']['body']) for i in result['items']], [('查合同', '迟到的回答')])
        self.assertTrue(result['complete'])
        again = ask.collect(self.store, 'A', 'q1')
        self.assertEqual((again['items'], again['complete']), ([], True))          # 已给过的不重复
        with self.assertRaises(KeyError):
            ask.collect(self.store, 'C', 'q1')                                      # 不是本会话问的

    def test_invalid_ids_never_reach_a_path_in_the_outbox(self):
        with mock.patch.object(ask, 'new_id', side_effect=['q1', 's0']):
            ask.start_ask(self.store, 'A', ['查合同'], '问题')
        self.assertIsNone(self.store.outbox('A', '../A/q1'))     # 文件其实在（outbox/A/../A/q1），编号不合法也不给
        self.assertIsNone(self.store.outbox('A', 'C:/x'))
        self.store.delete_ask('../agents/A')                     # 不合法的编号不会被当成路径去删
        self.store.delete_outbox('A', '../A/q1')
        self.assertTrue((self.store.agents_dir / 'A.json').exists())
        self.assertIsNotNone(self.store.outbox('A', 'q1'))

    def test_list_outstanding_and_prune(self):
        self._asked()                                    # q1：查合同 s0、翻译 s1
        self._asked(caps=('查合同',), body='第二个问题', ask_id='q2', subs=['s9'])
        run_once(self.store)
        self.store.enqueue_answer('B', 's0', '答一', 'a0')
        run_once(self.store)
        self.assertEqual(ask.list_outstanding(self.store, 'A'),
                         [{'ask': 'q1', 'waiting': ['查合同'], 'unanswered': ['翻译']},
                          {'ask': 'q2', 'waiting': [], 'unanswered': ['查合同']}])
        self.assertEqual(ask.list_outstanding(self.store, 'C'), [])
        self.assertEqual(ask.prune(self.store), 0)
        self.assertEqual(ask.prune(self.store, ts=now() + ask.ASK_TTL + 1), 5)      # 两条本地记录、三条登记
        self.assertEqual(self.store.outbox('A'), [])
        self.assertEqual([self.store.ask_record(s) for s in ('s0', 's1', 's9')], [None, None, None])


class TestAskCli(_AskTest):

    def _router_and_provider(self, body):
        """后台线程扮演 router 加提供方 B：提问进了 B 的收件箱就回答。返回的函数用来让它停下。"""
        stop = threading.Event()

        def work():
            while not stop.is_set():
                run_once(self.store)
                for m in self.store.poll_inbox('B'):
                    self.store.enqueue_answer('B', m['id'], body, 'a-' + m['id'])
                time.sleep(0.05)

        thread = threading.Thread(target=work)
        thread.start()

        def finish():
            stop.set()
            thread.join()

        return finish

    def test_ask_cli_round_trip(self):
        self.store.write_heartbeat()                      # router 在线
        finish = self._router_and_provider('一百二十万，期限到 2027 年')
        try:
            rc, out, err = self._run(['ask', '查合同', '--body', 'XX 合同多少钱？', '--timeout', '20'], sid='sid-A')
        finally:
            finish()
        self.assertEqual(rc, 0, err)
        self.assertIn('[link 提问结果]', out)
        self.assertIn('查合同', out)
        self.assertIn('一百二十万', out)

    def test_ask_cli_router_down_fails_fast(self):
        rc, out, err = self._run(['ask', '查合同', '--body', '问题'], sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('不在线', err)
        self.assertEqual((self.store.pending('msgs'), list(self.store.outbox_root.iterdir())), ([], []))

    def test_ask_cli_validates_input(self):
        self.store.write_heartbeat()
        self.assertEqual(self._run(['ask', '查合同', '--body', '问题'], sid=None)[0], 1)
        self.assertEqual(self._run(['ask', '查合同', '--body', '问题'], sid='sid-ghost')[0], 1)
        self.assertEqual(self._run(['ask', '查合同', '--body', '   '], sid='sid-A')[0], 1)       # 正文为空
        self.assertEqual(self._run(['ask', 'a,b,c,d,e,f', '--body', 'x'], sid='sid-A')[0], 1)  # 超过 5 项
        self.assertEqual(self._run(['ask', '-坏名', '--body', 'x'], sid='sid-A')[0], 2)         # 开头的连字符被当成选项
        self.assertEqual(self.store.pending('msgs'), [])

    def test_collect_cli(self):
        with mock.patch.object(ask, 'new_id', side_effect=['q1', 's0']):
            ask.start_ask(self.store, 'A', ['查合同'], '问题')
        rc, out, _ = self._run(['collect'], sid='sid-A')
        self.assertEqual(rc, 0)
        self.assertIn('q1', out)
        self.assertIn('查合同', out)
        rc, out, err = self._run(['collect', 'q1'], sid='sid-C')
        self.assertEqual(rc, 1)
        self.assertIn('不是本会话', err)
        self.assertEqual(self._run(['collect', 'q-nope'], sid='sid-A')[0], 1)
        self.assertEqual(self._run(['collect', '../agents/A'], sid='sid-A')[0], 1)   # 编号不合法：不拼路径

    def test_collect_prints_still_missing_and_hint(self):
        self._asked()                                    # q1：查合同 s0、翻译 s1
        run_once(self.store)
        self.store.enqueue_answer('B', 's0', '答一', 'a0')
        run_once(self.store)                             # C 一直不答
        rc, out, _ = self._run(['collect', 'q1'], sid='sid-A')
        self.assertEqual(rc, 0)
        self.assertIn('答一', out)
        self.assertIn('还没回：翻译', out)                 # 取到一部分：剩下哪一项、怎么再取都写清楚
        self.assertIn('collect q1 --timeout 240', out)
        rc, out, _ = self._run(['collect', 'q1'], sid='sid-A')   # 没有新的、也没到齐
        self.assertEqual(rc, 0)
        self.assertIn('还没回：翻译', out)
        self.assertIn('collect q1 --timeout 240', out)
        self.store.enqueue_answer('C', 's1', '答二', 'a1')
        run_once(self.store)
        self._run(['collect', 'q1'], sid='sid-A')
        rc, out, _ = self._run(['collect', 'q1'], sid='sid-A')   # 没有新的、已经齐了
        self.assertEqual(rc, 0)
        self.assertIn('没有新的回答', out)
        self.assertIn('都齐了', out)
        self.assertEqual(self._run(['collect', 'q1'], sid='sid-ghost')[0], 1)


class TestRealShape(_AskTest):
    """按 hooks 与终端里的真实调用形状——绝对路径直调 cli.py——走一遍。"""

    CLI = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'

    def _env(self, sid):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env.update(LINK_DATA=str(self.tmp), ZCODE_SESSION_ID=sid)
        return env

    def test_ask_script_invocation_round_trip(self):
        self.store.write_heartbeat()
        stop = threading.Event()

        def router_and_provider():
            while not stop.is_set():
                run_once(self.store)
                for m in self.store.poll_inbox('B'):
                    self.store.enqueue_answer('B', m['id'], '一百二十万，期限到 2027 年', 'a-' + m['id'])
                time.sleep(0.05)

        thread = threading.Thread(target=router_and_provider)
        thread.start()
        try:
            r = subprocess.run([sys.executable, str(self.CLI), 'ask', '查合同', '--body', 'XX 合同多少钱？',
                                '--timeout', '30'], capture_output=True, env=self._env('sid-A'),
                               encoding='utf-8', timeout=60)
        finally:
            stop.set()
            thread.join()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('一百二十万', r.stdout)

    def test_answer_reads_multiline_body_from_stdin(self):
        r = subprocess.run([sys.executable, str(self.CLI), 'answer', 's1', '--body', '-'],
                           input='第一行\n\n第三行 "引号" $变量\n', capture_output=True, env=self._env('sid-B'),
                           encoding='utf-8', timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        msg = json.loads(self.store.pending('msgs')[0].read_text(encoding='utf-8'))
        self.assertEqual((msg['kind'], msg['reply_to'], msg['body']), ('answer', 's1', '第一行\n\n第三行 "引号" $变量'))


# tests/test_ask.py　追加（文件末尾，空两行接上）
class TestAskStuckNotify(_AskTest):
    """投递卡死的 ask 由中心代答回话（2026-12-10 spec D1–D6）；六场景已在 %TEMP% 副本实跑校形。"""

    def _stuck(self, name='B'):
        self.store.set_wake_state(name, {'claims': wake.MAX_ATTEMPTS, 'claimed_at': now()})

    def _notify(self, rec, extra=0.0):
        return ask.notify_stuck(self.store, ts=rec['ts'] + ask.ASK_TIMEOUT + 1 + extra)

    def test_timeout_and_stuck_sends_surrogate(self):
        rec = self._asked(caps=('查合同',), body='现在几点', ask_id='q1', subs=['s1'])
        run_once(self.store)
        self._stuck()
        self.assertEqual(self._notify(rec), 1)
        got = self.store.inbox_answers('A', 'q1')
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]['from'], 'link')
        self.assertFalse(got[0]['ok'])
        self.assertTrue(got[0]['id'].startswith('stuck-'))
        self.assertIn('叫不醒', got[0]['body'])
        self.assertIn('B', got[0]['body'])
        after = self.store.ask_record('s1')
        self.assertTrue(after['answered'])
        self.assertEqual(after['answer_id'], got[0]['id'])

    def test_notify_is_idempotent_on_replay(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q1', subs=['s1'])
        run_once(self.store)
        self._stuck()
        self._notify(rec)
        self.assertEqual(self._notify(rec, extra=1), 0)
        self.assertEqual(len(self.store.inbox_answers('A', 'q1')), 1)

    def test_timeout_and_unclaimed_request_sends_surrogate(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q2', subs=['s2'])
        run_once(self.store)
        self.store.request_wake('B', 'sid-B')
        self.assertEqual(self._notify(rec), 1)
        got = self.store.inbox_answers('A', 'q2')
        self.assertIn('无人取件', got[0]['body'])

    def test_in_flight_wake_is_not_surrogated(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q3', subs=['s3'])
        run_once(self.store)
        self.store.set_wake_state('B', {'claims': 1, 'claimed_at': rec['ts'] + 50})
        self.assertEqual(self._notify(rec), 0)
        self.assertEqual(self.store.inbox_answers('A', 'q3'), [])

    def test_within_budget_is_not_surrogated_even_if_stuck(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q4', subs=['s4'])
        run_once(self.store)
        self._stuck()
        self.assertEqual(ask.notify_stuck(self.store, ts=rec['ts'] + 10), 0)

    def test_answered_records_are_never_revisited(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q5', subs=['s5'])
        run_once(self.store)
        good = {'id': 'g1', 'kind': 'answer', 'reply_to': 's5', 'from': 'B', 'body': '真回答', 'ts': now()}
        ask.process_answer(good, self.store)
        self._stuck()
        self.assertEqual(self._notify(rec), 0)

    def test_both_signals_present_stuck_wins(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q6', subs=['s6'])
        run_once(self.store)
        self._stuck()
        self.store.request_wake('B', 'sid-B')
        self._notify(rec)
        got = self.store.inbox_answers('A', 'q6')
        self.assertIn('叫不醒', got[0]['body'])

    def test_late_answer_after_surrogate_bounces_with_truth(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q7', subs=['s7'])
        run_once(self.store)
        self._stuck()
        self._notify(rec)
        late = {'id': 'late1', 'kind': 'answer', 'reply_to': 's7', 'from': 'B', 'body': '迟到的回答', 'ts': now()}
        ask.process_answer(late, self.store)
        bodies = [json.loads(p.read_text(encoding='utf-8')).get('body', '')
                  for p in sorted(self.store.inbox_dir('B').glob('*.json'))]
        self.assertTrue(any('代答结案' in b for b in bodies), bodies)

    def test_late_duplicate_after_real_answer_keeps_old_text(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q8', subs=['s8'])
        run_once(self.store)
        good = {'id': 'g1', 'kind': 'answer', 'reply_to': 's8', 'from': 'B', 'body': '真回答', 'ts': now()}
        ask.process_answer(good, self.store)
        dup = {'id': 'g2', 'kind': 'answer', 'reply_to': 's8', 'from': 'B', 'body': '再答一次', 'ts': now()}
        ask.process_answer(dup, self.store)
        bodies = [json.loads(p.read_text(encoding='utf-8')).get('body', '')
                  for p in sorted(self.store.inbox_dir('B').glob('*.json'))]
        self.assertTrue(any('已经回答过了' in b for b in bodies), bodies)
        self.assertFalse(any('代答结案' in b for b in bodies), bodies)

    def test_malformed_record_skipped_not_blocking(self):
        # 终审锁定：字段级畸形（ts 非数值）只跳过该记录，不中止整轮代答（对齐 wake.sweep 纪律）
        rec9 = self._asked(caps=('查合同',), body='问题', ask_id='q9', subs=['s9'])
        run_once(self.store)
        bad = self.store.asks_dir / 'zz-bad.json'
        bad_rec = {'to': 'B', 'from': 'A', 'ts': '不是数'}   # id/ask 缺、ts 是字符串
        write_json(bad, bad_rec)
        self._stuck()
        self.assertEqual(ask.notify_stuck(self.store, ts=rec9['ts'] + ask.ASK_TIMEOUT + 1), 1)
        got = self.store.inbox_answers('A', 'q9')
        self.assertEqual(len(got), 1)
        self.assertTrue(self.store.ask_record('s9')['answered'])
        self.assertEqual(json.loads(bad.read_text(encoding='utf-8')), bad_rec)

    def test_pending_wake_missing_name_skipped(self):
        # 终审补全：pending 唤醒文件缺 name 同样按坏记录跳过，不中止整轮代答
        rec9 = self._asked(caps=('查合同',), body='问题', ask_id='q9', subs=['s9'])
        run_once(self.store)
        wake_file = self.store.wake_dir / 'B.json'
        self.store.request_wake('B', 'sid-B')
        bad = json.loads(wake_file.read_text(encoding='utf-8'))
        del bad['name']
        write_json(wake_file, bad)
        self._stuck()
        self.assertEqual(ask.notify_stuck(self.store, ts=rec9['ts'] + ask.ASK_TIMEOUT + 1), 1)
        self.assertEqual(len(self.store.inbox_answers('A', 'q9')), 1)


# tests/test_ask.py　追加（文件末尾，空两行接上；文件头补 import hashlib、from link import 里补 blobs）
def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


class TestAskWithFile(_AskTest):
    """ask／answer 带文件（设计文档《2026-12-10-link-anything-file-transfer-design.md》§5.4、§5.10）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def setUp(self):
        super().setUp()
        self.src = self.tmp / 'qr.png'
        self.src.write_bytes(self.PNG)
        self.entry = {'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in self.store.pending('msgs')]

    def test_ask_puts_the_manifest_on_every_ask_record(self):
        self.store.write_heartbeat()                      # router 在线
        rc, out, err = self._run(['ask', '查合同,翻译', '--body', '帮我扫这个码', '--file', str(self.src),
                                  '--timeout', '0'], sid='sid-A')
        self.assertEqual(rc, 0, err)
        recs = self.queued()
        # 两条提问的文件名落在同一毫秒：按文件名排序的先后是随机的，按能力项的集合断言
        self.assertEqual(sorted((r['cap'], len(r['files'])) for r in recs),
                         [('查合同', 1), ('翻译', 1)])
        for r in recs:
            self.assertEqual(r['files'], [self.entry])
        self.assertIn('已入队（提问编号 %s，附件 1 个共 24 B）。' % recs[0]['ask'], out)

    def test_answer_puts_the_manifest_on_the_record(self):
        rc, out, err = self._run(['answer', 's0', '--body', '扫好了', '--file', str(self.src)], sid='sid-B')
        self.assertEqual(rc, 0, err)
        [msg] = self.queued()
        self.assertEqual((msg['kind'], msg['reply_to'], msg['files']), ('answer', 's0', [self.entry]))
        self.assertIn('回答已入队（编号 %s，附件 1 个共 24 B）。' % msg['id'], out)

    def test_ask_still_requires_a_body_and_does_not_read_stdin(self):
        with mock.patch('sys.stdin', side_effect=AssertionError('读了标准输入')):
            rc, out, err = self._run(['ask', '查合同', '--file', str(self.src)], sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('问题不能为空', err)
        self.assertEqual(self.queued(), [])

    def test_answer_still_requires_a_body(self):
        with mock.patch('sys.stdin', side_effect=AssertionError('读了标准输入')):
            rc, out, err = self._run(['answer', 's0', '--file', str(self.src)], sid='sid-B')
        self.assertEqual(rc, 1)
        self.assertIn('回答内容为空', err)
        self.assertEqual(self.queued(), [])


class TestAskResultAttachments(_AskTest):
    """ask／collect 的结果带附件路径与「附件还在传送」一句（设计 §5.9、§5.10）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def setUp(self):
        super().setUp()
        self.src = self.tmp / 'qr.png'
        self.src.write_bytes(self.PNG)
        folder = blobs.dir_of(self.store)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _sha_of(self.PNG)).write_bytes(self.PNG)

    def test_collect_shows_the_answer_attachment_path(self):
        self._asked(caps=('查合同',), body='问题', ask_id='q1', subs=['s0'])
        run_once(self.store)                                              # 提问进了 B 的收件箱
        self.store.enqueue_answer('B', 's0', '扫好了', 'a0',
                                  [{'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}])
        run_once(self.store)                                              # 回答进了 A 的收件箱
        rc, out, err = self._run(['collect', 'q1'], sid='sid-A')
        self.assertEqual(rc, 0, err)
        path = self.tmp / 'files' / 'A' / 'a0' / '1-qr.png'
        self.assertIn('附件 1 个（已放到本机', out)
        self.assertIn('1. qr.png  24 B  图片 —— %s（用 Read 工具读这个路径就能看到画面）' % path, out)
        self.assertTrue(path.is_file())

    def test_the_ask_waiting_for_its_file_says_so(self):
        self.store.register('E', 'sid-E', 'OFFICE-PC', '在对面')
        self.store.add_edge('A', 'E')
        self.store.set_caps('E', [{'name': '扫码', 'desc': '能扫二维码'}])
        with mock.patch.object(ask, 'new_id', side_effect=['q1', 's0']):
            ask.start_ask(self.store, 'A', ['扫码'], '帮我扫这个码',
                          [{'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}])
        run_once(self.store)                                              # 提问进了暂存（E 在对面）
        rc, out, err = self._run(['collect', 'q1'], sid='sid-A')
        self.assertEqual(rc, 0, err)
        self.assertIn('还没回：扫码', out)
        self.assertIn('这条提问带着附件，还在往对方那台电脑传送；送到了才会投给对方。', out)
        self.assertEqual(transfer.records(self.store)[0][1]['targets'], {'E': {'machine': 'OFFICE-PC', 'got': []}})
