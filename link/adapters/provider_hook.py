"""Claude Code 的进程级钩子，只保存状态和经过核对的原生路径。"""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import uuid

CLAUDE_EXTRA_AUTH = ('ANTHROPIC_CUSTOM_HEADERS', 'CLAUDE_CODE_OAUTH_TOKEN')


def claude_path(cwd, session_id):
    """Claude 按 UTF-16 码元编码目录名，超长名称带有原始路径的哈希后缀。"""
    home = Path(os.getenv('CLAUDE_CONFIG_DIR') or Path.home() / '.claude').resolve()
    units = memoryview(str(cwd).encode('utf-16-le')).cast('H')
    slug = re.sub('[^A-Za-z0-9]', '-', ''.join(map(chr, units)))
    if len(slug) > 200:
        value = 0
        for unit in units:
            value = (31 * value + unit) & 0xffffffff
        value = min(value, 2**32 - value)
        suffix = ''
        while value:
            value, digit = divmod(value, 36)
            suffix = '0123456789abcdefghijklmnopqrstuvwxyz'[digit] + suffix
        slug = slug[:200] + '-' + (suffix or '0')
    return home / 'projects' / slug / (session_id + '.jsonl')


def route_stamp(env):
    keys = ['ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_API_KEY', 'CLAUDE_CODE_USE_BEDROCK',
            'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY', 'CLAUDE_CODE_USE_ANTHROPIC_AWS',
            *CLAUDE_EXTRA_AUTH]
    route = [env.get('ANTHROPIC_BASE_URL', ''), [k for k in keys if env.get(k)]]
    return hashlib.sha256(json.dumps(route).encode()).hexdigest()


def main():
    folder = Path(sys.argv[1])
    payload = json.load(sys.stdin.buffer)
    if payload.get('agent_id'):
        return
    session_id = str(uuid.UUID(payload['session_id']))
    event = payload['hook_event_name']
    output = folder / 'status.json'
    if event == 'SessionStart':
        record = dict(session_id=session_id, model=payload.get('model') or os.getenv('ANTHROPIC_MODEL', ''),
                      route=route_stamp(os.environ), resumable=payload.get('source') == 'resume',
                      source=payload.get('source'), busy=False)
    else:
        if not output.exists():
            return
        record = json.loads(output.read_text(encoding='utf8'))
        if record['session_id'] != session_id:
            return
        record['busy'] = event == 'UserPromptSubmit'
        if event == 'Stop':
            record['resumable'] = True
    cwd, path = payload.get('cwd'), payload.get('transcript_path')
    if isinstance(cwd, str) and isinstance(path, str) and Path(cwd).is_absolute():
        expected = claude_path(Path(cwd), session_id)
        if Path(path) == expected and expected.resolve() == expected:
            record['transcript_path'] = str(expected)
    tmp = folder / f'{os.getpid()}.tmp'
    tmp.write_text(json.dumps(record), encoding='utf8')
    tmp.replace(output)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError):
        # 用户结束终端时目录可能已被回收，钩子不能妨碍原生退出。
        pass
