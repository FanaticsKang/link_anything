"""remote.py 测试：安装三步（拷代码、写 install.json、hooks on）、钩子条目的结构判定，
与 ssh 一段（拼命令行、跑 ssh、探环境脚本、公钥部署弹窗、本机 ~/.ssh 的三个读法），
以及对面安装（反向隧道送文件、无 Python 送便携版、install_remote／uninstall_remote）。
配置一律用临时目录里的假 config（真实 config 内含 API 密钥，绝不读、绝不写）；ssh
一段全部不连真机——外部进程（subprocess.run／Popen）一律 patch，会走到 ~/.ssh 的
地方一律把 link.remote.ssh_dir patch 到临时目录（里面有密钥类文件，绝不碰）；
FileServer 的测试只连 127.0.0.1。"""
import base64
import contextlib
import hashlib
import io
import json
import re
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile
import zlib
from pathlib import Path
from unittest import mock

from link import cli, machines, remote
from link.store import Store
# 假 ssh 与帮手从 tests/fakessh.py 来（R6：test_remote／fakessh／test_e2e 三处共用，
# 搬过去之后行为不变）
from tests.fakessh import PROBE_OK, FakeSsh, _FakeSsh, _decode_ps, _OPENER


class _RecordingSsh(_FakeSsh):
    """同 _FakeSsh，但把收到的每条命令原样留一份（seen）——断言脚本正文（解码后）用。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen = []

    def __call__(self, host, port=None, key=None, command='', **kwargs):
        self.seen.append(command)
        return super().__call__(host, port=port, key=key, command=command, **kwargs)


class _RecordingFakeSsh(FakeSsh):
    """同 FakeSsh（真做的那几个分支），同样把每条命令留一份。"""

    def __init__(self, remote_home):
        super().__init__(remote_home)
        self.seen = []

    def __call__(self, host, port=None, key=None, command='', **kwargs):
        self.seen.append(command)
        return super().__call__(host, port=port, key=key, command=command, **kwargs)

# ZCode 的 hooks.events.<事件> 是「组」的数组，每组 {'hooks': [内层条目, ...]}；
# 我们的内层条目散在组的 hooks 里，按结构认（is_ours），不看路径
USER_HOOK = {'hooks': [{'type': 'process', 'command': 'user-tool', 'args': ['x'],
                        'timeoutMs': 5000}]}


class _Home(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / 'home' / '.link_anything'
        patcher = mock.patch('link.remote.install_root', return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = self.tmp / 'config.json'
        self.cfg.write_text(json.dumps({'apiKey': 'SECRET', 'hooks': {'events': {
            'PreToolUse': [USER_HOOK]}}}), encoding='utf-8')

    def config(self):
        return json.loads(self.cfg.read_text(encoding='utf-8'))

    def our_entries(self, event):
        """配置里所有组中「我们的」内层条目（结构判定，跨组收集）。"""
        return [h for g in self.config()['hooks']['events'][event]
                for h in g.get('hooks', []) if cli.is_ours(h, event)]


class TestInstall(_Home):

    def test_hook_paths_none_without_record(self):
        self.assertIsNone(remote.hook_paths())

    def test_install_local_copies_code_writes_record_points_hooks_at_it(self):
        rec = remote.install_local(self.cfg)
        self.assertTrue((self.home / 'link' / 'cli.py').is_file())
        self.assertEqual(rec['cli'], (self.home / 'link' / 'cli.py').as_posix())
        self.assertEqual(rec['python'], Path(sys.executable).as_posix())
        self.assertEqual(remote.hook_paths(), (rec['python'], rec['cli']))
        entries = self.config()['hooks']['events']['PreToolUse']
        self.assertEqual(entries, [USER_HOOK, {'hooks': [cli.hook_cmd('PreToolUse')]}])
        self.assertEqual(entries[1]['hooks'][0]['command'], rec['python'])
        self.assertTrue(self.cfg.with_name('config.json.link-bak').is_file())
        self.assertNotIn('SECRET', json.dumps(rec))

    def test_install_never_echoes_config(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            remote.install_local(self.cfg)
        self.assertNotIn('SECRET', out.getvalue())

    def test_install_local_leaves_no_launcher(self):
        # 唯一启动器定在检出树根（start.cmd 自钉 LINK_DATA 起本检出的托盘）：
        # install 不再带启动器——安装根下不得长出第二份可双击的
        remote.install_local(self.cfg)
        self.assertFalse((self.home / 'start.cmd').exists())

    def test_start_cmd_is_the_six_line_launcher(self):
        # 双击启动的批处理：纯 ASCII（cmd 按系统代码页读文件）、恰好六行、CRLF 落盘（cmd 对
        # LF-only 的批处理有历史坑）、进到自己所在的目录、钉死 LINK_DATA 到安装根的数据根
        # （数据根跟着代码走，不钉就起一套空仓库 data/ 的托盘）、用写死的 pythonw 绝对路径
        # 直调 %~dp0link\cli.py tray——PATH 上排第一的 pythonw 不一定是装了 pystray 的那个；
        # cli.py 用绝对路径，进程表里才分得清哪个托盘是哪份代码的
        raw = (Path(remote.__file__).resolve().parent.parent / 'start.cmd').read_bytes()
        self.assertTrue(raw.isascii(), raw)
        self.assertEqual(raw.count(b'\r\n'), 6)
        self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))
        self.assertEqual(raw.decode('ascii').splitlines(), [
            '@echo off',
            'rem The only launcher on this machine: starts the tray of THIS checkout with the real data root.',
            'rem cli.py resolves its data root next to the code copy, so LINK_DATA is pinned here.',
            'set "LINK_DATA=%USERPROFILE%\\.link_anything\\data"',
            'cd /d "%~dp0"',
            'start "" "C:\\Users\\kang\\AppData\\Local\\Programs\\Python\\Python312\\pythonw.exe" '
            '"%~dp0link\\cli.py" tray'])


class TestIsOurs(_Home):

    def test_structural_match_ignores_paths(self):
        legacy = {'type': 'process', 'command': 'C:/old/python.exe',
                  'args': ['C:/old/link/cli.py', 'hook', 'PreToolUse'], 'timeoutMs': 10000}
        self.assertTrue(cli.is_ours(legacy, 'PreToolUse'))
        self.assertFalse(cli.is_ours(legacy, 'UserPromptSubmit'))
        self.assertFalse(cli.is_ours(USER_HOOK, 'PreToolUse'))   # 组对象没有 type 键
        self.assertFalse(cli.is_ours('hook', 'PreToolUse'))

    def test_hooks_on_replaces_legacy_and_off_removes_any_path(self):
        legacy = {'hooks': [{'type': 'process', 'command': 'C:/old/python.exe',
                             'args': ['C:/old/link/cli.py', 'hook', 'PreToolUse'],
                             'timeoutMs': 10000}]}
        cfg = self.config()
        cfg['hooks']['events']['PreToolUse'].insert(0, legacy)
        self.cfg.write_text(json.dumps(cfg), encoding='utf-8')
        with mock.patch('link.remote.hook_paths', return_value=('py', 'C:/new/cli.py')):
            cli.hooks_on(self.cfg)
            self.assertEqual(self.our_entries('PreToolUse'),
                             [{'type': 'process', 'command': 'py',
                               'args': ['C:/new/cli.py', 'hook', 'PreToolUse'],
                               'timeoutMs': 10000}])
            # 旧条目留在原组原位（组 0 的 hooks 里原地换成新的），不是另追一个组
            wanted = {'type': 'process', 'command': 'py',
                      'args': ['C:/new/cli.py', 'hook', 'PreToolUse'], 'timeoutMs': 10000}
            self.assertEqual(self.config()['hooks']['events']['PreToolUse'][0]['hooks'], [wanted])
            # 混装组：同一组的 hooks 里既有用户条目又有我们的旧条目——off 后组还在，
            # 只剩用户条目
            cfg = self.config()
            cfg['hooks']['events']['PreToolUse'].append(
                {'hooks': [USER_HOOK['hooks'][0], legacy['hooks'][0]]})
            self.cfg.write_text(json.dumps(cfg), encoding='utf-8')
            cli.hooks_off(self.cfg)
            self.assertEqual(self.config()['hooks']['events']['PreToolUse'],
                             [USER_HOOK, {'hooks': [USER_HOOK['hooks'][0]]}])

    def test_hooks_on_without_record_errors(self):
        with self.assertRaises(RuntimeError):
            cli.hooks_on(self.cfg)
        self.assertIn('apiKey', self.config())  # 没写坏


class TestSsh(unittest.TestCase):

    def test_quote_cmd_quotes_paths_but_never_wraps_the_whole(self):
        self.assertEqual(remote.quote_cmd(['C:/Program Files/py.exe', 'C:/x/cli.py', 'hooks', 'on']),
                         '"C:/Program Files/py.exe" "C:/x/cli.py" hooks on')
        self.assertEqual(remote.quote_cmd(['C:\\py\\python.exe', '-c', 'print(12345)']),
                         '"C:\\py\\python.exe" -c "print(12345)"')
        self.assertEqual(remote.quote_cmd(['echo', 'LINK_OK']), 'echo LINK_OK')

    def test_ssh_argv(self):
        base = [remote.ssh_exe(), '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                '-o', 'ConnectTimeout=10']
        self.assertEqual(remote.ssh_argv('kang@office-pc', command='CMD'), base + ['kang@office-pc', 'CMD'])
        self.assertEqual(remote.ssh_argv('kang@office-pc', 2222, 'C:/k/id', 'CMD'),
                         base[:1] + ['-p', '2222', '-i', 'C:/k/id'] + base[1:] + ['kang@office-pc', 'CMD'])

    def test_ssh_argv_without_batch(self):
        # batch=False：不带 BatchMode=yes（要密码的场合），主机检查与超时两项照带
        argv = remote.ssh_argv('kang@office-pc', command='CMD', batch=False)
        self.assertNotIn('BatchMode=yes', argv)
        self.assertIn('StrictHostKeyChecking=yes', argv)
        self.assertIn('ConnectTimeout=10', argv)

    def test_run_ssh_passes_stdin_and_decodes(self):
        fake = mock.Mock(returncode=0, stdout=b'{"ok": true}\n', stderr=b'')
        with mock.patch('subprocess.run', return_value=fake) as run:
            self.assertEqual(remote.run_ssh('h', command='CMD', stdin=b'x', timeout=3.0),
                             (0, '{"ok": true}\n', ''))
        self.assertEqual((run.call_args.kwargs['input'], run.call_args.kwargs['timeout']),
                         (b'x', 3.0))

    def test_run_ssh_timeout_becomes_ssh_error(self):
        with mock.patch('subprocess.run',
                        side_effect=subprocess.TimeoutExpired('ssh', 0.5)):
            with self.assertRaisesRegex(remote.SshError, '超时'):
                remote.run_ssh('h', command='CMD', timeout=0.5)

    def test_run_ssh_suppresses_console_window(self):
        # 真机全链路钉子：同步线程跑在无控制台的 router（DETACHED_PROCESS）里，从它
        # 里面起的每条 ssh 若不带 CREATE_NO_WINDOW，Windows 会给每条 ssh 配一个新的
        # 控制台窗口——同步活跃期每 3 秒一轮、一轮一弹。界面进程（有控制台）里起的
        # ssh 本来就继承控制台不闪窗，带上这个标志也无妨
        fake = mock.Mock(returncode=0, stdout=b'', stderr=b'')
        with mock.patch('subprocess.run', return_value=fake) as run:
            remote.run_ssh('h', command='CMD')
        self.assertTrue(run.call_args.kwargs.get('creationflags', 0)
                        & subprocess.CREATE_NO_WINDOW)

    def test_decode_remote_falls_back_to_ansi_codepage(self):
        # 真机钉子：对面上 cmd／PowerShell 的报错按系统代码页（中文 Windows 是 GBK）
        # 编码，UTF-8 严格解不出时按本机 ANSI 代码页解，界面上的失败原因才读得懂
        self.assertIn('拒绝访问',
                      remote._decode_remote(b'\xbe\xdc\xbe\xf8\xb7\xc3\xce\xca\xa1\xa3'))
        self.assertEqual(remote._decode_remote('中文 ok'.encode('utf-8')), '中文 ok')

    def test_test_login(self):
        with mock.patch('link.remote.run_ssh', return_value=(0, 'LINK_OK', '')):
            self.assertTrue(remote.test_login('kang@office-pc'))
        with mock.patch('link.remote.run_ssh', return_value=(255, '', 'Permission denied')):
            self.assertFalse(remote.test_login('kang@office-pc'))

    def test_encoded_ps_is_utf16le_base64(self):
        self.assertEqual(base64.b64decode(remote.encoded_ps('Write-Output 1')).decode('utf-16-le'),
                         'Write-Output 1')

    def test_probe_script_is_ascii_and_searches_bundled_path_registry(self):
        script = remote.PROBE_SCRIPT
        self.assertTrue(script.isascii())
        # 第一行先关掉 PowerShell 首次启动模块的进度记录（CLIXML 噪音）
        self.assertEqual(script.splitlines()[0], "$ProgressPreference = 'SilentlyContinue'")
        # 找解释器的顺序：自带便携版 → PATH 上的 py/python/python3 → 注册表（含 32 位视图）
        pos = -1
        for needle in ('.link_anything\\python\\python.exe', 'Get-Command py',
                       'SOFTWARE\\Python\\PythonCore', 'WOW6432Node\\Python\\PythonCore'):
            found = script.index(needle)
            self.assertGreater(found, pos, needle)
            pos = found
        # sshd 会话里输出默认按系统代码页编码，脚本里把两处都定成 UTF-8
        self.assertIn('[Console]::OutputEncoding', script)
        self.assertIn('PYTHONIOENCODING', script)

    def test_probe_python_code_has_no_inner_double_quotes(self):
        # PowerShell 5.1 给原生命令传参不转义内层双引号：传给 python 的代码里只能用单引号
        code_line = next(line for line in remote.PROBE_SCRIPT.splitlines()
                         if line.startswith('$code = '))
        self.assertEqual(code_line,
                         "$code = \"import sys;print(sys.executable);print('%d.%d' % sys.version_info[:2])\"")

    def test_parse_probe(self):
        out = ('LINK_PROBE computer=OFFICE-PC\n'
               'LINK_PROBE userprofile=C:/Users/kang\n'
               'LINK_PROBE python=C:/py/python.exe\n'
               'LINK_PROBE pyver=3.12.9\n'
               'LINK_PROBE config=C:/Users/kang/.zcode/cli/config.json\n')
        self.assertEqual(remote.parse_probe(out), {
            'computer': 'OFFICE-PC', 'userprofile': 'C:/Users/kang',
            'python': 'C:/py/python.exe', 'pyver': '3.12.9',
            'config': 'C:/Users/kang/.zcode/cli/config.json'})

    def test_probe_failures(self):
        # R41（真机预演抓到的缺陷）：对面没有 Python 时探测不抛错——原样返回解析结果
        # （python 是空串、没有 pyver 行），由调用方（ensure_python）送便携版；抛错会把
        # run_create／install_remote 拦在「连接」那一步，送便携版永远走不到
        no_py = ('LINK_PROBE computer=OFFICE-PC\nLINK_PROBE userprofile=C:/u\n'
                 'LINK_PROBE python=\nLINK_PROBE config=C:/u/.zcode/cli/config.json\n')
        with mock.patch('link.remote.run_ssh', return_value=(0, no_py, '')):
            info = remote.probe('kang@office-pc')
        self.assertEqual(info, {'computer': 'OFFICE-PC', 'userprofile': 'C:/u', 'python': '',
                                'config': 'C:/u/.zcode/cli/config.json'})
        no_cfg = ('LINK_PROBE computer=OFFICE-PC\nLINK_PROBE userprofile=C:/u\n'
                  'LINK_PROBE python=C:/py/python.exe\nLINK_PROBE pyver=3.12.9\nLINK_PROBE config=\n')
        with mock.patch('link.remote.run_ssh', return_value=(0, no_cfg, '')):
            with self.assertRaisesRegex(remote.SshError, '没找到 ZCode 的配置文件'):
                remote.probe('kang@office-pc')

    def test_probe_ssh_failure_uses_stderr_first_line(self):
        # ssh 本身失败（退出码非 0，或一行 LINK_PROBE 都没有）：SshError 带 stderr 首行，
        # stderr 空给「对面没有回应」
        refused = 'ssh: connect to host office-pc port 22: Connection refused'
        with mock.patch('link.remote.run_ssh', return_value=(255, '', refused + '\r\n')):
            with self.assertRaisesRegex(remote.SshError, 'Connection refused'):
                remote.probe('kang@office-pc')
        with mock.patch('link.remote.run_ssh', return_value=(255, '', '')):
            with self.assertRaisesRegex(remote.SshError, '对面没有回应'):
                remote.probe('kang@office-pc')
        with mock.patch('link.remote.run_ssh', return_value=(0, 'junk', 'x')):
            with self.assertRaisesRegex(remote.SshError, '^x$'):
                remote.probe('kang@office-pc')

    def test_clean_stderr_skips_clixml_and_blanks(self):
        # 真机形状：开头空行，一段 PowerShell 的 CLIXML 进度噪音（<Objs … </Objs>），
        # 之后才是 ssh 自己的那行人话
        denied = 'corp\\x@1.2.3.4: Permission denied (publickey,password).'
        noisy = ('\n\n<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/maml/2004/04">\n'
                 '<Obj S="progress" RefId="0">\n<TN><T>System.Management.Automation.PSObject</T></TN>\n'
                 '</Objs>\n' + denied)
        self.assertEqual(remote.clean_stderr(noisy), denied)
        self.assertEqual(remote.clean_stderr('\n<Objs Version="1.1.0.1" xmlns="x">\nnoise\n</Objs>\n'), '')
        self.assertEqual(remote.clean_stderr('  \nfirst\nsecond'), 'first')

    def test_probe_failure_uses_clean_stderr_line(self):
        # ssh 失败且 stderr 以 CLIXML 噪音开头：SshError 带的是后面那行人话，不是噪音
        err = ('<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/maml/2004/04">\n'
               'x\n</Objs>\n'
               'ssh: connect to host x port 22: Connection refused')
        with mock.patch('link.remote.run_ssh', return_value=(255, '', err)):
            with self.assertRaisesRegex(remote.SshError,
                                        '^ssh: connect to host x port 22: Connection refused$'):
                remote.probe('h')

    def test_key_deploy_script_is_ascii_and_marks_result(self):
        script = remote.KEY_DEPLOY_SCRIPT.format(pubkey='ssh-ed25519 AAAA link')
        self.assertTrue(script.isascii())
        # 第一行先关掉 PowerShell 首次启动模块的进度记录（CLIXML 噪音）
        self.assertEqual(script.splitlines()[0], "$ProgressPreference = 'SilentlyContinue'")
        for needle in ('ssh-ed25519 AAAA link', 'authorized_keys', 'administrators_authorized_keys',
                       'icacls', 'LINK_KEY_OK', 'LINK_KEY_FAIL'):
            self.assertIn(needle, script)
        # F2：既有 authorized_keys 非空且不以换行结尾时先补一个——不然新公钥粘到
        # 最后一行上，两行同时失效，脚本却照样打 LINK_KEY_OK
        self.assertIn('$userText.Length -gt 0 -and -not $userText.EndsWith("`n")', script)
        self.assertIn("Add-Content -Path $userKey -Value '' -Encoding ascii", script)
        self.assertIn('$adminText.Length -gt 0 -and -not $adminText.EndsWith("`n")', script)
        self.assertIn("Add-Content -Path $adminKey -Value '' -Encoding ascii", script)

    def test_pop_key_deploy_opens_new_console_without_pubkey_auth(self):
        with mock.patch('subprocess.Popen') as popen:
            remote.pop_key_deploy('kang@office-pc', None, 'ssh-ed25519 AAAA', 'OFFICE-PC')
        argv = popen.call_args.args[0]
        self.assertEqual(argv[:2], [remote.COMSPEC, '/k'])
        for flag in ('PubkeyAuthentication=no', 'PreferredAuthentications=keyboard-interactive,password',
                     'NumberOfPasswordPrompts=3', 'StrictHostKeyChecking=ask'):
            self.assertIn(flag, argv)
        self.assertTrue(popen.call_args.kwargs['creationflags'] & subprocess.CREATE_NEW_CONSOLE)
        self.assertIn('powershell -NoProfile -EncodedCommand', ' '.join(argv))
        self.assertIn('ssh-ed25519 AAAA', remote.KEY_DEPLOY_SCRIPT.format(pubkey='ssh-ed25519 AAAA'))
        # T4 评审钉子：标题走 cmd 的 title、与 ssh 用 & 串接（都是单独的 argv 元素）；
        # 远端命令是单个 argv 元素（带空格的整串，不能被拆散）
        self.assertIn('title', argv)
        self.assertIn('&', argv)
        command = 'powershell -NoProfile -EncodedCommand ' + remote.encoded_ps(
            remote.KEY_DEPLOY_SCRIPT.format(pubkey='ssh-ed25519 AAAA'))
        self.assertEqual(argv[-1], command)

    def test_pop_key_deploy_title_is_fixed_and_pubkey_escaped(self):
        # F1：标题固定「link：部署公钥」，不再拼 host（host 曾被拼进标题、随后进 cmd 的
        # 命令行，& 一类元字符不加引号会把命令行撕开）；
        # F2：公钥注释允许撇号（ssh-keygen -C），模板里的值要过 _ps_quote——不然脚本里
        # 的单引号字符串被撕开
        with mock.patch('subprocess.Popen') as popen:
            remote.pop_key_deploy('kang@office-pc', None, "ssh-ed25519 AAAA O'Brien",
                                  'link：部署公钥')
        argv = popen.call_args.args[0]
        self.assertEqual(argv[2:4], ['title', 'link：部署公钥'])
        script = _decode_ps(argv[-1])
        self.assertIn("$line = 'ssh-ed25519 AAAA O''Brien'", script)
        self.assertTrue(script.isascii())


class TestSshKeys(unittest.TestCase):
    """本机 ~/.ssh 的三个读法／生成（pubkey_choices／read_pubkey／new_key）：
    ssh_dir 一律 patch 到临时目录，绝不读、绝不写真实的 ~/.ssh（里面有密钥类文件）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ssh = Path(self._tmp.name) / '.ssh'
        self.ssh.mkdir(parents=True)
        patcher = mock.patch('link.remote.ssh_dir', return_value=self.ssh)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_pubkey_choices(self):
        (self.ssh / 'id_ed25519.pub').write_text('ssh-ed25519 AAAA kang@pc\n', encoding='utf-8')
        (self.ssh / 'id_rsa.pub').write_text('ssh-rsa BBBB kang@pc\n', encoding='utf-8')
        (self.ssh / 'readme').write_text('x', encoding='utf-8')
        self.assertEqual(remote.pubkey_choices(), ['id_ed25519', 'id_rsa'])

    def test_read_pubkey(self):
        (self.ssh / 'id_ed25519.pub').write_text('ssh-ed25519 AAAA kang@pc\n', encoding='utf-8')
        self.assertEqual(remote.read_pubkey('id_ed25519'), 'ssh-ed25519 AAAA kang@pc')

    def test_read_pubkey_rejects_a_malformed_file(self):
        # F2：不成形的公钥（空文件、只有一个词、认不出的类型、第二段带撇号或空白）
        # 报 SshError——它会被拼进部署公钥的脚本，撕开模板里的单引号字符串
        for text in ('', '只有一个词', 'not-a-type AAAABBBB', 'ssh ed25519 AAAABBBB',
                     "ssh-ed25519 AAA'A", '-----BEGIN ', 'ssh-ed25519'):
            (self.ssh / 'id_ed25519.pub').write_text(text + '\n', encoding='utf-8')
            with self.subTest(text=text), self.assertRaisesRegex(
                    remote.SshError, '公钥文件不成形：id_ed25519.pub'):
                remote.read_pubkey('id_ed25519')
        # 正常形状（密钥类型＋base64＋任意的注释）照旧读得到
        (self.ssh / 'id_ed25519.pub').write_text(
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA kang@pc\n", encoding='utf-8')
        self.assertTrue(remote.read_pubkey('id_ed25519').startswith('ssh-ed25519 AAAAC3'))

    def test_new_key(self):
        with mock.patch('subprocess.run', return_value=mock.Mock(returncode=0)) as run:
            self.assertEqual(remote.new_key(), 'link_ed25519')
            self.assertEqual(run.call_args.args[0],
                             ['ssh-keygen', '-t', 'ed25519', '-N', '', '-f', str(self.ssh / 'link_ed25519')])
            # 已存在就复用，不再生成
            (self.ssh / 'link_ed25519').write_text('PRIVATE', encoding='utf-8')
            run.reset_mock()
            self.assertEqual(remote.new_key(), 'link_ed25519')
            run.assert_not_called()

    def test_new_key_ssh_keygen_failure(self):
        # T4 评审钉子：ssh-keygen 退出码非 0 不能装作生成成功
        with mock.patch('subprocess.run', return_value=mock.Mock(returncode=3)):
            with self.assertRaisesRegex(RuntimeError, '生成密钥失败：ssh-keygen 退出码 3'):
                remote.new_key()


# ---- 对面安装：探环境的结果样例与假 ssh 已搬到 tests/fakessh.py（三处共用）----

class TestFileServer(unittest.TestCase):
    """FileServer：只给 add 进来的文件，路径不认识一律 404；退出 with 端口关掉。
    只连 127.0.0.1。"""

    def test_serves_only_its_own_paths_then_closes(self):
        with remote.FileServer() as fs:
            fs.add('link-code.zip', b'PK-zip-bytes')
            path = fs.url_path('link-code.zip')
            self.assertRegex(path, r'\A/[^/]+/link-code\.zip\Z')
            with _OPENER.open('http://127.0.0.1:%s%s' % (fs.port, path),
                              timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.read(), b'PK-zip-bytes')
            base = 'http://127.0.0.1:%s' % fs.port
            for bad in (base + '/', base + '/nope', base + '/link-code.zip',
                        base + path.replace('link-code.zip', 'other.zip')):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    _OPENER.open(bad, timeout=5)
                self.assertEqual(ctx.exception.code, 404)
            port = fs.port
        # 退出 with：服务停了，端口真的关掉
        s = socket.socket()
        self.assertRaises(OSError, s.connect, ('127.0.0.1', port))
        s.close()

    def test_get_on_a_receive_only_name_is_404(self):
        # 只在收（_recvs，PUT 还没到）的名下 GET：404，而不是 KeyError 炸出 500／断连
        with remote.FileServer() as fs:
            with tempfile.TemporaryDirectory() as dest:
                fs.receive('upload.bin', dest, expected_size=None)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    _OPENER.open('http://127.0.0.1:%s%s' % (fs.port, fs.url_path('upload.bin')), timeout=5)
                self.assertEqual(ctx.exception.code, 404)


class TestTunnel(unittest.TestCase):
    """反向隧道：tunnel_argv 的形状与 fetch_file 的几条路。远端一律 mock，
    「隧道取文件 → 哈希核对」这条链由 fake 真去 FileServer 取字节来验证。"""

    def test_tunnel_argv_puts_forwarding_options_before_host(self):
        base = [remote.ssh_exe(), '-p', '2222', '-i', 'C:/k/id', '-o', 'BatchMode=yes',
                '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=10']
        argv = remote.tunnel_argv('kang@office-pc', 2222, 'C:/k/id',
                                  remote_port=20001, center_port=5001, command='CMD')
        self.assertEqual(argv, base + ['-o', 'ExitOnForwardFailure=yes',
                                       '-R', '127.0.0.1:20001:127.0.0.1:5001',
                                       'kang@office-pc', 'CMD'])

    def test_run_tunnel_ssh_suppresses_console_window(self):
        # 同 test_run_ssh_suppresses_console_window：同步的每一轮走的就是这条带反向
        # 隧道的 ssh，从无控制台的 router 里起，一样不能闪控制台窗口
        fake = mock.Mock(returncode=0, stdout=b'', stderr=b'')
        with mock.patch('subprocess.run', return_value=fake) as run:
            remote.run_tunnel_ssh('h', remote_port=20001, center_port=5001, command='CMD')
        self.assertTrue(run.call_args.kwargs.get('creationflags', 0)
                        & subprocess.CREATE_NO_WINDOW)

    def test_fetch_file_serves_bytes_over_tunnel_and_returns_port(self):
        data = b'code zip bytes'
        seen = {}

        def fake(host, port=None, key=None, *, remote_port, center_port,
                 command=None, timeout=20.0):
            seen['remote_port'], seen['center_port'] = remote_port, center_port
            m = re.search(r'http://127\.0\.0\.1:(\d+)/([A-Za-z0-9_-]+/[A-Za-z0-9_.-]+)',
                          command)
            seen['url'] = m.group(0)
            # URL 里的端口是对面的上端口；本机测试按 center_port 直连中心这头的 FileServer
            with _OPENER.open('http://127.0.0.1:%s/%s' % (center_port, m.group(2)),
                              timeout=5) as resp:
                got = resp.read()
            return 0, 'LINK_SHA ' + hashlib.sha256(got).hexdigest() + '\n', ''

        with mock.patch('link.remote.run_ssh', return_value=(0, '', '')), \
                mock.patch('link.remote.run_tunnel_ssh', fake):
            got = remote.fetch_file('kang@office-pc', name='link-code.zip', data=data,
                                    dest='C:/Users/kang/.link_anything/link-code.zip')
        self.assertEqual(got, 20000 + zlib.crc32('link-code.zip'.encode('utf-8')) % 20000)
        self.assertEqual(seen['remote_port'], got)
        # 命令里的 URL 指的是对面的上端口（真机上隧道把它转回中心那一头）
        self.assertIn('127.0.0.1:%s/' % seen['remote_port'], seen['url'])

    def test_fetch_file_with_python_runs_py_fetch_code(self):
        seen = {}

        def fake(host, port=None, key=None, *, remote_port, center_port,
                 command=None, timeout=20.0):
            seen['command'] = command
            m = re.search(r'http://127\.0\.0\.1:\d+/([A-Za-z0-9_-]+/[A-Za-z0-9_.-]+)',
                          command)
            with _OPENER.open('http://127.0.0.1:%s/%s' % (center_port, m.group(1)),
                              timeout=5) as resp:
                got = resp.read()
            return 0, hashlib.sha256(got).hexdigest() + '\n', ''  # 对面 python：裸哈希

        with mock.patch('link.remote.run_ssh') as rs, \
                mock.patch('link.remote.run_tunnel_ssh', fake):
            got = remote.fetch_file('h', name='link-code.zip', data=b'zz',
                                    dest='C:/Users/kang/.link_anything/link-code.zip',
                                    python='C:/py/python.exe')
        self.assertEqual(got, 20000 + zlib.crc32('link-code.zip'.encode('utf-8')) % 20000)
        cmd = seen['command']
        m = re.search(r'http://127\.0\.0\.1:\d+/[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+', cmd)
        # 命令形状正是 quote_cmd([python, '-c', PY_FETCH_CODE % 缺省超时, url, dest])
        self.assertEqual(cmd, remote.quote_cmd(['C:/py/python.exe', '-c',
                                                remote.PY_FETCH_CODE % 120, m.group(0),
                                                'C:/Users/kang/.link_anything/link-code.zip']))
        # 钉住禁系统代理：内网机器的代理例外名单不放 127.*，不禁会被发去代理
        self.assertIn('ProxyHandler({})', remote.PY_FETCH_CODE)
        self.assertNotIn('"', remote.PY_FETCH_CODE)  # 代码过 cmd 这条路，内层不能有双引号
        rs.assert_not_called()  # 有 python 不用先建目录（下载代码自己建）

    def test_fetch_file_injects_timeout_into_py_fetch_code(self):
        # Task 6 评审 Minor：PY_FETCH_CODE 的下载超时按 fetch_file 的 timeout 形参注入，
        # 不是写死的 120
        seen = {}

        def fake(host, port=None, key=None, *, remote_port, center_port,
                 command=None, timeout=20.0):
            seen['command'] = command
            return 0, hashlib.sha256(b'x').hexdigest() + '\n', ''

        with mock.patch('link.remote.run_ssh', return_value=(0, '', '')), \
                mock.patch('link.remote.run_tunnel_ssh', fake):
            remote.fetch_file('h', name='n.zip', data=b'x', dest='C:/u/n.zip',
                              python='C:/py/python.exe', timeout=55)
        self.assertIn('timeout=55', seen['command'])

    def test_fetch_file_without_python_checks_mkdir_exit_code(self):
        # Task 6 评审 Minor：先建目录那条 run_ssh 的退出码要核（非 0 抛 SshError），
        # 不能默默往下走让下载死在缺目录上
        with mock.patch('link.remote.run_ssh', return_value=(1, '', 'boom')), \
                mock.patch('link.remote.run_tunnel_ssh') as rt:
            with self.assertRaisesRegex(remote.SshError, '建目录失败：boom'):
                remote.fetch_file('h', name='n.zip', data=b'x', dest='C:/u/n.zip')
        rt.assert_not_called()

    def test_fetch_file_without_python_uses_curl_and_makes_dir(self):
        captured = {}

        def fake(host, port=None, key=None, *, remote_port, center_port,
                 command=None, timeout=20.0):
            captured['command'] = command
            m = re.search(r'http://127\.0\.0\.1:\d+/([A-Za-z0-9_-]+/[A-Za-z0-9_.-]+)',
                          command)
            with _OPENER.open('http://127.0.0.1:%s/%s' % (center_port, m.group(1)),
                              timeout=5) as resp:
                got = resp.read()
            return 0, 'LINK_SHA ' + hashlib.sha256(got).hexdigest() + '\n', ''

        with mock.patch('link.remote.run_ssh', return_value=(0, '', '')) as rs, \
                mock.patch('link.remote.run_tunnel_ssh', fake):
            got = remote.fetch_file('h', name='n.zip', data=b'x',
                                    dest='C:/Users/kang/.link_anything/n.zip')
        self.assertEqual(got, 20000 + zlib.crc32('n.zip'.encode('utf-8')) % 20000)
        cmd = captured['command']
        # curl.exe 下载（WebClient／IWR／certutil 在对面被安全软件掐掉），成功才报哈希
        self.assertTrue(cmd.startswith('curl.exe '))
        self.assertNotIn('Net.WebClient', cmd)
        self.assertIn('--max-time 120', cmd)
        self.assertIn('"C:/Users/kang/.link_anything/n.zip"', cmd)
        self.assertIn('http://127.0.0.1:', cmd)
        sha_script = base64.b64decode(
            cmd.split('EncodedCommand ')[-1].split()[-1]).decode('utf-16-le')
        self.assertIn('Get-FileHash -LiteralPath', sha_script)  # 哈希用纯 cmdlet
        # 下载前先用一条编码 PowerShell 建上级目录（不用 Split-Path）
        self.assertEqual(rs.call_count, 1)
        mkdir = _decode_ps(rs.call_args.args[-1])
        self.assertIn("[IO.Directory]::CreateDirectory('C:/Users/kang/.link_anything')", mkdir)
        self.assertNotIn('Split-Path', mkdir)

    def test_fetch_file_short_or_absent_sha_is_incomplete(self):
        with mock.patch('link.remote.run_ssh', return_value=(0, '', '')), \
                mock.patch('link.remote.run_tunnel_ssh',
                           return_value=(0, 'LINK_SHA ' + 'ab' * 32 + '\n', '')):
            with self.assertRaisesRegex(remote.SshError, '对面收到的文件不完整：link-code.zip'):
                remote.fetch_file('h', name='link-code.zip', data=b'x', dest='C:/u/x.zip')
        with mock.patch('link.remote.run_ssh', return_value=(0, '', '')), \
                mock.patch('link.remote.run_tunnel_ssh', return_value=(0, 'nothing\n', '')):
            with self.assertRaisesRegex(remote.SshError, '对面收到的文件不完整：n.zip'):
                remote.fetch_file('h', name='n.zip', data=b'x', dest='d')

    def test_fetch_file_retries_next_port_when_forwarding_failed(self):
        calls = []

        def fake(host, port=None, key=None, *, remote_port, center_port,
                 command=None, timeout=20.0):
            calls.append(remote_port)
            self.assertIn('http://127.0.0.1:', command)
            if remote_port == 20005:
                return 0, '', 'packet_write_wait: port forwarding failed\r\n'
            return 0, 'LINK_SHA ' + hashlib.sha256(b'x').hexdigest() + '\n', ''

        with mock.patch('link.remote.run_ssh', return_value=(0, '', '')), \
                mock.patch('link.remote.run_tunnel_ssh', fake):
            got = remote.fetch_file('h', name='n.zip', data=b'x', dest='d', remote_port=20005)
        self.assertEqual(calls, [20005, 20006])
        self.assertEqual(got, 20006)
        # 换了端口还不行：报端口被占（用原来的端口号）
        def busy(host, port=None, key=None, *, remote_port, center_port,
                 command=None, timeout=20.0):
            return 0, '', 'forwarding failed'
        with mock.patch('link.remote.run_ssh', return_value=(0, '', '')), \
                mock.patch('link.remote.run_tunnel_ssh', busy):
            with self.assertRaisesRegex(remote.SshError, '对面的端口 20005 被占用'):
                remote.fetch_file('h', name='n.zip', data=b'x', dest='d', remote_port=20005)

    def test_fetch_file_ssh_failure_reports_stderr_first_line(self):
        with mock.patch('link.remote.run_ssh', return_value=(0, '', '')), \
                mock.patch('link.remote.run_tunnel_ssh', return_value=(255, '', 'boom\r\n')):
            with self.assertRaisesRegex(remote.SshError, '^boom$'):
                remote.fetch_file('h', name='n.zip', data=b'x', dest='d')
        with mock.patch('link.remote.run_ssh', return_value=(0, '', '')), \
                mock.patch('link.remote.run_tunnel_ssh', return_value=(255, '', '')):
            with self.assertRaisesRegex(remote.SshError, '对面取文件失败：n.zip'):
                remote.fetch_file('h', name='n.zip', data=b'x', dest='d')


class TestEnsurePython(_Home):
    """ensure_python：对面没 Python 时送本机 vendor/ 里的官方便携版。"""

    def setUp(self):
        super().setUp()
        self.store = Store(self.tmp / 'data')

    def _put_vendor(self, blob=b'fake embed zip bytes'):
        vendor = self.home / 'vendor'
        vendor.mkdir(parents=True, exist_ok=True)
        (vendor / remote.BUNDLED_PYTHON['file']).write_bytes(blob)
        return blob

    def test_python_present_returns_info_as_is(self):
        # Task 6 评审 Minor：返回的是新字典（调用方回填字段不能改到调用者的那份）
        info = dict(remote.parse_probe(PROBE_OK))
        with mock.patch('link.remote.run_ssh') as rs, \
                mock.patch('link.remote.run_tunnel_ssh') as rt:
            out = remote.ensure_python(self.store, 'OFFICE-PC', host='h', info=info)
        self.assertEqual(out, info)
        self.assertIsNot(out, info)
        rs.assert_not_called()
        rt.assert_not_called()

    def test_sends_portable_python_when_remote_has_none(self):
        info = dict(remote.parse_probe(PROBE_OK), python='')
        blob = self._put_vendor()
        fake = _FakeSsh()
        with mock.patch.dict(remote.BUNDLED_PYTHON,
                             {'sha256': hashlib.sha256(blob).hexdigest()}), \
                mock.patch('link.remote.run_ssh', fake), \
                mock.patch('link.remote.run_tunnel_ssh', fake):
            out = remote.ensure_python(self.store, 'OFFICE-PC',
                                       host='kang@office-pc', info=info)
        self.assertEqual([c[0] for c in fake.calls],
                         ['mkdir', 'fetch', 'py-unzip', 'pyver'])  # 对面没 Python：先建目录再 curl
        self.assertEqual(fake.fetched[0][1], blob)  # fetch 那步真从 FileServer 取回了字节
        self.assertEqual(out['python'], 'C:/Users/kang/.link_anything/python/python.exe')
        self.assertEqual(out['pyver'], '3.12')
        self.assertEqual(info['python'], '')  # 传入的 info 不被改

    def test_unzip_python_script_escapes_an_apostrophe_user_dir(self):
        # F2：C:/Users/O'Brien 是合法的用户目录——解便携版的模板值不过 _ps_quote 会把
        # 脚本里的单引号字符串撕开（安装／部署公钥必败）
        blob = self._put_vendor()
        fake = _RecordingSsh()
        with mock.patch.dict(remote.BUNDLED_PYTHON,
                             {'sha256': hashlib.sha256(blob).hexdigest()}), \
                mock.patch('link.remote.run_ssh', fake), \
                mock.patch('link.remote.run_tunnel_ssh', fake):
            remote.ensure_python(self.store, 'OFFICE-PC',
                                 info={'userprofile': "C:/Users/O'Brien", 'python': '',
                                       'config': 'C:/c.json'})
        scripts = [_decode_ps(c) for c in fake.seen if 'EncodedCommand' in c]
        [unzip] = [s for s in scripts if 'LINK_PY_OK' in s]
        self.assertIn("-LiteralPath 'C:/Users/O''Brien/.link_anything/"
                      + remote.BUNDLED_PYTHON['file'] + "'", unzip)
        self.assertIn("-DestinationPath 'C:/Users/O''Brien/.link_anything/python'", unzip)

    def test_version_probe_code_has_no_inner_double_quotes(self):
        # 真机钉子：cmd 这条路上 C 运行库解析命令行会吃参数内层的双引号，-c 的代码
        # 只能用单引号（PowerShell 5.1 那个坑在 cmd 这条路同样存在）
        info = dict(remote.parse_probe(PROBE_OK), python='')
        blob = self._put_vendor()
        with mock.patch.dict(remote.BUNDLED_PYTHON,
                             {'sha256': hashlib.sha256(blob).hexdigest()}), \
                mock.patch('link.remote.run_tunnel_ssh',
                           return_value=(0, 'LINK_SHA ' + hashlib.sha256(blob).hexdigest()
                                         + '\n', '')), \
                mock.patch('link.remote.run_ssh',
                           side_effect=[(0, '', ''), (0, 'LINK_PY_OK\n', ''),
                                        (0, '3.12\n', '')]) as rs:
            out = remote.ensure_python(self.store, 'OFFICE-PC', host='h', info=info)
        self.assertEqual(out['pyver'], '3.12')
        probe_cmd = rs.call_args_list[-1].args[-1]  # 最后一次 run_ssh 是版本探测
        code = probe_cmd.split('-c', 1)[1].strip()
        self.assertEqual((code[0], code[-1]), ('"', '"'))  # quote_cmd 给代码加的一对引号
        self.assertNotIn('"', code[1:-1])                  # 代码内部不得再出现双引号
        self.assertIn("import sys;print('%d.%d' % sys.version_info[:2])", code)

    def test_no_usable_local_package_errors_with_url_and_sends_nothing(self):
        info = dict(remote.parse_probe(PROBE_OK), python='')
        url = re.escape(remote.BUNDLED_PYTHON['url'])
        with mock.patch('link.remote.run_ssh') as rs, \
                mock.patch('link.remote.run_tunnel_ssh') as rt:
            with self.assertRaisesRegex(remote.SshError, url):
                remote.ensure_python(self.store, 'OFFICE-PC', host='h', info=info)
            # 本机有包但哈希不对：同样报错，同样什么都不送
            self._put_vendor(b'corrupted bytes')
            with self.assertRaisesRegex(remote.SshError, url):
                remote.ensure_python(self.store, 'OFFICE-PC', host='h', info=info)
            rs.assert_not_called()
            rt.assert_not_called()

    def test_portable_python_that_wont_unzip_or_run(self):
        info = dict(remote.parse_probe(PROBE_OK), python='')
        blob = self._put_vendor()
        sha = hashlib.sha256(blob).hexdigest()
        with mock.patch.dict(remote.BUNDLED_PYTHON, {'sha256': sha}), \
                mock.patch('link.remote.run_tunnel_ssh',
                           return_value=(0, 'LINK_SHA ' + sha + '\n', '')):
            with mock.patch('link.remote.run_ssh',
                            return_value=(0, 'LINK_PY_FAIL boom\n', '')):
                with self.assertRaisesRegex(remote.SshError, '对面解不开便携版 Python'):
                    remote.ensure_python(self.store, 'OFFICE-PC', host='h', info=info)
            # run_ssh 的第一次是建目录（回执空），之后才是解包与版本探测
            with mock.patch('link.remote.run_ssh',
                            side_effect=[(0, '', ''), (0, 'LINK_PY_OK\n', ''), (1, '', 'x')]):
                with self.assertRaisesRegex(remote.SshError, '对面的便携版 Python 跑不起来'):
                    remote.ensure_python(self.store, 'OFFICE-PC', host='h', info=info)
            with mock.patch('link.remote.run_ssh',
                            side_effect=[(0, '', ''), (0, 'LINK_PY_OK\n', ''), (0, 'abc\n', '')]):
                with self.assertRaisesRegex(remote.SshError, '对面的便携版 Python 跑不起来'):
                    remote.ensure_python(self.store, 'OFFICE-PC', host='h', info=info)


class TestInstallRemote(_Home):
    """对面安装与卸载：install_remote 的完整序列（探 → 送便携版 → 取代码包 → 解 →
    两份 JSON → hooks on → sync-probe → ready）与机器记录的落字段。"""

    def setUp(self):
        super().setUp()
        self.store = Store(self.tmp / 'data')
        patcher = mock.patch('link.ops.this_machine', return_value='ZHUANZ')
        patcher.start()
        self.addCleanup(patcher.stop)

    def _patched(self, fake):
        return (mock.patch('link.remote.run_ssh', fake),
                mock.patch('link.remote.run_tunnel_ssh', fake))

    def test_zip_has_code_but_no_bytecode(self):
        names = zipfile.ZipFile(io.BytesIO(remote.zip_link_dir())).namelist()
        self.assertIn('link/cli.py', names)
        self.assertIn('link/static/index.html', names)
        self.assertFalse([n for n in names if '__pycache__' in n or n.endswith('.pyc')])
        # 两次打包字节一致（条目时间戳固定）：对面的哈希核对才立得住
        self.assertEqual(remote.zip_link_dir(), remote.zip_link_dir())

    def test_unzip_scripts_stop_inside_try(self):
        # 真机钉子：Expand-Archive 在 PowerShell 5.1 报非终止性错误，try/catch 接不住
        # ——try 块里先把 $ErrorActionPreference 定成 Stop，失败才会走 catch
        for script in (remote.UNZIP_SCRIPT, remote.UNZIP_PYTHON_SCRIPT):
            lines = script.splitlines()
            self.assertEqual(lines[lines.index('try {{') + 1],
                             "    $ErrorActionPreference = 'Stop'")

    def test_fake_ssh_rejects_bare_powershell_constructs(self):
        # Task 6 评审 Minor：裸 PowerShell 守卫扩到 Expand-Archive／WriteAllText／
        # Get-FileHash——这些脚本必须经 -EncodedCommand 发送（不依赖对面的代码页）
        fake = _FakeSsh()
        for cmd in ('powershell -Command Expand-Archive -Path a -DestinationPath b',
                    'powershell -Command [IO.File]::WriteAllText("a", "b")',
                    'powershell -Command (Get-FileHash -Path a).Hash',
                    "powershell -Command $ProgressPreference = 'SilentlyContinue'"):
            with self.assertRaises(AssertionError):
                fake('h', command=cmd)

    def test_fetch_file_gets_python_for_code_but_not_for_portable(self):
        # 送代码包时 ensure_python 已保证有 Python → fetch_file 带 python=；送便携版
        # Python 包本身时对面还没有 Python → 不带（走 curl 那条）
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        blob = b'fake embed zip bytes'
        vendor = self.home / 'vendor'
        vendor.mkdir(parents=True)
        (vendor / remote.BUNDLED_PYTHON['file']).write_bytes(blob)
        info = dict(remote.parse_probe(PROBE_OK), python='')
        calls = []

        def rec(*args, **kwargs):
            calls.append(kwargs.get('python'))
            return 20001

        fake = _FakeSsh()
        with mock.patch.dict(remote.BUNDLED_PYTHON,
                             {'sha256': hashlib.sha256(blob).hexdigest()}), \
                mock.patch('link.remote.fetch_file', side_effect=rec), \
                mock.patch('link.remote.run_ssh', fake), \
                mock.patch('link.remote.run_tunnel_ssh', fake):
            rec_result = remote.install_remote(self.store, 'OFFICE-PC',
                                               host='kang@office-pc', info=info)
        self.assertEqual(calls, [None, 'C:/Users/kang/.link_anything/python/python.exe'])
        self.assertEqual((rec_result['python'], rec_result['python_version'],
                          rec_result['phase']),
                         ('C:/Users/kang/.link_anything/python/python.exe', '3.12', 'ready'))

    def test_sync_command(self):
        self.assertEqual(remote.sync_command('C:/py/python.exe', 'C:/l/cli.py', 'OFFICE-PC'),
                         '"C:/py/python.exe" "C:/l/cli.py" sync --machine OFFICE-PC')

    def test_sync_command_with_url(self):
        # 修订（Task 5 真机实测）：对面的 sshd 标准输入不可用——同步请求经反向隧道
        # 让对面用 HTTP 取，命令行追加 --url；不给 url 的老形状不变
        base = '"C:/py/python.exe" "C:/l/cli.py" sync --machine OFFICE-PC'
        url = 'http://127.0.0.1:20001/abc/req.json'
        self.assertEqual(remote.sync_command('C:/py/python.exe', 'C:/l/cli.py', 'OFFICE-PC'), base)
        self.assertEqual(remote.sync_command('C:/py/python.exe', 'C:/l/cli.py', 'OFFICE-PC', url),
                         base + ' --url ' + url)

    def test_install_escapes_an_apostrophe_user_dir(self):
        # F2：O'Brien 这样的用户目录走一遍完整安装——解包脚本解码后单引号写成了两个，
        # 代码真的解到那个目录里（FakeSsh 的解包按转义还原后的路径解）
        home = self.tmp / "O'Brien"
        fake = _RecordingFakeSsh(home)
        store = Store(self.tmp / 'data-obrien')
        machines.new_machine_record(store, 'OFFICE-PC', 'kang@office-pc')
        up = home.as_posix()
        # _Home 夹具把 install_root patch 到它自己的 home——hooks on 真跑时要在 O'Brien
        # 那份安装里找 install.json，这里指回去
        with mock.patch('link.remote.run_ssh', fake), \
                mock.patch('link.remote.run_tunnel_ssh', fake), \
                mock.patch('link.remote.install_root', return_value=home / '.link_anything'):
            remote.install_remote(store, 'OFFICE-PC')
        scripts = [_decode_ps(c) for c in fake.seen if 'EncodedCommand' in c]
        [unzip] = [s for s in scripts if 'LINK_UNZIP_OK' in s]
        self.assertIn("-LiteralPath '" + up.replace("'", "''")
                      + "/.link_anything/link-code.zip'", unzip)
        self.assertIn("-DestinationPath '" + up.replace("'", "''")
                      + "/.link_anything'", unzip)
        self.assertTrue((home / '.link_anything' / 'link' / 'cli.py').is_file())
        self.assertEqual(machines.get_machine(store, 'OFFICE-PC')['phase'], 'ready')

    def test_probe_without_computer_line_is_an_ssh_error(self):
        # F3-4：探测输出被截断缺 computer 行——KeyError 会绕过 SshError 的落点、
        # 从流程线程裸抛；改成 .get，缺了抛 SshError
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        info = dict(remote.parse_probe(PROBE_OK))
        del info['computer']
        with self.assertRaisesRegex(remote.SshError, '探测输出里没有对面的计算机名'):
            remote.install_remote(self.store, 'OFFICE-PC', info=info)

    def test_install_sequence_and_record(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        fake = _FakeSsh()
        rs, rt = self._patched(fake)
        with rs, rt:
            rec = remote.install_remote(self.store, 'OFFICE-PC')
        self.assertEqual([c[0] for c in fake.calls],
                         ['probe', 'fetch', 'unzip', 'json', 'json', 'hooks on', 'sync-probe'])
        # fetch 那步真从 FileServer 取回了整份代码包（字节级一致）
        self.assertEqual(fake.fetched[0][1], remote.zip_link_dir())
        self.assertEqual((rec['python'], rec['cli'], rec['config'], rec['python_version']),
                         ('C:/py/python.exe', 'C:/Users/kang/.link_anything/link/cli.py',
                          'C:/Users/kang/.zcode/cli/config.json', '3.12.9'))
        self.assertEqual((rec['hooks_installed'], rec['phase']), (True, 'ready'))
        scripts = [c[1] for c in fake.calls if c[0] == 'json']
        self.assertIn('install.json', scripts[0])
        self.assertIn('C:/py/python.exe', scripts[0])
        self.assertIn('link/cli.py', scripts[0])
        self.assertIn('machine.json', scripts[1])
        self.assertIn('OFFICE-PC', scripts[1])

    def test_install_stops_at_hooks_failure(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        fake = _FakeSsh(hooks_rc=1)
        rs, rt = self._patched(fake)
        with rs, rt:
            with self.assertRaisesRegex(remote.SshError, '对面装钩子失败：boom'):
                remote.install_remote(self.store, 'OFFICE-PC')
        self.assertEqual([c[0] for c in fake.calls][-1], 'hooks on')
        self.assertEqual(machines.get_machine(self.store, 'OFFICE-PC')['phase'], 'deploying')

    def test_install_stops_when_install_json_write_fails(self):
        # 真机钉子：写完没打印 LINK_JSON_OK 就是失败（第一个 json＝install.json）
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        fake = _FakeSsh(json_ok=False)
        rs, rt = self._patched(fake)
        with rs, rt:
            with self.assertRaisesRegex(remote.SshError, '对面写 install.json 失败'):
                remote.install_remote(self.store, 'OFFICE-PC')
        self.assertEqual([c[0] for c in fake.calls], ['probe', 'fetch', 'unzip', 'json'])

    def test_install_stops_when_machine_json_write_fails(self):
        # 第二个 json＝data/machine.json：回执缺失同样抛，序列停在第二个 json
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        fake = _FakeSsh(machine_json_ok=False)
        rs, rt = self._patched(fake)
        with rs, rt:
            with self.assertRaisesRegex(remote.SshError, '对面写 machine.json 失败'):
                remote.install_remote(self.store, 'OFFICE-PC')
        self.assertEqual([c[0] for c in fake.calls],
                         ['probe', 'fetch', 'unzip', 'json', 'json'])
        self.assertEqual(machines.get_machine(self.store, 'OFFICE-PC')['phase'], 'deploying')

    def test_install_rejects_mismatched_echo(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        fake = _FakeSsh(probe_out=PROBE_OK.replace('OFFICE-PC', 'OTHER-PC'))
        rs, rt = self._patched(fake)
        with rs, rt:
            with self.assertRaisesRegex(remote.SshError, '机器名与预期不一致'):
                remote.install_remote(self.store, 'OFFICE-PC')
        self.assertEqual([c[0] for c in fake.calls], ['probe'])

    def test_install_rejects_center_name_clash(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        patcher = mock.patch('link.ops.this_machine', return_value='OFFICE-PC')
        patcher.start()
        self.addCleanup(patcher.stop)
        fake = _FakeSsh()
        rs, rt = self._patched(fake)
        with rs, rt:
            with self.assertRaisesRegex(remote.SshError, '已有同名机器'):
                remote.install_remote(self.store, 'OFFICE-PC')
        self.assertEqual([c[0] for c in fake.calls], ['probe'])

    def test_uninstall(self):
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', python='C:/py/python.exe',
                                cli='C:/l/cli.py')
        fake = _FakeSsh()
        with mock.patch('link.remote.run_ssh', fake):
            self.assertTrue(remote.uninstall_remote(self.store, 'OFFICE-PC'))
        self.assertEqual(fake.calls, [('hooks off', None)])
        # quote_cmd（Task 5b 后不再整体包一层）：各段自己带引号，命令词裸放
        self.assertEqual(fake.command, '"C:/py/python.exe" "C:/l/cli.py" hooks off')

    def test_uninstall_without_install_info_errors(self):
        machines.new_machine_record(self.store, 'HOME-PC', 'kang@home')
        with self.assertRaisesRegex(remote.SshError, '还没有安装信息'):
            remote.uninstall_remote(self.store, 'HOME-PC')

    def test_ps_write_json_shape(self):
        cmd = remote.ps_write_json(str(self.tmp / 'x' / 'y.json'), '{"a": "中文 it\'s"}')
        self.assertTrue(cmd.startswith('powershell -NoProfile -EncodedCommand '))
        script = base64.b64decode(cmd.split()[-1]).decode('utf-16-le')
        self.assertIn('WriteAllText', script)
        self.assertTrue(script.isascii())      # JSON 里的中文也转成 \uXXXX：编码后不靠代码页


PROBE_POSIX = ['LINK_PROBE os=Linux', 'LINK_PROBE user=root', 'LINK_PROBE home=/root',
               'LINK_PROBE python=/usr/bin/python3', 'LINK_PROBE pyver=3.10.18',
               'LINK_PROBE config=/root/.zcode/cli/config.json',
               'LINK_PROBE server=/root/.zcode/server', 'LINK_PROBE host=6cc3b9a62a0b']


class TestPosix(_Home):

    def setUp(self):
        super().setUp()
        self.store = Store(self.tmp / 'data')
        patcher = mock.patch('link.ops.this_machine', return_value='ZHUANZ')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_quote_sh_quotes_spaces(self):
        self.assertEqual(remote.quote_sh(['/usr/bin/python3', '/root/a b/cli.py', 'x']),
                         "/usr/bin/python3 '/root/a b/cli.py' x")

    def test_sync_and_blob_commands_posix_style(self):
        cmd = remote.sync_command('/usr/bin/python3', '/root/.link_anything/link/cli.py',
                                  '171docker', 'http://127.0.0.1:1/t/req.json', style='posix')
        self.assertEqual(cmd, '/usr/bin/python3 /root/.link_anything/link/cli.py sync '
                              '--machine 171docker --url http://127.0.0.1:1/t/req.json')
        cmd = remote.blob_fetch_command('/usr/bin/python3', '/root/a b/cli.py', '171docker',
                                        'a' * 64, 10, 'http://x/y', style='posix')
        self.assertTrue(cmd.startswith("/usr/bin/python3 '/root/a b/cli.py' blob-fetch "))

    def test_blob_send_command_posix_style(self):
        cmd = remote.blob_send_command('/usr/bin/python3', '/root/a b/cli.py', '171docker',
                                       'a' * 64, 'http://x/y', style='posix')
        self.assertTrue(cmd.startswith("/usr/bin/python3 '/root/a b/cli.py' blob-send "))

    def test_uninstall_posix_uses_sh_quoting(self):
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        machines.update_machine(self.store, '171docker', python='/usr/bin/python3',
                                cli='/root/a b/cli.py', kind='source')
        fake = _FakeSsh()
        with mock.patch('link.remote.run_ssh', fake):
            self.assertTrue(remote.uninstall_remote(self.store, '171docker'))
        self.assertEqual(fake.command, "/usr/bin/python3 '/root/a b/cli.py' hooks off")

    def test_posix_probe_ok(self):
        with mock.patch.object(remote, 'run_ssh',
                               return_value=(0, '\n'.join(PROBE_POSIX), '')) as rs:
            info = remote.posix_probe('triton-docker')
        self.assertEqual(info['os'], 'Linux')
        self.assertEqual(info['home'], '/root')
        self.assertEqual(info['python'], '/usr/bin/python3')
        self.assertEqual(rs.call_args[0][3], remote.POSIX_PROBE_SCRIPT)

    def test_posix_probe_reasons(self):
        def run_with(lines):
            return mock.patch.object(remote, 'run_ssh',
                                     return_value=(0, '\n'.join(lines), ''))
        with run_with([l for l in PROBE_POSIX if 'os=' not in l]):
            with self.assertRaisesRegex(remote.SshError, 'Linux'):
                remote.posix_probe('h')
        with run_with([l for l in PROBE_POSIX if 'python=' not in l]):
            with self.assertRaisesRegex(remote.SshError, 'python3'):
                remote.posix_probe('h')
        with run_with([l for l in PROBE_POSIX if 'pyver=' not in l]):
            with self.assertRaisesRegex(remote.SshError, '3.10'):
                remote.posix_probe('h')
        with run_with([l for l in PROBE_POSIX if 'config=' not in l]):
            with self.assertRaisesRegex(remote.SshError, 'ZCode'):
                remote.posix_probe('h')
        with run_with([l for l in PROBE_POSIX if 'server=' not in l]):
            with self.assertRaisesRegex(remote.SshError, 'ZCode'):
                remote.posix_probe('h')
        with mock.patch.object(remote, 'run_ssh', return_value=(255, '', 'Permission denied')):
            with self.assertRaisesRegex(remote.SshError, 'Permission denied'):
                remote.posix_probe('h')

    def test_tar_link_dir(self):
        import tarfile
        raw = remote.tar_link_dir()
        names = tarfile.open(fileobj=io.BytesIO(raw), mode='r:').getnames()
        self.assertIn('link/cli.py', names)
        self.assertTrue(all(n.startswith('link/') for n in names))
        self.assertFalse(any('__pycache__' in n or n.endswith('.pyc') for n in names))

    def test_install_remote_posix_sequence(self):
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        seen = []

        def fake_run(host, port, key, command, stdin=None, timeout=20.0):
            seen.append((command, stdin))
            if command.endswith('sync-probe'):
                return (0, 'LINK_SYNC_PROBE machine=171docker python=3.10', '')
            return (0, '', '')

        info = dict(zip(('os', 'user', 'home', 'python', 'pyver', 'config', 'server', 'host'),
                        ('Linux', 'root', '/root', '/usr/bin/python3', '3.10.18',
                         '/root/.zcode/cli/config.json', '/root/.zcode/server', '6cc3b9a62a0b')))
        with mock.patch.object(remote, 'run_ssh', side_effect=fake_run):
            rec = remote.install_remote_posix(self.store, '171docker', info=info)
        self.assertEqual(rec['phase'], 'ready')
        self.assertTrue(rec['hooks_installed'])
        self.assertEqual((rec['python'], rec['cli'], rec['config']),
                         ('/usr/bin/python3', '/root/.link_anything/link/cli.py',
                          '/root/.zcode/cli/config.json'))
        self.assertEqual((rec['computer'], rec['python_version']),
                         ('6cc3b9a62a0b', '3.10.18'))
        cmds = [c for c, _s in seen]
        self.assertTrue(cmds[0].startswith('mkdir -p /root/.link_anything'))
        self.assertIn('tar -C /root/.link_anything -xf -', cmds[1])
        self.assertIsInstance(seen[1][1], bytes)
        install = [s for c, s in seen if '/root/.link_anything/install.json' in c][0]
        self.assertEqual(json.loads(install)['python'], '/usr/bin/python3')
        mj = [s for c, s in seen if '/root/.link_anything/data/machine.json' in c][0]
        self.assertEqual(json.loads(mj)['kind'], 'source')
        self.assertEqual(json.loads(mj)['machine'], '171docker')
        self.assertIn('hooks on', cmds[-2])
        self.assertIn('sync-probe', cmds[-1])

    def test_install_remote_posix_rejects_empty_home(self):
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        info = {'os': 'Linux', 'user': 'root', 'home': '', 'python': '/usr/bin/python3',
                'pyver': '3.10.18', 'config': '/root/.zcode/cli/config.json',
                'server': '/root/.zcode/server', 'host': 'h'}
        with mock.patch.object(remote, 'run_ssh') as rs:
            with self.assertRaisesRegex(remote.SshError, r'\$HOME'):
                remote.install_remote_posix(self.store, '171docker', info=info)
        rs.assert_not_called()

    def test_install_remote_posix_failures(self):
        machines.new_machine_record(self.store, '171docker', 'triton-docker')
        info = {'os': 'Linux', 'user': 'root', 'home': '/root', 'python': '/usr/bin/python3',
                'pyver': '3.10.18', 'config': '/root/.zcode/cli/config.json',
                'server': '/root/.zcode/server', 'host': 'h'}

        # (a) mkdir 成功后 tar 失败
        def fail_tar(host, port, key, command, stdin=None, timeout=20.0):
            if command.startswith('mkdir -p '):
                return (0, '', '')
            return (1, '', 'disk full')
        with mock.patch.object(remote, 'run_ssh', side_effect=fail_tar):
            with self.assertRaisesRegex(remote.SshError, '代码包'):
                remote.install_remote_posix(self.store, '171docker', info=info)

        # (b) mkdir 与 tar 成功后写 install.json 失败
        def fail_json(host, port, key, command, stdin=None, timeout=20.0):
            if 'install.json' in command:
                return (1, '', 'read-only file system')
            return (0, '', '')
        with mock.patch.object(remote, 'run_ssh', side_effect=fail_json):
            with self.assertRaisesRegex(remote.SshError, 'install.json'):
                remote.install_remote_posix(self.store, '171docker', info=info)

        # (c) 装钩子失败
        def fail_hooks(host, port, key, command, stdin=None, timeout=20.0):
            if 'hooks on' in command:
                return (1, '', 'no config')
            if 'sync-probe' in command:
                return (0, 'LINK_SYNC_PROBE machine=WRONG python=3.10', '')
            return (0, '', '')
        with mock.patch.object(remote, 'run_ssh', side_effect=fail_hooks):
            with self.assertRaisesRegex(remote.SshError, '钩子'):
                remote.install_remote_posix(self.store, '171docker', info=info)

        # (d) 其余都成功、sync-probe 回的机器前缀不对
        def wrong_probe(host, port, key, command, stdin=None, timeout=20.0):
            if 'sync-probe' in command:
                return (0, 'LINK_SYNC_PROBE machine=WRONG python=3.10', '')
            return (0, '', '')
        with mock.patch.object(remote, 'run_ssh', side_effect=wrong_probe):
            with self.assertRaisesRegex(remote.SshError, '自检'):
                remote.install_remote_posix(self.store, '171docker', info=info)
