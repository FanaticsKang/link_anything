"""用临时目录中的控制台程序验证内嵌终端，不读写真实 CLI 会话。"""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from link import terminal


class TestLaunch(unittest.TestCase):
    def test_codex_paste_and_failed_submission(self):
        item = Mock(identity={'runtime': 'codex'}, seq=0, read_only=False, changed=threading.Condition(),
                    pasting=False, paste_tail='')
        item.input_channel.side_effect = threading.Lock
        item.provider.awaiting_state = False
        manager = terminal.TerminalManager()
        with patch.object(manager, '_get', return_value=item):
            for seq, data in enumerate(('\x1b[20', '0~first\r', 'second\n\x1b[2', '01~'), 1):
                manager.write('embedded', data, seq)
            self.assertFalse(item.provider.awaiting_state)
            item.pty.write.side_effect = OSError()
            with self.assertRaises(RuntimeError):
                manager.write('embedded', '\r', 5)
            self.assertFalse(item.provider.awaiting_state)
            item.pty.write.side_effect = None
            manager.write('embedded', '\r', 5)
            self.assertTrue(item.provider.awaiting_state)

    def test_embedded_terminal_supports_color(self):
        with patch.dict(os.environ, {'NO_COLOR': '1', 'TERM': 'dumb', 'COLORTERM': ''}, clear=True):
            values = terminal._environment('color-test', None)
            env = dict(item.split('=', 1) for item in values.split('\0') if item)
            self.assertFalse('NO_COLOR' in env)
            self.assertEqual(env['TERM'], 'xterm-256color')
            self.assertEqual(env['COLORTERM'], 'truecolor')
            self.assertEqual(os.environ['NO_COLOR'], '1')

    def test_stalled_input_cannot_block_sharing_or_other_terminals(self):
        started = threading.Event()
        release = threading.Event()
        writes = []

        class StalledPty:
            pid = 1

            def read(self, blocking):
                release.wait(4)
                return ''

            def iseof(self):
                return True

            def write(self, data):
                writes.append(data)
                started.set()
                release.wait(4)

        manager = terminal.TerminalManager()
        self.addCleanup(manager.shutdown)
        self.addCleanup(release.set)
        with patch.object(terminal, 'launch_argv', return_value=['test']), \
                patch.object(terminal, '_spawn', return_value=(StalledPty(), None)):
            tid = manager.open_terminal(Path.cwd(), 'claude', 80, 30)
            other = manager.open_terminal(Path.cwd(), 'claude', 80, 30)
        worker = threading.Thread(target=manager.write, args=(tid, 'first', 1))
        worker.start()
        self.assertTrue(started.wait(1))
        try:
            before = time.monotonic()
            with self.assertRaises(RuntimeError):
                manager.set_read_only(tid, True)
            with self.assertRaises(RuntimeError):
                manager.write(tid, 'retry', 1)
            manager.set_read_only(other, True)
            self.assertTrue(manager.info(other)['read_only'])
            self.assertLess(time.monotonic() - before, 1)
            self.assertEqual(writes, ['first'])
        finally:
            release.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(manager.info(tid)['seq'], 1)

    def test_launch_rejects_unknown_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = terminal.TerminalManager()
            self.addCleanup(manager.shutdown)
            with self.assertRaises(ValueError):
                terminal.launch_argv('cmd')
            for project, runtime, cols, rows in (
                    (root, 'cmd', 80, 25), (root / 'missing', 'codex', 80, 25),
                    (root, 'claude', 0, 25), (root, 'dsh', 80, False)):
                with self.subTest(runtime=runtime), self.assertRaises(ValueError):
                    manager.open_terminal(project, runtime, cols, rows)
            self.assertEqual([], manager.list_terminals())

    def test_native_entry_points(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            npm = root / 'npm'
            node = root / 'nodejs/node.exe'
            claude = root / '.local/bin/claude.exe'
            codex = npm / 'node_modules/@openai/codex/bin/codex.js'
            dsh = npm / 'node_modules/@deepseek-ai/dsh/lib/bin.js'
            for path in (node, claude, codex, dsh):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            profile = root / 'profiles/office-tui'
            profile.mkdir(parents=True)
            (profile / 'package.json').write_text(
                '{"dependencies":{"@deepseek-harness-tui/dsh-tui":"1"}}', encoding='utf-8')
            env = dict(USERPROFILE=tmp, APPDATA=tmp, PROGRAMFILES=tmp, DSH_HOME=tmp)
            with patch.dict(os.environ, env):
                self.assertEqual(terminal.launch_argv('claude'), [str(claude)])
                self.assertEqual(terminal.launch_argv('codex'), [str(node), str(codex)])
                self.assertEqual(terminal.launch_argv('dsh'),
                                 [str(node), str(dsh), '--profile', 'office-tui'])
                dsh.unlink()
                with self.assertRaises(RuntimeError):
                    terminal.launch_argv('dsh')


@unittest.skipUnless(sys.platform == 'win32' and importlib.util.find_spec('winpty'),
                     '需要 Windows 和 requirements-terminal.txt')
class TestTerminal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / '中文 项目 & abc'
        self.root.mkdir()
        self.manager = terminal.TerminalManager(Path(tmp.name))
        self.addCleanup(self.manager.shutdown)

    def launch(self, script):
        with patch.object(terminal, 'launch_argv', return_value=[sys.executable, '-u', '-c', script]):
            return self.manager.open_terminal(self.root, 'claude', 100, 30,
                                              project_id='demo', client_id='A')

    def wait_read(self, tid, marker=None, after=0):
        deadline = time.monotonic() + 8
        data = ''
        while time.monotonic() < deadline:
            result = self.manager.read(tid, after, 'A', timeout=.25)
            data += result['data']
            after = result['next']
            if result['exited'] or (marker and marker in data):
                if marker:
                    self.assertIn(marker, data)
                return data, after
        self.fail(f'等待终端输出超时 {data[-200:]!r}')

    def test_launch_in_project(self):
        env = dict(CODEX_THREAD_ID='old', DSH_SESSION_ID='old', CLAUDE_CODE_SESSION_ID='old',
                   LINK_ADMIN_TOKEN='secret', CENTER_TOKEN='secret', ZCODE_SESSION_ID='old')
        with patch.dict(os.environ, env):
            tid = self.launch(
                'import os, pathlib; p=pathlib.Path; '
                f'assert not set({list(env)!r}).intersection(os.environ); '
                'p("cwd").write_text(str(p.cwd()),encoding="utf8"); '
                'print(os.environ["LINK_TERMINAL_ID"],os.environ["LINK_DATA"])')
        data, after = self.wait_read(tid)
        child_cwd = Path((self.root / 'cwd').read_text(encoding='utf-8'))
        self.assertEqual(child_cwd, self.root.resolve())
        self.assertIn(tid, data)
        self.assertIn(str(self.root.parent), data)
        self.assertTrue(self.manager.info(tid)['exited'])
        result = self.manager.read(tid, after, 'A')
        self.assertEqual((result['data'], result['next'], result['exited']), ('', after, True))

    def test_terminal_tab_reconnect(self):
        script = 'import os; print("ready"); print("result",input().count("文"),os.get_terminal_size().columns)'
        a, b = self.launch(script), self.launch(script)
        pid_before = self.manager.info(a)['pid']
        self.wait_read(a, 'ready')
        self.wait_read(b, 'ready')
        self.assertFalse(self.manager.read(a, 0, 'B')['writable'])
        with self.assertRaises(PermissionError):
            self.manager.write(a, 'other', 1, 'B')
        with self.assertRaises(ValueError):
            self.manager.write(a, 'order', 2, 'A')
        self.manager.set_read_only(a, True)
        with self.assertRaises(PermissionError):
            self.manager.write(a, 'locked', 1, 'A')
        with self.assertRaises(PermissionError):
            self.manager.resize(a, 90, 32, 'B')
        self.manager.resize(a, 90, 32, 'A')
        self.manager.set_read_only(a, False)
        for _ in range(2):
            self.assertEqual(1, self.manager.write(a, '中文' * 213, 1, 'A'))
        self.assertEqual(self.manager.read(a, 0, 'A')['seq'], 1)
        self.assertEqual(pid_before, self.manager.info(a)['pid'])
        self.manager.write(a, '\r', 2, 'A')
        self.manager.write(b, 'B\r', 1, 'A')
        data_a, _ = self.wait_read(a)
        data_b, _ = self.wait_read(b)
        self.assertIn('result 213 90', data_a)
        self.assertIn('result 0 100', data_b)
        self.assertNotIn('中文', data_b)

    def test_reader_can_take_over_expired_lease(self):
        tid = self.launch('input()')
        with patch.object(terminal, 'LEASE_SECONDS', 0):
            self.manager.read(tid, 0, 'A', timeout=0)
        self.assertTrue(self.manager.read(tid, 0, 'B', timeout=0)['writable'])
        with self.assertRaises(PermissionError):
            self.manager.write(tid, 'old', 1, 'A')

    def test_arrow_and_interrupt(self):
        tid = self.launch(
            'print("ready")\n'
            'try:\n'
            ' print("edited", input())\n'
            ' input()\n'
            'except KeyboardInterrupt:\n'
            ' print("interrupted")')
        self.wait_read(tid, 'ready')
        self.manager.write(tid, 'ac\x1b[Db\r', 1, 'A')
        self.wait_read(tid, 'edited abc')
        # 等待控制台从上一次 ReadConsole 返回并进入第二次阻塞读取。
        time.sleep(.25)
        self.manager.write(tid, '\x03', 2, 'A')
        data, _ = self.wait_read(tid)
        self.assertIn('interrupted', data)

    def test_truncated_history_preserves_latest_output(self):
        with patch.object(terminal, 'MAX_CHARS', 8192):
            tid = self.launch('print("abcdefgh"*50000); print("finished")')
            deadline = time.monotonic() + 8
            while not self.manager.info(tid)['exited'] and time.monotonic() < deadline:
                time.sleep(.02)
            result = self.manager.read(tid, 0, 'A')
        self.assertTrue(result['exited'])
        self.assertTrue(result['gap'])
        self.assertLessEqual(len(result['data']), 8192)
        self.assertIn('finished', result['data'])
        self.assertFalse(self.manager.read(tid, result['next'], 'A')['gap'])

    def test_close_terminates_only_its_own_tree(self):
        import _winapi
        tid = self.launch(
            'import subprocess,sys,pathlib; '
            'p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"]); '
            'pathlib.Path("child").write_text(str(p.pid)); print("ready"); input()')
        other = self.launch('input()')
        self.wait_read(tid, 'ready')
        handles = []
        for pid in (self.manager.info(tid)['pid'], int((self.root / 'child').read_text())):
            handle = _winapi.OpenProcess(0x00100000, False, pid)
            self.addCleanup(_winapi.CloseHandle, handle)
            handles.append(handle)
        self.manager.close(tid)
        for handle in handles:
            self.assertEqual(_winapi.WaitForSingleObject(handle, 2000), _winapi.WAIT_OBJECT_0)
        with self.assertRaises(KeyError):
            self.manager.read(tid, 0, 'A')
        self.assertFalse(self.manager.info(other)['exited'])
        self.manager.shutdown()
        self.assertEqual(self.manager.list_terminals(), [])
        with self.assertRaises(RuntimeError):
            self.launch('input()')
