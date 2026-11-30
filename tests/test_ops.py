"""ops.py 测试：部门的推导、部门名的读写与校验、router 的启动与停止。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link import ops
from link.ported import write_json
from link.store import Store


class TestDepartment(unittest.TestCase):

    def test_this_machine_prefers_computername(self):
        with mock.patch.dict(os.environ, {'COMPUTERNAME': 'BOX1'}):
            self.assertEqual(ops.this_machine(), 'BOX1')
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch('link.ops.platform.node', return_value='node1'):
                self.assertEqual(ops.this_machine(), 'node1')
            with mock.patch('link.ops.platform.node', return_value=''):
                self.assertEqual(ops.this_machine(), 'local')

    def test_department_of_derives_harness_and_machine(self):
        cases = [({}, ('zcode', 'ZHUANZ')),                                        # 两个字段都没有
                 ({'harness': 'chatgpt', 'machine': 'local'}, ('chatgpt', 'ZHUANZ')),
                 ({'harness': '', 'machine': 7}, ('zcode', 'ZHUANZ')),             # 空串、非字符串按没有
                 ({'harness': 'zcode', 'machine': '171docker'}, ('zcode', '171docker'))]
        with mock.patch('link.ops.this_machine', return_value='ZHUANZ'):
            for rec, key in cases:
                with self.subTest(rec=rec):
                    self.assertEqual(ops.department_of(rec), key)

    def test_display_name(self):
        names = {'zcode': {'ZHUANZ': '研发部'}}
        self.assertEqual(ops.display_name(names, 'zcode', 'ZHUANZ'), ('研发部', True))
        self.assertEqual(ops.display_name(names, 'zcode', 'BOX2'), ('BOX2', False))
        self.assertEqual(ops.display_name({}, 'chatgpt', 'BOX3'), ('BOX3', False))


class _NamesFileTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def _path(self):
        return self.store.root / 'departments.json'


class TestLoadDepartments(_NamesFileTest):

    def test_missing_file_means_no_renames(self):
        errors = []
        self.assertEqual(ops.load_departments(self.store, errors), {})
        self.assertEqual(errors, [])

    def test_well_formed_file_is_returned(self):
        write_json(self._path(), {'zcode': {'ZHUANZ': '研发部', 'other': 'X'}})
        self.assertEqual(ops.load_departments(self.store),
                         {'zcode': {'ZHUANZ': '研发部', 'other': 'X'}})

    def test_bad_file_is_reported_and_treated_as_empty(self):
        for text in ('不是 JSON', '[]', '{"zcode": ["ZHUANZ"]}', '{"zcode": {"ZHUANZ": 5}}', ''):
            with self.subTest(text=text):
                self._path().write_text(text, encoding='utf-8')
                errors = []
                self.assertEqual(ops.load_departments(self.store, errors), {})
                self.assertEqual(errors, ['departments.json'])
                self.assertEqual(ops.load_departments(self.store), {})   # 不传 errors 也一样：当作没有，不抛

    def test_unreadable_file_is_reported_not_fatal(self):
        self._path().write_text('{}', encoding='utf-8')
        errors = []
        with mock.patch('link.ops.read_text_retry', side_effect=PermissionError):
            self.assertEqual(ops.load_departments(self.store, errors), {})
        self.assertEqual(errors, ['departments.json'])


class TestSaveDepartmentName(_NamesFileTest):

    def setUp(self):
        super().setUp()
        self.known = [('zcode', 'ZHUANZ'), ('zcode', 'BOX2')]

    def test_save_and_restore_default(self):
        self.assertEqual(ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '  研发部  ', self.known),
                         {'name': '研发部', 'renamed': True})
        self.assertEqual(json.loads(self._path().read_text(encoding='utf-8')),
                         {'zcode': {'ZHUANZ': '研发部'}})
        ops.save_department_name(self.store, 'zcode', 'BOX2', '测试机', self.known)      # 部门名可以重复，不查重
        self.assertEqual(json.loads(self._path().read_text(encoding='utf-8')),
                         {'zcode': {'ZHUANZ': '研发部', 'BOX2': '测试机'}})
        self.assertEqual(ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '  ', self.known),
                         {'name': 'ZHUANZ', 'renamed': False})           # 清空 = 恢复默认名，只删这一项
        self.assertEqual(json.loads(self._path().read_text(encoding='utf-8')),
                         {'zcode': {'BOX2': '测试机'}})
        ops.save_department_name(self.store, 'zcode', 'BOX2', '', self.known)   # 最后一个也恢复：留成空对象
        self.assertEqual(json.loads(self._path().read_text(encoding='utf-8')), {})

    def test_restore_when_never_renamed_writes_nothing(self):
        self.assertEqual(ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '', self.known),
                         {'name': 'ZHUANZ', 'renamed': False})
        self.assertFalse(self._path().exists())

    def test_forty_chars_ok_forty_one_rejected_and_default_kept(self):
        ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '甲' * 40, self.known)
        self.assertEqual(ops.load_departments(self.store), {'zcode': {'ZHUANZ': '甲' * 40}})
        with self.assertRaises(ops.Invalid):
            ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '甲' * 41, self.known)
        self.assertEqual(ops.load_departments(self.store), {'zcode': {'ZHUANZ': '甲' * 40}})   # 被拒时不落盘

    def test_invalid_names_are_rejected(self):
        for bad in ('a\nb', 'a\tb', 'a\x00', 'a\x7f', 'a\ud800b', 5, None, ['x']):
            with self.subTest(bad=bad), self.assertRaises(ops.Invalid):
                ops.save_department_name(self.store, 'zcode', 'ZHUANZ', bad, self.known)
        self.assertFalse(self._path().exists())
        # 首尾的换行与制表符算空白，会被去掉，不算控制字符
        self.assertEqual(
            ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '\n研发\t', self.known)['name'], '研发')

    def test_unknown_department_or_bad_keys_are_not_found(self):
        for h, m in (('zcode', 'NOWHERE'), ('nope', 'ZHUANZ'), (None, 'ZHUANZ'), ('zcode', 7)):
            with self.subTest(h=h, m=m), self.assertRaises(ops.NotFound):
                ops.save_department_name(self.store, h, m, 'x', self.known)
        self.assertFalse(self._path().exists())

    def test_corrupt_file_refuses_to_write(self):
        self._path().write_text('{"zcode": {"ZHUANZ": "研发"', encoding='utf-8')      # 截断的 JSON
        with self.assertRaises(ops.Corrupt):
            ops.save_department_name(self.store, 'zcode', 'BOX2', '测试机', self.known)
        self.assertEqual(self._path().read_text(encoding='utf-8'), '{"zcode": {"ZHUANZ": "研发"')   # 原样
        self.assertEqual(list(self.store.root.glob('*.tmp')), [])                        # 不留半截文件

    def test_lock_timeout_propagates(self):
        with mock.patch('link.ops.locked', side_effect=OSError('锁超时')), self.assertRaises(OSError):
            ops.save_department_name(self.store, 'zcode', 'ZHUANZ', '研发部', self.known)
        self.assertFalse(self._path().exists())
