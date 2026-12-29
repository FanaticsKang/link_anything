"""模拟独立传输协议的 SSH 调用。"""
import base64
import hashlib
import re
import urllib.request

from link import remote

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
    """用模拟命令校验文件传输流程。"""

    def __init__(self, probe_out=PROBE_OK,
                 probe_out_sync='LINK_SYNC_PROBE machine=OFFICE-PC python=3.12.9\n',
                 pyver_out='3.12\n', json_ok=True, machine_json_ok=True):
        self.probe_out, self.probe_out_sync = probe_out, probe_out_sync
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
        if 'version_info' in script:
            self.calls.append(('pyver', None))
            return 0, self.pyver_out, ''
        if 'sync-probe' in script:
            self.calls.append(('sync-probe', None))
            return 0, self.probe_out_sync, ''
        raise AssertionError(command)
