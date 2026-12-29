"""专线通道的测试：FileServer 的流式收发、命令行与端口、对面的两个子命令
（设计文档《2026-12-10-link-anything-file-transfer-design.md》§5.7、§5.8）。"""
import contextlib
import hashlib
import io
import os
import socket
import subprocess
import tempfile
import time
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
            # 客户端可能在服务端最后一次写入返回、累计字节前收到完整响应。
            deadline = time.monotonic() + 2
            while progress.done < len(PAYLOAD) and time.monotonic() < deadline:
                time.sleep(0.01)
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
            req = urllib.request.Request(_url(fs, 'blob'), data=b'', method='PUT')
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                _OPENER.open(req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)
        self.assertFalse(part.exists())

    def test_unknown_name_is_404(self):
        with remote.FileServer() as fs:
            fs.add('req.json', b'{}')
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                _OPENER.open(_url(fs, 'other'), timeout=5)
            self.assertEqual(ctx.exception.code, 404)
            # 空请求体避免 Windows 在服务端提前拒绝未读正文时重置连接。
            req = urllib.request.Request(_url(fs, 'other'), data=b'', method='PUT')
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                _OPENER.open(req, timeout=5)
            self.assertEqual(ctx.exception.code, 404)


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


class TestBlobCommands(_ChannelTest):
    """对面的两个子命令（设计 §5.8）：临时数据根里放一份 machine.json，这个数据根就是「对面」。"""

    def setUp(self):
        super().setUp()
        write_json(self.tmp / 'machine.json', {'machine': 'OFFICE-PC', 'installed_at': 1.0})

    def run_cmd(self, argv):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as e:
                rc = e.code if isinstance(e.code, int) else 1
        return rc, out.getvalue(), err.getvalue()

    def put(self, data):
        d = blobs.dir_of(self.store)
        d.mkdir(parents=True, exist_ok=True)
        path = d / _sha_of(data)
        path.write_bytes(data)
        return path

    def fetch(self, url, data=PAYLOAD, size=None):
        return self.run_cmd(['blob-fetch', '--machine', 'OFFICE-PC', '--sha', _sha_of(data),
                             '--size', str(len(data) if size is None else size), '--url', url])

    def send(self, url, data=PAYLOAD):
        return self.run_cmd(['blob-send', '--machine', 'OFFICE-PC', '--sha', _sha_of(data), '--url', url])

    def parts(self):
        d = blobs.dir_of(self.store)
        return sorted(p.name for p in d.glob('*.part')) if d.is_dir() else []

    def test_fetch_downloads_verifies_and_renames(self):
        with remote.FileServer() as fs:
            fs.add('blob', PAYLOAD)
            rc, out, err = self.fetch(_url(fs, 'blob'))
        self.assertEqual((rc, out, err), (0, 'LINK_BLOB_OK %s\n' % _sha_of(PAYLOAD), ''))
        self.assertEqual(blobs.path_of(self.store, _sha_of(PAYLOAD)).read_bytes(), PAYLOAD)
        self.assertEqual(self.parts(), [])

    def test_fetch_with_blob_already_present_answers_ok_without_downloading(self):
        self.put(PAYLOAD)
        rc, out, _ = self.fetch('http://127.0.0.1:9/nothing')     # 中心那边根本没人听：不去取
        self.assertEqual((rc, out), (0, 'LINK_BLOB_OK %s\n' % _sha_of(PAYLOAD)))

    def test_fetch_refuses_another_machine(self):
        rc, out, err = self.run_cmd(['blob-fetch', '--machine', 'OTHER-PC', '--sha', 'a' * 64,
                                     '--size', '1', '--url', 'http://127.0.0.1:9/x'])
        self.assertEqual((rc, out), (2, ''))
        self.assertIn('只有那台机器能跑 blob-fetch', err)

    def test_fetch_reports_content_mismatch_and_keeps_nothing(self):
        other = bytes(reversed(range(256))) * 1024
        with remote.FileServer() as fs:
            fs.add('blob', other)
            rc, out, err = self.fetch(_url(fs, 'blob'))
        self.assertEqual(rc, 1)
        self.assertEqual(out, 'LINK_BLOB_ERR mismatch\n')
        self.assertIn('指纹不符', err)
        self.assertFalse(blobs.dir_of(self.store).exists() and list(blobs.dir_of(self.store).iterdir()))

    def test_fetch_reports_size_mismatch(self):
        with remote.FileServer() as fs:
            fs.add('blob', PAYLOAD)
            rc, out, _ = self.fetch(_url(fs, 'blob'), size=len(PAYLOAD) + 1)
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR mismatch\n'))

    def test_fetch_reports_unreachable_center(self):
        probe = socket.socket()
        probe.bind(('127.0.0.1', 0))
        dead_port = probe.getsockname()[1]
        probe.close()
        rc, out, err = self.fetch('http://127.0.0.1:%d/x' % dead_port)
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR fetch\n'))
        self.assertIn('取不到文件', err)
        self.assertEqual(self.parts(), [])

    def test_fetch_reports_full_store(self):
        self.put(PAYLOAD)                                     # 没人引用的旧文件也腾不出这么多
        with mock.patch.object(blobs, 'BLOB_CAP', 10), remote.FileServer() as fs:
            fs.add('blob', PAYLOAD + b'!')
            rc, out, err = self.fetch(_url(fs, 'blob'), data=PAYLOAD + b'!')
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR storefull\n'))

    def test_fetch_reports_no_disk_space(self):
        with mock.patch.object(blobs, 'FREE_MARGIN', 1 << 62), remote.FileServer() as fs:
            fs.add('blob', PAYLOAD)
            rc, out, err = self.fetch(_url(fs, 'blob'))
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR nospace\n'))

    def test_send_uploads_the_blob(self):
        self.put(PAYLOAD)
        with remote.FileServer() as fs:
            progress, part = fs.receive('blob', self.tmp / 'recv', expected_size=len(PAYLOAD))
            rc, out, err = self.send(_url(fs, 'blob'))
        self.assertEqual((rc, out, err), (0, 'LINK_BLOB_OK %s\n' % _sha_of(PAYLOAD), ''))
        self.assertEqual(part.read_bytes(), PAYLOAD)
        self.assertEqual(progress.done, len(PAYLOAD))

    def test_send_reports_missing_blob(self):
        with remote.FileServer() as fs:
            rc, out, err = self.send(_url(fs, 'blob'), data=b'never stored')
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR missing\n'))
        self.assertIn('文件库里没有这份文件', err)

    def test_send_reports_center_refusal(self):
        self.put(PAYLOAD)
        with remote.FileServer() as fs:
            rc, out, err = self.send(_url(fs, 'blob'))          # 中心没收这个条目：404
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR send\n'))

    def test_send_refuses_another_machine(self):
        rc, out, err = self.run_cmd(['blob-send', '--machine', 'OTHER-PC', '--sha', 'a' * 64,
                                     '--url', 'http://127.0.0.1:9/x'])
        self.assertEqual((rc, out), (2, ''))
        self.assertIn('只有那台机器能跑 blob-send', err)

    def test_old_cli_rejects_unknown_subcommand_the_way_the_center_expects(self):
        # 「版本旧」的判别靠的就是这个形状：argparse 对不认识的子命令退出 2、stderr 含 invalid choice
        rc, out, err = self.run_cmd(['no-such-command', '--machine', 'x'])
        self.assertEqual(rc, 2)
        self.assertIn('invalid choice', err)

    def test_sync_probe_lists_the_new_module(self):
        self.assertIn('blobs', sync.LINK_MODULES)
        rc, out, err = self.run_cmd(['sync-probe'])
        self.assertEqual(rc, 0, err)
        self.assertTrue(out.startswith('LINK_SYNC_PROBE machine=OFFICE-PC '), out)
