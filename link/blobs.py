"""blobs：文件库与 agent 侧的附件收发。

文件库（数据根下的 blobs/）按内容寻址：文件名就是内容的 SHA-256（64 位小写十六进制），一份内容只占一份。
它不进对账同步——不是 .json、首段也不在 sync.ALLOWED_TOP 里——同步引擎每半秒的重读碰不到它；
跨电脑的传送由 transfer.py 代办（对面只跑 cli 的 blob-fetch／blob-send 两个子命令）。

消息记录里的 files 是「取件单」：[{sha, name, size, type}]，只有名字、大小、指纹、类型，不含内容。
本模块管四件事：入库（add）、上限与清理（make_room／referenced／usage）、落盘成收件人能直接用的文件
（materialize）与注入文字（render_lines）。

热路径纪律：cli 在顶层 import 本模块（钩子每次冷启动都要付），所以顶层只 import 标准库与 link.ported。
"""
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from link.ported import read_text_retry, valid_key

MAX_FILE_BYTES = 1 << 30      # 单个文件上限 1 GiB（用户 2026-12-10 定）
MAX_FILES = 8                 # 一条消息最多带几个文件
NAME_MAX = 120                # 取件单里的文件名最多这么多字
BLOB_CAP = 10 << 30           # 每台电脑的文件库总量上限
FREE_MARGIN = 64 << 20        # 落盘前要求的额外空闲空间
CHUNK = 1 << 20               # 读写块：1 MiB——内存占用与文件大小无关
PATH_LIMIT = 240              # 落盘出来的整条路径长度上限（给 Windows 的 260 留余量）
PART_STALE = 86400.0          # .part 超过这么多秒没人动就当残留

# 取件单还引用着的消息所在的地方：这里面的消息引用到的文件不许清理。
# holding/msgs 的记录是 {"msg": …}，消息在里层
_REF_FOLDERS = ('queue/msgs', 'processing/msgs', 'holding/msgs')
# 落盘用的文件名里不许出现的字符（Windows）与控制字符，一律换成 _
_BAD_CHARS = frozenset('<>:"/\\|?*')
# 类型的人话：只作提示
_KIND = {'image/png': '图片', 'image/jpeg': '图片', 'image/gif': '图片', 'image/webp': '图片',
         'image/bmp': '图片', 'application/pdf': 'PDF 文档', 'application/zip': '压缩包'}

# 用 \A…\Z 而不是 ^…$：$ 还会放过尾随换行
_SHA_RE = re.compile(r'\A[0-9a-f]{64}\Z')


class BlobError(ValueError):
    """入库、腾地方、落盘时的错误。code 是给程序认的（nospace／storefull／read／toolarge／notfile／
    missing／mismatch／write），str() 是给人看的一句中文。"""

    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


# ---- 路径、有没有、用了多少 ----

def dir_of(store) -> Path:
    """文件库目录：<数据根>/blobs。"""
    return Path(store.root) / 'blobs'


def path_of(store, sha) -> Path:
    """某个指纹在文件库里的路径。sha 先过 valid_sha 再调——不合法的指纹不许拼路径。"""
    return Path(store.root) / 'blobs' / sha


def valid_sha(sha) -> bool:
    """指纹的形状：64 位小写十六进制。非字符串按不合法处理（入参可能来自外部 JSON）。"""
    return isinstance(sha, str) and bool(_SHA_RE.match(sha))


def has(store, sha) -> bool:
    """文件库里有没有这份文件（指纹合法且文件在）。"""
    return valid_sha(sha) and path_of(store, sha).is_file()


def _entries(store) -> list:
    """文件库里的正名文件 [(路径, 大小, 修改时间)]。读不出的跳过；.part 不算。"""
    d = dir_of(store)
    out = []
    if not d.is_dir():
        return out
    for p in d.iterdir():
        if not valid_sha(p.name):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        out.append((p, st.st_size, st.st_mtime))
    return out


def usage(store) -> int:
    """文件库里正名文件的总字节。"""
    return sum(size for _p, size, _m in _entries(store))


# ---- 类型、大小的人话 ----

def sniff(head: bytes) -> str:
    """按文件头认类型（只作提示用）：五种图片、PDF、zip；认不出一律 application/octet-stream。"""
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if head.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if head[:6] in (b'GIF87a', b'GIF89a'):
        return 'image/gif'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'image/webp'
    if head.startswith(b'BM'):
        return 'image/bmp'
    if head.startswith(b'%PDF-'):
        return 'application/pdf'
    if head[:4] in (b'PK\x03\x04', b'PK\x05\x06'):
        return 'application/zip'
    return 'application/octet-stream'


def human(n) -> str:
    """大小的人话：不足 1 KB 写 N B，不足 1 MB 写 N KB（四舍五入、最小 1），
    不足 1 GB 带一位小数的 MB，再大带一位小数的 GB。页面上有一份规则相同的（workflow.js 的 humanSize）。"""
    n = max(0, int(n))
    if n < 1 << 10:
        return '%d B' % n
    if n < 1 << 20:
        return '%d KB' % max(1, (n + 512) >> 10)
    if n < 1 << 30:
        return '%.1f MB' % (n / (1 << 20))
    return '%.1f GB' % (n / (1 << 30))


# ---- 谁还在引用、腾地方 ----

def _shas_in(rec) -> list:
    """一条消息记录（或暂存记录）的取件单里形状合法的指纹；不成形的条目跳过。"""
    files = rec.get('files')
    out = []
    if isinstance(files, list):
        for f in files:
            if isinstance(f, dict) and valid_sha(f.get('sha')):
                out.append(f['sha'])
    return out


def _record_of(raw):
    """读出来的 JSON 是对象才用：暂存记录取它里面的 msg，消息记录就是它自己；其余给 None。"""
    if not isinstance(raw, dict):
        return None
    return raw.get('msg') if isinstance(raw.get('msg'), dict) else raw


def referenced(store) -> set:
    """还有消息引用着的指纹：queue/msgs、processing/msgs、holding/msgs 与各收件箱里的消息的取件单。
    读不出、不成形的文件跳过——清理不能被一个坏文件拖住。消息进了归档就不算引用：收件人读过之后，
    附件已经落盘成它自己的文件，文件库里那份就可以清理了。"""
    root = Path(store.root)
    out = set()
    folders = [root / rel for rel in _REF_FOLDERS]
    inbox = root / 'inbox'
    if inbox.is_dir():
        folders += [d for d in inbox.iterdir() if d.is_dir()]
    for folder in folders:
        for f in folder.glob('*.json'):
            try:
                rec = _record_of(json.loads(read_text_retry(f)))
            except (OSError, ValueError):
                continue
            if rec is not None:
                out.update(_shas_in(rec))
    return out


def make_room(store, incoming, protect=None) -> list:
    """腾地方：再放进 incoming 字节会超过上限，就删没人引用的文件，最旧的先删，删到不超为止。
    protect 缺省是 referenced(store)；给了就只保护给的（测试与调度用）。返回删掉的指纹。
    没人引用的全删了还是放不下，抛 BlobError('storefull')。incoming 为 0 也照查（只删到不超）。"""
    keep = referenced(store) if protect is None else set(protect)
    over = usage(store) + int(incoming) - BLOB_CAP
    removed = []
    if over <= 0:
        return removed
    for p, size, _m in sorted(_entries(store), key=lambda e: (e[2], e[0].name)):
        if over <= 0:
            break
        if p.name in keep:
            continue
        try:
            p.unlink()
        except OSError:
            continue  # 被占着删不掉：换下一个
        removed.append(p.name)
        over -= size
    if over > 0:
        raise BlobError('storefull', '文件库已满（上限 %s）' % human(BLOB_CAP))
    return removed


def disk_ok(folder, need) -> bool:
    """folder 所在磁盘的空闲空间够不够 need＋FREE_MARGIN。目录建不出、查不到都按不够。"""
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(folder).free >= int(need) + FREE_MARGIN
    except OSError:
        return False


# ---- 入库 ----

def _drop(path) -> None:
    try:
        Path(path).unlink()
    except OSError:
        pass


def _short(name) -> str:
    return str(name)[:NAME_MAX] or 'file'


def add(store, src) -> dict:
    """把本机的一个文件放进文件库，返回取件单条目 {sha, name, size, type}。

    一遍读源文件：边算 SHA-256 边写 .part（临时名里没有指纹——读完才知道）。库里已有同一份内容：
    丢掉 .part、把旧的那份的时间刷新一下（清理时「最近用过」的排在后面）。入库前腾地方、查磁盘空闲。
    任何一步不成抛 BlobError（中文原因），不留 .part。"""
    src = Path(src)
    try:
        st = src.stat()
    except OSError as e:
        raise BlobError('read', '读不到文件：%s' % src) from e
    if not src.is_file():
        raise BlobError('notfile', '不是普通文件（不传目录）：%s' % src)
    if st.st_size > MAX_FILE_BYTES:
        raise BlobError('toolarge', '文件超过上限（单个最大 %s）：%s' % (human(MAX_FILE_BYTES), src.name))
    d = dir_of(store)
    make_room(store, st.st_size)
    if not disk_ok(d, st.st_size):
        raise BlobError('nospace', '磁盘空间不够（要放 %s）' % human(st.st_size))
    tmp = d / ('%s.part' % uuid.uuid4().hex)
    digest = hashlib.sha256()
    size = 0
    head = b''
    try:
        d.mkdir(parents=True, exist_ok=True)
        with open(src, 'rb') as fin:
            head = fin.read(16)
        with open(src, 'rb') as fin, open(tmp, 'wb') as fout:
            while True:
                chunk = fin.read(CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
                fout.write(chunk)
                size += len(chunk)
        sha = digest.hexdigest()
        target = d / sha
        if target.is_file():
            _drop(tmp)
        else:
            os.replace(tmp, target)
        os.utime(target, None)
    except OSError as e:
        _drop(tmp)
        raise BlobError('write', '写文件库失败：%s' % e) from e
    return {'sha': sha, 'name': _short(src.name), 'size': size, 'type': sniff(head)}


def sweep_parts(store, older_than=PART_STALE, ts=None) -> int:
    """清掉文件库里超过 older_than 秒没人动过的 .part（传送半路死掉留下的），返回删掉的个数。"""
    d = dir_of(store)
    if not d.is_dir():
        return 0
    ref = time.time() if ts is None else ts
    count = 0
    for p in d.glob('*.part'):
        try:
            if ref - p.stat().st_mtime < older_than:
                continue
            p.unlink()
        except OSError:
            continue
        count += 1
    return count
