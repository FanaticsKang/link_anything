"""本地端到端验收流：对照 spec §11 第一步验收标准 1–4、6–8。

通过 cli.main 与 router.run_once 编排（run_once 模拟 router 轮次，不起 serve 循环）。
手动验收（真 zcode 会话、hooks 注入）在自动化之外进行。
也覆盖自动唤醒的验收流（TestWakeAcceptanceFlow，对照《自动唤醒设计.md》第 9 节的验收 4、5 与验收 6 的前半）：
巡检由 router.maybe_sweep 触发，值守会话的巡检与发往目标的触发语都经 cli.hook 在进程内触发。
"""
import json
import unittest

from link import wake
from link.ported import now, write_json
from link.router import maybe_sweep, run_once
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


class TestWakeAcceptanceFlow(_CliTestBase):

    def test_wake_acceptance_flow(self):
        store = self.store

        def session(argv, sid):
            return self._run(argv, sid=sid)[0]

        def idle(name):
            rec = store.agent(name)
            rec['last_seen'] = now() - 61
            write_json(store.agents_dir / (name + '.json'), rec)

        # 值守会话登记（操作者终端）；A、B 注册并接线 A→B
        rc, _, _ = self._run(['doorkeeper', '--session', 'sess_dk'], sid=None)
        self.assertEqual(rc, 0)
        self.assertEqual(session(['register', '--name', 'A'], 'sid1'), 0)
        self.assertEqual(session(['register', '--name', 'B'], 'sid2'), 0)
        run_once(store)
        store.poll_inbox('A')
        store.poll_inbox('B')
        self.assertEqual(self._run(['connect', 'A', 'B', '--one-way'], sid=None)[0], 0)
        run_once(store)
        store.poll_inbox('A')
        store.poll_inbox('B')

        # A 连发三封，B 空闲：只产生一条唤醒请求（验收 5）
        bodies = ('现在几点？', '再问一次', '还有呢')
        for body in bodies:
            self.assertEqual(session(['send', '--body', body], 'sid1'), 0)
        run_once(store)
        idle('B')
        self.assertEqual(maybe_sweep(store, {}), 1)
        self.assertEqual([r['name'] for r in store.pending_wake()], ['B'])
        r = store.pending_wake()[0]
        self.assertEqual(sorted(r), ['name', 'session_id', 'ts'])  # 请求只有这三个键，不带任何消息内容

        # 闸门放行：名单注入值守会话，不含任何消息内容；同时起算本轮预算（验收 4）
        patrol = {'session_id': 'sess_dk', 'prompt': wake.PATROL_PROMPT}
        text = self._hook('UserPromptSubmit', patrol)
        self.assertIn('B（会话 ID：sid2）', text)
        self.assertIn(wake.TRIGGER, text)
        for body in bodies:
            self.assertNotIn(body, text)
        self.assertIsNotNone(store.doorkeeper_of('zcode')['wait_started'])
        # 没有新请求：下一次巡检被拦
        self.assertIsInstance(self._hook('UserPromptSubmit', patrol), wake.Blocked)

        # 值守会话发出触发语 → B 的 hook 注入真正的消息（验收 6 的前半）
        stale = store.agent('B')['last_seen']  # 记下触发语之前的 last_seen，还是 idle('B') 拨回去的旧值
        poke = {'session_id': 'sid2', 'prompt': wake.TRIGGER}
        text = self._hook('UserPromptSubmit', poke)
        for body in bodies:
            self.assertIn(body, text)
        # 钉住「目标 hook 会写心跳」：last_seen 是空闲判断的唯一数据来源，
        # hook 不写它，60 秒后所有 agent 都会被判空闲
        self.assertGreater(store.agent('B')['last_seen'], stale)
        # B 已活动：不再被判空闲，不再产生请求；再来的触发语也不会让它空跑
        self.assertEqual(maybe_sweep(store, {'last_sweep': 0.0}), 0)
        self.assertIsInstance(self._hook('UserPromptSubmit', poke), wake.Blocked)


if __name__ == '__main__':
    unittest.main()
