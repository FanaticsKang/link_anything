"""旧进程只读检查。"""
import json
import os
from unittest.mock import patch

from link import ui, workspace
from tests.test_transcript import DesktopFiles


class MigrationTest(DesktopFiles):
    def test_router(self):
        path = self.home / 'router.heartbeat'
        path.write_text(json.dumps(dict(pid=os.getpid(), ts=10)))
        with patch.object(workspace, '_router_alive', return_value=True):
            with self.assertRaises(RuntimeError):
                ui.make_server(self.home)
        self.assertFalse(workspace._router_alive(os.getpid()))
        with ui.make_server(self.home) as server:
            self.assertTrue(server.warning)
            self.assertNotEqual(server.monitor.path.parent, self.home)
        self.assertEqual(json.loads(path.read_text())['ts'], 10)

    def test_host(self):
        path = self.home / 'cli_sessions.json'
        path.write_text(json.dumps(dict(agents={'a': dict(terminal_id='abc')})))
        with patch.object(workspace, '_host_alive', return_value=True):
            with self.assertRaises(RuntimeError):
                ui.make_server(self.home)
        path.write_text('{')
        with ui.make_server(self.home) as server:
            self.assertTrue(server.warning)
        self.assertEqual(path.read_text(), '{')
