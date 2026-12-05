"""对面身份：数据根里有 machine.json 的那份 Store 知道自己是对面——machine_token／is_remote、
心跳写 hb/（不动 agent 记录）、router_alive 放宽到 45 秒、项目注册表按机器各读各的。
没有 machine.json 的（中心）走老路，由 test_store.py 等现有测试钉住，这里不重复。"""
import json
import tempfile
import unittest
from pathlib import Path

from link.ported import now, write_json
from link.store import Store

MACHINE = {'machine': 'OFFICE-PC', 'installed_at': 1.0}


class _Base(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def remote(self):
        write_json(self.store.root / 'machine.json', MACHINE)


class TestMachineToken(_Base):

    def test_center_without_file(self):
        self.assertIsNone(self.store.machine_token())
        self.assertFalse(self.store.is_remote())

    def test_file_makes_it_remote(self):
        self.remote()
        self.assertEqual(self.store.machine_token(), 'OFFICE-PC')
        self.assertTrue(self.store.is_remote())

    def test_corrupt_file_fails_closed(self):
        (self.store.root / 'machine.json').write_text('{not json', encoding='utf-8')
        self.assertIsNone(self.store.machine_token())


class TestHeartbeat(_Base):

    def test_center_writes_record_only(self):
        self.store.register('bob', 'sid-bob')
        self.store.heartbeat('bob')
        self.store.touch_poll('bob')
        self.assertFalse(self.store.hb_dir.exists())
        self.assertGreater(self.store.agent('bob')['last_seen'], 0)
        self.assertEqual(self.store.last_poll('bob'), self.store.agent('bob')['last_poll'])

    def test_remote_writes_hb_only(self):
        self.remote()
        self.store.register('bob', 'sid-bob')
        self.store.heartbeat('bob')
        self.store.touch_poll('bob')
        self.assertNotIn('last_seen', self.store.agent('bob'))
        hb = json.loads((self.store.hb_dir / 'bob.json').read_text(encoding='utf-8'))
        self.assertEqual(sorted(hb), ['last_poll', 'last_seen'])
        self.assertEqual(self.store.last_poll('bob'), hb['last_poll'])

    def test_last_poll_defaults_to_zero(self):
        # 两边都没有活跃数据就给 0.0：中心没注册过的名字、注册了没收过信；对面没有 hb 文件
        self.assertEqual(self.store.last_poll('ghost'), 0.0)
        self.store.register('bob', 'sid-bob')
        self.assertEqual(self.store.last_poll('bob'), 0.0)
        self.remote()
        self.assertEqual(self.store.last_poll('ghost'), 0.0)

    def test_router_alive_threshold_5_center_45_remote(self):
        write_json(self.store.root / 'router.heartbeat', {'pid': 1, 'ts': now() - 40})
        self.assertFalse(self.store.router_alive())
        self.assertTrue(self.store.router_alive(stale=60.0))
        self.remote()
        self.assertTrue(self.store.router_alive())
        self.assertFalse(self.store.router_alive(stale=30.0))


class TestProjectsPerMachine(_Base):

    def test_each_machine_reads_its_own_registry(self):
        write_json(self.store.projects_path, {'projects': [
            {'title': '本机项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2',
             'source_server_id': 'local'}]})
        write_json(self.store.machines_dir / 'OFFICE-PC' / 'projects.json', {'projects': [
            {'title': '对面项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f3',
             'source_server_id': 'local'}]})
        self.assertEqual([p['title'] for p in self.store.projects()], ['本机项目'])
        self.assertEqual([p['title'] for p in self.store.projects('OFFICE-PC')], ['对面项目'])
        self.assertIsNone(self.store.project_by_title('对面项目'))
        self.assertEqual(self.store.project_by_title('对面项目', 'OFFICE-PC')['title'], '对面项目')

    def test_own_machine_name_reads_root_registry(self):
        # R10：对面上按自己的机器名查项目（ops 建 agent 的项目校验、wake 的项目行都走
        # 这条路）——读到的是根目录那份正本，不是 machines/<自己>/projects.json（对面不会
        # 给自己建机器子目录）；缺省取本机身份，同样读根目录那份
        write_json(self.store.projects_path, {'projects': [
            {'title': '对面项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f3',
             'source_server_id': 'local'}]})
        self.remote()
        self.assertEqual([p['title'] for p in self.store.projects()], ['对面项目'])
        self.assertEqual([p['title'] for p in self.store.projects('OFFICE-PC')], ['对面项目'])
        self.assertEqual(self.store.project_by_title('对面项目', 'OFFICE-PC')['title'], '对面项目')
