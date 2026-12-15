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

from link import machines, ops
from link.ported import now, read_json, replace_retry, valid_key, write_json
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
    except PermissionError:
        return True
    try:
        with open('/proc/%d/stat' % pid, 'rb') as f:
            stat = f.read().decode('ascii', 'replace')
        state = stat.rsplit(')', 1)[1].split()[0]
        return state != 'Z'
    except (OSError, IndexError):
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
    """request_harness：machine（local／new／已有机器）与 harness 的校验，令牌随请求下发。"""

    def test_request_harness_rules(self):
        bad = ops.Invalid
        with self.assertRaisesRegex(bad, '请选择机器'):
            ops.request_harness(self.store, 5, 'zcode')       # machine 不是字符串：第一道就拦下
        with self.assertRaisesRegex(bad, '暂不支持这种 harness'):
            ops.request_harness(self.store, 'local', 'chatgpt')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        with self.assertRaisesRegex(bad, '本机已有 zcode，要先删除才能新建'):
            ops.request_harness(self.store, 'local', 'zcode')
        with self.assertRaisesRegex(bad, '请填 ssh 目标'):
            ops.request_harness(self.store, 'new', 'zcode')
        first = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc')
        self.assertEqual((first['machine'], first['step'], first['host']), (None, 'key', 'kang@office-pc'))
        with self.assertRaisesRegex(bad, '已有一台新电脑在连接'):
            ops.request_harness(self.store, 'new', 'zcode', host='kang@b')
        with self.assertRaisesRegex(bad, '没有这台机器的记录'):
            ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-2')
        with self.assertRaisesRegex(bad, '那台电脑上已经有 zcode 了'):
            ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        self.assertEqual(len(self.store.pending_requests()), 1)   # 校验不过的什么都没写：只有 new 那条

    def test_request_harness_source_records_machine_name(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        self.assertEqual((rec['machine'], rec['machine_kind'], rec['host'], rec['step']),
                         ('171docker', 'source', 'triton-docker', 'key'))
        self.assertEqual(self.store.pending_requests()[0]['machine'], '171docker')

    def test_request_harness_source_rejects_bad_input(self):
        with self.assertRaises(ops.Invalid):
            ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                machine_kind='carrier-pigeon')
        for bad_name in ('', 'local', 'link', 'new', 'a__b', 'a b'):
            with self.assertRaises(ops.Invalid, msg=bad_name):
                ops.request_harness(self.store, bad_name, 'zcode', host='triton-docker',
                                    machine_kind='source')
        with self.assertRaises(ops.Invalid):
            ops.request_harness(self.store, '171docker', 'zcode', machine_kind='source')  # 没 host
        with self.assertRaises(ops.Invalid):
            ops.request_harness(self.store, '171docker', 'zcode', host='-oProxyCommand=x',
                                machine_kind='source')
        machines.new_machine_record(self.store, 'EXISTING', 'kang@x')
        with self.assertRaises(ops.Invalid):   # 已有同名机器记录：source 不重装
            ops.request_harness(self.store, 'EXISTING', 'zcode', host='kang@x',
                                machine_kind='source')
        self.assertEqual(self.store.pending_requests(), [])

    def test_ssh_target_whitelist(self):
        # F1：host 随后裸放进 ssh 的 argv 末位（以 - 开头会被 ssh 当选项）、还进过部署公钥
        # 弹窗的 cmd 命令行（& | ^ % 会把命令行撕开）——写请求处先过白名单。真机在用的
        # 域账户写法（含反斜杠）、~/.ssh/config 的别名、IPv6 字面量都要放行
        for host in ('kang@office-pc', 'example\\user@10.0.0.8', 'office-pc',
                     'my_alias.local', '[::1]'):
            with self.subTest(host=host):
                rec = ops.request_harness(self.store, 'new', 'zcode', host=host)
                self.store.cancel_request(rec['id'])     # 新电脑同一时刻只许一个在途
        for host in ('-oProxyCommand=calc.exe', 'a&b@host', 'a|b', 'a;b', 'kang host\n-x',
                     5, ['kang@h']):
            with self.subTest(host=host), self.assertRaisesRegex(
                    ops.Invalid, 'ssh 目标只能写 用户@主机、主机名或 ~/.ssh/config 里的别名'):
                ops.request_harness(self.store, 'new', 'zcode', host=host)
        for host in ('', None):   # 空与非字符串是「没填」：更早的那道先拦
            with self.subTest(host=host), self.assertRaisesRegex(ops.Invalid, '请填 ssh 目标'):
                ops.request_harness(self.store, 'new', 'zcode', host=host)
        self.assertEqual(self.store.pending_requests(), [])   # 拒绝的一条都没写

    def test_port_and_key_whitelist(self):
        # 端口要是 1–65535 的整数（bool 不算、字符串不算）；密钥名不以 - 开头、不含空白
        # 与引号（它要进 ssh 的 -i）
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@h', port=2222)
        self.assertEqual(rec['port'], 2222)
        self.store.cancel_request(rec['id'])
        for port in ('22', True, 0, 65536, 22.5, [22]):
            with self.subTest(port=port), self.assertRaisesRegex(
                    ops.Invalid, '端口要是 1 到 65535 的整数'):
                ops.request_harness(self.store, 'new', 'zcode', host='kang@h', port=port)
        for key in ('-x', 'a b', "o'brien", 'a"b', 'a%b', 'a&b', 'a|b', 'a^b', 'a;b', 5):
            with self.subTest(key=key), self.assertRaisesRegex(ops.Invalid, '密钥的名字不对'):
                ops.request_harness(self.store, 'new', 'zcode', host='kang@h', key=key)
        self.assertEqual(self.store.pending_requests(), [])

    def test_known_machine_record_values_are_validated_too(self):
        # 已知机器那支：host／port／key 缺了取机器记录，记录里的值同样要过校验——
        # 手改坏的记录不得把怪值写进请求、走到 ssh
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        for field, value, reason in (('host', '-evil', 'ssh 目标只能写'),
                                     ('host', 5, 'ssh 目标只能写'),
                                     ('port', '22', '端口要是 1 到 65535 的整数'),
                                     ('key', '-x', '密钥的名字不对')):
            with self.subTest(field=field):
                machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')   # 每轮换新记录
                rec = self.store.root / 'machines' / 'OFFICE-PC.json'
                poisoned = machines.get_machine(self.store, 'OFFICE-PC')
                poisoned[field] = value
                write_json(rec, poisoned)
                with self.assertRaisesRegex(ops.Invalid, reason):
                    ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        self.assertEqual(self.store.pending_requests(), [])   # 一条都没写

    def test_new_in_flight_takes_no_machine(self):
        # 新电脑的请求机器名还没探到（machine=None）：它不占本机、也不占任何已知机器——
        # 在途期间本机与已有机器都照常发起新建（两个部门 ID 本就不冲突）
        first = ops.request_harness(self.store, 'new', 'zcode', host='kang@x')
        self.assertIsNone(first['machine'])
        ops.request_harness(self.store, 'local', 'zcode')
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        self.assertEqual(len(self.store.pending_requests()), 3)

    def test_new_token_starts_with_a_letter_or_digit(self):
        # R43：登记令牌 32 个字符、字母表同 token_urlsafe，首字符保证是字母或数字——
        # 贴话模板里是空格写法 `--token <值>`，值以 `-` 开头会被命令行参数解析当成选项
        # （首字符是 - 的概率 1/64：真实机器上照贴话跑的 doorkeeper-join／leave 会失败）
        for _ in range(500):
            token = ops.new_token()
            self.assertRegex(token, r'\A[A-Za-z0-9][A-Za-z0-9_-]{31}\Z')
            self.assertFalse(token.startswith(('-', '_')), token)
        rec = ops.request_harness(self.store, 'local', 'zcode')
        self.assertRegex(rec['token'], r'\A[A-Za-z0-9][A-Za-z0-9_-]{31}\Z')

    def test_delete_request_token_also_starts_with_a_letter_or_digit(self):
        # harness_delete 的注销令牌走同一个帮手：两处调用点都不能漏
        self.store.register('a1', 'sid-a1')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        self.assertRegex(rec['token'], r'\A[A-Za-z0-9][A-Za-z0-9_-]{31}\Z')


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


class TestCancelRequest(_NamesFileTest):
    """ops.cancel_request：删请求，并把这次创建已经建出来的会话交给值守归档。"""

    def _marker(self, sid, rid, ts=None):
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / (sid + '.json'), {'ts': now() if ts is None else ts, 'request': rid})

    def test_cancel_with_a_created_session_writes_the_archive_request(self):
        rec = self.store.write_request({'kind': 'agent', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                        'name': 'newkid', 'desc': '', 'caps_mode': 'manual', 'caps': []})
        self._marker('sess-new', rec['id'])
        out = ops.cancel_request(self.store, rec['id'])
        self.assertEqual(out, {'id': rec['id'], 'archived_session': 'sess-new'})
        self.assertIsNone(self.store.request_any(rec['id']))          # 原请求删了
        [areq] = self.store.pending_requests()                        # 归档请求刚写进 pending
        self.assertEqual((areq['kind'], areq['session_id'], areq['machine'], areq['harness']),
                         ('archive', 'sess-new', 'OFFICE-PC', 'zcode'))   # 部门跟原请求一致
        self.assertFalse((self.store.root / 'preagents' / 'sess-new.json').exists())   # 标记也收了

    def test_cancel_without_a_session_only_deletes_the_request(self):
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'newkid'})
        self.assertEqual(ops.cancel_request(self.store, rec['id']),
                         {'id': rec['id'], 'archived_session': None})
        self.assertEqual(self.store.pending_requests(), [])

    def test_cancel_a_stale_marker_only_deletes_the_request(self):
        # 过期的标记不据以动别人的会话（宁可不动作）
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'newkid'})
        self._marker('sess-old', rec['id'], ts=now() - 700)
        self.assertEqual(ops.cancel_request(self.store, rec['id'])['archived_session'], None)
        self.assertTrue((self.store.root / 'preagents' / 'sess-old.json').exists())

    def test_cancel_never_archives_a_registered_agent_session(self):
        # 会话已经有身份（注册过的 agent），哪怕它收到过带本编号的开场白标记（误投/重复投），
        # 取消也不许归档它——标记只说明它收过开场白，不说明它没身份（终审 C1）
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'newkid'})
        self._marker('sess-live', rec['id'])
        self.store.register('newkid', 'sess-live', 'local', 'd')
        out = ops.cancel_request(self.store, rec['id'])
        self.assertIsNone(out['archived_session'])
        self.assertIsNone(self.store.request_any(rec['id']))            # 请求照删
        self.assertNotIn('archive', [r['kind'] for r in self.store.pending_requests()])
        self.assertTrue((self.store.root / 'preagents' / 'sess-live.json').exists())   # 标记也不动

    def test_cancel_never_archives_a_doorkeeper_session(self):
        # 值守会话同样不许归档：它自己的开场白也会写下带编号的预登记标记，照标记归档会让值守
        # 在下一轮巡检里把自己归档（终审 C1）
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'newkid'})
        self._marker('sess-dk', rec['id'])
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        out = ops.cancel_request(self.store, rec['id'])
        self.assertIsNone(out['archived_session'])
        self.assertIsNone(self.store.request_any(rec['id']))
        self.assertEqual(self.store.pending_requests(), [])

    def test_cancel_writes_no_archive_when_the_request_cannot_be_deleted(self):
        # 顺序钉死：先删请求、后写归档。请求没删成（被占，cancel_request 返回 False）时，
        # 归档请求一个字都不写——否则会留下一条"假归档"（请求还活着，值守照样会建出 agent）
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'newkid'})
        self._marker('sess-new', rec['id'])
        with mock.patch.object(Store, 'cancel_request', return_value=False) as fake:
            self.assertIsNone(ops.cancel_request(self.store, rec['id']))
            fake.assert_called_once()
        self.assertNotIn('archive', [r['kind'] for r in self.store.pending_requests()])
        self.assertTrue((self.store.root / 'preagents' / 'sess-new.json').exists())    # 标记也留着

    def test_cancel_an_archive_request_just_deletes_it(self):
        # 别的 kind（归档请求、建 harness 的请求）行为与 store.cancel_request 逐字相同
        rec = self.store.write_request({'kind': 'archive', 'session_id': 'sess-x', 'harness': 'zcode'})
        self.assertEqual(ops.cancel_request(self.store, rec['id'])['archived_session'], None)
        self.assertEqual(self.store.pending_requests(), [])

    def test_cancel_a_missing_request_is_none(self):
        self.assertIsNone(ops.cancel_request(self.store, 'nope'))
        self.assertIsNone(ops.cancel_request(self.store, 5))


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

    def test_archive_mode_also_purges_remote_outbox_and_wakestate(self):
        # T8-M4：agent 在对面机器上时归档也排待删——outbox 与 wakestate 对面不留，
        # archive/ 留着（归档里的内容对面上还要用，与本机删除的语义一致）；归档请求照写
        self.store.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='zcode')
        result = ops.delete_agent(self.store, 'r1')
        self.assertEqual(result['name'], 'r1')
        self.assertEqual([r['kind'] for r in self.store.pending_requests()], ['archive'])
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_purge'],
                         ['outbox/r1/', 'wakestate/r1/'])


class TestHarnessDelete(_NamesFileTest):
    """ops.harness_delete／harness_delete_force：确认即删身份、写删 harness 请求、兜底删登记
    （test_flows 的 TestHarnessDelete 走流程与贴话侧，这里补 ops 直调的校验与边角）。"""

    def test_no_registration_is_not_found(self):
        for machine, harness in (('local', 'zcode'), ('OFFICE-PC', 'zcode')):
            with self.subTest(machine=machine):
                with self.assertRaises(ops.NotFound) as cm:
                    ops.harness_delete(self.store, machine, harness)
                self.assertEqual(str(cm.exception), '这个 harness 没有守护会话登记')
        self.assertEqual(self.store.pending_requests(), [])      # 一条请求都不写

    def test_delete_gates_the_target(self):
        # F1：machine／harness 未过字符集不进 dept_id（machine=5 会被归一成本机、
        # '../..' 类值能拼出数据根之外的路径）——先过目标校验再找登记
        self.store.register('a1', 'sid-a1')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        for machine, harness, reason in (('../..', 'zcode', '机器名不合法'),
                                         ('a__b', 'zcode', '机器名不合法'),
                                         (5, 'zcode', '机器名不合法'),
                                         ('NEW', 'zcode', 'new'),
                                         ('local', 'wb', '暂不支持这种 harness'),
                                         ('local', ['zcode'], '暂不支持这种 harness')):
            with self.subTest(machine=machine, harness=harness), \
                    self.assertRaisesRegex(ops.Invalid, reason):
                ops.harness_delete(self.store, machine, harness)
        self.assertEqual([r['name'] for r in self.store.list_agents()], ['a1'])   # 什么都没删
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')

    def test_force_returns_false_on_a_poisoned_request(self):
        # 兜底从请求记录取值：手改坏的记录（机器名越界、harness 不在枚举）按
        # 「不是删 harness 请求」处理——返回 False，登记与请求都不动
        self.store.register('a1', 'sid-a1')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        path = self.store.requests_dir / 'pending' / (rec['id'] + '.json')
        poisoned = read_json(path)
        poisoned['machine'] = '../..'
        write_json(path, poisoned)
        self.assertFalse(ops.harness_delete_force(self.store, rec['id']))
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')
        poisoned['harness'] = 'wb'
        poisoned['machine'] = 'local'
        write_json(path, poisoned)
        self.assertFalse(ops.harness_delete_force(self.store, rec['id']))
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')

    def test_sessions_sorted_valid_only_and_bad_doorkeeper_sid_none(self):
        self.store.register('b', 'sid-b')
        self.store.register('a', 'sid-a')
        rec = self.store.agent('a')
        rec['session_id'] = '坏 会话'                            # 不合法的会话 ID：不进 sessions
        write_json(self.store.agents_dir / 'a.json', rec)
        self.store.register('c', 'sid-c', machine='OFFICE-PC')   # 别的部门的成员不动
        self.store.set_harness_doorkeeper('zcode', 'not a key')  # 登记的会话 ID 不合法
        out = ops.harness_delete(self.store, 'local', 'zcode')
        self.assertEqual(out['sessions'], ['sid-b'])             # 排序、只留合法的
        self.assertIsNone(out['doorkeeper_sid'])
        self.assertEqual([r['name'] for r in self.store.list_agents()], ['c'])
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_purge'], [])

    def test_remote_dept_delete_purges_that_machine(self):
        self.store.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='zcode')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk')
        out = ops.harness_delete(self.store, 'OFFICE-PC', 'zcode')
        self.assertEqual((out['machine'], out['harness'], out['sessions'], out['doorkeeper_sid']),
                         ('OFFICE-PC', 'zcode', ['sid-r1'], 'sess-dk'))
        self.assertEqual(self.store.list_agents(), [])
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_purge'],
                         ['archive/r1/', 'outbox/r1/', 'wakestate/r1/'])
        self.assertEqual(self.store.doorkeeper_of('OFFICE-PC__zcode')['session_id'], 'sess-dk')

    def test_force_gates_on_kind(self):
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        agent = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A'})
        create = self.store.write_request({'kind': 'harness', 'machine': 'local', 'harness': 'zcode',
                                           'token': 'tok'})                              # kind=harness 不算
        for rid in (agent['id'], 'no-such-rid', create['id']):
            with self.subTest(rid=rid):
                self.assertFalse(ops.harness_delete_force(self.store, rid))
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')   # 没误删
        self.assertEqual(len(self.store.pending_requests()), 2)                        # 一条都没动

    def test_force_gates_on_clear_failure_and_missing_registration(self):
        # R34：登记没删掉（被并发读句柄占着）时不动任何东西——返回 False，请求留在原地
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        out = ops.harness_delete(self.store, 'local', 'zcode')
        with mock.patch.object(Store, 'clear_harness_doorkeeper', return_value=False):
            self.assertFalse(ops.harness_delete_force(self.store, out['id']))
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')
        self.assertIsNotNone(self.store.request_any(out['id']))
        # 登记文件本来就不在（贴话那步刚清掉登记、请求还没销的边角）也算「调用之后不在」：
        # clear 给 True，照旧销账——不然这个边角谁也收不了尾
        (self.store.doorkeepers_dir / 'zcode.json').unlink()
        self.assertTrue(ops.harness_delete_force(self.store, out['id']))
        self.assertIsNone(self.store.request_any(out['id']))

    def test_in_flight_delete_request_blocks_a_second_delete(self):
        # R35：删除在途（守护会话还没注销）再删一次不写第二条请求——不然注销之后会留下
        # 一条谁也不消费的幽灵请求
        self.store.register('a1', 'sid-a1')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        first = ops.harness_delete(self.store, 'local', 'zcode')
        for where in ('pending', 'claimed'):
            with self.subTest(where=where):
                if where == 'claimed':
                    replace_retry(self.store.requests_dir / 'pending' / (first['id'] + '.json'),
                                  self.store.requests_dir / 'claimed' / (first['id'] + '.json'))
                with self.assertRaises(ops.Invalid) as cm:
                    ops.harness_delete(self.store, 'local', 'zcode')
                self.assertEqual(str(cm.exception), '这个 harness 的删除已经在进行中')
        ids = ([r['id'] for r in self.store.pending_requests()]
               + [r['id'] for r in self.store.claimed_requests()])
        self.assertEqual(ids, [first['id']])                                          # 仍只有那一条
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')  # 登记不动

    def test_in_flight_delete_for_other_dept_does_not_block(self):
        # 别的机器／别的 harness 的在途删除不拦本部门的删除
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        self.store.register('a1', 'sid-a1')
        for machine, harness in (('OFFICE-PC', 'zcode'), ('local', 'wb')):
            with self.subTest(machine=machine, harness=harness):
                self.store.write_request({'kind': 'harness-delete', 'machine': machine,
                                          'harness': harness, 'token': 'tok', 'sessions': [],
                                          'doorkeeper_sid': 'x'})
                out = ops.harness_delete(self.store, 'local', 'zcode')
                self.assertEqual(out['machine'], 'local')
                self.assertTrue(self.store.cancel_request(out['id']))   # 收掉本部门的这条，别拦下一次
        deletes = sorted((r['machine'], r['harness']) for r in self.store.pending_requests()
                         if r['kind'] == 'harness-delete')
        self.assertEqual(deletes, [('OFFICE-PC', 'zcode'), ('local', 'wb')])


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


class TestRealRouter(unittest.TestCase):
    """真拉起一个 router（cli.py serve，数据根是临时目录）。停止要等心跳变旧，每条约 7 秒。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        # 真 router 从"读应用日志"那期起每轮会扫 ZCode 日志（applog.LOG_DIR）：这里必须把它指到一个
        # 空的临时目录，否则子进程会读**开发者自己**的 ~/.zcode/cli/log（既是隐私，也是测试的机器
        # 依赖源——今天那份 57 MB，首轮全量读要 1 秒上下）。applog 在 import 时读这个环境变量，
        # 而 router 是新起的子进程，来得及。顺手把继承来的同名变量滤掉，免得外部设过。
        self._logs = tempfile.TemporaryDirectory()
        self.addCleanup(self._logs.cleanup)
        env = {k: v for k, v in os.environ.items()
               if k not in ('ZCODE_SESSION_ID', 'LINK_ZCODE_LOG_DIR')}
        env['LINK_ZCODE_LOG_DIR'] = self._logs.name
        patcher = mock.patch.dict(os.environ, env, clear=True)   # 会话变量会让 serve 被操作者防线拒绝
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

    def _wait_heartbeat_after(self, ts, timeout=15.0):
        """等心跳的 ts 走到 `ts` 之后（带超时），返回它有没有前进。

        不用固定 sleep 赌窗口：路由器的轮长不单调（有日志扫描时一轮长得多），固定时长既会
        在快机器上浪费、又会在慢的时候假红。这里量的是这条用例自己声称的性质："它还在写心跳"。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._heartbeat()['ts'] > ts:
                return True
            time.sleep(0.05)
        return False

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
        self.assertTrue(self._wait_heartbeat_after(ts), 'router 心跳没有再前进')   # 还在写心跳
        self.assertTrue(_pid_alive(pid))
