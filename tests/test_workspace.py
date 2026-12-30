"""旧进程只读检查。"""
import json
import os
from unittest.mock import patch

from link import ui, workspace
from tests.test_transcript import DesktopFiles


class MigrationTest(DesktopFiles):
    def test_plan_quota_action(self):
        with self.assertRaises(ValueError):
            workspace.handle(None, 'plan_quota', {'url': 'https://example.org'})
        with patch('link.workspace.get_plan_quotas', return_value=[]) as query:
            self.assertEqual(workspace.handle(None, 'plan_quota', {}), {'items': []})
            query.assert_called_once_with()

    def test_rename_fields(self):
        for data in (dict(key='k'), dict(name='n'), dict(key='k', name=5),
                     dict(key='k', name='n', native_title='x')):
            with self.subTest(data=data), self.assertRaises(ValueError):
                workspace.handle(None, 'rename', data)

    def test_router(self):
        path = self.home / 'router.heartbeat'
        path.write_text(json.dumps(dict(pid=os.getpid(), ts=10)))
        source = 'subprocess.check_output' if os.name == 'nt' else 'pathlib.Path.read_bytes'
        with patch(source) as output:
            for command in (b'python link/cli.py serve', rb'python link\cli.py serve',
                            rb'python "C:\old version\link\cli.py" serve', b'python -m link.cli serve'):
                with self.subTest(command=command), self.assertRaises(RuntimeError):
                    output.return_value = command
                    with ui.make_server(self.home):
                        pass
            output.return_value = b'python another_link/cli.py serve'
            with ui.make_server(self.home) as server:
                self.assertFalse(server.warning)
                self.assertNotEqual(server.monitor.path.parent, self.home)
        self.assertEqual(json.loads(path.read_text())['ts'], 10)

    def test_host(self):
        path = self.home / 'cli_sessions.json'
        path.write_text(json.dumps(dict(agents={'a': dict(terminal_id='abc')})))
        with patch.object(workspace, '_host_alive', return_value=True):
            with self.assertRaises(RuntimeError):
                ui.make_server(self.home)
        with patch.object(workspace, '_host_alive', return_value=False):
            self.assertFalse(workspace.check_legacy(self.home))
        path.write_text('{')
        with ui.make_server(self.home) as server:
            self.assertTrue(server.warning)
        self.assertEqual(path.read_text(), '{')
