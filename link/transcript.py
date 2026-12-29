"""按完整原生行和完整压缩帧推进各会话独立的内存游标。"""
import hashlib
import json
import os
import re

from link.transcript_decoder import MAX_ROWS, TranscriptDecoder


_MAX_LINE = 32 * 1024 * 1024
_DSH_FILE = re.compile(r'session(?:\.v(\d+))?\.jsonl(?:\.zstd)?')


def _checked(path, parent):
    # 不跟随越界的符号链接、目录联接或硬链接。
    if not path.is_relative_to(parent) or '..' in path.parts or path.resolve() != path:
        raise ValueError()
    if path.is_file() and path.stat().st_nlink > 1:
        raise ValueError()
    return path


def _frames(stream, end):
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
            yield position, plain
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


def _records(stream, end, path, state):
    if path.suffix not in ('.zst', '.zstd'):
        for position, line in _plain_lines(stream, end):
            state['offset'] = position
            if line.strip():
                yield json.loads(line)
        return
    # 一个 JSON 行可以跨帧。半行只留在内存，重启后从原文件重新核实。
    for position, frame in _frames(stream, end):
        parts = (state.get('partial', b'') + frame).split(b'\n')
        state.update(offset=position, partial=parts.pop())
        if len(state['partial']) > _MAX_LINE:
            raise ValueError()
        for line in parts:
            if len(line) > _MAX_LINE:
                raise ValueError()
            if line.strip():
                yield json.loads(line)


def _stat(stream, path):
    info = os.fstat(stream.fileno())
    if info.st_nlink != 1 or not os.path.samestat(info, path.stat()):
        raise ValueError()
    return info


def read_header(path):
    with path.open('rb') as stream:
        info = _stat(stream, path)
        header = next(_records(stream, info.st_size, path, {}), None)
        if not isinstance(header, dict):
            raise ValueError()
        return header, info.st_mtime


def check_version(path, header):
    version = _DSH_FILE.fullmatch(path.name)[1]
    if version and int(version) != header.get('version'):
        raise ValueError()


def load(cache, runtime, root, sid, path):
    with path.open('rb') as stream:
        info = _stat(stream, path)
        key = (runtime, root, sid, path, info.st_dev, info.st_ino)
        stamp = (info.st_size, info.st_mtime_ns)
        offset = cache.get('offset', 0)
        same = (cache.get('key') == key and offset <= stamp[0]
                and _witness(stream, offset) == cache['witness'])
        if same and stamp == cache['stamp']:
            return cache['result']
        if not same or stamp[0] <= cache['stamp'][0]:
            cache.clear()
            cache.update(offset=0, decoder=TranscriptDecoder(runtime, root, sid, MAX_ROWS))
        decoder = cache['decoder']
        stream.seek(cache['offset'])
        for record in _records(stream, info.st_size, path, cache):
            if runtime == 'dsh' and not decoder.line:
                check_version(path, record)
            decoder.append(record)
        offset = cache['offset']
        witness = _witness(stream, offset)
        if not decoder.line:
            return dict(status='waiting', reason='等待完整记录头')
        rows = list(decoder.rows.values())
        cursor = dict(file_id=f'{info.st_dev}:{info.st_ino}', offset=offset, witness=witness.hex())
        version = hashlib.sha256(repr((key, stamp, cursor)).encode()).hexdigest()[:24]
        result = dict(status='ready', reason='', updated=info.st_mtime, version=version, cursor=cursor,
                      task=decoder.task, inputs=decoder.inputs + sum(r['role'] == 'user' for r in rows),
                      replies=decoder.replies + sum(r['role'] == 'agent' for r in rows), turns=rows)
        cache.update(key=key, stamp=stamp, witness=witness, result=result)
        return result


# 仅供迁移期间旧调用方导入，旧终端已不再读取会话。
def read_transcript(item, limit=200, version=''):
    return dict(status='unavailable', reason='请使用桌面监控', turns=[], version='', usage={}, more=False)


def read_history(runtime, root, sid, limit=200):
    return read_transcript(None)
