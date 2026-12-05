"""假 ssh 与跨机器全链路的夹具（Task 14；R6：三处共用）。

前半是从 tests/test_remote.py 搬来的 _FakeSsh 及其帮手（PROBE_OK／_decode_ps／
_BANNED_REMOTE／_OPENER）——按远端命令里的标记作答、真机钉子保留：PowerShell 脚本
必须经 -EncodedCommand 发送、真机上走不通的写法（_BANNED_REMOTE）当场炸。test_remote
改成 import，行为不变。

后半是端到端的两件（Task 14 修订块的夹具设计）：
FakeSsh(remote_home)——在 _FakeSsh 的基础上让几条分支真做，模拟「对面的临时用户目录」
remote_home：fetch 真去中心的 FileServer 取字节（父类已有）并记下取到的 zip；unzip 把
最近取到的 zip 真解到脚本里的目标目录；json 真把 install.json／data/machine.json 写到
remote_home/.link_anything/ 下（machine.json 落地后这一侧的 Store 就有了）；hooks on／
off 与 sync-probe 在本进程里跑真的 cli.main——hook 配置显式传对面临时目录下的 config
（cli.CONFIG_PATH 是模块导入时按 USERPROFILE 算好的常量，事后改环境变量改不动它），
调用期间把 USERPROFILE patch 到 remote_home（remote.install_root() 是调用时才读的）。
夹具预先在对面临时目录放一份带用户钩子的 ZCode 配置（真实形状）。其余分支照 _FakeSsh。

Chain——中心一个临时数据根＋FakeSsh 背后的「对面」：起的时候把 ssh 边界 patch 掉
（run_ssh／run_tunnel_ssh 到 fake、ssh_dir 到放了假私钥的临时目录，照
tests/test_flows.py::_Flow），probe／install_remote／uninstall_remote 于是可以放真函数；
pump() 把两边对账到不动点再 router 处理一轮；remote_cli() 以对面身份跑真的 cli.main。
生产数据隔离：一切落在构造时给的临时目录，不 patch USERPROFILE 到任何真实路径，
不连真 ssh——FileServer 只监听 127.0.0.1，取字节用禁代理的 opener（本机配着不放
127.* 例外的系统代理）。
"""
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

from link import cli, flows, remote, router, sync
from link.store import Store

# 本机的系统代理不放 127.* 的例外（真机实测的坑，与 remote.PY_FETCH_CODE 同一个）：
# 连本机 FileServer 的取文件一律用禁了代理的 opener，只连 127.0.0.1
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

PROBE_OK = ('LINK_PROBE computer=OFFICE-PC\nLINK_PROBE userprofile=C:/Users/kang\n'
            'LINK_PROBE python=C:/py/python.exe\nLINK_PROBE pyver=3.12.9\n'
            'LINK_PROBE config=C:/Users/kang/.zcode/cli/config.json\n')


def _decode_ps(command):
    """EncodedCommand 的命令解回脚本文本（与 _FakeSsh 同一解法）；不是编码命令原样返回。"""
    if 'EncodedCommand' in command:
        return base64.b64decode(command.split()[-1]).decode('utf-16-le')
    return command


# 真机上走不通的写法（2026-12-04 真机实测）：Net.WebClient／Invoke-WebRequest／
# certutil -urlcache 会被对面的安全软件掐掉（连 try/catch 都接不住）；
# Split-Path -Parent -LiteralPath 在 PowerShell 5.1 是非法参数组合
_BANNED_REMOTE = ('Net.WebClient', 'DownloadFile(', 'Invoke-WebRequest',
                  'certutil -urlcache', 'Split-Path -Parent -LiteralPath')


class _FakeSsh:
    """按远端命令里的标记作答，记下每一步：probe / fetch（对面 Python 跑 PY_FETCH_CODE
    或 curl.exe 下载——真去本机 FileServer 取回字节）/ mkdir（建对面目录）/
    unzip（解代码包或便携版，不带 stdin）/ json（带脚本，可按要求装作写失败）/
    hooks on / hooks off / pyver / sync-probe。run_ssh 与 run_tunnel_ssh 用同一个假体
    （fetch_file 走隧道，install_remote 里两种都会调）。真机钉子：PowerShell 脚本必须
    经 -EncodedCommand 发送；真机上走不通的写法（_BANNED_REMOTE）当场炸。"""

    def __init__(self, probe_out=PROBE_OK, hooks_rc=0,
                 probe_out_sync='LINK_SYNC_PROBE machine=OFFICE-PC python=3.12.9\n',
                 pyver_out='3.12\n', json_ok=True, machine_json_ok=True):
        self.probe_out, self.hooks_rc, self.probe_out_sync = probe_out, hooks_rc, probe_out_sync
        self.pyver_out = pyver_out
        self.json_ok, self.machine_json_ok = json_ok, machine_json_ok
        self.calls, self.command, self.fetched = [], '', []

    def _guard(self, command):
        """真机钉子（所有远端命令先过这道）：真机上走不通的写法当场炸；PowerShell
        构造必须出现在编码命令里（不依赖对面的代码页）。"""
        for banned in _BANNED_REMOTE:
            if banned in command:
                raise AssertionError('真机上走不通的写法（%s）：%s' % (banned, command[:80]))
        bare_ps = ('$ProgressPreference', 'Expand-Archive', 'WriteAllText', 'Get-FileHash')
        if 'EncodedCommand' not in command and any(w in command for w in bare_ps):
            raise AssertionError('PowerShell 脚本必须经 -EncodedCommand 发送：' + command[:80])

    def __call__(self, host, port=None, key=None, command='', stdin=None, timeout=20.0,
                 remote_port=None, center_port=None):
        self._guard(command)
        self.command = command
        script = _decode_ps(command)
        if 'LINK_PROBE computer=' in script:
            self.calls.append(('probe', None))
            return 0, self.probe_out, ''
        py_code = remote.PY_FETCH_CODE % int(timeout)   # 下载超时按 fetch_file 的 timeout 注入
        if py_code in command or (command.startswith('curl.exe ')
                                  and 'http://127.0.0.1:' in command):
            self.calls.append(('fetch', command))
            # URL 里的端口是对面的上端口（隧道只在对面生效）；本机测试按 center_port
            # 直接连中心这一头的 FileServer，路径（令牌/文件名）原样取自命令
            path = re.search(r'http://127\.0\.0\.1:\d+/([A-Za-z0-9_-]+/[A-Za-z0-9_.-]+)',
                             command).group(1)
            with _OPENER.open('http://127.0.0.1:%s/%s' % (center_port, path),
                              timeout=5) as resp:
                data = resp.read()
            self.fetched.append((path, data))
            sha = hashlib.sha256(data).hexdigest()
            if py_code in command:
                return 0, sha + '\n', ''  # 对面跑 python：标准输出就是 64 位哈希
            return 0, 'LINK_SHA ' + sha + '\n', ''  # curl 方式：Get-FileHash 报 LINK_SHA
        if '[IO.Directory]::CreateDirectory' in script and 'WriteAllText' not in script:
            self.calls.append(('mkdir', None))
            return 0, '', ''
        if "'LINK_PY_OK'" in script:
            self.calls.append(('py-unzip', None))
            return 0, 'LINK_PY_OK\n', ''
        if 'Expand-Archive' in script:
            self.calls.append(('unzip', None))
            return 0, 'LINK_UNZIP_OK\n', ''
        if 'WriteAllText' in script:
            self.calls.append(('json', script))
            if not (self.json_ok if 'install.json' in script else self.machine_json_ok):
                return 0, '', ''  # 真机钉子：写完没打印回执＝失败
            return 0, 'LINK_JSON_OK\n', ''
        if ' hooks on' in script:
            self.calls.append(('hooks on', None))
            return self.hooks_rc, '', 'boom' if self.hooks_rc else ''
        if ' hooks off' in script:
            self.calls.append(('hooks off', None))
            return self.hooks_rc, '', ''
        if 'version_info' in script:
            self.calls.append(('pyver', None))
            return 0, self.pyver_out, ''
        if 'sync-probe' in script:
            self.calls.append(('sync-probe', None))
            return 0, self.probe_out_sync, ''
        raise AssertionError(command)


# ---- 端到端：FakeSsh(remote_home) 与 Chain（Task 14 修订块的夹具设计）----

# 对面临时 config 里预置的用户钩子（真实形状：hooks.events.<事件> 是「组」的数组），
# 端到端用例拿它断言「用户的钩子还在」。与 tests/test_remote.py 的 USER_HOOK 同一形状，
# 各自定义：夹具不该反过来 import 具体测试模块
REMOTE_USER_HOOK = {'hooks': [{'type': 'process', 'command': 'user-tool',
                               'args': ['x'], 'timeoutMs': 5000}]}


class FakeSsh(_FakeSsh):
    """端到端的假 ssh：在 _FakeSsh（按标记作答、真机钉子保留）的基础上让几条分支真做，
    模拟「对面的临时用户目录」remote_home。真做的分支：fetch（父类已有——真去中心的
    FileServer 取字节，self.fetched 记下取到的 zip）；unzip——把最近取到的 zip 真解到
    解码后脚本里的 -DestinationPath（于是对面上真的落出 link/）；json——把脚本里
    WriteAllText 的路径与内容真写到那个路径（install.json 与 data/machine.json 落在
    remote_home/.link_anything/ 下；machine.json 落地后 self.remote_store 就是那一侧的
    数据根）；hooks on／off 与 sync-probe——在本进程里跑真的 cli.main：--config 显式传
    对面临时目录下的 config（cli.CONFIG_PATH 是模块导入时按 USERPROFILE 算好的常量，
    事后改环境变量改不动它），调用期间 USERPROFILE patch 到 remote_home
    （remote.install_root() 读 install.json 是调用时才读的），LINK_DATA 指到对面的
    数据根（仅 sync-probe），ZCODE_SESSION_ID 显式置空（hooks 是操作者命令，会话内
    一律拒绝；对面的 ssh 会话里本来就没有这个变量）。返回 (rc, stdout, stderr)——
    cli.main 直接返回退出码，stdout/stderr 用 redirect 接。其余分支照 _FakeSsh
    （pyver 回 3.12：探测报有 Python，不走送便携版那一步）。"""

    def __init__(self, remote_home):
        super().__init__()
        self.remote_home = Path(remote_home)
        self.config_path = self.remote_home / '.zcode' / 'cli' / 'config.json'
        # 预置对面的 ZCode 配置：带用户自己的钩子与 enabled（真实形状），apiKey 占位——
        # hooks on 只往里加我们的条目，从不回显内容
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(
            {'apiKey': 'SECRET', 'hooks': {'enabled': True, 'events': {
                'PreToolUse': [REMOTE_USER_HOOK]}}}), encoding='utf-8')
        self.remote_store = None   # 对面写完 data/machine.json 才有（Store(data 目录)）
        # 探环境的结果按 remote_home 生成：机器名 OFFICE-PC、python 给个假路径（只进
        # 记录与贴话，FakeSsh 按标记认命令，不真的跑它）、pyver 3.12.9、config 就是对面
        # 预置的那份——install_remote 据此把安装与 machine.json 落在 remote_home 下
        up = self.remote_home.as_posix()
        self.probe_out = ('LINK_PROBE computer=OFFICE-PC\n'
                          'LINK_PROBE userprofile=%s\n' % up +
                          'LINK_PROBE python=C:/py/python.exe\nLINK_PROBE pyver=3.12.9\n'
                          'LINK_PROBE config=%s\n' % self.config_path.as_posix())

    def __call__(self, host, port=None, key=None, command='', stdin=None, timeout=20.0,
                 remote_port=None, center_port=None):
        self._guard(command)
        script = _decode_ps(command)
        if 'Expand-Archive' in script and 'LINK_PY_OK' not in script:
            return self._unzip(script)          # 代码包（便携版那条走父类的标记）
        if 'WriteAllText' in script:
            return self._write_json(script)
        if ' hooks on' in command:
            return self._hooks('on')
        if ' hooks off' in command:
            return self._hooks('off')
        if 'sync-probe' in command:
            return self._sync_probe()
        return super().__call__(host, port=port, key=key, command=command, stdin=stdin,
                                timeout=timeout, remote_port=remote_port,
                                center_port=center_port)

    def _unzip(self, script):
        """unzip 真做：解的是 fetch 刚取到的最近一份 zip（self.fetched[-1]），目标目录从
        解码后的脚本里取（UNZIP_SCRIPT 的 -DestinationPath '<dest>' 形状；值经 _ps_quote
        写进模板——单引号转义写成两个，这里按「不是转义写法的引号才是结尾」取整段再还原）。"""
        dest = re.search(r"-DestinationPath '((?:[^']|'')+)'", script).group(1)
        dest = dest.replace("''", "'")
        with zipfile.ZipFile(io.BytesIO(self.fetched[-1][1])) as z:
            z.extractall(dest)
        self.calls.append(('unzip', None))
        return 0, 'LINK_UNZIP_OK\n', ''

    def _write_json(self, script):
        """json 真做：ps_write_json 的形状是 WriteAllText('<路径>', '<内容>', (New-Object
        …UTF8Encoding…))，从解码后的脚本里取出两者（单引号转义写成两个，这里还原）真写
        到那个路径；machine.json 落地后这一侧的数据根就有了。写失败注入（json_ok／
        machine_json_ok）照父类语义：不写、也不打印回执。"""
        path, body = re.search(r"\[IO\.File\]::WriteAllText\('(.*?)', '(.*?)', "
                               r"\(New-Object", script).groups()
        path, body = path.replace("''", "'"), body.replace("''", "'")
        self.calls.append(('json', script))
        if not (self.json_ok if 'install.json' in path else self.machine_json_ok):
            return 0, '', ''   # 真机钉子：写完没打印回执＝失败
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding='utf-8')
        if target.name == 'machine.json':
            self.remote_store = Store(target.parent)   # data/ 就是这一侧的数据根
        return 0, 'LINK_JSON_OK\n', ''

    def _hooks(self, action):
        """hooks on／off 真做：本进程跑真的 cli.main。会话 ID 显式置空（hooks 是操作者
        命令，会话内一律拒绝——真机的 ssh 会话里也没有这个变量）；--config 必须显式传
        （cli.CONFIG_PATH 是导入时算好的常量）；USERPROFILE patch 到 remote_home
        （hooks on 经 install.json 取对面的 python 与 cli）。"""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {'USERPROFILE': str(self.remote_home),
                                          'ZCODE_SESSION_ID': ''}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(['hooks', action, '--config', str(self.config_path)])
        self.calls.append(('hooks ' + action, None))
        return rc, out.getvalue(), err.getvalue()

    def _sync_probe(self):
        """sync-probe 真做：本进程跑真的 cli.main(['sync-probe'])，LINK_DATA 指到对面的
        数据根——install_remote 按输出的 LINK_SYNC_PROBE machine=<机器名> 核对自检。"""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {'USERPROFILE': str(self.remote_home),
                                          'LINK_DATA': str(self.remote_store.root),
                                          'ZCODE_SESSION_ID': ''}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(['sync-probe'])
        self.calls.append(('sync-probe', None))
        return rc, out.getvalue(), err.getvalue()


class Chain:
    """端到端总夹具：中心一个临时数据根（center-data），对面一台「电脑」＝FakeSsh
    背后的临时用户目录（remote-home）。构造时把 ssh 边界 patch 掉：run_ssh 与
    run_tunnel_ssh 到 fake、ssh_dir 到放了假私钥的临时目录（照 test_flows._Flow——
    私钥文件要有，run_create 在口令探测之前先查它在不在）。这样 deps 里 probe／
    install_remote／uninstall_remote 三个槽位放真函数：它们一路经 FakeSsh 真的在对面
    临时目录里落出 link/、install.json、data/machine.json，再跑真的 hooks on／off。

    生产数据隔离：一切落在构造时给的目录之下（remote-home、center-data、假 ~/.ssh、
    对面临时 config）；不 patch USERPROFILE 到任何真实路径；不连真 ssh。"""

    def __init__(self, tmp):
        tmp = Path(tmp)
        self.center = Store(tmp / 'center-data')
        self.remote_home = tmp / 'remote-home'
        self.fake = FakeSsh(self.remote_home)
        self.ssh = tmp / 'ssh'
        self.ssh.mkdir(parents=True)
        (self.ssh / 'id_ed25519').write_text(
            '-----BEGIN OPENSSH PRIVATE KEY-----假\n-----END OPENSSH PRIVATE KEY-----\n',
            encoding='utf-8')
        (self.ssh / 'id_ed25519.pub').write_text('ssh-ed25519 AAAA link-e2e\n',
                                                 encoding='utf-8')
        self._patches = [mock.patch('link.remote.run_ssh', self.fake),
                         mock.patch('link.remote.run_tunnel_ssh', self.fake),
                         mock.patch('link.remote.ssh_dir', return_value=self.ssh)]
        for patch in self._patches:
            patch.start()

    def close(self):
        """撤掉构造时起的 patch（测试的 addCleanup 调）。"""
        for patch in reversed(self._patches):
            patch.stop()

    @property
    def remote(self):
        """对面那一侧的数据根；对面写下 data/machine.json（install_remote 的一步）之前
        是 None——pump／remote_cli 都只在安装之后调。"""
        return self.fake.remote_store

    def deps(self, **override):
        """run_create／run_delete_watch／cancel 的依赖字典（flows._deps 补齐缺省槽位）：
        连接、弹窗、密钥三件事是 mock（免密已通、不弹窗、不真生成）；sleep 不能真睡——
        睡一次＝中心报一次心跳＋推一轮对账（run_create 等同步那一步靠每「睡」一次推进
        一轮同步，机器记录的 last_sync 才追得上 deployed_at）；probe／install_remote／
        uninstall_remote 用 flows._deps 的真函数（ssh 边界已 patch，见构造函数）。"""
        base = {'test_login': mock.Mock(return_value=True),
                'pop_key_deploy': mock.Mock(),
                'new_key': mock.Mock(return_value='link_ed25519'),
                'key_has_passphrase': mock.Mock(return_value=False),
                'sleep': mock.Mock(side_effect=self._nap)}
        base.update(override)
        return flows._deps(base)

    def _nap(self, _seconds):
        self.center.write_heartbeat()   # run_create 的等同步先看 router 在不在线
        self.pump()

    def pump(self, rounds=8):
        """把两边对账到不动点（cycle 返回 False 为止），router 处理一轮（注册、投递在
        中心落地），再对账到不动点（router 产生的新文件镜像到对面）——一步 pump 走到
        「下一批动作之前」的稳定态，返回 router 这一轮处理了几条。"""
        center = sync.Center(self.center, 'OFFICE-PC',
                             sync.DirectTransport(self.fake.remote_store))
        for _ in range(rounds):
            if not center.cycle():
                break
        handled = router.run_once(self.center)
        for _ in range(rounds):
            if not center.cycle():
                break
        return handled

    def remote_cli(self, argv, sid=None):
        """在本进程里以「对面」的身份跑真的 cli.main：LINK_DATA 指到对面的数据根，
        ZCODE_SESSION_ID 是那个会话（sid=None 显式置空——操作者命令的防线靠它），
        USERPROFILE 指到对面临时用户目录（install_root 这类调用时才读的取值）。
        返回 cli.main 的返回值（退出码）；stdout 接住丢弃。"""
        out = io.StringIO()
        env = {'USERPROFILE': str(self.remote_home),
               'LINK_DATA': str(self.fake.remote_store.root),
               'ZCODE_SESSION_ID': sid or ''}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            return cli.main(argv)
