"""托盘只持有本机工作台。"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from link import tray, ui


class TrayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / 'data'

    @unittest.skipUnless(os.name == 'nt', '命名互斥体只有 Windows 有')
    def test_shared_singleton_in_both_orders(self):
        with patch.object(tray, '_notice'), patch.object(ui.webbrowser, 'open'), patch('sys.stderr'):
            serve = ui.UiServer.serve_forever

            def check_tray(server):
                with patch.object(tray, '_show'), patch.object(ui.UiServer, 'serve_forever', serve):
                    self.assertEqual(tray.run(self.tmp / 'DATA'), 1)

            with patch.object(ui.UiServer, 'serve_forever', check_tray):
                self.assertEqual(ui.run(self.root), 0)

            def check_foreground(server):
                with ui.make_server(self.tmp / 'other'), patch.object(ui.UiServer, 'serve_forever'):
                    self.assertEqual(ui.run(self.root), 1)

            with patch.object(tray, '_show', side_effect=check_foreground):
                self.assertEqual(tray.run(self.root), 0)
            with ui.make_server(self.root) as server:
                self.assertIsNotNone(server.monitor.db)

    def test_start_failure_releases_lock(self):
        with patch.object(ui.DesktopMonitor, 'start', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            ui.make_server(self.root)
        with ui.make_server(self.root) as server:
            self.assertIsNotNone(server.monitor.db)

    def test_default_click_opens_token_url(self):
        pystray = MagicMock()
        with patch.dict('sys.modules', {'pystray': pystray, 'PIL': MagicMock()}), \
                patch.object(tray.webbrowser, 'open') as browser, ui.make_server(self.root) as server:
            tray._show(server)
            open_item, quit_item = pystray.MenuItem.call_args_list
            self.assertTrue(open_item.kwargs['default'])
            open_item.args[1](None, None)
            browser.assert_called_once_with(f'http://127.0.0.1:{server.server_port}/#token={server.token}')
            icon = pystray.Icon.return_value
            quit_item.args[1](icon, None)
            icon.stop.assert_called_once_with()

    def test_run(self):
        with patch.object(tray, '_show') as show:
            self.assertEqual(tray.run(self.root), 0)
            server, = show.call_args.args
            self.assertIsNone(server.monitor.db)
            self.assertEqual(server.fileno(), -1)
