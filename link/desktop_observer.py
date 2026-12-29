"""只发现本机桌面候选会话，选择后才跟随记录，不接管进程。"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from link import transcript
from link.terminal import session_uuid
from link.transcript_decoder import native_path


def _codex():
    home = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex').resolve()
    db = transcript._checked(home / 'state_5.sqlite', home)
    if not db.is_file():
        return
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=.2)) as con:
        rows = con.execute("""SELECT id, cwd, model_provider, rollout_path FROM threads
                              WHERE archived=0 AND originator IN ('Codex Desktop','ChatGPT Desktop')""")
        for sid, cwd, provider, filename in rows:
            if not session_uuid(sid) or not cwd or not filename:
                continue
            try:
                path = transcript._checked(native_path(filename), home / 'sessions')
                yield 'codex', sid, native_path(cwd), provider, path.stat().st_mtime
            except (OSError, ValueError):
                continue


def _dsh():
    home = Path(os.getenv('DSH_HOME') or Path.home() / '.dsh').resolve()
    for folder in (home / 'sessions').glob('*/*'):
        sid = folder.name
        if not session_uuid(sid.removeprefix('session-')):
            continue
        try:
            transcript._checked(folder, home)
            for path in folder.glob('session*.jsonl*'):
                if not transcript._DSH_FILE.fullmatch(path.name):
                    continue
                transcript._checked(path, folder)
                reader = transcript._compressed_lines if path.suffix == '.zstd' else transcript._plain_lines
                with path.open('rb') as stream:
                    header = json.loads(next(reader(stream, path.stat().st_size))[1])
                if (not isinstance(header, dict) or header.get('type') != 'session'
                        or header.get('id') != sid or header.get('delegationDepth', 0) != 0
                        or header.get('origin') == 'subagent'):
                    continue
                root = native_path(header['cwd'])
                if root.is_absolute() and transcript._dsh_path(root, sid) == path:
                    yield 'dsh', sid, root, None, path.stat().st_mtime
                    break
        except (OSError, ValueError, KeyError, TypeError, StopIteration):
            continue


def observe(server, data):
    with server.desktop_lock:
        if 'key' not in data:
            sessions = {}
            rows = []
            warnings = []
            for name, discover in [('ChatGPT', _codex), ('DSH', _dsh)]:
                try:
                    for runtime, sid, root, provider, updated in discover():
                        binding = (runtime, sid, root, provider)
                        key = hashlib.sha256(repr(binding).encode()).hexdigest()
                        sessions[key] = binding
                        rows.append(dict(key=key, runtime=runtime, sid=sid, root=str(root), updated=updated))
                except (sqlite3.Error, OSError, ImportError, ValueError):
                    warnings.append(name + ' 会话目录暂不可读')
            server.desktop_sessions = sessions
            return dict(sessions=sorted(rows, key=lambda row: -row['updated']), warnings=warnings)

        # 客户端不能指定文件路径。每轮读取仍由原生解析器核对项目和会话身份。
        runtime, sid, root, provider = server.desktop_sessions[data['key']]
        source = SimpleNamespace(selection=dict(provider=provider), generation=0) if runtime == 'codex' else None
        result = transcript._read(server.desktop_cache, runtime, root, sid, 200,
                                  data.get('version', ''), source, desktop=True)
        if 'turns' in result:
            result['turns'] = [dict(role=row['role'], text=row['text']) for row in result['turns']
                               if row['role'] in ('user', 'agent', 'progress') and row.get('text')]
        result.pop('usage', None)
        return result
