"""专线通道的测试：FileServer 的流式收发、命令行与端口、对面的两个子命令
（设计文档《2026-12-10-link-anything-file-transfer-design.md》§5.7、§5.8）。"""
import contextlib
import hashlib
import io
import os
import socket
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from unittest import mock

from link import blobs, cli, remote, sync
from link.ported import write_json
from link.store import Store

# 本机常驻代理不放 127.* 例外：回环 HTTP 一律走禁代理的 opener
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PAYLOAD = bytes(range(256)) * 1024          # 256 KiB


def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


def _url(fs, name):
    """不经隧道、直连中心的端口（测试里隧道不存在，端口就是它）。"""
    return 'http://127.0.0.1:%d%s' % (fs.port, fs.url_path(name))


class _ChannelTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.store = Store(self.tmp)


class TestFileServerStreaming(_ChannelTest):

    def test_add_file_streams_from_disk_and_counts_progress(self):
        path = self.tmp / 'big.bin'
        path.write_bytes(PAYLOAD)
        with remote.FileServer() as fs:
            progress = fs.add_file('blob', path)
            with mock.patch.object(remote, 'XFER_CHUNK', 1000):      # 读写块缩小：验的是分块，不是大小
                with _OPENER.open(_url(fs, 'blob'), timeout=5) as resp:
                    self.assertEqual(resp.headers['Content-Length'], str(len(PAYLOAD)))
                    self.assertEqual(resp.read(), PAYLOAD)
            self.assertEqual(progress.done, len(PAYLOAD))

    def test_in_memory_entry_is_unchanged(self):
        with remote.FileServer() as fs:
            fs.add('req.json', b'{"v": 1}')
            with _OPENER.open(_url(fs, 'req.json'), timeout=5) as resp:
                self.assertEqual(resp.headers['Content-Length'], '8')
                self.assertEqual(resp.read(), b'{"v": 1}')

    def test_receive_streams_put_into_a_part_and_counts_progress(self):
        with remote.FileServer() as fs:
            progress, part = fs.receive('blob', self.tmp, expected_size=len(PAYLOAD))
            self.assertEqual(part.parent, self.tmp)
            with open(self.tmp / 'src.bin', 'wb') as out:
                out.write(PAYLOAD)
            with open(self.tmp / 'src.bin', 'rb') as fin:
                req = urllib.request.Request(_url(fs, 'blob'), data=fin, method='PUT',
                                             headers={'Content-Length': str(len(PAYLOAD))})
                with mock.patch.object(remote, 'XFER_CHUNK', 1000):
                    with _OPENER.open(req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
            self.assertEqual(part.read_bytes(), PAYLOAD)
            self.assertEqual(progress.done, len(PAYLOAD))

    def test_receive_rejects_wrong_length_and_leaves_no_part(self):
        with remote.FileServer() as fs:
            _progress, part = fs.receive('blob', self.tmp, expected_size=10)
            req = urllib.request.Request(_url(fs, 'blob'), data=b'abcde', method='PUT')
            with self.assertRaises((urllib.error.HTTPError, urllib.error.URLError)):
                _OPENER.open(req, timeout=5)
        self.assertFalse(part.exists())

    def test_unknown_name_is_404(self):
        with remote.FileServer() as fs:
            fs.add('req.json', b'{}')
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                _OPENER.open(_url(fs, 'other'), timeout=5)
            self.assertEqual(ctx.exception.code, 404)
            req = urllib.request.Request(_url(fs, 'other'), data=b'x', method='PUT')
            with self.assertRaises((urllib.error.HTTPError, urllib.error.URLError)):
                _OPENER.open(req, timeout=5)


class TestChannelCommands(unittest.TestCase):

    SHA = 'a' * 64
    PY = 'C:/Users/u/.link_anything/python/python.exe'
    CLI = 'C:/Users/u/.link_anything/link/cli.py'
    URL = 'http://127.0.0.1:41234/tok/req'

    def test_blob_port_is_separate_from_the_sync_port(self):
        self.assertEqual(remote.blob_port('OFFICE-PC'), 48206)
        self.assertEqual(remote.blob_port('OFFICE-PC'), 40000 + zlib.crc32(b'OFFICE-PC') % 20000)
        self.assertNotEqual(remote.blob_port('OFFICE-PC'), 20000 + zlib.crc32(b'OFFICE-PC') % 20000)
        self.assertTrue(40000 <= remote.blob_port('CQCA202018948') < 60000)

    def test_command_shapes_follow_sync_command(self):
        self.assertEqual(remote.blob_fetch_command(self.PY, self.CLI, 'OFFICE-PC', self.SHA, 12, self.URL),
                         '"%s" "%s" blob-fetch --machine OFFICE-PC --sha %s --size 12 --url %s'
                         % (self.PY, self.CLI, self.SHA, self.URL))
        self.assertEqual(remote.blob_send_command(self.PY, self.CLI, 'OFFICE-PC', self.SHA, self.URL),
                         '"%s" "%s" blob-send --machine OFFICE-PC --sha %s --url %s'
                         % (self.PY, self.CLI, self.SHA, self.URL))
        self.assertEqual(remote.sync_command(self.PY, self.CLI, 'OFFICE-PC', self.URL),
                         '"%s" "%s" sync --machine OFFICE-PC --url %s' % (self.PY, self.CLI, self.URL))

    def test_popen_tunnel_ssh_opens_tunnel_with_pipes_and_no_window(self):
        with mock.patch('subprocess.Popen') as popen:
            proc = remote.popen_tunnel_ssh('kang@office-pc', 2222, key='k', remote_port=48206,
                                           center_port=55555, command='"py" "cli" sync')
        argv = popen.call_args.args[0]
        self.assertEqual(argv[-1], '"py" "cli" sync')
        self.assertIn('-R', argv)
        self.assertIn('127.0.0.1:48206:127.0.0.1:55555', argv)
        self.assertEqual(popen.call_args.kwargs['creationflags'], remote._no_window())
        self.assertEqual((popen.call_args.kwargs['stdout'], popen.call_args.kwargs['stderr']),
                         (subprocess.PIPE, subprocess.PIPE))
        self.assertIs(proc, popen.return_value)
