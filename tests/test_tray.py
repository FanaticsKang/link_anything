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
    def test_singleton_mutex_holds_per_data_root(self):
        self.assertTrue(tray._acquire_singleton(self.root))
        self.assertFalse(tray._acquire_singleton(self.root))
        self.assertFalse(tray._acquire_singleton(self.tmp / 'DATA'))
        self.assertTrue(tray._acquire_singleton(self.tmp / 'other'))

    def test_singleton_check_is_skipped_off_windows(self):
        with patch('link.tray.os.name', 'posix'):
            self.assertTrue(tray._acquire_singleton(self.root))
            self.assertTrue(tray._acquire_singleton(self.root))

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
