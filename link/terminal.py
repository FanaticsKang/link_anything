"""由本机 UI 服务持有的 ConPTY 终端。项目目录只作工作目录，输入只写伪终端。"""
from collections import deque
from contextlib import contextmanager
import ctypes
from itertools import islice
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time
import uuid

from link import provider_switch
from link.adapters import RUNTIMES, child_env


MAX_CHARS = 1024 * 1024
LEASE_SECONDS = 5
PASTE_MARKER = re.compile(r'\x1b\[(200|201)~|[\r\n]')
RESUME_HINTS = {
    'claude': r'claude --resume',
    'codex': r'codex resume',
    'dsh': r'(?:dsh-tui|dsh tui) --resume',
}
ANSI_CSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


def session_uuid(value):
    try:
        if not isinstance(value, str) or len(value) != 36:
            return ''
        parsed = str(uuid.UUID(value))
        return parsed if parsed == value.lower() else ''
    except ValueError:
        return ''


def launch_argv(runtime: str) -> list[str]:
    """只找用户和系统安装目录，不经项目目录、命令解释器或 npm 的 cmd 包装。"""
    if not isinstance(runtime, str) or runtime not in RUNTIMES:
        raise ValueError('未知终端类型')
    return RUNTIMES[runtime].launch_argv()


def _environment(tid, data_root, env=None):
    if env is None:
        env = child_env()
    # 托盘可能从无色宿主启动，内嵌终端本身支持 ANSI 真彩色。
    env.pop('NO_COLOR', None)
    env.update(TERM='xterm-256color', COLORTERM='truecolor', LINK_TERMINAL_ID=tid)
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


def _host_marker(tid, *, create=False):
    """命名事件由宿主持有。进程异常退出时系统关闭句柄，路由可据此撤回失联终端。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    name = 'Local\\link_anything_pty_' + tid
    if create:
        kernel.CreateEventW.restype = ctypes.c_void_p
        handle = kernel.CreateEventW(None, 1, 0, ctypes.c_wchar_p(name))
    else:
        kernel.OpenEventW.restype = ctypes.c_void_p
        handle = kernel.OpenEventW(0x100000, 0, ctypes.c_wchar_p(name))
        if not handle and ctypes.get_last_error() == 2:
            return None
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return ctypes.c_void_p(handle)


def host_alive(tid):
    if os.name != 'nt':
        return True
    handle = _host_marker(tid)
    if handle is None:
        return False
    ctypes.windll.kernel32.CloseHandle(handle)
    return True


class _Terminal:
    def __init__(self, tid, project_id, runtime, client_id, pty, job, resume_id, provider):
        self.identity = dict(terminal_id=tid, project_id=project_id, runtime=runtime, pid=pty.pid)
        self.pty, self.job = pty, job
        self.changed = threading.Condition()
        self.input_lock = threading.Lock()
        self.owner = client_id
        self.lease_until = time.monotonic() + LEASE_SECONDS
        self.read_only = self.exited = False
        self.seq = self.cursor = self.chars = 0
        self.pasting, self.paste_tail = False, ''
        self.chunks = deque()
        self.resume_id = resume_id
        self.provider = provider
        marker = _host_marker(tid, create=True) if os.name == 'nt' else None
        self.reader = threading.Thread(target=self._drain, args=(marker,), daemon=True)
        self.reader.start()

    def _drain(self, marker):
        try:
            while True:
                data = self.pty.read(blocking=True)
                if data:
                    with self.changed:
                        if self.identity['runtime'] == 'codex':
                            self.provider.observe_codex(data)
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
            if marker:
                ctypes.windll.kernel32.CloseHandle(marker)
            with self.changed:
                if self.provider.sid:
                    self.provider.refresh(self)
                if not self.resume_id:
                    # 原生 CLI 退出时会打印恢复命令，只提取最后一条命令中的 UUID。
                    tail = ANSI_CSI.sub('', ''.join(list(self.chunks)[-16:])).rstrip()
                    hint = RESUME_HINTS[self.identity['runtime']]
                    match = re.search(r'(?:^|[\r\n])\s*' + hint + r' ([0-9a-fA-F-]{36})$', tail)
                    if match:
                        self.resume_id = session_uuid(match[1])
                self.exited = True
                self.changed.notify_all()

    def info(self):
        with self.changed:
            self.provider.refresh(self)
            return dict(self.identity, read_only=self.read_only, exited=self.exited and not self.provider.locked,
                        seq=self.seq, can_resume=bool(self.resume_id), **self.provider.snapshot())

    def read(self, after, client_id, timeout, generation):
        with self.changed:
            self.provider.check_generation(generation)
            if type(after) is not int or not 0 <= after <= self.cursor:
                raise ValueError('终端游标无效')
            now = time.monotonic()
            if self.owner == client_id or self.lease_until <= now:
                self.owner = client_id
                self.lease_until = now + LEASE_SECONDS
            self.changed.wait_for(lambda: self.cursor > after or self.exited and not self.provider.locked, timeout)
            # 游标按完整块计数。只遍历本次需回放的后缀。
            pending = self.cursor - after
            parts = list(islice(reversed(self.chunks), pending))
            return dict(next=self.cursor, data=''.join(reversed(parts)), gap=pending > len(parts),
                        switch_state=self.provider.state,
                        exited=self.exited and not self.provider.locked, seq=self.seq, generation=generation,
                        writable=self.owner == client_id and not self.read_only and not self.exited
                        and not self.provider.locked)

    def check_writer(self, client_id, generation):
        self.provider.check_generation(generation)
        if self.provider.locked:
            raise RuntimeError('正在切换供应商，请稍候')
        if self.exited:
            raise RuntimeError('终端已经退出')
        if self.owner != client_id:
            raise PermissionError('其他页面正在操作终端')
        self.lease_until = time.monotonic() + LEASE_SECONDS

    @contextmanager
    def input_channel(self):
        # 控制台背压期间不能发布，也不能让其他 HTTP 请求继续排队写入。
        # close 和 shutdown 不占用这把锁，用户仍可结束阻塞中的进程树。
        if not self.input_lock.acquire(timeout=.1):
            raise RuntimeError('终端输入尚未完成，请稍后重试')
        try:
            yield
        finally:
            self.input_lock.release()

    def stop(self):
        with self.changed:
            self.provider.closed.set()
            self.provider.release_marker()
            self.changed.notify_all()
            job, self.job = self.job, None
        if job:
            kernel = ctypes.windll.kernel32
            kernel.TerminateJobObject(job, 1)
            kernel.CloseHandle(job)
        self.reader.join(2)
        if self.reader.is_alive():
            self.pty.cancel_io()
            self.reader.join(1)
        self.provider.cleanup()


class TerminalManager:
    """一个 UI 服务独占一组终端，页面断开只影响输入租约。"""

    def __init__(self, data_root: Path | None = None):
        self.data_root = data_root
        self._terminals = {}
        self._lock = threading.Lock()
        self._closed = False

    def open_terminal(self, root: Path, runtime: str, cols: int, rows: int,
                      *, project_id='', client_id='', resume_id='', choice=None) -> str:
        _check_size(cols, rows)
        if not isinstance(runtime, str) or runtime not in RUNTIMES or not root.is_dir():
            raise ValueError('终端类型或项目目录无效')
        root = root.resolve()
        tid = secrets.token_hex(16)
        with self._lock:
            if self._closed:
                raise RuntimeError('终端服务已关闭')
            if resume_id:
                resume_id = session_uuid(resume_id)
                if not resume_id:
                    raise ValueError('请输入有效的原会话 UUID')
                if any(t.identity['runtime'] == runtime and t.resume_id == resume_id
                       and (not t.exited or t.provider.locked)
                       for t in self._terminals.values()):
                    raise ValueError('此会话已在工作台运行，请从项目列表打开')
                choice = provider_switch.saved(self.data_root, project_id, runtime, resume_id)
            item = self.start_process(tid, project_id, runtime, root, cols, rows, client_id, resume_id, choice)
            self._terminals[tid] = item
            item.provider.start(item)
        return tid

    def start_process(self, tid, project_id, runtime, root, cols, rows, client_id, resume_id, choice):
        argv = launch_argv(runtime)
        provider = provider_switch.ProviderSession(self.data_root, root, runtime, cols, rows, choice)
        try:
            env = child_env()
            argv = provider.prepare(argv, env, resume_id)
            pty, job = _spawn(root, argv, cols, rows, _environment(tid, self.data_root, env))
            return _Terminal(tid, project_id, runtime, client_id, pty, job, resume_id, provider)
        except Exception as exc:
            provider.cleanup()
            if isinstance(exc, (ValueError, RuntimeError)):
                raise
            raise RuntimeError(f'无法启动 {runtime} 终端') from exc

    def replace(self, previous, candidate):
        tid = previous.identity['terminal_id']
        with self._lock, previous.changed:
            if self._closed or self._terminals.get(tid) is not previous:
                raise RuntimeError('终端已关闭')
            candidate.owner, candidate.lease_until = previous.owner, previous.lease_until
            candidate.provider.generation = previous.provider.generation + 1
            candidate.provider.request_id = previous.provider.request_id
            candidate.provider.requests = previous.provider.requests
            self._terminals[tid] = candidate
        previous.stop()

    def remember_session(self, terminal_id, session_id):
        session_id = session_uuid(session_id)
        if not session_id:
            return
        item = self._get(terminal_id)
        with item.changed:
            if item.provider.sid and not item.provider.verified:
                return
            item.resume_id = session_id

    def resume_session_id(self, terminal_id):
        item = self._get(terminal_id)
        with item.changed:
            if not item.exited or item.provider.locked:
                raise ValueError('会话仍在运行')
            return item.resume_id

    def _get(self, terminal_id):
        with self._lock:
            return self._terminals[terminal_id]

    def info(self, terminal_id):
        return self._get(terminal_id).info()

    def list_terminals(self):
        with self._lock:
            return [item.info() for item in self._terminals.values()]

    def mail_busy(self, terminal_id, sid):
        item = self._get(terminal_id)
        with item.changed:
            if item.exited:
                return None
            return item.provider.mail_busy(sid)

    def read(self, terminal_id, after, client_id='', timeout=1.0, generation=0):
        return self._get(terminal_id).read(after, client_id, timeout, generation)

    def write(self, terminal_id, data, seq, client_id='', generation=0):
        if type(seq) is not int or seq <= 0 or not isinstance(data, str) or not data:
            raise ValueError('终端输入或序号无效')
        item = self._get(terminal_id)
        with item.input_channel():
            with item.changed:
                item.check_writer(client_id, generation)
                if item.read_only:
                    raise PermissionError('共享终端只读')
                if seq <= item.seq:
                    return item.seq
                if seq != item.seq + 1:
                    raise ValueError('终端输入序号不连续')
                codex = item.identity['runtime'] == 'codex'
                if codex:
                    # 工作台分块传输，控制序列自身也可能跨块。裸回车无法区分空提交。
                    text = item.paste_tail + data
                    pasting = item.pasting
                    previous = item.provider.awaiting_state
                    for match in PASTE_MARKER.finditer(text):
                        if match[1]:
                            pasting = match[1] == '200'
                        elif not pasting:
                            item.provider.awaiting_state = True
            try:
                item.pty.write(data)
            except Exception as exc:
                with item.changed:
                    if codex and item.provider.awaiting_state:
                        item.provider.awaiting_state = previous
                raise RuntimeError('终端输入失败') from exc
            with item.changed:
                if codex:
                    item.pasting = pasting
                    tail = re.search(r'\x1b(?:\[(?:2(?:0[01]?)?)?)?\Z', text)
                    item.paste_tail = tail[0] if tail else ''
                item.seq = seq
                return item.seq

    def resize(self, terminal_id, cols, rows, client_id='', generation=0):
        _check_size(cols, rows)
        item = self._get(terminal_id)
        with item.input_channel():
            with item.changed:
                item.check_writer(client_id, generation)
            try:
                item.pty.set_size(cols, rows)
                item.provider.size = cols, rows
            except Exception as exc:
                raise RuntimeError('终端尺寸调整失败') from exc

    def set_read_only(self, terminal_id, read_only: bool):
        item = self._get(terminal_id)
        with item.input_channel(), item.changed:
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
