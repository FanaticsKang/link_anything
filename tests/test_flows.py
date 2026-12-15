"""flows.py 测试：新建 harness 的流程线程（本机停在贴话；对面 连接→探明→部署→等同步→贴话）、
删除的监视线程与界面启动时的续做、贴出去的两段话，以及快照的 harness_flows 视图。远端操作
全部走 deps 假件、不跑真的 ssh；~/.ssh 也 patch 成临时目录，本机与测试机装没装过 link、
配没配过密钥都不影响结果。"""
import contextlib
import hashlib
import io
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from link import cli, flows, machines, ops, remote, wake
from link.store import Store
from tests.fakessh import Chain

PROBE = {'computer': 'OFFICE-PC', 'userprofile': 'C:/Users/kang', 'python': 'C:/py/python.exe',
         'pyver': '3.12.9', 'config': 'C:/Users/kang/.zcode/cli/config.json'}
POSIX_PROBE = {'os': 'Linux', 'user': 'root', 'home': '/root', 'python': '/usr/bin/python3',
               'pyver': '3.10.18', 'config': '/root/.zcode/cli/config.json',
               'server': '/root/.zcode/server', 'host': '6cc3b9a62a0b'}
# 假 ~/.ssh 里那把公钥的内容：pop_key_deploy 收到的就是这一行（F2 起 read_pubkey 有
# 形状校验：第二段得是 base64——替换掉早先带中文的假值）
FAKE_PUB = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFl1nk'


class _StopWatch(Exception):
    """测试里结束删除监视线程的哨兵：sleep 的 side_effect 第二轮抛它、跳出循环。"""


class _Flow(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        # 假 ~/.ssh：放一把现成的 id_ed25519（假私钥+真 .pub，私钥内容从不被真的
        # ssh-keygen 解）。只 patch ssh_dir 这一个函数——pubkey_choices／read_pubkey 走
        # 真实逻辑，只是路径落在临时目录里；私钥文件要有：run_create 现在在口令探测之前
        # 先查私钥在不在（半套密钥单独报错），没有它会拦住正常流程
        self.ssh = Path(self._tmp.name) / 'ssh'
        self.ssh.mkdir()
        (self.ssh / 'id_ed25519').write_text('-----BEGIN OPENSSH PRIVATE KEY-----假\n'
                                             '-----END OPENSSH PRIVATE KEY-----\n', encoding='utf-8')
        (self.ssh / 'id_ed25519.pub').write_text(FAKE_PUB + '\n', encoding='utf-8')
        patcher = mock.patch('link.remote.ssh_dir', return_value=self.ssh)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch('link.ops.this_machine', return_value='ZHUANZ')
        patcher.start()
        self.addCleanup(patcher.stop)

    def deps(self, **override):
        base = {'test_login': mock.Mock(return_value=True),
                'pop_key_deploy': mock.Mock(),
                'probe': mock.Mock(return_value=PROBE),
                'install_remote': mock.Mock(side_effect=self._installed),
                'posix_probe': mock.Mock(return_value=POSIX_PROBE),
                'install_remote_posix': mock.Mock(side_effect=self._installed_posix),
                'uninstall_remote': mock.Mock(return_value=True),
                'new_key': mock.Mock(return_value='link_ed25519'),
                'key_has_passphrase': mock.Mock(return_value=False),
                'sleep': mock.Mock(), 'now': time.time}
        base.update(override)
        return base

    @staticmethod
    def _installed(store, machine, info=None):
        machines.update_machine(store, machine, hooks_installed=True, phase='ready', deployed_at=1.0)
        machines.update_sync(store, machine, sync='online', last_sync=2.0)
        return machines.get_machine(store, machine)

    @staticmethod
    def _installed_posix(store, machine, info=None):
        machines.update_machine(store, machine, hooks_installed=True, phase='ready', deployed_at=1.0)
        machines.update_sync(store, machine, sync='online', last_sync=2.0)
        return machines.get_machine(store, machine)


class TestOpeningText(_Flow):

    def test_local_text_and_command(self):
        with mock.patch('link.remote.hook_paths', return_value=('C:/py/python.exe', 'C:/l/cli.py')):
            text = flows.opening_text(self.store, 'local', 'zcode', 'tok')
        self.assertTrue(text.startswith(
            '你是 link_anything ZHUANZ 机器上 zcode 部门的守护会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。'))
        self.assertIn('"C:/py/python.exe" "C:/l/cli.py" doorkeeper-join --machine local --harness zcode --token tok', text)
        self.assertTrue(cli._is_opening_prompt(text))

    def test_remote_text_uses_that_machine_paths(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', python='C:/py/python.exe', cli='C:/l/cli.py')
        text = flows.opening_text(self.store, 'OFFICE-PC', 'zcode', 'tok')
        self.assertTrue(text.startswith('你是 link_anything OFFICE-PC 机器上 zcode 部门的守护会话。你不是 agent'))
        self.assertIn('doorkeeper-join --machine OFFICE-PC --harness zcode --token tok', text)

    def test_hook_paths_require_the_remote_install_info(self):
        # 对面的机器记录还没探到安装信息（部署之前）：返回 (None, None) 会把 "None" 拼进
        # 贴话命令——抛 RuntimeError、消息带上机器名（Task 10 评审带入）
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        with self.assertRaisesRegex(RuntimeError, '机器记录里没有对面的安装信息：OFFICE-PC'):
            flows.hook_paths_for(self.store, 'OFFICE-PC')

    def test_source_text_uses_source_template(self):
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        machines.update_machine(self.store, '171docker', kind='source',
                                python='/usr/bin/python3',
                                cli='/root/.link_anything/link/cli.py')
        text = flows.opening_text(self.store, '171docker', 'zcode', 'tok')
        self.assertIn('doorkeeper-wait --timeout 1800', text)
        self.assertNotIn('CronCreate', text)

    def test_source_leave_text_uses_source_template(self):
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        machines.update_machine(self.store, '171docker', kind='source',
                                python='/usr/bin/python3',
                                cli='/root/.link_anything/link/cli.py')
        text = flows.leave_text(self.store, '171docker', 'zcode', 'tok', ['sess-a'], 'sess-dk')
        self.assertIn('doorkeeper-leave --machine 171docker --harness zcode --token tok', text)
        self.assertNotIn('Cron', text)


class TestFlowViews(_Flow):
    """快照的 harness_flows 视图（flows.flow_views）：一个在建/在删的 harness 一块。"""

    def test_text_survives_a_missing_local_install(self):
        # R3 的兜底：本机还没 install（hook_paths 抛 RuntimeError）时视图不能炸——
        # text=None，当前步的 note 给异常文字，快照照常出
        rec = ops.request_harness(self.store, 'local', 'zcode')
        with mock.patch('link.remote.hook_paths', return_value=None):
            [flow] = flows.flow_views(self.store)
        self.assertIsNone(flow['text'])
        self.assertEqual(flow['steps'][0], {'key': 'paste', 'state': 'now',
                                            'note': '本机还没安装 link：在仓库里运行 install'})

    def test_delete_text_survives_a_missing_local_install(self):
        # 同一条兜底在删除上：leave_text 抛 RuntimeError 时 text=None、leave 步的 note 给异常文字
        self.store.register('main', 'sess-main')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        with mock.patch('link.remote.hook_paths', return_value=None):
            [flow] = flows.flow_views(self.store)
        self.assertEqual((flow['kind'], flow['machine'], flow['harness']),
                         ('harness-delete', 'local', 'zcode'))
        self.assertEqual([s['key'] for s in flow['steps']], ['leave'])   # 本机删除只有收尾话一步
        self.assertIsNone(flow['text'])
        self.assertIn('本机还没安装 link', flow['steps'][0]['note'])

    def test_failed_step_lights_failed_with_the_reason_beside_it(self):
        # F4 的钉子：「撞名」发生在部署中（探环境之后、部署动作之前）——界面上亮起来的
        # 那一步必须是失败的那一步（failed==step），原因文字在它旁边，别处不亮 failed
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@other')
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc')
        self.assertEqual(flows.run_create(self.store, rec['id'], self.deps()), 'failed')
        [flow] = flows.flow_views(self.store)
        states = [(s['key'], s['state'], s['note']) for s in flow['steps']]
        self.assertEqual(states[1],
                         ('deploy', 'failed', '已有同名机器，请改那台电脑的计算机名'))
        self.assertEqual([s[1] for s in states].count('failed'), 1)

    def test_views_carry_host_and_pin_machine(self):
        # R37：每块多带 host（请求记录里的 ssh 目标，没有给 None）——新电脑还在连接时机器名
        # 没探到（machine 是 None），页面拿 host 显示「<host> · 连接中」；machine 钉成 None 或
        # 非空字符串，别的类型（手改成数字／NaN）按 None，快照不混进怪类型
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc', port=2222)
        [flow] = flows.flow_views(self.store)
        self.assertIsNone(flow['machine'])
        self.assertEqual((flow['host'], flow['kind'], flow['harness']),
                         ('kang@office-pc', 'harness', 'zcode'))
        local = ops.request_harness(self.store, 'local', 'zcode')
        by_id = {v['id']: v for v in flows.flow_views(self.store)}
        self.assertIsNone(by_id[local['id']]['host'])     # 本机新建没有 ssh 目标
        self.assertEqual(by_id[local['id']]['machine'], 'local')
        self.store.update_request(rec['id'], machine=123)   # 手改的记录：数字按 None
        by_id = {v['id']: v for v in flows.flow_views(self.store)}
        self.assertIsNone(by_id[rec['id']]['machine'])
        json.dumps(flows.flow_views(self.store), allow_nan=False)   # 下发的仍是合法 JSON
        (self.store.requests_dir / 'pending' / 'nan.json').write_text(
            '{"id": "nan", "kind": "harness", "machine": NaN, "harness": "zcode", '
            '"token": "t", "host": "kang@lab", "step": "key", "note": ""}', encoding='utf-8')
        by_id = {v['id']: v for v in flows.flow_views(self.store)}   # NaN 读成 float：同样钉回 None
        self.assertIsNone(by_id['nan']['machine'])
        self.assertEqual(by_id['nan']['host'], 'kang@lab')

    def test_old_harness_mark_is_no_longer_an_opening(self):
        self.assertFalse(cli._is_opening_prompt(
            '你是 link_anything wb 部门的值守会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。\n'
            '现在只做下面三步，不做任何别的事。'))

    def test_render_jobs_ignores_harness_requests(self):
        jobs = [{'id': '1-a', 'kind': 'harness', 'harness': 'zcode', 'token': 't', 'machine': 'local'}]
        self.assertTrue(wake.render_jobs(jobs, 'py', 'cli').startswith('【link 值守】有 0 项操作待执行：'))

    def test_source_flow_view_has_all_five_steps_and_source_text(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        self.assertEqual(flows.run_create(self.store, rec['id'], self.deps()), 'paste')
        [flow] = flows.flow_views(self.store)
        self.assertEqual([s['key'] for s in flow['steps']],
                         ['key', 'deploy', 'sync', 'paste', 'join'])
        self.assertIn('doorkeeper-wait', flow['text'])


class TestRunCreate(_Flow):

    def test_local_stops_at_paste(self):
        rec = ops.request_harness(self.store, 'local', 'zcode')
        self.assertEqual((rec['step'], rec['machine']), ('paste', 'local'))
        self.assertRegex(rec['token'], r'\A[A-Za-z0-9][A-Za-z0-9_-]{31}\Z')   # R43：首字符必是字母数字
        # 本机还没 install（夹具不碰真实安装记录）：hook_paths 按 R3 打假件
        with mock.patch('link.remote.hook_paths', return_value=('C:/py/python.exe', 'C:/l/cli.py')):
            self.assertEqual(flows.run_create(self.store, rec['id'], self.deps()), 'paste')
        self.assertEqual(self.store.request_any(rec['id'])['step'], 'paste')

    def test_local_without_install_fails_at_paste(self):
        # R3：本机没装 link（hook_paths 给 None，不依赖这台机器装没装过）——停在失败，原因写进请求
        rec = ops.request_harness(self.store, 'local', 'zcode')
        with mock.patch('link.remote.hook_paths', return_value=None):
            self.assertEqual(flows.run_create(self.store, rec['id'], self.deps()), 'failed')
        again = self.store.request_any(rec['id'])
        self.assertEqual((again['failed'], again['step']), ('paste', 'paste'))
        self.assertIn('本机还没安装 link', again['note'])

    def test_new_machine_is_probed_named_and_rewritten_in_place(self):
        deps = self.deps(test_login=mock.Mock(side_effect=[False, False, True]))
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc', port=2222)
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'paste')
        deps['pop_key_deploy'].assert_called_once()
        # 弹窗部署的公钥就是假 ~/.ssh 里那把（ssh_dir 被指到临时目录，read_pubkey 走真实逻辑）
        self.assertEqual(deps['pop_key_deploy'].call_args[0][2], FAKE_PUB)
        # F1：窗口标题不再拼 host（host 曾被拼进 cmd 命令行，& | ^ 会把命令行撕开）——
        # 固定的「link：部署公钥」
        self.assertEqual(deps['pop_key_deploy'].call_args.kwargs['title'], 'link：部署公钥')
        deps['install_remote'].assert_called_once()
        again = self.store.request_any(rec['id'])
        self.assertEqual((again['machine'], again['id'], again['step']), ('OFFICE-PC', rec['id'], 'paste'))
        m = machines.get_machine(self.store, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed'], m['host'], m['port']),
                         ('ready', True, 'kang@office-pc', 2222))

    def test_run_create_revalidates_the_ssh_target_from_the_record(self):
        # F1：请求记录手改坏（host 以 - 开头会被 ssh 当选项）——流程线程在用之前再过一遍
        # 校验，停在「连接」步给原因，不碰 ssh
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc')
        self.store.update_request(rec['id'], host='-oProxyCommand=calc.exe')
        deps = self.deps()
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'failed')
        deps['test_login'].assert_not_called()
        again = self.store.request_any(rec['id'])
        self.assertEqual((again['failed'], again['step']), ('key', 'key'))
        self.assertIn('ssh 目标只能写', again['note'])

    def test_duplicate_name_with_other_host_fails_at_deploy(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@other')
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc')
        self.assertEqual(flows.run_create(self.store, rec['id'], self.deps()), 'failed')
        again = self.store.request_any(rec['id'])
        self.assertEqual((again['failed'], again['note']), ('deploy', '已有同名机器，请改那台电脑的计算机名'))

    def test_install_failure_is_recorded_on_the_request(self):
        # 它的本意是「SshError 落到那一步的 fail」，不绑定具体原因（R41 之后 probe 对
        # 「没找到 Python」不再抛错——那句话不再是真实的失败样例，换一个 ssh 本身失败的）
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        boom = remote.SshError('对面没有回应')
        self.assertEqual(flows.run_create(self.store, rec['id'], self.deps(install_remote=mock.Mock(side_effect=boom))), 'failed')
        again = self.store.request_any(rec['id'])
        self.assertEqual((again['failed'], again['note']), ('deploy', '对面没有回应'))

    def test_passphrase_key_fails_before_any_popup(self):
        deps = self.deps(test_login=mock.Mock(return_value=False), key_has_passphrase=mock.Mock(return_value=True))
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc',
                                  key=str(self.ssh / 'id_ed25519'))   # 私钥文件在：才轮得到口令探测
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'failed')
        deps['pop_key_deploy'].assert_not_called()
        self.assertEqual(self.store.request_any(rec['id'])['note'], '这把密钥有口令，换一把或去掉口令')

    def test_retry_after_interrupt_resumes_at_sync(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True, deployed_at=1.0)
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        self.store.update_request(rec['id'], step='sync', failed='sync', note='中断了，点「重试」接着做')
        machines.update_sync(self.store, 'OFFICE-PC', sync='online', last_sync=2.0)
        deps = self.deps()
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'paste')
        deps['install_remote'].assert_not_called()
        deps['pop_key_deploy'].assert_not_called()
        again = self.store.request_any(rec['id'])
        self.assertIsNone(again.get('failed'))    # set_step 顺带清掉上一次的 failed 与原因
        self.assertEqual(again.get('note'), '')

    def test_sync_wait_writes_the_note_once_while_router_is_offline(self):
        # 等同步循环 router 不在线时只把「router 不在线」写一次：每秒一轮的重写会把请求文件
        # 反复落盘（Task 10 评审带入）
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True, deployed_at=1.0)
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        rounds = []

        def sync_arrives_after_two_rounds(_seconds):
            rounds.append(1)
            if len(rounds) >= 2:                    # router 一直不在线，两轮之后同步才到
                machines.update_sync(self.store, 'OFFICE-PC', sync='online', last_sync=2.0)

        deps = self.deps(sleep=mock.Mock(side_effect=sync_arrives_after_two_rounds))
        real = Store.update_request
        notes = []

        def counting(store_, rid_, **fields):       # 真写（循环要读得回刚写的 note），边上数
            notes.append(fields.get('note'))
            return real(store_, rid_, **fields)

        with mock.patch.object(Store, 'update_request', autospec=True, side_effect=counting):
            self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'paste')
        self.assertEqual([n for n in notes if n == 'router 不在线'], ['router 不在线'])

    def test_half_key_fails_before_the_passphrase_probe(self):
        # 半套密钥（~/.ssh 里有 .pub 没私钥）：test_login 不通时先查私钥在不在——不在就停在这一步，
        # 不把「ssh-keygen 解不开（文件不存在）」误报成「这把密钥有口令」（Task 10 评审带入）
        (self.ssh / 'orphan.pub').write_text(FAKE_PUB + '\n', encoding='utf-8')   # 只有公钥的半套
        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc',
                                  key=str(self.ssh / 'orphan'))
        deps = self.deps(test_login=mock.Mock(return_value=False),
                         key_has_passphrase=mock.Mock(return_value=True))
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'failed')
        again = self.store.request_any(rec['id'])
        self.assertEqual((again['failed'], again['note']), ('key', '只有公钥没有私钥：orphan'))
        deps['key_has_passphrase'].assert_not_called()
        deps['pop_key_deploy'].assert_not_called()

    def test_source_create_happy_path(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        deps = self.deps()
        before = []
        real_install = self._installed_posix

        def install(store, machine, info=None):
            m = machines.get_machine(store, machine)
            before.append((m['kind'], m['phase']))
            return real_install(store, machine, info=info)

        deps['install_remote_posix'] = mock.Mock(side_effect=install)
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'paste')
        # 部署开始（install_remote_posix 被调到时）记录已是 source、部署中——一次写完
        self.assertEqual(before, [('source', 'deploying')])
        mrec = machines.get_machine(self.store, '171docker')
        self.assertEqual((mrec['kind'], mrec['phase'], mrec['python'], mrec['cli']),
                         ('source', 'ready', '/usr/bin/python3',
                          '/root/.link_anything/link/cli.py'))
        self.assertEqual(self.store.request_any(rec['id'])['step'], 'paste')
        deps['posix_probe'].assert_called_once_with('triton-docker', None,
                                                    str(self.ssh / 'id_ed25519'))
        deps['install_remote_posix'].assert_called_once_with(self.store, '171docker',
                                                             info=POSIX_PROBE)

    def test_source_recovers_from_record_written_only_once(self):
        # 第一次写机器记录后就崩（kind=source、phase=awaiting_password、没有 python/cli），
        # 请求停在「部署」步：重试必须按同一份 source 记录接上并重新部署，而不是报
        # 「已有同名机器」
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        machines.new_machine_record(self.store, '171docker', 'triton-docker', kind='source')
        half = machines.get_machine(self.store, '171docker')
        self.assertEqual((half['kind'], half['phase'], half['python'], half['cli']),
                         ('source', 'awaiting_password', None, None))
        self.store.update_request(rec['id'], step='deploy', failed='deploy', note='中断了')
        deps = self.deps()
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'paste')
        deps['test_login'].assert_called_once()
        deps['posix_probe'].assert_called_once()
        deps['install_remote_posix'].assert_called_once_with(self.store, '171docker',
                                                             info=POSIX_PROBE)
        mrec = machines.get_machine(self.store, '171docker')
        self.assertEqual((mrec['kind'], mrec['phase'], mrec['hooks_installed']),
                         ('source', 'ready', True))
        self.assertEqual(self.store.request_any(rec['id'])['step'], 'paste')

    def test_source_create_login_failure(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        deps = self.deps(test_login=mock.Mock(return_value=False))
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'failed')
        r = self.store.request_any(rec['id'])
        self.assertEqual((r['step'], r['failed']), ('key', 'key'))
        self.assertIn('ssh 连接不通', r['note'])
        self.assertIsNone(machines.get_machine(self.store, '171docker'))

    def test_source_create_probe_failure_reports_reason(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        deps = self.deps(posix_probe=mock.Mock(side_effect=remote.SshError(
            '对面没有 ZCode 的配置文件：$HOME/.zcode/cli/config.json')))
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'failed')
        r = self.store.request_any(rec['id'])
        self.assertEqual((r['step'], r['failed']), ('key', 'key'))
        self.assertIn('ZCode 的配置文件', r['note'])
        self.assertIsNone(machines.get_machine(self.store, '171docker'))

    def test_source_create_name_collision_fails_at_deploy(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        machines.new_machine_record(self.store, '171docker', 'triton-docker')  # 请求写完之后出现
        self.assertEqual(flows.run_create(self.store, rec['id'], self.deps()), 'failed')
        r = self.store.request_any(rec['id'])
        self.assertEqual((r['step'], r['note']), ('deploy', '已有同名机器：171docker'))

    def test_source_conflicting_record_with_different_host_fails_at_deploy(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        machines.new_machine_record(self.store, '171docker', 'other-host')
        machines.update_machine(self.store, '171docker', kind='source')
        deps = self.deps()
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'failed')
        r = self.store.request_any(rec['id'])
        self.assertEqual((r['step'], r['note']), ('deploy', '已有同名机器：171docker'))
        deps['test_login'].assert_not_called()
        deps['install_remote_posix'].assert_not_called()

    def test_source_retry_after_deploy_failure_resumes_deploy(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        calls = []

        def install(store, machine, info=None):
            calls.append(1)
            if len(calls) == 1:
                raise remote.SshError('boom')
            return self._installed_posix(store, machine, info=info)

        deps = self.deps(install_remote_posix=mock.Mock(side_effect=install))
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'failed')
        r = self.store.request_any(rec['id'])
        self.assertEqual((r['step'], r['failed']), ('deploy', 'deploy'))
        m = machines.get_machine(self.store, '171docker')
        self.assertEqual((m['kind'], m['phase']), ('source', 'deploying'))
        self.store.update_request(rec['id'], failed=None, note='')
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'paste')
        self.assertEqual(deps['install_remote_posix'].call_count, 2)
        m = machines.get_machine(self.store, '171docker')
        self.assertEqual((m['kind'], m['phase']), ('source', 'ready'))
        self.assertEqual(self.store.request_any(rec['id'])['step'], 'paste')

    def test_source_resume_from_sync_when_record_ready(self):
        rec = ops.request_harness(self.store, '171docker', 'zcode', host='triton-docker',
                                  machine_kind='source')
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        machines.update_machine(self.store, '171docker', kind='source',
                                python='/usr/bin/python3',
                                cli='/root/.link_anything/link/cli.py',
                                hooks_installed=True, phase='ready', deployed_at=1.0)
        machines.update_sync(self.store, '171docker', sync='online', last_sync=2.0)
        boom = AssertionError('should not be called')
        deps = self.deps(test_login=mock.Mock(side_effect=boom),
                         posix_probe=mock.Mock(side_effect=boom),
                         install_remote_posix=mock.Mock(side_effect=boom))
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'paste')
        deps['test_login'].assert_not_called()
        deps['posix_probe'].assert_not_called()
        deps['install_remote_posix'].assert_not_called()
        self.assertEqual(self.store.request_any(rec['id'])['step'], 'paste')

    def test_cancel_during_probe_or_deploy_spares_the_machine_record(self):
        # 弹窗／部署等待期间被取消（请求没了）：流程收手返回 'gone'，不再写机器记录、不再部署
        #——cancel 打不断在跑的线程，run_create 只能在每个会写机器记录的步骤之前再查一次
        #（Task 10 评审带入）。两段：新电脑（不落记录）与已有机器（不部署）
        def gone_after_probe(rid):
            return lambda *_a: (self.store.cancel_request(rid), PROBE)[1]

        rec = ops.request_harness(self.store, 'new', 'zcode', host='kang@office-pc', port=2222)
        deps = self.deps(test_login=mock.Mock(return_value=True), probe=gone_after_probe(rec['id']))
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'gone')
        self.assertIsNone(machines.get_machine(self.store, 'OFFICE-PC'))   # 机器记录没落

        machines.new_machine_record(self.store, 'LAB-PC', 'kang@lab')
        rec = ops.request_harness(self.store, 'LAB-PC', 'zcode')
        deps = self.deps(test_login=mock.Mock(return_value=True), probe=gone_after_probe(rec['id']))
        self.assertEqual(flows.run_create(self.store, rec['id'], deps), 'gone')
        deps['install_remote'].assert_not_called()
        self.assertIsNone(machines.get_machine(self.store, 'LAB-PC')['python'])   # 部署没动过记录

    def test_cancel_releases_the_machine(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True)
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        deps = self.deps()
        self.assertTrue(flows.cancel(self.store, rec['id'], deps))
        deps['uninstall_remote'].assert_called_once()
        self.assertIsNone(self.store.request_any(rec['id']))
        m = machines.get_machine(self.store, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed']), ('idle', False))

    def test_cancel_with_a_corrupted_registration_only_drops_the_request(self):
        # J（Task 14 评审）：登记文件手改坏时 doorkeeper_of 抛 ValueError——原来「先删请求
        # 再读登记」，异常上抛时请求已删，取消半完成。先读登记再删请求：读不出按「不知道
        # 有没有登记」处理（R40 那一支）——只删请求、不卸钩子、stderr 记一行、记录不动
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True)
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        reg = self.store.root / 'doorkeepers' / 'OFFICE-PC__zcode.json'
        reg.parent.mkdir(parents=True, exist_ok=True)
        reg.write_text('{ 坏掉的 JSON', encoding='utf-8')
        deps = self.deps()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertTrue(flows.cancel(self.store, rec['id'], deps))
        deps['uninstall_remote'].assert_not_called()
        self.assertIsNone(self.store.request_any(rec['id']))
        m = machines.get_machine(self.store, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed']), ('ready', True))
        self.assertEqual(err.getvalue().count('\n'), 1)
        self.assertIn('登记读不出', err.getvalue())

    def test_cancel_after_remote_join_only_drops_the_request(self):
        # R40：部门已有值守登记＝这个 harness 其实已经就位（对面上 doorkeeper-join 办完
        # 了，中心这份请求却因「中心改过＋对账重推」还活着）——只删请求：不卸对面的
        # 钩子、不把机器记录放回 idle（那等于取消一个正在跑的 harness）；没有登记时才
        # 走卸钩子的老路（上一条用例）
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True)
        # 照真机的先后：请求先在（新建时那个部门还没有登记），对面 join 之后登记才
        # 出现——反过来写 request_harness 会按「那台电脑上已经有 zcode 了」拒掉
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        deps = self.deps()
        self.assertTrue(flows.cancel(self.store, rec['id'], deps))
        deps['uninstall_remote'].assert_not_called()
        m = machines.get_machine(self.store, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed']), ('ready', True))
        self.assertIsNone(self.store.request_any(rec['id']))


class TestCreateWithoutRemotePython(unittest.TestCase):
    """R41（真机预演抓到的缺陷）串起来的用例：对面上没有 Python 时，探测脚本如实输出
    `LINK_PROBE python=`（空、没有 pyver 行）——probe 不再抛错，run_create 不在「连接」
    那一步失败，而是经 ensure_python（本机 vendor/ 里的官方便携版经反向隧道送过去解开）
    一路走到贴话。照 tests/fakessh.Chain 的整链夹具跑真件：真 probe／install_remote，
    vendor 包按 tests/test_remote.py 里 ensure_python 用例的既有做法（临时 vendor 目录＋
    patch remote.vendor_dir＋包哈希 patch 进 BUNDLED_PYTHON）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.chain = Chain(Path(self._tmp.name))
        self.addCleanup(self.chain.close)
        patcher = mock.patch('link.ops.this_machine', return_value='ZHUANZ')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_probe_without_python_flows_through_ensure_python_to_paste(self):
        center = self.chain.center
        # 真机形状的探测输出：python= 是空、没有 pyver 行；config 与 userprofile 都在
        up = self.chain.remote_home.as_posix()
        self.chain.fake.probe_out = ('LINK_PROBE computer=OFFICE-PC\n'
                                     'LINK_PROBE userprofile=%s\n' % up +
                                     'LINK_PROBE python=\n'
                                     'LINK_PROBE config=%s\n' % self.chain.fake.config_path.as_posix())
        vendor = Path(self._tmp.name) / 'vendor'
        vendor.mkdir()
        blob = b'fake embed zip bytes'
        (vendor / remote.BUNDLED_PYTHON['file']).write_bytes(blob)
        rec = ops.request_harness(center, 'new', 'zcode', host='kang@office-pc')
        with mock.patch.dict(remote.BUNDLED_PYTHON,
                             {'sha256': hashlib.sha256(blob).hexdigest()}), \
                mock.patch('link.remote.vendor_dir', return_value=vendor):
            self.assertEqual(flows.run_create(center, rec['id'], self.chain.deps()), 'paste')
        m = machines.get_machine(center, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed']), ('ready', True))
        # 机器记录的 python 是便携版在对面的落点，python_version 是版本探测的输出
        self.assertEqual(m['python'],
                         up + '/.link_anything/python/python.exe')
        self.assertEqual(m['python_version'], '3.12')
        self.assertEqual(center.request_any(rec['id'])['step'], 'paste')


class TestOpsEntries(_Flow):
    """ops 的两个入口：cancel／retry 都只认在途的 harness 请求。"""

    def test_harness_cancel_and_retry_gate_on_kind(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        self.assertFalse(ops.harness_cancel(self.store, 'no-such-rid'))
        agent = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A'})
        self.assertFalse(ops.harness_cancel(self.store, agent['id']))
        self.assertFalse(ops.harness_retry(self.store, agent['id']))
        self.store.update_request(rec['id'], failed='key', note='窗口被关掉或密码没输对：点「再弹一次」')
        with mock.patch('link.flows.start_create') as start:           # 不起真线程（远端全是假件）
            self.assertTrue(ops.harness_retry(self.store, rec['id']))
        start.assert_called_once()
        again = self.store.request_any(rec['id'])
        self.assertIsNone(again.get('failed'))                        # failed 与原因都清掉了
        self.assertEqual(again.get('note'), '')

    def test_harness_retry_refuses_a_claimed_request(self):
        # update_request 只改 pending、request_any 却认 claimed：请求被手工搬进 claimed 时
        # 重试会「清了失败却改不到它」——retry 要挡掉 claimed 里的请求（Task 10 评审带入）
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        rec = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')
        self.store.update_request(rec['id'], failed='key', note='窗口被关掉或密码没输对：点「再弹一次」')
        shutil.move(str(self.store.requests_dir / 'pending' / (rec['id'] + '.json')),
                    str(self.store.requests_dir / 'claimed' / (rec['id'] + '.json')))
        with mock.patch('link.flows.start_create') as start:
            self.assertFalse(ops.harness_retry(self.store, rec['id']))
        start.assert_not_called()
        again = self.store.request_any(rec['id'])
        self.assertEqual((again['failed'], again['note']),
                         ('key', '窗口被关掉或密码没输对：点「再弹一次」'))   # 原样没动


class TestHarnessDelete(_Flow):
    """删除 harness：确认即删身份、harness-delete 请求、贴给守护会话的收尾话、
    删除监视线程与界面启动时的续做。"""

    def seed(self):
        self.store.register('main', 'sess-main')
        self.store.register('timer', 'sess-timer')
        self.store.add_edge('main', 'timer')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')

    def test_delete_removes_agents_and_writes_leave_request(self):
        self.seed()
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        self.assertEqual((rec['kind'], rec['machine'], rec['harness'], rec['sessions'], rec['doorkeeper_sid']),
                         ('harness-delete', 'local', 'zcode', ['sess-main', 'sess-timer'], 'sess-dk'))
        self.assertEqual((self.store.list_agents(), self.store.pending_requests()), ([], [rec]))
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess-dk')   # 留给守护会话自己注销
        self.assertEqual(self.store.pending('msgs'), [])                              # 没留注销通知
        self.assertEqual(list(self.store.spool_root.iterdir()), [])                   # spool 一个都没写

    def test_force_clears_registration_and_request(self):
        self.seed()
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        self.assertTrue(ops.harness_delete_force(self.store, rec['id']))
        self.assertEqual((self.store.doorkeeper_of('zcode'), self.store.pending_requests()), (None, []))
        self.assertFalse(ops.harness_delete_force(self.store, rec['id']))

    def test_delete_agent_without_archive_purges_remote_copy(self):
        self.store.register('r1', 'sid-r1', 'OFFICE-PC', '', harness='zcode')
        ops.delete_agent(self.store, 'r1', archive=False)
        self.assertEqual(self.store.pending_requests(), [])
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_purge'],
                         ['archive/r1/', 'outbox/r1/', 'wakestate/r1/'])

    def test_leave_text_template(self):
        text = wake.leave_prompt_harness('OFFICE-PC', 'OFFICE-PC', 'zcode', 'tok', 'C:/py/python.exe',
                                         'C:/l/cli.py', ['sess-a', 'sess-b'], 'sess-dk')
        self.assertEqual(text.split('\n'), [
            '你是 link_anything OFFICE-PC 机器上 zcode 部门的守护会话，操作者要删除这个 harness。请按下面的步骤收尾，不做任何别的事。',
            '',
            '第 1 步：对下面每一个会话各调用一次 SetSessionArchived（archived 填 true）：',
            '- sess-a',
            '- sess-b',
            '第 2 步：调用 CronList，把标题是「link 值守巡检 每分钟」的每一条定时任务都用 CronDelete 删除。',
            '第 3 步：用 Bash 运行下面这条命令（报错也继续做第 4 步）：',
            '"C:/py/python.exe" "C:/l/cli.py" doorkeeper-leave --machine OFFICE-PC --harness zcode --token tok',
            '第 4 步：对会话 sess-dk 调用 SetSessionArchived（archived 填 true）——这就是你自己的会话。'])
        empty = wake.leave_prompt_harness('ZHUANZ', 'local', 'zcode', 'tok', 'py', 'cli', [], None)
        self.assertIn('（一个都没有就跳过这一步。）', empty)
        self.assertIn('第 4 步：对你自己这个会话调用 SetSessionArchived（archived 填 true）。', empty)
        self.assertNotIn('- ', empty.split('\n')[3])

    def test_leave_text_filters_sessions_and_uses_that_machine_paths(self):
        # flows.leave_text：会话 ID 只留过了 valid_key 的，命令用那台机器记录里的路径
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', python='C:/py/python.exe', cli='C:/l/cli.py')
        text = flows.leave_text(self.store, 'OFFICE-PC', 'zcode', 'tok',
                                ['sess-b', '坏 会话', ''], 'sess-dk')
        self.assertIn('"C:/py/python.exe" "C:/l/cli.py" doorkeeper-leave --machine OFFICE-PC --harness zcode --token tok',
                      text)
        self.assertEqual([l for l in text.split('\n') if l.startswith('- ')], ['- sess-b'])
        self.assertIn('第 4 步：对会话 sess-dk 调用 SetSessionArchived', text)

    def test_watch_local_finishes_when_registration_and_request_are_gone(self):
        self.seed()
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        deps = self.deps()

        def doorkeeper_leaves_while_we_wait(_seconds):      # 贴了那段话之后中心这边的样子
            self.store.clear_harness_doorkeeper('zcode')
            self.store.cancel_request(rec['id'])
        deps['sleep'].side_effect = doorkeeper_leaves_while_we_wait
        self.assertEqual(flows.run_delete_watch(self.store, rec['id'], deps), 'done')
        self.assertEqual(deps['sleep'].call_count, 1)        # 看一眼、等一次、再看一眼就完

    def test_watch_remote_uninstalls_after_leave_comes_back(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True,
                                python='C:/py/python.exe', cli='C:/l/cli.py')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        rec = ops.harness_delete(self.store, 'OFFICE-PC', 'zcode')
        deps = self.deps()

        def leave_comes_back_over_sync(_seconds):            # 对面注销后经对账回到中心
            self.store.clear_harness_doorkeeper('OFFICE-PC__zcode')
            self.store.cancel_request(rec['id'])
        deps['sleep'].side_effect = leave_comes_back_over_sync
        self.assertEqual(flows.run_delete_watch(self.store, rec['id'], deps), 'done')
        deps['uninstall_remote'].assert_called_once()
        m = machines.get_machine(self.store, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed']), ('idle', False))

    def test_resume_restarts_watchers_and_marks_interrupted_creates(self):
        self.seed()
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        create = ops.request_harness(self.store, 'OFFICE-PC', 'zcode')     # step 是 key：线程跟着上次的界面进程没了
        with mock.patch('link.flows.start_delete_watch') as start:
            self.assertEqual(flows.resume(self.store), [rec['id']])
        start.assert_called_once_with(self.store, rec['id'])
        again = self.store.request_any(create['id'])
        self.assertEqual((again['failed'], again['note']), ('key', '中断了，点「重试」接着做'))

    def test_watch_poisoned_request_logs_no_token(self):
        # F8：请求手改坏（缺 machine 或 harness）时打印的异常不带整条记录——记录里有
        # 登记令牌，只打请求编号与缺的字段名
        self.seed()
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        path = self.store.requests_dir / 'pending' / (rec['id'] + '.json')
        poisoned = json.loads(path.read_text(encoding='utf-8'))
        del poisoned['machine']
        path.write_text(json.dumps(poisoned, ensure_ascii=False), encoding='utf-8')
        deps = self.deps()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(flows.run_delete_watch(self.store, rec['id'], deps), 'gone')
        line = err.getvalue()
        self.assertEqual(line.count('\n'), 1)
        self.assertIn(rec['id'], line)
        self.assertIn('machine', line)
        self.assertNotIn(rec['token'], line)

    def test_watch_keeps_waiting_when_only_the_request_is_gone(self):
        # F4 的钉子：「请求没了、登记还在」是兜底刚删过请求的中间态——监视要继续等
        # 贴话（登记消失才算删完），不能当成完成退出。用注入的 sleep 摆时序：第一轮
        # 睡后把请求删掉、登记留着——第二轮还会睡（线程没返回）；两样都删掉才 'done'
        self.seed()
        rec = ops.harness_delete(self.store, 'local', 'zcode')
        deps = self.deps()
        state = {'req_gone': False}

        def drop_request_then_stop(_seconds):
            if not state['req_gone']:
                state['req_gone'] = True
                self.store.cancel_request(rec['id'])    # 请求没了、登记还在
                return
            raise _StopWatch()                          # 还在等：第二轮的 sleep 被调到

        deps['sleep'].side_effect = drop_request_then_stop
        with self.assertRaises(_StopWatch):
            flows.run_delete_watch(self.store, rec['id'], deps)
        self.assertEqual(deps['sleep'].call_count, 2)
        # 同一场景走完：第二轮睡后把登记也删掉，第三轮「两样都没了」才完成
        rec2 = ops.harness_delete(self.store, 'local', 'zcode')   # 上一条已删：重建一条
        deps = self.deps()
        phase = {'n': 0}

        def script(_seconds):
            phase['n'] += 1
            if phase['n'] == 1:
                self.store.cancel_request(rec2['id'])
            else:
                self.store.clear_harness_doorkeeper('zcode')

        deps['sleep'].side_effect = script
        self.assertEqual(flows.run_delete_watch(self.store, rec2['id'], deps), 'done')
        self.assertEqual(deps['sleep'].call_count, 2)

    def test_watch_remote_uninstall_failure_logs_one_line_and_retries_slowly(self):
        # 对面卸钩子没成（不在线、退出码非 0）：不打整段栈——stderr 一行（带编号与原因），
        # 重试间隔放宽到 UNINSTALL_RETRY（Task 11 评审带入：机器不在线时 ssh 先等超时，
        # WATCH_POLL 那么密没有意义）
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True)
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        rec = ops.harness_delete(self.store, 'OFFICE-PC', 'zcode')
        deps = self.deps(uninstall_remote=mock.Mock(side_effect=remote.SshError('ssh 连不上')))
        state = {'left': False}

        def leave_then_stop(_seconds):                       # 第一轮后贴话收尾、第二轮退出测试
            if state['left']:
                raise _StopWatch()
            state['left'] = True
            self.store.clear_harness_doorkeeper('OFFICE-PC__zcode')
            self.store.cancel_request(rec['id'])

        deps['sleep'].side_effect = leave_then_stop
        err = io.StringIO()
        with self.assertRaises(_StopWatch), contextlib.redirect_stderr(err):
            flows.run_delete_watch(self.store, rec['id'], deps)
        self.assertEqual(err.getvalue().count('\n'), 1)
        self.assertIn('删除监视 %s' % rec['id'], err.getvalue())
        self.assertIn('对面卸钩子没成（OFFICE-PC）', err.getvalue())
        self.assertIn('ssh 连不上', err.getvalue())          # SshError 取 str(exc)
        self.assertNotIn('Traceback', err.getvalue())
        self.assertEqual(deps['sleep'].call_args_list[-1].args[0], flows.UNINSTALL_RETRY)
        m = machines.get_machine(self.store, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed']), ('ready', True))   # 记录原样：等下一轮

    def test_resume_backfills_the_leftover_uninstall(self):
        # hooks_installed 还是 True、那台机器却没有值守登记、没有 agent、没有在途新建——
        # 上次删除的收尾（卸钩子）没做完界面就退了：resume 起一次性线程补做（Task 11 评审带入）
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True)
        deps = self.deps()
        flows.resume(self.store, deps)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not deps['uninstall_remote'].called:
            time.sleep(0.01)                                 # 补做是守护线程：等它跑到卸钩子那步
        deps['uninstall_remote'].assert_called_once_with(self.store, 'OFFICE-PC')
        deadline = time.monotonic() + 2.0
        m = machines.get_machine(self.store, 'OFFICE-PC')
        while time.monotonic() < deadline and m['phase'] != 'idle':
            time.sleep(0.01)
            m = machines.get_machine(self.store, 'OFFICE-PC')
        self.assertEqual((m['phase'], m['hooks_installed']), ('idle', False))

    def test_resume_skips_the_cleanup_for_each_remaining_trace(self):
        # 四种不做的情形：登记还在（删除仍在进行）、agent 还在（不是收尾）、新建在途（流程的事）、
        # hooks_installed 本来就是 False——都不补做
        traces = (
            ('登记还在', dict(doorkeeper=True)),
            ('agent 还在', dict(agent=True)),
            ('新建在途', dict(create=True)),
            ('钩子本来没装', dict(hooks=False)),
        )
        for i, (name, mark) in enumerate(traces):
            with self.subTest(case=name):
                machine = 'PC%d' % (i + 1)                   # 四台互不相干的机器：subTest 互不污染
                machines.new_machine_record(self.store, machine, 'kang@pc%d' % (i + 1))
                machines.update_machine(self.store, machine, phase='ready',
                                        hooks_installed=mark.get('hooks', True))
                if mark.get('doorkeeper'):
                    self.store.set_harness_doorkeeper('%s__zcode' % machine, 'sess-dk')
                if mark.get('agent'):
                    self.store.register('r%d' % (i + 1), 'sid-r', machine, '', harness='zcode')
                if mark.get('create'):
                    ops.request_harness(self.store, machine, 'zcode')   # 在途的新建（哪个 harness 都算）
                deps = self.deps()
                flows.resume(self.store, deps)
                deadline = time.monotonic() + 0.2
                while time.monotonic() < deadline and not deps['uninstall_remote'].called:
                    time.sleep(0.01)
                deps['uninstall_remote'].assert_not_called()
                m = machines.get_machine(self.store, machine)
                self.assertEqual((m['phase'], m['hooks_installed']), ('ready', mark.get('hooks', True)))


if __name__ == '__main__':
    unittest.main()
