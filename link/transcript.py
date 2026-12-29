"""只读当前终端已核验的会话。内存游标随供应商实例释放，不写历史副本。"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from weakref import WeakKeyDictionary

from link.adapters.provider_hook import claude_path
from link.terminal import session_uuid
from link.transcript_decoder import MAX_ROWS, ROUND_MARGIN, TranscriptDecoder, _dsh_id, native_path


_CACHES = WeakKeyDictionary()
_LOCK = threading.Lock()
_MAX_LINE = 32 * 1024 * 1024
_PAGE_BYTES = 2 * 1024**2 - 8192
_DSH_FILE = re.compile(r'session(?:\.v(\d+))?\.jsonl(?:\.zstd)?')


def _empty(status='waiting', reason='等待当前会话的完整记录'):
    return dict(status=status, reason=reason, sid='', version='', turns=[], more=False, usage={})


def _checked(path, parent):
    # 不跟随越界的符号链接、目录联接或硬链接。
    if not path.is_relative_to(parent) or '..' in path.parts or path.resolve() != path:
        raise ValueError()
    if path.is_file() and path.stat().st_nlink > 1:
        raise ValueError()
    return path


def _codex_path(root, sid, selection):
    home = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex').resolve()
    db = _checked(home / 'state_5.sqlite', home)
    if not db.is_file():
        raise FileNotFoundError()
    # 只查本线程，不按时间搜索其他 rollout，也不查询数据库中的历史正文。
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=.05)) as con:
        row = con.execute('SELECT cwd, model_provider, rollout_path, archived FROM threads WHERE id=?',
                          (sid,)).fetchone()
    if not row:
        raise FileNotFoundError()
    cwd, provider, filename, archived = row
    if archived or native_path(cwd) != root or not selection or provider != selection['provider']:
        raise ValueError()
    if not filename:
        raise FileNotFoundError()
    path = native_path(filename)
    if not re.fullmatch(r'rollout-[\dT-]+-' + sid + r'\.jsonl(?:\.zstd?)?', path.name):
        raise ValueError()
    return _checked(path, home / 'sessions')


def _dsh_path(root, sid):
    home = Path(os.getenv('DSH_HOME') or Path.home() / '.dsh').resolve()
    # 与 dsh-session-persistence-jsonl 的 projectKey 一致，连续路径分隔符合并。
    display = re.sub(r'[/\\:]+', '-', str(root)).lstrip('-') or 'root'
    slug = ''.join(chr(unit) if re.fullmatch('[A-Za-z0-9._-]', chr(unit)) else f'~{unit:04X}'
                   for unit in memoryview(display.encode('utf-16-le')).cast('H'))
    folder = _checked(home / 'sessions' / f'--{slug[:251]}--' / sid, home)
    candidates = []
    for path in folder.iterdir():
        match = _DSH_FILE.fullmatch(path.name)
        if match:
            _checked(path, folder)
            candidates.append((int(match[1] or 0), path.stat().st_mtime_ns, path.suffix == '.zstd', path))
    if not candidates:
        raise FileNotFoundError()
    version, _, _, path = max(candidates)
    if version > 4:
        raise ValueError()
    return path


def _path(runtime, root, sid, provider):
    if runtime == 'dsh':
        return _dsh_path(root, sid)
    if runtime == 'codex' and provider:
        return _codex_path(root, sid, provider.selection)
    if runtime != 'claude':
        raise ValueError()
    path = claude_path(root, sid)
    if provider:
        report = provider.report()
        if report.get('session_id') != sid or Path(report.get('transcript_path', '')) != path:
            raise ValueError()
    return _checked(path, path.parent)


def _preview(provider, decoder):
    if not provider or decoder.runtime != 'dsh':
        return None
    try:
        path = _checked(provider.folder / 'preview.json', provider.folder)
        info = path.stat()
        if info.st_size > 512 * 1024 or time.time() - info.st_mtime > 30:
            return None
        data = json.loads(path.read_bytes())
        uid = _dsh_id(data)
        text = data.get('text')
        if (data.get('session_id') == decoder.sid and uid and uid not in decoder.rows
                and isinstance(text, str) and text.strip()):
            return dict(id=uid, role='agent', text=text, state='streaming')
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        pass
    return None


def _compressed_lines(stream, end):
    # 一次追加可以包含多帧。先验证完整帧再提交，不能把缺校验尾的明文当作正式记录。
    from backports import zstd
    position = stream.tell()
    pending = b''
    try:
        while position < end:
            decoder = zstd.ZstdDecompressor()
            plain = bytearray()
            while not decoder.eof:
                if not pending:
                    pending = stream.read(min(65536, end - stream.tell()))
                    if not pending:
                        return
                plain.extend(decoder.decompress(pending, _MAX_LINE + 1 - len(plain)))
                if len(plain) > _MAX_LINE:
                    raise ValueError()
                pending = decoder.unused_data
            position = stream.tell() - len(pending)
            if not plain.endswith(b'\n'):
                return
            for line in plain.split(b'\n'):
                if line:
                    yield position, line
    except zstd.ZstdError as exc:
        raise ValueError() from exc


def _plain_lines(stream, end):
    while stream.tell() < end:
        line = stream.readline(min(_MAX_LINE + 1, end - stream.tell()))
        if len(line) > _MAX_LINE:
            raise ValueError()
        if not line.endswith(b'\n'):
            return
        yield stream.tell(), line


def _witness(stream, offset):
    # 同一文件截断后迅速增长，长度可能超过旧游标。复核头尾，避免拼接两版记录。
    stream.seek(0)
    start = stream.read(min(512, offset))
    stream.seek(max(0, offset - 1024))
    return hashlib.sha256(start + stream.read(min(1024, offset))).digest()


def _load(cache, runtime, root, sid, generation, path, limit):
    with path.open('rb') as stream:
        info = os.fstat(stream.fileno())
        if info.st_nlink != 1 or not os.path.samestat(info, path.stat()):
            raise ValueError()
        key = (runtime, root, sid, generation, path, info.st_dev, info.st_ino)
        stamp = (info.st_size, info.st_mtime_ns)
        previous = cache.get('decoder')
        expand = previous and previous.discarded and limit > previous.capacity
        offset = cache.get('offset', 0)
        same = not expand and cache.get('key') == key and _witness(stream, offset) == cache.get('witness')
        if same and cache.get('stamp') == stamp:
            return previous
        if not same or stamp[0] <= cache['stamp'][0]:
            decoder = TranscriptDecoder(runtime, root, sid, max(256, limit))
            offset = 0
        else:
            decoder = cache['decoder']
            decoder.capacity = max(decoder.capacity, limit)
        stream.seek(offset)
        reader = _compressed_lines if path.suffix in ('.zstd', '.zst') else _plain_lines
        for offset, line in reader(stream, info.st_size):
            if line.strip():
                row = json.loads(line)
                if runtime == 'dsh' and not decoder.line:
                    version = _DSH_FILE.fullmatch(path.name)[1]
                    if version and int(version) != row.get('version'):
                        raise ValueError()
                decoder.append(row)
        if decoder.rebuild:
            # Claude 分支可以回到正文缓存以外。仅按本次已验证文件中的行号重建，过滤废弃分支。
            branch = decoder.branch
            active = set()
            node = next(reversed(branch))
            while node is not None:
                node, number = branch[node]
                active.add(number)
            decoder = TranscriptDecoder(runtime, root, sid, decoder.capacity)
            stream.seek(0)
            for _, line in _plain_lines(stream, offset):
                if not line.strip():
                    continue
                if decoder.line + 1 in active:
                    decoder.append(json.loads(line))
                else:
                    decoder.line += 1
            decoder.branch = branch
        cache.update(key=key, stamp=stamp, offset=offset, witness=_witness(stream, offset), decoder=decoder)
        return decoder


def _read(cache, runtime, root, sid, limit, version, provider=None, *, desktop=False):
    identity = sid.removeprefix('session-') if desktop and runtime == 'dsh' else sid
    if not identity or session_uuid(identity) != identity or type(limit) is not int or limit < 1:
        return _empty('unavailable', '无法核对会话或读取范围，请查看原终端')
    try:
        root = native_path(root)
        if not root.is_absolute():
            raise ValueError()
        path = _path(runtime, root, sid, provider)
        generation = provider.generation if provider else 0
        decoder = _load(cache, runtime, root, sid, generation, path, limit)
        if not decoder.verified:
            if decoder.line:
                return _empty('unavailable', '记录缺少可核实的会话身份，请查看原终端')
            return _empty()
        live = _preview(provider, decoder)
        token = (cache['key'], cache['stamp'], cache['witness'], cache['offset'], limit, live)
        revision = hashlib.sha256(repr(token).encode()).hexdigest()[:24]
        result = dict(sid=sid, status='ready', reason='', usage=decoder.usage.copy(), version=revision)
        # 短轮次可回溯到提问，长轮次的工具列表必须受条数和总字节数双重约束。
        rows = decoder.rows
        page = [live] if live else []
        size = len(json.dumps(page))
        cutoff = min(limit + min(ROUND_MARGIN, limit // 2), MAX_ROWS)
        oversize = clipped = False
        for row in reversed(rows.values()):
            size += decoder.sizes[row['id']]
            if size > _PAGE_BYTES or len(page) >= cutoff:
                oversize, clipped = size > _PAGE_BYTES, True
                break
            page.append(row)
            if len(page) >= limit and row['role'] == 'user':
                break
        if decoder.discarded and page and (page[-1]['role'] != 'user' or limit >= MAX_ROWS):
            clipped = True
        result['more'] = not oversize and limit < MAX_ROWS and (
            bool(decoder.discarded) or len(page) < len(rows) + bool(live))
        if clipped:
            result['reason'] = '本轮内容过长，仅展示最近记录，请回到原终端查看完整内容'
            if limit > 1:
                page = page[:limit - 1]
                page.append(dict(id='history-limit', role='status', state='truncated', text=result['reason']))
        if version != revision:
            result['turns'] = [r.copy() for r in reversed(page)]
        if not rows and not live:
            result.update(status='waiting', reason='等待当前会话的首条消息')
        return result
    except FileNotFoundError:
        return _empty()
    except (OSError, sqlite3.Error, ImportError, RecursionError, ValueError, KeyError, TypeError, AttributeError):
        cache.clear()
        return _empty('unavailable', '记录不可读、格式不支持或会话不匹配，请查看原终端')


def read_transcript(item, limit=200, version=''):
    """仅使用当前已核验终端的身份。调用方在返回前再确认终端实例和代次。"""
    provider = item.provider
    sid, generation = provider.sid, provider.generation
    if not provider.verified or not sid:
        return _empty(reason='等待核实原生会话')
    if item.resume_id != sid or item.identity['runtime'] != provider.runtime or provider.closed.is_set():
        return _empty('unavailable', '原生会话身份已变更，请查看原终端')
    with _LOCK:
        lock, cache = _CACHES.setdefault(provider, (threading.Lock(), {}))
    with lock:
        result = _read(cache, provider.runtime, provider.root, sid, limit, version, provider)
        if (not provider.verified or provider.closed.is_set() or item.resume_id != sid
                or provider.sid != sid or provider.generation != generation):
            return _empty(reason='等待核实原生会话')
        return result


def read_history(runtime, root, sid, limit=200):
    """独立模式成功恢复原会话后，只读一次对应的 Claude 或 dsh 记录。"""
    return _read({}, runtime, root, sid, limit, '')
