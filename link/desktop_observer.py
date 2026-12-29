"""只读本地桌面会话，发现阶段仅核验索引和首条元数据。"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from link import transcript
from link.transcript import _checked
from link.transcript_decoder import check_header, native_path


_UUID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
_ERRORS = (ValueError, TypeError, AttributeError, KeyError, RecursionError, RuntimeError)


def _threads(home, sid=None):
    db = _checked(home / 'state_5.sqlite', home)
    db.stat()
    query = """SELECT id, cwd, rollout_path, archived FROM threads
               WHERE originator IN ('Codex Desktop','ChatGPT Desktop')"""
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=.2)) as con:
        return con.execute(query + ' AND id=?', (sid,)).fetchall() if sid else con.execute(query).fetchall()


def _codex_path(home, thread):
    sid, cwd, filename, archived = thread
    if not filename:
        raise FileNotFoundError()
    path = native_path(filename)
    if (not _UUID.fullmatch(sid) or archived not in (0, 1) or not native_path(cwd).is_absolute()
            or not re.fullmatch(r'rollout-[\dT-]+-' + sid + r'\.jsonl(?:\.zstd?)?', path.name)):
        raise ValueError()
    active, archive = home / 'sessions', home / 'archived_sessions'
    if not path.is_relative_to(active) and not path.is_relative_to(archive):
        raise ValueError()
    _checked(path, home)
    try:
        path.stat()
        return path
    except FileNotFoundError:
        # 归档迁移可能早于索引路径更新，只找原文件名，拒绝不唯一的候选。
        target = archive if path.is_relative_to(active) else active
        _checked(target, home)
        matches = list(target.rglob(path.name))
        if not matches:
            raise
        if len(matches) != 1:
            raise ValueError()
        return _checked(matches[0], target)


def _dsh_folder(home, root, sid):
    if not _UUID.fullmatch(sid.removeprefix('session-')):
        raise ValueError()
    # 与 dsh-session-persistence-jsonl 的 projectKey 一致，连续路径分隔符合并。
    display = re.sub(r'[/\\:]+', '-', str(root)).lstrip('-') or 'root'
    slug = ''.join(chr(unit) if re.fullmatch('[A-Za-z0-9._-]', chr(unit)) else f'~{unit:04X}'
                   for unit in memoryview(display.encode('utf-16-le')).cast('H'))
    return _checked(home / 'sessions' / f'--{slug[:251]}--' / sid, home)


def _dsh_path(folder):
    candidates = []
    for path in folder.iterdir():
        match = transcript._DSH_FILE.fullmatch(path.name)
        if match:
            _checked(path, folder)
            candidates.append((int(match[1] or 0), path.stat().st_mtime_ns, path.suffix == '.zstd', path))
    if not candidates:
        raise FileNotFoundError()
    version, _, _, path = max(candidates)
    if version > 4:
        raise ValueError()
    return path


def _archives(home):
    try:
        data = json.loads(_checked(home / 'storages' / 'workspace.json', home).read_bytes())
        ids = data.get('global', data).get('archivedSessionIds')
        if isinstance(ids, list) and all(isinstance(item, str) for item in ids):
            return set(ids)
    except (OSError, *_ERRORS):
        pass
    return None


def _candidate(runtime, home, sid, root, archived, path):
    header, updated = transcript.read_header(path)
    if runtime == 'dsh':
        transcript.check_version(path, header)
        root = native_path(header['cwd'])
        if not root.is_absolute() or _dsh_folder(home, root, sid) != path.parent:
            raise ValueError()
    check_header(header, runtime, sid, root)
    return dict(runtime=runtime, home=str(home), sid=sid, root=str(root), updated=updated, archived=archived)


def discover() -> list[dict]:
    rows = []
    try:
        home = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex').resolve()
        for thread in _threads(home):
            try:
                sid, cwd, _, archived = thread
                rows.append(_candidate('codex', home, sid, native_path(cwd), bool(archived),
                                       _codex_path(home, thread)))
            except (OSError, ImportError, *_ERRORS):
                continue
    except (OSError, sqlite3.Error, *_ERRORS):
        pass
    try:
        home = Path(os.getenv('DSH_HOME') or Path.home() / '.dsh').resolve()
        archives = _archives(home)
        for folder in _checked(home / 'sessions', home).glob('*/*'):
            sid = folder.name
            if not _UUID.fullmatch(sid.removeprefix('session-')):
                continue
            try:
                path = _dsh_path(_checked(folder, home))
                archived = None if archives is None else sid in archives
                rows.append(_candidate('dsh', home, sid, None, archived, path))
            except (OSError, ImportError, *_ERRORS):
                continue
    except (OSError, *_ERRORS):
        pass
    return sorted(rows, key=lambda row: -row['updated'])


def read_session(binding: dict, cache: dict, limit: int = 200) -> dict:
    try:
        runtime, sid = binding['runtime'], binding['sid']
        home, root = Path(binding['home']), native_path(binding['root'])
        if home.resolve() != home or not root.is_absolute() or type(limit) is not int or limit < 1:
            raise ValueError()
        if runtime == 'codex':
            threads = _threads(home, sid)
            if not threads:
                raise FileNotFoundError()
            thread, = threads
            if native_path(thread[1]) != root:
                raise ValueError()
            path = _codex_path(home, thread)
            archived = bool(thread[3])
        elif runtime == 'dsh':
            path = _dsh_path(_dsh_folder(home, root, sid))
            archives = _archives(home)
            archived = None if archives is None else sid in archives
        else:
            raise ValueError()
        result = transcript.load(cache, runtime, root, sid, path)
        return dict(result, archived=archived, turns=result.get('turns', [])[-limit:])
    except FileNotFoundError:
        status, reason = 'missing', '原生记录暂时缺失'
    except PermissionError:
        status, reason = 'denied', '无权读取原生记录'
    except (OSError, sqlite3.Error, ImportError):
        status, reason = 'unavailable', '原生记录暂不可读'
    except _ERRORS:
        status, reason = 'invalid', '记录格式不支持或会话身份不匹配'
    cache.clear()
    return dict(status=status, reason=reason, turns=[])


def observe(server, data):
    """旧页面迁移入口，后续随旧工作台删除。"""
    with server.desktop_lock:
        if 'key' not in data:
            sessions = {hashlib.sha256(repr(row).encode()).hexdigest(): row for row in discover()}
            server.desktop_sessions = sessions
            return dict(sessions=[dict(key=key, **{k: v for k, v in row.items() if k != 'home'})
                                  for key, row in sessions.items()], warnings=[])
        result = read_session(server.desktop_sessions[data['key']], server.desktop_cache)
        result.pop('cursor', None)
        if data.get('version') == result.get('version'):
            result.pop('turns', None)
        return result
