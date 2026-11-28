"""cli.py agent 侧测试：register/send/inbox/me 与 hook 注入。

所有用例通过 mock.patch.dict(os.environ, ..., clear=True) 重建环境：
本进程可能自带 ZCODE_SESSION_ID（在 zcode 会话里跑测试），必须清掉才能测"无会话"分支。
"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link.cli import hook, main
from link.ported import now, write_json
from link.store import Store


class TestCliAgent(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.store = Store(self.tmp)

    def _run(self, argv, sid=None):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        if sid is not None:
            env['ZCODE_SESSION_ID'] = sid
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out):
            rc = main(argv)
        return rc, out.getvalue()

    def _hook(self, event, payload):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        with mock.patch.dict(os.environ, env, clear=True):
            return hook(event, payload)

    # ---- send ----

    def test_send_requires_session_env(self):
        rc, out = self._run(['send', '--body', 'x'], sid=None)
        self.assertEqual(rc, 1)

    def test_send_unregistered_session(self):
        rc, out = self._run(['send', '--body', 'x'], sid='sid-ghost')
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.pending('msgs'), [])

    def test_send_enqueues_and_warns_router_down(self):
        self.store.register('A', 'sid-A', 'local', '')
        rc, out = self._run(['send', '--body', '你好'], sid='sid-A')
        self.assertEqual(rc, 0)
        pending = self.store.pending('msgs')
        self.assertEqual(len(pending), 1)
        msg = json.loads(pending[0].read_text(encoding='utf-8'))
        self.assertEqual(msg['from'], 'A')
        self.assertEqual(msg['body'], '你好')
        self.assertIn('已入队', out)
        self.assertIn(msg['id'], out)
        self.assertIn('不在线', out)

    # ---- register ----

    def test_register_enqueues_reg(self):
        rc, out = self._run(['register', '--desc', '会写代码'], sid='sid-new')
        self.assertEqual(rc, 0)
        pending = self.store.pending('regs')
        self.assertEqual(len(pending), 1)
        req = json.loads(pending[0].read_text(encoding='utf-8'))
        self.assertEqual(req['name'], 's1')
        self.assertEqual(req['session_id'], 'sid-new')
        self.assertIn('已入队', out)
        # 占名跳过：已有 s1 时下一个自动编号是 s2
        self.store.register('s1', 'sid-1', 'local', '')
        rc, out = self._run(['register'], sid='sid-new2')
        reqs = [json.loads(p.read_text(encoding='utf-8'))
                for p in self.store.pending('regs')]
        req2 = [r for r in reqs if r['session_id'] == 'sid-new2'][0]
        self.assertEqual(req2['name'], 's2')

    # ---- me / inbox ----

    def test_me_prints_channel(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('A', 'B', one_way=True)
        rc, out = self._run(['me'], sid='sid-A')
        self.assertEqual(rc, 0)
        self.assertIn('A', out)
        self.assertIn('只能发', out)

    def test_inbox_prints_messages(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.deliver('A', {'id': 'm1', 'from': 'B', 'body': '你好', 'ts': 1})
        rc, out = self._run(['inbox'], sid='sid-A')
        self.assertEqual(rc, 0)
        self.assertIn('你好', out)
        rc, out = self._run(['inbox'], sid='sid-A')
        self.assertIn('没有新消息', out)

    # ---- hook ----

    def test_hook_unregistered_silent(self):
        text = self._hook('UserPromptSubmit', {'session_id': 'sid-ghost'})
        self.assertIsNone(text)

    def test_hook_unregistered_spools_rejection(self):
        self.store.spool('sid-ghost', self.store.rejection_msg('名字被占用'))
        text = self._hook('UserPromptSubmit', {'session_id': 'sid-ghost'})
        self.assertIsNotNone(text)
        self.assertIn('[link 消息]', text)
        self.assertIn('名字被占用', text)

    def test_hook_renders_chinese_message(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.deliver('A', {'id': 'm1', 'from': 'B', 'body': '你好世界', 'ts': 1})
        text = self._hook('UserPromptSubmit', {'session_id': 'sid-A'})
        self.assertIn('[link 消息]', text)
        self.assertIn('来自 B', text)
        self.assertIn('你好世界', text)
        self.assertIn('编号 m1', text)
        self.assertIn('send --body', text)  # 回信提示为盲发
        # UTF-8 全链路：文本可无损编码，且作为 additionalContext 可 JSON 化
        encoded = json.dumps({'hookSpecificOutput': {
            'hookEventName': 'UserPromptSubmit', 'additionalContext': text}},
            ensure_ascii=False).encode('utf-8')
        back = json.loads(encoded.decode('utf-8'))
        self.assertEqual(back['hookSpecificOutput']['additionalContext'], text)

    def test_hook_posttooluse_throttles(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.deliver('A', {'id': 'm1', 'from': 'B', 'body': '你好', 'ts': 1})
        self.store.touch_poll('A')  # last_poll = 现在 → 跂流命中
        text = self._hook('PostToolUse', {'session_id': 'sid-A'})
        self.assertIsNone(text)
        self.assertEqual(len(list(self.store.inbox_dir('A').glob('*.json'))), 1)  # 消息还在（未被收走）
        # 消息重新投递，last_poll 写成 11 秒前 → 收取
        self.store.deliver('A', {'id': 'm2', 'from': 'B', 'body': '第二封', 'ts': 2})
        rec = self.store.agent('A')
        rec['last_poll'] = now() - 11
        write_json(self.store.agents_dir / 'A.json', rec)
        text = self._hook('PostToolUse', {'session_id': 'sid-A'})
        self.assertIn('第二封', text)


if __name__ == '__main__':
    unittest.main()
