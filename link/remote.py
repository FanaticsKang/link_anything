"""remote：Harness 跨机器的安装、ssh 与远端侧。

文件前部是安装一段：把代码装到 ~/.link_anything、写 install.json、hooks on 把本机
钩子指过去（install_local，两台机器同一套三步）。中间是 ssh 一段：拼 ssh 命令行、
跑 ssh（run_ssh）、探对面的环境（probe）。接着是对面安装一段：Windows 对面的代码
包经反向隧道送到对面解开（FileServer／fetch_file）、对面没有 Python 就送官方便携版
（ensure_python）、install_remote／uninstall_remote 是对面装与卸的整条流程；POSIX
对面（ssh 项目源）走另一条 stdin 路径：install_remote_posix 把代码包经 ssh 标准
输入 tar 解开、写 install.json 与 machine.json、hooks on、sync-probe 自检。最后是
公钥部署（pop_key_deploy——密码只经操作者的手，link 不读、不传、不存）与本机
~/.ssh 的几个读法。各 PowerShell 脚本的正文只含 ASCII（经 UTF-16LE base64 传过去，
不依赖对面的代码页）。

install.json 是钩子路径的值源：记这次安装用的 python 与装好的 cli.py。cli 的
hook_cmd/hooks_on 与 router 的欢迎信都从它读；没有安装记录时 cli 拒装钩子、
欢迎信退回仓库常量。仓库从此只是源码。

顶层 import 只放轻件（钩子每次工具调用都冷导入 cli，cli 顶层 import 本模块）：
shutil、subprocess、http.server 之类的重件在用到的函数里 import——link/router.py
模块头写明的既有纪律。machines／ops 虽无成环之虞，但会连带 store／ask 一串，同样
在用到的函数里 import。顶层也不 import link.cli（cli import 本模块，反向会成环）。
"""
import json
import os
import re
import shlex
import sys
import time
import uuid
from pathlib import Path

from link.ported import now, read_text_retry, write_json

# ---- 安装：两台机器同一套三步（spec §5.5）----

INSTALL_RECORD = 'install.json'


def install_root():
    """本机的安装目录：~/.link_anything（里面 link/ 是代码，data/ 是数据根）。"""
    return Path(os.environ.get('USERPROFILE') or Path.home()) / '.link_anything'


def hook_paths():
    """读安装记录：install.json 里 python、cli 都是非空字符串才给 (python, cli)，
    否则 None（没有记录、坏 JSON、字段不对都算没装）。"""
    try:
        rec = json.loads(read_text_retry(install_root() / INSTALL_RECORD))
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict):
        return None
    python, cli = rec.get('python'), rec.get('cli')
    if isinstance(python, str) and python and isinstance(cli, str) and cli:
        return python, cli
    return None


def install_code(dest, source=None):
    """把 source/link/（缺省是正在跑的这个包目录）拷到 dest/link/，覆盖同名文件，
    跳过 __pycache__ 与 *.pyc；返回拷完之后 dest/link/ 里现存的文件（posix 相对
    路径）——不是「本次拷了哪些」：目录里可能还有上一次安装留下的文件。"""
    import shutil
    src = Path(source) / 'link' if source is not None else Path(__file__).resolve().parent
    dst = Path(dest) / 'link'

    def _ignore(_dir, names):
        return [n for n in names if n == '__pycache__' or n.endswith('.pyc')]

    shutil.copytree(src, dst, dirs_exist_ok=True, ignore=_ignore)
    return [p.relative_to(dest).as_posix() for p in sorted(dst.rglob('*'))
            if p.is_file()]


def write_install_record(root, python, cli, ts=None):
    """写 install.json（路径存 posix 形式，时间缺省取当前），返回记录。"""
    rec = {'python': Path(python).as_posix(), 'cli': Path(cli).as_posix(),
           'installed_at': time.time() if ts is None else ts}
    write_json(Path(root) / INSTALL_RECORD, rec)
    return rec


def install_local(config_path=None):
    """安装三步：拷代码到 install_root()、写 install.json（python＝本次安装的解释器，
    cli＝装好的 cli.py）、hooks_on 把本机钩子指到装好的那份。不再带启动器：唯一的
    start.cmd 在检出树根、自钉 LINK_DATA——装到安装根下会多出一份可点错的
    （2026-12-09 两次「界面空白」事故）。返回安装记录。"""
    root = install_root()
    install_code(root)
    rec = write_install_record(root, sys.executable, root / 'link' / 'cli.py')
    from link import cli   # cli 顶层 import 本模块，反向在这里才接上
    cli.hooks_on(config_path or cli.CONFIG_PATH)
    return rec


# ---- ssh：拼命令行、跑命令、探环境、公钥部署弹窗（spec §5.4／§5.5；中心→对面）----

# 弹控制台窗口用哪个 shell（密钥部署的窗口）：cmd 的 /k 让窗口留着不关
COMSPEC = os.environ.get('COMSPEC', 'cmd.exe')


class SshError(Exception):
    """ssh 那一段失败：reason 是给界面看的原因（中文）。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def ssh_exe():
    """用哪个 ssh：系统自带的 C:\\Windows\\System32\\OpenSSH\\ssh.exe 在就用它，
    不在退回 PATH 里的 'ssh'。给原生反斜杠形式——Popen 直接用没问题，cmd 的
    命令行（pop_key_deploy 的弹窗）只认这种。"""
    bundled = Path('C:/Windows/System32/OpenSSH/ssh.exe')
    return str(bundled) if bundled.is_file() else 'ssh'


def _no_window() -> int:
    """起 ssh（控制台程序）要带的窗口抑制标志：Windows 上是 CREATE_NO_WINDOW，其余平台 0。
    同步线程跑在无控制台的 router（DETACHED_PROCESS）里，从它里面起的每条 ssh 都会被
    Windows 配一个新控制台窗口——同步活跃期每 3 秒一轮、一轮一弹（真机全链路抓到）；
    界面进程（有控制台）里起的 ssh 本来就继承控制台不闪窗，带上也无妨。pop_key_deploy
    的弹窗是故意给操作者输密码的，不用它。"""
    import subprocess
    return subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0


def _plain_word(part):
    """cmd 里裸放不会变形的字：非空的 ASCII 字母数字与 -、_。"""
    return bool(part) and part.isascii() and all(c.isalnum() or c in '-_' for c in part)


def quote_cmd(parts):
    """把一段命令拼成发往对面的命令行：普通字（命令词、参数名）裸放，其余各段
    （路径一类的值）加引号，直接用空格连接，不再整体包一层。微软的 sshd 执行远端
    命令时自己会 cmd.exe /c "<命令>" 包一层引号，我们若再整体包一层，cmd 剥掉首尾
    各一个引号后命令名前面就多出一个引号，直接报「不是内部或外部命令」；各段自己
    该加的引号则原样到达（如 '"<python>" "<cli>" hooks on'）。"""
    return ' '.join(part if _plain_word(part) else '"%s"' % part for part in parts)


def quote_sh(parts):
    """把一段命令拼成发往 POSIX 对面的命令行：各段经 shlex.quote，空格等字符不会
    撕开命令（对面的远端命令由 sh 解析，不需要 cmd 那套引号规则）。"""
    return ' '.join(shlex.quote(p) for p in parts)


def ssh_argv(host, port=None, key=None, command=None, batch=True):
    """拼 ssh 的命令行（argv 形式）：BatchMode=yes（免密同步用；batch=False 不带
    这一项——要密码认证的场合自己拼，见 pop_key_deploy）＋ StrictHostKeyChecking
    =yes ＋ ConnectTimeout=10；端口与密钥缺了就不带那两项（key 空＝ssh 默认那把）。"""
    argv = [ssh_exe()]
    if port:
        argv += ['-p', str(port)]
    if key:
        argv += ['-i', key]
    if batch:
        argv += ['-o', 'BatchMode=yes']
    argv += ['-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=10', host, command]
    return argv


def _decode_remote(data):
    """对面的输出解码：先按 UTF-8 严格解（我们的 PowerShell 脚本把输出定成了 UTF-8，
    合法的照旧）；解不出说明是 cmd／PowerShell 按系统代码页（中文 Windows 是 GBK）
    回的报错，按本机 ANSI 代码页（mbcs）容错解——界面上的失败原因才读得懂。
    非 Windows 没有 mbcs，退回 UTF-8 容错解。"""
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        if os.name == 'nt':
            return data.decode('mbcs', errors='replace')
        return data.decode('utf-8', errors='replace')


def run_ssh(host, port=None, key=None, command=None, stdin=None, timeout=20.0):
    """跑一条 ssh 命令，返回 (退出码, stdout, stderr)；输出经 _decode_remote 解码。
    超时抛 SshError('超时')——subprocess.run 超时自己会杀掉进程。给 Windows 对方机
    时 stdin 不要拿来送数据：真机实测那台 sshd 上经标准输入送数据会卡死／截断
    （Task 6 改走反向隧道）；本 ZCode 的 ssh 项目源对端是 Linux 容器，其 sshd 的
    标准输入可用，install_remote_posix 用它送 tar 与 JSON（spec §3.7）。"""
    import subprocess
    argv = ssh_argv(host, port, key, command)
    try:
        done = subprocess.run(argv, input=stdin, capture_output=True, timeout=timeout,
                              creationflags=_no_window())
    except subprocess.TimeoutExpired:
        raise SshError('超时')
    return (done.returncode, _decode_remote(done.stdout), _decode_remote(done.stderr))


def test_login(host, port=None, key=None, timeout=10.0):
    """测一次免密登录（BatchMode=yes）：远端跑 echo LINK_OK，退出码 0 才算通。"""
    rc, _out, _err = run_ssh(host, port, key, 'echo LINK_OK', timeout=timeout)
    return rc == 0


def encoded_ps(script):
    """PowerShell 脚本按 -EncodedCommand 的规矩编码：正文的 UTF-16LE 字节做
    base64——对面解出来与代码页无关。"""
    import base64
    return base64.b64encode(script.encode('utf-16-le')).decode('ascii')


def _ps_quote(text):
    """PowerShell 单引号字符串里的转义：' 写成两个（路径与 JSON 都可能带）。"""
    return text.replace("'", "''")


# 探对面环境的 PowerShell（2026-12-04 真机实测定稿）。解释器按这个顺序找：自带的
# 便携版最先（我们自己放的解释器，最可控）；py/python/python3 其次（ssh 会话的
# PATH 只有机器级的，登录用户装的 Python 多半不在里面）；注册表兜底（按用户装的
# Python 落在 PythonCore 各版本子键的 InstallPath，含 32 位视图）。开头设编码是
# 因为 sshd 会话里 PowerShell 与 python 的输出默认按系统代码页（中文 Windows 是
# GBK）编码，本端按 UTF-8 解码会把非 ASCII 路径解坏；第一行先关掉 PowerShell
# 首次启动模块的进度记录（以 CLIXML 写到 stderr 的噪音）。传给 python 的 $code
# 里只用单引号：PowerShell 5.1 给原生命令传参不转义内层双引号，双引号会被命令行
# 解析吃掉。找到 3.10 以上的解释器给 python 与 pyver，没有只给空 python；config
# 是 %USERPROFILE% 下 ZCode 的配置文件路径，在不在都打印（空值＝不在）
PROBE_SCRIPT = r'''$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
$env:PYTHONIOENCODING = 'utf-8'
Write-Output ('LINK_PROBE computer=' + $env:COMPUTERNAME)
Write-Output ('LINK_PROBE userprofile=' + $env:USERPROFILE)
$code = "import sys;print(sys.executable);print('%d.%d' % sys.version_info[:2])"
$cands = @()
$portable = Join-Path $env:USERPROFILE '.link_anything\python\python.exe'
if (Test-Path $portable) { $cands += ,@($portable) }
if (Get-Command py -ErrorAction SilentlyContinue) { $cands += ,@('py', '-3') }
if (Get-Command python -ErrorAction SilentlyContinue) { $cands += ,@('python') }
if (Get-Command python3 -ErrorAction SilentlyContinue) { $cands += ,@('python3') }
foreach ($root in 'HKCU:\SOFTWARE\Python\PythonCore', 'HKLM:\SOFTWARE\Python\PythonCore', 'HKLM:\SOFTWARE\WOW6432Node\Python\PythonCore') {
  foreach ($v in (Get-ChildItem $root)) {
    $ip = (Get-ItemProperty ('Registry::' + $v.Name + '\InstallPath')).'(default)'
    if ($ip) {
      $exe = Join-Path $ip 'python.exe'
      if (Test-Path $exe) { $cands += ,@($exe) }
    }
  }
}
$found = ''
foreach ($c in $cands) {
  if ($c.Count -eq 2) { $out = & $c[0] $c[1] -c $code 2>$null } else { $out = & $c[0] -c $code 2>$null }
  if ($LASTEXITCODE -eq 0 -and $out -and @($out).Count -ge 2 -and [version](@($out)[1]) -ge [version]'3.10') {
    $found = @($out)[0]; Write-Output ('LINK_PROBE python=' + $found); Write-Output ('LINK_PROBE pyver=' + @($out)[1]); break
  }
}
if ($found -eq '') { Write-Output 'LINK_PROBE python=' }
$cfg = Join-Path $env:USERPROFILE '.zcode\cli\config.json'
if (Test-Path $cfg) { Write-Output ('LINK_PROBE config=' + $cfg) } else { Write-Output 'LINK_PROBE config=' }
'''


def parse_probe(out):
    """探环境脚本的输出解析成 dict：每个 LINK_PROBE <键>=<值> 行一个键（值可空），
    其余行不认。"""
    info = {}
    for line in out.splitlines():
        if line.startswith('LINK_PROBE '):
            key, _, value = line[len('LINK_PROBE '):].partition('=')
            info[key] = value
    return info


def clean_stderr(text):
    """stderr 里取第一行「人话」：按行切，丢掉空行；第一非空行以 <Objs 开头时是
    PowerShell 的 CLIXML 进度噪音，到 </Objs> 所在行为止整段丢掉；返回剩下的第一行
    （去首尾空白），没有就给 ''。"""
    lines = text.splitlines()
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines) and lines[i].strip().startswith('<Objs'):
        i += 1
        while i < len(lines) and '</Objs>' not in lines[i]:
            i += 1
        if i < len(lines):
            i += 1  # </Objs> 那一行也丢
    while i < len(lines) and not lines[i].strip():
        i += 1
    return lines[i].strip() if i < len(lines) else ''


def probe(host, port=None, key=None) -> dict:
    """在对面上探环境：机器名、用户目录、可用的 Python（3.10 以上）与 ZCode 的
    配置文件路径（键 computer／userprofile／python／pyver／config）。ssh 本身失败
    （退出码非 0、或输出里一行 LINK_PROBE 都没有）抛 SshError（stderr 里第一行
    人话，空给「对面没有回应」）；配置文件不在抛 SshError。对面没有 Python **不抛**
    （R41，真机预演抓到的缺陷）：原样返回解析结果（python 是空串、没有 pyver），由
    调用方（ensure_python）送便携版——在这里抛错会把 run_create／install_remote 拦在
    「连接」那一步，送便携版那步永远走不到。"""
    rc, out, err = run_ssh(
        host, port, key,
        'powershell -NoProfile -EncodedCommand ' + encoded_ps(PROBE_SCRIPT))
    if rc != 0 or 'LINK_PROBE' not in out:
        raise SshError(clean_stderr(err) or '对面没有回应')
    info = parse_probe(out)
    if not info.get('config'):
        raise SshError('没找到 ZCode 的配置文件，确认用的是登录 ZCode 的那个账户')
    return info


# ---- 对面安装：打包、远端写 JSON、sync 命令、反向隧道送文件、便携版 Python、
#      install_remote／uninstall_remote（2026-12-04 真机实测修订：对面的 sshd 上
#      标准输入不可用、scp／sftp 不通；可靠的是「中心 → 对面：反向隧道」与
#      「对面 → 中心：命令的标准输出」）----


def zip_link_dir() -> bytes:
    """把正在跑的这份 link/（本文件所在的包目录，不是仓库）打成 zip 的字节：条目名
    以 link/ 开头，不含 __pycache__ 与 *.pyc。条目时间戳固定（1980-01-01）——两次
    打包字节一致，隧道两端按哈希核对才立得住。"""
    import io
    import zipfile
    root = Path(__file__).resolve().parent
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for p in sorted(root.rglob('*'), key=lambda p: p.relative_to(root).as_posix()):
            if not p.is_file() or '__pycache__' in p.parts or p.name.endswith('.pyc'):
                continue
            info = zipfile.ZipInfo('link/' + p.relative_to(root).as_posix(),
                                   date_time=(1980, 1, 1, 0, 0, 0))
            z.writestr(info, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def ps_write_json(path, obj) -> str:
    """写远端 JSON 文件的一条命令（powershell -NoProfile -EncodedCommand <…>）：obj
    以 UTF-8（无 BOM）写到 path，目录不存在就建，成功打印 LINK_JSON_OK。路径与
    JSON 里的单引号写成两个；JSON 按 ensure_ascii 序列化（非 ASCII 变 \\uXXXX），
    整段脚本只有 ASCII，不依赖对面的代码页。"""
    body = json.dumps(obj, ensure_ascii=True)
    # Split-Path 不带 -LiteralPath：PowerShell 5.1 里 -Parent -LiteralPath 是非法
    # 参数组合（2026-12-04 真机实测）
    script = ("$dir = Split-Path -Parent '" + _ps_quote(path) + "'\n"
              "[IO.Directory]::CreateDirectory($dir) | Out-Null\n"
              "[IO.File]::WriteAllText('" + _ps_quote(path) + "', '" + _ps_quote(body)
              + "', (New-Object System.Text.UTF8Encoding $false))\n"
              "Write-Output 'LINK_JSON_OK'")
    return 'powershell -NoProfile -EncodedCommand ' + encoded_ps(script)


def sync_command(py, cli, machine, url=None, style='cmd') -> str:
    """对面定时跑的同步命令行（router 经 ssh 下发）：<py> <cli> sync --machine <机器名>；
    给了 url 再接 --url——对面的 sshd 标准输入不可用（真机实测），同步请求改经反向
    隧道让对面用 HTTP 取，应答走标准输出。URL 只含 127.0.0.1、令牌与文件名，不带
    cmd 的元字符，裸拼即可。style='posix' 时各段按 POSIX shell 规则引用。"""
    q = quote_sh if style == 'posix' else quote_cmd
    command = q([py, cli, 'sync', '--machine', machine])
    if url:
        command += ' --url ' + url
    return command


class _Progress:
    """一段传送过了多少字节（中心这边数）：传送线程每秒读一次判卡死、写进度；界面拿它算百分比。"""

    def __init__(self):
        self.done = 0


# Content-Length 只能恰好是一串 ASCII 数字（\A…\Z：$ 会放过尾随换行；不拿 int() 判——它接受 '5_0' 与全角数字）
_LENGTH_RE = re.compile(r'\A[0-9]+\Z')
# 大文件传送的读写块：1 MiB——内存占用与文件大小无关
XFER_CHUNK = 1 << 20


class FileServer:
    """临时 HTTP 文件服务（中心的 127.0.0.1 随机端口）：只给 add／add_file／receive 进来的名字，
    路径形如 /<令牌>/<文件名>（令牌每次实例都换），别的一律 404、不列目录、不记访问日志。
    with FileServer() as fs: 用，退出 with 停服务、端口放掉。三种条目：
    - add(name, bytes)：整份在内存，GET 一次发完（同步请求、送代码包——原有的形状，一个字没变）；
    - add_file(name, 路径)：GET 时从磁盘一块一块发（专线「送」，文件可以到 1 GB）；
    - receive(name, 目录, 期望大小)：PUT 时把请求体一块一块写进 <目录>/<随机>.part（专线「取」）。
    与 sync.SshTransport、fetch_file、transfer.SshChannel 配套：对面经 ssh 反向隧道来访问。"""

    def __init__(self):
        import http.server  # 重件在方法里 import：钩子热路径不经这里（模块头注明的纪律）
        import secrets
        import threading
        server = self
        self._files = {}        # 名字 → bytes：整份在内存
        self._sends = {}        # 名字 → (路径, _Progress)：GET 时流式发
        self._recvs = {}        # 名字 → (.part 路径, 期望大小或 None, _Progress)：PUT 时流式收
        self._token = secrets.token_urlsafe(16)

        def _drop(path):
            try:
                Path(path).unlink()
            except OSError:
                pass

        class _Handler(http.server.BaseHTTPRequestHandler):

            def log_message(self, *_args):
                pass  # 不记访问日志

            def _name(self):
                """这个请求要的名字：路径恰好是某个条目的 /<令牌>/<名字>；找不到给 None。"""
                for name in list(server._files) + list(server._sends) + list(server._recvs):
                    # list(...)：遍历时另一个线程可能加条目——照旧迭代整份快照
                    if self.path == server.url_path(name):
                        return name
                return None

            def _head(self, status, length):
                self.send_response(status)
                self.send_header('Content-Type', 'application/octet-stream')
                self.send_header('Content-Length', str(length))
                self.end_headers()

            def do_GET(self):
                name = self._name()
                if name is None:
                    self.send_error(404)
                    return
                if name in server._files:
                    data = server._files[name]
                    self._head(200, len(data))
                    self.wfile.write(data)
                    return
                if name not in server._sends:
                    self.send_error(404)   # 只在收（_recvs，PUT 还没到）的名下 GET：没有可发的
                    return
                path, progress = server._sends[name]
                try:
                    size = os.path.getsize(path)
                except OSError:
                    self.send_error(404)
                    return
                self._head(200, size)
                try:
                    with open(path, 'rb') as fin:
                        while True:
                            chunk = fin.read(XFER_CHUNK)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            progress.done += len(chunk)
                except OSError:
                    pass  # 对面半路断了：传送线程按退出码与进度判，这里只管收摊

            def do_PUT(self):
                self.close_connection = True
                name = self._name()
                if name is None or name not in server._recvs:
                    self.send_error(404)
                    return
                part, expected, progress = server._recvs[name]
                length = self.headers.get('Content-Length')
                if (length is None or not _LENGTH_RE.match(length)
                        or (expected is not None and int(length) != expected)):
                    self.send_error(400, 'bad length')
                    return
                need = int(length)
                try:
                    part.parent.mkdir(parents=True, exist_ok=True)
                    with open(part, 'wb') as out:
                        while need > 0:
                            chunk = self.rfile.read(min(need, XFER_CHUNK))
                            if not chunk:
                                raise ConnectionError('body ended early')
                            out.write(chunk)
                            need -= len(chunk)
                            progress.done += len(chunk)
                except OSError:
                    _drop(part)   # 半路断了：这份不算，回应也多半送不到；传送线程按进度与退出码判
                    return
                self._head(200, 2)
                self.wfile.write(b'OK')

        class _Server(http.server.ThreadingHTTPServer):

            def handle_error(self, request, client_address):
                exc = sys.exc_info()[1]
                if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
                    return  # 对面半路断开不是服务的错，不打 traceback
                super().handle_error(request, client_address)

        self._httpd = _Server(('127.0.0.1', 0), _Handler)
        self.port = self._httpd.server_address[1]
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def add(self, name, data):
        """放一个可下载的文件（bytes）——整份在内存，原有的形状。"""
        self._files[name] = data

    def add_file(self, name, path):
        """放一个从磁盘流式发的大文件：GET 时一块一块读。返回进度对象（.done 是已发字节）。"""
        progress = _Progress()
        self._sends[name] = (Path(path), progress)
        return progress

    def receive(self, name, dest_dir, expected_size=None):
        """收一个对面 PUT 上来的大文件：流式写进 dest_dir 下的 <随机>.part。
        expected_size 给了就对 Content-Length，不等就拒收。返回（进度对象, 那个 .part 的路径）；
        调用方核对后自己改名。"""
        progress = _Progress()
        part = Path(dest_dir) / ('%s.part' % uuid.uuid4().hex)
        self._recvs[name] = (part, expected_size, progress)
        return progress, part

    def url_path(self, name):
        """这个文件的下载路径：/<令牌>/<文件名>。"""
        return '/%s/%s' % (self._token, name)

    def close(self):
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        self._files.clear()
        self._sends.clear()
        self._recvs.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def popen_tunnel_ssh(host, port=None, key=None, *, remote_port, center_port, command=None):
    """起一条带反向隧道的 ssh 但不等它结束（专线传送用）：返回 Popen，标准输出与标准错误都进管道。
    传送线程自己盯进度、按时杀它（run_tunnel_ssh 是等它结束的那一个）。同样不带标准输入、无窗口。"""
    import subprocess
    argv = tunnel_argv(host, port, key, remote_port=remote_port, center_port=center_port,
                       command=command)
    return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=_no_window())


def blob_port(machine) -> int:
    """专线在对面上的上端口：40000 + crc32(机器名) % 20000——与同步用的 20000–39999 错开，
    传送与对账各走各的隧道，互不抢端口。"""
    import zlib
    return 40000 + zlib.crc32(machine.encode('ascii')) % 20000


def blob_fetch_command(py, cli, machine, sha, size, url, style='cmd') -> str:
    """对面取一个文件的命令行（中心→对面）：<py> <cli> blob-fetch --machine M --sha S --size N --url U。
    形状同 sync_command：quote_cmd 之后接 --url；机器名、指纹、大小、URL 全是 ASCII，裸拼即可。
    style='posix' 时各段按 POSIX shell 规则引用。"""
    q = quote_sh if style == 'posix' else quote_cmd
    return q([py, cli, 'blob-fetch', '--machine', machine, '--sha', sha,
              '--size', str(int(size))]) + ' --url ' + url


def blob_send_command(py, cli, machine, sha, url, style='cmd') -> str:
    """对面回传一个文件的命令行（对面→中心）：<py> <cli> blob-send --machine M --sha S --url U。
    style='posix' 时各段按 POSIX shell 规则引用。"""
    q = quote_sh if style == 'posix' else quote_cmd
    return q([py, cli, 'blob-send', '--machine', machine, '--sha', sha]) + ' --url ' + url


def tunnel_argv(host, port=None, key=None, *, remote_port, center_port, command=None):
    """ssh 命令行带一条反向隧道：对面的 <remote_port> 转回中心的 <center_port>
    （对面访问自己的 127.0.0.1:<remote_port>，连接落到中心的 127.0.0.1:<center_port>）。
    ExitOnForwardFailure=yes 让隧道建不起来时 ssh 直接失败（stderr 里的
    forwarding failed，fetch_file 换个端口重试）。两项都放在 host 之前。"""
    argv = ssh_argv(host, port, key, command)
    forward = ['-o', 'ExitOnForwardFailure=yes',
               '-R', '127.0.0.1:%s:127.0.0.1:%s' % (remote_port, center_port)]
    return argv[:-2] + forward + argv[-2:]


def run_tunnel_ssh(host, port=None, key=None, *, remote_port, center_port, command=None,
                   timeout=20.0):
    """跑一条带反向隧道的 ssh 命令：返回值与超时行为同 run_ssh，但不带标准输入
    （真机实测对面的 sshd 上标准输入不可用）。"""
    import subprocess
    argv = tunnel_argv(host, port, key, remote_port=remote_port, center_port=center_port,
                       command=command)
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout,
                              creationflags=_no_window())
    except subprocess.TimeoutExpired:
        raise SshError('超时')
    return (done.returncode, _decode_remote(done.stdout), _decode_remote(done.stderr))


# 对面跑 Python 下载用的代码（一行，分号分隔；python 代码里只用单引号——cmd 这条
# 路上 C 运行库解析命令行会吃参数内层的双引号）。下载超时是 %d 占位，fetch_file 按
# 自己的 timeout 形参注入（% 格式化——代码里有 ProxyHandler({})，str.format 会把
# 它当占位符）。2026-12-04 真机实测：Windows 的 Python 会读系统代理，内网机器的
# 代理例外名单不放 127.*，不经禁代理的下载会被发去代理（RemoteDisconnected）——
# build_opener(ProxyHandler({})) 显式禁代理就通；对面的安全软件掐 Net.WebClient／
# Invoke-WebRequest／certutil，对面自己的 Python 不在掐的名单里。标准输出是 64 位
# 小写十六进制的 SHA-256，fetch_file 拿它与本地哈希对
PY_FETCH_CODE = ("import sys,os,urllib.request,hashlib;"
                 "o=urllib.request.build_opener(urllib.request.ProxyHandler({}));"
                 "os.makedirs(os.path.dirname(sys.argv[2]),exist_ok=True);"
                 "d=o.open(sys.argv[1],timeout=%d).read();"
                 "open(sys.argv[2],'wb').write(d);"
                 "print(hashlib.sha256(d).hexdigest())")

# 没有 Python 时的两小段 PowerShell（只在送便携版 Python 包本身时用；PowerShell
# 5.1 里 Split-Path -Parent -LiteralPath 是非法组合，目录由中心算好直接给）。只含
# ASCII（经 base64 传过去，不依赖对面的代码页）
ENSURE_DIR_SCRIPT = r'''$ProgressPreference = 'SilentlyContinue'
[IO.Directory]::CreateDirectory('{dir}') | Out-Null
'''

FILE_SHA_SCRIPT = r'''$ProgressPreference = 'SilentlyContinue'
Write-Output ('LINK_SHA ' + (Get-FileHash -LiteralPath '{dest}' -Algorithm SHA256).Hash.ToLowerInvariant())
'''


def _curl_fetch_command(url, dest, timeout):
    """没有 Python 时的下载命令：curl.exe 下载（Win10 1803 起自带，真机实测经隧道
    正常），成功后 Get-FileHash（纯 cmdlet，不走网络）报 LINK_SHA——&& 串成一条，
    curl 失败就不报哈希。"""
    sha_script = FILE_SHA_SCRIPT.format(dest=_ps_quote(dest))
    return ('curl.exe -s -S --max-time %d -o "%s" "%s"'
            ' && powershell -NoProfile -EncodedCommand %s'
            % (int(timeout), dest, url, encoded_ps(sha_script)))


def fetch_file(host, port=None, key=None, *, name, data, dest, timeout=120.0,
               remote_port=None, python=None) -> int:
    """把一段字节经反向隧道送到对面存成 dest（正斜杠路径）：中心这边起 FileServer，
    对面来下载。给了 python（对面上解释器的正斜杠路径）就跑 PY_FETCH_CODE（禁系统
    代理），标准输出是 SHA-256；没给（只在送便携版 Python 包本身时发生）先经一条
    编码 PowerShell 建好上级目录，再 curl.exe 下载、Get-FileHash 报 LINK_SHA。
    对面的上端口缺省由文件名算出来（稳定可预期），被占（stderr 含 forwarding
    failed）就 +1 再试一次。成没成以标准输出里的 64 位十六进制串与本地 sha256 对
    为准；ssh 退出码非 0 报 stderr 首行人话；返回实际用上的对面上端口。"""
    import hashlib
    import re
    import zlib
    if remote_port is None:
        remote_port = 20000 + zlib.crc32(name.encode('utf-8')) % 20000
    want = hashlib.sha256(data).hexdigest()
    if python is None:
        dir_script = ENSURE_DIR_SCRIPT.format(dir=_ps_quote(dest.rsplit('/', 1)[0]))
        rc, _out, err = run_ssh(host, port, key,
                                'powershell -NoProfile -EncodedCommand '
                                + encoded_ps(dir_script))
        if rc != 0:   # 目录没建好，下载必死在半路——当场报清楚，别让错误延迟发作
            raise SshError('对面建目录失败：' + (clean_stderr(err) or '退出码 %d' % rc))
    with FileServer() as fs:
        fs.add(name, data)
        for attempt in (remote_port, remote_port + 1):
            url = 'http://127.0.0.1:%s%s' % (attempt, fs.url_path(name))
            command = (quote_cmd([python, '-c', PY_FETCH_CODE % int(timeout), url, dest])
                       if python else _curl_fetch_command(url, dest, timeout))
            rc, out, err = run_tunnel_ssh(host, port, key, remote_port=attempt,
                                          center_port=fs.port, command=command,
                                          timeout=timeout)
            if 'forwarding failed' not in err.lower():
                break
        else:
            raise SshError('对面的端口 %s 被占用' % remote_port)
    m = re.search(r'[0-9a-f]{64}', out)
    if m and m.group(0) == want:
        return attempt
    if rc != 0:
        raise SshError(clean_stderr(err) or '对面取文件失败：' + name)
    raise SshError('对面收到的文件不完整：' + name)


# 官方便携版 Python（embeddable 包）：对面一台 Python 都没有时，从本机的 vendor/
# 送过去装好。本机没有这个包、或哈希对不上，就不送——ensure_python 报错让操作者
# 自己从 url 下载放好
BUNDLED_PYTHON = {'file': 'python-3.12.10-embed-amd64.zip',
                  'sha256': '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3',
                  'url': 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip',
                  'dir': 'python'}


def vendor_dir():
    """本机放官方便携版 Python 包的目录：install_root()/vendor（~/.link_anything/vendor）。"""
    return install_root() / 'vendor'


# 解便携版 Python 的 PowerShell（str.format 模板：{zip}、{dest}）。Expand-Archive
# -Force：目标目录已在也直接覆盖（便携版是幂等的）。try 块里先定
# $ErrorActionPreference = 'Stop'——Expand-Archive 在 PowerShell 5.1 报的是非终止性
# 错误，不定 Stop 的话 try/catch 接不住、失败也会往下走。成功删 zip、打印
# LINK_PY_OK，失败打印 LINK_PY_FAIL 加原因。只含 ASCII
UNZIP_PYTHON_SCRIPT = r'''$ProgressPreference = 'SilentlyContinue'
try {{
    $ErrorActionPreference = 'Stop'
    Expand-Archive -LiteralPath '{zip}' -DestinationPath '{dest}' -Force
    Remove-Item -LiteralPath '{zip}' -Force
    Write-Output 'LINK_PY_OK'
}} catch {{
    Write-Output ('LINK_PY_FAIL ' + $_.Exception.Message)
}}
'''


def ensure_python(store, machine, host=None, port=None, key=None, info=None,
                  timeout=120.0) -> dict:
    """保证对面有一个能用的 Python：info['python'] 非空就原样返回；为空则把本机
    vendor/ 里的官方便携版（本机先按 BUNDLED_PYTHON 的哈希核一遍）经隧道送到对面的
    .link_anything/ 解开，再跑一句版本探测，回填 python（正斜杠路径）与 pyver——
    返回新字典，不改传入的。本机没有包或哈希不对：报错（带下载地址），什么都不送；
    对面解不开、或版本探测跑不过：也报错。store 与 machine 是安装流程统一签名用的，
    记录回填在 install_remote。"""
    import hashlib
    import re
    if info is None:
        info = probe(host, port, key)
    if info.get('python'):
        return dict(info)   # 新字典：调用方在返回值上回填，改不到自己的 info
    hint = ('对面没找到 3.10 以上的 Python：把官方便携包放到本机 ~/.link_anything/vendor/ '
            '后重试（' + BUNDLED_PYTHON['url'] + '）')
    vzip = vendor_dir() / BUNDLED_PYTHON['file']
    if not vzip.is_file() or hashlib.sha256(
            vzip.read_bytes()).hexdigest() != BUNDLED_PYTHON['sha256']:
        raise SshError(hint)
    up = (info.get('userprofile') or '').replace('\\', '/')
    data = vzip.read_bytes()
    # 这里恰恰是对面没有 Python 的场合——送包本身不能用 python=，fetch_file 走 curl
    fetch_file(host, port, key, name=BUNDLED_PYTHON['file'], data=data,
               dest=up + '/.link_anything/' + BUNDLED_PYTHON['file'], timeout=timeout)
    script = UNZIP_PYTHON_SCRIPT.format(zip=_ps_quote(up + '/.link_anything/' + BUNDLED_PYTHON['file']),
                                        dest=_ps_quote(up + '/.link_anything/' + BUNDLED_PYTHON['dir']))
    rc, out, _err = run_ssh(host, port, key,
                            'powershell -NoProfile -EncodedCommand ' + encoded_ps(script),
                            timeout=60.0)
    if 'LINK_PY_OK' not in out:
        raise SshError('对面解不开便携版 Python')
    python = up + '/.link_anything/' + BUNDLED_PYTHON['dir'] + '/python.exe'
    # 代码里只能用单引号：cmd 这条路上 C 运行库解析命令行会吃参数内层的双引号
    # （与 PowerShell 5.1 传参同一个坑，2026-12-04 真机验证）；单引号是普通字符，
    # python 收到的仍是合法代码
    rc, out, _err = run_ssh(host, port, key,
                            quote_cmd([python, '-c',
                                       "import sys;print('%d.%d' % sys.version_info[:2])"]))
    ver = out.strip()
    if rc != 0 or not re.fullmatch(r'\d+\.\d+', ver):
        raise SshError('对面的便携版 Python 跑不起来')
    return dict(info, python=python, pyver=ver)


# 解代码包的 PowerShell（str.format 模板：{zip}、{dest}；zip 里的条目以 link/ 开头，
# 解开后落在 <dest>\link\…，dest 就是 <userprofile>\.link_anything）。try 块里先定
# $ErrorActionPreference = 'Stop'（同 UNZIP_PYTHON_SCRIPT 的注）。成功删 zip、
# 打印 LINK_UNZIP_OK，失败打印 LINK_UNZIP_FAIL 加原因。经 EncodedCommand 送、不读
# 标准输入——真机实测对面的 sshd 标准输入不可用。只含 ASCII
UNZIP_SCRIPT = r'''$ProgressPreference = 'SilentlyContinue'
try {{
    $ErrorActionPreference = 'Stop'
    Expand-Archive -LiteralPath '{zip}' -DestinationPath '{dest}' -Force
    Remove-Item -LiteralPath '{zip}' -Force
    Write-Output 'LINK_UNZIP_OK'
}} catch {{
    Write-Output ('LINK_UNZIP_FAIL ' + $_.Exception.Message)
}}
'''


def install_remote(store, machine, host=None, port=None, key=None, info=None) -> dict:
    """把中心正在跑的这份代码装到对面的 %USERPROFILE%\\.link_anything（免密 ssh；
    机器记录要先在，host／port／key 缺省取记录里的）。步骤：探环境 → 没有可用
    Python 就送便携版（ensure_python）→ 机器名校验（撞名、回显不符都拒）→ 记录落
    deploying → 代码包经反向隧道送过去、解开 → 写 install.json 与 data/machine.json
    → hooks on → sync-probe 自检 → 记录落 ready，返回整份记录。任何一步不成抛
    SshError（中文原因），记录停在当时的 phase。"""
    from link import machines, ops  # 会连带 store／ask 一串，钩子热路径不经这里
    rec = machines.get_machine(store, machine)
    if rec is None:
        raise SshError('机器记录不在：%s' % machine)
    host = host or rec.get('host')
    port = port if port is not None else rec.get('port')
    key = key if key is not None else rec.get('key')
    info = info or probe(host, port, key)
    info = ensure_python(store, machine, host, port, key, info=info)
    computer = info.get('computer')   # .get 不用 []：探测输出被截断缺这行时 KeyError 会
    if not computer:                  # 绕过 SshError 的落点、从流程线程裸抛
        raise SshError('探测输出里没有对面的计算机名')
    slug = machines.machine_slug(computer)
    problem = machines.slug_problem(slug, host, ops.this_machine(), store)
    if problem:
        raise SshError(problem)
    if slug != machine:
        raise SshError('对面回显的机器名与预期不一致')
    up = (info.get('userprofile') or '').replace('\\', '/')
    py = (info.get('python') or '').replace('\\', '/')
    cli = up + '/.link_anything/link/cli.py'
    config = (info.get('config') or '').replace('\\', '/')
    machines.update_machine(store, machine, computer=info['computer'], python=py, cli=cli,
                            config=config, python_version=info.get('pyver', ''),
                            phase='deploying')
    zip_dest = up + '/.link_anything/link-code.zip'
    # 走到这里 ensure_python 已保证对面有 Python——下载用对面的 Python（禁系统代理）
    fetch_file(host, port, key, name='link-code.zip', data=zip_link_dir(),
               dest=zip_dest, timeout=120.0, python=py)
    script = UNZIP_SCRIPT.format(zip=_ps_quote(zip_dest),
                                 dest=_ps_quote(up + '/.link_anything'))
    rc, out, err = run_ssh(host, port, key,
                           'powershell -NoProfile -EncodedCommand ' + encoded_ps(script),
                           timeout=60.0)
    if 'LINK_UNZIP_OK' not in out:
        fail = ''
        for line in out.splitlines():
            if line.startswith('LINK_UNZIP_FAIL '):
                fail = line[len('LINK_UNZIP_FAIL '):].strip()
                break
        raise SshError('对面解不开代码包：' + (fail or clean_stderr(err) or '原因不明'))
    ts = now()
    rc, out, err = run_ssh(host, port, key,
                           ps_write_json(up + '/.link_anything/install.json',
                                         {'python': py, 'cli': cli, 'installed_at': ts}))
    if 'LINK_JSON_OK' not in out:
        raise SshError('对面写 install.json 失败：' + (clean_stderr(err) or '原因不明'))
    rc, out, err = run_ssh(host, port, key,
                           ps_write_json(up + '/.link_anything/data/machine.json',
                                         {'machine': machine, 'installed_at': ts}))
    if 'LINK_JSON_OK' not in out:
        raise SshError('对面写 machine.json 失败：' + (clean_stderr(err) or '原因不明'))
    rc, _out, err = run_ssh(host, port, key, quote_cmd([py, cli, 'hooks', 'on']))
    if rc != 0:
        raise SshError('对面装钩子失败：' + (clean_stderr(err) or '退出码 %d' % rc))
    machines.update_machine(store, machine, hooks_installed=True, deployed_at=now())
    rc, out, err = run_ssh(host, port, key, quote_cmd([py, cli, 'sync-probe']))
    first = out.splitlines()[0].strip() if out.splitlines() else ''
    if not first.startswith('LINK_SYNC_PROBE machine=' + machine):
        raise SshError('对面自检失败：' + (first or clean_stderr(err) or '对面没有回应'))
    machines.update_machine(store, machine, phase='ready')
    return machines.get_machine(store, machine)


# ---- POSIX 对面：探环境、打包（tar）与远程安装（Linux 容器经 ssh）----

# 探 POSIX 对面环境的固定 sh 脚本（不含用户输入）。逐行 LINK_PROBE <键>=<值>；
# config 与 server 只在存在时打印（缺行＝没有）；没有 python3 也打印空 python。
POSIX_PROBE_SCRIPT = r'''printf 'LINK_PROBE os=%s\n' "$(uname -s 2>/dev/null)"
printf 'LINK_PROBE user=%s\n' "$(id -un 2>/dev/null)"
printf 'LINK_PROBE home=%s\n' "$HOME"
py=$(command -v python3 2>/dev/null)
printf 'LINK_PROBE python=%s\n' "$py"
if [ -n "$py" ]; then
  printf 'LINK_PROBE pyver=%s\n' "$("$py" -c 'import sys;print("%d.%d.%d" % sys.version_info[:3])' 2>/dev/null)"
fi
if [ -f "$HOME/.zcode/cli/config.json" ]; then
  printf 'LINK_PROBE config=%s\n' "$HOME/.zcode/cli/config.json"
fi
if [ -d "$HOME/.zcode/server" ]; then
  printf 'LINK_PROBE server=%s\n' "$HOME/.zcode/server"
fi
printf 'LINK_PROBE host=%s\n' "$(uname -n 2>/dev/null)"
'''


def posix_probe(host, port=None, key=None) -> dict:
    """探 POSIX 对面的环境：返回 os／user／home／python／pyver／config／server／host
    八个键（缺的值补空串）。ssh 失败（退出码非 0 或输出无 LINK_PROBE 行）抛
    SshError(stderr 首行人话，空给「对面没有回应」）；不是 Linux、没有 python3、
    python3 低于 3.10、没有 ZCode 的配置或服务目录，都抛 SshError（中文原因）。"""
    rc, out, err = run_ssh(host, port, key, POSIX_PROBE_SCRIPT)
    if rc != 0 or 'LINK_PROBE ' not in out:
        raise SshError(clean_stderr(err) or '对面没有回应')
    info = parse_probe(out)
    if info.get('os') != 'Linux':
        raise SshError('对面不是 Linux：%s' % (info.get('os') or ''))
    if not info.get('python'):
        raise SshError('对面没有 python3')
    pyver = info.get('pyver') or ''
    try:
        major, minor = (int(x) for x in pyver.split('.')[:2])
    except ValueError:
        major, minor = 0, 0
    if (major, minor) < (3, 10):
        raise SshError('对面没有 3.10 以上的 python3：%s' % pyver)
    if not info.get('config'):
        raise SshError('对面没有 ZCode 的配置文件：$HOME/.zcode/cli/config.json')
    if not info.get('server'):
        raise SshError('对面没有 ZCode 的服务目录：$HOME/.zcode/server')
    return {k: info.get(k, '') for k in
            ('os', 'user', 'home', 'python', 'pyver', 'config', 'server', 'host')}


def tar_link_dir() -> bytes:
    """把正在跑的这份 link/ 打成 tar 的字节：条目名以 link/ 开头，不含 __pycache__
    与 *.pyc，按相对路径排序（确定性）。POSIX 对面用 tar -C <root> -xf - 解开。"""
    import io
    import tarfile
    root = Path(__file__).resolve().parent
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as tf:
        for p in sorted(root.rglob('*'), key=lambda p: p.relative_to(root).as_posix()):
            if not p.is_file() or '__pycache__' in p.parts or p.name.endswith('.pyc'):
                continue
            tf.add(p, arcname='link/' + p.relative_to(root).as_posix())
    return buf.getvalue()


def install_remote_posix(store, machine, host=None, port=None, key=None, info=None) -> dict:
    """把这份代码装到 POSIX 对面（Linux 容器经 ssh）：mkdir 建根 → tar 经 ssh 标准
    输入解开 → 写 install.json 与 data/machine.json → hooks on → sync-probe 自检 →
    记录落 ready，返回整份记录。host／port／key 缺省取机器记录；info 缺省先
    posix_probe。机器名用对面 hostname 规范化后查重（机器名是表单起的，不核对回显）。
    任何一步不成抛 SshError（中文原因）。"""
    from link import machines, ops
    rec = machines.get_machine(store, machine)
    if rec is None:
        raise SshError('机器记录不在：%s' % machine)
    host = host or rec.get('host')
    port = port if port is not None else rec.get('port')
    key = key if key is not None else rec.get('key')
    info = info or posix_probe(host, port, key)
    home = info.get('home')
    if not isinstance(home, str) or not home:
        raise SshError('对面没有 $HOME，无法确定安装目录')
    home = home.rstrip('/')
    root = home + '/.link_anything'
    py = info['python']
    cli = root + '/link/cli.py'
    slug = machines.machine_slug(info.get('host') or machine)
    problem = machines.slug_problem(slug, host, ops.this_machine(), store)
    if problem:
        raise SshError(problem)
    machines.update_machine(store, machine, computer=info.get('host') or '', python=py,
                            cli=cli, config=info['config'],
                            python_version=info.get('pyver', ''), phase='deploying')
    rc, _out, err = run_ssh(host, port, key, 'mkdir -p ' + shlex.quote(root))
    if rc != 0:
        raise SshError('对面建目录失败：' + (clean_stderr(err) or '退出码 %d' % rc))
    rc, _out, err = run_ssh(host, port, key, 'tar -C %s -xf -' % shlex.quote(root),
                            stdin=tar_link_dir(), timeout=120.0)
    if rc != 0:
        raise SshError('代码包送不过去：' + (clean_stderr(err) or '退出码 %d' % rc))
    ts = now()

    def _write_json(path, obj, label):
        data = json.dumps(obj, ensure_ascii=True).encode('ascii')
        parent = path.rsplit('/', 1)[0]
        command = 'mkdir -p %s && cat > %s' % (shlex.quote(parent), shlex.quote(path))
        rc, _out, err = run_ssh(host, port, key, command, stdin=data)
        if rc != 0:
            raise SshError('对面写 %s 失败：%s' % (label, clean_stderr(err) or '退出码 %d' % rc))

    _write_json(root + '/install.json',
                {'python': py, 'cli': cli, 'installed_at': ts}, 'install.json')
    _write_json(root + '/data/machine.json',
                {'machine': machine, 'kind': 'source', 'installed_at': ts}, 'machine.json')
    rc, _out, err = run_ssh(host, port, key, quote_sh([py, cli, 'hooks', 'on']))
    if rc != 0:
        raise SshError('对面装钩子失败：' + (clean_stderr(err) or '退出码 %d' % rc))
    machines.update_machine(store, machine, hooks_installed=True, deployed_at=now())
    rc, out, err = run_ssh(host, port, key, quote_sh([py, cli, 'sync-probe']))
    first = out.splitlines()[0].strip() if out.splitlines() else ''
    if not first.startswith('LINK_SYNC_PROBE machine=' + machine):
        raise SshError('对面自检失败：' + (first or clean_stderr(err) or '对面没有回应'))
    machines.update_machine(store, machine, phase='ready')
    return machines.get_machine(store, machine)


def uninstall_remote(store, machine) -> bool:
    """卸掉对面的钩子（hooks off）：退出码 0 为真。机器记录不动——phase 与
    hooks_installed 归界面流程（后面任务的收尾）。记录里还没有安装信息（没装过）
    报 SshError。"""
    from link import machines  # 同 install_remote：不进钩子热路径
    rec = machines.get_machine(store, machine) or {}
    py, cli = rec.get('python'), rec.get('cli')
    if not py or not cli:
        raise SshError('对面还没有安装信息：%s' % machine)
    style = 'posix' if rec.get('kind') == 'source' else 'cmd'
    rc, _out, _err = run_ssh(rec.get('host'), rec.get('port'), rec.get('key'),
                             (quote_sh if style == 'posix' else quote_cmd)(
                                 [py, cli, 'hooks', 'off']))
    return rc == 0


# 公钥部署的 PowerShell（str.format 的模板：{pubkey} 是占位，PowerShell 自己的花
# 括号都写成双份）。把公钥那一行追加到用户目录的 authorized_keys（没有就建目录与
# 文件，已含同一行就不重复）；当前账户在 Administrators 组里时同时追加到
# C:\ProgramData\ssh\administrators_authorized_keys（Windows 的 ssh 服务对管理员
# 账户默认不读用户目录那份），并用 icacls 把它的权限收成只给 SYSTEM 与
# Administrators；全部成功打印 LINK_KEY_OK，任一步失败打印 LINK_KEY_FAIL 与原因。
# 只含 ASCII（经 base64 传过去），中文说明放界面上
KEY_DEPLOY_SCRIPT = r'''$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Stop'
$fail = ''
try {{
    $line = '{pubkey}'
    $dir = Join-Path $env:USERPROFILE '.ssh'
    if (-not (Test-Path $dir)) {{ New-Item -ItemType Directory -Path $dir -Force | Out-Null }}
    $userKey = Join-Path $dir 'authorized_keys'
    $userText = if (Test-Path $userKey) {{ [string](Get-Content $userKey -Raw) }} else {{ '' }}
    if ($userText.Length -gt 0 -and -not $userText.EndsWith("`n")) {{ Add-Content -Path $userKey -Value '' -Encoding ascii }}
    if (-not $userText.Contains($line)) {{ Add-Content -Path $userKey -Value $line -Encoding ascii }}
    if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('Administrators')) {{
        $adminKey = 'C:\ProgramData\ssh\administrators_authorized_keys'
        $adminText = if (Test-Path $adminKey) {{ [string](Get-Content $adminKey -Raw) }} else {{ '' }}
        if ($adminText.Length -gt 0 -and -not $adminText.EndsWith("`n")) {{ Add-Content -Path $adminKey -Value '' -Encoding ascii }}
        if (-not $adminText.Contains($line)) {{ Add-Content -Path $adminKey -Value $line -Encoding ascii }}
        icacls $adminKey /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F" | Out-Null
        if ($LASTEXITCODE -ne 0) {{ $fail = 'icacls exit ' + $LASTEXITCODE }}
    }}
}} catch {{
    $fail = $_.Exception.Message
}}
if ($fail -eq '') {{ Write-Output 'LINK_KEY_OK' }} else {{ Write-Output ('LINK_KEY_FAIL ' + $fail) }}
'''


def ssh_dir():
    """本机的 ~/.ssh：公钥列表、读公钥、生成密钥与界面拼密钥路径都从它取。"""
    return Path.home() / '.ssh'


def pubkey_choices() -> list:
    """本机 ~/.ssh 里现有公钥的名字（*.pub 的文件名去掉 .pub，按名字排序）；目录
    不在给空列表——本机还没生成过任何密钥。"""
    d = ssh_dir()
    if not d.is_dir():
        return []
    return sorted(p.name[:-4] for p in d.glob('*.pub') if p.is_file())


# 公钥那一行的形状：第一段是以 ssh-／ecdsa-／sk- 开头的密钥类型，第二段是不含空白与
# 引号的 base64（注释段任意）。read_pubkey 按它把关——公钥会被拼进部署脚本的单引号
# 字符串里，不成形的值会撕开模板（.pub 文件手改坏、别的工具写进去的东西都拦在门外）
_PUBKEY_TYPE_RE = re.compile(r'\A(?:ssh-|ecdsa-|sk-)')
_PUBKEY_B64_RE = re.compile(r'\A[A-Za-z0-9+/=]+\Z')


def read_pubkey(name) -> str:
    """读一把公钥的内容（authorized_keys 里的那一行，去掉首尾空白）；不成形（空文件、
    只有一个词、认不出的密钥类型、第二段不是 base64 或带撇号）抛 SshError——那类值
    会把部署脚本里的单引号字符串撕开，安装／部署公钥必败且报难读的解析错误。"""
    line = (ssh_dir() / (name + '.pub')).read_text(encoding='utf-8').strip()
    parts = line.split()
    if (len(parts) < 2 or not _PUBKEY_TYPE_RE.match(parts[0])
            or not _PUBKEY_B64_RE.match(parts[1])):
        raise SshError('公钥文件不成形：%s.pub' % name)
    return line


def new_key() -> str:
    """本机没有 link_ed25519 就生成一把（ed25519、空口令），返回名字；已存在就
    复用（spec §5.4）。"""
    import subprocess
    name = 'link_ed25519'
    path = ssh_dir() / name
    if path.exists():
        return name
    path.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(['ssh-keygen', '-t', 'ed25519', '-N', '', '-f', str(path)])
    if done.returncode != 0:
        raise RuntimeError('生成密钥失败：ssh-keygen 退出码 %d' % done.returncode)
    return name


def key_has_passphrase(key_path: str) -> bool:
    """这把私钥（路径）要不要口令：ssh-keygen -y -P "" 试解一次公开部分，退出码非 0
    （要口令，或根本不是私钥文件）就算有。流程线程用它决定要不要弹部署公钥的窗口。"""
    import subprocess
    done = subprocess.run(['ssh-keygen', '-y', '-P', '', '-f', str(key_path)],
                          capture_output=True)
    return done.returncode != 0


def pop_key_deploy(host, port, pubkey, title):
    """弹一个新的控制台窗口，让操作者亲手在对面上部署公钥：窗口里跑 ssh（禁公钥
    认证、只许键盘交互与密码、最多问三次密码、首次连这台主机时的信任提问也在这
    窗口里答），远端命令是 KEY_DEPLOY_SCRIPT 编码后的 PowerShell，成功打印
    LINK_KEY_OK、失败打印 LINK_KEY_FAIL。密码只在窗口里过操作者的手——link 不读、
    不传、不存。/k 让窗口留着，操作者看得到结果；窗口标题固定为「link：部署公钥」，
    不再拼目标（host 曾被拼进标题、随后进 cmd 的命令行，& 一类元字符不加引号会把
    命令行撕开）。返回 Popen（窗口是异步的，界面进程另行轮询免密登录）。

    标题用 cmd 的 title 命令放进 /k 的命令行里，与 ssh 用 & 串起来：subprocess
    的 STARTUPINFO 不透传 lpTitle（只认 dwFlags／hStd*／wShowWindow／
    lpAttributeList），走不了那条路。标题按空格拆成多个 argv 元素——整串带空格
    会被 Popen 加引号，而 title 把引号原样留在标题里；拆成词则原样落进标题。"""
    import subprocess
    script = KEY_DEPLOY_SCRIPT.format(pubkey=_ps_quote(pubkey))
    command = 'powershell -NoProfile -EncodedCommand ' + encoded_ps(script)
    argv = [COMSPEC, '/k', 'title'] + title.split()
    argv += ['&', ssh_exe()]
    if port:
        argv += ['-p', str(port)]
    argv += ['-o', 'PubkeyAuthentication=no',
             '-o', 'PreferredAuthentications=keyboard-interactive,password',
             '-o', 'NumberOfPasswordPrompts=3',
             '-o', 'StrictHostKeyChecking=ask',
             host, command]
    return subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_CONSOLE)
