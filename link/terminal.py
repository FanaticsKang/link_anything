"""由本机 UI 服务持有的 ConPTY 终端。项目目录只作工作目录，输入只写伪终端。"""
from collections import deque
import ctypes
from itertools import islice
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
import time


MAX_CHARS = 1024 * 1024
LEASE_SECONDS = 5
RUNTIMES = ('claude', 'codex', 'dsh')


def _dsh_profile() -> str:
    """保留已安装交互插件的配置名，不调用重建或覆盖配置的启动参数。"""
    profiles = Path(os.environ.get('DSH_HOME') or Path.home() / '.dsh') / 'profiles'
    if (profiles / 'tui').is_dir():
        return 'tui'
    for package in sorted(profiles.glob('*/package.json')):
        try:
            config = json.loads(package.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        deps = config.get('dependencies') if isinstance(config, dict) else None
        if isinstance(deps, dict) and '@deepseek-harness-tui/dsh-tui' in deps:
            return package.parent.name
    raise RuntimeError('没有找到 dsh 交互配置')


def launch_argv(runtime: str) -> list[str]:
    """只找用户和系统安装目录，不经项目目录、命令解释器或 npm 的 cmd 包装。"""
    if runtime not in RUNTIMES:
        raise ValueError('未知终端类型')
    if runtime == 'claude':
        args = [Path.home() / '.local/bin/claude.exe']
    else:
        npm = Path(os.environ.get('APPDATA') or Path.home() / 'AppData/Roaming') / 'npm'
        node = npm / 'node.exe'
        if not node.is_file():
            node = Path(os.environ.get('PROGRAMFILES') or r'C:\Program Files') / 'nodejs/node.exe'
        script = '@openai/codex/bin/codex.js' if runtime == 'codex' else '@deepseek-ai/dsh/lib/bin.js'
        args = [node, npm / 'node_modules' / script]
    if any(not path.is_absolute() or not path.is_file() for path in args):
        raise RuntimeError(f'未找到 {runtime} 所需的本机程序')
    argv = [str(path) for path in args]
    if runtime == 'dsh':
        argv.extend(['--profile', _dsh_profile()])
    return argv


def _environment(tid, data_root):
    # 排除外层 CLI 的身份、管理凭据和父会话管道，保留模型客户端自己的配置。
    inherited = ('CLAUDE_CODE_SESSION_ID', 'CLAUDECODE', 'DSH_SESSION_ID', 'ZCODE_SESSION_ID')
    env = {key: value for key, value in os.environ.items()
           if key.upper() not in inherited and not key.upper().startswith(
               ('LINK_', 'CENTER_', 'CODEX_THREAD_', 'CODEX_SESSION_', 'CODEX_APP_', 'CODEX_MCP_PARENT_'))}
    env.update(TERM='xterm-256color', LINK_TERMINAL_ID=tid)
    if data_root is not None:
        env['LINK_DATA'] = str(data_root.resolve())
    return '\0'.join(f'{key}={value}' for key, value in sorted(env.items())) + '\0'


def _check_size(cols, rows):
    if type(cols) is not int or type(rows) is not int or not (1 <= cols <= 1000 and 1 <= rows <= 500):
        raise ValueError('终端尺寸无效')


def _own_process_tree(pty):
    """每个内嵌进程单独加入 Windows 作业对象，退出时连同 npm 启动的子进程一起结束。"""
    import _winapi
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.restype = ctypes.c_void_p
    job = ctypes.c_void_p(kernel.CreateJobObjectW(None, None))
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        handle = _winapi.OpenProcess(0x0101, False, pty.pid)
        try:
            if pty.isalive() and not kernel.AssignProcessToJobObject(job, ctypes.c_void_p(handle)):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _winapi.CloseHandle(handle)
    except OSError:
        kernel.CloseHandle(job)
        if pty.isalive():
            raise
        return None
    return job


def _spawn(root, argv, cols, rows, env):
    try:
        from winpty import Backend, PTY
    except ImportError as exc:
        raise RuntimeError('内嵌终端需要安装 requirements-terminal.txt') from exc
    # 直接使用底层 PTY，避免 PtyProcess 启动额外的本机转发端口。
    pty = PTY(cols, rows, backend=Backend.ConPTY)
    cmdline = ' ' + subprocess.list2cmdline(argv[1:]) if len(argv) > 1 else None
    if not pty.spawn(argv[0], cmdline=cmdline, cwd=str(root), env=env):
        raise RuntimeError('终端启动失败')
    try:
        return pty, _own_process_tree(pty)
    except OSError:
        if pty.isalive():
            os.kill(pty.pid, 1)
        raise


class _Terminal:
    def __init__(self, tid, project_id, runtime, client_id, pty, job):
        self.identity = dict(terminal_id=tid, project_id=project_id, runtime=runtime, pid=pty.pid)
        self.pty, self.job = pty, job
        self.changed = threading.Condition()
        self.input_lock = threading.Lock()
        self.owner = client_id
        self.lease_until = time.monotonic() + LEASE_SECONDS
        self.read_only = self.exited = False
        self.seq = self.cursor = self.chars = 0
        self.chunks = deque()
        self.reader = threading.Thread(target=self._drain, daemon=True)
        self.reader.start()

    def _drain(self):
        try:
            while True:
                data = self.pty.read(blocking=True)
                if data:
                    with self.changed:
                        self.chunks.append(data)
                        self.cursor += 1
                        self.chars += len(data)
                        while self.chars > MAX_CHARS:
                            self.chars -= len(self.chunks.popleft())
                        self.changed.notify_all()
                if self.pty.iseof():
                    break
        except Exception:
            # ConPTY 的管道断开也可能表现为读取异常，不把终端内容写进日志。
            pass
        finally:
            with self.changed:
                self.exited = True
                self.changed.notify_all()

    def info(self):
        with self.changed:
            return dict(self.identity, read_only=self.read_only, exited=self.exited, seq=self.seq)

    def read(self, after, client_id, timeout):
        with self.changed:
            if type(after) is not int or not 0 <= after <= self.cursor:
                raise ValueError('终端游标无效')
            now = time.monotonic()
            if self.owner == client_id or self.lease_until <= now:
                self.owner = client_id
                self.lease_until = now + LEASE_SECONDS
            self.changed.wait_for(lambda: self.cursor > after or self.exited, timeout)
            # 游标按完整块计数。只遍历本次需回放的后缀。
            pending = self.cursor - after
            parts = list(islice(reversed(self.chunks), pending))
            return dict(next=self.cursor, data=''.join(reversed(parts)), gap=pending > len(parts),
                        exited=self.exited, seq=self.seq,
                        writable=self.owner == client_id and not self.read_only and not self.exited)

    def check_writer(self, client_id):
        if self.exited:
            raise RuntimeError('终端已经退出')
        if self.owner != client_id:
            raise PermissionError('其他页面正在操作终端')
        self.lease_until = time.monotonic() + LEASE_SECONDS

    def stop(self):
        if self.job:
            kernel = ctypes.windll.kernel32
            kernel.TerminateJobObject(self.job, 1)
            kernel.CloseHandle(self.job)
        self.reader.join(2)
        if self.reader.is_alive():
            self.pty.cancel_io()


class TerminalManager:
    """一个 UI 服务独占一组终端，页面断开只影响输入租约。"""

    def __init__(self, data_root: Path | None = None):
        self.data_root = data_root
        self._terminals = {}
        self._lock = threading.Lock()
        self._closed = False

    def open_terminal(self, root: Path, runtime: str, cols: int, rows: int,
                      *, project_id='', client_id='') -> str:
        _check_size(cols, rows)
        if runtime not in RUNTIMES or not root.is_dir():
            raise ValueError('终端类型或项目目录无效')
        root = root.resolve()
        tid = secrets.token_hex(16)
        with self._lock:
            if self._closed:
                raise RuntimeError('终端服务已关闭')
            argv = launch_argv(runtime)
            try:
                pty, job = _spawn(root, argv, cols, rows, _environment(tid, self.data_root))
            except RuntimeError:
                raise
            except Exception as exc:
                raise RuntimeError(f'无法启动 {runtime} 终端') from exc
            self._terminals[tid] = _Terminal(tid, project_id, runtime, client_id, pty, job)
        return tid

    def _get(self, terminal_id):
        with self._lock:
            return self._terminals[terminal_id]

    def info(self, terminal_id):
        return self._get(terminal_id).info()

    def list_terminals(self):
        with self._lock:
            return [item.info() for item in self._terminals.values()]

    def read(self, terminal_id, after, client_id='', timeout=1.0):
        return self._get(terminal_id).read(after, client_id, timeout)

    def write(self, terminal_id, data, seq, client_id=''):
        if type(seq) is not int or seq <= 0 or not isinstance(data, str) or not data:
            raise ValueError('终端输入或序号无效')
        item = self._get(terminal_id)
        with item.input_lock:
            with item.changed:
                item.check_writer(client_id)
                if item.read_only:
                    raise PermissionError('共享终端只读')
                if seq <= item.seq:
                    return item.seq
                if seq != item.seq + 1:
                    raise ValueError('终端输入序号不连续')
            try:
                item.pty.write(data)
            except Exception as exc:
                raise RuntimeError('终端输入失败') from exc
            with item.changed:
                item.seq = seq
                return item.seq

    def resize(self, terminal_id, cols, rows, client_id=''):
        _check_size(cols, rows)
        item = self._get(terminal_id)
        with item.input_lock:
            with item.changed:
                item.check_writer(client_id)
            try:
                item.pty.set_size(cols, rows)
            except Exception as exc:
                raise RuntimeError('终端尺寸调整失败') from exc

    def set_read_only(self, terminal_id, read_only: bool):
        item = self._get(terminal_id)
        with item.input_lock, item.changed:
            item.read_only = read_only
            item.changed.notify_all()

    def close(self, terminal_id):
        with self._lock:
            item = self._terminals.pop(terminal_id)
        item.stop()

    def shutdown(self):
        with self._lock:
            self._closed = True
            items, self._terminals = self._terminals, {}
        for item in items.values():
            item.stop()
