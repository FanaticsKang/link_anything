"""只读核验旧版宿主与投递进程，分派本机监控操作。"""
import ctypes
import json
import os
from pathlib import Path
import re
import subprocess

from link.plan_quota import get_plan_quotas

ACTIONS = {'discover', 'snapshot', 'add', 'remove', 'detail', 'rename', 'plan_quota'}


def _host_alive(tid):
    if os.name != 'nt' or not isinstance(tid, str) or not re.fullmatch('[a-zA-Z0-9_-]+', tid):
        return False
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenEventW.restype = ctypes.c_void_p
    handle = kernel.OpenEventW(0x100000, 0, ctypes.c_wchar_p('Local\\link_anything_pty_' + tid))
    if not handle:
        return False
    kernel.CloseHandle(ctypes.c_void_p(handle))
    return True


def _router_alive(pid):
    # 心跳可能过期或进程号被复用，只在命令与旧版入口吻合时阻止启动。
    if type(pid) is not int or not 0 < pid <= 0xffffffff:
        return False
    if os.name == 'nt':
        command = subprocess.check_output([
            'powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
            f'(Get-CimInstance Win32_Process -Filter "ProcessId={pid}").CommandLine'
        ], timeout=4, creationflags=subprocess.CREATE_NO_WINDOW, stderr=subprocess.DEVNULL)
    else:
        command = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ')
    return bool(re.search(rb'(?:^|[\s"\\/])(?:link[\\/]cli\.py"?|-m\s+link(?:\.cli)?)\s+serve(?:\s|$)',
                          command, re.I))


def check_legacy(root):
    warning = ''
    for name in ('router.heartbeat', 'cli_sessions.json'):
        try:
            data = json.loads((root / name).read_text(encoding='utf-8'))
            if name == 'router.heartbeat':
                pid = data['pid']
                if type(pid) is not int or not 0 < pid <= 0xffffffff:
                    raise ValueError()
                alive = _router_alive(pid)
            else:
                alive = False
                for row in data['agents'].values():
                    tid = row['terminal_id']
                    if not isinstance(tid, str) or not re.fullmatch('[a-zA-Z0-9_-]+', tid):
                        raise ValueError()
                    if _host_alive(tid):
                        alive = True
                        break
            if alive:
                raise RuntimeError('Exit the previous LA host or delivery process before starting.')
            continue
        except FileNotFoundError:
            if not (root / name).exists():
                continue
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError, subprocess.SubprocessError):
            pass
        warning = '检测到旧版记录，无法确认旧进程已退出。当前使用独立目录只读监控。'
    return warning


def handle(monitor, action, data):
    if action not in ACTIONS:
        raise KeyError(action)
    if action == 'plan_quota':
        if data:
            raise ValueError
        return {'items': get_plan_quotas()}
    if action in ('discover', 'snapshot'):
        if data:
            raise ValueError
        return getattr(monitor, action)()
    allowed = {'key', 'version'} if action == 'detail' else {'key'}
    if action == 'rename':
        allowed = {'key', 'name'}
        if 'name' not in data:
            raise ValueError
    if data.keys() - allowed or not data.get('key') or not all(isinstance(v, str) for v in data.values()):
        raise ValueError
    return getattr(monitor, action)(**data)
