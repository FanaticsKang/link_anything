"""本地端到端验收流：对照 spec §11 第一步验收标准 1–4、6–8。

通过 cli.main 与 router.run_once 编排（run_once 模拟 router 轮次，不起 serve 循环）。
手动验收（真 zcode 会话、hooks 注入）在自动化之外进行。
"""
import json
import unittest

from link.router import run_once
from tests.test_cli import _CliTestBase


class TestLocalAcceptanceFlow(_CliTestBase):

    def test_local_acceptance_flow(self):
        store = self.store

        def terminal(argv):
            return self._run(argv, sid=None)

        def session(argv, sid):
            return self._run(argv, sid=sid)

        # ---- 1. 两个会话注册 → 欢迎消息 ----
        rc, _, _ = session(['register', '--name', 'A', '--desc', '写代码'], 'sid1')
        self.assertEqual(rc, 0)
        rc, _, _ = session(['register', '--name', 'B', '--desc', '测试'], 'sid2')
        self.assertEqual(rc, 0)
        run_once(store)
        self.assertEqual({r['name'] for r in store.list_agents()}, {'A', 'B'})
        for n in ('A', 'B'):
            msgs = store.poll_inbox(n)
            self.assertEqual([m['kind'] for m in msgs], ['welcome'])
            self.assertIn('send --body', msgs[0]['body'])
            self.assertIn('未接线', msgs[0]['body'])

        # ---- 2. 单向接线 + 通道变更通知（不含对端名） ----
        rc, _, _ = terminal(['connect', 'A', 'B', '--one-way'])
        self.assertEqual(rc, 0)
        run_once(store)
        a = store.poll_inbox('A')
        b = store.poll_inbox('B')
        self.assertEqual(a[0]['body'], '你的通道现在是：只能发')
        self.assertEqual(b[0]['body'], '你的通道现在是：只能收')
        self.assertNotIn('B', a[0]['body'])
        self.assertNotIn('A', b[0]['body'])

        # ---- 3. 单向：A 发 B 收；B 发被退回 ----
        rc, _, _ = session(['send', '--body', '你好，第一封信'], 'sid1')
        self.assertEqual(rc, 0)
        run_once(store)
        got = store.poll_inbox('B')
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]['from'], 'A')
        self.assertEqual(got[0]['body'], '你好，第一封信')
        rc, _, _ = session(['send', '--body', '我想回信'], 'sid2')
        self.assertEqual(rc, 0)
        run_once(store)
        got = store.poll_inbox('B')
        self.assertEqual(got[0]['from'], 'link')
        self.assertIn('没有可用的发送通道', got[0]['body'])

        # ---- 4. 双向接线后双向盲发互达 ----
        rc, _, _ = terminal(['connect', 'B', 'A'])
        self.assertEqual(rc, 0)
        run_once(store)
        store.poll_inbox('A')
        store.poll_inbox('B')  # 清掉通道通知
        session(['send', '--body', '双向前进'], 'sid1')
        run_once(store)
        self.assertEqual([m['body'] for m in store.poll_inbox('B')], ['双向前进'])
        session(['send', '--body', '双向返回'], 'sid2')
        run_once(store)
        self.assertEqual([m['body'] for m in store.poll_inbox('A')], ['双向返回'])

        # ---- 5. fan-out：A 同时接 B、C，一条消息两边各一份（同 id） ----
        rc, _, _ = session(['register', '--name', 'C'], 'sid3')
        self.assertEqual(rc, 0)
        run_once(store)
        store.poll_inbox('C')  # 清 welcome
        rc, _, _ = terminal(['connect', 'A', 'C'])
        self.assertEqual(rc, 0)
        run_once(store)
        for n in ('A', 'B', 'C'):
            store.poll_inbox(n)  # 清通道通知
        rc, _, _ = session(['send', '--body', '一封多投'], 'sid1')
        self.assertEqual(rc, 0)
        msg_id = json.loads(store.pending('msgs')[0].read_text(encoding='utf-8'))['id']
        run_once(store)
        for n in ('B', 'C'):
            self.assertEqual([m['id'] for m in store.poll_inbox(n)], [msg_id])

        # ---- 6. router 停机：消息停在队列；重启后补投、无重复 ----
        session(['send', '--body', '停机期间'], 'sid1')
        self.assertEqual(len(store.pending('msgs')), 1)
        run_once(store)
        self.assertEqual([m['body'] for m in store.poll_inbox('B')], ['停机期间'])
        self.assertEqual([m['body'] for m in store.poll_inbox('C')], ['停机期间'])

        # ---- 7. 未接线的 agent：发送被退回；me 正确 ----
        rc, _, _ = session(['register', '--name', 'D'], 'sid4')
        self.assertEqual(rc, 0)
        run_once(store)
        store.poll_inbox('D')  # 清 welcome
        rc, _, _ = session(['send', '--body', '无路可走'], 'sid4')
        self.assertEqual(rc, 0)
        run_once(store)
        got = store.poll_inbox('D')
        self.assertEqual(got[0]['from'], 'link')
        self.assertIn('没有可用的发送通道', got[0]['body'])
        rc, out, _ = session(['me'], 'sid4')
        self.assertIn('未接线', out)
        rc, out, _ = session(['me'], 'sid1')
        self.assertIn('双向', out)

        # ---- 8. 会话内执行操作者命令被拒 ----
        rc, _, _ = self._run(['graph'], sid='sid1')
        self.assertEqual(rc, 2)
        rc, _, _ = self._run(['connect', 'A', 'B'], sid='sid1')
        self.assertEqual(rc, 2)


if __name__ == '__main__':
    unittest.main()
