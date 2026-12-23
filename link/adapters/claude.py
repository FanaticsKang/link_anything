"""Claude Code 通过原会话的 Monitor 或 Bash 后台任务运行本机监听。"""
from pathlib import Path

from link.adapters import executables

SESSION_ENV = 'CLAUDE_CODE_SESSION_ID'
LISTENER_HINT = '请在原会话用 Monitor 或 Bash 后台任务运行 Link watch，检查 Git Bash 和工具权限'


def launch_argv():
    return executables('claude', Path.home() / '.local/bin/claude.exe')
