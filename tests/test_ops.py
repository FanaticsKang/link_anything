"""通讯数据分组、接线和清理测试。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link import machines, ops
from link.ported import read_json, write_json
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


class TestCreateGroup(_NamesFileTest):
    """create_group：去重排序、全员两两双向接线（每对一个方向一个文件）、一条 topo 事件。"""

    def setUp(self):
        super().setUp()
        for name, sid in (('A', 'sid-A'), ('B', 'sid-B'), ('C', 'sid-C')):
            self.store.register(name, sid, 'local', '')

    def _edge_files(self):
        return sorted(p.name for p in self.store.edges_dir.glob('*.json'))

    def test_two_members_both_directions_and_one_topo(self):
        result = ops.create_group(self.store, ['B', 'A', 'B'])
        self.assertEqual(result, {'members': ['A', 'B'], 'pairs': 1})
        self.assertEqual(self._edge_files(), ['A__B.json', 'B__A.json'])
        self.assertEqual(len(self.store.pending('topo')), 1)
        evt = read_json(self.store.pending('topo')[0])
        self.assertEqual(evt['kind'], 'topo')
        self.assertEqual(evt['names'], ['A', 'B'])

    def test_three_members_pairwise(self):
        result = ops.create_group(self.store, ['C', 'A', 'B'])
        self.assertEqual(result, {'members': ['A', 'B', 'C'], 'pairs': 3})
        self.assertEqual(self._edge_files(),
                         ['A__B.json', 'A__C.json', 'B__A.json', 'B__C.json',
                          'C__A.json', 'C__B.json'])
        evt = read_json(self.store.pending('topo')[0])
        self.assertEqual(evt['names'], ['A', 'B', 'C'])

    def test_fewer_than_two_after_dedup_is_invalid(self):
        for members in ([], ['A'], ['A', 'A'], None, 'A', [5, 6], ['A', 5]):
            with self.subTest(members=members), self.assertRaises(ops.Invalid):
                ops.create_group(self.store, members)
        self.assertEqual(self._edge_files(), [])
        self.assertEqual(self.store.pending('topo'), [])

    def test_unregistered_member_is_not_found(self):
        for members in (['A', 'ghost'], ['ghost', 'A']):
            with self.subTest(members=members), self.assertRaises(ops.NotFound):
                ops.create_group(self.store, members)
        self.assertEqual(self._edge_files(), [])                # 一条边都没落
        self.assertEqual(self.store.pending('topo'), [])        # topo 事件也没有

    def test_member_name_failing_valid_key_is_not_found(self):
        # 名字过不了 valid_key（'../x' 之类）按未注册抛 NotFound：不拿去拼 agents/、edges/ 的路径。
        # 界外有同名文件时（数据根下的 x.json）store.agent('../x') 会读到它、注册检查形同虚设，
        # add_edge 还会把边写到 edges/ 之外——这道检查就是拦这条路的
        write_json(self.store.root / 'x.json', {'name': 'x'})
        with self.assertRaises(ops.NotFound):
            ops.create_group(self.store, ['A', '../x'])
        self.assertEqual(self._edge_files(), [])                # 一条边都没落
        self.assertEqual(list(self.store.edges_dir.iterdir()), [])   # 连子目录也没造出来
        self.assertFalse((self.store.root / 'x__A.json').exists())   # edges/ 之外的界外落盘没有
        self.assertEqual(self.store.pending('topo'), [])


class TestWire(_NamesFileTest):
    """wire／unwire：双向落边＋一条 topo 事件；拆线两条边都删；校验照 create_group。"""

    def setUp(self):
        super().setUp()
        for name, sid in (('A', 'sid-A'), ('B', 'sid-B')):
            self.store.register(name, sid, 'local', '')

    def _edge_files(self):
        return sorted(p.name for p in self.store.edges_dir.glob('*.json'))

    def test_wire_writes_both_directions_and_one_topo(self):
        self.assertEqual(ops.wire(self.store, 'A', 'B'), {'from': 'A', 'to': 'B'})
        self.assertEqual(self._edge_files(), ['A__B.json', 'B__A.json'])
        self.assertEqual([read_json(p)['names'] for p in self.store.pending('topo')], [['A', 'B']])

    def test_wire_completes_a_one_way_edge_and_leaves_it_in_place(self):
        # 终端留下的单向（A → B）：wire 把缺的那条补上，变成双向
        self.store.add_edge('A', 'B', one_way=True)
        self.assertEqual(ops.wire(self.store, 'A', 'B'), {'from': 'A', 'to': 'B'})
        self.assertEqual(self._edge_files(), ['A__B.json', 'B__A.json'])

    def test_unwire_removes_both_directions_and_emits_topo(self):
        self.store.add_edge('A', 'B')
        self.assertEqual(ops.unwire(self.store, 'A', 'B'), {'from': 'A', 'to': 'B'})
        self.assertEqual(self._edge_files(), [])
        self.assertEqual([read_json(p)['names'] for p in self.store.pending('topo')], [['A', 'B']])

    def test_unwire_without_an_edge_is_not_an_error(self):
        self.assertEqual(ops.unwire(self.store, 'A', 'B'), {'from': 'A', 'to': 'B'})
        self.assertEqual(self._edge_files(), [])
        self.assertEqual(len(self.store.pending('topo')), 1)          # 拆了个不在的：照样发一条 topo

    def test_bad_names_are_invalid_or_not_found(self):
        for a, b in (('A', 'A'), ('A', ''), (5, 'B'), ('A', None), (['A'], 'B')):
            with self.subTest(a=a, b=b, call='wire'), self.assertRaises(ops.Invalid):
                ops.wire(self.store, a, b)
            with self.subTest(a=a, b=b, call='unwire'), self.assertRaises(ops.Invalid):
                ops.unwire(self.store, a, b)                          # 拆线走同一段校验
        write_json(self.store.root / 'x.json', {'name': 'x'})         # 界外有同名文件：注册检查不能形同虚设
        for a, b in (('A', 'ghost'), ('ghost', 'A'), ('A', '../x')):
            with self.subTest(a=a, b=b), self.assertRaises(ops.NotFound):
                ops.wire(self.store, a, b)
        with self.assertRaises(ops.NotFound):
            ops.unwire(self.store, 'A', 'ghost')
        self.assertEqual(self._edge_files(), [])
        self.assertEqual(self.store.pending('topo'), [])


class TestDeleteAgent(_NamesFileTest):
    """验证清理目标的通信记录，保留对照文件，不再写入归档请求。"""

    def _full_face(self, harness=''):
        """把删除面的每一处都放上 A 的文件，并给 B 放上对照文件（删完只剩 B 的）。"""
        self.store.register('A', 'sid-A', 'local', 'A 的说明', harness)
        self.store.register('B', 'sid-B', 'local', 'B 的说明')
        self.store.add_edge('A', 'B')
        self.store.deliver('A', {'id': 'm1', 'from': 'B', 'kind': 'msg', 'body': '你好', 'ts': 1.0})
        self.store.poll_inbox('A')                              # m1 收走，进归档
        self.store.deliver('A', {'id': 'm2', 'from': 'B', 'kind': 'msg', 'body': '在吗', 'ts': 2.0})
        self.store.set_caps('A', [{'name': '查合同', 'desc': '能查合同台账'}])
        self.store.set_caps('B', [{'name': '查天气', 'desc': '能查天气'}])
        self.store.set_wake_state('A', {'tries': 3})
        self.store.set_wake_state('B', {'tries': 1})
        self.store.request_wake('A', 'sid-A')
        self.store.request_wake('B', 'sid-B')
        self.store.enqueue_reg('A', 'sid-A')
        self.store.enqueue_reg('B', 'sid-B')
        self.store.enqueue_msg('A', 'A 发的')
        self.store.enqueue_msg('B', 'B 发的')
        self.store.save_outbox('A', {'ask': 'ask1', 'from': 'A', 'items': [], 'body': '问', 'ts': 1.0})
        self.store.save_outbox('B', {'ask': 'ask2', 'from': 'B', 'items': [], 'body': '问', 'ts': 1.0})
        write_json(self.store.asks_dir / 'ask1.json', {'id': 'ask1', 'ask': 'ask1', 'from': 'A'})
        (self.store.queue_dir / 'msgs' / 'garbage.json').write_text('不是 JSON', encoding='utf-8')

    def test_full_sweep(self):
        self._full_face()
        result = ops.delete_agent(self.store, 'A')
        self.assertEqual(result, {'name': 'A', 'session_id': 'sid-A', 'leftovers': []})
        # 身份文件与两方向的边
        self.assertFalse((self.store.agents_dir / 'A.json').exists())
        self.assertTrue((self.store.agents_dir / 'B.json').exists())
        self.assertEqual(list(self.store.edges_dir.glob('*.json')), [])
        # 能力项、唤醒重试状态、唤醒请求
        self.assertFalse((self.store.caps_dir / 'A.json').exists())
        self.assertTrue((self.store.caps_dir / 'B.json').exists())
        self.assertFalse((self.store.wake_state_dir / 'A.json').exists())
        self.assertTrue((self.store.wake_state_dir / 'B.json').exists())
        self.assertFalse((self.store.wake_dir / 'A.json').exists())
        self.assertTrue((self.store.wake_dir / 'B.json').exists())
        # 队列：只删它的（regs 按名字、msgs 按发件人），别人的照留，读不出的跳过
        regs = [read_json(p) for p in self.store.pending('regs')]
        self.assertEqual([r['name'] for r in regs], ['B'])
        kept = [read_json(p) for p in self.store.pending('msgs') if p.name != 'garbage.json']
        self.assertEqual([m['from'] for m in kept], ['B'])
        self.assertTrue((self.store.queue_dir / 'msgs' / 'garbage.json').exists())
        # inbox／archive／outbox 三个目录整删
        self.assertFalse((self.store.inbox_root / 'A').exists())
        self.assertFalse((self.store.archive_root / 'A').exists())
        self.assertFalse((self.store.outbox_root / 'A').exists())
        self.assertTrue((self.store.outbox_root / 'B').is_dir())
        # asks/ 不动（按编号归属、24 小时 TTL 自己清）
        self.assertTrue((self.store.asks_dir / 'ask1.json').exists())
        self.assertFalse(self.store.pending_requests())
        self.assertFalse(list(self.store.spool_root.iterdir()))

    def test_unregistered_agent_is_not_found(self):
        self.store.register('B', 'sid-B')
        for name in ('ghost', '', 5, None, 'a__b'):
            with self.subTest(name=name), self.assertRaises(ops.NotFound):
                ops.delete_agent(self.store, name)
        self.assertEqual(self.store.pending_requests(), [])     # 没写归档请求

    def test_leftovers_on_occupied_file(self):
        # 模拟占用：agents/A.json 这一文件的 unlink 每次都抛 PermissionError（别的照删）
        self._full_face()
        target = self.store.agents_dir / 'A.json'
        real_unlink = Path.unlink

        def flaky(self, *args, **kwargs):
            if self == target:
                raise PermissionError(32, '文件被别的进程占着')
            return real_unlink(self, *args, **kwargs)

        with mock.patch.object(Path, 'unlink', flaky):
            result = ops.delete_agent(self.store, 'A')
        self.assertEqual(result['leftovers'], [str(target)])
        self.assertTrue(target.exists())                        # 删不掉的那份留在盘上
        # 其余照删
        self.assertEqual(list(self.store.edges_dir.glob('*.json')), [])
        self.assertFalse((self.store.caps_dir / 'A.json').exists())
        self.assertFalse((self.store.inbox_root / 'A').exists())
        self.assertFalse((self.store.outbox_root / 'A').exists())
        self.assertFalse(self.store.pending_requests())

    def test_record_without_session_id_finishes_without_spool(self):
        self.store.register('A', 'sid-A')
        rec = self.store.agent('A')
        del rec['session_id']
        write_json(self.store.agents_dir / 'A.json', rec)
        result = ops.delete_agent(self.store, 'A')
        self.assertEqual(result['name'], 'A')
        self.assertIsNone(result['session_id'])
        self.assertFalse((self.store.agents_dir / 'A.json').exists())   # 删除照常完成
        self.assertEqual(list(self.store.spool_root.iterdir()), [])     # 没写注销通知
        self.assertFalse(self.store.pending_requests())

    def test_archive_mode_also_purges_remote_outbox_and_wakestate(self):
        # T8-M4：agent 在对面机器上时归档也排待删——outbox 与 wakestate 对面不留，
        # archive/ 留着（归档里的内容对面上还要用，与本机删除的语义一致）
        self.store.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='zcode')
        result = ops.delete_agent(self.store, 'r1')
        self.assertEqual(result['name'], 'r1')
        self.assertFalse(self.store.pending_requests())
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_purge'],
                         ['outbox/r1/', 'wakestate/r1/'])


class TestClearHarnessDoorkeeper(_NamesFileTest):
    """clear_harness_doorkeeper 的返回值（R34）：True＝调用之后登记文件不在（这次删掉的、
    或本来就不在）；False 只表示「文件还在、这次没删掉」。"""

    def test_missing_file_is_true(self):
        self.assertTrue(self.store.clear_harness_doorkeeper('zcode'))

    def test_occupied_forever_is_false_and_file_stays(self):
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        target = self.store.doorkeepers_dir / 'zcode.json'
        real_unlink = Path.unlink

        def always_busy(self_path, *args, **kwargs):
            if self_path == target:
                raise PermissionError(32, '文件被别的进程占着')
            return real_unlink(self_path, *args, **kwargs)

        with mock.patch.object(Path, 'unlink', always_busy):
            self.assertFalse(self.store.clear_harness_doorkeeper('zcode'))
        self.assertTrue(target.exists())     # 登记还在：调用方必须不销账

    def test_occupied_briefly_then_released_is_true(self):
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        target = self.store.doorkeepers_dir / 'zcode.json'
        real_unlink = Path.unlink
        state = {'bumps': 0}

        def flaky(self_path, *args, **kwargs):
            if self_path == target and state['bumps'] < 3:
                state['bumps'] += 1
                raise PermissionError(32, '文件被别的进程占着')
            return real_unlink(self_path, *args, **kwargs)

        with mock.patch.object(Path, 'unlink', flaky):
            self.assertTrue(self.store.clear_harness_doorkeeper('zcode'))
        self.assertFalse(target.exists())
