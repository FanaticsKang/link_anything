"""桌面启动隔离和独立通信命令测试。"""
import contextlib
import hashlib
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

from link import blobs, cli
from link.cli import main
from link.ported import write_json
from link.store import Store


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

    def test_register_on_remote_stamps_machine_name(self):
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        rc, out, _err = self._run(['register', '--name', 'bob'], sid='sess-bob')
        # 对面注册只把机器名盖进注册请求，agent 记录归中心管——cli 不直接落记录；
        # 这里照 router 的裁决把队列里的请求落成记录，再验记录上的机器名
        from link.router import process_reg
        for p in self.store.pending('regs'):
            process_reg(json.loads(p.read_text(encoding='utf-8')), self.store)
        self.assertEqual((rc, self.store.agent('bob')['machine']), (0, 'OFFICE-PC'))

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


class TestCliOperator(_CliTestBase):

    def _edges(self):
        return sorted(p.name for p in self.store.edges_dir.glob('*.json'))

    def test_script_invocation_by_absolute_path(self):
        # 脚本按绝对路径启动，不依赖当前目录。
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

    def test_ui_help_says_read_only(self):
        rc, out, _err = self._run(['--help'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('Read-only desktop observer', out)
        self.assertNotIn('hook', out)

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
        self.assertIn('tray', out)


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


# tests/test_cli.py　追加（文件末尾，空两行接上；文件头补 import hashlib、from link import 里补 blobs）
def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


class TestSendFile(_CliTestBase):
    """send 带文件（设计文档《2026-12-10-link-anything-file-transfer-design.md》§5.4）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def setUp(self):
        super().setUp()
        self.store.register('A', 'sid-A', 'local', '')
        self.src = self.tmp / 'src'
        self.src.mkdir()
        (self.src / 'qr.png').write_bytes(self.PNG)
        (self.src / 'copy.png').write_bytes(self.PNG)

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in self.store.pending('msgs')]

    def test_file_rides_on_the_record_as_a_manifest(self):
        rc, out, err = self._run(['send', '--body', '二维码在附件里', '--file', str(self.src / 'qr.png')], sid='sid-A')
        self.assertEqual(rc, 0, err)
        [msg] = self.queued()
        self.assertEqual(msg['body'], '二维码在附件里')
        self.assertEqual(msg['files'], [{'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}])
        self.assertTrue(blobs.has(self.store, _sha_of(self.PNG)))
        self.assertIn('已入队（编号 %s，附件 1 个共 24 B）。' % msg['id'], out)
        self.assertIn('带附件的消息要等文件送到对方那台电脑才投递', out)

    def test_file_without_body_does_not_read_stdin_and_gets_a_default_body(self):
        with mock.patch('sys.stdin', side_effect=AssertionError('读了标准输入')):
            rc, out, err = self._run(['send', '--file', str(self.src / 'qr.png'), '--file', str(self.src / 'copy.png')],
                                     sid='sid-A')
        self.assertEqual(rc, 0, err)
        [msg] = self.queued()
        self.assertEqual(msg['body'], '发送了 2 个文件：qr.png、copy.png')
        self.assertEqual([f['name'] for f in msg['files']], ['qr.png', 'copy.png'])

    def test_bad_file_sends_nothing(self):
        rc, out, err = self._run(['send', '--body', 'x', '--file', str(self.src / 'qr.png'),
                                  '--file', str(self.src / 'nope.png')], sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('读不到文件', err)
        self.assertEqual(self.queued(), [])
        self.assertEqual(blobs.usage(self.store), 0)   # 没发出去：排在前面的文件也不留在库里

    def test_too_many_files_sends_nothing(self):
        with mock.patch.object(blobs, 'MAX_FILES', 1):
            rc, out, err = self._run(['send', '--file', str(self.src / 'qr.png'), '--file', str(self.src / 'copy.png')],
                                     sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('最多带 1 个文件（现在是 2 个）', err)
        self.assertEqual(self.queued(), [])

    def test_oversized_file_sends_nothing(self):
        with mock.patch.object(blobs, 'MAX_FILE_BYTES', 10):
            rc, out, err = self._run(['send', '--file', str(self.src / 'qr.png')], sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('文件超过上限', err)
        self.assertEqual(self.queued(), [])
        self.assertEqual(blobs.usage(self.store), 0)

    def test_full_store_rejects_the_send(self):
        with mock.patch.object(blobs, 'BLOB_CAP', 1):
            rc, out, err = self._run(['send', '--file', str(self.src / 'qr.png')], sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('文件库已满（上限 1 B），发送被拒：请操作者清理', err)
        self.assertEqual(self.queued(), [])

    def test_without_file_behaves_as_before(self):
        rc, out, _ = self._run(['send', '--body', '你好'], sid='sid-A')
        self.assertEqual(rc, 0)
        [msg] = self.queued()
        self.assertNotIn('files', msg)
        self.assertTrue(out.startswith('已入队（编号 %s）。\n' % msg['id']), out)
        self.assertNotIn('附件', out)

    def test_stdin_body_still_works_without_file(self):
        with mock.patch('sys.stdin', io.TextIOWrapper(io.BytesIO('从标准输入来'.encode('utf-8')))):
            rc, out, _ = self._run(['send'], sid='sid-A')
        self.assertEqual(rc, 0)
        self.assertEqual(self.queued()[0]['body'], '从标准输入来')

    def test_real_invocation_by_absolute_path(self):
        # 真实调用形状：agent 的 Bash 工具按绝对路径直调 cli.py
        cli = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env.update(LINK_DATA=str(self.tmp), ZCODE_SESSION_ID='sid-A', PYTHONUTF8='1')
        done = subprocess.run([sys.executable, str(cli), 'send', '--body', '真实调用',
                               '--file', str(self.src / 'qr.png')], capture_output=True, env=env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        [msg] = self.queued()
        self.assertEqual([f['name'] for f in msg['files']], ['qr.png'])


class TestRenderAttachments(_CliTestBase):
    """收信侧带文件（设计 §5.9）：inbox 的 JSON 条目带 path。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def setUp(self):
        super().setUp()
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('B', 'A')
        folder = blobs.dir_of(self.store)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _sha_of(self.PNG)).write_bytes(self.PNG)
        self.msg = {'id': 'm1', 'from': 'B', 'body': '二维码在附件里', 'ts': 100.0,
                    'files': [{'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}]}
        self.store.deliver('A', self.msg)
        self.path = self.tmp / 'files' / 'A' / 'm1' / '1-qr.png'

    def test_inbox_output_carries_the_local_path(self):
        rc, out, err = self._run(['inbox'], sid='sid-A')
        self.assertEqual(rc, 0, err)
        [msg] = json.loads(out)
        self.assertEqual(msg['files'][0]['path'], str(self.path))
        self.assertEqual(msg['files'][0]['missing'], False)


class DesktopStartupTest(_CliTestBase):
    def test_removed_commands(self):
        for cmd in ('hook', 'hooks', 'serve', 'install', 'join', 'leave', 'watch', 'wake-wait',
                    'doorkeeper', 'doorkeeper-join', 'doorkeeper-wait', 'mail', 'terminal', 'resume',
                    'take', 'discover', 'doorkeeper-leave', 'request-done', 'projects-add', 'projects-commit'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._run([cmd, '--help'])[0], 2)

    def test_isolated_start(self):
        code = """
import sys
from unittest.mock import patch
from link import cli
with patch('link.tray.run', return_value=0):
    assert cli.main(['tray']) == 0
for name in ('terminal', 'providers', 'structured', 'router', 'relaylink', 'ask', 'native_ask', 'mail_sync'):
    assert 'link.' + name not in sys.modules, name
"""
        env = dict(os.environ, LINK_DATA=str(self.tmp), USERPROFILE=str(self.tmp), HOME=str(self.tmp),
                   CODEX_THREAD_ID='', DSH_SESSION_ID='',
                   LINK_TERMINAL_ID='', CLAUDE_CODE_SESSION_ID='', ZCODE_SESSION_ID='')
        subprocess.run([sys.executable, '-c', code], check=True, env=env, timeout=15)
        self.assertFalse((self.tmp / '.zcode').exists())
        self.assertFalse(list((self.tmp / 'requests').rglob('*.json')))

    def test_launcher(self):
        script = Path(__file__).resolve().parents[1] / 'start.cmd'
        text = script.read_text(encoding='utf8')
        self.assertIn('link\\cli.py" tray', text)
        for token in ('LINK_WORKSPACE', 'serve', 'hooks', 'install'):
            self.assertNotIn(token, text)
