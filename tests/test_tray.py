"""托盘只持有本机工作台。"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from link import tray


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

    def test_run(self):
        with patch.object(tray, '_show') as show:
            self.assertEqual(tray.run(self.root), 0)
            server, = show.call_args.args
            self.assertIsNone(server.monitor.db)
            self.assertEqual(server.fileno(), -1)
