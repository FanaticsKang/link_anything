"""只读桌面会话，发现时仅核验索引、标题投影和记录头。"""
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
_GITDIR = re.compile(r'gitdir: ([^\r\n]+?)[ \t]*\r*\n*')


def _threads(home, sid=None):
    db = _checked(home / 'state_5.sqlite', home)
    db.stat()
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=.2)) as con:
        columns = {row[1].lower() for row in con.execute('PRAGMA table_info(threads)')}
        fields = ', '.join(key if key in columns else 'NULL' for key in ('name', 'title'))
        query = f"""SELECT id, cwd, rollout_path, archived, {fields} FROM threads
                    WHERE originator IN ('Codex Desktop','ChatGPT Desktop')"""
        if sid is not None:
            return con.execute(query + ' AND id=?', (sid,)).fetchall()
        return con.execute(query).fetchall()


def _thread_title(thread):
    return next((s.strip() for s in thread[4:] if isinstance(s, str) and s.strip()), None)


def _codex_path(home, thread):
    sid, cwd, filename, archived = thread[:4]
    if not filename:
        raise FileNotFoundError()
    path = native_path(filename)
    if (not _UUID.fullmatch(sid) or archived not in (0, 1) or not native_path(cwd).is_absolute()
            or not re.fullmatch(r'rollout-[\dT-]+-' + sid + '(?:_' + _UUID.pattern + r')?\.jsonl(?:\.zstd?)?',
                                path.name)):
        raise ValueError()
    active, archive = home / 'sessions', home / 'archived_sessions'
    if not path.is_relative_to(active) and not path.is_relative_to(archive):
        raise ValueError()
    _checked(path, home)
    try:
        path.stat()
        return path
    except FileNotFoundError:
        # 归档时索引路径可能尚未更新，只接受原文件名的唯一匹配。
        target = archive if path.is_relative_to(active) else active
        matches = list(_checked(target, home).rglob(path.name))
        if not matches:
            raise
        if len(matches) != 1:
            raise ValueError()
        return _checked(matches[0], target)


def _dsh_folder(home, root, sid):
    if not _UUID.fullmatch(sid.removeprefix('session-')):
        raise ValueError()
    # 与原生 projectKey 一致，按 UTF-16 码元编码。
    display = re.sub(r'[/\\:]+', '-', str(root)).lstrip('-') or 'root'
    slug = ''.join(chr(unit) if re.fullmatch('[A-Za-z0-9._-]', chr(unit)) else f'~{unit:04X}'
                   for unit in memoryview(display.encode('utf-16-le')).cast('H'))
    return _checked(home / 'sessions' / f'--{slug[:251]}--' / sid, home)


def _dsh_path(folder):
    candidates = []
    for path in folder.iterdir():
        match = transcript._DSH_FILE.fullmatch(path.name)
        if not match:
            continue
        info = _checked(path, folder).stat()
        candidates.append((int(match[1] or 0), info.st_mtime_ns, path.suffix == '.zstd', path))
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


def _projection_paths(home, cache, sid=None):
    # 发现时一次建立完整文件名索引，轮询时只缓存该会话的路径。
    base = _checked(home / 'storages' / 'session_projcache', home)
    try:
        stamp = base.stat().st_mtime_ns
    except FileNotFoundError:
        return {}
    old = cache.get('partitions')
    if old and old[0] == stamp and all(_checked(p, home).stat().st_mtime_ns == t for p, t in old[1]):
        return old[2]
    folders = []
    paths = {}
    for folder in base.iterdir():
        if not _checked(folder, home).is_dir():
            continue
        folders.append((folder, folder.stat().st_mtime_ns))
        for path in folder.iterdir():
            if path.suffix == '.json' and (sid is None or path.stem == sid):
                paths.setdefault(path.stem, []).append(path)
    cache['partitions'] = stamp, folders, paths
    return paths


def _projection(home, path, root, identity, cache):
    info = _checked(path, home).stat()
    stamp = path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
    if cache.get('projection_stamp') == stamp:
        return cache['projection']
    with path.open('rb') as stream:
        transcript._stat(stream, path)
        data = json.load(stream)
    record = data['record']
    meta = record['identity']
    title = record['rows']['title']
    created, version = identity
    if (data['version'] != 7 or type(title['ver']) is not int or title['ver'] != 1
            or native_path(meta['cwd']) != root or created is None or meta['createdAt'] != created
            or meta['formatVersion'] != version or type(meta['formatVersion']) is not int
            or type(title['seq']) is not int or title['seq'] < 0
            or (title['val'] is not None and not isinstance(title['val'], str))):
        raise ValueError()
    value = title['seq'], (title['val'] or '').strip() or None
    cache.update(projection_stamp=stamp, projection=value)
    return value


def _dsh_title(home, sid, root, identity, cache, paths=None, event=None):
    # 已核验的清空事件立即生效，投影暂不可读时也不能展示更早的缓存标题。
    if event and event[1] is None:
        cache['cleared_at'] = max(cache.get('cleared_at', -1), event[0])
        previous = cache.get('verified_title')
        if previous and previous[0] <= event[0]:
            cache.pop('verified_title')
    try:
        if paths is None:
            paths = _projection_paths(home, cache, sid)
        candidates = paths.get(sid, [])
        if len(candidates) > 1:
            raise ValueError()
        value = _projection(home, candidates[0], root, identity, cache) if candidates else None
        if event and (not value or event[0] > value[0]):
            value = event
        # 已核验的清空即使随后投影消失，也不能让较早的事件重新生效。
        if value and value[1] is None:
            cache['cleared_at'] = max(cache.get('cleared_at', -1), value[0])
        if value and value[0] <= cache.get('cleared_at', -1):
            value = None
    except OSError:
        cache.pop('partitions', None)
        previous = cache.get('verified_title')
        return (previous[1] if previous else None), bool(previous and previous[1])
    except _ERRORS:
        value = None
    cache['verified_title'] = value
    return (value[1] if value else None), False


def project_path(root: Path) -> Path:
    # linked worktree 的 .git 文件指向主仓库 …/.git/worktrees/<名>，其余一律归目录自身。
    try:
        with (root / '.git').open('rb') as stream:
            match = _GITDIR.fullmatch(stream.read(4096).decode('utf-8'))
    except (OSError, UnicodeDecodeError):
        return root
    if not match:
        return root
    gitdir = native_path(match[1])
    # 词法规范化消掉相对路径的 .. 段，不走文件系统、不改大小写。
    gitdir = Path(os.path.normpath(gitdir if gitdir.is_absolute() else root / gitdir))
    parts = gitdir.parts
    if len(parts) >= 3 and parts[-3] == '.git' and parts[-2] == 'worktrees':
        return Path(*parts[:-3])
    return root


def _candidate(runtime, home, sid, root, archived, path, title=None, paths=None):
    header, updated = transcript.read_header(path)
    if runtime == 'dsh':
        transcript.check_version(path, header)
        root = native_path(header['cwd'])
        if not root.is_absolute() or _dsh_folder(home, root, sid) != path.parent:
            raise ValueError()
    check_header(header, runtime, sid, root)
    if runtime == 'dsh':
        identity = header.get('createdAt'), header.get('version', 0)
        title, _ = _dsh_title(home, sid, root, identity, {}, paths)
    return dict(runtime=runtime, home=str(home), sid=sid, root=str(root), updated=updated,
                archived=archived, native_title=title, title_stale=False,
                project=str(project_path(root)))


def _zcode_sessions(home, sid=None):
    db = _checked(home / 'cli/db/db.sqlite', home)
    db.stat()
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=.2)) as con:
        con.execute('BEGIN')
        query = """SELECT id, directory, title, time_updated, time_archived FROM session
                   WHERE parent_id IS NULL AND time_deleted IS NULL AND task_type='interactive'"""
        if sid is not None:
            query += ' AND id=?'
        for key, directory, title, updated, archived in con.execute(query, () if sid is None else (sid,)):
            root = native_path(directory) if isinstance(directory, str) else None
            if root is None or not root.is_absolute():
                continue
            if not isinstance(key, str) or not key.startswith(('sess_', 'session_')) or not isinstance(updated, int):
                continue
            yield con, dict(runtime='zcode', home=str(home), sid=key, root=str(root),
                            project=str(project_path(root)),
                            updated=updated / 1000, archived=archived is not None,
                            native_title=title or None, title_stale=False)


def _read_zcode(home, root, sid, limit, stop):
    with closing(_zcode_sessions(home, sid)) as sessions:
        con, row = next(sessions, (None, None))
        if row is None:
            raise FileNotFoundError()
        if native_path(row['root']) != root:
            raise ValueError()
        # 一条消息可拆成多个文本段，排除工具、推理和系统合成内容。
        query = """
            SELECT m.id, json_extract(m.data, '$.role'), json_extract(p.data, '$.text')
            FROM message m JOIN part p ON p.message_id=m.id AND p.session_id=m.session_id
            WHERE m.session_id=? AND json_extract(p.data, '$.type')='text'
              AND NOT coalesce(json_extract(p.data, '$.synthetic'), 0)
              AND NOT coalesce(json_extract(p.data, '$.ignored'), 0)
            ORDER BY m.sequence, m.time_created, m.id, p.sequence, p.time_created, p.id"""
        messages = {}
        for mid, role, content in con.execute(query, (sid,)):
            if stop and stop.is_set():
                raise InterruptedError()
            if role not in ('user', 'assistant') or not isinstance(content, str) or not content:
                continue
            messages.setdefault((mid, role), []).append(content)
        turns = [dict(role='user' if role == 'user' else 'agent', text=''.join(parts))
                 for (mid, role), parts in messages.items()]
        inputs = sum(turn['role'] == 'user' for turn in turns)
        visible = turns[-limit:]
        version = hashlib.sha256(repr(visible).encode()).hexdigest()[:24]
        return dict(status='ready', reason='', updated=row['updated'], archived=row['archived'],
                    native_title=row['native_title'], title_stale=False, version=version,
                    inputs=inputs, replies=len(turns) - inputs, turns=visible)


def _removed_worktree(row):
    # 只检查应用管理的 worktrees/<编号>/<仓库>，保留空目录和在子目录中启动的会话。
    base = Path(row['home']) / 'worktrees'
    try:
        parts = Path(row['root']).relative_to(base).parts
    except ValueError:
        return False
    if len(parts) < 2:
        return False
    try:
        (base / parts[0] / parts[1]).stat()
    except FileNotFoundError:
        return True
    except OSError:
        # 没有读取权限时无法确认已删除。
        pass
    return False


def discover() -> list[dict]:
    rows = []
    try:
        home = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex').resolve()
        for thread in _threads(home):
            try:
                sid, cwd, _, archived = thread[:4]
                rows.append(_candidate('codex', home, sid, native_path(cwd), bool(archived),
                                       _codex_path(home, thread), _thread_title(thread)))
            except (OSError, ImportError, *_ERRORS):
                continue
    except (OSError, sqlite3.Error, *_ERRORS):
        pass
    try:
        home = Path(os.getenv('DSH_HOME') or Path.home() / '.dsh').resolve()
        archives = _archives(home)
        try:
            paths = _projection_paths(home, {})
        except (OSError, *_ERRORS):
            paths = {}
        for folder in _checked(home / 'sessions', home).glob('*/*'):
            sid = folder.name
            if not _UUID.fullmatch(sid.removeprefix('session-')):
                continue
            try:
                path = _dsh_path(_checked(folder, home))
                archived = None if archives is None else sid in archives
                rows.append(_candidate('dsh', home, sid, None, archived, path, paths=paths))
            except (OSError, ImportError, *_ERRORS):
                continue
    except (OSError, *_ERRORS):
        pass
    try:
        home = Path(os.getenv('ZCODE_HOME') or Path.home() / '.zcode').resolve()
        rows.extend(row for _, row in _zcode_sessions(home))
    except (OSError, sqlite3.Error, *_ERRORS):
        pass
    return sorted((row for row in rows if not _removed_worktree(row)), key=lambda row: -row['updated'])


def read_session(binding: dict, cache: dict, limit: int = 200, *, stop=None) -> dict:
    identity = tuple(binding.get(field) for field in ('runtime', 'home', 'root', 'sid'))
    try:
        runtime, sid = binding['runtime'], binding['sid']
        home, root = Path(binding['home']), native_path(binding['root'])
        if home.resolve() != home or not root.is_absolute() or type(limit) is not int or limit < 1:
            raise ValueError()
        title, stale = None, False
        if runtime == 'zcode':
            return _read_zcode(home, root, sid, limit, stop)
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
        # 正文重读会重置游标，已核验的清空序号独立保存，待记录头再次匹配后复用。
        body = cache.setdefault('body', {})
        result = transcript.load(body, runtime, root, sid, path, stop)
        if result['status'] == 'ready':
            if runtime == 'codex':
                title = _thread_title(thread)
            else:
                scope = identity, body['identity']
                if cache.get('scope') != scope:
                    cache.update(scope=scope, titles={})
                title, stale = _dsh_title(home, sid, root, body['identity'], cache['titles'],
                                          event=body['decoder'].title_event)
            cache['last_title'] = identity, title
        return dict(result, archived=archived, turns=result.get('turns', [])[-limit:],
                    native_title=title, title_stale=stale)
    except FileNotFoundError:
        status, reason = 'missing', '原生记录暂时缺失'
    except PermissionError:
        status, reason = 'denied', '无权读取原生记录'
    except (OSError, sqlite3.Error, ImportError):
        status, reason = 'unavailable', '原生记录暂不可读'
    except _ERRORS:
        status, reason = 'invalid', '记录格式不支持或会话身份不匹配'
    previous, title = cache.get('last_title', (None, None))
    cache.pop('body', None)
    if status not in ('denied', 'unavailable') or previous != identity:
        scope = cache.get('scope')
        cleared_at = cache.get('titles', {}).get('cleared_at')
        cache.clear()
        if status == 'missing' and scope and scope[0] == identity and cleared_at is not None:
            cache.update(scope=scope, titles={'cleared_at': cleared_at})
        title = None
    return dict(status=status, reason=reason, turns=[], native_title=title, title_stale=bool(title))
