"""本机原生 CLI 入口和外层进程环境过滤。"""
import os
from pathlib import Path


def executables(runtime, *paths):
    if any(not path.is_absolute() or not path.is_file() for path in paths):
        raise RuntimeError(f'未找到 {runtime} 所需的本机程序')
    return [str(path) for path in paths]


def node_argv(runtime, script):
    npm = Path(os.environ.get('APPDATA') or Path.home() / 'AppData/Roaming') / 'npm'
    node = npm / 'node.exe'
    if not node.is_file():
        node = Path(os.environ.get('PROGRAMFILES') or r'C:\Program Files') / 'nodejs/node.exe'
    return executables(runtime, node, npm / 'node_modules' / script)


def child_env():
    inherited = (*SESSION_ENV.values(), 'CLAUDECODE', 'ZCODE_SESSION_ID', 'CODEX_SESSION_ID')
    return {key: value for key, value in os.environ.items()
            if key.upper() not in inherited and not key.upper().startswith(
                ('LINK_', 'CENTER_', 'CODEX_APP_', 'CODEX_MCP_PARENT_'))}


from link.adapters import claude, codex, dsh

RUNTIMES = {'claude': claude, 'codex': codex, 'dsh': dsh}
SESSION_ENV = {name: adapter.SESSION_ENV for name, adapter in RUNTIMES.items()}
