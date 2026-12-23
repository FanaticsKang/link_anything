"""仅向本机绑定的原始线程排队一条固定通知。队列响应不代表领取。"""
import subprocess
import uuid

from link.adapters import child_env, node_argv

SESSION_ENV = 'CODEX_THREAD_ID'


def launch_argv():
    return node_argv('codex', '@openai/codex/bin/codex.js')


def available(thread_id):
    try:
        return str(uuid.UUID(thread_id)) == thread_id.lower() and bool(launch_argv())
    except (ValueError, RuntimeError):
        return False


def notify(thread_id, command, event):
    if not available(thread_id):
        return 'unavailable'
    message = ('Only after owner work has ended, check the local Link inbox in this session. '
               f'Run in PowerShell: {command} take --event {event} --json')
    try:
        result = subprocess.run(
            [*launch_argv(), 'queue', '--thread', thread_id, '--message', message],
            env=child_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            timeout=15)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return 'blocked'
    return 'notified' if result.returncode == 0 else 'blocked'
