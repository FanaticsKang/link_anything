"""在临时数据根启动两个真实 Router 与 Center。模拟两个原会话的决策，不使用任何模型账号。"""
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from link import cli, native_wake, peers, router, sessions, ui
from link.store import Store
from tests.test_peers import make_user


class TestNativeStartup(unittest.TestCase):
    def test_no_zcode_install(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, LINK_WORKSPACE='1',
                                                              LINK_DATA=root, USERPROFILE=root):
            store = Store(root)
            with patch('link.flows.resume') as resume, patch('link.ui.webbrowser.open') as browser, \
                    patch.object(ui.UiServer, 'serve_forever', side_effect=KeyboardInterrupt), \
                    patch('builtins.print'):
                ui.run(root)
            resume.assert_not_called()
            self.assertIn('/workspace#token=', browser.call_args.args[0])
            with patch.object(router, 'maybe_scan') as scan, patch.object(router, 'maybe_notify') as notify, \
                    patch.object(router, 'maybe_sweep') as sweep, \
                    patch.object(router, 'run_once', side_effect=[None, KeyboardInterrupt]):
                router.serve()
            for call in (scan, notify, sweep):
                call.assert_not_called()
            self.assertFalse((Path(root) / '.zcode').exists())
            self.assertFalse(list((store.root / 'requests').rglob('*.json')))


@unittest.skipUnless(os.environ.get('LINK_CENTER_DIR'), '通过 LINK_CENTER_DIR 指定独立 Center 仓库')
class TestProjection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.alice, self.caller = make_user(root, 'alice')
        self.bob, self.target = make_user(root, 'bob', 'claude')
        keys = {name: secrets.token_urlsafe(32) for name in ('alice', 'bob')}
        users = root / 'users.json'
        users.write_text(json.dumps(keys), encoding='utf-8')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        self.env = dict(os.environ, USERPROFILE=str(root), HOME=str(root), LINK_WORKSPACE='1')
        center = Path(os.environ['LINK_CENTER_DIR']) / 'center.py'
        self.spawn(root, self.env, center, '--host', '127.0.0.1', '--port', str(port),
                   '--users', users, '--log-dir', root)
        for user, store in (('alice', self.alice), ('bob', self.bob)):
            peers.configure(store, 'http://127.0.0.1:%d' % port, keys[user])
            self.spawn(store.root, dict(self.env, LINK_DATA=str(store.root)), cli.SELF, 'serve')
        self.wait_for(lambda: all(peers.state(s)['connected'] for s in (self.alice, self.bob)))

    def spawn(self, root, env, *args):
        proc = subprocess.Popen([sys.executable, '-B', *args], env=env, cwd=root, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

        def finish():
            if proc.poll() is None:
                proc.terminate()
            proc.communicate(timeout=8)
        self.addCleanup(finish)
        return proc

    def wait_for(self, predicate):
        deadline = time.monotonic() + 20
        while not predicate():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.08)

    def command(self, store, *args):
        caller = store is self.alice
        env = dict(self.env, **({'CODEX_THREAD_ID': 'private-alice'} if caller else
                                {'CLAUDE_CODE_SESSION_ID': 'private-bob'}))
        return self.spawn(store.root, env, cli.SELF, '--data-root', store.root, *args)

    def result(self, proc):
        output, error = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, error)
        return json.loads(output)

    def listen(self):
        proc = self.command(self.bob, 'watch', '--once', '--timeout', '40')
        self.wait_for(lambda: native_wake.status(self.bob, self.target)['available'])
        return proc

    def take(self, watcher):
        output, error = watcher.communicate(timeout=25)
        self.assertEqual(watcher.returncode, 0, error)
        self.assertRegex(output.decode().strip(), r'^ready [a-f0-9]{32}$')
        return self.result(self.command(self.bob, 'take', '--event', output.decode().split()[1], '--json'))

    def test_projection_consults_calibration(self):
        self.assertFalse(peers.directory(self.alice))
        watcher = self.listen()
        native_wake.publish(self.bob, self.target, name='标定', description='车型 A',
                            capabilities=['extrinsics'], users=['alice'])
        self.assertEqual(self.take(watcher)['status'], 'probe')
        watcher = self.listen()
        self.wait_for(lambda: peers.directory(self.alice))
        target, = self.result(self.command(self.alice, 'discover', 'extrinsics', '--json'))
        self.assertEqual(target['owner_id'], 'bob')
        self.assertEqual(target['agent_id'], self.target)
        conversation = None
        answers = []
        ids = set()
        for question, answer in [('请确认外参的变换方向。', 'LiDAR -> Camera'), ('平移的单位是什么？', 'mm')]:
            # 重挂已在乙端完成，还需等甲端目录收到相同版本恢复就绪的通知。
            self.wait_for(lambda: any(agent['agent_id'] == self.target and agent['availability'] == 'ready'
                                      and agent['revision'] == target['revision'] for agent in peers.directory(self.alice)))
            options = ['--conversation', conversation] if conversation else ['--to', self.target]
            pending = self.command(self.alice, 'ask', 'extrinsics', *options, '--body', question,
                                   '--timeout', '30', '--json')
            item = self.take(watcher)
            self.assertEqual(item['body'], question)
            self.assertNotIn(item['id'], ids)
            ids.add(item['id'])
            self.result(self.command(self.bob, 'answer', item['id'], '--body', answer, '--json'))
            watcher = self.listen()
            result = self.result(pending)
            self.assertEqual(result['status'], 'answered')
            conversation = conversation or result['conversation_id']
            self.assertEqual(item['conversation_id'], conversation)
            self.assertEqual(result['conversation_id'], conversation)
            answers.append(result['answer'])
        sign = {'LiDAR -> Camera': 1, 'Camera -> LiDAR': -1}[answers[0]]
        scale = {'mm': .001, 'm': 1}[answers[1]]
        x, y, z = 1 + sign * 500 * scale, 0, 5
        self.assertEqual((x, y, z), (1.5, 0, 5))
        self.assertEqual((100 * x / z + 320, 100 * y / z + 240), (350, 240))
        native_wake.unpublish(self.bob, self.target)
        self.wait_for(lambda: not peers.directory(self.alice))
        self.assertFalse(peers.directory(self.bob))
        self.assertEqual(sessions.get_session(self.bob, self.target)['role'], 'private')
