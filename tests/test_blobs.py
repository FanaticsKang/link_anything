"""blobs 的测试：文件库、上限与清理、取件单、落盘与注入文字（设计文档 §5.3、§5.9、§5.12）。"""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link import blobs, sync
from link.ported import write_json
from link.store import Store

PNG = b'\x89PNG\r\n\x1a\n' + bytes(range(16))        # 24 字节，PNG 文件头
ZIP = b'PK\x03\x04' + b'z' * 17                      # 21 字节，zip 文件头


def sha_of(data):
    return hashlib.sha256(data).hexdigest()


class _BlobTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.src = Path(self._tmp.name) / 'src'
        self.src.mkdir()

    def file(self, name, data):
        """在临时目录里造一个源文件。"""
        path = self.src / name
        path.write_bytes(data)
        return path

    def put(self, data, mtime=None):
        """不经过 add，直接往文件库里放一份（造「上一次留下的」文件）。"""
        d = blobs.dir_of(self.store)
        d.mkdir(parents=True, exist_ok=True)
        path = d / sha_of(data)
        path.write_bytes(data)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def parts(self):
        d = blobs.dir_of(self.store)
        return sorted(p.name for p in d.glob('*.part')) if d.is_dir() else []


class TestAdd(_BlobTest):

    def test_add_returns_manifest_entry_and_leaves_no_part(self):
        entry = blobs.add(self.store, self.file('qr.png', PNG))
        self.assertEqual(entry, {'sha': sha_of(PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'})
        self.assertTrue(blobs.has(self.store, entry['sha']))
        self.assertEqual(blobs.path_of(self.store, entry['sha']).read_bytes(), PNG)
        self.assertEqual(self.parts(), [])

    def test_same_content_twice_keeps_one_copy_and_refreshes_time(self):
        first = self.put(b'old', mtime=1000.0)
        entry = blobs.add(self.store, self.file('copy.bin', b'old'))
        self.assertEqual(entry['sha'], first.name)
        self.assertGreater(first.stat().st_mtime, 1000.0)      # 最近用过的排在清理顺序的后面
        self.assertEqual(blobs.usage(self.store), 3)
        self.assertEqual(self.parts(), [])

    def test_type_by_file_header(self):
        cases = [(b'\xff\xd8\xff\x00' + b'j' * 20, 'image/jpeg'), (b'GIF89a' + b'g' * 20, 'image/gif'),
                 (b'RIFF' + b'\x00' * 4 + b'WEBP' + b'w' * 8, 'image/webp'),
                 (b'BM' + b'b' * 20, 'image/bmp'), (b'%PDF-1.7' + b'p' * 20, 'application/pdf'),
                 (ZIP, 'application/zip'), (b'\x00' * 30, 'application/octet-stream')]
        for i, (data, want) in enumerate(cases):
            with self.subTest(want=want):
                self.assertEqual(blobs.add(self.store, self.file('f%d.bin' % i, data))['type'], want)

    def test_rejects_missing_directory_and_oversized(self):
        with self.assertRaises(blobs.BlobError) as ctx:
            blobs.add(self.store, self.src / 'nope.bin')
        self.assertEqual(ctx.exception.code, 'read')
        with self.assertRaises(blobs.BlobError) as ctx:
            blobs.add(self.store, self.src)
        self.assertEqual(ctx.exception.code, 'notfile')
        with mock.patch.object(blobs, 'MAX_FILE_BYTES', 10):
            with self.assertRaises(blobs.BlobError) as ctx:
                blobs.add(self.store, self.file('big.bin', PNG))
        self.assertEqual(ctx.exception.code, 'toolarge')
        self.assertEqual(self.parts(), [])
        self.assertEqual(blobs.usage(self.store), 0)

    def test_store_full_rejects_when_everything_is_referenced(self):
        self.put(PNG)
        write_json(self.store.inbox_dir('A') / 'm1.json',
                   {'id': 'm1', 'from': 'B', 'body': '', 'ts': 1.0,
                    'files': [{'sha': sha_of(PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}]})
        with mock.patch.object(blobs, 'BLOB_CAP', 30):
            with self.assertRaises(blobs.BlobError) as ctx:
                blobs.add(self.store, self.file('new.bin', b'n' * 24))
        self.assertEqual(ctx.exception.code, 'storefull')
        self.assertTrue(blobs.has(self.store, sha_of(PNG)))    # 还有人引用的没被动
        self.assertEqual(self.parts(), [])

    def test_store_full_evicts_unreferenced_to_fit(self):
        self.put(b'o' * 24, mtime=1000.0)                     # 没人引用的旧文件
        with mock.patch.object(blobs, 'BLOB_CAP', 30):
            entry = blobs.add(self.store, self.file('new.bin', b'n' * 24))
        self.assertEqual(blobs.usage(self.store), 24)
        self.assertTrue(blobs.has(self.store, entry['sha']))


class TestCap(_BlobTest):

    def test_referenced_scans_queue_inbox_holding_but_not_archive(self):
        a, b, c = sha_of(b'a'), sha_of(b'b'), sha_of(b'c')
        write_json(self.store.queue_dir / 'msgs' / 'm1.json', {'files': [{'sha': a}]})
        write_json(self.store.inbox_dir('X') / 'm2.json', {'files': [{'sha': b}, {'sha': 'bad'}, 'junk']})
        write_json(self.store.root / 'holding' / 'msgs' / 'm3.json', {'msg': {'files': [{'sha': c}]}})
        write_json(self.store.archive_dir('X') / 'm4.json', {'files': [{'sha': sha_of(b'd')}]})
        (self.store.inbox_dir('X') / 'broken.json').write_text('{not json', encoding='utf-8')
        self.assertEqual(blobs.referenced(self.store), {a, b, c})

    def test_make_room_evicts_oldest_unreferenced_first_and_spares_protected(self):
        old, mid, new = (self.put(b'o' * 10, mtime=1000.0), self.put(b'm' * 10, mtime=2000.0),
                         self.put(b'n' * 10, mtime=3000.0))
        with mock.patch.object(blobs, 'BLOB_CAP', 10):
            removed = blobs.make_room(self.store, 0, protect={mid.name})
        self.assertEqual(removed, [old.name, new.name])
        self.assertFalse(old.exists())
        self.assertTrue(mid.exists())

    def test_make_room_raises_when_nothing_can_go(self):
        keep = self.put(b'k' * 10)
        with mock.patch.object(blobs, 'BLOB_CAP', 5):
            with self.assertRaises(blobs.BlobError) as ctx:
                blobs.make_room(self.store, 0, protect={keep.name})
        self.assertEqual(ctx.exception.code, 'storefull')
        self.assertTrue(keep.exists())

    def test_make_room_under_cap_deletes_nothing(self):
        self.put(b'x' * 10)
        self.assertEqual(blobs.make_room(self.store, 5), [])
        self.assertEqual(blobs.usage(self.store), 10)

    def test_sweep_parts_removes_only_stale_ones(self):
        d = blobs.dir_of(self.store)
        d.mkdir(parents=True)
        stale, fresh = d / 'aa.part', d / 'bb.part'
        stale.write_bytes(b'1')
        fresh.write_bytes(b'2')
        os.utime(stale, (1000.0, 1000.0))
        self.assertEqual(blobs.sweep_parts(self.store, older_than=60.0, ts=1000.0 + 61.0), 1)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())

    def test_sync_never_lists_the_blob_store(self):
        self.put(b'x' * 1000)
        self.assertFalse(any('blobs/' in p for p in sync.remote_paths(self.store)))
        self.assertEqual(sync.center_paths(self.store, 'local'), [])
