"""cli.py 测试：agent 侧（register/send/inbox/me 与 hook）+ 操作者侧 + 唤醒命令（whoami/wake-wait/doorkeeper 与 status 唤醒信息）。

所有用例通过 mock.patch.dict(os.environ, ..., clear=True) 重建环境：
本进程可能自带 ZCODE_SESSION_ID（在 zcode 会话里跑测试），必须清掉才能测"无会话"分支。
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from link import cli, ops, wake
from link.cli import bridge_model_install, hook, main
from link.ported import now, replace_retry, write_json
from link.store import Store

UUID1 = '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2'
# autoperm：PreToolUse 自动放行的 allow JSON（逐字——钩子运行器 schema 严格，形状漂移会被钉红）
ALLOW_JSON = '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}'


class _CliTestBase(unittest.TestCase):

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
        err = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = main(argv)
            except SystemExit as e:
                rc = e.code if isinstance(e.code, int) else 1
        return rc, out.getvalue(), err.getvalue()

    def _hook(self, event, payload):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        with mock.patch.dict(os.environ, env, clear=True):
            return hook(event, payload)


class TestCliAgent(_CliTestBase):

    # ---- send ----

    def test_send_requires_session_env(self):
        rc, out, _ = self._run(['send', '--body', 'x'], sid=None)
        self.assertEqual(rc, 1)

    def test_send_unregistered_session(self):
        rc, out, _ = self._run(['send', '--body', 'x'], sid='sid-ghost')
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.pending('msgs'), [])

    def test_send_enqueues_and_warns_router_down(self):
        self.store.register('A', 'sid-A', 'local', '')
        rc, out, _ = self._run(['send', '--body', '你好'], sid='sid-A')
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
        rc, out, _ = self._run(['register', '--desc', '会写代码'], sid='sid-new')
        self.assertEqual(rc, 0)
        pending = self.store.pending('regs')
        self.assertEqual(len(pending), 1)
        req = json.loads(pending[0].read_text(encoding='utf-8'))
        self.assertEqual(req['name'], 's1')
        self.assertEqual(req['session_id'], 'sid-new')
        self.assertIn('已入队', out)
        # 占名跳过：已有 s1 时下一个自动编号是 s2
        self.store.register('s1', 'sid-1', 'local', '')
        rc, out, _ = self._run(['register'], sid='sid-new2')
        reqs = [json.loads(p.read_text(encoding='utf-8'))
                for p in self.store.pending('regs')]
        req2 = [r for r in reqs if r['session_id'] == 'sid-new2'][0]
        self.assertEqual(req2['name'], 's2')

    def test_register_manual_prints_suggestion(self):
        # ui4：手工路径同样打印改名建议行（新会话把标题改成 <name>@link）
        rc, out, _err = self._run(['register', '--name', 'a1', '--desc', 'd'], sid='sess_y')
        self.assertEqual(rc, 0)
        self.assertIn('建议：调用 RenameSession 工具把本会话（sess_y）标题改为 a1@link。', out)

    def test_register_on_remote_stamps_machine_name(self):
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        rc, out, _err = self._run(['register', '--name', 'bob'], sid='sess-bob')
        # 对面注册只把机器名盖进注册请求，agent 记录归中心管——cli 不直接落记录；
        # 这里照 router 的裁决把队列里的请求落成记录，再验记录上的机器名
        from link.router import process_reg
        for p in self.store.pending('regs'):
            process_reg(json.loads(p.read_text(encoding='utf-8')), self.store)
        self.assertEqual((rc, self.store.agent('bob')['machine']), (0, 'OFFICE-PC'))

    # ---- register --request（ui3：按已交值守的创建请求自注册，表单值只进请求文件）----

    def agent_request(self, **over):
        """造一条界面会写的 agent 创建请求，并交到值守手里（认领进 claimed）。"""
        rec = {'kind': 'agent', 'harness': 'wb', 'name': '张三', 'desc': '表单里的说明',
               'caps_mode': 'manual', 'caps': [{'name': '查合同', 'desc': '能查合同台账'}]}
        rec.update(over)
        rec = self.store.write_request(rec)
        self.store.claim_requests('wb')
        return rec

    def test_register_request_happy_path(self):
        rec = self.agent_request()
        rc, out, _ = self._run(['register', '--request', rec['id']], sid='sid-new')
        self.assertEqual(rc, 0)
        pending = self.store.pending('regs')
        self.assertEqual(len(pending), 1)
        req = json.loads(pending[0].read_text(encoding='utf-8'))
        self.assertEqual(req['name'], '张三')
        self.assertEqual(req['harness'], 'wb')
        self.assertEqual(req['session_id'], 'sid-new')
        self.assertEqual(req['machine'], 'local')
        self.assertEqual(req['desc'], '表单里的说明')
        caps = self.store.pending('caps')
        self.assertEqual(len(caps), 1)
        creq = json.loads(caps[0].read_text(encoding='utf-8'))
        self.assertEqual(creq['name'], '张三')
        self.assertEqual(creq['session_id'], 'sid-new')
        self.assertEqual(creq['add'], [{'name': '查合同', 'desc': '能查合同台账'}])
        self.assertEqual(creq['remove'], [])
        self.assertIsNone(self.store.request(rec['id']))    # 请求销账：claimed 里文件没了
        self.assertIn('张三', out)
        self.assertIn('已入队', out)
        self.assertIn('不在线', out)                        # router 不在线提示照旧

    def test_register_request_writes_project_and_prints_suggestion(self):
        # ui4：请求带的 project（注册表标题）随注册链路落进入队的 regs 文件；
        # 末行建议新会话调用 RenameSession 把标题改为 <name>@link
        rec = self.agent_request(name='a1', project='link_anything')
        rc, out, _err = self._run(['register', '--request', rec['id']], sid='sess_x')
        self.assertEqual(rc, 0)
        self.assertIn('建议：调用 RenameSession 工具把本会话（sess_x）标题改为 a1@link。', out)
        pending = self.store.pending('regs')
        self.assertEqual(len(pending), 1)
        req = json.loads(pending[0].read_text(encoding='utf-8'))
        self.assertEqual(req['project'], 'link_anything')
        self.assertIsNone(self.store.request(rec['id']))    # 请求销账

    def test_register_request_auto_mode_ignores_caps(self):
        # auto 档：能力由新会话自己声明（caps --add），请求里带着 caps 也不入队
        rec = self.agent_request(caps_mode='auto')
        rc, out, _ = self._run(['register', '--request', rec['id']], sid='sid-new')
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.store.pending('regs')), 1)
        self.assertEqual(self.store.pending('caps'), [])
        self.assertIsNone(self.store.request(rec['id']))

    def test_register_request_rejects_bad_caps(self):
        # 手填能力有一条不过（说明换行）：整条拒绝——两个队列都空、请求留在 claimed
        rec = self.agent_request(caps=[{'name': '查合同', 'desc': '第一行\n第二行'}])
        rc, out, err = self._run(['register', '--request', rec['id']], sid='sid-new')
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.pending('regs'), [])
        self.assertEqual(self.store.pending('caps'), [])
        self.assertIsNotNone(self.store.request(rec['id']))
        self.assertIn('说明不能换行', err)

    def test_register_request_unknown_id(self):
        rc, out, err = self._run(['register', '--request', 'no-such-id'], sid='sid-new')
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.pending('regs'), [])
        self.assertIn('没有这个待创建请求', err)

    def test_register_request_wrong_kind(self):
        # 已交值守的建 harness 请求不是 agent 创建请求：同一句报错（harness 请求不再被
        # 闸门认领，这里直接把请求文件搬进 claimed 模拟已交值守）
        rec = self.store.write_request({'kind': 'harness', 'harness': 'wb', 'token': 't1'})
        replace_retry(self.store.requests_dir / 'pending' / (rec['id'] + '.json'),
                      self.store.requests_dir / 'claimed' / (rec['id'] + '.json'))
        rc, out, err = self._run(['register', '--request', rec['id']], sid='sid-new')
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.pending('regs'), [])
        self.assertIn('没有这个待创建请求', err)

    def test_register_request_requires_session_env(self):
        rec = self.agent_request()
        rc, out, err = self._run(['register', '--request', rec['id']], sid=None)
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.pending('regs'), [])
        self.assertIsNotNone(self.store.request(rec['id']))    # 没到消费那一步
        self.assertIn('ZCODE_SESSION_ID', err)

    def test_register_request_conflicts_with_name_or_desc(self):
        # --request 与 --name/--desc 互斥：同给报错，什么都不入队、请求不消费
        rec = self.agent_request()
        rc, _, err = self._run(['register', '--request', rec['id'], '--name', '李四'],
                               sid='sid-new')
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.pending('regs'), [])
        self.assertEqual(self.store.pending('caps'), [])
        self.assertIsNotNone(self.store.request(rec['id']))
        rc, _, err = self._run(['register', '--request', rec['id'], '--desc', '手工说明'],
                               sid='sid-new')
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.pending('regs'), [])
        self.assertIsNotNone(self.store.request(rec['id']))

    # ---- me / inbox ----

    def test_me_prints_channel(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('A', 'B', one_way=True)
        rc, out, _ = self._run(['me'], sid='sid-A')
        self.assertEqual(rc, 0)
        self.assertIn('A', out)
        self.assertIn('只能发', out)

    def test_inbox_prints_messages(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.deliver('A', {'id': 'm1', 'from': 'B', 'body': '你好', 'ts': 1})
        rc, out, _ = self._run(['inbox'], sid='sid-A')
        self.assertEqual(rc, 0)
        self.assertIn('你好', out)
        rc, out, _ = self._run(['inbox'], sid='sid-A')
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


class TestCliOperator(_CliTestBase):

    def _edges(self):
        return sorted(p.name for p in self.store.edges_dir.glob('*.json'))

    def test_script_invocation_by_absolute_path(self):
        # hooks 配置里的命令是绝对路径直调 cli.py——不能依赖 cwd 在项目根
        cli = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        r = subprocess.run([sys.executable, str(cli), '--help'],
                           capture_output=True, env=env, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([sys.executable, str(cli), 'me'],
                           capture_output=True, env=env, text=True)
        self.assertEqual(r.returncode, 1)  # 无会话环境 → rc 1，而非 import 崩溃

    # ---- 防线 ----

    def test_operator_refused_in_session(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        # 终端里正常执行
        rc, out, _ = self._run(['graph'], sid=None)
        self.assertEqual(rc, 0)
        # 会话内一律拒绝，数据无变化
        rc, out, err = self._run(['graph'], sid='sid-A')
        self.assertEqual(rc, 2)
        rc, out, err = self._run(['connect', 'A', 'B'], sid='sid-A')
        self.assertEqual(rc, 2)
        self.assertEqual(self._edges(), [])
        self.assertEqual(self.store.pending('topo'), [])

    def test_install_is_an_operator_command(self):
        rc, _out, err = self._run(['install'], sid='sess-in-session')
        self.assertEqual(rc, 2)
        self.assertIn('操作者命令', err)

    # ---- agents ----

    def test_agents_lists_caps(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        self.store.set_caps('B', [{'name': '查合同', 'desc': '能查合同台账'}])
        rc, out, _ = self._run(['agents'], sid=None)
        self.assertEqual(rc, 0)
        lines = {line.split()[0]: line for line in out.splitlines()}
        self.assertTrue(lines['B'].endswith('能力项：查合同'), lines['B'])
        self.assertNotIn('能力项', lines['A'])

    # ---- 接线 ----

    def test_connect_one_way_and_topo_event(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        rc, out, _ = self._run(['connect', 'A', 'B', '--one-way'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('A__B.json', self._edges())
        self.assertNotIn('B__A.json', self._edges())
        topo = self.store.pending('topo')
        self.assertEqual(len(topo), 1)
        evt = json.loads(topo[0].read_text(encoding='utf-8'))
        self.assertEqual(set(evt['names']), {'A', 'B'})

    def test_connect_unknown_agent_refused(self):
        # I1：拼错名字的接线不得静默成功——那是消息黑洞
        self.store.register('A', 'sid-A', 'local', '')
        rc, out, err = self._run(['connect', 'A', 'Ghost'], sid=None)
        self.assertEqual(rc, 1)
        self.assertEqual(self._edges(), [])
        self.assertEqual(self.store.pending('topo'), [])
        rc, out, err = self._run(['disconnect', 'A', 'Ghost'], sid=None)
        self.assertEqual(rc, 1)

    def test_connect_both_ways(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        rc, out, _ = self._run(['connect', 'A', 'B'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('A__B.json', self._edges())
        self.assertIn('B__A.json', self._edges())

    def test_disconnect_removes_both(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('A', 'B')
        rc, out, _ = self._run(['disconnect', 'A', 'B'], sid=None)
        self.assertEqual(rc, 0)
        self.assertEqual(self._edges(), [])
        self.assertEqual(len(self.store.pending('topo')), 1)

    def test_graph_output(self):
        for n in ('A', 'B', 'C'):
            self.store.register(n, 'sid-' + n, 'local', '')
        self.store.add_edge('A', 'B', one_way=True)
        self.store.add_edge('A', 'C', one_way=True)
        rc, out, _ = self._run(['graph'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('A → B, C', out)
        self.assertIn('B', out)

    # ---- 状态 ----

    def test_status_router_down_and_up(self):
        rc, out, _ = self._run(['status'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('不在线', out)
        self.store.write_heartbeat()
        self.store.enqueue_msg('A', 'x')
        self.store.enqueue_reg('N', 'sid-N', 'local', '')
        rc, out, _ = self._run(['status'], sid=None)
        self.assertIn('在线', out)
        self.assertIn('msgs=1', out)
        self.assertIn('regs=1', out)

    # ---- hooks 安装 ----

    def test_hooks_on_writes_structure(self):
        cfg_path = self.tmp / 'config.json'
        cfg_path.write_text(json.dumps({'other': 'x', 'mcpServers': {'a': {}}}), encoding='utf-8')
        with mock.patch('link.remote.hook_paths', return_value=('py', 'C:/x/cli.py')):
            rc, out, _ = self._run(['hooks', 'on', '--config', str(cfg_path)], sid=None)
            self.assertEqual(rc, 0)
            cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
            self.assertEqual(cfg['other'], 'x')  # 其他键保留
            hooks = cfg['hooks']
            self.assertTrue(hooks['enabled'])
            for event in ('UserPromptSubmit', 'PostToolUse'):
                entry = hooks['events'][event][0]['hooks'][0]
                self.assertEqual(entry, cli.hook_cmd(event))

    def test_hooks_off_leaves_foreign_hooks(self):
        # I3 后语义：非本工具写入的 hooks 结构不动——只摘我们自己的事件
        cfg_path = self.tmp / 'config.json'
        cfg_path.write_text(json.dumps(
            {'other': 'x', 'hooks': {'enabled': False}}), encoding='utf-8')
        rc, out, _ = self._run(['hooks', 'off', '--config', str(cfg_path)], sid=None)
        self.assertEqual(rc, 0)
        cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
        self.assertEqual(cfg['hooks'], {'enabled': False})  # 外来结构原样保留
        self.assertEqual(cfg['other'], 'x')

    def test_hooks_config_missing_errors(self):
        missing = self.tmp / 'missing.json'
        rc, out, err = self._run(['hooks', 'on', '--config', str(missing)], sid=None)
        self.assertNotEqual(rc, 0)
        self.assertFalse(missing.exists())

    # ---- I3：用户已有 hooks 保留、幂等、精确卸载、写前备份 ----

    def _config_with_user_hook(self):
        cfg_path = self.tmp / 'config.json'
        user_hook = [{'hooks': [{'type': 'process', 'command': 'other.exe',
                                 'args': ['x'], 'timeoutMs': 5000}]}]
        cfg_path.write_text(json.dumps(
            {'other': 'x',
             'hooks': {'enabled': True, 'events': {'PreToolUse': user_hook}}}),
            encoding='utf-8')
        return cfg_path, user_hook

    def test_hooks_on_preserves_user_hooks_and_idempotent(self):
        cfg_path, user_hook = self._config_with_user_hook()
        with mock.patch('link.remote.hook_paths', return_value=('py', 'C:/x/cli.py')):
            rc, out, _ = self._run(['hooks', 'on', '--config', str(cfg_path)], sid=None)
            self.assertEqual(rc, 0)
            cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
            # autoperm 后我们也在 PreToolUse 注册一条：用户的保留、我们的追加在后
            ours_pretool = {'hooks': [cli.hook_cmd('PreToolUse')]}
            self.assertEqual(cfg['hooks']['events']['PreToolUse'],
                             [user_hook[0], ours_pretool])  # 用户的保留＋我们的一条
            self.assertEqual(len(cfg['hooks']['events']['UserPromptSubmit']), 1)
            self.assertEqual(len(cfg['hooks']['events']['PostToolUse']), 1)
            # 写前备份存在，且内容是改前原文
            bak = self.tmp / 'config.json.link-bak'
            self.assertTrue(bak.exists())
            bak_cfg = json.loads(bak.read_text(encoding='utf-8'))
            self.assertEqual(bak_cfg['hooks']['events'], {'PreToolUse': user_hook})
            # 重复 on 幂等：不重复插入
            self._run(['hooks', 'on', '--config', str(cfg_path)], sid=None)
            cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
            self.assertEqual(len(cfg['hooks']['events']['UserPromptSubmit']), 1)
            self.assertEqual(cfg['hooks']['events']['PreToolUse'],
                             [user_hook[0], ours_pretool])

    def test_hooks_off_removes_only_our_entries(self):
        cfg_path, user_hook = self._config_with_user_hook()
        with mock.patch('link.remote.hook_paths', return_value=('py', 'C:/x/cli.py')):
            self._run(['hooks', 'on', '--config', str(cfg_path)], sid=None)
        rc, out, _ = self._run(['hooks', 'off', '--config', str(cfg_path)], sid=None)
        self.assertEqual(rc, 0)
        cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
        events = cfg['hooks']['events']
        self.assertNotIn('UserPromptSubmit', events)   # 我们的被摘除
        self.assertNotIn('PostToolUse', events)
        self.assertEqual(events['PreToolUse'], user_hook)  # 用户的保留

    def test_hooks_off_all_ours_removes_key(self):
        cfg_path = self.tmp / 'config.json'
        cfg_path.write_text(json.dumps({'other': 'x'}), encoding='utf-8')
        with mock.patch('link.remote.hook_paths', return_value=('py', 'C:/x/cli.py')):
            self._run(['hooks', 'on', '--config', str(cfg_path)], sid=None)
        rc, out, _ = self._run(['hooks', 'off', '--config', str(cfg_path)], sid=None)
        self.assertEqual(rc, 0)
        cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
        self.assertNotIn('hooks', cfg)   # 只剩我们的事件时，整个键消失
        self.assertEqual(cfg['other'], 'x')

    # ---- bridge（操作者命令：写数据根的 bridge.json） ----

    def _bridge_cfg(self):
        return json.loads((self.tmp / 'bridge.json').read_text(encoding='utf-8'))

    def test_bridge_refused_in_session(self):
        # 操作者防线：会话内一律拒绝（rc 2），配置不落盘
        rc, out, err = self._run(['bridge', 'on'], sid='sid-A')
        self.assertEqual(rc, 2)
        self.assertIn('操作者命令', err)
        self.assertFalse((self.tmp / 'bridge.json').exists())

    def test_bridge_on_writes_true_with_default_port(self):
        rc, out, _ = self._run(['bridge', 'on'], sid=None)
        self.assertEqual(rc, 0)
        self.assertEqual(self._bridge_cfg(), {'workbuddy': True, 'port': 8765})
        self.assertNotIn('需重启', out)                      # router 不在线：不提示重启

    def test_bridge_on_preserves_existing_port(self):
        # 已有的 port 字段原样保留（换端口是手改配置的事，on/off 不动它）
        write_json(self.tmp / 'bridge.json', {'workbuddy': False, 'port': 9999})
        rc, _, _ = self._run(['bridge', 'on'], sid=None)
        self.assertEqual(rc, 0)
        self.assertEqual(self._bridge_cfg(), {'workbuddy': True, 'port': 9999})

    def test_bridge_off_writes_false(self):
        write_json(self.tmp / 'bridge.json', {'workbuddy': True})
        rc, _, _ = self._run(['bridge', 'off'], sid=None)
        self.assertEqual(rc, 0)
        self.assertEqual(self._bridge_cfg(), {'workbuddy': False})

    def test_bridge_off_preserves_port(self):
        write_json(self.tmp / 'bridge.json', {'workbuddy': True, 'port': 9999})
        rc, _, _ = self._run(['bridge', 'off'], sid=None)
        self.assertEqual(rc, 0)
        self.assertEqual(self._bridge_cfg(), {'workbuddy': False, 'port': 9999})

    def test_bridge_status_off_on_fresh_root(self):
        # 新数据根：读不出按关
        rc, out, _ = self._run(['bridge'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('workbuddy 桥：关', out)

    def test_bridge_status_on_and_off_by_config(self):
        write_json(self.tmp / 'bridge.json', {'workbuddy': True})
        rc, out, _ = self._run(['bridge'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('workbuddy 桥：开', out)
        write_json(self.tmp / 'bridge.json', {'workbuddy': False})
        rc, out, _ = self._run(['bridge'], sid=None)
        self.assertIn('workbuddy 桥：关', out)

    def test_bridge_on_hints_restart_when_router_online(self):
        self.store.write_heartbeat()
        rc, out, _ = self._run(['bridge', 'on'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('需重启 router 生效', out)

    # ---- bridge model（Task 9：把供应商装进 ZCode v2/provider_config.json） ----

    def _write_provider_cfg(self, tweak=None):
        """三个原供应商的结构简化版（照真实 v2/provider_config.json 脱敏：同样的
        三键形状，密钥换占位）。tweak 注入漂移（schemaVersion/键形状）。"""
        cfg = {
            'schemaVersion': 1,
            'config': {
                'providerOrder': ['bigmodel-standard-api', 'changan-intranet', 'new-provider'],
                'providerConfigRules': {'providerRules': [
                    {'providerId': 'bigmodel-standard-api', 'providerName': 'BigModel API',
                     'templateId': 'bigmodel-standard-api',
                     'config': {'group': 'standard-personal',
                                'access': {'type': None, 'apiKey': ''},
                                'api': {'type': None, 'baseUrl': None},
                                'personalModelIds': [], 'modelOrder': []}},
                    {'providerId': 'changan-intranet', 'providerName': '内网模型', 'templateId': None,
                     'config': {'group': 'standard-personal',
                                'access': {'type': 'api-key', 'apiKey': 'k-1'},
                                'api': {'type': 'anthropic-messages',
                                        'baseUrl': 'http://127.0.0.1:8712/api'},
                                'personalModelIds': ['12712:glm-5.3'],
                                'modelOrder': ['12712:glm-5.3']}},
                    {'providerId': 'new-provider', 'providerName': 'baobao', 'templateId': None,
                     'config': {'group': 'standard-personal',
                                'access': {'type': 'api-key', 'apiKey': 'k-2'},
                                'api': {'type': 'anthropic-messages',
                                        'baseUrl': 'http://127.0.0.1:8712/api'},
                                'personalModelIds': ['12947:glm-5.3'],
                                'modelOrder': ['12947:glm-5.3']}},
                ]},
                'modelConfigRules': {'providerModelRules': [
                    {'modelId': '12712:glm-5.3', 'providerId': 'changan-intranet',
                     'config': {'enabled': True}},
                    {'modelId': '12947:glm-5.3', 'providerId': 'new-provider',
                     'config': {'enabled': True}},
                ]},
            },
        }
        if tweak:
            tweak(cfg)
        path = self.tmp / 'provider_config.json'
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
        return path

    def _installed_rule(self, cfg):
        return [r for r in cfg['config']['providerConfigRules']['providerRules']
                if r['providerId'] == 'workbuddy-bridge'][0]

    def test_bridge_model_install_appends_three_lists(self):
        cfg_path = self._write_provider_cfg()
        ok, note = bridge_model_install(self.store, cfg_path)
        self.assertTrue(ok)
        self.assertIn('已安装', note)
        cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
        conf = cfg['config']
        # 三个列表各多一项：providerOrder 尾部追加 workbuddy-bridge、供应商规则、模型规则
        self.assertEqual(conf['providerOrder'],
                         ['bigmodel-standard-api', 'changan-intranet', 'new-provider',
                          'workbuddy-bridge'])
        self.assertEqual(len(conf['providerConfigRules']['providerRules']), 4)
        self.assertEqual(len(conf['modelConfigRules']['providerModelRules']), 3)
        # 安装结构照 spec §11：名称、模板、分组、access、api、模型清单
        rule = self._installed_rule(cfg)
        self.assertEqual(rule['providerName'], 'WorkBuddy 桥')
        self.assertIsNone(rule['templateId'])
        rc = rule['config']
        self.assertEqual(rc['group'], 'standard-personal')
        self.assertEqual(rc['access']['type'], 'api-key')
        self.assertTrue(rc['access']['apiKey'])          # 随机占位：非空即够 schema
        self.assertEqual(rc['api'], {'type': 'anthropic-messages',
                                     'baseUrl': 'http://127.0.0.1:8765/api'})  # 缺省端口
        self.assertEqual(rc['personalModelIds'], ['workbuddy:chat'])
        self.assertEqual(rc['modelOrder'], ['workbuddy:chat'])
        mrule = [m for m in conf['modelConfigRules']['providerModelRules']
                 if m['modelId'] == 'workbuddy:chat'][0]
        self.assertEqual(mrule, {'modelId': 'workbuddy:chat', 'providerId': 'workbuddy-bridge',
                                 'config': {'enabled': True}})
        # 原有三个供应商原样保留
        self.assertEqual(conf['providerConfigRules']['providerRules'][0]['providerId'],
                         'bigmodel-standard-api')

    def test_bridge_model_install_idempotent(self):
        cfg_path = self._write_provider_cfg()
        self.assertTrue(bridge_model_install(self.store, cfg_path)[0])
        once = json.loads(cfg_path.read_text(encoding='utf-8'))
        self.assertTrue(bridge_model_install(self.store, cfg_path)[0])
        # 二装不重复：整块替换后逐字段一致（占位 apiKey 也是确定形状的一部分，二装换新无妨——
        # 这里比对的是结构与数量，占位值本身不进契约）
        twice = json.loads(cfg_path.read_text(encoding='utf-8'))
        self.assertEqual(
            [r['providerId'] for r in twice['config']['providerConfigRules']['providerRules']],
            [r['providerId'] for r in once['config']['providerConfigRules']['providerRules']])
        self.assertEqual(twice['config']['providerOrder'],
                         once['config']['providerOrder'])
        self.assertEqual(twice['config']['modelConfigRules']['providerModelRules'],
                         once['config']['modelConfigRules']['providerModelRules'])

    def test_bridge_model_install_uses_port_from_bridge_json(self):
        # baseUrl 端口取 bridge.json 的 port：9999 时 url 含 9999
        write_json(self.tmp / 'bridge.json', {'workbuddy': True, 'port': 9999})
        cfg_path = self._write_provider_cfg()
        self.assertTrue(bridge_model_install(self.store, cfg_path)[0])
        cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
        self.assertEqual(self._installed_rule(cfg)['config']['api']['baseUrl'],
                         'http://127.0.0.1:9999/api')

    def test_bridge_model_remove_extracts_and_restores_equivalent(self):
        cfg_path = self._write_provider_cfg()
        original = json.loads(cfg_path.read_text(encoding='utf-8'))
        self.assertTrue(bridge_model_install(self.store, cfg_path)[0])
        ok, note = bridge_model_install(self.store, cfg_path, remove=True)
        self.assertTrue(ok)
        self.assertIn('已摘除', note)
        # 精确摘净：规则、order、模型条目全摘——与原文件逐字段等价
        self.assertEqual(json.loads(cfg_path.read_text(encoding='utf-8')), original)

    def test_bridge_model_remove_without_install_is_equivalent(self):
        # 没装过也能摘：幂等，与原文件等价
        cfg_path = self._write_provider_cfg()
        original = json.loads(cfg_path.read_text(encoding='utf-8'))
        ok, _ = bridge_model_install(self.store, cfg_path, remove=True)
        self.assertTrue(ok)
        self.assertEqual(json.loads(cfg_path.read_text(encoding='utf-8')), original)

    def test_bridge_model_drift_schema_version(self):
        cfg_path = self._write_provider_cfg(lambda c: c.update(schemaVersion=2))
        before = cfg_path.read_text(encoding='utf-8')
        ok, note = bridge_model_install(self.store, cfg_path)
        self.assertFalse(ok)
        # 手动三步：设置里加 anthropic-messages 供应商、baseUrl、apiKey
        self.assertIn('手动', note)
        self.assertIn('anthropic-messages', note)
        self.assertIn('baseUrl', note)
        self.assertIn('apiKey', note)
        # 拒改：文件一字不动
        self.assertEqual(cfg_path.read_text(encoding='utf-8'), before)

    def test_bridge_model_drift_missing_model_config_rules(self):
        cfg_path = self._write_provider_cfg(
            lambda c: c['config'].pop('modelConfigRules'))
        before = cfg_path.read_text(encoding='utf-8')
        ok, note = bridge_model_install(self.store, cfg_path)
        self.assertFalse(ok)
        self.assertIn('手动', note)
        self.assertEqual(cfg_path.read_text(encoding='utf-8'), before)

    def test_bridge_model_readback_mismatch_not_half_written(self):
        # Review Focus 5：写入后读回不等 → 从备份恢复原文件，不半写
        cfg_path = self._write_provider_cfg()
        before = cfg_path.read_text(encoding='utf-8')
        with mock.patch('link.cli.read_text_retry',
                        side_effect=[before, '{"zzz": 1}']):   # 第一次读原文，回读到别的
            ok, note = bridge_model_install(self.store, cfg_path)
        self.assertFalse(ok)
        self.assertIn('未半写', note)
        self.assertEqual(cfg_path.read_text(encoding='utf-8'), before)

    def test_bridge_model_cmd_refused_in_session(self):
        # 操作者防线沿用：bridge 命令整体过 require_operator_terminal
        rc, out, err = self._run(['bridge', 'model'], sid='sid-A')
        self.assertEqual(rc, 2)
        self.assertIn('操作者命令', err)

    def test_bridge_model_cmd_success_and_remove(self):
        cfg_path = self._write_provider_cfg()
        original = json.loads(cfg_path.read_text(encoding='utf-8'))
        with mock.patch('link.cli._provider_config_path', return_value=cfg_path):
            rc, out, err = self._run(['bridge', 'model'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('已安装', out)
        self.assertIn('workbuddy-bridge', out)
        with mock.patch('link.cli._provider_config_path', return_value=cfg_path):
            rc, out, err = self._run(['bridge', 'model', '--remove'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('已摘除', out)
        self.assertEqual(json.loads(cfg_path.read_text(encoding='utf-8')), original)

    def test_bridge_model_cmd_drift_returns_1_with_manual_steps(self):
        cfg_path = self._write_provider_cfg(lambda c: c.update(schemaVersion=2))
        with mock.patch('link.cli._provider_config_path', return_value=cfg_path):
            rc, out, err = self._run(['bridge', 'model'], sid=None)
        self.assertEqual(rc, 1)
        self.assertIn('手动', out)

    def test_bridge_model_cmd_missing_file(self):
        missing = self.tmp / 'nope.json'
        with mock.patch('link.cli._provider_config_path', return_value=missing):
            rc, out, err = self._run(['bridge', 'model'], sid=None)
        self.assertEqual(rc, 1)
        self.assertIn('不存在', err)


class TestCliHookGate(_CliTestBase):

    def setUp(self):
        super().setUp()
        # ui4 裁定：先建一份新鲜的项目注册表——安静轮的巡检照旧拦下（三段全空才拦），
        # 不被到期同步块放行
        self.store.projects_add('a=%s=local' % UUID1)
        self.store.projects_commit()

    def _run_hook_subprocess(self, sid, prompt):
        # 真实调用形状：hooks 按绝对路径直调 cli.py，stdin 是 JSON
        cli = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        payload = json.dumps({'session_id': sid, 'prompt': prompt}).encode('utf-8')
        return subprocess.run([sys.executable, str(cli), 'hook', 'UserPromptSubmit'],
                              input=payload, capture_output=True, env=env)

    def test_gate_exit_codes_and_injection(self):
        self.store.register('A', 'sid-A', 'local', '')   # ui3：认领按部门——请求得挂在注册过的（zcode）agent 名下才认得出部门
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        r = self._run_hook_subprocess('sess_dk', wake.PATROL_PROMPT)
        self.assertEqual((r.returncode, r.stdout), (2, b''))         # 没有请求 → 拦下，不注入
        self.store.request_wake('A', 'sid-A')
        r = self._run_hook_subprocess('sess_dk', wake.PATROL_PROMPT)
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout.decode('utf-8'))
        self.assertEqual(out['hookSpecificOutput']['hookEventName'], 'UserPromptSubmit')
        self.assertIn('sid-A', out['hookSpecificOutput']['additionalContext'])

    def test_unregistered_patrol_is_blocked_with_reason(self):
        self.store.request_wake('A', 'sid-A')
        r = self._run_hook_subprocess('sess_other', wake.PATROL_PROMPT)
        self.assertEqual((r.returncode, r.stdout), (2, b''))         # 未登记：拦下并说明原因
        self.assertIn('不是登记的值守会话', r.stderr.decode('utf-8'))
        self.assertEqual(len(self.store.pending_wake()), 1)

    def test_trigger_with_empty_inbox_is_blocked(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.deliver('A', {'id': 'm1', 'from': 'B', 'body': '你好', 'ts': 1})
        r = self._run_hook_subprocess('sid-A', wake.TRIGGER)
        self.assertEqual(r.returncode, 0)                            # 有信：注入，放行
        text = json.loads(r.stdout.decode('utf-8'))['hookSpecificOutput']['additionalContext']
        self.assertIn('你好', text)
        r = self._run_hook_subprocess('sid-A', wake.TRIGGER)
        self.assertEqual((r.returncode, r.stdout), (2, b''))         # 收件箱已空：拦下，不空跑
        self.assertIn('收件箱为空', r.stderr.decode('utf-8'))
        r = self._run_hook_subprocess('sid-A', '随便说点什么')          # 普通提示不受影响
        self.assertEqual((r.returncode, r.stdout), (0, b''))

    def test_reworded_trigger_with_empty_inbox_is_blocked(self):
        # M3：值守模型在触发语后面多写一句，目标侧的空触发语拦截照样生效
        self.store.register('A', 'sid-A', 'local', '')
        text = self._hook('UserPromptSubmit',
                          {'session_id': 'sid-A', 'prompt': wake.TRIGGER + '，谢谢。'})
        self.assertIsInstance(text, wake.Blocked)

    def test_ordinary_prompt_in_doorkeeper_session_unchanged(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.assertIsNone(self._hook('UserPromptSubmit', {'session_id': 'sess_dk', 'prompt': '你好'}))

    # ---- I3：闸门自身出错 ----

    def _break_doorkeeper_file(self):
        (self.tmp / 'doorkeeper.json').write_text('不是 JSON', encoding='utf-8')

    def test_gate_error_blocks_patrol(self):
        # 闸门出错时巡检要拦下：放行的话巡检进模型，每分钟重复一次。
        # （ui3 之前用损坏的登记文件触发这一支；is_doorkeeper 改走宽容的 list_doorkeepers 后，
        # 坏登记读作"没登记"，照旧拦下但走的是另一条分支——所以这里直接让闸门抛错）
        with mock.patch.object(wake, 'gate', side_effect=RuntimeError('闸门坏了')):
            text = self._hook('UserPromptSubmit',
                              {'session_id': 'sess_dk', 'prompt': wake.PATROL_PROMPT})
        self.assertIsInstance(text, wake.Blocked)
        self.assertIn('闸门出错', text.reason)
        self.assertTrue((self.tmp / 'log' / 'hook-errors.log').exists())   # 日志照记

    def test_gate_error_leaves_ordinary_prompt_unchanged(self):
        self._break_doorkeeper_file()
        r = self._run_hook_subprocess('sid-ghost', '随便说点什么')
        self.assertEqual((r.returncode, r.stdout), (0, b''))

    def test_gate_error_ordinary_prompt_still_runs_normal_flow(self):
        # 普通提示走不到闸门会出错的那一段（不是巡检就直接返回），上面那条用例碰不到 except 分支。
        # 这里让闸门本身抛错，钉住「出错也照旧放行，后面的收取与注入一步不少」
        self.store.register('A', 'sid-A', 'local', '')
        self.store.deliver('A', {'id': 'm1', 'from': 'B', 'body': '你好', 'ts': 1})
        with mock.patch.object(wake, 'gate', side_effect=RuntimeError('闸门坏了')):
            text = self._hook('UserPromptSubmit', {'session_id': 'sid-A', 'prompt': '你好'})
        self.assertIn('你好', text)
        self.assertTrue((self.tmp / 'log' / 'hook-errors.log').exists())

    # ---- M1：stderr 写失败不改变「退出 2」 ----

    def test_block_still_exits_2_when_stderr_is_unwritable(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        payload = json.dumps({'session_id': 'sess_dk', 'prompt': wake.PATROL_PROMPT}).encode('utf-8')
        broken = mock.Mock()
        broken.buffer.write.side_effect = OSError('stderr 已关闭')
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch('sys.stdin', io.TextIOWrapper(io.BytesIO(payload))), \
                mock.patch('sys.stderr', broken), contextlib.redirect_stdout(io.StringIO()):
            rc = main(['hook', 'UserPromptSubmit'])
        self.assertEqual(rc, 2)   # 拦下的决定不因写不出原因而变成放行
        self.assertTrue((self.tmp / 'log' / 'hook-errors.log').exists())


class TestCliHookPreToolUse(_CliTestBase):
    """autoperm：PreToolUse 自动放行——注册/值守/预登记标记三段判定＋开场白写标记＋hooks 注册。

    payload 形状照 2026-12-02 spike 实测：sessionId/mode/riskLevel，无工具名与命令内容。
    本类的 _hook 覆写基类：固定带 ZCODE_SESSION_ID（开场白写标记在 payload 不带会话 ID 时
    从环境取），并捕获 stdout（PreToolUse 的放行决策只体现在 stdout，返回值恒 None）。
    """

    def _hook(self, event, payload, sid='sess_new'):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        env['ZCODE_SESSION_ID'] = sid
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out):
            hook(event, payload)
        return out.getvalue()

    def _capture_pretool_use(self, sid, with_session_id=True):
        payload = {'mode': 'build', 'riskLevel': 'high'}
        if with_session_id:
            payload['sessionId'] = sid
        return self._hook('PreToolUse', payload, sid=sid)

    def _marker_files(self):
        d = self.tmp / 'preagents'
        return sorted(f.name for f in d.glob('*.json')) if d.is_dir() else []

    def test_hook_pretool_use_allow_json_literal(self):
        # 注册过的 agent：stdout 逐字等于 allow JSON（形状漂移会被钉红）
        self.store.register('a1', 'sess_a1', 'local', 'd')
        out = self._capture_pretool_use('sess_a1')
        self.assertEqual(out.strip(), ALLOW_JSON)

    def test_hook_pretool_use_allows_doorkeeper(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.assertEqual(self._capture_pretool_use('sess_dk').strip(), ALLOW_JSON)

    def test_hook_pretool_use_silent_for_strangers(self):
        self.assertEqual(self._capture_pretool_use('sess_stranger'), '')

    def test_hook_pretool_use_sid_falls_back_to_env(self):
        # 裁定：payload 缺 sessionId 时回落 ZCODE_SESSION_ID 环境变量
        self.store.register('a1', 'sess_env', 'local', '')
        self.assertEqual(self._capture_pretool_use('sess_env', with_session_id=False).strip(),
                         ALLOW_JSON)

    def test_hook_pretool_use_marker_allows_when_fresh(self):
        # UserPromptSubmit 看到固定开场白写下标记后，PreToolUse 放行
        self._hook('UserPromptSubmit', {'prompt': '你是 link_anything 的 agent。先用 Bash 运行 xx。'})
        self.assertEqual(self._capture_pretool_use('sess_new').strip(), ALLOW_JSON)

    def test_hook_pretool_use_marker_ttl_and_prune(self):
        # 手写一份过期标记（ts 拨回 700 秒前）→ 不放行；再触发一次开场白写标记 → 旧文件被删
        d = self.tmp / 'preagents'
        d.mkdir(parents=True)
        write_json(d / 'sess_old.json', {'ts': now() - 700})
        self.assertEqual(self._capture_pretool_use('sess_old'), '')
        self._hook('UserPromptSubmit', {'prompt': '你是 link_anything 的 agent。用 Bash 运行 x'},
                   sid='sess_new')
        self.assertEqual(self._marker_files(), ['sess_new.json'])   # 过期的被懒清理

    def test_hook_pretool_use_corrupt_marker_is_not_fresh(self):
        # 手改坏掉的标记：读不出＝不放行（也不抛）
        d = self.tmp / 'preagents'
        d.mkdir(parents=True)
        (d / 'sess_bad.json').write_text('不是 JSON', encoding='utf-8')
        self.assertEqual(self._capture_pretool_use('sess_bad'), '')

    def test_user_prompt_submit_marker_prefix_exact(self):
        for prompt in ('你是 link_anything 的 agent', '帮我看看你是 link_anything 的 agent。先用 Bash 运行 x',
                       '你是 link_anything 的值守会话', '你好',
                       '你是 link_anything qa 部门的值守会话。你不是 agent'):    # 旧 harness 版：模板已换，不再认
            self._hook('UserPromptSubmit', {'prompt': prompt})
            self.assertEqual(self._marker_files(), [])   # 差一个字都不算
        for prompt in ('你是 link_anything 的 agent。用 Bash 运行 x',            # manual 版
                       '你是 link_anything 的 agent。先用 Bash 运行 x',          # auto 版
                       '你是 link_anything 的值守会话。你现在只做下面三步',      # 手工值守
                       '你是 link_anything qa 机器上 zcode 部门的守护会话。你不是 agent'):  # harness 版（贴话）
            self._hook('UserPromptSubmit', {'prompt': prompt})
            self.assertEqual(len(self._marker_files()), 1)

    def test_hook_pretool_use_swallows_errors(self):
        # store 读不了（构造抛错）：静默退出、无输出；payload 不是对象：同样静默
        with mock.patch('link.cli._store', side_effect=RuntimeError('store 坏了')):
            self.assertEqual(self._capture_pretool_use('sess_x'), '')
        self.assertEqual(self._hook('PreToolUse', None, sid='sess_x'), '')

    def test_hook_pretool_use_subprocess_exact_output(self):
        # 真实调用形状（照 TestCliHookGate._run_hook_subprocess）：进程级钉死退出 0＋stdout 逐字节
        cli = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        self.store.register('a1', 'sess_a1', 'local', '')
        payload = json.dumps({'sessionId': 'sess_a1', 'mode': 'build',
                              'riskLevel': 'high'}).encode('utf-8')
        r = subprocess.run([sys.executable, str(cli), 'hook', 'PreToolUse'],
                           input=payload, capture_output=True, env=env)
        # 逐字节含尾随换行：spike 用 print() 实测放行成功；文本模式 stdout 会把 \n 换成
        # os.linesep（本机 \r\n）——write(... + '\n') 与 print() 走同一翻译，字节一致
        self.assertEqual((r.returncode, r.stdout),
                         (0, ALLOW_JSON.encode('utf-8') + os.linesep.encode()))
        payload = json.dumps({'sessionId': 'sess_stranger', 'mode': 'build'}).encode('utf-8')
        r = subprocess.run([sys.executable, str(cli), 'hook', 'PreToolUse'],
                           input=payload, capture_output=True, env=env)
        self.assertEqual((r.returncode, r.stdout), (0, b''))

    def test_hooks_on_registers_pretool_use(self):
        # 临时 config：用户自己的 UserPromptSubmit/PostToolUse hooks 原样保留；
        # hooks_on 后三个事件都有我们的一条（process 形态，args 带事件名）；
        # hooks_off 后我们的 PreToolUse 条目消失、用户的两条仍在
        cfg_path = self.tmp / 'config.json'
        user_ups = [{'hooks': [{'type': 'process', 'command': 'other.exe',
                                'args': ['x'], 'timeoutMs': 5000}]}]
        user_ptu = [{'hooks': [{'type': 'process', 'command': 'another.exe',
                                'args': ['y'], 'timeoutMs': 5000}]}]
        cfg_path.write_text(json.dumps(
            {'other': 'x',
             'hooks': {'enabled': True, 'events': {'UserPromptSubmit': user_ups,
                                                   'PostToolUse': user_ptu}}}),
            encoding='utf-8')
        with mock.patch('link.remote.hook_paths', return_value=('py', 'C:/x/cli.py')):
            rc, out, _ = self._run(['hooks', 'on', '--config', str(cfg_path)], sid=None)
            self.assertEqual(rc, 0)
            cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
            events = cfg['hooks']['events']
            for event in ('UserPromptSubmit', 'PostToolUse', 'PreToolUse'):
                ours = [g for g in events[event]
                        if any(cli.is_ours(h, event) for h in g['hooks'])]
                self.assertEqual(len(ours), 1, event)
                self.assertEqual(ours[0], {'hooks': [cli.hook_cmd(event)]})
            self.assertEqual(events['UserPromptSubmit'][0], user_ups[0])   # 用户的保留
            self.assertEqual(events['PostToolUse'][0], user_ptu[0])
            rc, out, _ = self._run(['hooks', 'off', '--config', str(cfg_path)], sid=None)
            self.assertEqual(rc, 0)
            cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
            self.assertEqual(cfg['hooks']['events'],
                             {'UserPromptSubmit': user_ups, 'PostToolUse': user_ptu})
            self.assertEqual(cfg['other'], 'x')


class TestCliWake(_CliTestBase):

    def test_whoami(self):
        rc, out, err = self._run(['whoami'], sid=None)
        self.assertEqual(rc, 1)
        rc, out, _ = self._run(['whoami'], sid='sess_x')
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), 'sess_x')

    def test_wake_wait_refuses_non_doorkeeper(self):
        self.store.request_wake('A', 'sid-A')
        rc, out, err = self._run(['wake-wait'], sid='sess_other')
        self.assertEqual(rc, 1)
        self.assertIn('不是登记的值守会话', err)
        self.assertEqual(len(self.store.pending_wake()), 1)      # 没有被认领

    def test_wake_wait_claims_and_prints_json(self):
        # 认领按部门过滤后要认得出请求属于哪个部门：A、B 都得先注册（zcode 部门）
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.request_wake('B', 'sid-B')
        self.store.request_wake('A', 'sid-A')
        rc, out, _ = self._run(['wake-wait'], sid='sess_dk')
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [{'name': 'A', 'session_id': 'sid-A'},
                                           {'name': 'B', 'session_id': 'sid-B'}])
        rc, out, _ = self._run(['wake-wait', '--timeout', '0.2'], sid='sess_dk')
        self.assertEqual((rc, out.strip()), (0, '[]'))

    def test_wake_wait_bad_timeout(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        rc, out, _ = self._run(['wake-wait', '--timeout', 'abc'], sid='sess_dk')
        self.assertEqual(rc, 2)                                  # argparse 用法错误
        rc, out, _ = self._run(['wake-wait', '--timeout', '-5'], sid='sess_dk')
        self.assertEqual((rc, out.strip()), (0, '[]'))           # 负数按 0 处理，立刻返回

    def test_wake_wait_passes_timeout_to_wait(self):
        # 评审发现 1：上面两个用例只看 (0, '[]')，透传被删时它们睡满 540 秒照样通过。
        # 这里直接看 wait 收到了什么。队列里先放一条请求让挂等立刻返回——回归时也是立刻变红，不是先睡满 540 秒
        self.store.register('A', 'sid-A', 'local', '')   # 认领按部门过滤：请求得有注册记录才认得出部门
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        for argv, want in ((['wake-wait', '--timeout', '0.2'], 0.2), (['wake-wait'], wake.WAIT_MAX)):
            self.store.request_wake('A', 'sid-A')
            with mock.patch.object(wake, 'wait', wraps=wake.wait) as spy:
                rc, out, _ = self._run(argv, sid='sess_dk')
            self.assertEqual((rc, spy.call_count), (0, 1), argv)       # 真实的 wait 跑了一次
            self.assertEqual(spy.call_args.kwargs.get('timeout'), want, argv)
            # M6：同时把自己的会话 ID 交下去——wait 靠它在认领前再验一次身份
            self.assertEqual(spy.call_args.kwargs.get('sid'), 'sess_dk', argv)
            self.assertEqual(self.store.pending_wake(), [])             # 而且确实认领了

    def test_doorkeeper_prints_howto_only_in_terminal(self):
        rc, out, _ = self._run(['doorkeeper'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn(wake.opening_prompt('x', 'y')[:20], out)   # 含开场白
        self.assertIn('--harness', out)                          # ui3：部门登记/手工换值守一句
        rc, out, err = self._run(['doorkeeper'], sid='sess_x')
        self.assertEqual(rc, 2)                                  # 操作者防线

    def test_doorkeeper_registers_session(self):
        rc, out, _ = self._run(['doorkeeper', '--session', 'sess_dk'], sid=None)
        self.assertEqual(rc, 0)
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess_dk')
        rc, out, err = self._run(['doorkeeper', '--session', 'bad id'], sid=None)
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess_dk')

    def test_dash_led_token_is_what_argparse_chokes_on(self):
        # R43 钉住隐患本身：贴话模板是空格写法 `--token <值>`——值以 `-` 开头时被
        # argparse 当成选项、报「expected one argument」（真实机器上照贴话跑的
        # doorkeeper-join 就会这样失败）；new_token 生成的令牌首字符必是字母数字，
        # 空格写法解析得动
        rc, _out, err = self._run(['doorkeeper-join', '--machine', 'local', '--harness', 'zcode',
                                   '--token', '-abc'], sid='sess-x')
        self.assertEqual(rc, 2)
        self.assertIn('expected one argument', err)
        rc, _out, err = self._run(['doorkeeper-join', '--machine', 'local', '--harness', 'zcode',
                                   '--token', ops.new_token()], sid='sess-x')
        self.assertEqual(rc, 1)                       # 参数解析过了：败在「部门或令牌对不上」
        self.assertIn('部门或令牌对不上', err)

    # ---- doorkeeper-join / request-done / doorkeeper --harness（ui3：部门值守自登记与销账）----

    def harness_request(self, **over):
        """造一条已交值守的建 harness 请求（kind=harness，带令牌）。Task 10 起 harness 请求
        不再被闸门认领，这里把请求文件直接搬进 claimed 模拟「已交到值守手里」。"""
        rec = {'kind': 'harness', 'harness': 'wb', 'token': 'tok1'}
        rec.update(over)
        rec = self.store.write_request(rec)
        replace_retry(self.store.requests_dir / 'pending' / (rec['id'] + '.json'),
                      self.store.requests_dir / 'claimed' / (rec['id'] + '.json'))
        return rec

    def test_doorkeeper_join_consumes_pending_request_for_its_machine(self):
        # F4 起先比机器（照 _cmd_sync 的做法）：这条用例的数据根带着 machine.json、
        # 自己就是 OFFICE-PC——给自己的贴话照旧登记
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        self.store.write_request({'kind': 'harness', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                  'token': 'tok', 'host': 'kang@office-pc'})
        rc, out, _err = self._run(['doorkeeper-join', '--machine', 'OFFICE-PC', '--harness', 'zcode',
                                   '--token', 'tok'], sid='sess-dk')
        self.assertEqual((rc, self.store.pending_requests()), (0, []))
        self.assertIn('已登记守护会话（部门 OFFICE-PC__zcode）。', out)
        self.assertEqual(self.store.doorkeeper_of('OFFICE-PC__zcode')['session_id'], 'sess-dk')
        self.assertIsNone(self.store.doorkeeper_of('zcode'))

    def test_doorkeeper_join_refuses_when_this_is_not_that_machine(self):
        # F4：给对面的贴话误贴进中心的一个会话——两台机器的 ZCode 会话长一个样，会在
        # 中心写一条幻影登记（这份 doorkeepers/ 没有正本、不会被同步清掉，重建被
        # 「那台电脑上已经有 zcode 了」拦住）。中心数据根（没有 machine.json）不是
        # OFFICE-PC：拒绝、什么都不写
        self.store.write_request({'kind': 'harness', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                  'token': 'tok', 'host': 'kang@office-pc'})
        rc, _out, err = self._run(['doorkeeper-join', '--machine', 'OFFICE-PC', '--harness', 'zcode',
                                   '--token', 'tok'], sid='sess-dk')
        self.assertEqual(rc, 1)
        self.assertIn('本机不是那台机器', err)
        self.assertEqual(self.store.list_doorkeepers(), [])
        self.assertEqual(len(self.store.pending_requests()), 1)

    def test_doorkeeper_leave_refuses_local_text_on_a_remote(self):
        # F4：反方向——给中心（local）的收尾话误贴进对面的守护会话，会销掉中心的
        # 删除请求。带 machine.json 的数据根不是 local：同样拒绝
        self.store.write_request({'kind': 'harness-delete', 'machine': 'local', 'harness': 'zcode',
                                  'token': 'tok', 'sessions': [], 'doorkeeper_sid': 'sess-dk'})
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        rc, _out, err = self._run(['doorkeeper-leave', '--machine', 'local', '--harness', 'zcode',
                                   '--token', 'tok'], sid='sess-dk')
        self.assertEqual(rc, 1)
        self.assertIn('本机不是那台机器', err)
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')
        self.assertEqual(len(self.store.pending_requests()), 1)

    def test_doorkeeper_join_wrong_token_or_machine_writes_nothing(self):
        self.store.write_request({'kind': 'harness', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                  'token': 'tok', 'host': 'kang@office-pc'})
        for machine, token in (('OFFICE-PC', 'nope'), ('local', 'tok')):
            rc, _out, _err = self._run(['doorkeeper-join', '--machine', machine, '--harness', 'zcode',
                                        '--token', token], sid='sess-dk')
            self.assertEqual(rc, 1)
        self.assertEqual(self.store.list_doorkeepers(), [])
        self.assertEqual(len(self.store.pending_requests()), 1)

    # ---- doorkeeper-leave（Task 11：删 harness 的贴话在守护会话里跑——注销登记并销账）----

    def test_doorkeeper_leave_unregisters_consumes_and_marks(self):
        self.store.write_request({'kind': 'harness-delete', 'machine': 'local', 'harness': 'zcode',
                                  'token': 'tok', 'sessions': ['sess-a'], 'doorkeeper_sid': 'sess-dk'})
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        rc, out, _err = self._run(['doorkeeper-leave', '--machine', 'local', '--harness', 'zcode',
                                   '--token', 'tok'], sid='sess-dk')
        self.assertEqual((rc, self.store.doorkeeper_of('zcode'), self.store.pending_requests()), (0, None, []))
        self.assertIn('已注销守护会话（部门 zcode）。', out)
        self.assertTrue((self.store.root / 'preagents' / 'sess-dk.json').is_file())

    def test_doorkeeper_leave_wrong_token_writes_nothing(self):
        self.store.write_request({'kind': 'harness-delete', 'machine': 'local', 'harness': 'zcode',
                                  'token': 'tok', 'sessions': [], 'doorkeeper_sid': 'sess-dk'})
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        for machine, token in (('local', 'nope'), ('OFFICE-PC', 'tok')):
            rc, _out, _err = self._run(['doorkeeper-leave', '--machine', machine, '--harness', 'zcode',
                                        '--token', token], sid='sess-dk')
            self.assertEqual(rc, 1)
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')
        self.assertFalse((self.store.root / 'preagents' / 'sess-dk.json').exists())
        self.assertEqual(len(self.store.pending_requests()), 1)      # 请求留在原地

    def test_doorkeeper_leave_clear_failure_keeps_everything(self):
        # R34：登记被并发读句柄占着没删掉时不能销账——登记在、请求先销，删除的两条恢复
        # 路径（贴话、兜底）会同时失效；退出 1、请求留在原地，等下一次贴话
        self.store.write_request({'kind': 'harness-delete', 'machine': 'local', 'harness': 'zcode',
                                  'token': 'tok', 'sessions': [], 'doorkeeper_sid': 'sess-dk'})
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        with mock.patch.object(Store, 'clear_harness_doorkeeper', return_value=False):
            rc, _out, err = self._run(['doorkeeper-leave', '--machine', 'local', '--harness', 'zcode',
                                       '--token', 'tok'], sid='sess-dk')
        self.assertEqual(rc, 1)
        self.assertIn('值守登记没删掉', err)
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')   # 登记没动
        self.assertEqual(len(self.store.pending_requests()), 1)                        # 请求没销
        self.assertFalse((self.store.root / 'preagents' / 'sess-dk.json').exists())    # 没写标记

    def test_request_done_consumes_and_is_idempotent(self):
        # 销账一次成功；再跑一次（已销账）也成功，换一句提示——给手动归档兜底用
        rec = self.harness_request()
        rc, out, err = self._run(['request-done', rec['id']], sid='sid-dk')
        self.assertEqual(rc, 0)
        self.assertIsNone(self.store.request(rec['id']))
        rc, out, err = self._run(['request-done', rec['id']], sid='sid-dk')
        self.assertEqual(rc, 0)
        self.assertIn('没有这个请求（可能已销账）。', out)

    def test_request_done_unknown_id(self):
        rc, out, err = self._run(['request-done', 'no-such-id'], sid='sid-dk')
        self.assertEqual(rc, 0)
        self.assertIn('没有这个请求（可能已销账）。', out)

    def test_doorkeeper_registers_to_harness(self):
        # --harness 登记到指定部门；默认部门（zcode）不动
        rc, out, _ = self._run(['doorkeeper', '--session', 'sess_wb', '--harness', 'wb'], sid=None)
        self.assertEqual(rc, 0)
        self.assertEqual(self.store.doorkeeper_of('wb')['session_id'], 'sess_wb')
        self.assertIsNone(self.store.doorkeeper_of('zcode'))

    def test_status_shows_wake_state(self):
        rc, out, _ = self._run(['status'], sid=None)
        self.assertIn('唤醒队列=0', out)
        self.assertIn('值守：未登记', out)
        self.assertNotIn('叫不醒', out)
        self.store.register('A', 'sid-A', 'local', '')
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.update_harness_doorkeeper('zcode', last_patrol=now())
        self.store.set_harness_doorkeeper('wb', 'sess_wb')           # 第二个部门：一人一行
        self.store.update_harness_doorkeeper('wb', last_patrol=now())
        self.store.request_wake('A', 'sid-A')
        self.store.set_wake_state('A', {'claims': wake.MAX_ATTEMPTS, 'claimed_at': now()})
        rc, out, _ = self._run(['status'], sid=None)
        self.assertIn('唤醒队列=1', out)
        self.assertIn('值守 zcode：已登记（会话 sess_dk）；最近巡检 ', out)
        self.assertIn('值守 wb：已登记（会话 sess_wb）；最近巡检 ', out)
        self.assertNotIn('失联', out)
        self.assertNotIn('最近认领：无', out)
        self.assertIn('叫不醒：A（每 30 分钟重试一次）', out)
        self.store.update_harness_doorkeeper('zcode', last_patrol=now() - wake.PATROL_STALE_SECONDS - 1)
        rc, out, _ = self._run(['status'], sid=None)
        zcode_line = [l for l in out.splitlines() if l.startswith('值守 zcode：')][0]
        wb_line = [l for l in out.splitlines() if l.startswith('值守 wb：')][0]
        self.assertTrue(zcode_line.endswith('；失联（超过 10 分钟没有巡检）'))   # 失联按部门算
        self.assertFalse(wb_line.endswith('；失联（超过 10 分钟没有巡检）'))     # wb 还新鲜

    def test_status_remote_row_carries_the_machine(self):
        # G：同一个 harness 的本机与对面两行标签原来相同，人读分不出哪行是哪台——
        # 对面那行带 @ 机器；本机那行一字不变（「以下几行格式固定，测试与手动验收按它核对」）
        self.store.set_harness_doorkeeper('zcode', 'sess-local')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-remote')
        rc, out, _ = self._run(['status'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('值守 zcode：已登记（会话 sess-local）', out)
        self.assertIn('值守 zcode @ OFFICE-PC：已登记（会话 sess-remote）', out)
        # 两行按各自的前缀各能挑出一行：本机的前缀不再把对面那行也匹配进来
        self.assertEqual(len([l for l in out.splitlines() if l.startswith('值守 zcode：')]), 1)
        self.assertEqual(len([l for l in out.splitlines() if l.startswith('值守 zcode @ OFFICE-PC：')]), 1)

    def test_status_marks_only_the_stale_remote_department(self):
        # R39：部门 ID 用 machine＋harness 拼——修之前把 harness 当部门 ID，对面部门的行
        # 查到的一直是本机的登记（本机新鲜就永不失联）。本机与对面各有登记、只有对面过期：
        # 只有对面那一行带失联（两行的 harness 同名，按会话 ID 分行）
        self.store.set_harness_doorkeeper('zcode', 'sess-local')
        self.store.update_harness_doorkeeper('zcode', last_patrol=now())
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-remote')
        self.store.update_harness_doorkeeper('OFFICE-PC__zcode', last_patrol=now() - 601)
        rc, out, _ = self._run(['status'], sid=None)
        local_line = [l for l in out.splitlines() if '（会话 sess-local）' in l][0]
        remote_line = [l for l in out.splitlines() if '（会话 sess-remote）' in l][0]
        self.assertFalse(local_line.endswith('；失联（超过 10 分钟没有巡检）'))
        self.assertTrue(remote_line.endswith('；失联（超过 10 分钟没有巡检）'))
        self.assertEqual(out.count('失联'), 1)

    def test_status_remote_row_corrects_for_clock_offset(self):
        # R39/R38：登记是对面写的正本，巡检章按对面时钟盖——对面时钟慢 700 秒、其实刚巡检过
        # 的部门不失联（修之前查到的是本机那份过期登记，对面那行被误标失联）；那一行的
        # 「最近巡检」也显示补差后的时间（时间戳从登记记录现算，不掺测试自己的时钟）
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_sync(self.store, 'OFFICE-PC', clock_offset=700.0)
        self.store.set_harness_doorkeeper('zcode', 'sess-local')
        self.store.update_harness_doorkeeper('zcode', last_patrol=now() - wake.PATROL_STALE_SECONDS - 1)
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-remote')
        self.store.update_harness_doorkeeper('OFFICE-PC__zcode', last_patrol=now() - 730)
        rc, out, _ = self._run(['status'], sid=None)
        local_line = [l for l in out.splitlines() if '（会话 sess-local）' in l][0]
        remote_line = [l for l in out.splitlines() if '（会话 sess-remote）' in l][0]
        self.assertTrue(local_line.endswith('；失联（超过 10 分钟没有巡检）'))    # 本机那份是真过期
        self.assertFalse(remote_line.endswith('；失联（超过 10 分钟没有巡检）'))  # 对面补差后其实新鲜
        patrol = self.store.doorkeeper_of('OFFICE-PC__zcode')['last_patrol']
        self.assertIn('最近巡检 %s' % cli._stamp(patrol + 700.0), remote_line)        # 补差后的时间
        self.assertNotIn(cli._stamp(patrol), remote_line)                             # 原值（慢 700 秒）不上屏
        self.assertNotIn('；失联', remote_line)


class TestCliUi(_CliTestBase):

    def test_ui_refused_in_session(self):
        with mock.patch('link.ui.run') as run, mock.patch('link.ui.webbrowser.open') as opened:
            rc, out, err = self._run(['ui'], sid='sid-A')
        self.assertEqual(rc, 2)
        self.assertIn('操作者命令', err)
        run.assert_not_called()
        opened.assert_not_called()

    def test_ui_passes_data_root_and_port(self):
        with mock.patch('link.ui.run', return_value=0) as run:
            rc, out, _ = self._run(['ui'], sid=None)
            self.assertEqual((rc, run.call_args.kwargs), (0, {'data_root': self.tmp, 'port': 0}))
            rc, out, _ = self._run(['ui', '--port', '8765'], sid=None)
            self.assertEqual((rc, run.call_args.kwargs), (0, {'data_root': self.tmp, 'port': 8765}))

    def test_ui_exit_code_follows_run(self):
        # run 起不来服务时返回 1：命令的退出码必须跟着走，不能一律 0
        with mock.patch('link.ui.run', return_value=1):
            rc, out, _ = self._run(['ui'], sid=None)
        self.assertEqual(rc, 1)

    def test_ui_script_invocation_by_absolute_path(self):
        # 真实调用形状：绝对路径直调 cli.py（终端里就是这样用）；会话内必须被拒绝，而不是 import 崩溃
        cli = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        env['ZCODE_SESSION_ID'] = 'sid-A'
        try:
            r = subprocess.run([sys.executable, str(cli), 'ui'], capture_output=True, env=env,
                               encoding='utf-8', timeout=30)
        except subprocess.TimeoutExpired:
            # 防线一旦回归，子进程会真的起服务、永不退出：要让它失败，而不是让整套测试挂死
            self.fail('会话内的 ui 没被拒绝：子进程没有退出')
        self.assertEqual(r.returncode, 2)
        self.assertIn('操作者命令', r.stderr)

    def test_ui_help_does_not_say_read_only(self):
        # 第二期起界面可以改部门名、启停 router：帮助文字不再写“只看”。
        # 子命令的 help 字符串渲染在主命令帮助的子命令清单里（ui --help 只列用法与选项），所以用主命令的 --help 断言
        rc, out, _err = self._run(['--help'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('打开可视化界面', out)
        self.assertNotIn('只看', out)

    # ---- tray（托盘常驻：操作者命令，与 ui 同一道防线）----

    def test_tray_refused_in_session(self):
        with mock.patch('link.tray.run') as run:
            rc, out, err = self._run(['tray'], sid='sid-A')
        self.assertEqual(rc, 2)
        self.assertIn('操作者命令', err)
        run.assert_not_called()

    def test_tray_passes_data_root_and_port(self):
        with mock.patch('link.tray.run', return_value=0) as run:
            rc, out, _ = self._run(['tray'], sid=None)
            self.assertEqual((rc, run.call_args.kwargs), (0, {'data_root': self.tmp, 'port': 0}))
            rc, out, _ = self._run(['tray', '--port', '8788'], sid=None)
            self.assertEqual((rc, run.call_args.kwargs), (0, {'data_root': self.tmp, 'port': 8788}))

    def test_tray_exit_code_follows_run(self):
        with mock.patch('link.tray.run', return_value=1):
            rc, out, _ = self._run(['tray'], sid=None)
        self.assertEqual(rc, 1)

    def test_tray_script_invocation_by_absolute_path(self):
        # 真实调用形状：start.cmd 就是拿绝对路径直调 cli.py（pythonw 没有控制台）；会话内必须被拒绝，
        # 而不是真的起一个托盘——防线一旦回归，子进程会常驻，用超时抓它
        cli = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        env['ZCODE_SESSION_ID'] = 'sid-A'
        try:
            r = subprocess.run([sys.executable, str(cli), 'tray'], capture_output=True, env=env,
                               encoding='utf-8', timeout=30)
        except subprocess.TimeoutExpired:
            self.fail('会话内的 tray 没被拒绝：子进程没有退出')
        self.assertEqual(r.returncode, 2)
        self.assertIn('操作者命令', r.stderr)

    def test_tray_help_lists_the_command(self):
        # 子命令的 help 字符串只在主命令的 --help 里渲染（ui --help 只列用法与选项），所以打主命令
        rc, out, _err = self._run(['--help'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('托盘常驻', out)


class TestCliProjects(_CliTestBase):

    def test_projects_add_and_commit(self):
        rc, out, _err = self._run(['projects-add', 't=%s=local' % UUID1])
        self.assertEqual(rc, 0)
        self.assertNotIn('已跳过', out)
        rc, out, _err = self._run(['projects-commit'])
        self.assertEqual(rc, 0)
        self.assertEqual([p['title'] for p in self.store.projects()], ['t'])

    def test_projects_add_remote_says_skipped(self):
        # 终审补测②：远端项目是成功路径——退出 0、stdout 打「已跳过」（正值此前没测过）
        rc, out, _err = self._run(['projects-add', '远端X=%s=remote:server:x' % UUID1])
        self.assertEqual(rc, 0)
        self.assertIn('已跳过', out)

    def test_projects_add_rejects_and_commit_empty(self):
        rc, _out, err = self._run(['projects-add', 'bad-entry'])
        self.assertEqual(rc, 1)                       # ValueError → stderr「错误：…」、退出 1
        self.assertIn('错误', err)
        rc, _out, err = self._run(['projects-commit'])
        self.assertEqual(rc, 1)                       # 暂存空：同样退出 1，正本不换
        self.assertIn('错误', err)


class TestCliSync(_CliTestBase):
    """sync／sync-probe：对面侧命令（ssh 侧跑，不进 operator_cmds）。sync 按修订走
    --url 经反向隧道用 HTTP 取请求，必须用禁系统代理的 opener（ProxyHandler({})）——
    对面的代理不放 127.* 例外（spec §9），两根钉子钉住这一条。"""

    REQ = {'v': 1, 'machine': 'OFFICE-PC', 'now': 1.0, 'push': [], 'del': [],
           'purge': [], 'ack': {}, 'need': []}
    URL = 'http://127.0.0.1:20001/t/req.json'

    def _opener(self, payload):
        """假 opener：open() 回一个 read() 给 payload 字节的假应答（不碰网络）。"""
        opener = mock.Mock()
        opener.open = mock.mock_open(read_data=payload)
        return opener

    def test_sync_subcommand_answers_one_line(self):
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        opener = self._opener(json.dumps(self.REQ).encode('ascii'))
        with mock.patch('urllib.request.build_opener', return_value=opener) as bo, \
                mock.patch('urllib.request.urlopen') as direct:
            rc, out, _err = self._run(['sync', '--machine', 'OFFICE-PC', '--url', self.URL])
        self.assertEqual(rc, 0)
        resp = json.loads(out)
        self.assertEqual((resp['ok'], resp['machine']), (True, 'OFFICE-PC'))
        # 一行、纯 ASCII：对面的输出按系统代码页（GBK）回中心也不怕解坏
        self.assertNotIn('\n', out.rstrip('\n'))
        self.assertTrue(out.isascii())
        # 钉子：请求经禁代理的 opener 取，URL 原样到达；裸 urlopen 绝不许用
        bo.assert_called_once()
        direct.assert_not_called()
        self.assertEqual(opener.open.call_args.args[0], self.URL)

    def test_sync_fetch_source_pins_no_proxy_opener(self):
        # 第二根钉子（源码级）：取请求的代码里必须出现 build_opener(ProxyHandler({}))
        import inspect
        source = inspect.getsource(cli._cmd_sync)
        self.assertIn('build_opener', source)
        self.assertIn('ProxyHandler({})', source)

    def test_sync_refused_on_center_or_other_machine(self):
        rc, _out, err = self._run(['sync', '--machine', 'OFFICE-PC', '--url', self.URL])
        self.assertEqual((rc, err.strip()), (2, '只有那台机器能跑 sync'))   # 中心（没有 machine.json）
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        rc, _out, _err = self._run(['sync', '--machine', 'HOME-PC', '--url', self.URL])
        self.assertEqual(rc, 2)                                             # 别的机器名

    def test_sync_without_url_or_unreachable_fails(self):
        # --url 必填（argparse）：缺了退出 2
        rc, _out, _err = self._run(['sync', '--machine', 'OFFICE-PC'])
        self.assertEqual(rc, 2)
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        # 取不到请求（URLError／OSError 同路）：退出 1、stderr 带原因
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.URLError('Connection refused')
        with mock.patch('urllib.request.build_opener', return_value=opener):
            rc, _out, err = self._run(['sync', '--machine', 'OFFICE-PC', '--url', self.URL])
        self.assertEqual(rc, 1)
        self.assertIn('取不到同步请求', err)
        self.assertIn('Connection refused', err)

    def test_sync_bad_json_body_fails(self):
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        with mock.patch('urllib.request.build_opener',
                        return_value=self._opener(b'not json')):
            rc, _out, err = self._run(['sync', '--machine', 'OFFICE-PC', '--url', self.URL])
        self.assertEqual((rc, err.strip()), (1, '同步请求不是合法的 JSON'))

    def test_sync_invalid_request_answers_ok_false_and_exits_zero(self):
        # 协议校验不过：对面正确地应答「拒收」——一行 ok=False 的 JSON、退出 0
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        with mock.patch('urllib.request.build_opener',
                        return_value=self._opener(json.dumps({'v': 2}).encode('ascii'))):
            rc, out, _err = self._run(['sync', '--machine', 'OFFICE-PC', '--url', self.URL])
        self.assertEqual(rc, 0)
        resp = json.loads(out)
        self.assertFalse(resp['ok'])
        self.assertEqual(resp['machine'], 'OFFICE-PC')
        self.assertTrue(resp['error'])
        self.assertTrue(out.isascii())

    def test_sync_probe_prints_marker_line(self):
        rc, out, err = self._run(['sync-probe'])
        self.assertEqual((rc, err), (0, ''))
        self.assertTrue(out.startswith('LINK_SYNC_PROBE machine=local python='))
        self.assertEqual(out.count('\n'), 1)              # 只一行（install_remote 取首行核对）

    def test_sync_probe_reports_failing_module(self):
        with mock.patch('importlib.import_module',
                        side_effect=ImportError('没有这个模块')):
            rc, out, err = self._run(['sync-probe'])
        self.assertEqual(rc, 1)
        self.assertEqual(out, '')
        self.assertIn('link.ported', err)                 # 报出是哪个模块
        self.assertIn('没有这个模块', err)                 # 报出是什么错


if __name__ == '__main__':
    unittest.main()
