"""ops.py 测试：部门的推导、部门名的读写与校验、router 的启动与停止。"""
import ctypes
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from link import ops
from link.ported import read_json, write_json
from link.store import STOP_FILE, Store


def _pid_alive(pid):
    """进程还在不在。Windows 上不能用 os.kill(pid, 0)——那是终止进程。"""
    if os.name == 'nt':
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k.OpenProcess(0x00100000, False, pid)          # SYNCHRONIZE
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) == 0x102    # WAIT_TIMEOUT：还没结束
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _kill(pid):
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True)
    else:
        os.kill(pid, signal.SIGKILL)
    for _ in range(50):
        if not _pid_alive(pid):
            return
        time.sleep(0.1)


class _Chdir:
    """with _Chdir(目录)：进去，出来时回到原来的目录。contextlib.chdir 是 3.11 才有的，项目要求 3.10 可用。"""

    def __init__(self, path):
        self._path = path

    def __enter__(self):
        self._back = os.getcwd()
        os.chdir(self._path)

    def __exit__(self, *_exc):
        os.chdir(self._back)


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


class TestRouterControl(_NamesFileTest):

    def setUp(self):
        super().setUp()
        patcher = mock.patch('link.ops.time.sleep')       # 等待循环不真睡
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_start_when_alive_does_not_spawn(self):
        with mock.patch.object(self.store, 'router_alive', return_value=True), \
                mock.patch('link.ops.spawn_router') as spawn:
            self.assertEqual(ops.start_router(self.store), 'already_running')
        spawn.assert_not_called()

    def test_start_spawns_once_and_waits_for_heartbeat(self):
        with mock.patch.object(self.store, 'router_alive', side_effect=[False, False, False, True]) as alive, \
                mock.patch('link.ops.spawn_router') as spawn:
            self.assertEqual(ops.start_router(self.store), 'started')
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(alive.call_count, 4)     # 等了两轮心跳
        self.assertEqual(ops.time.sleep.call_count, 2)

    def test_start_gives_up_without_heartbeat(self):
        with mock.patch.object(self.store, 'router_alive', return_value=False), \
                mock.patch('link.ops.spawn_router'):
            self.assertEqual(ops.start_router(self.store, wait=0.0), 'no_heartbeat')

    def test_spawn_failure_propagates(self):
        with mock.patch.object(self.store, 'router_alive', return_value=False), \
                mock.patch('link.ops.spawn_router', side_effect=OSError('起不来')), \
                self.assertRaises(OSError):
            ops.start_router(self.store)

    def test_stop_when_not_alive_writes_nothing(self):
        with mock.patch.object(self.store, 'router_alive', return_value=False):
            self.assertEqual(ops.stop_router(self.store), 'not_running')
        self.assertFalse(self.store.stop_requested())

    def test_stop_writes_flag_and_waits_for_stale_heartbeat(self):
        with mock.patch.object(self.store, 'router_alive', side_effect=[True, True, False]):
            self.assertEqual(ops.stop_router(self.store), 'stopped')
        self.assertTrue(self.store.stop_requested())
        self.assertEqual(ops.time.sleep.call_count, 1)

    def test_stop_reports_still_running(self):
        with mock.patch.object(self.store, 'router_alive', return_value=True):
            self.assertEqual(ops.stop_router(self.store, wait=0.0), 'still_running')
        self.assertTrue(self.store.stop_requested())            # 标记已经写了，留给 router 下一轮

    def test_spawn_command_env_and_stderr_log(self):
        here = Path(__file__).resolve().parent.parent
        with mock.patch('link.ops.subprocess.Popen') as popen:
            ops.spawn_router(self.store)
        args, kwargs = popen.call_args
        self.assertEqual(args[0], [sys.executable, str(here / 'link' / 'cli.py'), 'serve'])
        self.assertEqual(kwargs['cwd'], str(here))
        self.assertEqual(kwargs['env']['LINK_DATA'], str(self.store.root.resolve()))
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(kwargs['stdout'], subprocess.DEVNULL)
        self.assertEqual(Path(kwargs['stderr'].name), self.store.log_dir / 'router-stderr.log')
        self.assertTrue(kwargs['stderr'].closed)                 # 父进程这边传完就关
        if os.name == 'nt':
            self.assertEqual(kwargs['creationflags'],
                             subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            self.assertTrue(kwargs['start_new_session'])
        # 数据根是相对路径时，交给子进程的仍要是绝对路径
        with _Chdir(self._tmp.name):
            with mock.patch('link.ops.subprocess.Popen') as popen:
                ops.spawn_router(Store('rel-data'))
            self.assertEqual(popen.call_args.kwargs['env']['LINK_DATA'],
                             str(Path('rel-data').resolve()))
            self.assertTrue(os.path.isabs(popen.call_args.kwargs['env']['LINK_DATA']))


class TestRealRouter(unittest.TestCase):
    """真拉起一个 router（cli.py serve，数据根是临时目录）。停止要等心跳变旧，每条约 7 秒。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        # 子进程继承本进程的环境：会话变量会让 serve 被操作者防线拒绝
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._kill_leftover)

    def _heartbeat(self):
        for _ in range(50):                      # router 每秒重写一次这个文件：读不到就稍后再读
            rec = read_json(self.store.root / 'router.heartbeat')
            if rec:
                return rec
            time.sleep(0.02)
        self.fail('router 没有写出心跳')

    def _kill_leftover(self):
        # 断言失败时也不能把 router 留在机器上
        if self.store.router_alive() and self._heartbeat():
            _kill(self._heartbeat()['pid'])

    def test_start_wait_and_stop_a_real_router(self):
        (self.store.root / STOP_FILE).write_text('', encoding='utf-8')      # 残留的停止标记
        t0 = time.monotonic()
        self.assertEqual(ops.start_router(self.store), 'started')
        self.assertLess(time.monotonic() - t0, 3.0)                         # 验收 4：实测约 0.3 秒
        self.assertFalse((self.store.root / STOP_FILE).exists())            # 开局清掉了残留标记
        self.assertTrue((self.store.log_dir / 'router-stderr.log').exists())
        pid = self._heartbeat()['pid']
        self.assertTrue(_pid_alive(pid))
        self.assertEqual(ops.start_router(self.store), 'already_running')   # 在线时不再拉起
        self.assertEqual(self._heartbeat()['pid'], pid)
        time.sleep(1.2)                                                      # 残留标记没让它退出
        self.assertTrue(self.store.router_alive())
        t1 = time.monotonic()
        self.assertEqual(ops.stop_router(self.store), 'stopped')
        self.assertLess(time.monotonic() - t1, 8.0)                         # 验收 5：最坏约 6.3 秒
        self.assertFalse((self.store.root / STOP_FILE).exists())            # router 退出前删掉了标记
        self.assertFalse(_pid_alive(pid))
        self.assertEqual(ops.stop_router(self.store), 'not_running')

    def test_router_outlives_the_process_that_started_it(self):
        # 验收 10：把启动它的进程强杀掉（不是让它正常退出），router 仍在
        code = ('import sys, time; from link import ops; from link.store import Store; '
                'print(ops.start_router(Store(sys.argv[1])), flush=True); time.sleep(60)')
        starter = subprocess.Popen([sys.executable, '-c', code, str(self._tmp.name)],
                                   cwd=str(Path(__file__).resolve().parent.parent), stdout=subprocess.PIPE)
        self.addCleanup(starter.kill)
        try:
            self.assertEqual(starter.stdout.readline().decode().strip(), 'started')
            starter.kill()
            starter.wait(timeout=10)
        finally:
            starter.stdout.close()
        pid = self._heartbeat()['pid']
        ts = self._heartbeat()['ts']
        time.sleep(1.6)
        self.assertGreater(self._heartbeat()['ts'], ts)       # 还在写心跳
        self.assertTrue(_pid_alive(pid))
