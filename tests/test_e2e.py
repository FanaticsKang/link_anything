"""本地端到端验收流：对照 spec §11 第一步验收标准 1–4、6–8。

通过 cli.main 与 router.run_once 编排（run_once 模拟 router 轮次，不起 serve 循环）。
手动验收（真 zcode 会话、hooks 注入）在自动化之外进行。
也覆盖自动唤醒的验收流（TestWakeAcceptanceFlow，对照《2026-11-28-link-anything-auto-wake-design.md》第 9 节的验收 4、5 与验收 6 的前半）：
巡检由 router.maybe_sweep 触发，值守会话的巡检与发往目标的触发语都经 cli.hook 在进程内触发。
第三期再覆盖一条全链路（TestUi3AcceptanceFlow）：创建（spec §5.1/§5.7）→ 删除（§5.3）→ 复活窗口（§7）。
第四期再覆盖带项目归属的全链（TestUi4ProjectFlow）：注册表建起 → 请求带项目 → 注入项目对象 →
注册落库 → 项目失踪后整块跳过。
再覆盖代建后挂等的全链（TestCreateThenWaitFlow）：创建 → 挂等内认领新 agent → 挂等期间新待办让路。
跨机器那期再覆盖假 ssh 的全链路（TestRemoteHarnessChain，夹具 tests/fakessh.py）：
新建 → 就位 → 添加成员 → 注册 → 互发 → 叫醒 → 删除，外加 R40（改过的建 harness 请求
在对面上 join 之后不得复活）。
"""
import contextlib
import hashlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from link import blobs, cli, flows, machines, ops, transfer, ui, wake
from link.ported import now, read_json, write_json
from link.router import maybe_sweep, run_once
from link.store import Store
from tests.fakessh import REMOTE_USER_HOOK, Chain
from tests.test_cli import _CliTestBase
from tests.test_transfer import _FakeChannel

# 对面的项目注册表条目（受控值，与 tests/test_sync.py 的 PROJECT 同一形状）
PROJECT = {'title': '对面项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2',
           'source_server_id': 'local'}


def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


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


class TestUi3AcceptanceFlow(_CliTestBase):
    """ui3 全链路验收流（spec §10 的集成部分）：创建（§5.1/§5.7——表单值只进请求文件）→
    删除（§5.3——删除面全清、注销通知、归档请求、deliver 拒投兜底）→ 复活窗口（§7 已接受的
    裁定：删除后同名注册让它复活，界面可见，再删一次即净）。

    全程走真件不 mock link 自己的代码：ops.request_agent 写请求、wake.gate 以值守会话身份认领
    放行、cli.main 模拟 CreateSession 起来的新会话自注册、router.run_once 裁决落盘。"""

    # 闸门注入里的命令占位：本流程不真跑注入出来的命令，dummy 字符串即可
    PY, CLI = 'py', 'cli'

    def test_ui3_acceptance_flow(self):
        store = self.store

        def session(argv, sid):
            return self._run(argv, sid=sid)

        # ---- 1. 创建链：界面写请求 → 值守闸门放行 → 新会话自注册 → router 落地 ----
        # 部门先有值守：request_agent 的校验①（没值守的部门建不了成员）与 gate 的反查都靠它
        store.set_harness_doorkeeper('wb', 'sid-dk')
        rec = ops.request_agent(store, 'wb', 'W', '代言人', 'manual',
                                [{'name': '报时', 'desc': '能报时'}])
        self.assertEqual([r['id'] for r in store.pending_requests()], [rec['id']])
        text = wake.gate(store, 'sid-dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIsInstance(text, str)             # 放行注入（不是 Blocked）
        self.assertIn('register --request %s' % rec['id'], text)
        for form_value in ('W', '代言人', '报时', '能报时'):
            self.assertNotIn(form_value, text)       # 表单值一个字不进注入（§5.7 防注入）
        self.assertEqual(store.pending_requests(), [])          # 已认领，只认领一次
        self.assertEqual([r['id'] for r in store.claimed_requests()], [rec['id']])
        self.assertEqual(store.request(rec['id'])['name'], 'W')  # 原始值只在请求文件里
        # 模拟 CreateSession 起来的新会话：照注入里的命令自注册（regs 与 caps 入队、请求销账）
        rc, _, _ = session(['register', '--request', rec['id']], 'sid-new')
        self.assertEqual(rc, 0)
        reg = read_json(store.pending('regs')[0])
        self.assertEqual((reg['name'], reg['session_id'], reg['harness']),
                         ('W', 'sid-new', 'wb'))
        creq = read_json(store.pending('caps')[0])
        self.assertEqual(creq['add'], [{'name': '报时', 'desc': '能报时'}])
        self.assertIsNone(store.request(rec['id']))
        run_once(store)
        # agent 落地：部门对、欢迎信与 caps 回执都在收件箱、caps 文件有裁决结果
        w = store.agent('W')
        self.assertEqual((w['name'], w['session_id'], w['harness']), ('W', 'sid-new', 'wb'))
        inbox = {read_json(p)['id']: read_json(p)
                 for p in sorted(store.inbox_dir('W').glob('*.json'))}
        self.assertEqual(len(inbox), 2)
        self.assertIn('你的名字：W', inbox['welcome-W']['body'])      # 欢迎信（确定性 id）
        self.assertIn('caps-%s' % creq['id'], inbox)                  # caps 回执
        self.assertIn('报时', inbox['caps-%s' % creq['id']]['body'])
        self.assertEqual(read_json(store.caps_dir / 'W.json')['caps'],
                         [{'name': '报时', 'desc': '能报时'}])

        # ---- 2. 删除链：删除面全清＋注销通知＋归档请求；删后残留的投递被拒 ----
        # 摆全删除面：与 B 的双向边、收件箱与归档里各留内容、outbox 记录、唤醒重试状态、队列里它发的信
        store.register('B', 'sid-B', 'local', 'B 的说明')
        store.add_edge('W', 'B')
        store.deliver('W', {'id': 'm1', 'from': 'B', 'kind': 'msg', 'body': '进归档的信', 'ts': 1.0})
        store.poll_inbox('W')                       # 欢迎信/回执/m1 收进归档：归档里也有内容
        store.deliver('W', {'id': 'm2', 'from': 'B', 'kind': 'msg', 'body': '收件箱里的信', 'ts': 2.0})
        store.save_outbox('W', {'ask': 'ask1', 'from': 'W', 'items': [], 'body': '问', 'ts': 1.0})
        store.set_wake_state('W', {'claims': 1})
        store.enqueue_msg('W', 'W 发的信')
        result = ops.delete_agent(store, 'W')
        self.assertEqual(result, {'name': 'W', 'session_id': 'sid-new', 'leftovers': []})
        # 文件全清（B 的对照全在）
        self.assertFalse((store.agents_dir / 'W.json').exists())
        self.assertTrue((store.agents_dir / 'B.json').exists())
        self.assertEqual(list(store.edges_dir.glob('*.json')), [])
        self.assertFalse((store.caps_dir / 'W.json').exists())
        self.assertFalse((store.wake_state_dir / 'W.json').exists())
        self.assertEqual(store.pending('msgs'), [])   # 它发的那封也扫掉
        for folder in (store.inbox_root / 'W', store.archive_root / 'W', store.outbox_root / 'W'):
            self.assertFalse(folder.exists())
        # 注销通知：spool 给 sid-new 一条，正文逐字
        farewell_files = list((store.spool_root / 'sid-new').glob('*.json'))
        self.assertEqual(len(farewell_files), 1)
        self.assertEqual(read_json(farewell_files[0])['body'],
                         '你已注销：agent W 已被操作者删除，你不再是 link 的 agent')
        # 归档请求：pending 一条 kind=archive，带 W 的会话 ID 与部门
        pending = store.pending_requests()
        self.assertEqual(len(pending), 1)
        self.assertEqual((pending[0]['kind'], pending[0]['name'],
                          pending[0]['session_id'], pending[0]['harness']),
                         ('archive', 'W', 'sid-new', 'wb'))
        # 删后它自己的会话又发一封（残留/迟到）：无路可投退回给它，也因未注册被拒——收件箱不复活
        msg = store.enqueue_msg('W', '删除后还发的一封')
        run_once(store)
        self.assertEqual(store.pending('msgs'), [])
        self.assertFalse((store.inbox_root / 'W').exists())
        drops = (store.log_dir / 'deliver-drops.log').read_text(encoding='utf-8')
        self.assertIn('W', drops)
        self.assertIn(msg['id'], drops)              # 退回信（bounce-<编号>）也进拒投日志

        # ---- 3. 复活窗口（§7 已接受的裁定）：删后同名注册让它复活，再删一次即净 ----
        store.enqueue_reg('W', 'sid-new', 'local', '', 'wb')
        run_once(store)
        revived = store.agent('W')
        self.assertIsNotNone(revived)                # 窗口存在，是文档裁定里接受的行为
        self.assertEqual(revived['harness'], 'wb')
        self.assertIn('welcome-W', [read_json(p)['id']       # 复活在界面上可见：欢迎信照投
                                    for p in store.inbox_dir('W').glob('*.json')])
        result = ops.delete_agent(store, 'W')
        self.assertEqual(result, {'name': 'W', 'session_id': 'sid-new', 'leftovers': []})
        self.assertIsNone(store.agent('W'))          # 再删一次即净
        self.assertFalse((store.inbox_root / 'W').exists())   # 复活期间的欢迎信一并清掉
        self.assertEqual(len(list((store.spool_root / 'sid-new').glob('*.json'))), 2)
        self.assertEqual([r['kind'] for r in store.pending_requests()], ['archive', 'archive'])


class TestCancelCreationFlow(_CliTestBase):
    """取消创建 agent 的两条时间线（设计文档的场景）：取消在先、会话后到；取消在后、会话已在。
    全程走真件：ops.request_agent 写请求、wake.gate 以值守身份认领并注入、cli.hook 模拟新会话的
    UserPromptSubmit、request-done 模拟值守归档后销账。"""

    PY, CLI = 'py', 'cli'

    def setUp(self):
        super().setUp()
        self.store.set_harness_doorkeeper('zcode', 'sid-dk')

    def _opening_prompt(self, rid):
        """值守贴给新会话的开场白（真件：wake._agent_prompt），参数走类上的 dummy 路径。"""
        return wake._agent_prompt(rid, self.PY, self.CLI, 'manual')

    def test_cancel_first_then_the_session_arrives(self):
        rec = ops.request_agent(self.store, 'zcode', 'newkid', '', 'manual', [])
        text = wake.gate(self.store, 'sid-dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIn('register --request %s' % rec['id'], text)      # 值守被交代去建
        # 取消（会话还没建出来）：只删请求，不留归档请求
        self.assertEqual(ops.cancel_request(self.store, rec['id']),
                         {'id': rec['id'], 'archived_session': None})
        self.assertEqual(self.store.pending_requests() + self.store.claimed_requests(), [])
        # 值守那一轮已经在飞：会话这才被 CreateSession 建出来，开场白到了
        verdict = self._hook('UserPromptSubmit', {'session_id': 'sess-new',
                                                  'prompt': self._opening_prompt(rec['id'])})
        self.assertIsInstance(verdict, wake.Blocked)                  # 拦下这一轮：模型不白跑
        [areq] = self.store.pending_requests()
        self.assertEqual((areq['kind'], areq['session_id']), ('archive', 'sess-new'))
        # 下一轮巡检：值守被交代去归档它，销账后请求清空
        text2 = wake.gate(self.store, 'sid-dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIn('SetSessionArchived', text2)
        self.assertIn('sess-new', text2)
        rc, _out, _err = self._run(['request-done', areq['id']], sid='sid-dk')
        self.assertEqual(rc, 0)
        self.assertEqual(self.store.claimed_requests(), [])

    def test_cancel_after_the_session_arrived(self):
        rec = ops.request_agent(self.store, 'zcode', 'newkid', '', 'manual', [])
        self.store.claim_requests('zcode')
        self.assertIsNone(self._hook('UserPromptSubmit', {'session_id': 'sess-new',
                                                          'prompt': self._opening_prompt(rec['id'])}))
        self.assertTrue((self.store.root / 'preagents' / 'sess-new.json').is_file())   # 标记写了
        # 取消：标记指着本编号 → 顺手写归档请求、删标记
        self.assertEqual(ops.cancel_request(self.store, rec['id'])['archived_session'], 'sess-new')
        [areq] = self.store.pending_requests()
        self.assertEqual((areq['kind'], areq['session_id'], areq['harness']),
                         ('archive', 'sess-new', 'zcode'))
        self.assertFalse((self.store.root / 'preagents' / 'sess-new.json').exists())
        text = wake.gate(self.store, 'sid-dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIn('sess-new', text)


class TestUi4ProjectFlow(_CliTestBase):
    """ui4 全链验收流（带项目的端到端链路）：

    ① 操作者建项目注册表（add 进暂存、commit 换新鲜正本——gate 不注同步块）；
    ② 界面表单带 project 写创建请求；③ 值守巡检认领，注入里的项目行是注册表受控值
    （CreateSession project 对象字面量，projectId 原文；标题与表单值一个字不进注入）；
    ④ 新会话照注入自注册（register --request），注册链带 project 落队、输出带改名建议行；
    ⑤ router 落库：agent 记录带 project、欢迎信已投；
    ⑥ 项目失踪：请求先落（注册表当时还有它——ops 在写请求时精确匹配标题），正本随后被清空
    （手改成空、mtime 新鲜不触发同步块），认领时整块跳过——待办段不含该编号，请求留在 claimed。
    """

    PY, CLI = 'py', 'cli'
    # 与各期用例同值的 projectId（受控值，原文进注入、断言逐字）
    PID = '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2'

    def test_agent_with_project_end_to_end(self):
        store = self.store

        def session(argv, sid):
            return self._run(argv, sid=sid)

        # ---- ① 注册表：add 进暂存、commit 换正本（新鲜正本 → gate 不会注项目同步块）----
        store.projects_add('changan=%s=local' % self.PID)
        store.projects_commit()
        self.assertEqual(store.projects(),
                         [{'title': 'changan', 'project_id': self.PID,
                           'source_server_id': 'local'}])
        store.set_harness_doorkeeper('zcode', 'sess_dk')

        # ---- ② 表单带 project 写请求：pending 一条，project 随请求落字段 ----
        rec = ops.request_agent(store, 'zcode', 'a1', '全链验收的说明', 'auto', [],
                                project='changan')
        pending = store.pending_requests()
        self.assertEqual([r['id'] for r in pending], [rec['id']])
        self.assertEqual(pending[0]['project'], 'changan')

        # ---- ③ 值守巡检认领：注入含 register --request 编号与注册表里的 project 对象字面量 ----
        text = wake.gate(store, 'sess_dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIsInstance(text, str)             # 放行注入（不是 Blocked，也没有同步块）
        self.assertNotIn('先做项目清单同步', text)    # 正本新鲜：待办段前面没有同步块
        self.assertIn('register --request %s' % rec['id'], text)
        self.assertIn('project 参数原样传 {"kind": "app", "projectId": "%s", '
                      '"sourceServerId": "local"}' % self.PID, text)
        for form_value in ('changan', '全链验收的说明'):   # 标题与表单值不进注入（§5.7 防注入）
            self.assertNotIn(form_value, text)
        self.assertEqual(store.pending_requests(), [])          # 已认领，只认领一次
        self.assertEqual([r['id'] for r in store.claimed_requests()], [rec['id']])

        # ---- ④ 新会话照注入自注册：注册链带 project 入队，输出带改名建议行 ----
        rc, out, _ = session(['register', '--request', rec['id']], 'sid-new')
        self.assertEqual(rc, 0)
        reg = read_json(store.pending('regs')[0])
        self.assertEqual((reg['name'], reg['session_id'], reg['harness'], reg['project']),
                         ('a1', 'sid-new', 'zcode', 'changan'))
        self.assertIn('建议：调用 RenameSession 工具把本会话（sid-new）标题改为 a1@link。', out)

        # ---- ⑤ router 裁决落库：agent 记录带 project，欢迎信已投，请求已销账 ----
        run_once(store)
        agent = store.agent('a1')
        self.assertEqual((agent['name'], agent['session_id'], agent['harness'],
                          agent['project']), ('a1', 'sid-new', 'zcode', 'changan'))
        msgs = store.poll_inbox('a1')
        self.assertEqual([m['kind'] for m in msgs], ['welcome'])
        self.assertIn('你的名字：a1', msgs[0]['body'])
        self.assertIsNone(store.request(rec['id']))

        # ---- ⑥ 项目失踪：请求先落、正本后清空（新鲜，不触发同步块）→ 认领后整块跳过 ----
        rec2 = ops.request_agent(store, 'zcode', 'a2', '第二条的说明', 'auto', [],
                                 project='changan')
        write_json(store.projects_path, {'synced_at': now(), 'projects': []})   # 手改：条目没了、mtime 新鲜
        text2 = wake.gate(store, 'sess_dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIsInstance(text2, str)           # 待办段还在（认领照常），只是没有条目
        self.assertNotIn('先做项目清单同步', text2)  # 正本新鲜：没有同步块
        self.assertIn('有 0 项操作待执行', text2)     # 整块跳过：这个请求不进待办段
        self.assertNotIn(rec2['id'], text2)
        self.assertEqual(store.pending_requests(), [])          # 已被认领
        self.assertEqual([r['id'] for r in store.claimed_requests()], [rec2['id']])  # 留在 claimed


class TestCreateThenWaitFlow(_CliTestBase):
    """值守代建 agent 后进入挂等的全链（《2026-12-02-link-anything-create-then-wait-design.md》§7 的 8）：
    ① 界面写创建请求 → 闸门放行（起算预算、注入挂等段）→ 新会话自注册落库；
    ② 新 agent 空闲且有信 → router 巡检写唤醒请求 → 值守的 wake-wait 认领到它；
    ③ 挂等期间界面又提一条创建请求 → wake-wait 立刻结束（不等超时），请求原样留在 pending，
    下一轮巡检的闸门认领它。"""

    PY, CLI = 'py', 'cli'

    def test_create_then_wait_flow(self):
        store = self.store
        store.set_harness_doorkeeper('zcode', 'sess_dk')

        # ---- ① 创建链：闸门起算预算，注入带挂等段 ----
        rec = ops.request_agent(store, 'zcode', 'N', '冒烟代言人', 'auto', [])
        text = wake.gate(store, 'sess_dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIsInstance(text, str)
        self.assertIsNotNone(store.doorkeeper_of('zcode')['wait_started'])
        self.assertIn('进入挂等', text)
        rc, _, _ = self._run(['register', '--request', rec['id']], sid='sid-new')
        self.assertEqual(rc, 0)
        run_once(store)
        self.assertEqual(store.agent('N')['session_id'], 'sid-new')

        # ---- ② 新 agent 空闲且有信：巡检写唤醒请求，值守的 wake-wait 认领到它 ----
        agent = store.agent('N')
        agent['last_seen'] = now() - wake.IDLE_SECONDS - 1
        write_json(store.agents_dir / 'N.json', agent)
        store.deliver('N', {'id': 'm1', 'from': 'A', 'body': '你好', 'ts': 1.0})
        self.assertEqual(maybe_sweep(store, {'last_sweep': 0.0}), 1)
        rc, out, _ = self._run(['wake-wait', '--timeout', '3'], sid='sess_dk')
        self.assertEqual((rc, json.loads(out)), (0, [{'name': 'N', 'session_id': 'sid-new'}]))

        # ---- ③ 挂等期间又来一条创建请求：立刻结束，请求留在 pending，下一轮巡检认领 ----
        rec2 = ops.request_agent(store, 'zcode', 'M', '第二个', 'auto', [])
        started = time.monotonic()
        rc, out, _ = self._run(['wake-wait', '--timeout', '3'], sid='sess_dk')
        self.assertEqual((rc, out.strip()), (0, '[]'))
        self.assertLess(time.monotonic() - started, 1.5)         # 没有等满 3 秒
        self.assertEqual([r['id'] for r in store.pending_requests()], [rec2['id']])
        text = wake.gate(store, 'sess_dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIn('register --request %s' % rec2['id'], text)


class TestRemoteHarnessChain(unittest.TestCase):
    """跨机器全链路（Task 14）：假 ssh、中心与对面两个数据根。整条链全走真件——
    flows.run_create 经真的 remote.probe／install_remote 在对面的临时用户目录里装出
    link/ 与 install.json、跑真的 hooks on；对账经 sync.DirectTransport；对面的会话
    动作（doorkeeper-join、register、send、doorkeeper-leave）经 chain.remote_cli 跑
    真的 cli.main。不连任何真机、不碰生产数据：一切落在临时目录（remote-home、中心的
    临时数据根、假 ~/.ssh、对面临时 config）；FileServer 只监听 127.0.0.1，取字节用
    禁代理的 opener。夹具见 tests/fakessh.py（Chain／FakeSsh）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.chain = Chain(Path(self._tmp.name))
        self.addCleanup(self.chain.close)
        center = self.chain.center
        # 夹具预置：机器记录已在（免密已通由 deps 里的 test_login mock 代表——真机顺序
        # 是先连过一次才有记录）；main 是本机操作者的 agent；r1 是对面上另一个部门（wb）
        # 的既有成员，做「镜像」的样例——也保证第 7 步删 zcode 部门时成员只剩 r2
        #（sessions 的断言值是 ['sid-r2']）。边给 r1→main 单向：第 1 步 edges/ 有东西
        # 可镜像，而第 5 步 main 发的「yo」只投 r2（r1 不会收到信、第 6 步巡检只叫 r2）
        machines.new_machine_record(center, 'OFFICE-PC', 'kang@office-pc', port=2222)
        center.register('main', 'sid-main')
        center.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='wb')
        center.add_edge('r1', 'main', one_way=True)

    def remote_config(self):
        """对面临时 config 的内容（FakeSsh 预置的那份，被 hooks on／off 改过之后）。"""
        return json.loads(self.chain.fake.config_path.read_text(encoding='utf-8'))

    def our_entries(self, cfg, event):
        """对面临时 config 里「我们的」钩子条目（结构判定，跨组收集）。"""
        events = cfg.get('hooks', {}).get('events', {})
        return [h for g in events.get(event, [])
                for h in g.get('hooks', []) if cli.is_ours(h, event)]

    @staticmethod
    def tree(store, sub):
        """store 的 <sub>/ 目录下的 json 文件名（排序）；目录不在给空表。"""
        d = Path(store.root) / sub
        return sorted(p.name for p in d.glob('*.json')) if d.is_dir() else []

    def test_full_chain(self):
        chain = self.chain
        center = chain.center

        # ---- 1. 新建：ops.request_harness → flows.run_create（真的 probe／
        # install_remote 经 FakeSsh 在对面临时目录里装出 link/、install.json、
        # machine.json，再跑真的 hooks on），停在贴话 ----
        rec = ops.request_harness(center, 'OFFICE-PC', 'zcode')
        self.assertEqual(flows.run_create(center, rec['id'], chain.deps()), 'paste')
        # 对面临时 config：我们的钩子每个事件一条（共 3 条）、用户自己的 PreToolUse
        # 组原样在；install.json 的 python 与 cli 都是正斜杠形式
        cfg = self.remote_config()
        self.assertEqual([len(self.our_entries(cfg, e)) for e in cli.HOOK_EVENTS],
                         [1, 1, 1])
        self.assertIn(REMOTE_USER_HOOK, cfg['hooks']['events']['PreToolUse'])
        install = json.loads((chain.remote_home / '.link_anything' / 'install.json')
                             .read_text(encoding='utf-8'))
        self.assertEqual(install['cli'],
                         chain.remote_home.as_posix() + '/.link_anything/link/cli.py')
        self.assertNotIn('\\', install['python'] + install['cli'])
        m = machines.get_machine(center, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed'], m['python_version']),
                         ('ready', True, '3.12.9'))   # 部署完成（等同步靠夹具的 sleep 推进）
        chain.pump()
        store = chain.remote               # machine.json 落地后对面这一侧才有数据根
        self.assertIsNotNone(store)
        self.assertEqual(self.tree(store, 'agents'), ['r1.json'])   # 镜像到了对面
        self.assertEqual(self.tree(store, 'edges'), ['r1__main.json'])
        self.assertEqual([r['id'] for r in store.pending_requests()], [rec['id']])

        # ---- 2. 就位：对面的新 ZCode 会话照贴话跑 doorkeeper-join（真 cli.main），
        # 登记与销账经对账回到中心。--token 用空格写法——生产模板正是这么写的，端到端
        # 要钉的就是它；令牌由 ops.new_token 生成、首字符保证是字母数字，不会被参数
        # 解析当成选项（R43）----
        self.assertEqual(chain.remote_cli(['doorkeeper-join', '--machine', 'OFFICE-PC',
                                           '--harness', 'zcode', '--token', rec['token']],
                                          sid='sess-dk-remote'), 0)
        chain.pump()
        self.assertEqual(center.doorkeeper_of('OFFICE-PC__zcode')['session_id'],
                         'sess-dk-remote')
        self.assertIsNone(center.request_any(rec['id']))     # 请求两边都收了尾

        # ---- 3. 添加成员：对面的项目注册表（夹具写进对面的 projects.json）经对账
        # 回到中心（machines/OFFICE-PC/projects.json）；建 agent 的请求推到对面，
        # 对面值守的闸门（真 wake.gate）注入里的项目行带注册表对象、编号可建 ----
        write_json(store.root / 'projects.json', {'synced_at': now(), 'projects': [PROJECT]})
        chain.pump()
        self.assertTrue((center.root / 'machines' / 'OFFICE-PC' / 'projects.json').is_file())
        job = ops.request_agent(center, 'OFFICE-PC__zcode', 'r2', '对面的 agent',
                                'auto', None, project='对面项目')
        chain.pump()
        self.assertIn(job['id'], [r['id'] for r in store.pending_requests()])
        text = wake.gate(store, 'sess-dk-remote', wake.PATROL_PROMPT, 'py', 'cli')
        self.assertIsInstance(text, str)                     # 放行注入（不是 Blocked）
        self.assertIn(job['id'], text)
        self.assertIn('projectId": "%s' % PROJECT['project_id'], text)

        # ---- 4. 注册：对面的新会话照注入自注册（真 cli.main），注册经对账回到中心、
        # agent 记录镜像回对面 ----
        self.assertEqual(chain.remote_cli(['register', '--request', job['id']],
                                          sid='sid-r2'), 0)
        chain.pump()
        self.assertEqual(center.agent('r2')['machine'], 'OFFICE-PC')
        self.assertEqual(store.agent('r2')['machine'], 'OFFICE-PC')   # 镜像回到对面
        # r2 的会话读一次信：生产里 PostToolUse 钩子每次工具调用后都 poll_inbox（夹具
        # 没有真钩子，用一次收取代表它）——欢迎信进对面的归档，第 5 步的计数才干净
        store.poll_inbox('r2')
        chain.pump()
        self.assertEqual(self.tree(store, 'inbox/r2'), [])
        self.assertEqual(self.tree(center, 'inbox/r2'), [])

        # ---- 5. 互发：接线镜像到对面；对面发的一封经对账＋router 到中心的 main
        # 收件箱，中心 main 发的一封投到对面的 r2 收件箱 ----
        center.add_edge('main', 'r2')
        chain.pump()
        self.assertEqual(chain.remote_cli(['send', '--body', 'hi'], sid='sid-r2'), 0)
        chain.pump()
        self.assertEqual(len(self.tree(center, 'inbox/main')), 1)
        center.enqueue_msg('main', 'yo')
        chain.pump()
        self.assertEqual(len(self.tree(store, 'inbox/r2')), 1)

        # ---- 6. 叫醒：巡检把 r2 看成空闲写出唤醒请求 → 推到对面 → 对面值守认领
        #（真 wake.claim：计数与归档都是对面归属）→ 经对账对回中心 ----
        # main 这会儿在干活（操作者自己的会话，读了那封 hi——生产里 PostToolUse 钩子
        # 每次工具调用后都 poll_inbox）：巡检眼里只有 r2 空闲且有信
        center.poll_inbox('main')
        self.assertEqual(wake.sweep(center, ts=now() + 3600.0), 1)
        self.assertTrue((center.root / 'queue' / 'wake' / 'r2.json').is_file())
        chain.pump()
        roster = wake.claim(store, dept='OFFICE-PC__zcode')
        self.assertEqual([r['name'] for r in roster], ['r2'])
        chain.pump()
        self.assertEqual(center.wake_state('r2')['claims'], 1)
        self.assertEqual((self.tree(center, 'queue/wake'), self.tree(store, 'queue/wake')),
                         ([], []))
        self.assertEqual((self.tree(center, 'archive/wake'), self.tree(store, 'archive/wake')),
                         (['r2.json'], ['r2.json']))

        # ---- 7. 删除：确认即删 r2 的身份＋写 harness-delete 请求 → 推到对面 → 贴话
        #（真 cli.main 的 doorkeeper-leave）经对账回来 → 监视线程收尾：真 hooks off
        # 摘对面 config 里的钩子、机器记录放回 idle ----
        leave = ops.harness_delete(center, 'OFFICE-PC', 'zcode')
        self.assertEqual(leave['sessions'], ['sid-r2'])
        self.assertEqual(leave['doorkeeper_sid'], 'sess-dk-remote')
        with self.assertRaises(ops.Invalid):                 # R35：同部门的删除在途时再删一次不写第二条
            ops.harness_delete(center, 'OFFICE-PC', 'zcode')
        self.assertEqual([r['id'] for r in center.pending_requests() if r.get('kind') == 'harness-delete'],
                         [leave['id']])
        chain.pump()
        # 空格写法同 doorkeeper-join 那处：注销令牌同样首字符保证是字母数字（R43）
        argv = ['doorkeeper-leave', '--machine', 'OFFICE-PC', '--harness', 'zcode',
                '--token', leave['token']]

        def leave_and_pump(_seconds):
            # 真机顺序：请求先在、贴话发生在监视线程的等待窗口里（run_delete_watch 对
            # 「一开始请求就没了」返回 'gone'——那是兜底路径，不是这条链）
            self.assertEqual(chain.remote_cli(argv, sid='sess-dk-remote'), 0)
            chain.pump()

        self.assertEqual(flows.run_delete_watch(
            center, leave['id'], chain.deps(sleep=mock.Mock(side_effect=leave_and_pump))),
            'done')
        self.assertIsNone(center.doorkeeper_of('OFFICE-PC__zcode'))
        self.assertEqual(center.pending_requests(), [])
        self.assertEqual([r['name'] for r in center.list_agents()], ['main', 'r1'])
        m = machines.get_machine(center, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed']), ('idle', False))
        # 对面临时 config：我们的钩子全摘掉，用户的 PreToolUse 组原样在
        cfg = self.remote_config()
        for event in cli.HOOK_EVENTS:
            self.assertEqual(self.our_entries(cfg, event), [])
        self.assertIn(REMOTE_USER_HOOK, cfg['hooks']['events']['PreToolUse'])

    def test_create_request_does_not_revive_after_remote_join(self):
        # R40 的全链路版（照真机的顺序）：流程以 step=sync 把请求推给对面、最后一步
        # set_step('paste') 改了请求还没推；对面的会话赶在下一轮对账之前 join 销账——
        # 下一轮对账不得把改过的请求复活（Center.cycle 开头的收请求兜住）
        chain = self.chain
        center = chain.center
        rec = ops.request_harness(center, 'OFFICE-PC', 'zcode')
        self.assertEqual(flows.run_create(center, rec['id'], chain.deps()), 'paste')
        # 此刻对面拿着的是上一轮同步的 sync 版，中心这份已是 paste 版：什么都不 pump，
        # 对面直接照贴话 join（真机顺序：贴话发生在下一轮对账之前）
        self.assertEqual([r['id'] for r in chain.remote.pending_requests()], [rec['id']])
        # 竞态前提钉住（Task 14 评审）：中心这份已是 paste 版、对面那份还是 sync 版——
        # 「中心改过＋对面还没拿到」这个窗口才是 R40 要兜的场景
        self.assertEqual(center.request_any(rec['id'])['step'], 'paste')
        self.assertEqual(chain.remote.request_any(rec['id'])['step'], 'sync')
        # 空格写法同 test_full_chain 第 2 步那处（R43 之后令牌首字符必是字母数字）
        self.assertEqual(chain.remote_cli(['doorkeeper-join', '--machine', 'OFFICE-PC',
                                           '--harness', 'zcode', '--token', rec['token']],
                                          sid='sess-dk-remote'), 0)
        chain.pump()
        self.assertIsNone(center.request_any(rec['id']))
        self.assertEqual(chain.remote.pending_requests(), [])
        self.assertEqual(chain.remote.claimed_requests(), [])
        self.assertEqual(center.doorkeeper_of('OFFICE-PC__zcode')['session_id'],
                         'sess-dk-remote')


class TestFileTransferFlow(_CliTestBase):
    """带附件消息的两条端到端流（设计 §5.4–§5.6、§5.9）：对面的 agent 发图给本机的 agent、
    本机的 agent 发大文件给对面。同步的那一步（对面队列 ⇄ 中心、中心收件箱 ⇄ 对面）照对账同步
    的归属表手工搬（夹具里没有 ssh）；传送用假通道（两个数据根之间拷文件）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)
    BIG = bytes(range(256)) * 4096          # 1 MiB

    def setUp(self):
        super().setUp()
        self.remote = Store(self.tmp / 'OFFICE-PC')
        write_json(self.remote.root / 'machine.json', {'machine': 'OFFICE-PC', 'installed_at': 1.0})
        self.store.register('main', 'sid-main', 'local', '')
        self.store.register('main2', 'sid-main2', 'OFFICE-PC', '')
        self.store.add_edge('main', 'main2')
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True,
                                python='py.exe', cli='cli.py')
        # 对面那份注册表的镜像：对账同步会把本中心写的主记录推过去，这里照搬
        mirror = self.remote.root / 'agents'
        mirror.mkdir(parents=True, exist_ok=True)
        record = json.loads((self.store.root / 'agents' / 'main2.json').read_text(encoding='utf-8'))
        write_json(mirror / 'main2.json', record)
        self.now = [now()]
        patcher = mock.patch.object(transfer, 'now', side_effect=lambda: self.now[0])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.channel = _FakeChannel({'local': self.store, 'OFFICE-PC': self.remote})
        self.sched = transfer.Scheduler(self.store, channel=self.channel)

    def pump(self, rounds=8):
        for _ in range(rounds):
            if not self.sched.step():
                return
            self.sched.wait_idle()
        raise AssertionError('推了 %d 轮还有活' % rounds)

    def sync_like(self, src, dst, prefix):
        """照对账同步的归属表搬一类文件（对面正本 → 中心，或中心正本 → 对面）。"""
        for f in sorted((src.root / prefix).glob('*.json')):
            target = dst.root / prefix / f.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f.read_text(encoding='utf-8'), encoding='utf-8')

    def run_remote(self, argv):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.remote.root)
        env['ZCODE_SESSION_ID'] = 'sid-main2'
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def hook_of(self, sid, data_root):
        # data_root 传的是数据根目录（Path），不是 Store 对象
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(Path(data_root))
        env['ZCODE_SESSION_ID'] = sid
        with mock.patch.dict(os.environ, env, clear=True):
            return cli.hook('UserPromptSubmit', {'session_id': sid, 'prompt': '你好'})

    def test_remote_agent_sends_a_screenshot_to_the_center_agent(self):
        # 对面的 main2：截图二维码发给本机的 main
        src = self.remote.root / 'qr.png'
        src.write_bytes(self.PNG)
        rc, out, err = self.run_remote(['send', '--body', '内网要登企业微信，帮我扫一下', '--file', str(src)])
        self.assertEqual(rc, 0, err)
        self.sync_like(self.remote, self.store, 'queue/msgs')           # 对账：对面的队列到中心
        run_once(self.store)                                            # router：main 收；文件还没到 → 暂存
        self.assertEqual(self.store.pending('msgs'), [])
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual((rec['from_machine'], list(rec['targets'])), ('OFFICE-PC', ['main']))
        self.assertEqual(self.inbox('main'), [])
        # 中间态：取（pull）的那段先报一点进度就停在闸门前——界面 transit 的 done 要在涨
        #（进度记在发件人机器名下，plan 的 Job('pull', 发件人机器, …)；缺口曾让界面永远「传输中 0 B」）
        gate = threading.Event()
        self.channel.gate[('pull', 'OFFICE-PC', _sha_of(self.PNG))] = gate
        self.sched.step()                                               # 派出取的那段
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            [m] = ui.snapshot(self.store)['groups'][0]['messages']
            if m['transit'] == {'done': 3, 'total': 24}:
                break
            time.sleep(0.05)
        gate.set()                                                      # 先放行：失败也不留悬着的传送线程
        self.assertEqual(m['transit'], {'done': 3, 'total': 24})
        self.sched.wait_idle()                                          # 在途的那段收了尾（送完会自己放行）
        self.pump()                                                     # 取完、放行、送达
        self.assertEqual([(j.direction, j.machine) for j in self.channel.calls], [('pull', 'OFFICE-PC')])
        text = self.hook_of('sid-main', self.store.root)                # main 开口：注入里有路径
        self.assertIn('附件 1 个（已放到本机', text)
        self.assertIn('1. qr.png  24 B  图片 —— %s' % (self.tmp / 'files' / 'main' / rec['msg']['id'] / '1-qr.png'),
                      text)
        self.assertIn('（用 Read 工具读这个路径就能看到画面）', text)
        self.assertTrue((self.tmp / 'files' / 'main' / rec['msg']['id'] / '1-qr.png').is_file())

    def test_center_agent_sends_a_big_file_to_the_remote_agent(self):
        src = self.tmp / 'setup.bin'
        src.write_bytes(self.BIG)
        rc, out, err = self._run(['send', '--body', '安装包发你', '--file', str(src)], sid='sid-main')
        self.assertEqual(rc, 0, err)
        run_once(self.store)                                            # main2 在对面：暂存
        self.pump()                                                     # 专线：送到对面的文件库
        self.assertEqual([(j.direction, j.machine) for j in self.channel.calls], [('push', 'OFFICE-PC')])
        sha = _sha_of(self.BIG)
        self.assertTrue((self.remote.root / 'blobs' / sha).is_file())
        self.sync_like(self.store, self.remote, 'inbox/main2')          # 对账：收件箱到对面
        text = self.hook_of('sid-main2', self.remote.root)
        self.assertIn('附件 1 个（已放到本机', text)
        self.assertIn('1. setup.bin  1.0 MB', text)
        self.assertNotIn('（用 Read 工具', text)                          # 不是图片：不给看图提示

    def inbox(self, name):
        folder = self.store.inbox_dir(name)
        return sorted(p.name for p in folder.glob('*.json')) if folder.is_dir() else []


if __name__ == '__main__':
    unittest.main()
