"""ops.py 测试：部门的推导、部门名的读写与校验、router 的启动与停止；
第三期（可视化界面）的写请求（建 agent/建部门）、建群与删 agent。"""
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
from link.ported import read_json, valid_key, write_json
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


class TestSetBridge(_NamesFileTest):

    def _conf(self):
        return read_json(self.store.root / 'bridge.json')

    def test_on_adds_default_port_and_keeps_existing_keys(self):
        self.assertEqual(ops.set_bridge(self.store, True), {'outcome': 'saved'})
        self.assertEqual(self._conf(), {'workbuddy': True, 'port': 8765})
        write_json(self.store.root / 'bridge.json', {'workbuddy': False, 'port': 9000, 'extra': 1})
        ops.set_bridge(self.store, True)
        self.assertEqual(self._conf(), {'workbuddy': True, 'port': 9000, 'extra': 1})   # 已有的端口、别的键都不动

    def test_off_keeps_port(self):
        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': 9000})
        self.assertEqual(ops.set_bridge(self.store, False), {'outcome': 'saved'})
        self.assertEqual(self._conf(), {'workbuddy': False, 'port': 9000})

    def test_router_down_writes_config_and_does_not_restart(self):
        with mock.patch.object(self.store, 'router_alive', return_value=False), \
                mock.patch('link.ops.stop_router') as stop, mock.patch('link.ops.start_router') as start:
            self.assertEqual(ops.set_bridge(self.store, True), {'outcome': 'saved'})
        stop.assert_not_called()
        start.assert_not_called()
        self.assertEqual(self._conf()['workbuddy'], True)

    def test_router_up_stops_then_starts_with_config_already_written(self):
        seen = {}

        def fake_start(store):
            seen['conf'] = self._conf()        # 拉起那一刻盘上的配置
            return 'started'
        with mock.patch.object(self.store, 'router_alive', return_value=True), \
                mock.patch('link.ops.stop_router', return_value='stopped') as stop, \
                mock.patch('link.ops.start_router', side_effect=fake_start) as start:
            self.assertEqual(ops.set_bridge(self.store, False), {'outcome': 'restarted'})
        stop.assert_called_once_with(self.store)
        start.assert_called_once_with(self.store)
        self.assertEqual(seen['conf']['workbuddy'], False)   # 先写配置再拉起：新 router 读到的是新开关

    def test_outcomes_without_a_full_restart(self):
        cases = (('still_running', None, 'still_running'),
                 ('not_running', None, 'saved'),
                 ('stopped', 'no_heartbeat', 'no_heartbeat'),
                 ('stopped', 'already_running', 'restarted'))
        for stopped, started, expected in cases:
            with self.subTest(stopped=stopped, started=started), \
                    mock.patch.object(self.store, 'router_alive', return_value=True), \
                    mock.patch('link.ops.stop_router', return_value=stopped), \
                    mock.patch('link.ops.start_router', return_value=started) as start:
                self.assertEqual(ops.set_bridge(self.store, True), {'outcome': expected})
            if started is None:
                start.assert_not_called()      # 停不下来、或恰好退了：都不重新拉起

    def test_failures_name_the_step(self):
        with mock.patch('link.ops.write_json', side_effect=OSError('写不了')), \
                mock.patch.object(self.store, 'router_alive') as alive:
            with self.assertRaises(ops.BridgeControlFailed) as raised:
                ops.set_bridge(self.store, False)
        self.assertEqual(raised.exception.outcome, 'write_failed')
        alive.assert_not_called()              # 配置都没写出去：不去动 router
        with mock.patch.object(self.store, 'router_alive', return_value=True), \
                mock.patch('link.ops.stop_router', side_effect=OSError('写不了标记')):
            with self.assertRaises(ops.BridgeControlFailed) as raised:
                ops.set_bridge(self.store, True)
        self.assertEqual(raised.exception.outcome, 'stop_failed')
        self.assertEqual(self._conf(), {'workbuddy': True, 'port': 8765})   # 配置已经写了
        with mock.patch.object(self.store, 'router_alive', return_value=True), \
                mock.patch('link.ops.stop_router', return_value='stopped'), \
                mock.patch('link.ops.start_router', side_effect=OSError('起不来')):
            with self.assertRaises(ops.BridgeControlFailed) as raised:
                ops.set_bridge(self.store, False)
        self.assertEqual(raised.exception.outcome, 'spawn_failed')
        self.assertEqual(self._conf()['workbuddy'], False)   # 停下来了、没拉起来：配置也已写


# ---- ui3：界面的写请求、建群与删除 ----

UUID1 = '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2'   # 项目注册表测试项的 projectId（与 test_store.py 同一值）


class TestRequestAgent(_NamesFileTest):
    """request_agent：表单校验全过才写 pending，返回写下的完整记录（编号只在返回值里）。"""

    def setUp(self):
        super().setUp()
        self.store.set_harness_doorkeeper('wb', 'sid-wb')

    def test_happy_path_writes_pending_request(self):
        rec = ops.request_agent(self.store, 'wb', 'zhang3', '表单里的说明', 'manual',
                                 [{'name': '查合同', 'desc': '能查合同台账', '多余的': 1}])
        pending = self.store.pending_requests()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0], rec)                       # 返回的就是落盘的那条
        self.assertEqual(rec['kind'], 'agent')
        self.assertEqual(rec['harness'], 'wb')
        self.assertEqual(rec['name'], 'zhang3')
        self.assertEqual(rec['desc'], '表单里的说明')
        self.assertEqual(rec['caps_mode'], 'manual')
        self.assertEqual(rec['caps'], [{'name': '查合同', 'desc': '能查合同台账'}])  # 只留 name/desc
        self.assertTrue(valid_key(rec['id']))
        self.assertIsInstance(rec['ts'], float)

    def test_harness_without_doorkeeper_is_invalid(self):
        with self.assertRaises(ops.Invalid) as cm:
            ops.request_agent(self.store, 'nope', 'zhang3', '说明', 'auto', None)
        self.assertEqual(str(cm.exception), '该部门没有值守，先建立部门')
        for harness in (None, 5, ''):
            with self.subTest(harness=harness), self.assertRaises(ops.Invalid):
                ops.request_agent(self.store, harness, 'zhang3', '说明', 'auto', None)
        self.assertEqual(self.store.pending_requests(), [])     # 一条都没写

    def test_bad_names_are_invalid(self):
        self.store.register('taken', 'sid-taken')
        for name in ('taken', 'link', 'a__b', '不合法', 'x' * 81, '', 5, None):
            with self.subTest(name=name), self.assertRaises(ops.Invalid):
                ops.request_agent(self.store, 'wb', name, '说明', 'auto', None)
        self.assertEqual(self.store.pending_requests(), [])

    def test_inflight_agent_request_blocks_same_name(self):
        self.store.write_request({'kind': 'agent', 'harness': 'wb', 'name': 'zhang3'})
        with self.assertRaises(ops.Invalid):
            ops.request_agent(self.store, 'wb', 'zhang3', '说明', 'auto', None)   # pending 里挂着
        self.store.claim_requests('wb')
        with self.assertRaises(ops.Invalid):
            ops.request_agent(self.store, 'wb', 'zhang3', '说明', 'auto', None)   # claimed 里同样算
        ops.request_agent(self.store, 'wb', 'li4', '说明', 'auto', None)          # 别的名字不受牵连
        self.assertEqual(len(self.store.pending_requests()), 1)

    def test_bad_desc_is_invalid(self):
        for desc in ('字' * 501, 5, None, ['x']):
            with self.subTest(desc=desc), self.assertRaises(ops.Invalid):
                ops.request_agent(self.store, 'wb', 'zhang3', desc, 'auto', None)
        self.assertEqual(self.store.pending_requests(), [])
        rec = ops.request_agent(self.store, 'wb', 'zhang3', '字' * 500, 'auto', None)
        self.assertEqual(rec['desc'], '字' * 500)               # 500 字正好可以

    def test_bad_caps_mode_is_invalid(self):
        for mode in ('Manual', 'both', '', 5, None):
            with self.subTest(mode=mode), self.assertRaises(ops.Invalid):
                ops.request_agent(self.store, 'wb', 'zhang3', '说明', mode, None)
        self.assertEqual(self.store.pending_requests(), [])

    def test_request_agent_rejects_bad_caps(self):
        bad = ([{'name': '查合同', 'desc': 'x' * 201}],        # 说明超过 200 字
               [{'name': '查合同', 'desc': '第一行\n第二行'}],  # 说明换行
               [{'name': '', 'desc': '说明'}],                 # 名字为空
               [{'name': '查合同'}],                           # 缺说明
               ['查合同=说明'],                                 # 条目不是 {name, desc}
               [{'name': 'c%d' % i, 'desc': '说明'} for i in range(21)],  # 超过 20 条
               None, 5, '查合同')                              # 根本不是列表
        for caps in bad:
            with self.subTest(caps=caps), self.assertRaises(ops.Invalid):
                ops.request_agent(self.store, 'wb', 'zhang3', '说明', 'manual', caps)
        self.assertEqual(self.store.pending_requests(), [])     # 整条拒绝：pending 为空
        rec = ops.request_agent(self.store, 'wb', 'zhang3', '说明', 'manual',
                                [{'name': 'c%d' % i, 'desc': '说明%d' % i} for i in range(20)])
        self.assertEqual(len(rec['caps']), 20)                  # 20 条正好可以

    def test_auto_mode_ignores_caps(self):
        # auto 档：能力由新会话自己声明——放着过不了校验的东西也不拒、也不落盘
        rec = ops.request_agent(self.store, 'wb', 'zhang3', '说明', 'auto',
                                [{'name': '不', 'desc': '管', 'junk': 1}])
        self.assertEqual(rec['caps_mode'], 'auto')
        self.assertNotIn('caps', rec)
        self.assertIsNone(self.store.pending_requests()[0].get('caps'))

    def test_request_agent_with_project(self):
        # 第四期：project 填的是注册表里的标题 → 随请求落字段
        self.store.projects_add('link_anything=%s=local' % UUID1)
        self.store.projects_commit()
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        rec = ops.request_agent(self.store, 'zcode', 'a1', 'd', 'manual', [], project='link_anything')
        self.assertEqual(rec['project'], 'link_anything')

    def test_request_agent_rejects_unknown_project(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        with self.assertRaises(ops.Invalid):
            ops.request_agent(self.store, 'zcode', 'a1', 'd', 'manual', [], project='不存在')
        self.assertEqual(self.store.pending_requests(), [])   # 一条都不写

    def test_request_agent_rejects_non_string_project(self):
        # 手工构造的请求体里 project 可能是数字、列表：同样按不在清单里整条拒绝
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        for project in (5, ['link_anything'], True):
            with self.subTest(project=project):
                with self.assertRaises(ops.Invalid):
                    ops.request_agent(self.store, 'zcode', 'a1', 'd', 'manual', [], project=project)
        self.assertEqual(self.store.pending_requests(), [])

    def test_request_agent_without_project_omits_field(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        for i, empty in enumerate((None, '')):
            # 每轮换名字：同名请求在途会被拦（那是 ② 的既有规矩，不是这里要验的）
            rec = ops.request_agent(self.store, 'zcode', 'a%d' % (i + 1), 'd', 'manual', [],
                                    project=empty)
            self.assertNotIn('project', rec)


class TestRequestHarness(_NamesFileTest):
    """request_harness：部门名校验＋不与现有部门重名，令牌随请求下发。"""

    def test_happy_path(self):
        rec = ops.request_harness(self.store, 'wb')
        pending = self.store.pending_requests()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0], rec)
        self.assertEqual(rec['kind'], 'harness')
        self.assertEqual(rec['harness'], 'wb')
        self.assertGreaterEqual(len(rec['token']), 24)          # token_urlsafe(24) 有 32 个字符
        self.assertEqual(pending[0]['token'], rec['token'])
        self.assertTrue(all(c.isalnum() or c in '_-' for c in rec['token']))

    def test_bad_names_are_invalid(self):
        for bad in ('link', 'a__b', 'a b', '部门', '', 5, None, 'x' * 65):
            with self.subTest(bad=bad), self.assertRaises(ops.Invalid):
                ops.request_harness(self.store, bad)
        self.assertEqual(self.store.pending_requests(), [])
        ops.request_harness(self.store, 'x' * 64)               # 64 字正好可以
        self.assertEqual(len(self.store.pending_requests()), 1)

    def test_duplicate_with_existing_department_is_invalid(self):
        self.store.set_harness_doorkeeper('wb', 'sid-wb')       # 登记过值守的部门
        self.store.register('A', 'sid-A', 'local', '', 'dev')   # agents 记录里的部门
        self.store.register('B', 'sid-B', 'local', '')          # 没写 harness：推导成 zcode
        for h in ('wb', 'dev', 'zcode'):
            with self.subTest(h=h), self.assertRaises(ops.Invalid):
                ops.request_harness(self.store, h)
        self.assertEqual(self.store.pending_requests(), [])

    def test_duplicate_with_inflight_harness_request_is_invalid(self):
        self.store.write_request({'kind': 'harness', 'harness': 'wb', 'token': 't1'})
        with self.assertRaises(ops.Invalid):
            ops.request_harness(self.store, 'wb')               # pending 里挂着
        self.store.claim_requests('any')                        # kind=harness 哪个部门都认领
        with self.assertRaises(ops.Invalid):
            ops.request_harness(self.store, 'wb')               # claimed 里挂着同样算
        ops.request_harness(self.store, 'dev')                  # 别的部门不受牵连
        self.assertEqual(len(self.store.pending_requests()), 1)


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


class TestDeleteAgent(_NamesFileTest):
    """delete_agent：spec §5.3 的删除面（含对照文件只删 A 的）、注销通知与归档请求。"""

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
        # 注销通知：spool 里一条，from=='link'，正文逐字
        farewell_files = list((self.store.spool_root / 'sid-A').glob('*.json'))
        self.assertEqual(len(farewell_files), 1)
        farewell = read_json(farewell_files[0])
        self.assertEqual(farewell['from'], 'link')
        self.assertEqual(farewell['kind'], 'notice')
        self.assertEqual(farewell['body'], '你已注销：agent A 已被操作者删除，你不再是 link 的 agent')
        # 归档请求：pending 一条 kind=archive，带 A 的会话 ID 与部门（没写 harness 按 zcode）
        pending = self.store.pending_requests()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['kind'], 'archive')
        self.assertEqual(pending[0]['name'], 'A')
        self.assertEqual(pending[0]['session_id'], 'sid-A')
        self.assertEqual(pending[0]['harness'], 'zcode')

    def test_archive_request_harness_derives_from_record(self):
        self._full_face(harness='dev')
        ops.delete_agent(self.store, 'A')
        self.assertEqual(self.store.pending_requests()[0]['harness'], 'dev')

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
        # 注销通知与归档请求照样写
        self.assertEqual(len(list((self.store.spool_root / 'sid-A').glob('*.json'))), 1)
        self.assertEqual(self.store.pending_requests()[0]['kind'], 'archive')

    def test_record_without_session_id_finishes_without_spool(self):
        # 手工改坏的记录缺 session_id：注销通知本来就无处投（跳过 spool 那一步，不抛），归档
        # 请求照写、删除照常完成——身份已删，不能因为一个缺字段让整面删除卡在半路
        self.store.register('A', 'sid-A')
        rec = self.store.agent('A')
        del rec['session_id']
        write_json(self.store.agents_dir / 'A.json', rec)
        result = ops.delete_agent(self.store, 'A')
        self.assertEqual(result['name'], 'A')
        self.assertIsNone(result['session_id'])
        self.assertFalse((self.store.agents_dir / 'A.json').exists())   # 删除照常完成
        self.assertEqual(list(self.store.spool_root.iterdir()), [])     # 没写注销通知
        pending = self.store.pending_requests()                         # 归档请求在
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['kind'], 'archive')
        self.assertEqual(pending[0]['name'], 'A')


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
