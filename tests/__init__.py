"""测试仅使用夹具提供的会话标识，不向子进程传递开发者终端的真实身份。"""
import os

for key in ('CLAUDE_CODE_SESSION_ID', 'DSH_SESSION_ID', 'CODEX_THREAD_ID', 'LINK_TERMINAL_ID'):
    os.environ.pop(key, None)
