"""machines.py 测试：机器名规范化、机器记录（phase/sync 两拨字段分治）与同步状态文件。"""
import tempfile
import unittest
from pathlib import Path

from link import machines
from link.store import Store


class TestSlug(unittest.TestCase):

    def test_rules(self):
        self.assertEqual(machines.machine_slug('OFFICE-PC'), 'OFFICE-PC')
        self.assertEqual(machines.machine_slug('office pc'), 'office-pc')
        self.assertEqual(machines.machine_slug('a__b'), 'a-b')
        self.assertEqual(machines.machine_slug('  x  '), 'x')
        self.assertEqual(machines.machine_slug('a' * 70), 'a' * 64)

    def test_rejections(self):
        store = Store(Path(tempfile.mkdtemp()))
        bad = '机器名不合法'
        self.assertEqual(machines.slug_problem('local', None, 'ZHUANZ', store), bad)
        self.assertEqual(machines.slug_problem('link', None, 'ZHUANZ', store), bad)
        # 保留字不分大小写（T4 评审钉子）
        self.assertEqual(machines.slug_problem('LOCAL', None, 'ZHUANZ', store), bad)
        self.assertEqual(machines.slug_problem('Link', None, 'ZHUANZ', store), bad)
        self.assertEqual(machines.slug_problem('A__B', None, 'ZHuanz', store), bad)
        self.assertEqual(machines.slug_problem('ZHUANZ', None, 'zhuanz', store),
                         '已有同名机器，请改那台电脑的计算机名')
        # F1：'new' 是表单下拉里「另一台电脑」的哨兵值，一台叫 NEW 的电脑会让表单误判——
        # 单独给一句清楚的拒绝原因
        self.assertEqual(machines.slug_problem('NEW', None, 'ZHUANZ', store),
                         '对面计算机名规范化后是 new，与界面的保留值冲突，请改那台电脑的计算机名')
        self.assertEqual(machines.slug_problem('new', None, 'ZHUANZ', store),
                         '对面计算机名规范化后是 new，与界面的保留值冲突，请改那台电脑的计算机名')


class TestMachineRecord(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def test_same_name_other_host_rejected_same_host_adopted(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        self.assertIsNone(machines.slug_problem('OFFICE-PC', 'kang@office-pc', 'ZHUANZ', self.store))
        self.assertEqual(machines.slug_problem('OFFICE-PC', 'kang@other', 'ZHUANZ', self.store),
                         '已有同名机器，请改那台电脑的计算机名')

    def test_machine_record_carries_kind(self):
        rec = machines.new_machine_record(self.store, '171docker', 'triton-docker')
        self.assertIn('kind', rec)
        self.assertIsNone(rec['kind'])
        rec = machines.update_machine(self.store, '171docker', kind='source')
        self.assertEqual(rec['kind'], 'source')
        with self.assertRaises(ValueError):
            machines.update_sync(self.store, '171docker', kind='x')   # 不归 router 写

    def test_fields_are_partitioned(self):
        rec = machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        self.assertEqual((rec['phase'], rec['hooks_installed'], rec['sync']),
                         ('awaiting_password', False, 'none'))
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True)
        machines.update_sync(self.store, 'OFFICE-PC', sync='online', last_sync=5.0)
        rec = machines.get_machine(self.store, 'OFFICE-PC')
        self.assertEqual((rec['phase'], rec['sync'], rec['last_sync']), ('ready', 'online', 5.0))
        with self.assertRaises(ValueError):
            machines.update_machine(self.store, 'OFFICE-PC', sync='offline')
        with self.assertRaises(ValueError):
            machines.update_sync(self.store, 'OFFICE-PC', phase='idle')

    def test_sync_state_defaults_and_purge_queue(self):
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC'),
                         {'listing': {}, 'pending_del': [], 'pending_purge': [],
                          'last_ok': None, 'failures': 0, 'offset': 0.0, 'best_rtt': None})
        machines.queue_purge(self.store, 'OFFICE-PC', ['archive/a/'])
        machines.queue_purge(self.store, 'OFFICE-PC', ['archive/a/', 'outbox/a/'])
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_purge'],
                         ['archive/a/', 'outbox/a/'])

    def test_sync_state_return_and_defaults_are_isolated(self):
        # T4 评审钉子：就地改返回值不串到下一次读，也不串到缺省常量
        state = machines.sync_state(self.store, 'OFFICE-PC')
        state['pending_del'].append('x')
        state['failures'] = 9
        again = machines.sync_state(self.store, 'OFFICE-PC')
        self.assertEqual((again['pending_del'], again['failures']), ([], 0))
        self.assertEqual(machines.SYNC_STATE_DEFAULTS['pending_del'], [])
        self.assertEqual(machines.SYNC_STATE_DEFAULTS['failures'], 0)

    def test_list_delete_and_sync_state_roundtrip(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.new_machine_record(self.store, 'HOME-PC', 'kang@home')
        self.assertEqual([r['machine'] for r in machines.list_machines(self.store)],
                         ['HOME-PC', 'OFFICE-PC'])
        machines.set_sync_state(self.store, 'OFFICE-PC', {'listing': {'hb/a.json': 'x'},
                                                          'last_ok': 1.0})
        state = machines.sync_state(self.store, 'OFFICE-PC')
        self.assertEqual((state['listing'], state['last_ok'], state['failures']),
                         ({'hb/a.json': 'x'}, 1.0, 0))
        self.assertTrue(machines.delete_machine(self.store, 'OFFICE-PC'))
        self.assertIsNone(machines.get_machine(self.store, 'OFFICE-PC'))
        self.assertFalse(machines.delete_machine(self.store, 'OFFICE-PC'))
        self.assertEqual([r['machine'] for r in machines.list_machines(self.store)],
                         ['HOME-PC'])

    def test_note_deleted_marks_every_listing_that_had_it(self):
        machines.set_sync_state(self.store, 'OFFICE-PC',
                                dict(machines.sync_state(self.store, 'OFFICE-PC'),
                                     listing={'queue/msgs/1.json': 'h'}))
        machines.note_deleted(self.store, 'queue/msgs/1.json')
        machines.note_deleted(self.store, 'queue/msgs/2.json')   # 没人清单里有：不动
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_del'],
                         ['queue/msgs/1.json'])
        machines.queue_del(self.store, 'OFFICE-PC', ['queue/msgs/1.json', 'queue/msgs/3.json'])
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_del'],
                         ['queue/msgs/1.json', 'queue/msgs/3.json'])

    def test_merge_sync_state_unions_pending_and_trims_delivered(self):
        # R29：落盘在锁内合并——传入 state 已知条目按本轮清单划掉（1.json 已送到），
        # 文件里别人新排的条目（3.json、outbox/a/）照收不冲掉；其余字段以传入为准
        machines.set_sync_state(self.store, 'OFFICE-PC',
                                {'listing': {'queue/msgs/2.json': 'h', 'queue/msgs/3.json': 'h'},
                                 'pending_del': ['queue/msgs/3.json'],
                                 'pending_purge': ['outbox/a/']})
        merged = machines.merge_sync_state(self.store, 'OFFICE-PC', {
            'listing': {'queue/msgs/2.json': 'h'},          # 本轮清单：1 已不在（送到），2 还在
            'pending_del': ['queue/msgs/1.json', 'queue/msgs/2.json'],
            'pending_purge': ['archive/a/'],
            'offset': 1.5, 'best_rtt': 0.2, 'last_ok': 9.0, 'failures': 0})
        self.assertEqual(merged['pending_del'], ['queue/msgs/2.json', 'queue/msgs/3.json'])
        self.assertEqual(merged['pending_purge'], ['outbox/a/'])
        self.assertEqual((merged['listing'], merged['offset'], merged['last_ok'], merged['failures']),
                         ({'queue/msgs/2.json': 'h'}, 1.5, 9.0, 0))
