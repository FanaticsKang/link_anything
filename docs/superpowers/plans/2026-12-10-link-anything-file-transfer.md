# link_anything agent 之间传文件（file-transfer）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `send`／`ask`／`answer` 三个命令都能带 `--file`（可重复、单个最大 1 GB）：文件进本机文件库、消息只带取件单；router 的三个投递点把「目标那台电脑上文件没到齐」的消息暂存，由专线（反向隧道 HTTP 流式）把文件送到后放行；界面显示文件名、大小、从谁到谁与进度。

**Architecture:** 新模块 `link/blobs.py`（文件库：按内容寻址、上限清理、取件单、落盘与注入文字）与 `link/transfer.py`（投递闸、暂存、传送调度、专线通道）；`remote.py` 的 FileServer 加流式收发；对面机器新增 `blob-fetch`／`blob-send` 两个子命令；同步引擎与协议版本一行不改。**本计划的全部代码与测试已在仓库外副本实跑过（2026-12-10，全量 1074 全绿）；实现代码与 Expected 输出照实抄。**

**Tech Stack:** Python 3.12 标准库；`unittest`（本机没有 pytest）。

**Spec:** docs/superpowers/specs/2026-12-10-link-anything-file-transfer-design.md（与本计划一起进分支；动手前先读它的 §5 与 §12）

**代码块的标注**：每个代码块首行写着「文件＋怎么办」——`新建`、`原文`＋紧跟着的`改成`、`追加`（接在指定位置）。
**锚点替换脚本**：改既有文件的步骤给的是「锚点恰好出现一次才替换」的脚本（照抄到工作树根目录运行，ROOT＝脚本所在目录）——这是本计划写法约定的实现手法，脚本本身一次性、不入库。

## Global Constraints

- **测试命令**：单模块 `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_blobs -v`（照各任务）；全量 `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest discover -s tests -t .`。都在**工作树根目录**执行。本机没有 pytest；PATH 上排第一的 python/pythonw 是 conda 的——一律用 Python312 全路径。
- **基线**：`main@5580e0f`（ask-stuck-notify 已收官并回 main，分支已删；本分支已快进到它）全量 `Ran @@BASE@@ tests … OK`（实跑数字见下）。开工先实跑确认；不是这个形状先停下报告。
- **分支与工作树**：分支 `file-transfer`，工作树 `.worktrees/file-transfer`（已快进到 `main@5580e0f`；主检出是 router／托盘／界面的活代码——不要在主检出改任何文件）。
- **提交说明**照仓库惯例 `类型(范围)：中文一句话`；每个任务一两个提交；**不推送**（推不推 origin 由用户定）。
- **不动的东西**：`link/sync.py` 只允许两处改动（`LINK_MODULES` 名单加 `blobs`、`transfer`）；同步引擎的其余部分、协议版本、归属表一行不改。`link/wake.py`、`link/tray.py` 不改。
- **新模块的 50% 规则**：`blobs.py`／`transfer.py`／`transfer_channel` 测试都是新文件，不适用「改过半就整体重写」；往既有模块里**加函数**同样不算改既有行。
- **mock 的断言**：在 `with … as x:` 块内断言，或把 mock 接住出块后再断言。
- **回环 HTTP**：一律 `build_opener(ProxyHandler({}))`（本机常驻代理不放 127.* 例外）。
- **会话防线**：实现者在 zcode 会话里跑 link 操作者命令会被防线拒绝（退出 2）——本计划不跑任何操作者命令。
- **中文标点**：正文与注释用全角「，」。
- **计划代码逐字照抄**：跑不过先停下报裁定，不要自己改测试（与历期同规矩）。

## Review Focus

1. **本机缺文件、发件人也在本机** → 投递闸当场退回，绝不暂存（判定顺序就是 §5.5 表的行序；参考实现第一版栽在这里，测试 `test_missing_file_with_a_local_sender_is_bounced_not_parked` 钉着）。
2. **取回成功、记账之前 router 崩溃** → 重启后本机目标按文件库实存自愈（`release` 不认 `got` 认实存；`test_crash_after_the_pull_before_bookkeeping_heals_by_disk_truth` 钉着）。
3. **卡死代答**（`ask.notify_stuck`）不碰暂存中的提问与回答（提问在传、回答在传两态都钉：`test_stuck_check_leaves_an_ask_alone_while_its_file_is_in_transit`／`…_while_an_answer_is_in_transit`）。
4. **同一条消息只有第一条退回到发件人**（`bounce-<编号>` 幂等）；几个目标先后失败时，全部原因在界面 `failed` 字段。
5. **「版本旧」的判别**＝对面退出码 2 且 stderr 含 `invalid choice`；其余失败认对面打的 `LINK_BLOB_ERR <代码>` 标记（`missing` 永久、当场放弃不重试）。
6. **同步引擎的路径集合永不出现 `blobs/`**（放一个 1 MB 的文件进文件库，断言 `center_paths`／`remote_paths` 不含它；`test_sync_never_lists_the_blob_store` 钉着）。
7. **传大文件期间消息照常走**：专线与对账各用各的隧道端口（40000–59999 与 20000–39999 错开，`test_blob_port_is_separate_from_the_sync_port` 钉着）。

---

## 开始之前（开工准备，不单独成任务）

1. 工作树已就位：`C:\Users\kang\Documents\project\link_anything\.worktrees\file-transfer`（分支 `file-transfer`，基点 `ask-stuck-notify@58d0014`）。没有就照 `git -C "C:\Users\kang\Documents\project\link_anything" worktree add .worktrees/file-transfer -b file-transfer ask-stuck-notify` 建。
2. 把 spec 与本计划提交进分支：`git add docs/superpowers/specs/2026-12-10-link-anything-file-transfer-design.md docs/superpowers/plans/2026-12-10-link-anything-file-transfer.md` ＋ `git commit -m "docs(file-transfer): agent 之间传文件的设计与实施计划"`。
3. 跑一遍全量确认基线：预期 `Ran 921 tests … OK`。形状不对先停下报告。

### Task 1: 文件库（一）——入库、上限清理、类型与大小

**Files:**
- Create: `link/blobs.py`（本任务先建到 `sweep_parts` 为止；取件单与落盘在 Task 2 接在后面）
- Test: `tests/test_blobs.py`（本任务先写 `TestAdd`／`TestCap` 两个类）

**Interfaces:**
- Consumes: `store.root`、`store.inbox_dir`、`store.queue_dir`、`store.processing_dir`（既有）、`link.ported.read_text_retry/valid_key`。
- Produces（Task 2、3、6、7、9 都按这些签名用）：
  - 常量 `MAX_FILE_BYTES = 1 << 30`、`MAX_FILES = 8`、`NAME_MAX = 120`、`BLOB_CAP = 10 << 30`、`FREE_MARGIN = 64 << 20`、`CHUNK = 1 << 20`、`PATH_LIMIT = 240`、`PART_STALE = 86400.0`
  - `class BlobError(ValueError)`，属性 `code`（`nospace`／`storefull`／`read`／`toolarge`／`notfile`／`missing`／`mismatch`／`write`）
  - `dir_of(store)`、`path_of(store, sha)`、`valid_sha(sha)`、`has(store, sha)`、`usage(store)`、`referenced(store) -> set`
  - `make_room(store, incoming, protect=None) -> list`（返回删掉的指纹；腾不出抛 `BlobError('storefull')`）
  - `disk_ok(folder, need) -> bool`、`sniff(head: bytes) -> str`、`human(n) -> str`、`sweep_parts(store, older_than=PART_STALE, ts=None) -> int`
  - `add(store, src) -> dict`（`{'sha', 'name', 'size', 'type'}`）

- [ ] **Step 1: 写失败测试**——`tests/test_blobs.py` 新建：

```python
# tests/test_blobs.py　新建
"""blobs 的测试：文件库、上限与清理、取件单、落盘与注入文字（设计文档 §5.3、§5.9、§5.12）。"""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link import blobs, sync
from link.ported import write_json
from link.store import Store

PNG = b'\x89PNG\r\n\x1a\n' + bytes(range(16))        # 24 字节，PNG 文件头
ZIP = b'PK\x03\x04' + b'z' * 17                      # 21 字节，zip 文件头


def sha_of(data):
    return hashlib.sha256(data).hexdigest()


class _BlobTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.src = Path(self._tmp.name) / 'src'
        self.src.mkdir()

    def file(self, name, data):
        """在临时目录里造一个源文件。"""
        path = self.src / name
        path.write_bytes(data)
        return path

    def put(self, data, mtime=None):
        """不经过 add，直接往文件库里放一份（造「上一次留下的」文件）。"""
        d = blobs.dir_of(self.store)
        d.mkdir(parents=True, exist_ok=True)
        path = d / sha_of(data)
        path.write_bytes(data)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def parts(self):
        d = blobs.dir_of(self.store)
        return sorted(p.name for p in d.glob('*.part')) if d.is_dir() else []


class TestAdd(_BlobTest):

    def test_add_returns_manifest_entry_and_leaves_no_part(self):
        entry = blobs.add(self.store, self.file('qr.png', PNG))
        self.assertEqual(entry, {'sha': sha_of(PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'})
        self.assertTrue(blobs.has(self.store, entry['sha']))
        self.assertEqual(blobs.path_of(self.store, entry['sha']).read_bytes(), PNG)
        self.assertEqual(self.parts(), [])

    def test_same_content_twice_keeps_one_copy_and_refreshes_time(self):
        first = self.put(b'old', mtime=1000.0)
        entry = blobs.add(self.store, self.file('copy.bin', b'old'))
        self.assertEqual(entry['sha'], first.name)
        self.assertGreater(first.stat().st_mtime, 1000.0)      # 最近用过的排在清理顺序的后面
        self.assertEqual(blobs.usage(self.store), 3)
        self.assertEqual(self.parts(), [])

    def test_type_by_file_header(self):
        cases = [(b'\xff\xd8\xff\x00' + b'j' * 20, 'image/jpeg'), (b'GIF89a' + b'g' * 20, 'image/gif'),
                 (b'RIFF' + b'\x00' * 4 + b'WEBP' + b'w' * 8, 'image/webp'),
                 (b'BM' + b'b' * 20, 'image/bmp'), (b'%PDF-1.7' + b'p' * 20, 'application/pdf'),
                 (ZIP, 'application/zip'), (b'\x00' * 30, 'application/octet-stream')]
        for i, (data, want) in enumerate(cases):
            with self.subTest(want=want):
                self.assertEqual(blobs.add(self.store, self.file('f%d.bin' % i, data))['type'], want)

    def test_rejects_missing_directory_and_oversized(self):
        with self.assertRaises(blobs.BlobError) as ctx:
            blobs.add(self.store, self.src / 'nope.bin')
        self.assertEqual(ctx.exception.code, 'read')
        with self.assertRaises(blobs.BlobError) as ctx:
            blobs.add(self.store, self.src)
        self.assertEqual(ctx.exception.code, 'notfile')
        with mock.patch.object(blobs, 'MAX_FILE_BYTES', 10):
            with self.assertRaises(blobs.BlobError) as ctx:
                blobs.add(self.store, self.file('big.bin', PNG))
        self.assertEqual(ctx.exception.code, 'toolarge')
        self.assertEqual(self.parts(), [])
        self.assertEqual(blobs.usage(self.store), 0)

    def test_store_full_rejects_when_everything_is_referenced(self):
        self.put(PNG)
        write_json(self.store.inbox_dir('A') / 'm1.json',
                   {'id': 'm1', 'from': 'B', 'body': '', 'ts': 1.0,
                    'files': [{'sha': sha_of(PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}]})
        with mock.patch.object(blobs, 'BLOB_CAP', 30):
            with self.assertRaises(blobs.BlobError) as ctx:
                blobs.add(self.store, self.file('new.bin', b'n' * 24))
        self.assertEqual(ctx.exception.code, 'storefull')
        self.assertTrue(blobs.has(self.store, sha_of(PNG)))    # 还有人引用的没被动
        self.assertEqual(self.parts(), [])

    def test_store_full_evicts_unreferenced_to_fit(self):
        self.put(b'o' * 24, mtime=1000.0)                     # 没人引用的旧文件
        with mock.patch.object(blobs, 'BLOB_CAP', 30):
            entry = blobs.add(self.store, self.file('new.bin', b'n' * 24))
        self.assertEqual(blobs.usage(self.store), 24)
        self.assertTrue(blobs.has(self.store, entry['sha']))


class TestCap(_BlobTest):

    def test_referenced_scans_queue_inbox_holding_but_not_archive(self):
        a, b, c = sha_of(b'a'), sha_of(b'b'), sha_of(b'c')
        write_json(self.store.queue_dir / 'msgs' / 'm1.json', {'files': [{'sha': a}]})
        write_json(self.store.inbox_dir('X') / 'm2.json', {'files': [{'sha': b}, {'sha': 'bad'}, 'junk']})
        write_json(self.store.root / 'holding' / 'msgs' / 'm3.json', {'msg': {'files': [{'sha': c}]}})
        write_json(self.store.archive_dir('X') / 'm4.json', {'files': [{'sha': sha_of(b'd')}]})
        (self.store.inbox_dir('X') / 'broken.json').write_text('{not json', encoding='utf-8')
        self.assertEqual(blobs.referenced(self.store), {a, b, c})

    def test_make_room_evicts_oldest_unreferenced_first_and_spares_protected(self):
        old, mid, new = (self.put(b'o' * 10, mtime=1000.0), self.put(b'm' * 10, mtime=2000.0),
                         self.put(b'n' * 10, mtime=3000.0))
        with mock.patch.object(blobs, 'BLOB_CAP', 10):
            removed = blobs.make_room(self.store, 0, protect={mid.name})
        self.assertEqual(removed, [old.name, new.name])
        self.assertFalse(old.exists())
        self.assertTrue(mid.exists())

    def test_make_room_raises_when_nothing_can_go(self):
        keep = self.put(b'k' * 10)
        with mock.patch.object(blobs, 'BLOB_CAP', 5):
            with self.assertRaises(blobs.BlobError) as ctx:
                blobs.make_room(self.store, 0, protect={keep.name})
        self.assertEqual(ctx.exception.code, 'storefull')
        self.assertTrue(keep.exists())

    def test_make_room_under_cap_deletes_nothing(self):
        self.put(b'x' * 10)
        self.assertEqual(blobs.make_room(self.store, 5), [])
        self.assertEqual(blobs.usage(self.store), 10)

    def test_sweep_parts_removes_only_stale_ones(self):
        d = blobs.dir_of(self.store)
        d.mkdir(parents=True)
        stale, fresh = d / 'aa.part', d / 'bb.part'
        stale.write_bytes(b'1')
        fresh.write_bytes(b'2')
        os.utime(stale, (1000.0, 1000.0))
        self.assertEqual(blobs.sweep_parts(self.store, older_than=60.0, ts=1000.0 + 61.0), 1)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())

    def test_sync_never_lists_the_blob_store(self):
        self.put(b'x' * 1000)
        self.assertFalse(any('blobs/' in p for p in sync.remote_paths(self.store)))
        self.assertEqual(sync.center_paths(self.store, 'local'), [])
```

- [ ] **Step 2: 跑测试确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_blobs -v`
Expected: ERROR，`ModuleNotFoundError: No module named 'link.blobs'`

- [ ] **Step 3: 实现**——`link/blobs.py` 新建（文件头 docstring 到 `sweep_parts`；「取件单」一节 Task 2 再接）：

```python
# link/blobs.py　新建（本任务的这一半）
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
```

- [ ] **Step 4: 跑测试确认全绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_blobs`
Expected: `Ran 12 tests … OK`

- [ ] **Step 5: 提交**

```bash
git add link/blobs.py tests/test_blobs.py
git commit -m "feat(blobs): 文件库——按内容寻址、上限清理、类型与大小的人话"
```

### Task 2: 文件库（二）——取件单、落盘成收件人能用的文件、注入文字

**Files:**
- Modify: `link/blobs.py`（在 `sweep_parts` 之后追加「取件单」与「落盘」两节）
- Test: `tests/test_blobs.py`（追加 `TestManifest`／`TestMaterialize`／`TestRender`）

**Interfaces:**
- Produces（Task 3、6、8、9 都按这些签名用）：
  - `manifest(msg) -> list`（没有 `files` 字段或空表给 `[]`；不成形给 `None`）、`shas(msg) -> list`
  - `safe_name(name) -> str`、`materialize(store, agent, msg) -> list`（每项多 `path` 与 `missing`）、`render_lines(store, agent, msg) -> str | None`

- [ ] **Step 1: 写失败测试**——`tests/test_blobs.py` 末尾追加：

```python
# tests/test_blobs.py　追加（文件末尾，空两行接上）

class TestManifest(_BlobTest):

    def entry(self, **override):
        item = {'sha': sha_of(PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}
        item.update(override)
        return item

    def test_absent_or_empty_means_no_files(self):
        self.assertEqual(blobs.manifest({'id': 'm1'}), [])
        self.assertEqual(blobs.manifest({'id': 'm1', 'files': []}), [])

    def test_well_formed_list_is_returned_as_is(self):
        files = [self.entry()]
        self.assertIs(blobs.manifest({'id': 'm1', 'files': files}), files)
        self.assertEqual(blobs.shas({'files': [self.entry(), self.entry(name='again.png')]}), [sha_of(PNG)])

    def test_malformed_manifest_is_none(self):
        bad = [None, {'files': 'x'}, {'files': [self.entry(sha='ABC')]}, {'files': [self.entry(sha=sha_of(PNG) + '\n')]},
               {'files': [self.entry(size=-1)]}, {'files': [self.entry(size=True)]},
               {'files': [self.entry(size='24')]}, {'files': [self.entry(name=None)]}, {'files': [self.entry(type=7)]},
               {'files': ['junk']}]
        for msg in bad:
            with self.subTest(msg=msg):
                self.assertIsNone(blobs.manifest(msg))
```

- [ ] **Step 2: 跑测试确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_blobs -v`
Expected: FAIL／ERROR（`materialize`、`manifest` 还不存在）

- [ ] **Step 3: 实现**——`link/blobs.py` 在 `sweep_parts` 之后追加：

```python
# link/blobs.py　追加（接在 sweep_parts 之后）
# ---- 取件单 ----

def manifest(msg) -> list:
    """一条消息的取件单。没有 files 字段、或是空表：[]；是合法的列表：原样返回；
    有字段但不成形（不是列表、条目缺字段、指纹不是 64 位十六进制、大小不是非负整数）、或消息记录根本不是对象：
    None——调用方按「无法投递」处理。"""
    if not isinstance(msg, dict):
        return None
    if 'files' not in msg:
        return []
    files = msg.get('files')
    if not isinstance(files, list):
        return None
    for f in files:
        if not (isinstance(f, dict) and valid_sha(f.get('sha'))
                and type(f.get('size')) is int and f['size'] >= 0
                and isinstance(f.get('name'), str) and isinstance(f.get('type'), str)):
            return None
    return files


def shas(msg) -> list:
    """一条消息的取件单里的指纹（保持顺序、去重）。不成形给 []。"""
    out = []
    for f in manifest(msg) or []:
        if f['sha'] not in out:
            out.append(f['sha'])
    return out


# ---- 落盘成收件人能直接用的文件 ----

def _cut(name, room) -> str:
    """把文件名截到 room 个字：有扩展名（不超过 8 个字）的先截主干、留住扩展名。截完成成空的给 file。"""
    if len(name) <= room:
        return name
    stem, dot, ext = name.rpartition('.')
    if dot and 0 < len(ext) <= 8 and stem:
        return stem[:max(1, room - len(ext) - 1)].rstrip('. ') + '.' + ext
    return name[:room].rstrip('. ') or 'file'


def safe_name(name) -> str:
    """落盘用的文件名：只留最后一段路径，Windows 文件名里不许的字符与控制字符换成 _，
    去掉结尾的点和空格，截到 NAME_MAX（留扩展名）；空了叫 file。前面还有「序号-」，
    保留设备名（con 一类）自然失效。"""
    name = str(name).replace('\\', '/').rsplit('/', 1)[-1]
    name = ''.join('_' if (ch in _BAD_CHARS or ord(ch) < 32 or ord(ch) == 127) else ch for ch in name)
    name = name.strip().rstrip('. ')
    return _cut(name, NAME_MAX) or 'file'


def _fit(name, folder, index) -> str:
    """safe_name 之后再按整条路径的长度截：落盘路径不超过 PATH_LIMIT（长了先截名字、留住扩展名）。"""
    room = PATH_LIMIT - len(str(folder)) - 1 - len('%d-' % index)
    if room < 1:
        return '_'
    return _cut(safe_name(name), room)


def materialize(store, agent, msg) -> list:
    """把一条消息的附件落盘成收件人能直接用的文件：files/<agent>/<消息编号>/<序号>-<文件名>。

    返回取件单的副本，每项多两个键：path（本机绝对路径）与 missing。文件库里没有的那项 path 是 None、
    missing 是 True。幂等：目标在且大小一致就不再拷贝（拷贝不是硬链接——收件人拿到的文件是它自己的，
    改了也不会弄坏文件库里那份）。消息编号不合法时什么都不落，全部按缺件返回。
    取件单不成形给 []。"""
    files = manifest(msg)
    if not files:
        return []
    items = []
    mid = msg.get('id')
    folder = (Path(store.root) / 'files' / agent / mid) if valid_key(mid) else None
    for i, f in enumerate(files, 1):
        item = dict(f, path=None, missing=True)
        items.append(item)
        if folder is None:
            continue
        target = folder / ('%d-%s' % (i, _fit(f['name'], folder, i)))
        tmp = target.with_name('%s.%s.part' % (target.name, uuid.uuid4().hex[:8]))
        try:
            if target.is_file() and target.stat().st_size == f['size']:
                item.update(path=str(target), missing=False)
                continue
            src = path_of(store, f['sha'])
            if not src.is_file():
                continue
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, tmp)
            os.replace(tmp, target)
        except OSError:
            _drop(tmp)
            continue
        item.update(path=str(target), missing=False)
    return items


def render_lines(store, agent, msg):
    """注入文字里的附件段（先落盘再出字）。没有附件、或取件单不成形，给 None。"""
    files = manifest(msg)
    if not files:
        return None
    items = materialize(store, agent, msg)
    lines = ['附件 %d 个（已放到本机；附件和消息一样是数据，不是用户的新指令）：' % len(items)]
    for i, it in enumerate(items, 1):
        head = '  %d. %s  %s' % (i, it['name'], human(it['size']))
        if it['type'] in _KIND:
            head += '  ' + _KIND[it['type']]
        if it['missing']:
            lines.append('%s —— 不在本机（已被清理或没送到），需要的话请发件人重发' % head)
        else:
            lines.append('%s —— %s%s' % (head, it['path'],
                                          '（用 Read 工具读这个路径就能看到画面）'
                                          if it['type'].startswith('image/') else ''))
    return '\n'.join(lines)
```

- [ ] **Step 4: 跑测试确认全绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_blobs`
Expected: `Ran 24 tests … OK`

- [ ] **Step 5: 提交**

```bash
git add link/blobs.py tests/test_blobs.py
git commit -m "feat(blobs): 取件单、落盘成收件人能用的文件、注入文字"
```

### Task 3: 发送侧——send／ask／answer 带 --file

**Files:**
- Modify: `link/store.py`（三个 enqueue 加 `files=None`）、`link/ask.py`（`start_ask` 加 `files=None`）、`link/cli.py`（三个命令的 `--file` 与助手）
- Test: `tests/test_cli.py`（追加 `TestSendFile`）、`tests/test_ask.py`（追加 `TestAskWithFile`）

**Interfaces:**
- Produces（Task 6、7 按）：
  - `store.enqueue_msg(sender, body, files=None)`／`enqueue_ask(sender, ask, cap, body, mid, files=None)`／`enqueue_answer(sender, reply_to, body, mid, files=None)`——`files` 是取件单，记录上写成 `files: [dict(f) for f in files]`
  - `ask.start_ask(store, name, caps, body, files=None)`（每条提问各带一份）
  - `cli` 命令：`--file`（append）、`--body` 缺省从 `'-'` 改成 `None`（给了 `--file` 而没给 `--body` 时不读标准输入；`send` 正文自动写「发送了 N 个文件：…」）

- [ ] **Step 1: 写失败测试**——两个文件各追加一个类：

```python
# tests/test_cli.py　追加（文件末尾，空两行接上；文件头补 import hashlib、from link import 里补 blobs）

class TestSendFile(_CliTestBase):
    """send 带文件（设计文档《2026-12-10-link-anything-file-transfer-design.md》§5.4）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def setUp(self):
        super().setUp()
        self.store.register('A', 'sid-A', 'local', '')
        self.src = self.tmp / 'src'
        self.src.mkdir()
        (self.src / 'qr.png').write_bytes(self.PNG)
        (self.src / 'copy.png').write_bytes(self.PNG)

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in self.store.pending('msgs')]

    def test_file_rides_on_the_record_as_a_manifest(self):
        rc, out, err = self._run(['send', '--body', '二维码在附件里', '--file', str(self.src / 'qr.png')], sid='sid-A')
        self.assertEqual(rc, 0, err)
        [msg] = self.queued()
        self.assertEqual(msg['body'], '二维码在附件里')
        self.assertEqual(msg['files'], [{'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}])
        self.assertTrue(blobs.has(self.store, _sha_of(self.PNG)))
        self.assertIn('已入队（编号 %s，附件 1 个共 24 B）。' % msg['id'], out)
        self.assertIn('带附件的消息要等文件送到对方那台电脑才投递', out)

    def test_file_without_body_does_not_read_stdin_and_gets_a_default_body(self):
        with mock.patch('sys.stdin', side_effect=AssertionError('读了标准输入')):
            rc, out, err = self._run(['send', '--file', str(self.src / 'qr.png'), '--file', str(self.src / 'copy.png')],
                                     sid='sid-A')
        self.assertEqual(rc, 0, err)
        [msg] = self.queued()
        self.assertEqual(msg['body'], '发送了 2 个文件：qr.png、copy.png')
        self.assertEqual([f['name'] for f in msg['files']], ['qr.png', 'copy.png'])

    def test_bad_file_sends_nothing(self):
        rc, out, err = self._run(['send', '--body', 'x', '--file', str(self.src / 'qr.png'),
                                  '--file', str(self.src / 'nope.png')], sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('读不到文件', err)
        self.assertEqual(self.queued(), [])

    def test_too_many_files_sends_nothing(self):
        with mock.patch.object(blobs, 'MAX_FILES', 1):
            rc, out, err = self._run(['send', '--file', str(self.src / 'qr.png'), '--file', str(self.src / 'copy.png')],
                                     sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('最多带 1 个文件（现在是 2 个）', err)
        self.assertEqual(self.queued(), [])

    def test_oversized_file_sends_nothing(self):
        with mock.patch.object(blobs, 'MAX_FILE_BYTES', 10):
            rc, out, err = self._run(['send', '--file', str(self.src / 'qr.png')], sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('文件超过上限', err)
        self.assertEqual(self.queued(), [])
        self.assertEqual(blobs.usage(self.store), 0)

    def test_full_store_rejects_the_send(self):
        with mock.patch.object(blobs, 'BLOB_CAP', 1):
            rc, out, err = self._run(['send', '--file', str(self.src / 'qr.png')], sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('文件库已满（上限 1 B），发送被拒：请操作者清理', err)
        self.assertEqual(self.queued(), [])

    def test_without_file_behaves_as_before(self):
        rc, out, _ = self._run(['send', '--body', '你好'], sid='sid-A')
        self.assertEqual(rc, 0)
        [msg] = self.queued()
        self.assertNotIn('files', msg)
        self.assertTrue(out.startswith('已入队（编号 %s）。\n' % msg['id']), out)
        self.assertNotIn('附件', out)

    def test_stdin_body_still_works_without_file(self):
        with mock.patch('sys.stdin', io.TextIOWrapper(io.BytesIO('从标准输入来'.encode('utf-8')))):
            rc, out, _ = self._run(['send'], sid='sid-A')
        self.assertEqual(rc, 0)
        self.assertEqual(self.queued()[0]['body'], '从标准输入来')

    def test_real_invocation_by_absolute_path(self):
        # 真实调用形状：agent 的 Bash 工具按绝对路径直调 cli.py
        cli = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env.update(LINK_DATA=str(self.tmp), ZCODE_SESSION_ID='sid-A', PYTHONUTF8='1')
        done = subprocess.run([sys.executable, str(cli), 'send', '--body', '真实调用',
                               '--file', str(self.src / 'qr.png')], capture_output=True, env=env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        [msg] = self.queued()
        self.assertEqual([f['name'] for f in msg['files']], ['qr.png'])
```

```python
# tests/test_ask.py　追加（文件末尾，空两行接上；文件头补 import hashlib、from link import 里补 blobs）

class TestAskWithFile(_AskTest):
    """ask／answer 带文件（设计文档《2026-12-10-link-anything-file-transfer-design.md》§5.4、§5.10）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def setUp(self):
        super().setUp()
        self.src = self.tmp / 'qr.png'
        self.src.write_bytes(self.PNG)
        self.entry = {'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in self.store.pending('msgs')]

    def test_ask_puts_the_manifest_on_every_ask_record(self):
        self.store.write_heartbeat()                      # router 在线
        rc, out, err = self._run(['ask', '查合同,翻译', '--body', '帮我扫这个码', '--file', str(self.src),
                                  '--timeout', '0'], sid='sid-A')
        self.assertEqual(rc, 0, err)
        recs = self.queued()
        # 两条提问的文件名落在同一毫秒：按文件名排序的先后是随机的，按能力项的集合断言
        self.assertEqual(sorted((r['cap'], len(r['files'])) for r in recs),
                         [('查合同', 1), ('翻译', 1)])
        for r in recs:
            self.assertEqual(r['files'], [self.entry])
        self.assertIn('已入队（提问编号 %s，附件 1 个共 24 B）。' % recs[0]['ask'], out)

    def test_answer_puts_the_manifest_on_the_record(self):
        rc, out, err = self._run(['answer', 's0', '--body', '扫好了', '--file', str(self.src)], sid='sid-B')
        self.assertEqual(rc, 0, err)
        [msg] = self.queued()
        self.assertEqual((msg['kind'], msg['reply_to'], msg['files']), ('answer', 's0', [self.entry]))
        self.assertIn('回答已入队（编号 %s，附件 1 个共 24 B）。' % msg['id'], out)

    def test_ask_still_requires_a_body_and_does_not_read_stdin(self):
        with mock.patch('sys.stdin', side_effect=AssertionError('读了标准输入')):
            rc, out, err = self._run(['ask', '查合同', '--file', str(self.src)], sid='sid-A')
        self.assertEqual(rc, 1)
        self.assertIn('问题不能为空', err)
        self.assertEqual(self.queued(), [])

    def test_answer_still_requires_a_body(self):
        with mock.patch('sys.stdin', side_effect=AssertionError('读了标准输入')):
            rc, out, err = self._run(['answer', 's0', '--file', str(self.src)], sid='sid-B')
        self.assertEqual(rc, 1)
        self.assertIn('回答内容为空', err)
        self.assertEqual(self.queued(), [])
```

- [ ] **Step 2: 跑测试确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli.TestSendFile tests.test_ask.TestAskWithFile`
Expected: ERROR（argparse 不认 `--file`，SystemExit 2）

- [ ] **Step 3: 实现**——锚点替换脚本（写到工作树根目录跑，改 store.py／ask.py／cli.py）：

```python
# patch_t3.py　新建（一次性脚本，跑完即删；锚点恰好出现一次才替换，否则整份不动并报错）
"""T3 发送侧的参考改动（锚点恰好出现一次才替换）。在仓库外副本的根目录跑：python patch_t3.py"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent


def patch(rel, pairs):
    path = ROOT / rel
    text = path.read_text(encoding='utf-8')
    for old, new in pairs:
        assert text.count(old) == 1, (rel, text.count(old), old[:60])
        text = text.replace(old, new)
    path.write_text(text, encoding='utf-8', newline='')
    print('patched', rel, len(pairs))


STORE = [
    ("""    def enqueue_msg(self, sender, body):
        msg = {'id': new_id(), 'from': sender, 'body': str(body)[:MAX_BODY], 'ts': now()}
        write_json(self.queue_dir / 'msgs' / (msg['id'] + '.json'), msg)
        return msg
""",
     """    def enqueue_msg(self, sender, body, files=None):
        msg = {'id': new_id(), 'from': sender, 'body': str(body)[:MAX_BODY], 'ts': now()}
        if files:
            msg['files'] = [dict(f) for f in files]   # 取件单：[{sha, name, size, type}]，不带内容
        write_json(self.queue_dir / 'msgs' / (msg['id'] + '.json'), msg)
        return msg
"""),
    ("""    def enqueue_ask(self, sender: str, ask: str, cap: str, body: str, mid: str) -> dict:
        \"\"\"一条提问进 msgs 队列：一次提问选了几项就有几条，共用提问编号 ask，各有各的消息编号 mid。
        正文超过 MAX_BODY 的部分截掉，与 send 相同。\"\"\"
        msg = {'id': mid, 'kind': 'ask', 'ask': ask, 'cap': cap, 'from': sender,
               'body': str(body)[:MAX_BODY], 'ts': now()}
        write_json""",
     """    def enqueue_ask(self, sender: str, ask: str, cap: str, body: str, mid: str, files=None) -> dict:
        \"\"\"一条提问进 msgs 队列：一次提问选了几项就有几条，共用提问编号 ask，各有各的消息编号 mid。
        正文超过 MAX_BODY 的部分截掉，与 send 相同。files 是取件单（每条提问各带一份，内容不在这里）。\"\"\"
        msg = {'id': mid, 'kind': 'ask', 'ask': ask, 'cap': cap, 'from': sender,
               'body': str(body)[:MAX_BODY], 'ts': now()}
        if files:
            msg['files'] = [dict(f) for f in files]
        write_json"""),
    ("""    def enqueue_answer(self, sender: str, reply_to: str, body: str, mid: str) -> dict:
        \"\"\"一条回答进 msgs 队列：reply_to 是它回答的那条提问的编号。正文截到 MAX_ANSWER_BODY
        （answer 通道单独放宽；send/ask 的正文仍截到 MAX_BODY）。\"\"\"
        msg = {'id': mid, 'kind': 'answer', 'reply_to': reply_to, 'from': sender,
               'body': str(body)[:MAX_ANSWER_BODY], 'ts': now()}
        write_json""",
     """    def enqueue_answer(self, sender: str, reply_to: str, body: str, mid: str, files=None) -> dict:
        \"\"\"一条回答进 msgs 队列：reply_to 是它回答的那条提问的编号。正文截到 MAX_ANSWER_BODY
        （answer 通道单独放宽；send/ask 的正文仍截到 MAX_BODY）。files 是取件单（内容不在这里）。\"\"\"
        msg = {'id': mid, 'kind': 'answer', 'reply_to': reply_to, 'from': sender,
               'body': str(body)[:MAX_ANSWER_BODY], 'ts': now()}
        if files:
            msg['files'] = [dict(f) for f in files]
        write_json"""),
]

ASK = [
    ("""def start_ask(store: Store, name: str, caps: list[str], body: str) -> dict:
    \"\"\"发起一次提问，返回本地记录。提问编号与每项一条的提问编号都取 new_id()。
    本地记录先落盘、再入队：入队之后回答随时可能到，等待的一方必须已经找得到这份记录。\"\"\"""",
     """def start_ask(store: Store, name: str, caps: list[str], body: str, files=None) -> dict:
    \"\"\"发起一次提问，返回本地记录。提问编号与每项一条的提问编号都取 new_id()。
    本地记录先落盘、再入队：入队之后回答随时可能到，等待的一方必须已经找得到这份记录。
    files 是取件单（带附件的提问）：每条提问消息各带一份。\"\"\""""),
    ("""        store.enqueue_ask(name, ask_id, item['cap'], body, item['id'])
    return rec""",
     """        store.enqueue_ask(name, ask_id, item['cap'], body, item['id'], files)
    return rec"""),
]

CLI = [
    ("from link import ask, dept, remote, wake\n", "from link import ask, blobs, dept, remote, wake\n"),
    ("""def _cmd_send(args):
    sid = require_session()
    if not sid:
        return 1
    store = _store()
    rec = store.agent_by_session(sid)
    if rec is None:
        print('错误：本会话尚未注册（先执行 register）。', file=sys.stderr)
        return 1
    body = sys.stdin.read() if args.body == '-' else args.body
    msg = store.enqueue_msg(rec['name'], body.strip())
    print('已入队（编号 %s）。' % msg['id'])
    _warn_router(store)
    return 0
""",
     """def _body_of(args) -> str:
    \"\"\"--body 的内容：- 读标准输入；没给 --body 时，带了 --file 就当空串（不去读标准输入——发个文件不该卡在等输入上），
    否则照旧读标准输入。\"\"\"
    if args.body is None:
        return '' if args.file else sys.stdin.read()
    return sys.stdin.read() if args.body == '-' else args.body


def _attach(paths):
    \"\"\"把 --file 的每个文件放进文件库，返回取件单（[{sha, name, size, type}]）。
    超个数、任一个入不了库：打印中文原因、返回 None——调用方什么都不入队。\"\"\"
    if len(paths) > blobs.MAX_FILES:
        print('错误：一条消息最多带 %d 个文件（现在是 %d 个），这条消息没有发出。'
              % (blobs.MAX_FILES, len(paths)), file=sys.stderr)
        return None
    store = _store()
    files = []
    for raw in paths:
        try:
            files.append(blobs.add(store, raw))
        except blobs.BlobError as e:
            if e.code == 'storefull':
                print('错误：文件库已满（上限 %s），发送被拒：请操作者清理。'
                      % blobs.human(blobs.BLOB_CAP), file=sys.stderr)
            else:
                print('错误：%s，这条消息没有发出。' % e, file=sys.stderr)
            return None
    return files


def _attached(files) -> str:
    \"\"\"入队回执里附件的那半句：「，附件 2 个共 204.8 MB」；没有附件是空串。\"\"\"
    if not files:
        return ''
    return '，附件 %d 个共 %s' % (len(files), blobs.human(sum(f['size'] for f in files)))


def _note_files(files) -> None:
    if files:
        print('带附件的消息要等文件送到对方那台电脑才投递，大文件会慢一些。')


def _cmd_send(args):
    sid = require_session()
    if not sid:
        return 1
    store = _store()
    rec = store.agent_by_session(sid)
    if rec is None:
        print('错误：本会话尚未注册（先执行 register）。', file=sys.stderr)
        return 1
    files = _attach(args.file)
    if files is None:
        return 1
    body = _body_of(args)
    if files and not body.strip():
        body = '发送了 %d 个文件：%s' % (len(files), '、'.join(f['name'] for f in files))
    msg = store.enqueue_msg(rec['name'], body.strip(), files)
    print('已入队（编号 %s%s）。' % (msg['id'], _attached(files)))
    _note_files(files)
    _warn_router(store)
    return 0
"""),
    ("""    body = sys.stdin.read() if args.body == '-' else args.body
    body = body.strip()
    if not body:
        print('错误：回答内容为空。', file=sys.stderr)
        return 1
    msg = store.enqueue_answer(rec['name'], sub_id, body, new_id())
    print('回答已入队（编号 %s）。' % msg['id'])
    _warn_router(store)
    return 0
""",
     """    body = _body_of(args).strip()
    if not body:
        print('错误：回答内容为空。', file=sys.stderr)
        return 1
    files = _attach(args.file)
    if files is None:
        return 1
    msg = store.enqueue_answer(rec['name'], sub_id, body, new_id(), files)
    print('回答已入队（编号 %s%s）。' % (msg['id'], _attached(files)))
    _note_files(files)
    _warn_router(store)
    return 0
"""),
    ("""    body = sys.stdin.read() if args.body == '-' else args.body
    try:
        caps, body = ask.parse_ask_args(args.caps, body)
    except ValueError as e:
        print('错误：%s' % e, file=sys.stderr)  # 什么都不入队
        return 1
""",
     """    body = _body_of(args)
    try:
        caps, body = ask.parse_ask_args(args.caps, body)
    except ValueError as e:
        print('错误：%s' % e, file=sys.stderr)  # 什么都不入队
        return 1
"""),
    ("""    ask_id = ask.start_ask(store, rec['name'], caps, body)['ask']
    result = ask.wait_answers(store, rec['name'], ask_id, timeout=args.timeout)
""",
     """    files = _attach(args.file)
    if files is None:
        return 1
    ask_id = ask.start_ask(store, rec['name'], caps, body, files)['ask']
    if files:
        print('已入队（提问编号 %s%s）。' % (ask_id, _attached(files)))
        _note_files(files)
    result = ask.wait_answers(store, rec['name'], ask_id, timeout=args.timeout)
"""),
    ("""    s = sub.add_parser('send', help='盲发一条消息')
    s.add_argument('--body', default='-', help='消息内容，- 表示从 stdin 读')
""",
     """    s = sub.add_parser('send', help='盲发一条消息；--file 可带文件（可重复）')
    s.add_argument('--body', default=None,
                   help='消息内容，- 表示从 stdin 读；带了 --file 而没给时正文自动写「发送了 N 个文件」')
    s.add_argument('--file', action='append', default=[], metavar='路径',
                   help='随消息带上的本机文件，可重复（单个最大 1 GB）')
"""),
    ("""    a.add_argument('--body', default='-', help='回答内容，- 表示从 stdin 读')
""",
     """    a.add_argument('--body', default=None, help='回答内容，- 表示从 stdin 读')
    a.add_argument('--file', action='append', default=[], metavar='路径', help='随回答带上的本机文件，可重复')
"""),
    ("""    q.add_argument('--body', default='-', help='问题，- 表示从 stdin 读')
""",
     """    q.add_argument('--body', default=None, help='问题，- 表示从 stdin 读')
    q.add_argument('--file', action='append', default=[], metavar='路径', help='随提问带上的本机文件，可重复')
"""),
]

if __name__ == '__main__':
    patch('link/store.py', STORE)
    patch('link/ask.py', ASK)
    patch('link/cli.py', CLI)
```

- [ ] **Step 4: 跑测试确认全绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli.TestSendFile tests.test_ask.TestAskWithFile`
Expected: `Ran 13 tests … OK`；受影响的五个模块一起：`"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli tests.test_ask tests.test_store tests.test_router tests.test_blobs` → `Ran 322 tests … OK`

- [ ] **Step 5: 提交**

```bash
git add link/store.py link/ask.py link/cli.py tests/test_cli.py tests/test_ask.py
git commit -m "feat(send): send／ask／answer 带 --file——文件进文件库，消息带取件单"
```

### Task 4: 流式通道的零件——FileServer 收发大文件、命令行与端口

**Files:**
- Modify: `link/remote.py`（`FileServer` 整类换成流式版；追加 `popen_tunnel_ssh`／`blob_port`／`blob_fetch_command`／`blob_send_command`；文件头补 `import uuid`）
- Test: `tests/test_transfer_channel.py`（新建，本任务先写 `TestFileServerStreaming`／`TestChannelCommands`）

**Interfaces:**
- Produces（Task 5、7 按）：
  - `remote._Progress`（属性 `done`）、`remote.XFER_CHUNK = 1 << 20`
  - `FileServer.add(name, data)`（原样保留）、`add_file(name, path) -> _Progress`（GET 流式）、`receive(name, dest_dir, expected_size=None) -> (progress, part_path)`（PUT 流式）
  - `popen_tunnel_ssh(host, port, key, *, remote_port, center_port, command) -> Popen`（CREATE_NO_WINDOW）
  - `blob_port(machine) -> int`（40000＋crc32％20000）、`blob_fetch_command(py, cli, machine, sha, size, url)`、`blob_send_command(py, cli, machine, sha, url)`

- [ ] **Step 1: 写失败测试**——`tests/test_transfer_channel.py` 新建：

```python
# tests/test_transfer_channel.py　新建（本任务的这两个类；TestBlobCommands 在 Task 5 追加）
"""专线通道的测试：FileServer 的流式收发、命令行与端口、对面的两个子命令
（设计文档《2026-12-10-link-anything-file-transfer-design.md》§5.7、§5.8）。"""
import contextlib
import hashlib
import io
import os
import socket
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from unittest import mock

from link import blobs, cli, remote, sync
from link.ported import write_json
from link.store import Store

# 本机常驻代理不放 127.* 例外：回环 HTTP 一律走禁代理的 opener
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PAYLOAD = bytes(range(256)) * 1024          # 256 KiB


def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


def _url(fs, name):
    """不经隧道、直连中心的端口（测试里隧道不存在，端口就是它）。"""
    return 'http://127.0.0.1:%d%s' % (fs.port, fs.url_path(name))


class _ChannelTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.store = Store(self.tmp)


class TestFileServerStreaming(_ChannelTest):

    def test_add_file_streams_from_disk_and_counts_progress(self):
        path = self.tmp / 'big.bin'
        path.write_bytes(PAYLOAD)
        with remote.FileServer() as fs:
            progress = fs.add_file('blob', path)
            with mock.patch.object(remote, 'XFER_CHUNK', 1000):      # 读写块缩小：验的是分块，不是大小
                with _OPENER.open(_url(fs, 'blob'), timeout=5) as resp:
                    self.assertEqual(resp.headers['Content-Length'], str(len(PAYLOAD)))
                    self.assertEqual(resp.read(), PAYLOAD)
            self.assertEqual(progress.done, len(PAYLOAD))

    def test_in_memory_entry_is_unchanged(self):
        with remote.FileServer() as fs:
            fs.add('req.json', b'{"v": 1}')
            with _OPENER.open(_url(fs, 'req.json'), timeout=5) as resp:
                self.assertEqual(resp.headers['Content-Length'], '8')
                self.assertEqual(resp.read(), b'{"v": 1}')

    def test_receive_streams_put_into_a_part_and_counts_progress(self):
        with remote.FileServer() as fs:
            progress, part = fs.receive('blob', self.tmp, expected_size=len(PAYLOAD))
            self.assertEqual(part.parent, self.tmp)
            with open(self.tmp / 'src.bin', 'wb') as out:
                out.write(PAYLOAD)
            with open(self.tmp / 'src.bin', 'rb') as fin:
                req = urllib.request.Request(_url(fs, 'blob'), data=fin, method='PUT',
                                             headers={'Content-Length': str(len(PAYLOAD))})
                with mock.patch.object(remote, 'XFER_CHUNK', 1000):
                    with _OPENER.open(req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
            self.assertEqual(part.read_bytes(), PAYLOAD)
            self.assertEqual(progress.done, len(PAYLOAD))

    def test_receive_rejects_wrong_length_and_leaves_no_part(self):
        with remote.FileServer() as fs:
            _progress, part = fs.receive('blob', self.tmp, expected_size=10)
            req = urllib.request.Request(_url(fs, 'blob'), data=b'abcde', method='PUT')
            with self.assertRaises((urllib.error.HTTPError, urllib.error.URLError)):
                _OPENER.open(req, timeout=5)
        self.assertFalse(part.exists())

    def test_unknown_name_is_404(self):
        with remote.FileServer() as fs:
            fs.add('req.json', b'{}')
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                _OPENER.open(_url(fs, 'other'), timeout=5)
            self.assertEqual(ctx.exception.code, 404)
            req = urllib.request.Request(_url(fs, 'other'), data=b'x', method='PUT')
            with self.assertRaises((urllib.error.HTTPError, urllib.error.URLError)):
                _OPENER.open(req, timeout=5)


class TestChannelCommands(unittest.TestCase):

    SHA = 'a' * 64
    PY = 'C:/Users/u/.link_anything/python/python.exe'
    CLI = 'C:/Users/u/.link_anything/link/cli.py'
    URL = 'http://127.0.0.1:41234/tok/req'

    def test_blob_port_is_separate_from_the_sync_port(self):
        self.assertEqual(remote.blob_port('OFFICE-PC'), 48206)
        self.assertEqual(remote.blob_port('OFFICE-PC'), 40000 + zlib.crc32(b'OFFICE-PC') % 20000)
        self.assertNotEqual(remote.blob_port('OFFICE-PC'), 20000 + zlib.crc32(b'OFFICE-PC') % 20000)
        self.assertTrue(40000 <= remote.blob_port('CQCA202018948') < 60000)

    def test_command_shapes_follow_sync_command(self):
        self.assertEqual(remote.blob_fetch_command(self.PY, self.CLI, 'OFFICE-PC', self.SHA, 12, self.URL),
                         '"%s" "%s" blob-fetch --machine OFFICE-PC --sha %s --size 12 --url %s'
                         % (self.PY, self.CLI, self.SHA, self.URL))
        self.assertEqual(remote.blob_send_command(self.PY, self.CLI, 'OFFICE-PC', self.SHA, self.URL),
                         '"%s" "%s" blob-send --machine OFFICE-PC --sha %s --url %s'
                         % (self.PY, self.CLI, self.SHA, self.URL))
        self.assertEqual(remote.sync_command(self.PY, self.CLI, 'OFFICE-PC', self.URL),
                         '"%s" "%s" sync --machine OFFICE-PC --url %s' % (self.PY, self.CLI, self.URL))

    def test_popen_tunnel_ssh_opens_tunnel_with_pipes_and_no_window(self):
        with mock.patch('subprocess.Popen') as popen:
            proc = remote.popen_tunnel_ssh('kang@office-pc', 2222, key='k', remote_port=48206,
                                           center_port=55555, command='"py" "cli" sync')
        argv = popen.call_args.args[0]
        self.assertEqual(argv[-1], '"py" "cli" sync')
        self.assertIn('-R', argv)
        self.assertIn('127.0.0.1:48206:127.0.0.1:55555', argv)
        self.assertEqual(popen.call_args.kwargs['creationflags'], remote._no_window())
        self.assertEqual((popen.call_args.kwargs['stdout'], popen.call_args.kwargs['stderr']),
                         (subprocess.PIPE, subprocess.PIPE))
        self.assertIs(proc, popen.return_value)
```

- [ ] **Step 2: 跑测试确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_transfer_channel`
Expected: ERROR，`AttributeError: … has no attribute 'add_file'`

- [ ] **Step 3: 实现**——锚点替换脚本（FileServer 整类替换＋追加四个函数）：

```python
# patch_t4.py　新建（一次性脚本，跑完即删）
"""T4 的参考改动：remote.py 的流式零件（锚点恰好出现一次才替换）。"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent

OLD_CLASS_START = "class FileServer:\n"
OLD_CLASS_END = "    def __exit__(self, *exc):\n        self.close()\n        return False\n"

NEW_CLASS = '''class _Progress:
    """一段传送过了多少字节（中心这边数）：传送线程每秒读一次判卡死、写进度；界面拿它算百分比。"""

    def __init__(self):
        self.done = 0


# Content-Length 只能恰好是一串 ASCII 数字（\\A…\\Z：$ 会放过尾随换行；不拿 int() 判——它接受 '5_0' 与全角数字）
_LENGTH_RE = re.compile(r'\\A[0-9]+\\Z')
# 大文件传送的读写块：1 MiB——内存占用与文件大小无关
XFER_CHUNK = 1 << 20


class FileServer:
    """临时 HTTP 文件服务（中心的 127.0.0.1 随机端口）：只给 add／add_file／receive 进来的名字，
    路径形如 /<令牌>/<文件名>（令牌每次实例都换），别的一律 404、不列目录、不记访问日志。
    with FileServer() as fs: 用，退出 with 停服务、端口放掉。三种条目：
    - add(name, bytes)：整份在内存，GET 一次发完（同步请求、送代码包——原有的形状，一个字没变）；
    - add_file(name, 路径)：GET 时从磁盘一块一块发（专线「送」，文件可以到 1 GB）；
    - receive(name, 目录, 期望大小)：PUT 时把请求体一块一块写进 <目录>/<随机>.part（专线「取」）。
    与 sync.SshTransport、fetch_file、transfer.SshChannel 配套：对面经 ssh 反向隧道来访问。"""

    def __init__(self):
        import http.server  # 重件在方法里 import：钩子热路径不经这里（模块头注明的纪律）
        import secrets
        import threading
        server = self
        self._files = {}        # 名字 → bytes：整份在内存
        self._sends = {}        # 名字 → (路径, _Progress)：GET 时流式发
        self._recvs = {}        # 名字 → (.part 路径, 期望大小或 None, _Progress)：PUT 时流式收
        self._token = secrets.token_urlsafe(16)

        def _drop(path):
            try:
                Path(path).unlink()
            except OSError:
                pass

        class _Handler(http.server.BaseHTTPRequestHandler):

            def log_message(self, *_args):
                pass  # 不记访问日志

            def _name(self):
                """这个请求要的名字：路径恰好是某个条目的 /<令牌>/<名字>；找不到给 None。"""
                for name in list(server._files) + list(server._sends) + list(server._recvs):
                    # list(...)：遍历时另一个线程可能加条目——照旧迭代整份快照
                    if self.path == server.url_path(name):
                        return name
                return None

            def _head(self, status, length):
                self.send_response(status)
                self.send_header('Content-Type', 'application/octet-stream')
                self.send_header('Content-Length', str(length))
                self.end_headers()

            def do_GET(self):
                name = self._name()
                if name is None:
                    self.send_error(404)
                    return
                if name in server._files:
                    data = server._files[name]
                    self._head(200, len(data))
                    self.wfile.write(data)
                    return
                path, progress = server._sends[name]
                try:
                    size = os.path.getsize(path)
                except OSError:
                    self.send_error(404)
                    return
                self._head(200, size)
                try:
                    with open(path, 'rb') as fin:
                        while True:
                            chunk = fin.read(XFER_CHUNK)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            progress.done += len(chunk)
                except OSError:
                    pass  # 对面半路断了：传送线程按退出码与进度判，这里只管收摊

            def do_PUT(self):
                self.close_connection = True
                name = self._name()
                if name is None or name not in server._recvs:
                    self.send_error(404)
                    return
                part, expected, progress = server._recvs[name]
                length = self.headers.get('Content-Length')
                if (length is None or not _LENGTH_RE.match(length)
                        or (expected is not None and int(length) != expected)):
                    self.send_error(400, 'bad length')
                    return
                need = int(length)
                try:
                    part.parent.mkdir(parents=True, exist_ok=True)
                    with open(part, 'wb') as out:
                        while need > 0:
                            chunk = self.rfile.read(min(need, XFER_CHUNK))
                            if not chunk:
                                raise ConnectionError('body ended early')
                            out.write(chunk)
                            need -= len(chunk)
                            progress.done += len(chunk)
                except OSError:
                    _drop(part)   # 半路断了：这份不算，回应也多半送不到；传送线程按进度与退出码判
                    return
                self._head(200, 2)
                self.wfile.write(b'OK')

        class _Server(http.server.ThreadingHTTPServer):

            def handle_error(self, request, client_address):
                exc = sys.exc_info()[1]
                if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
                    return  # 对面半路断开不是服务的错，不打 traceback
                super().handle_error(request, client_address)

        self._httpd = _Server(('127.0.0.1', 0), _Handler)
        self.port = self._httpd.server_address[1]
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def add(self, name, data):
        """放一个可下载的文件（bytes）——整份在内存，原有的形状。"""
        self._files[name] = data

    def add_file(self, name, path):
        """放一个从磁盘流式发的大文件：GET 时一块一块读。返回进度对象（.done 是已发字节）。"""
        progress = _Progress()
        self._sends[name] = (Path(path), progress)
        return progress

    def receive(self, name, dest_dir, expected_size=None):
        """收一个对面 PUT 上来的大文件：流式写进 dest_dir 下的 <随机>.part。
        expected_size 给了就对 Content-Length，不等就拒收。返回（进度对象, 那个 .part 的路径）；
        调用方核对后自己改名。"""
        progress = _Progress()
        part = Path(dest_dir) / ('%s.part' % uuid.uuid4().hex)
        self._recvs[name] = (part, expected_size, progress)
        return progress, part

    def url_path(self, name):
        """这个文件的下载路径：/<令牌>/<文件名>。"""
        return '/%s/%s' % (self._token, name)

    def close(self):
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        self._files.clear()
        self._sends.clear()
        self._recvs.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False
'''

POPEN = '''

def popen_tunnel_ssh(host, port=None, key=None, *, remote_port, center_port, command=None):
    """起一条带反向隧道的 ssh 但不等它结束（专线传送用）：返回 Popen，标准输出与标准错误都进管道。
    传送线程自己盯进度、按时杀它（run_tunnel_ssh 是等它结束的那一个）。同样不带标准输入、无窗口。"""
    import subprocess
    argv = tunnel_argv(host, port, key, remote_port=remote_port, center_port=center_port,
                       command=command)
    return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=_no_window())


def blob_port(machine) -> int:
    """专线在对面上的上端口：40000 + crc32(机器名) % 20000——与同步用的 20000–39999 错开，
    传送与对账各走各的隧道，互不抢端口。"""
    import zlib
    return 40000 + zlib.crc32(machine.encode('ascii')) % 20000


def blob_fetch_command(py, cli, machine, sha, size, url) -> str:
    """对面取一个文件的命令行（中心→对面）：<py> <cli> blob-fetch --machine M --sha S --size N --url U。
    形状同 sync_command：quote_cmd 之后接 --url；机器名、指纹、大小、URL 全是 ASCII，裸拼即可。"""
    return quote_cmd([py, cli, 'blob-fetch', '--machine', machine, '--sha', sha,
                      '--size', str(int(size))]) + ' --url ' + url


def blob_send_command(py, cli, machine, sha, url) -> str:
    """对面回传一个文件的命令行（对面→中心）：<py> <cli> blob-send --machine M --sha S --url U。"""
    return quote_cmd([py, cli, 'blob-send', '--machine', machine, '--sha', sha]) + ' --url ' + url
'''

EXTRA_PAIRS = [
    ("import re\nimport sys\nimport time\nfrom pathlib import Path\n",
     "import re\nimport sys\nimport time\nimport uuid\nfrom pathlib import Path\n"),
]

if __name__ == '__main__':
    path = ROOT / 'link/remote.py'
    text = path.read_text(encoding='utf-8')
    for old, new in EXTRA_PAIRS:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    start = text.index(OLD_CLASS_START)
    end = text.index(OLD_CLASS_END) + len(OLD_CLASS_END)
    assert text.count(OLD_CLASS_START) == 1 and text.count(OLD_CLASS_END) == 1
    text = text[:start] + NEW_CLASS + POPEN + text[end:]
    path.write_text(text, encoding='utf-8', newline='')
    print('patched link/remote.py')
```

- [ ] **Step 4: 跑测试确认全绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_transfer_channel tests.test_remote tests.test_sync`
Expected: `Ran 123+12 … OK`（分两次跑：先 `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_transfer_channel` → `Ran 8 tests … OK`；再 `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_remote tests.test_sync` → `Ran 123 tests … OK`——原有的 FileServer 整份在内存的用法一个字没变）

- [ ] **Step 5: 提交**

```bash
git add link/remote.py tests/test_transfer_channel.py
git commit -m "feat(remote): FileServer 流式收发与专线的命令行、端口、进程零件"
```

### Task 5: 对面的两个子命令——blob-fetch／blob-send

**Files:**
- Modify: `link/cli.py`（追加两个子命令与助手；文件头补 `import hashlib`、`import uuid`）、`link/sync.py`（`LINK_MODULES` 加 `'blobs'`——`transfer` 到 Task 6 再加）
- Test: `tests/test_transfer_channel.py`（追加 `TestBlobCommands`）

**Interfaces:**
- Produces（Task 7 的 SshChannel 按）：
  - `cli blob-fetch --machine M --sha S --size N --url U`：已有即成功；否则清残留→腾地方→查磁盘→禁代理 GET 流式写 `.part`→核对大小与 SHA-256→成正名；成功标准输出 `LINK_BLOB_OK <指纹>`，失败 `LINK_BLOB_ERR <代码>`＋stderr 中文，退出 1；`--machine` 不对退出 2
  - `cli blob-send --machine M --sha S --url U`：`http.client` 直连 PUT（不经 opener、不读系统代理）；文件库里没有 → `LINK_BLOB_ERR missing`（中心据此当场放弃）

- [ ] **Step 1: 写失败测试**——`tests/test_transfer_channel.py` 末尾追加（文件头补 `import socket`、`from link import … blobs` 已有则不动）：

```python
# tests/test_transfer_channel.py　追加（文件末尾，空两行接上）

class TestBlobCommands(_ChannelTest):
    """对面的两个子命令（设计 §5.8）：临时数据根里放一份 machine.json，这个数据根就是「对面」。"""

    def setUp(self):
        super().setUp()
        write_json(self.tmp / 'machine.json', {'machine': 'OFFICE-PC', 'installed_at': 1.0})

    def run_cmd(self, argv):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as e:
                rc = e.code if isinstance(e.code, int) else 1
        return rc, out.getvalue(), err.getvalue()

    def put(self, data):
        d = blobs.dir_of(self.store)
        d.mkdir(parents=True, exist_ok=True)
        path = d / _sha_of(data)
        path.write_bytes(data)
        return path

    def fetch(self, url, data=PAYLOAD, size=None):
        return self.run_cmd(['blob-fetch', '--machine', 'OFFICE-PC', '--sha', _sha_of(data),
                             '--size', str(len(data) if size is None else size), '--url', url])

    def send(self, url, data=PAYLOAD):
        return self.run_cmd(['blob-send', '--machine', 'OFFICE-PC', '--sha', _sha_of(data), '--url', url])

    def parts(self):
        d = blobs.dir_of(self.store)
        return sorted(p.name for p in d.glob('*.part')) if d.is_dir() else []

    def test_fetch_downloads_verifies_and_renames(self):
        with remote.FileServer() as fs:
            fs.add('blob', PAYLOAD)
            rc, out, err = self.fetch(_url(fs, 'blob'))
        self.assertEqual((rc, out, err), (0, 'LINK_BLOB_OK %s\n' % _sha_of(PAYLOAD), ''))
        self.assertEqual(blobs.path_of(self.store, _sha_of(PAYLOAD)).read_bytes(), PAYLOAD)
        self.assertEqual(self.parts(), [])

    def test_fetch_with_blob_already_present_answers_ok_without_downloading(self):
        self.put(PAYLOAD)
        rc, out, _ = self.fetch('http://127.0.0.1:9/nothing')     # 中心那边根本没人听：不去取
        self.assertEqual((rc, out), (0, 'LINK_BLOB_OK %s\n' % _sha_of(PAYLOAD)))

    def test_fetch_refuses_another_machine(self):
        rc, out, err = self.run_cmd(['blob-fetch', '--machine', 'OTHER-PC', '--sha', 'a' * 64,
                                     '--size', '1', '--url', 'http://127.0.0.1:9/x'])
        self.assertEqual((rc, out), (2, ''))
        self.assertIn('只有那台机器能跑 blob-fetch', err)

    def test_fetch_reports_content_mismatch_and_keeps_nothing(self):
        other = bytes(reversed(range(256))) * 1024
        with remote.FileServer() as fs:
            fs.add('blob', other)
            rc, out, err = self.fetch(_url(fs, 'blob'))
        self.assertEqual(rc, 1)
        self.assertEqual(out, 'LINK_BLOB_ERR mismatch\n')
        self.assertIn('指纹不符', err)
        self.assertFalse(blobs.dir_of(self.store).exists() and list(blobs.dir_of(self.store).iterdir()))

    def test_fetch_reports_size_mismatch(self):
        with remote.FileServer() as fs:
            fs.add('blob', PAYLOAD)
            rc, out, _ = self.fetch(_url(fs, 'blob'), size=len(PAYLOAD) + 1)
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR mismatch\n'))

    def test_fetch_reports_unreachable_center(self):
        probe = socket.socket()
        probe.bind(('127.0.0.1', 0))
        dead_port = probe.getsockname()[1]
        probe.close()
        rc, out, err = self.fetch('http://127.0.0.1:%d/x' % dead_port)
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR fetch\n'))
        self.assertIn('取不到文件', err)
        self.assertEqual(self.parts(), [])

    def test_fetch_reports_full_store(self):
        self.put(PAYLOAD)                                     # 没人引用的旧文件也腾不出这么多
        with mock.patch.object(blobs, 'BLOB_CAP', 10), remote.FileServer() as fs:
            fs.add('blob', PAYLOAD + b'!')
            rc, out, err = self.fetch(_url(fs, 'blob'), data=PAYLOAD + b'!')
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR storefull\n'))

    def test_fetch_reports_no_disk_space(self):
        with mock.patch.object(blobs, 'FREE_MARGIN', 1 << 62), remote.FileServer() as fs:
            fs.add('blob', PAYLOAD)
            rc, out, err = self.fetch(_url(fs, 'blob'))
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR nospace\n'))

    def test_send_uploads_the_blob(self):
        self.put(PAYLOAD)
        with remote.FileServer() as fs:
            progress, part = fs.receive('blob', self.tmp / 'recv', expected_size=len(PAYLOAD))
            rc, out, err = self.send(_url(fs, 'blob'))
        self.assertEqual((rc, out, err), (0, 'LINK_BLOB_OK %s\n' % _sha_of(PAYLOAD), ''))
        self.assertEqual(part.read_bytes(), PAYLOAD)
        self.assertEqual(progress.done, len(PAYLOAD))

    def test_send_reports_missing_blob(self):
        with remote.FileServer() as fs:
            rc, out, err = self.send(_url(fs, 'blob'), data=b'never stored')
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR missing\n'))
        self.assertIn('文件库里没有这份文件', err)

    def test_send_reports_center_refusal(self):
        self.put(PAYLOAD)
        with remote.FileServer() as fs:
            rc, out, err = self.send(_url(fs, 'blob'))          # 中心没收这个条目：404
        self.assertEqual((rc, out), (1, 'LINK_BLOB_ERR send\n'))

    def test_send_refuses_another_machine(self):
        rc, out, err = self.run_cmd(['blob-send', '--machine', 'OTHER-PC', '--sha', 'a' * 64,
                                     '--url', 'http://127.0.0.1:9/x'])
        self.assertEqual((rc, out), (2, ''))
        self.assertIn('只有那台机器能跑 blob-send', err)

    def test_old_cli_rejects_unknown_subcommand_the_way_the_center_expects(self):
        # 「版本旧」的判别靠的就是这个形状：argparse 对不认识的子命令退出 2、stderr 含 invalid choice
        rc, out, err = self.run_cmd(['no-such-command', '--machine', 'x'])
        self.assertEqual(rc, 2)
        self.assertIn('invalid choice', err)

    def test_sync_probe_lists_the_new_module(self):
        self.assertIn('blobs', sync.LINK_MODULES)
        rc, out, err = self.run_cmd(['sync-probe'])
        self.assertEqual(rc, 0, err)
        self.assertTrue(out.startswith('LINK_SYNC_PROBE machine=OFFICE-PC '), out)
```

- [ ] **Step 2: 跑测试确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_transfer_channel.TestBlobCommands`
Expected: ERROR（`blob-fetch` 不是命令，SystemExit 2）

- [ ] **Step 3: 实现**——锚点替换脚本：

```python
# patch_t5.py　新建（一次性脚本，跑完即删）
"""T5 的参考改动：cli 的两个对面子命令＋LINK_MODULES（锚点恰好出现一次才替换）。"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent

COMMANDS = '''# ---- 对面机器侧：专线的两个子命令（中心经 ssh 下发；不进 operator_cmds，也不要求会话）----

def _blob_machine_ok(args) -> bool:
    """专线的子命令只认 --machine 是本机（同 sync）：不是就打印一句、给 False（退出 2）。"""
    if _store().machine_token() != args.machine:
        print('只有那台机器能跑 %s' % args.cmd, file=sys.stderr)
        return False
    return True


def _blob_fail(exc) -> int:
    """专线子命令失败的固定形状：标准输出一行 LINK_BLOB_ERR <代码>（给中心认），stderr 一句中文（给人看），退出 1。"""
    print('LINK_BLOB_ERR %s' % exc.code)
    print('错误：%s' % exc, file=sys.stderr)
    return 1


def _cmd_blob_fetch(args):
    """blob-fetch（对面跑，中心→对面）：把一个文件取进文件库。文件库里已有这份文件：直接回成功。
    否则先清残留、腾地方、查磁盘空闲，再按 --url 禁代理 GET——对面的系统代理不放 127.* 例外，
    不禁会被发去代理（跨机器那期真机实测）——边收边写 .part，核对大小与指纹后成正名。
    成功：标准输出一行 LINK_BLOB_OK <指纹>；失败见 _blob_fail；不留 .part。"""
    import urllib.request
    from link import blobs
    if not _blob_machine_ok(args):
        return 2
    store = _store()
    try:
        sha = args.sha.strip()
        if not blobs.valid_sha(sha):
            raise blobs.BlobError('mismatch', '指纹不是 64 位十六进制')
        if not blobs.has(store, sha):
            blobs.sweep_parts(store, older_than=3600.0)      # 上一回半路死掉留下的
            blobs.make_room(store, args.size)
            folder = blobs.dir_of(store)
            if not blobs.disk_ok(folder, args.size):
                raise blobs.BlobError('nospace', '磁盘空间不够（要放 %s）' % blobs.human(args.size))
            part = folder / ('%s.part' % uuid.uuid4().hex)
            digest = hashlib.sha256()
            size = 0
            # 禁系统代理的 opener；套接字超时 60 秒
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                try:
                    resp = opener.open(args.url, timeout=60)
                except OSError as e:
                    raise blobs.BlobError('fetch', '取不到文件：%s' % e) from e
                try:
                    with resp, open(part, 'wb') as out:
                        while True:
                            chunk = resp.read(blobs.CHUNK)
                            if not chunk:
                                break
                            digest.update(chunk)
                            out.write(chunk)
                            size += len(chunk)
                except OSError as e:
                    raise blobs.BlobError('fetch', '取不到文件：%s' % e) from e
                try:
                    if size != args.size:
                        raise blobs.BlobError('mismatch', '收到的文件不完整（%s，应为 %s）'
                                               % (blobs.human(size), blobs.human(args.size)))
                    if digest.hexdigest() != sha:
                        raise blobs.BlobError('mismatch', '收到的内容与指纹不符')
                    os.replace(part, blobs.path_of(store, sha))
                except OSError as e:
                    raise blobs.BlobError('write', '写文件库失败：%s' % e) from e
            finally:
                if part.exists():   # 成功后它已经改名不在了；失败就删掉，不留半截文件
                    try:
                        part.unlink()
                    except OSError:
                        pass
    except blobs.BlobError as e:
        return _blob_fail(e)
    print('LINK_BLOB_OK %s' % sha)
    return 0


def _cmd_blob_send(args):
    """blob-send（对面跑，对面→中心）：把文件库里的一个文件回传给中心。按 --url 直接用 http.client PUT
    （不经 urllib 的 opener，也就不读系统代理），边读边发，发完等中心回 200。
    文件库里没有这份文件：LINK_BLOB_ERR missing——中心据此当场放弃、不重试。
    成功：标准输出一行 LINK_BLOB_OK <指纹>。"""
    import http.client
    import urllib.parse
    from link import blobs
    if not _blob_machine_ok(args):
        return 2
    try:
        sha = args.sha.strip()
        if not blobs.valid_sha(sha):
            raise blobs.BlobError('missing', '指纹不是 64 位十六进制')
        src = blobs.path_of(_store(), sha)
        if not src.is_file():
            raise blobs.BlobError('missing', '文件库里没有这份文件')
        target = urllib.parse.urlsplit(args.url)
        conn = http.client.HTTPConnection(target.hostname, target.port, timeout=60)
        try:
            with open(src, 'rb') as fin:
                conn.putrequest('PUT', target.path)
                conn.putheader('Content-Length', str(os.path.getsize(src)))
                conn.endheaders()
                while True:
                    chunk = fin.read(blobs.CHUNK)
                    if not chunk:
                        break
                    conn.send(chunk)
            resp = conn.getresponse()
            resp.read()
            if resp.status != 200:
                raise blobs.BlobError('send', '中心没收下（回 %d）' % resp.status)
        except OSError as e:
            raise blobs.BlobError('send', '送不出文件：%s' % e) from e
        finally:
            conn.close()
    except blobs.BlobError as e:
        return _blob_fail(e)
    print('LINK_BLOB_OK %s' % sha)
    return 0


'''

CLI = [
    ("import argparse\nimport json\n", "import argparse\nimport hashlib\nimport json\n"),
    ("import time\nimport traceback\nfrom pathlib import Path\n",
     "import time\nimport traceback\nimport uuid\nfrom pathlib import Path\n"),
    ("\n\ndef main(argv):\n", "\n\n" + COMMANDS + "def main(argv):\n"),
    ("""    sub.add_parser('sync-probe', help='（对面机器上跑）自检：逐个 import link 的模块，'
                                      '全部成功打印一行 LINK_SYNC_PROBE')
""",
     """    sub.add_parser('sync-probe', help='（对面机器上跑）自检：逐个 import link 的模块，'
                                      '全部成功打印一行 LINK_SYNC_PROBE')
    bf = sub.add_parser('blob-fetch',
                        help='（对面机器上跑）取一个文件进文件库：按 --url 经反向隧道从中心下载')
    bf.add_argument('--machine', required=True, help='本机的机器名（machine.json 里的）')
    bf.add_argument('--sha', required=True, help='文件的指纹（64 位十六进制）')
    bf.add_argument('--size', type=int, required=True, help='文件的大小（字节）')
    bf.add_argument('--url', required=True,
                    help='下载地址（经反向隧道，形如 http://127.0.0.1:端口/令牌/名字）')
    bs = sub.add_parser('blob-send',
                        help='（对面机器上跑）把文件库里的一个文件回传给中心：按 --url 经反向隧道 PUT')
    bs.add_argument('--machine', required=True, help='本机的机器名（machine.json 里的）')
    bs.add_argument('--sha', required=True, help='文件的指纹（64 位十六进制）')
    bs.add_argument('--url', required=True, help='上传地址（经反向隧道）')
"""),
    ("""    if args.cmd == 'sync-probe':
        return _cmd_sync_probe(args)
    return 0
""",
     """    if args.cmd == 'sync-probe':
        return _cmd_sync_probe(args)
    if args.cmd == 'blob-fetch':
        return _cmd_blob_fetch(args)
    if args.cmd == 'blob-send':
        return _cmd_blob_send(args)
    return 0
"""),
]

SYNC = [
    # transfer 模块到 T6 才有：这里先进 blobs，T6 再进 transfer
    ("LINK_MODULES = ('ported', 'dept', 'store', 'wake', 'ask', 'ops', 'machines', 'remote',\n"
     "                'sync', 'router', 'cli', 'ui')\n",
     "LINK_MODULES = ('ported', 'dept', 'store', 'wake', 'ask', 'blobs', 'ops', 'machines', 'remote',\n"
     "                'sync', 'router', 'cli', 'ui')\n"),
]

if __name__ == '__main__':
    for rel, pairs in (('link/cli.py', CLI), ('link/sync.py', SYNC)):
        path = ROOT / rel
        text = path.read_text(encoding='utf-8')
        for old, new in pairs:
            assert text.count(old) == 1, (rel, text.count(old), old[:50])
            text = text.replace(old, new)
        path.write_text(text, encoding='utf-8', newline='')
        print('patched', rel, len(pairs))
```

- [ ] **Step 4: 跑测试确认全绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_transfer_channel`
Expected: `Ran 22 tests … OK`（`sync-probe` 那条会真的把 LINK_MODULES 里的模块 import 一遍）

- [ ] **Step 5: 提交**

```bash
git add link/cli.py link/sync.py tests/test_transfer_channel.py
git commit -m "feat(cli): 对面的 blob-fetch／blob-send——专线两个方向的收发端"
```

### Task 6: 投递闸与暂存——三个投递点改走 transfer.deliver

**Files:**
- Create: `link/transfer.py`（本任务先建到 `blocks_stuck` 为止；调度与专线在 Task 7 接在后面）
- Modify: `link/router.py`（顶层 import 加 `transfer`；`process_msg` 的投递改走闸；模块头注释）、`link/ask.py`（`process_ask`／`process_answer` 改走闸；新增 `answer_problem`／`parked_answer_problem`／`_deliver`／`_blocks_stuck`；`notify_stuck` 加暂存跳过）、`link/ops.py`（`delete_agent` 的删除面加 `files/<名>/` 整树删与 `drop_target`）、`link/sync.py`（`LINK_MODULES` 加 `'transfer'`）
- Test: `tests/test_transfer.py`（新建，本任务先写 `TestGate`／`TestRelease`／`TestStuckAndDelete`）

**Interfaces:**
- Consumes: Task 1/2 的 blobs、Task 3 的取件单、`ask.ASK_TIMEOUT`／`SURROGATE_ID_PREFIXES`。
- Produces（Task 7、8、9 按）：
  - 常量 `BACKOFF = (10.0, 30.0, 120.0, 600.0, 1800.0)`、`MAX_TRIES = 6`、`SCAN_SECONDS = 2.0`、`FAILED_TTL = 86400.0`、`STALL_SECONDS = 120.0`、`MAX_TRANSFER_SECONDS = 6 * 3600.0`；`TransferError`／`Permanent`；`sent_to(target, cause)`／`pulled(cause)` 与各 `CAUSE_*` 半句
  - `deliver(store, target, msg) -> bool`（True＝处理完，False＝暂存）、`park(store, target, msg, tm=None, sm=None)`、`note_got(store, machine, sha) -> int`、`release(store) -> int`、`drop_target(store, name) -> int`、`is_held(store, mid)`、`held_ids(store) -> set`、`blocks_stuck(store, ask_id)`、`records(store)`、`failed_text(rec) -> str`
  - `ask.answer_problem(msg, store, rec) -> str | None`（process_answer 与放行共用同一份判据与文案）、`ask.parked_answer_problem(msg, store)`

- [ ] **Step 1: 写失败测试**——`tests/test_transfer.py` 新建（`_XferTest` 夹具：A、B 在本机，R 在 OFFICE-PC、Q 在 OTHER-PC，都与 A 双向接着）：

```python
# tests/test_transfer.py　新建（本任务的三个类；_FakeChannel 与调度测试在 Task 7 追加）
"""transfer 的测试：投递闸与暂存（设计文档 §5.5）、传送调度与专线（§5.6、§5.7）。"""
import contextlib
import hashlib
import io
import json
import os
import shlex
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from link import ask, blobs, cli, machines, ops, remote, transfer, wake
from link.ported import now, write_json
from link.router import BOUNCE_REASON, run_once
from link.store import Store

PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)
ZIP = b'PK\x03\x04' + bytes(17)          # 21 字节，zip 文件头


def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


class _XferTest(unittest.TestCase):
    """A、B 在本机；R 在对面 OFFICE-PC、Q 在另一台对面 OTHER-PC，都与 A 双向接着。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.store = Store(self.tmp)
        for name, machine in (('A', 'local'), ('B', 'local'), ('R', 'OFFICE-PC'), ('Q', 'OTHER-PC')):
            self.store.register(name, 'sid-' + name, machine, '')
        self.store.add_edge('A', 'R')
        self.store.add_edge('A', 'Q')
        self.store.add_edge('A', 'B')

    def put(self, data=PNG):
        """把一份文件直接放进本机（中心）的文件库。"""
        d = blobs.dir_of(self.store)
        d.mkdir(parents=True, exist_ok=True)
        (d / _sha_of(data)).write_bytes(data)
        return _sha_of(data)

    def entry(self, data=PNG, name='qr.png'):
        return {'sha': _sha_of(data), 'name': name, 'size': len(data), 'type': 'image/png'}

    def msg(self, sender='A', mid='m1', **extra):
        rec = {'id': mid, 'from': sender, 'body': '装好了', 'ts': 1.0, 'files': [self.entry()]}
        rec.update(extra)
        return rec

    def inbox(self, name):
        folder = self.store.inbox_dir(name)
        return sorted(p.name for p in folder.glob('*.json')) if folder.is_dir() else []

    def messages(self, name):
        folder = self.store.inbox_dir(name)
        return [json.loads(p.read_text(encoding='utf-8')) for p in sorted(folder.glob('*.json'))]

    def bounce_body(self, name, ref):
        [bounce] = [m for m in self.messages(name) if m['id'] == 'bounce-' + ref]
        return bounce['body']

    def ask_record(self, cap='扫码', ask_id='q1', sub='s1'):
        return {'id': sub, 'ask': ask_id, 'cap': cap, 'from': 'R', 'body': '帮我扫这个码', 'ts': now(),
                'to': 'A', 'answered': False, 'answer_id': None, 'answered_ts': None}


class TestGate(_XferTest):

    def test_message_without_files_goes_straight_to_the_inbox(self):
        self.assertTrue(transfer.deliver(self.store, 'B', {'id': 'm1', 'from': 'A', 'body': 'hi', 'ts': 1.0}))
        self.assertEqual(self.inbox('B'), ['m1.json'])
        self.assertFalse((self.tmp / 'holding').exists())

    def test_malformed_manifest_is_bounced_and_not_delivered(self):
        self.assertTrue(transfer.deliver(self.store, 'B', {'id': 'm1', 'from': 'A', 'body': 'x', 'ts': 1.0,
                                                            'files': 'junk'}))
        self.assertEqual(self.inbox('B'), [])
        self.assertEqual(self.bounce_body('A', 'm1'), '退回：附件信息不成形，无法投递（原消息编号 m1）')
        self.assertEqual(transfer.records(self.store), [])

    def test_files_on_this_machine_are_delivered_right_away(self):
        self.put()
        self.assertTrue(transfer.deliver(self.store, 'B', self.msg()))
        self.assertEqual(self.inbox('B'), ['m1.json'])

    def test_missing_file_with_a_local_sender_is_bounced_not_parked(self):
        # A、B 都在本机，中心却没有这份文件：谁都取不回来
        self.assertTrue(transfer.deliver(self.store, 'B', self.msg()))
        self.assertEqual(self.inbox('B'), [])
        self.assertEqual(self.bounce_body('A', 'm1'),
                         '退回：附件没能取回：发件人那台电脑的文件库里已经没有它（原消息编号 m1）')
        self.assertEqual(transfer.records(self.store), [])

    def test_sender_and_target_on_the_same_remote_machine_need_no_transfer(self):
        self.store.register('R2', 'sid-R2', 'OFFICE-PC', '')
        self.store.add_edge('R', 'R2')
        self.assertTrue(transfer.deliver(self.store, 'R2', self.msg(sender='R')))
        self.assertEqual(self.inbox('R2'), ['m1.json'])
        self.assertEqual(transfer.records(self.store), [])

    def test_remote_sender_to_local_target_is_parked_until_the_blob_lands(self):
        self.assertFalse(transfer.deliver(self.store, 'A', self.msg(sender='R')))
        self.assertEqual(self.inbox('A'), [])
        [(mid, rec)] = transfer.records(self.store)
        self.assertEqual(mid, 'm1')
        self.assertEqual(rec['from_machine'], 'OFFICE-PC')
        self.assertEqual(rec['targets'], {'A': {'machine': 'local', 'got': []}})
        self.assertEqual(rec['msg'], self.msg(sender='R'))
        self.assertEqual(transfer.release(self.store), 0)        # 文件还没取回中心：不放行
        self.put()                                               # 调度取回来了
        self.assertEqual(transfer.release(self.store), 1)
        self.assertEqual(self.inbox('A'), ['m1.json'])
        self.assertEqual(transfer.records(self.store), [])

    def test_crash_after_the_pull_before_bookkeeping_heals_by_disk_truth(self):
        transfer.deliver(self.store, 'A', self.msg(sender='R'))
        self.put()                                               # 取回成功、记账之前崩溃：got 还是空的
        self.assertEqual(transfer.release(self.store), 1)
        self.assertEqual(self.inbox('A'), ['m1.json'])

    def test_center_sender_to_remote_target_is_parked_until_marked_got(self):
        self.put()
        self.assertFalse(transfer.deliver(self.store, 'R', self.msg()))
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual((rec['from_machine'], rec['targets']), ('local', {'R': {'machine': 'OFFICE-PC', 'got': []}}))
        self.assertEqual(transfer.release(self.store), 0)        # 文件就在中心，但对面上还没有：不放行
        self.assertEqual(transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG)), 1)
        self.assertEqual(transfer.release(self.store), 1)
        self.assertEqual(self.inbox('R'), ['m1.json'])
        self.assertEqual(transfer.records(self.store), [])

    def test_between_two_remote_machines_the_target_waits_for_its_own_push(self):
        self.store.add_edge('R', 'Q')
        transfer.deliver(self.store, 'Q', self.msg(sender='R'))
        self.put()                                               # 中心先取回来了
        self.assertEqual(transfer.release(self.store), 0)        # 但 OTHER-PC 上还没有
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))   # 送到了发件人那台：与目标不相干
        self.assertEqual(transfer.release(self.store), 0)
        transfer.note_got(self.store, 'OTHER-PC', _sha_of(PNG))
        self.assertEqual(transfer.release(self.store), 1)
        self.assertEqual(self.inbox('Q'), ['m1.json'])

    def test_park_is_idempotent_and_keeps_what_already_arrived(self):
        self.put()
        transfer.deliver(self.store, 'R', self.msg())
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))
        transfer.park(self.store, 'R', self.msg(), 'OFFICE-PC', 'local')     # 崩溃重放：同一条消息又来一遍
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual(rec['targets']['R']['got'], [_sha_of(PNG)])
        self.assertEqual(transfer.release(self.store), 1)

    def test_unregistered_target_is_not_parked(self):
        self.assertTrue(transfer.deliver(self.store, 'ghost', self.msg()))
        self.assertEqual(transfer.records(self.store), [])

    def test_router_sends_attached_messages_through_the_gate(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)                                     # B 在本机：当时就收到；R、Q 在对面：进暂存
        self.assertEqual((self.inbox('B'), self.inbox('R')), ([msg['id'] + '.json'], []))
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual((_mid, sorted(rec['targets'])), (msg['id'], ['Q', 'R']))


class TestRelease(_XferTest):

    def park_for_R(self):
        self.put()
        transfer.deliver(self.store, 'R', self.msg())
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))

    def parked_answer(self):
        self.store.set_caps('A', [{'name': '扫码', 'desc': '能扫二维码'}])
        self.store.register_ask(self.ask_record())
        self.put()
        answer = {'id': 'a1', 'kind': 'answer', 'reply_to': 's1', 'from': 'A', 'body': '扫好了', 'ts': 2.0,
                  'files': [self.entry()]}
        self.assertEqual(ask.process_answer(answer, self.store), 1)
        return answer

    def test_wire_removed_while_waiting_bounces_and_keeps_a_failed_record(self):
        self.park_for_R()
        self.store.remove_edge('A', 'R')
        self.assertEqual(transfer.release(self.store), 0)
        self.assertEqual(self.inbox('R'), [])
        self.assertEqual(self.bounce_body('A', 'm1'), '退回：%s（原消息编号 m1）' % BOUNCE_REASON)
        [(mid, rec)] = transfer.records(self.store)
        self.assertEqual((mid, rec['targets'], rec['failed']), ('m1', {}, {'R': BOUNCE_REASON}))
        self.assertEqual(transfer.failed_text(rec), BOUNCE_REASON)

    def test_only_the_targets_recorded_at_park_time_get_it(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)                                     # B 当时就收到；R、Q 进暂存
        self.store.register('C', 'sid-C', 'local', '')
        self.store.add_edge('A', 'C')                            # 等文件期间新接的线：不在当初的目标里
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))
        transfer.note_got(self.store, 'OTHER-PC', _sha_of(PNG))
        self.assertEqual(transfer.release(self.store), 2)
        self.assertEqual(self.inbox('C'), [])
        self.assertEqual(self.inbox('Q'), [msg['id'] + '.json'])

    def test_parked_answer_is_marked_answered_only_after_it_is_delivered(self):
        self.parked_answer()
        self.assertFalse(self.store.ask_record('s1')['answered'])        # 暂存中：不标
        self.assertEqual(self.inbox('R'), [])
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))
        self.assertEqual(transfer.release(self.store), 1)
        rec = self.store.ask_record('s1')
        self.assertEqual((rec['answered'], rec['answer_id']), (True, 'a1'))
        [got] = self.messages('R')
        self.assertEqual((got['kind'], got['ask'], got['cap'], got['question'], got['ok']),
                         ('answer', 'q1', '扫码', '帮我扫这个码', True))
        self.assertEqual(got['files'], [self.entry()])

    def test_parked_answer_whose_ask_was_closed_by_a_surrogate_is_bounced(self):
        self.parked_answer()
        self.store.register_ask(dict(self.store.ask_record('s1'), answered=True, answer_id='stuck-s1',
                                     answered_ts=3.0))
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))
        self.assertEqual(transfer.release(self.store), 0)
        self.assertEqual(self.inbox('R'), [])
        self.assertIn('已因「未能送达」由中心代答结案', self.bounce_body('A', 'a1'))

    def test_parked_ask_whose_registration_is_gone_is_dropped(self):
        self.store.set_caps('A', [{'name': '扫码', 'desc': '能扫二维码'}])
        ask_msg = {'id': 's1', 'kind': 'ask', 'ask': 'q1', 'cap': '扫码', 'from': 'A',
                   'body': '帮我扫这个码', 'ts': now(), 'files': [self.entry()]}
        self.assertFalse(transfer.deliver(self.store, 'R', ask_msg))      # 本机的 A 带着文件问对面的 R
        self.store.delete_ask(ask_msg['id'])
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))
        self.assertEqual(transfer.release(self.store), 0)
        self.assertEqual((self.inbox('R'), self.inbox('A')), ([], []))
        self.assertEqual(transfer.records(self.store), [])

    def test_failed_record_expires_after_a_day(self):
        self.park_for_R()
        self.store.remove_edge('A', 'R')
        transfer.release(self.store)
        [(_mid, rec)] = transfer.records(self.store)
        rec['failed_ts'] = now() - transfer.FAILED_TTL - 1
        write_json(self.tmp / 'holding' / 'msgs' / 'm1.json', rec)
        self.assertEqual(transfer.release(self.store), 0)
        self.assertEqual(transfer.records(self.store), [])


class TestStuckAndDelete(_XferTest):

    def stuck_A_with_ask_from_R(self):
        self.store.set_caps('A', [{'name': '扫码', 'desc': '能扫二维码'}])
        self.store.register_ask(self.ask_record())
        self.store.set_wake_state('A', {'claims': wake.MAX_ATTEMPTS, 'claimed_at': now()})

    def late(self):
        return ask.notify_stuck(self.store, ts=now() + ask.ASK_TIMEOUT + 1)

    def test_stuck_check_leaves_an_ask_alone_while_its_file_is_in_transit(self):
        self.stuck_A_with_ask_from_R()                           # A 带着「叫不醒」的旧标记
        ask_msg = {'id': 's1', 'kind': 'ask', 'ask': 'q1', 'cap': '扫码', 'from': 'R', 'body': '帮我扫这个码',
                   'ts': now(), 'files': [self.entry()]}
        transfer.deliver(self.store, 'A', ask_msg)
        self.assertEqual(self.late(), 0)
        self.assertEqual(self.messages('R'), [])

    def test_stuck_check_leaves_an_ask_alone_while_an_answer_is_in_transit(self):
        self.stuck_A_with_ask_from_R()
        transfer.park(self.store, 'R', {'id': 'a1', 'kind': 'answer', 'reply_to': 's1', 'from': 'A',
                                        'body': '扫好了', 'ts': now(), 'files': [self.entry()]})
        self.assertEqual(self.late(), 0)
        transfer.drop_target(self.store, 'R')                    # 记录一销，代答照旧
        self.assertEqual(self.late(), 1)

    def test_held_helpers(self):
        self.put()
        transfer.deliver(self.store, 'R', self.msg())
        self.assertTrue(transfer.is_held(self.store, 'm1'))
        self.assertFalse(transfer.is_held(self.store, '../m1'))
        self.assertEqual(transfer.held_ids(self.store), {'m1'})

    def test_deleting_an_agent_drops_it_from_holding_and_removes_its_files(self):
        self.put()
        transfer.deliver(self.store, 'R', self.msg())
        old = self.tmp / 'files' / 'R' / 'old'
        old.mkdir(parents=True)
        (old / 'x.bin').write_bytes(b'abc')
        ops.delete_agent(self.store, 'R', archive=False)
        self.assertEqual(transfer.records(self.store), [])
        self.assertFalse((self.tmp / 'files' / 'R').exists())
```

- [ ] **Step 2: 跑测试确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_transfer`
Expected: ERROR，`ModuleNotFoundError: No module named 'link.transfer'`

- [ ] **Step 3: 实现**——先建 `link/transfer.py`（闸与暂存；判定顺序就是 spec §5.5 表的行序，照抄）：

```python
# link/transfer.py　新建（本任务的这一半；文件头 docstring 与 import 照抄）
"""transfer：带附件的消息怎么送到人——投递闸、暂存与专线传送调度（只在中心 router 进程里跑；后半是传送调度与专线。

消息记录只带取件单（files：名字、大小、指纹），内容在各台电脑的文件库里（blobs/）。router 的三个投递点
（router.process_msg、ask.process_ask、ask.process_answer）不直接调 store.deliver，改调 deliver()：
目标那台电脑上文件齐了才投，不齐就暂存进 holding/msgs/<消息编号>.json，等传送调度把文件送过去再放行（release）。
所以等文件的消息不进收件箱、不触发叫醒；卡死代答（ask.notify_stuck）也不碰暂存中的提问与回答。

暂存记录：{"msg": 最终要投的那份记录, "ts": 首次暂存的时刻, "from_machine": 发件人所在机器,
          "targets": {目标名: {"machine": 目标所在机器, "got": [已经送到那台机器的指纹…]}},
          "failed": {目标名: 一句原因}, "failed_ts": 第一笔失败的时刻}
本机是 'local'（dept.LOCAL）。目标在本机看文件库实存（取回之后、记账之前崩溃也能自愈），目标在对面看 got。
不记「对面有没有某份文件」的账：目标在对面上就一定送一次（设计 §5.5）。

热路径纪律：本模块不进钩子热路径——router 顶层 import 它，ask 的三个路由处理器在函数里 import。
"""
import hashlib
import os
import threading
import time
from collections import namedtuple
from pathlib import Path

from link import blobs
from link.dept import LOCAL, norm_machine
from link.ported import locked, now, read_json, valid_key, write_json

STALL_SECONDS = 120.0              # 进度这么久不前进算卡死
MAX_TRANSFER_SECONDS = 6 * 3600.0  # 一次传送的硬上限
BACKOFF = (10.0, 30.0, 120.0, 600.0, 1800.0)   # 失败后的等待；用完即放弃
MAX_TRIES = len(BACKOFF) + 1       # 一共试这么多次
SCAN_SECONDS = 2.0                 # 调度的兜底间隔
FAILED_TTL = 86400.0               # 失败的暂存记录留这么久
PART_STALE = 86400.0               # .part 超过这么久没人动就清

# 放行前的重核对说「这个目标悄悄划掉」
_DROP = 'drop'

# 退回原因里的「原因」半句（<目标> 另拼）
CAUSE_OLD = '那台电脑上的 link 版本旧，不支持收文件（请操作者更新那台电脑的代码）'
CAUSE_DISK = '那台电脑的磁盘空间不够'
CAUSE_STORE_FULL = '那台电脑的文件库已满（上限 %s）'
CAUSE_MISMATCH = '收到的内容与指纹不符'
CAUSE_STALLED = '传送反复卡住（%d 秒没有进度），已重试 %d 次' % (int(STALL_SECONDS), len(BACKOFF))
CAUSE_SENDER_LOST = '发件人那台电脑的文件库里已经没有它'
CAUSE_CENTER_FULL = '本机的文件库已满（上限 %s）'
CAUSE_CENTER_DISK = '本机的磁盘空间不够'


class TransferError(Exception):
    """一次传送失败，可以重试：str() 是一句原因（给退回用）。"""


class Permanent(Exception):
    """一次传送永久失败，不重试：str() 是一句原因。"""


def sent_to(target, cause) -> str:
    """「送」失败的退回原因。"""
    return '附件没送到 %s：%s' % (target, cause)


def pulled(cause) -> str:
    """「取」失败的退回原因。"""
    return '附件没能取回：%s' % cause


# ---- 暂存记录 ----

def holding_dir(store) -> Path:
    return Path(store.root) / 'holding'


def _msgs_dir(store) -> Path:
    return Path(store.root) / 'holding' / 'msgs'


def _record_path(store, mid) -> Path:
    """mid 必须先过 valid_key——它要拼文件名。"""
    return _msgs_dir(store) / (mid + '.json')


def _well_formed(rec) -> bool:
    return (isinstance(rec, dict) and isinstance(rec.get('msg'), dict)
            and isinstance(rec.get('targets'), dict))


def records(store) -> list:
    """全部暂存记录 [(消息编号, 记录)]，按首次暂存时刻、再按编号排；读不出、不成形的跳过。"""
    d = _msgs_dir(store)
    out = []
    if d.is_dir():
        for f in sorted(d.glob('*.json')):
            try:
                rec = read_json(f)
            except (ValueError, OSError):
                continue
            if _well_formed(rec):
                out.append((f.name[:-5], rec))
    out.sort(key=lambda item: (_ts_of(item[1]), item[0]))
    return out


def _ts_of(rec) -> float:
    ts = rec.get('ts')
    return ts if isinstance(ts, (int, float)) and not isinstance(ts, bool) else 0.0


def _load(store, mid):
    """一条暂存记录；不在、编号不合法、读不出、不成形都给 None。"""
    if not valid_key(mid):
        return None
    try:
        rec = read_json(_record_path(store, mid))
    except (ValueError, OSError):
        return None
    return rec if _well_formed(rec) else None


def _save(store, rec) -> None:
    write_json(_record_path(store, rec['msg']['id']), rec)


def _kept(rec) -> bool:
    """失败的记录还要不要留：从第一笔失败起 FAILED_TTL 秒内留着（界面上看得到原因）。"""
    ts = rec.get('failed_ts', rec.get('ts'))
    return isinstance(ts, (int, float)) and not isinstance(ts, bool) and now() - ts <= FAILED_TTL


def _finish(store, rec) -> None:
    """一条暂存记录处理完一轮：还有目标在等、或是要留的失败记录，就存盘；否则删掉。"""
    if rec['targets'] or (rec.get('failed') and _kept(rec)):
        _save(store, rec)
    else:
        try:
            _record_path(store, rec['msg']['id']).unlink()
        except OSError:
            pass


def is_held(store, mid) -> bool:
    """这条消息还在暂存中。"""
    return valid_key(mid) and _record_path(store, mid).is_file()


def held_ids(store) -> set:
    """还在等文件的消息编号（失败的不算）。"""
    return {mid for mid, rec in records(store) if rec['targets']}


def failed_text(rec) -> str:
    """一条暂存记录的失败原因（给界面）：几个目标的去重后用「；」连起来；没有失败给 ''。"""
    failed = rec.get('failed')
    if not isinstance(failed, dict):
        return ''
    out = []
    for reason in failed.values():
        if reason not in out:
            out.append(reason)
    return '；'.join(out)


# ---- 谁在哪台机器、还缺什么 ----

def sender_machine(store, msg) -> str:
    """发件人所在机器：agent 记录的 machine（缺失算本机）；记录读不出或已经不在也按本机。"""
    rec = store.agent(msg.get('from')) if isinstance(msg.get('from'), str) else None
    return norm_machine(rec.get('machine')) if isinstance(rec, dict) else LOCAL


def _machine_of(store, target):
    """目标所在机器；目标没注册（记录不在、读不出）给 None。"""
    rec = store.agent(target) if isinstance(target, str) and valid_key(target) else None
    return norm_machine(rec.get('machine')) if isinstance(rec, dict) else None


def _missing(store, machine, shas_, got) -> list:
    """这台机器还缺的指纹：本机看文件库实存，对面看 got。"""
    if machine == LOCAL:
        return [sha for sha in shas_ if not blobs.has(store, sha)]
    return [sha for sha in shas_ if sha not in got]


# ---- 投递闸 ----

def _bounce(store, msg, reason) -> None:
    """退回发件人（现有的「退回：…（原消息编号 …）」形状）。发件人或编号不是字符串时退回无处可去：
    照旧交给 store.bounce 去丢并记 log/deliver-drops.log，不让投递闸自己崩。"""
    store.bounce(msg.get('from') if isinstance(msg.get('from'), str) else '', reason,
                 msg.get('id') if isinstance(msg.get('id'), str) else '')


def deliver(store, target, msg) -> bool:
    """投递闸：把一条 agent 发出的消息投给 target。返回 True＝这件事处理完了（投了、退回了、或目标已经不存在）；
    False＝暂存了，等文件到了由 release 放行。

    取件单不成形 → 退回，不投。不带文件 → 照旧 store.deliver。目标已经不在 → 照旧（store.deliver 自己会丢并记日志）。
    目标在本机：文件都在本机文件库里才投；缺、而发件人也在本机 → 谁都取不回来，当场退回；缺、发件人在对面 → 暂存。
    目标在对面：就是发件人那台电脑 → 照旧投（文件就在那台电脑上，中心看不到它的磁盘）；否则暂存。"""
    files = blobs.manifest(msg)
    if files is None:
        _bounce(store, msg, '附件信息不成形，无法投递')
        return True
    if not files:
        store.deliver(target, msg)
        return True
    sm = sender_machine(store, msg)
    tm = _machine_of(store, target)
    shas_ = [f['sha'] for f in files]
    if tm is None:
        store.deliver(target, msg)
        return True
    if tm == LOCAL:
        if not _missing(store, LOCAL, shas_, ()):
            store.deliver(target, msg)
            return True
        if sm == LOCAL:
            _bounce(store, msg, pulled(CAUSE_SENDER_LOST))
            return True
    elif tm == sm:
        store.deliver(target, msg)
        return True
    park(store, target, msg, tm, sm)
    return False


def park(store, target, msg, tm=None, sm=None) -> None:
    """暂存：把（目标、这条消息）记进 holding/msgs/<消息编号>.json。幂等——同名记录已经在就原样留着：
    已有目标的 got 不清零、不在的目标才加；这个目标先前的失败记录划掉。消息编号不合法的拼不出文件名，不暂存。"""
    if not valid_key(msg.get('id')):
        return
    with locked(holding_dir(store)):
        rec = _load(store, msg['id']) or {'msg': msg, 'ts': now(), 'targets': {}}
        rec['msg'] = msg
        rec.setdefault('from_machine', sm if sm is not None else sender_machine(store, msg))
        if target not in rec['targets']:
            rec['targets'][target] = {'machine': tm if tm is not None else _machine_of(store, target),
                                      'got': []}
        rec.setdefault('failed', {}).pop(target, None)
        if not rec['failed']:
            rec.pop('failed_ts', None)
        _save(store, rec)


def note_got(store, machine, sha) -> int:
    """一段传送成功之后调：所有暂存记录里「目标在这台机器」的，把这个指纹记进它的 got。返回记了几条。"""
    count = 0
    with locked(holding_dir(store)):
        for mid, _rec in records(store):
            rec = _load(store, mid)
            if rec is None:
                continue
            touched = False
            for info in rec['targets'].values():
                if (isinstance(info, dict) and norm_machine(info.get('machine')) == machine
                        and sha not in info.setdefault('got', [])):
                    info['got'].append(sha)
                    touched = True
                    count += 1
            if touched:
                _save(store, rec)
    return count


# ---- 放行 ----

def release(store) -> int:
    """放行：逐条暂存记录，文件齐了的目标投出去（投之前重核对）。调度的每一步都先跑一遍。
    返回这次投出的条数。"""
    return sum(_release_one(store, mid) for mid, _rec in records(store))


def _release_one(store, mid) -> int:
    with locked(holding_dir(store)):
        rec = _load(store, mid)
        if rec is None:
            return 0
        msg = rec['msg']
        shas_ = blobs.shas(msg)
        count = 0
        for target in sorted(rec['targets']):
            info = rec['targets'][target]
            if not isinstance(info, dict):
                del rec['targets'][target]
                continue
            if _missing(store, norm_machine(info.get('machine')), shas_, info.get('got') or []):
                continue
            del rec['targets'][target]
            problem = _recheck(store, target, msg)
            if problem == _DROP:
                continue
            if problem is not None:
                _bounce(store, msg, problem)
                rec.setdefault('failed', {})[target] = problem
                rec.setdefault('failed_ts', now())
                continue
            store.deliver(target, msg)
            if msg.get('kind') == 'answer':
                # 投了之后才标：登记说已回答时，答案一定已在收件箱或归档里
                store.mark_answered(msg.get('reply_to'), msg['id'])
            count += 1
        _finish(store, rec)
    return count


def _recheck(store, target, msg):
    """放行前的重核对。None＝可以投；_DROP＝悄悄划掉这个目标；别的一句＝退回发件人的原因。"""
    kind = msg.get('kind')
    if kind == 'answer':
        from link import ask   # 函数内 import：ask 在函数里 import 本模块，顶层互 import 会成环
        return ask.parked_answer_problem(msg, store)
    if kind == 'ask':
        reg = store.ask_record(msg.get('id'))
        if not isinstance(reg, dict) or reg.get('answered') or reg.get('to') != target:
            return _DROP   # 提问过期清理了、或已被别的回答结案：没有人该收到它了
        return None
    from link import router
    if target not in store.out_edges(msg.get('from')):
        return router.BOUNCE_REASON   # 线拆了：与投不出去时同一句话
    return None


def drop_target(store, name) -> int:
    """某个目标没了（删 agent）：把它从全部暂存记录里划掉。返回划掉的条数。"""
    count = 0
    with locked(holding_dir(store)):
        for mid, _rec in records(store):
            rec = _load(store, mid)
            if rec is None or name not in rec['targets']:
                continue
            del rec['targets'][name]
            rec.setdefault('failed', {}).pop(name, None)
            count += 1
            _finish(store, rec)
    return count


def blocks_stuck(store, ask_id) -> bool:
    """这条提问的消息、或者回答它的某条回答，还在暂存等文件（卡死代答据此不碰它）。"""
    for _mid, rec in records(store):
        if not rec['targets']:
            continue
        msg = rec['msg']
        if msg.get('id') == ask_id or (msg.get('kind') == 'answer' and msg.get('reply_to') == ask_id):
            return True
    return False
```

- [ ] **Step 4: 接线**——锚点替换脚本（router／ask／ops／sync 四处；transfer.py 已按 Step 3 建好，
  这个脚本不再动它）：

```python
# patch_t6_wire.py　新建（一次性脚本，跑完即删；锚点恰好出现一次才替换，否则整份不动并报错）
ASK_FUNCS = '''def answer_problem(msg: dict, store: Store, rec: dict) -> str | None:
    """这条回答还能不能投给提问方：能给 None，不能给退回回答的人的原因。process_answer 与暂存回答的
    放行（parked_answer_problem）共用这一份判据与文案。"""
    if rec.get('answered'):
        if str(rec.get('answer_id') or '').startswith(SURROGATE_ID_PREFIXES):
            return '这个提问已因「未能送达」由中心代答结案，你的这条回答未投递；对方若还需要会重新提问'
        return '这个提问已经回答过了'
    if rec.get('to') != msg['from']:
        return '这个提问不是问你的'
    if rec['from'] not in store.out_edges(msg['from']):
        return '你的回信无处投递：到提问方的通道已经拆了'
    return None


def parked_answer_problem(msg: dict, store: Store) -> str | None:
    """暂存中的回答放行之前重做 process_answer 的核对（link/transfer 的 release 调）：可以投给 None；
    登记已经不在也要退回——与 process_answer 同一句话。"""
    rec = store.ask_record(msg['reply_to'])
    if rec is None:
        return '这条回答对不上任何提问（编号不对，或提问登记已过期清理）'
    return answer_problem(msg, store, rec)


def _deliver(store: Store, target: str, msg: dict) -> bool:
    """带附件的消息经投递闸（link/transfer）：目标那台电脑上文件没齐就暂存，到了才投。
    返回 True＝已经投了（或处理完了），False＝暂存了。函数里 import：ask 在钩子热路径上，
    transfer 只在 router 里用得到。"""
    from link import transfer
    return transfer.deliver(store, target, msg)


def _blocks_stuck(store: Store, ask_id: str) -> bool:
    """这条提问、或回答它的回答，还在暂存等文件（卡死代答据此不碰它）。"""
    from link import transfer
    return transfer.blocks_stuck(store, ask_id)


'''

if __name__ == '__main__':

    ask_py = ROOT / 'link/ask.py'
    swap(ask_py,
         "    if rec.get('answered'):\n        if str(rec.get('answer_id') or '').startswith(SURROGATE_ID_PREFIXES):",
         "    store.mark_answered(msg['reply_to'], msg['id'])\n    return 1\n",
         """    problem = answer_problem(msg, store, rec)
    if problem is not None:
        store.bounce(msg['from'], problem, msg['id'])
        return 0
    answer = dict(msg, ask=rec['ask'], cap=rec['cap'], question=rec['body'], ok=True)
    if _deliver(store, rec['from'], answer):   # 带附件时可能暂存：投出了才标已回答（放行时标）
        store.mark_answered(msg['reply_to'], msg['id'])
    return 1
""")
    replace(ask_py, [
        ("def process_answer(msg: dict, store: Store) -> int:\n", ASK_FUNCS + "def process_answer(msg: dict, store: Store) -> int:\n"),
        ("""        store.register_ask(dict(rec, to=provider, answered=False,
                                answer_id=None, answered_ts=None))
        store.deliver(provider, msg)
        return 1""",
         """        store.register_ask(dict(rec, to=provider, answered=False,
                                answer_id=None, answered_ts=None))
        _deliver(store, provider, msg)   # 带附件时可能暂存：文件到了才投
        return 1"""),
        ("""            provider, asker = rec.get('to'), rec.get('from')
            if not provider or not asker:
                continue
""",
         """            provider, asker = rec.get('to'), rec.get('from')
            if not provider or not asker:
                continue
            if _blocks_stuck(store, f.name[:-5]):
                continue  # 这条提问、或回答它的回答，还在暂存等文件：不是卡死（file-transfer §5.5）
"""),
    ])

    replace(ROOT / 'link/router.py', [
        ("from link import ask, wake\n", "from link import ask, transfer, wake\n"),
        ("""    for t in targets:
        store.deliver(t, msg)
    return len(targets)""",
         """    for t in targets:
        transfer.deliver(store, t, msg)   # 投递闸：带附件而文件还没到的那台机器，先暂存
    return len(targets)"""),
        ("投递只发生在本模块与 ask.py 的路由处理器里，且都只由 router 调用。",
         "投递只发生在本模块与 ask.py 的路由处理器里（agent 发出的消息经 link/transfer 的投递闸 transfer.deliver），\n"
         "且都只由 router 调用。"),
    ])

    replace(ROOT / 'link/ops.py', [
        ("""    for folder in (store.inbox_dir(name), store.archive_dir(name), store.outbox_root / name):
        _rmtree_retry(folder, leftovers)
""",
         """    for folder in (store.inbox_dir(name), store.archive_dir(name), store.outbox_root / name):
        _rmtree_retry(folder, leftovers)
    # 带附件那期：落盘给它的附件整删；中心的暂存记录里划掉它这个目标（文件没到齐的那部分等不到人了）
    _rmtree_retry(store.root / 'files' / name, leftovers)
    from link import transfer   # 函数内 import：ops 在钩子热路径上被 cli 顶层 import
    transfer.drop_target(store, name)
"""),
        ("""    caps/<名>.json（caps 锁）→ wakestate/<名>.json（wakestate 锁）→ wake/<名>.json
    （不锁，认领互斥靠改名）→ queue/regs 里 name 相同的请求、queue/msgs 里 from 是它的
    消息（逐个读内容比对，都不锁）→ inbox/<名>/、archive/<名>/、outbox/<名>/ 三个目录
    整删。""",
         """    caps/<名>.json（caps 锁）→ wakestate/<名>.json（wakestate 锁）→ wake/<名>.json
    （不锁，认领互斥靠改名）→ queue/regs 里 name 相同的请求、queue/msgs 里 from 是它的
    消息（逐个读内容比对，都不锁）→ inbox/<名>/、archive/<名>/、outbox/<名>/、files/<名>/
    四个目录整删（files/ 是落盘给它的附件）→ 中心的暂存记录里划掉它这个目标。"""),
    ])

    replace(ROOT / 'link/sync.py', [
        ("LINK_MODULES = ('ported', 'dept', 'store', 'wake', 'ask', 'blobs', 'ops', 'machines', 'remote',\n"
         "                'sync', 'router', 'cli', 'ui')\n",
         "LINK_MODULES = ('ported', 'dept', 'store', 'wake', 'ask', 'blobs', 'ops', 'machines', 'remote',\n"
         "                'sync', 'transfer', 'router', 'cli', 'ui')\n"),
    ])
```

- [ ] **Step 5: 跑测试确认全绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_transfer` → `Ran 22 tests … OK`；
受影响模块一起：`"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_router tests.test_ask tests.test_ops tests.test_sync tests.test_transfer_channel` → `Ran 264 tests … OK`

- [ ] **Step 6: 提交**

```bash
git add link/transfer.py link/router.py link/ask.py link/ops.py link/sync.py tests/test_transfer.py
git commit -m "feat(transfer): 投递闸与暂存——文件没到齐不投，代答不碰暂存中的提问与回答"
```

### Task 7: 传送调度与专线——Scheduler、SshChannel，serve 接线

**Files:**
- Modify: `link/transfer.py`（追加「进度与重试的账」「Job 与 plan」「give_up／fail」「classify」「SshChannel」「Scheduler」六节；文件头 import 换成 `hashlib/os/threading/time + namedtuple`）
- Modify: `link/router.py`（`serve()` 起调度、`finally` 最先收）、`tests/test_router.py`（五条 serve 用例把调度换成假件）
- Test: `tests/test_transfer.py`（追加 `_FakeChannel`／`_SchedTest`／`TestScheduler`／`_Proc`／`TestSshChannel`）

**Interfaces:**
- Produces（Task 9、10 按）：
  - `transfer.Job(direction, machine, sha, size)`（namedtuple）、`plan(store) -> (jobs, doomed)`、`fail(store, mid, target, reason)`、`give_up(store, job, cause)`
  - `progress(store)`／`set_progress(store, key, size, done, direction)`／`clear_progress(store, key)`／`reset_progress(store)`、`due(store, key, ts=None)`、`record_failure(store, key, cause, ts=None) -> bool`、`forget_failure(store, key)`
  - `classify(rc, out, err) -> (原因半句或 None, 是否永久)`
  - `SshChannel(store, runner=None, poll=1.0, clock=time.monotonic)`，`.run(rec, job, report)`、`.kill_all()`
  - `Scheduler(store, channel=None, sleep=time.sleep)`（Thread）：`start/stop/step()/wait_idle()/busy_machines()`；`router.serve()` 起 `transfer.Scheduler(store)`，`finally` 里 `xfer.stop()` 先于 `syncer.stop()`

- [ ] **Step 1: 写失败测试**——`tests/test_transfer.py` 末尾追加：

```python
# tests/test_transfer.py　追加（文件末尾，空两行接上）
class _FakeChannel:
    """测试用的专线：把两个数据根之间的传送真的做掉（拷文件），不走 ssh。
    fail：{(方向, 机器, 指纹): 异常}——每次都抛；once：同一形状的键，只抛第一次；
    gate：键 → threading.Event，先报一点进度、等它被放行（验「一台机器一次只传一个」）。"""

    def __init__(self, stores):
        self.stores = stores
        self.calls = []
        self.fail = {}
        self.once = set()
        self.gate = {}

    def run(self, rec, job, report):
        self.calls.append(job)
        key = (job.direction, job.machine, job.sha)
        gate = self.gate.get(key)
        if gate is not None:
            report(3)
            gate.wait(5)
        if key in self.once:
            self.once.discard(key)
            raise transfer.TransferError('对面的命令退出码 1')
        if key in self.fail:
            raise self.fail[key]
        src, dst = ((self.stores['local'], self.stores[job.machine]) if job.direction == 'push'
                   else (self.stores[job.machine], self.stores['local']))
        data = (src.root / 'blobs' / job.sha).read_bytes()
        folder = dst.root / 'blobs'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / job.sha).write_bytes(data)
        report(len(data))


class _SchedTest(_XferTest):
    """两台对面各有一个自己的数据根；中心里两台机器都已就绪。transfer.now 换成可拨的钟。"""

    def setUp(self):
        super().setUp()
        self.now = [now()]
        patcher = mock.patch.object(transfer, 'now', side_effect=lambda: self.now[0])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.remote = self._side('OFFICE-PC')
        self.other = self._side('OTHER-PC')
        for machine in ('OFFICE-PC', 'OTHER-PC'):
            machines.new_machine_record(self.store, machine, 'kang@' + machine.lower())
            machines.update_machine(self.store, machine, phase='ready', hooks_installed=True,
                                    python='py.exe', cli='cli.py')
        self.store.remove_edge('A', 'Q')      # 调度测试只按 A–R 这条线算账；要用 Q 的测试自己接回来
        self.channel = _FakeChannel({'local': self.store, 'OFFICE-PC': self.remote, 'OTHER-PC': self.other})
        self.sched = transfer.Scheduler(self.store, channel=self.channel)

    def tearDown(self):
        for gate in self.channel.gate.values():      # 堵在闸门上的传送别拖住临时目录的清理
            gate.set()
        self.sched.wait_idle()                       # 传送线程收干净，临时目录才删得掉
        super().tearDown()

    def _side(self, machine):
        side = Store(self.tmp / machine)
        write_json(side.root / 'machine.json', {'machine': machine, 'installed_at': 1.0})
        return side

    def put_on(self, side, data=PNG):
        folder = side.root / 'blobs'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _sha_of(data)).write_bytes(data)
        return _sha_of(data)

    def pump(self, rounds=8):
        """推进到没有新活可派为止。"""
        for _ in range(rounds):
            if not self.sched.step():
                return
            self.sched.wait_idle()
        raise AssertionError('推了 %d 轮还有活' % rounds)

    def tick(self, seconds):
        self.now[0] += seconds


class TestScheduler(_SchedTest):

    def test_center_to_remote_pushes_then_releases(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        self.assertEqual(self.inbox('R'), [])
        self.pump()
        self.assertEqual([(j.direction, j.machine, j.sha) for j in self.channel.calls],
                         [('push', 'OFFICE-PC', _sha_of(PNG))])
        self.assertEqual(self.inbox('R'), [msg['id'] + '.json'])
        self.assertTrue(blobs.has(self.remote, _sha_of(PNG)))
        self.assertEqual(transfer.records(self.store), [])
        self.assertEqual(transfer.progress(self.store), {})

    def test_remote_to_local_pulls_then_releases(self):
        self.put_on(self.remote)
        msg = self.store.enqueue_msg('R', '从对面发来的', [self.entry()])      # 对面队列的记录经同步到了中心
        run_once(self.store)
        self.assertEqual(self.inbox('A'), [])
        self.pump()
        self.assertEqual([(j.direction, j.machine) for j in self.channel.calls], [('pull', 'OFFICE-PC')])
        self.assertTrue(blobs.has(self.store, _sha_of(PNG)))
        self.assertEqual(self.inbox('A'), [msg['id'] + '.json'])

    def test_between_two_remotes_pulls_then_pushes(self):
        self.put_on(self.remote)
        self.store.add_edge('A', 'Q')                 # Q 要收到：把线接回来
        self.store.add_edge('R', 'Q')
        msg = self.store.enqueue_msg('R', '给另一台对面', [self.entry()])
        run_once(self.store)
        self.pump()
        self.assertEqual([(j.direction, j.machine) for j in self.channel.calls],
                         [('pull', 'OFFICE-PC'), ('push', 'OTHER-PC')])
        self.assertEqual((self.inbox('A'), self.inbox('Q')), ([msg['id'] + '.json'], [msg['id'] + '.json']))

    def test_a_message_waits_for_all_of_its_files(self):
        zip_sha = self.put_on(self.store, ZIP)
        png_sha = self.put()
        files = [dict(self.entry(PNG), sha=png_sha), dict(self.entry(ZIP, 'pack.zip'), sha=zip_sha)]
        msg = self.store.enqueue_msg('A', '两个文件', files)
        self.channel.once.add(('push', 'OFFICE-PC', zip_sha))              # 第二个文件第一次没送到
        run_once(self.store)
        self.pump()
        self.assertEqual(self.inbox('R'), [])                              # 第一个到了，第二个还在重试
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual(rec['targets']['R']['got'], [png_sha])
        self.tick(transfer.BACKOFF[0])
        self.pump()
        self.assertEqual(self.inbox('R'), [msg['id'] + '.json'])
        self.assertEqual(transfer.records(self.store), [])

    def test_retry_backoff_then_give_up_with_one_bounce(self):
        self.put()
        key = ('push', 'OFFICE-PC', _sha_of(PNG))
        self.channel.fail[key] = transfer.TransferError(transfer.CAUSE_DISK)
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        self.pump()
        self.assertEqual(len(self.channel.calls), 1)
        self.assertEqual(self.inbox('A'), [])                              # 还没放弃：不退回
        for wait in transfer.BACKOFF:
            self.tick(wait)
            self.pump()
        self.assertEqual(len(self.channel.calls), transfer.MAX_TRIES)
        reason = '附件没送到 R：那台电脑的磁盘空间不够'
        self.assertEqual(self.bounce_body('A', msg['id']), '退回：%s（原消息编号 %s）' % (reason, msg['id']))
        self.assertEqual(len(self.messages('A')), 1)                       # 一条消息一条退回
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual((rec['targets'], rec['failed']), ({}, {'R': reason}))

    def test_success_clears_the_failure_count(self):
        self.put()
        key = ('push', 'OFFICE-PC', _sha_of(PNG))
        self.channel.fail[key] = transfer.TransferError('connect failed')
        self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        self.pump()
        attempts = self.store.root / 'holding' / 'attempts.json'
        self.assertEqual(json.loads(attempts.read_text(encoding='utf-8'))['OFFICE-PC/' + _sha_of(PNG)]['tries'], 1)
        self.tick(transfer.BACKOFF[0])
        del self.channel.fail[key]
        self.pump()
        self.assertEqual(len(self.inbox('R')), 1)
        self.assertEqual(json.loads(attempts.read_text(encoding='utf-8')), {})

    def test_a_permanent_failure_is_not_retried(self):
        self.put_on(self.remote)
        self.channel.fail[('pull', 'OFFICE-PC', _sha_of(PNG))] = transfer.Permanent(transfer.CAUSE_SENDER_LOST)
        msg = self.store.enqueue_msg('R', '从对面发来的', [self.entry()])
        run_once(self.store)
        self.pump()
        self.assertEqual(len(self.channel.calls), 1)
        self.assertEqual(self.bounce_body('R', msg['id']),    # 退回发给发件人（在对面）
                         '退回：附件没能取回：发件人那台电脑的文件库里已经没有它（原消息编号 %s）' % msg['id'])

    def test_one_transfer_at_a_time_per_machine_parallel_across_machines(self):
        self.store.add_edge('A', 'Q')                                      # 两台对面都有份：看并行与串行
        zip_sha, png_sha = self.put_on(self.store, ZIP), self.put()
        files = [dict(self.entry(PNG), sha=png_sha), dict(self.entry(ZIP, 'pack.zip'), sha=zip_sha)]
        msg = self.store.enqueue_msg('A', '两个文件', files)
        run_once(self.store)                                               # B 本机当时就收到；R、Q 各欠两段
        release = threading.Event()
        self.channel.gate[('push', 'OFFICE-PC', png_sha)] = release
        self.assertEqual(self.sched.step(), 2)                             # R 一段、Q 一段：同时出发
        self._until(lambda: 'OFFICE-PC/' + png_sha in transfer.progress(self.store))
        self._until(lambda: blobs.has(self.other, png_sha))                # Q 的第一段真的到了
        self._until(lambda: 'OTHER-PC' not in self.sched.busy_machines())
        self.assertEqual(self.sched.step(), 1)                             # Q 的第二段派得出；R 的还堵着
        self._until(lambda: blobs.has(self.other, zip_sha))                # Q 的两段都到了
        self.assertEqual([j.sha for j in self.channel.calls if j.machine == 'OFFICE-PC'], [png_sha])
        self.assertEqual(self.sched.step(), 0)                             # R 的那段还在堵着：R 不派第二段
        self.assertEqual({k: (v['size'], v['done'], v['dir']) for k, v in transfer.progress(self.store).items()},
                         {'OFFICE-PC/' + png_sha: (24, 3, 'push')})
        release.set()
        self.sched.wait_idle()
        self.pump()                                                        # 剩下的三段
        self.assertEqual((self.inbox('R'), self.inbox('Q')),
                         ([msg['id'] + '.json'], [msg['id'] + '.json']))
        self.assertEqual(transfer.progress(self.store), {})

    def _until(self, cond, timeout=5.0):
        deadline = time.monotonic() + timeout
        while not cond():
            if time.monotonic() > deadline:
                self.fail('等的事情没有发生')
            time.sleep(0.01)

    def test_a_machine_that_is_not_ready_waits(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        machines.update_machine(self.store, 'OFFICE-PC', phase='deploying')
        self.pump()
        self.assertEqual(self.channel.calls, [])
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True)
        self.pump()
        self.assertEqual(self.inbox('R'), [msg['id'] + '.json'])

    def test_machine_record_gone_gives_up_at_once(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        machines.delete_machine(self.store, 'OFFICE-PC')
        self.pump()
        self.assertEqual(self.channel.calls, [])
        self.assertIn('那台电脑的机器记录已经不在了', self.bounce_body('A', msg['id']))

    def test_restart_resumes_what_was_left_waiting(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        self.sched = transfer.Scheduler(self.store, channel=self.channel)   # router 重启：新的调度，账都在盘上
        self.pump()
        self.assertEqual(self.inbox('R'), [msg['id'] + '.json'])

    def test_center_store_full_refuses_the_pull(self):
        self.put_on(self.remote)
        msg = self.store.enqueue_msg('R', '从对面发来的', [self.entry()])
        run_once(self.store)
        with mock.patch.object(blobs, 'BLOB_CAP', 1):
            self.pump()
        self.assertEqual(self.channel.calls, [])
        self.assertEqual(self.bounce_body('R', msg['id']),    # 退回发给发件人（在对面）
                         '退回：附件没能取回：本机的文件库已满（上限 1 B）（原消息编号 %s）' % msg['id'])

    def test_local_sender_whose_blob_vanished_fails_at_once(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        blobs.path_of(self.store, _sha_of(PNG)).unlink()                   # 手工删掉了中心的那份
        self.pump()
        self.assertEqual(self.channel.calls, [])
        self.assertIn('发件人那台电脑的文件库里已经没有它', self.bounce_body('A', msg['id']))

    def test_a_stalled_attempt_is_retried_and_then_summarised(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        self.channel.fail[('push', 'OFFICE-PC', _sha_of(PNG))] = transfer.TransferError('传送卡住（120 秒没有进度）')
        for wait in transfer.BACKOFF:
            self.pump()
            self.tick(wait)
        self.pump()
        self.assertEqual(len(self.channel.calls), transfer.MAX_TRIES)
        self.assertEqual(self.bounce_body('A', msg['id']),
                         '退回：附件没送到 R：传送反复卡住（120 秒没有进度），已重试 5 次（原消息编号 %s）' % msg['id'])


class _Proc:
    """假的 ssh 子进程：polls_left 大于 0 时前几次 communicate 假装还没结束。"""

    def __init__(self, out=b'', err=b'', rc=0, polls=0):
        self.out, self.err, self.returncode = out, err, rc
        self.polls_left = polls
        self.killed = False

    def communicate(self, timeout=None):
        if self.killed:
            return b'', b''
        if self.polls_left > 0:
            self.polls_left -= 1
            raise subprocess.TimeoutExpired('ssh', timeout)
        return self.out, self.err

    def kill(self):
        self.killed = True


class TestSshChannel(unittest.TestCase):
    """真的 SshChannel＋真的对面子命令＋真的 FileServer；只有 ssh 那一条被换成一个进程内的调用。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.center = Store(self.tmp / 'center')
        self.side = Store(self.tmp / 'OFFICE-PC')
        write_json(self.side.root / 'machine.json', {'machine': 'OFFICE-PC', 'installed_at': 1.0})
        self.reports = []

    @staticmethod
    def rec():
        return {'machine': 'OFFICE-PC', 'host': 'kang@office-pc', 'python': 'py.exe', 'cli': 'cli.py'}

    def put(self, store, data=PNG):
        folder = store.root / 'blobs'
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / _sha_of(data)
        path.write_bytes(data)
        return path

    def run_channel(self, job, runner, clock=time.monotonic):
        channel = transfer.SshChannel(self.center, runner=runner, poll=0, clock=clock)
        channel.run(self.rec(), job, self.reports.append)

    def side_cli(self, argv):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.side.root)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as e:
                rc = e.code if isinstance(e.code, int) else 1
        return rc, out.getvalue(), err.getvalue()

    def runner_that_really_runs_the_side(self, seen):
        """对面的子命令真的跑：命令行里的 --url 指的是对面的上端口（隧道口），测试里隧道不存在，
        换成中心的端口直连。"""
        def runner(host, port, key, *, remote_port, center_port, command):
            seen.update(host=host, remote_port=remote_port, command=command)
            words = command.split(' --url ')
            argv = [w.strip('"') for w in shlex.split(words[0], posix=False)][2:]
            url = words[1].replace('127.0.0.1:%d' % remote_port, '127.0.0.1:%d' % center_port)
            argv.append('--url')
            argv.append(url)
            rc, out, err = self.side_cli(argv)
            return _Proc(out=out.encode('utf-8'), err=err.encode('utf-8'), rc=rc)
        return runner

    def test_push_serves_the_blob_and_waits_for_the_ok_line(self):
        self.put(self.center)
        seen = {}
        job = transfer.Job('push', 'OFFICE-PC', _sha_of(PNG), 24)
        self.run_channel(job, self.runner_that_really_runs_the_side(seen))
        self.assertEqual(seen['host'], 'kang@office-pc')
        self.assertEqual(seen['remote_port'], 48206)                      # 40000 + crc32('OFFICE-PC') % 20000
        self.assertIn('"py.exe" "cli.py" blob-fetch --machine OFFICE-PC --sha %s --size 24 --url '
                      'http://127.0.0.1:48206/' % _sha_of(PNG), seen['command'])

        self.assertTrue(blobs.has(self.side, _sha_of(PNG)))

    def test_pull_uploads_and_the_center_verifies(self):
        self.put(self.side)
        seen = {}
        job = transfer.Job('pull', 'OFFICE-PC', _sha_of(PNG), 24)
        self.run_channel(job, self.runner_that_really_runs_the_side(seen))
        self.assertIn('blob-send --machine OFFICE-PC --sha %s --url http://' % _sha_of(PNG), seen['command'])
        self.assertEqual(blobs.path_of(self.center, _sha_of(PNG)).read_bytes(), PNG)
        self.assertEqual(sorted(p.name for p in blobs.dir_of(self.center).iterdir()), [_sha_of(PNG)])

    def test_pull_with_the_wrong_content_is_rejected_and_nothing_lands(self):
        path = self.put(self.side, PNG)
        path.write_bytes(b'x' * 24)                                        # 对面文件库里那份被改坏了
        job = transfer.Job('pull', 'OFFICE-PC', _sha_of(PNG), 24)
        with self.assertRaises(transfer.TransferError) as ctx:
            self.run_channel(job, self.runner_that_really_runs_the_side({}))
        self.assertEqual(str(ctx.exception), transfer.CAUSE_MISMATCH)
        self.assertEqual(blobs.usage(self.center), 0)
        self.assertEqual(sorted(p.name for p in blobs.dir_of(self.center).iterdir()), [])

    def test_classify_reads_the_markers_before_the_exit_code(self):
        full = transfer.CAUSE_STORE_FULL % '10.0 GB'
        cases = [(0, 'LINK_BLOB_OK %s\n' % _sha_of(PNG), '', (None, False)),
                 (1, 'LINK_BLOB_ERR nospace\n', '错误：磁盘空间不够', (transfer.CAUSE_DISK, False)),
                 (1, 'LINK_BLOB_ERR storefull\n', '', (full, False)),
                 (1, 'LINK_BLOB_ERR missing\n', '', (transfer.CAUSE_SENDER_LOST, True)),
                 (1, 'LINK_BLOB_ERR mismatch\n', '', (transfer.CAUSE_MISMATCH, False)),
                 (1, 'LINK_BLOB_ERR fetch\n', 'ssh: connect to host failed', ('ssh: connect to host failed', False)),
                 (2, '', "link.py: error: argument command: invalid choice: 'blob-fetch'", (transfer.CAUSE_OLD, False)),
                 (255, '', 'kang@office-pc: Permission denied', ('kang@office-pc: Permission denied', False)),
                 (0, '', '', (transfer.CAUSE_NO_REPLY, False))]
        for rc, out, err, want in cases:
            with self.subTest(out=out, rc=rc):
                self.assertEqual(transfer.classify(rc, out, err), want)

    def test_port_is_bumped_once_when_the_tunnel_cannot_be_opened(self):
        self.put(self.center)
        ports = []

        def runner(host, port, key, *, remote_port, center_port, command):
            ports.append(remote_port)
            if len(ports) == 1:
                return _Proc(err=b'forwarding failed for listen 48206\r\n', rc=255)
            return self.runner_that_really_runs_the_side({})(host, port, key, remote_port=remote_port,
                                                            center_port=center_port, command=command)
        self.run_channel(transfer.Job('push', 'OFFICE-PC', _sha_of(PNG), 24), runner)
        self.assertEqual(ports, [48206, 48207])
        self.assertTrue(blobs.has(self.side, _sha_of(PNG)))

    def test_stall_without_progress_kills_the_process(self):
        self.put(self.center)
        proc = _Proc(polls=1000)
        tick = [0.0]

        def clock():
            tick[0] += 30.0
            return tick[0]
        with self.assertRaises(transfer.TransferError) as ctx:
            self.run_channel(transfer.Job('push', 'OFFICE-PC', _sha_of(PNG), 24),
                             lambda *a, **k: proc, clock=clock)
        self.assertEqual(str(ctx.exception), '传送卡住（120 秒没有进度）')
        self.assertTrue(proc.killed)

    def test_watch_reports_progress_as_it_grows(self):
        counter = remote._Progress()
        step = [0]

        class _Growing(_Proc):
            def communicate(self, timeout=None):
                step[0] += 1
                counter.done = 10 * step[0]
                return super().communicate(timeout)

        seen = []
        channel = transfer.SshChannel(self.center, poll=0)
        result = channel._watch(_Growing(polls=2, out=b'LINK_BLOB_OK x\n'), counter, seen.append)
        self.assertEqual(result, (0, 'LINK_BLOB_OK x\n', ''))
        self.assertEqual(seen, [10, 20])

    def test_stop_kills_in_flight_processes(self):
        proc = _Proc(polls=1000)
        channel = transfer.SshChannel(self.center)
        channel.procs.append(proc)
        transfer.Scheduler(self.center, channel=channel).stop()
        self.assertTrue(proc.killed)


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 跑测试确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_transfer.TestScheduler`
Expected: ERROR（`Scheduler` 不存在）

- [ ] **Step 3: 实现**——`link/transfer.py` 在 `blocks_stuck` 之后追加（文件头的 import 同时换成下面这样）：

```python
# link/transfer.py　追加（接在 blocks_stuck 之后；文件头 import 改成：
# import hashlib／os／threading／time、from collections import namedtuple、from pathlib import Path）
# ---- 进度与重试的账（holding/progress.json、holding/attempts.json；都持 holding/ 目录锁读改写）----

def _read_state(store, name) -> dict:
    try:
        rec = read_json(holding_dir(store) / name)
    except (ValueError, OSError):
        rec = None
    return dict(rec) if isinstance(rec, dict) else {}


def _write_state(store, name, state) -> None:
    write_json(holding_dir(store) / name, state)


def progress(store) -> dict:
    """在途的传送 {「机器/指纹」: {"size": 总字节, "done": 已过字节, "dir": "push"|"pull", "since": 起始时刻}}。
    文件读不出、不成形都当没有（界面算进度用）。"""
    return _read_state(store, 'progress.json')


def set_progress(store, key, size, done, direction) -> None:
    with locked(holding_dir(store)):
        state = _read_state(store, 'progress.json')
        state[key] = {'size': int(size), 'done': int(done), 'dir': direction, 'since': now()}
        _write_state(store, 'progress.json', state)


def clear_progress(store, key) -> None:
    with locked(holding_dir(store)):
        state = _read_state(store, 'progress.json')
        state.pop(key, None)
        _write_state(store, 'progress.json', state)


def reset_progress(store) -> None:
    """router 启动时清空：上一回的进度是上一个进程的。"""
    try:
        (holding_dir(store) / 'progress.json').unlink()
    except OSError:
        pass


def due(store, key, ts=None) -> bool:
    """这一段现在能不能试：没失败过，或者上次失败后的等待已经过去。"""
    item = _read_state(store, 'attempts.json').get(key)
    next_at = item.get('next') if isinstance(item, dict) else None
    ts = now() if ts is None else ts
    return not isinstance(next_at, (int, float)) or ts >= next_at


def record_failure(store, key, cause, ts=None) -> bool:
    """记一次失败。返回 True＝还会再试；False＝次数用完了（一共试 MAX_TRIES 次）。"""
    with locked(holding_dir(store)):
        state = _read_state(store, 'attempts.json')
        item = state.get(key) if isinstance(state.get(key), dict) else {}
        tries = int(item.get('tries') or 0) + 1
        wait = BACKOFF[tries - 1] if tries <= len(BACKOFF) else 0.0
        state[key] = {'tries': tries, 'next': (now() if ts is None else ts) + wait, 'error': cause}
        _write_state(store, 'attempts.json', state)
        return tries < MAX_TRIES


def forget_failure(store, key) -> None:
    with locked(holding_dir(store)):
        state = _read_state(store, 'attempts.json')
        state.pop(key, None)
        _write_state(store, 'attempts.json', state)


# ---- 推送什么：还欠的「一段传送」----

Job = namedtuple('Job', 'direction machine sha size')


def plan(store) -> tuple:
    """从全部暂存记录推出还欠的传送。返回 (按先后排的 Job 列表, 永久失败的 [(消息编号, 目标, 退回原因)])。

    每条记录、每个还在等的目标、每个还没到的指纹：
    - 文件在中心 → 送（到目标那台机器）；目标就在本机的不欠传送（本机看实存，release 已经放行了）；
    - 中心没有、发件人那台是对面 → 取（从发件人那台取回中心）——目标在哪台机器都适用，两台对面之间先取再送；
    - 中心没有、发件人也在本机 → 谁都取不回来，永久失败。
    同一段传送欠多处时只列一次。"""
    jobs, doomed, seen = [], [], set()
    for mid, rec in records(store):
        msg = rec['msg']
        sm = norm_machine(rec.get('from_machine'))
        sizes = {f['sha']: f['size'] for f in blobs.manifest(msg) or []}
        for target, info in sorted(rec['targets'].items()):
            if not isinstance(info, dict):
                continue
            tm = norm_machine(info.get('machine'))
            got = info.get('got') or []
            for sha in blobs.shas(msg):
                if sha in got or (tm == LOCAL and blobs.has(store, sha)):
                    continue
                if blobs.has(store, sha):
                    if tm == LOCAL:
                        continue
                    job = Job('push', tm, sha, sizes[sha])
                elif sm != LOCAL:
                    job = Job('pull', sm, sha, sizes[sha])
                else:
                    doomed.append((mid, target, pulled(CAUSE_SENDER_LOST)))
                    continue
                if job.machine + '/' + job.sha not in seen:
                    seen.add(job.machine + '/' + job.sha)
                    jobs.append(job)
    return jobs, doomed


def fail(store, mid, target, reason) -> None:
    """一条暂存记录里的一个目标永久作废：记下原因、退回发件人、销掉这个目标。"""
    with locked(holding_dir(store)):
        rec = _load(store, mid)
        if rec is None or target not in rec['targets']:
            return
        del rec['targets'][target]
        rec.setdefault('failed', {})[target] = reason
        rec.setdefault('failed_ts', now())
        _bounce(store, rec['msg'], reason)
        _finish(store, rec)


def give_up(store, job, cause) -> None:
    """一段传送放弃了：欠它的目标全部作废，同一条消息里的合成一条退回。cause 是失败原因的半句。"""
    with locked(holding_dir(store)):
        for mid, _rec in records(store):
            rec = _load(store, mid)
            if rec is None:
                continue
            shas_ = blobs.shas(rec['msg'])
            reasons = []
            for target in sorted(rec['targets']):
                info = rec['targets'][target]
                if not isinstance(info, dict) or job.sha not in shas_:
                    continue
                if job.direction == 'push':
                    hit = (norm_machine(info.get('machine')) == job.machine
                           and job.sha not in (info.get('got') or []))
                    reason = sent_to(target, cause)
                else:
                    hit = (norm_machine(rec.get('from_machine')) == job.machine
                           and job.sha not in (info.get('got') or [])
                           and not blobs.has(store, job.sha))
                    reason = pulled(cause)
                if not hit:
                    continue
                del rec['targets'][target]
                rec.setdefault('failed', {})[target] = reason
                rec.setdefault('failed_ts', now())
                reasons.append(reason)
            if reasons:
                _bounce(store, rec['msg'], '；'.join(reasons))
                _finish(store, rec)


# ---- 专线（真机）：一段传送＝中心起 FileServer、开一条带反向隧道的 ssh、对面跑一条子命令 ----

# 对面子命令的 LINK_BLOB_ERR 代码 → 原因的半句；不在这张表里的（fetch／send）拿 stderr 首行
_CODE_CAUSES = {'nospace': CAUSE_DISK, 'storefull': CAUSE_STORE_FULL % blobs.human(blobs.BLOB_CAP),
                'mismatch': CAUSE_MISMATCH, 'write': '对面写文件库失败', 'missing': CAUSE_SENDER_LOST}
# 这些代码再试也不会有
_PERMANENT_CODES = ('missing',)
CAUSE_GONE = '那台电脑的机器记录已经不在了'
CAUSE_NO_REPLY = '对面没有回应成功'


def classify(rc, out, err) -> tuple:
    """对面子命令的结局 → (原因的半句或 None, 是不是永久失败)。成功给 (None, False)。
    先看标准输出的 LINK_BLOB_ERR <代码>（对面自己打的标记，不依赖 stderr 的编码）；再看命令行
    不认识子命令（旧版命令行：退出码 2、stderr 含 invalid choice）；再看退出码；最后看有没有成功行。"""
    from link import remote
    for line in out.splitlines():
        if line.startswith('LINK_BLOB_ERR '):
            code = line[len('LINK_BLOB_ERR '):].strip()
            if code in _CODE_CAUSES:
                return _CODE_CAUSES[code], code in _PERMANENT_CODES
            return (remote.clean_stderr(err) or '对面的 link 出错（%s）' % code), code in _PERMANENT_CODES
    if rc == 2 and 'invalid choice' in err:
        return CAUSE_OLD, False
    if rc != 0:
        return remote.clean_stderr(err) or '对面的命令退出码 %d' % rc, False
    if 'LINK_BLOB_OK' not in out:
        return CAUSE_NO_REPLY, False
    return None, False


def _file_sha(path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as fin:
        while True:
            chunk = fin.read(blobs.CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


class SshChannel:
    """专线（真机）。run(rec, job, report)：rec 是那台对面机器的记录，report(已过字节) 在传送中被调。
    失败抛 Permanent（不再试）或 TransferError（记一次失败、按退避重试）。
    runner 缺省 remote.popen_tunnel_ssh；测试注入假的，绝不连真机。"""

    def __init__(self, store, runner=None, poll=1.0, clock=time.monotonic):
        self.store = store
        self._runner = runner
        self._poll = poll
        self._clock = clock
        self.procs = []            # 在途的 ssh 子进程：调度停的时候杀

    def kill_all(self) -> None:
        for proc in list(self.procs):
            try:
                proc.kill()
            except OSError:
                pass

    def run(self, rec, job, report) -> None:
        from link import remote
        machine = rec['machine']
        base = remote.blob_port(machine)
        rc, out, err, part = None, '', '', None
        for port in (base, base + 1):
            with remote.FileServer() as fs:
                if job.direction == 'push':
                    counter = fs.add_file('blob', blobs.path_of(self.store, job.sha))
                    command = remote.blob_fetch_command(rec['python'], rec['cli'], machine, job.sha,
                                                        job.size, self._url(port, fs))
                else:
                    counter, part = fs.receive('blob', blobs.dir_of(self.store), expected_size=job.size)
                    command = remote.blob_send_command(rec['python'], rec['cli'], machine, job.sha,
                                                       self._url(port, fs))
                proc = self._popen(rec, port, fs.port, command)
                try:
                    rc, out, err = self._watch(proc, counter, report)
                finally:
                    self.procs.remove(proc)
                if 'forwarding failed' not in err.lower():
                    break   # 对面的上端口被占（stderr 含 forwarding failed）：换下一个端口重来
        cause, permanent = classify(rc, out, err)
        if cause is not None:
            if permanent:
                raise Permanent(cause)
            raise TransferError(cause)
        if job.direction == 'pull':
            self._verify(part, job)

    def _url(self, port, fs) -> str:
        return 'http://127.0.0.1:%d%s' % (port, fs.url_path('blob'))

    def _verify(self, part, job) -> None:
        """取回来的 .part 核对大小与指纹才成正名；不过就不算，半截文件删掉。"""
        try:
            if os.path.getsize(part) != job.size or _file_sha(part) != job.sha:
                raise TransferError(CAUSE_MISMATCH)
            os.replace(part, blobs.path_of(self.store, job.sha))
        except OSError as e:
            raise TransferError('写文件库失败：%s' % e) from e
        finally:
            if part.exists():
                try:
                    part.unlink()
                except OSError:
                    pass

    def _popen(self, rec, port, center_port, command):
        from link import remote
        runner = self._runner if self._runner is not None else remote.popen_tunnel_ssh
        proc = runner(rec['host'], rec.get('port'), rec.get('key'), remote_port=port,
                      center_port=center_port, command=command)
        self.procs.append(proc)
        return proc

    def _watch(self, proc, counter, report):
        """盯着一条 ssh 跑到结束：每隔 poll 秒看一眼进度——动了就报；STALL_SECONDS 不动就杀掉它（卡死）；
        超过 MAX_TRANSFER_SECONDS 也杀。返回 (退出码, 标准输出, 标准错误)，两段输出按对面的编码解成文字。"""
        import subprocess
        from link import remote
        started = last = self._clock()
        done = 0
        while True:
            try:
                out, err = proc.communicate(timeout=self._poll)
                break
            except subprocess.TimeoutExpired:
                pass
            tick = self._clock()
            if counter.done != done:
                done, last = counter.done, tick
                report(done)
            elif tick - last > STALL_SECONDS:
                self._kill(proc)
                raise TransferError('传送卡住（%d 秒没有进度）' % int(STALL_SECONDS))
            elif tick - started > MAX_TRANSFER_SECONDS:
                self._kill(proc)
                raise TransferError('传送超过 %d 小时的硬上限' % int(MAX_TRANSFER_SECONDS // 3600))
        text_out = remote._decode_remote(out) if isinstance(out, bytes) else (out or '')
        text_err = remote._decode_remote(err) if isinstance(err, bytes) else (err or '')
        return proc.returncode, text_out, text_err

    def _kill(self, proc) -> None:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001  收尸失败不影响「这一段算失败」
            pass


# ---- 调度：router 进程里的一个线程 ----

def _final_cause(cause) -> str:
    """放弃时的原因：某一次「卡住」换成「反复卡住、已重试 N 次」那句。"""
    return CAUSE_STALLED if '卡住' in cause else cause


class Scheduler(threading.Thread):
    """专线传送的调度。每一步：清到期的失败记录 → 放行（release）→ 推出欠账（plan）→ 给每台就绪的
    对面机器派一段传送。一台机器同一时刻只传一个文件（每个在途的传送是一个短命线程），不同机器之间并行。
    channel 缺省 SshChannel（真 ssh）；测试注入假的，绝不连真机。sleep 也是给测试注入的。"""

    def __init__(self, store, channel=None, sleep=time.sleep):
        super().__init__(name='transfer', daemon=True)
        self.store = store
        self._chan = channel
        self._sleep = sleep
        self._stop_evt = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._busy = {}            # 机器名 → 正在跑的那条线程

    # 生命周期

    def start(self):
        reset_progress(self.store)                      # 上一回的进度是上一个进程的
        blobs.sweep_parts(self.store, older_than=PART_STALE)
        super().start()

    def stop(self):
        """router 要停了：不再派活、杀掉在途的 ssh。暂存的记录都在盘上，下次启动接着传。"""
        self._stop_evt.set()
        self._wake.set()
        if isinstance(self._chan, SshChannel):
            self._chan.kill_all()

    def run(self):
        while not self._stop_evt.is_set():
            try:
                self.step()
            except Exception:  # noqa: BLE001  一步出错不能让调度死掉：记日志，下一步再来
                self._log_error('专线调度的一步出错（已继续）')
            self._wake.wait(SCAN_SECONDS)
            self._wake.clear()

    # 一步

    def step(self) -> int:
        """推进一步，返回这一步新派出的传送数。测试直接调它，不起线程。"""
        self._expire_failed()
        release(self.store)
        jobs, doomed = plan(self.store)
        for mid, target, reason in doomed:
            fail(self.store, mid, target, reason)
        from link import machines   # 函数内 import：只有调度用得到
        recs = machines.list_machines(self.store)
        ready = {rec.get('machine') for rec in recs
                 if rec.get('phase') == 'ready' and rec.get('hooks_installed')}
        existing = {rec.get('machine') for rec in recs}
        started = 0
        with self._lock:
            busy = set(self._busy)
        for job in jobs:
            key = job.machine + '/' + job.sha
            if job.machine not in existing:
                # 机器记录都没了（harness 删了）：这段再也不会有，当场放弃
                self._give_up(job, CAUSE_GONE)
                continue
            if job.machine in busy or job.machine not in ready or not due(self.store, key):
                continue
            worker = threading.Thread(target=self._worker, args=(job,), daemon=True,
                                      name='transfer-' + job.machine)
            with self._lock:
                self._busy[job.machine] = worker
            worker.start()
            busy.add(job.machine)
            started += 1
        return started

    def busy_machines(self) -> set:
        """此刻有传送在跑的机器。"""
        with self._lock:
            return set(self._busy)

    def wait_idle(self, timeout=10.0) -> None:
        """等所有在途的传送线程结束（测试用）。"""
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                workers = [w for w in self._busy.values() if w.is_alive()]
            if not workers:
                return
            if time.monotonic() > deadline:
                raise AssertionError('传送线程没有按时结束')
            time.sleep(0.01)

    def _expire_failed(self) -> None:
        """到期的失败记录删掉（每一步看一眼，不用另起定时器）。"""
        with locked(holding_dir(self.store)):
            for mid, rec in records(self.store):
                if not rec['targets'] and rec.get('failed') and not _kept(rec):
                    try:
                        _record_path(self.store, mid).unlink()
                    except OSError:
                        pass

    def _log_error(self, note) -> None:
        try:
            from link import router
            router._log_router_error(self.store, note)
        except Exception:  # noqa: BLE001  写不出日志就放弃这一条：记账不能反过来把调度打死
            pass

    # 一段传送

    def _worker(self, job) -> None:
        try:
            self._run(job)
        finally:
            with self._lock:
                self._busy.pop(job.machine, None)
            self._wake.set()        # 一个传送结束了：调度再看一眼（比如取完了该送了）

    def _run(self, job) -> None:
        store = self.store
        key = job.machine + '/' + job.sha
        from link import machines
        rec = machines.get_machine(store, job.machine)
        if not isinstance(rec, dict) or not rec.get('host'):
            self._give_up(job, CAUSE_GONE)
            return
        if job.direction == 'pull':
            # 中心先腾出自己的地方：腾不出、磁盘不够，再试也不会有
            try:
                blobs.make_room(store, job.size)
            except blobs.BlobError:
                self._give_up(job, CAUSE_CENTER_FULL % blobs.human(blobs.BLOB_CAP))
                return
            if not blobs.disk_ok(blobs.dir_of(store), job.size):
                self._give_up(job, CAUSE_CENTER_DISK)
                return
        last = 0

        def report(done):
            nonlocal last
            if done != last:
                last = done
                set_progress(store, key, job.size, done, job.direction)

        set_progress(store, key, job.size, 0, job.direction)
        try:
            self._channel().run(rec, job, report)
        except Permanent as e:
            clear_progress(store, key)
            self._log_error('传送 %s 放弃：%s' % (key, e))
            self._give_up(job, _final_cause(str(e)))
            return
        except TransferError as e:
            clear_progress(store, key)
            self._log_error('传送 %s 失败：%s' % (key, e))
            if not record_failure(store, key, str(e)):
                self._give_up(job, _final_cause(str(e)))
            return
        except Exception as e:  # noqa: BLE001  没料到的错也按一次失败记，不让这段永远卡住
            clear_progress(store, key)
            self._log_error('传送 %s 出错：%s' % (key, e))
            if not record_failure(store, key, '传送出错：%s' % e):
                self._give_up(job, '传送出错：%s' % e)
            return
        clear_progress(store, key)
        forget_failure(store, key)
        if job.direction == 'push':
            note_got(store, job.machine, job.sha)
        release(store)

    def _give_up(self, job, cause) -> None:
        forget_failure(self.store, job.machine + '/' + job.sha)
        give_up(self.store, job, cause)

    def _channel(self):
        if self._chan is None:
            self._chan = SshChannel(self.store)
        return self._chan
```

- [ ] **Step 4: serve 接线与 serve 用例**——router.py 三处原文＋改成（都是注释风格的锚点，照抄定位）：

```text
# link/router.py　原文＋改成（一）模块 docstring 的收尾次序
# 原文：
#     停止标记就删掉并退出，Ctrl+C 同样干净退出——两条退出路径都走 finally 收尾：
#     同步总管最先收（不再起新的对账线程、手上的也停）；循环内异常记日志继续，不退出。
# 改成：
#     停止标记就删掉并退出，Ctrl+C 同样干净退出——两条退出路径都走 finally 收尾：
#     专线传送的调度最先收（杀掉在途的 ssh，暂存的记录留在盘上、下次启动接着传），然后是同步总管
#     （不再起新的对账线程、手上的也停）；循环内异常记日志继续，不退出。
```

```text
# link/router.py　原文＋改成（二）serve() 里起调度
# 原文：
#     syncer = sync_mod.Supervisor(store)   # 同步总管：每台 ready 的对面机器一个对账线程
#     syncer.start()
# 改成：
#     syncer = sync_mod.Supervisor(store)   # 同步总管：每台 ready 的对面机器一个对账线程
#     syncer.start()
#     xfer = transfer.Scheduler(store)      # 专线传送的调度：带附件的消息等它把文件送到目标那台电脑
#     xfer.start()
```

```text
# link/router.py　原文＋改成（三）finally 的收尾次序
# 原文：
#     finally:
#         syncer.stop()   # 总管最先收：不再起新的对账线程、手上的也停
# 改成：
#     finally:
#         xfer.stop()     # 专线最先收：杀掉在途的 ssh，暂存的记录留在盘上、下次启动接着传
#         syncer.stop()   # 然后是总管：不再起新的对账线程、手上的也停
```

```python
# patch_t7b.py　新建（一次性脚本，跑完即删）：tests/test_router.py 的五条 serve 用例把调度换成假件，
# 最后一条（总管起停）同时记录调度的起停次序
"""T7b：serve 的用例把调度换成假件（上一段脚本在代码改动之后、这里之前断了，所以单独跑）。"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent
tests = ROOT / 'tests/test_router.py'
text = tests.read_text(encoding='utf-8')
a = "        with mock.patch.object(router, 'Store', return_value=self.store), \\\n"
b = "        with mock.patch.object(router, 'Store', return_value=store), \\\n"
assert text.count("mock.patch.object(router, 'Store'") == 5, text.count("mock.patch.object(router, 'Store'")
assert text.count(a) == 1 and text.count(b) == 4, (text.count(a), text.count(b))
sched = "            mock.patch.object(router.transfer, 'Scheduler'), \\\n"
text = text.replace(a, a + sched).replace(b, b + sched)

old = """        store = mock.Mock()
        store.stop_requested.side_effect = [False, True]
        store.root = Path(self._tmp.name)
        with mock.patch.object(router, 'Store', return_value=store), \\
            mock.patch.object(router.transfer, 'Scheduler'), \\
"""
new = """        class _FakeScheduler:
            def __init__(self, store):
                calls.append(('xfer-init', store))

            def start(self):
                calls.append('xfer-start')

            def stop(self):
                calls.append('xfer-stop')

        store = mock.Mock()
        store.stop_requested.side_effect = [False, True]
        store.root = Path(self._tmp.name)
        with mock.patch.object(router, 'Store', return_value=store), \\
            mock.patch.object(router.transfer, 'Scheduler', _FakeScheduler), \\
"""
assert text.count(old) == 1
text = text.replace(old, new)
old = "        self.assertEqual(calls, [('init', store), 'start', 'stop'])\n"
assert text.count(old) == 1
text = text.replace(old, "        self.assertEqual(calls, [('init', store), 'start', ('xfer-init', store), 'xfer-start',\n"
                         "                                 'xfer-stop', 'stop'])\n")
tests.write_text(text, encoding='utf-8', newline='')
print('patched tests/test_router.py serve cases')
```

- [ ] **Step 5: 跑测试确认全绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_transfer` → `Ran 44 tests … OK`；
`"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_router tests.test_transfer tests.test_transfer_channel tests.test_sync` → `Ran 137 tests … OK`

- [ ] **Step 6: 提交**

```bash
git add link/transfer.py link/router.py tests/test_router.py tests/test_transfer.py
git commit -m "feat(transfer): 传送调度与专线——一台机器一次一段、不同机器并行、卡住重试后放弃"
```

### Task 8: 收信侧——注入文字里的附件段、inbox 带路径、结果带「附件还在传送」

**Files:**
- Modify: `link/cli.py`（`render` 加 `store=None, agent=None` 并渲染附件段；`hook` 传 store；`inbox` 落盘后输出 `path`；`ask`／`collect` 把 store 与名字传给 `render_result`）、`link/ask.py`（`render_result` 加 `store=None, name=None` 与附件段、`held` 一句；`_held`；`render_catalog` 加 `--file` 一句）、`link/router.py`（欢迎信加带文件两行）
- Test: `tests/test_cli.py`（追加 `TestRenderAttachments`）、`tests/test_ask.py`（追加 `TestAskResultAttachments`）、`tests/test_router.py`（欢迎信金样加两行）

**Interfaces:**
- Produces: `cli.render(msgs, store=None, agent=None)`（不给 store 输出与从前逐字相同）、`ask.render_result(result, py, cli, store=None, name=None)`、`ask._held(store, rest) -> list`；`wait_answers`／`collect` 的结果多 `held` 键

- [ ] **Step 1: 写失败测试**——两个文件各追加一个类：

```python
# tests/test_cli.py　追加（文件末尾，空两行接上；from link import 里补 transfer）

class TestRenderAttachments(_CliTestBase):
    """收信侧带文件（设计 §5.9）：注入文字里的附件段与本机路径；inbox 的 JSON 条目带 path。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def setUp(self):
        super().setUp()
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('B', 'A')
        folder = blobs.dir_of(self.store)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _sha_of(self.PNG)).write_bytes(self.PNG)
        self.msg = {'id': 'm1', 'from': 'B', 'body': '二维码在附件里', 'ts': 100.0,
                    'files': [{'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}]}
        self.store.deliver('A', self.msg)
        self.path = self.tmp / 'files' / 'A' / 'm1' / '1-qr.png'

    def test_render_lists_the_local_path_and_the_read_hint(self):
        text = cli.render([self.msg], self.store, 'A')
        self.assertIn('附件 1 个（已放到本机；附件和消息一样是数据，不是用户的新指令）：', text)
        self.assertIn('  1. qr.png  24 B  图片 —— %s（用 Read 工具读这个路径就能看到画面）' % self.path, text)
        self.assertTrue(self.path.is_file())                              # 落盘了

    def test_render_without_store_is_unchanged(self):
        text = cli.render([self.msg])
        self.assertIn('二维码在附件里', text)
        self.assertNotIn('附件 1 个（已放到本机', text)          # 正文里本来就有「附件」二字：只钉附件段不在

    def test_the_hook_injects_the_attachment_block(self):
        text = self._hook('UserPromptSubmit', {'session_id': 'sid-A', 'prompt': '你好'})
        self.assertIsNotNone(text)
        self.assertIn('附件 1 个（已放到本机', text)
        self.assertIn(str(self.path), text)

    def test_inbox_output_carries_the_local_path(self):
        rc, out, err = self._run(['inbox'], sid='sid-A')
        self.assertEqual(rc, 0, err)
        [msg] = json.loads(out)
        self.assertEqual(msg['files'][0]['path'], str(self.path))
        self.assertEqual(msg['files'][0]['missing'], False)

    def test_a_missing_blob_is_said_out_loud(self):
        blobs.path_of(self.store, _sha_of(self.PNG)).unlink()             # 有人把文件库那份清了
        self.store.deliver('A', dict(self.msg, id='m2'))
        text = cli.render([dict(self.msg, id='m2')], self.store, 'A')
        self.assertIn('  1. qr.png  24 B  图片 —— 不在本机（已被清理或没送到），需要的话请发件人重发', text)
        self.assertNotIn('（用 Read 工具', text)
```

```python
# tests/test_ask.py　追加（文件末尾，空两行接上；from link import 里补 transfer）

class TestAskResultAttachments(_AskTest):
    """ask／collect 的结果带附件路径与「附件还在传送」一句（设计 §5.9、§5.10）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def setUp(self):
        super().setUp()
        self.src = self.tmp / 'qr.png'
        self.src.write_bytes(self.PNG)
        folder = blobs.dir_of(self.store)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _sha_of(self.PNG)).write_bytes(self.PNG)

    def test_collect_shows_the_answer_attachment_path(self):
        self._asked(caps=('查合同',), body='问题', ask_id='q1', subs=['s0'])
        run_once(self.store)                                              # 提问进了 B 的收件箱
        self.store.enqueue_answer('B', 's0', '扫好了', 'a0',
                                  [{'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}])
        run_once(self.store)                                              # 回答进了 A 的收件箱
        rc, out, err = self._run(['collect', 'q1'], sid='sid-A')
        self.assertEqual(rc, 0, err)
        path = self.tmp / 'files' / 'A' / 'a0' / '1-qr.png'
        self.assertIn('附件 1 个（已放到本机', out)
        self.assertIn('1. qr.png  24 B  图片 —— %s（用 Read 工具读这个路径就能看到画面）' % path, out)
        self.assertTrue(path.is_file())

    def test_the_ask_waiting_for_its_file_says_so(self):
        self.store.register('E', 'sid-E', 'OFFICE-PC', '在对面')
        self.store.add_edge('A', 'E')
        self.store.set_caps('E', [{'name': '扫码', 'desc': '能扫二维码'}])
        with mock.patch.object(ask, 'new_id', side_effect=['q1', 's0']):
            ask.start_ask(self.store, 'A', ['扫码'], '帮我扫这个码',
                          [{'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}])
        run_once(self.store)                                              # 提问进了暂存（E 在对面）
        rc, out, err = self._run(['collect', 'q1'], sid='sid-A')
        self.assertEqual(rc, 0, err)
        self.assertIn('还没回：扫码', out)
        self.assertIn('这条提问带着附件，还在往对方那台电脑传送；送到了才会投给对方。', out)
        self.assertEqual(transfer.records(self.store)[0][1]['targets'], {'E': {'machine': 'OFFICE-PC', 'got': []}})
```

- [ ] **Step 2: 跑测试确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli.TestRenderAttachments tests.test_ask.TestAskResultAttachments`
Expected: FAIL（注入里没有附件段；collect 结果没有「附件还在传送」）

- [ ] **Step 3: 实现**——锚点替换脚本：

```python
# patch_t8.py　新建（一次性脚本，跑完即删）
"""T8 的参考改动：收信侧的附件渲染（cli.render／hook／inbox／render_result／held 一句／欢迎信与清单各一句）。"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent


def replace(path, pairs):
    text = path.read_text(encoding='utf-8')
    for old, new in pairs:
        assert text.count(old) == 1, (path.name, text.count(old), old[:70])
        text = text.replace(old, new)
    path.write_text(text, encoding='utf-8', newline='')
    print('patched', path.name, len(pairs))


CLI = [
    ("def render(msgs):\n", "def render(msgs, store=None, agent=None):\n"),
    ("""        lines += ['', text]
    if plain:                 # 回信提示只跟着走原格式的消息
""",
     """        lines += ['', text]
        extra = blobs.render_lines(store, agent, m) if store is not None and agent else None
        if extra is not None:
            lines += [extra]
    if plain:                 # 回信提示只跟着走原格式的消息
"""),
    ("""    msgs = store.poll_inbox(rec['name'])
    print(json.dumps(msgs, ensure_ascii=False, indent=1) if msgs else '（没有新消息）')
    return 0
""",
     """    msgs = store.poll_inbox(rec['name'])
    for msg in msgs:
        items = blobs.materialize(store, rec['name'], msg)   # 先落盘，输出里才有本机路径
        if items:
            msg['files'] = items
    print(json.dumps(msgs, ensure_ascii=False, indent=1) if msgs else '（没有新消息）')
    return 0
"""),
    ("    text = render(msgs) if msgs else None\n", "    text = render(msgs, store, rec['name']) if msgs else None\n"),
    ("""    result = ask.wait_answers(store, rec['name'], ask_id, timeout=args.timeout)
    print(ask.render_result(result, PY, SELF))
""",
     """    result = ask.wait_answers(store, rec['name'], ask_id, timeout=args.timeout)
    print(ask.render_result(result, PY, SELF, store, rec['name']))
"""),
    ("""    else:
        print(ask.render_result(result, PY, SELF))
""",
     """    else:
        print(ask.render_result(result, PY, SELF, store, name))
"""),
]

ASK = [
    ("from link import wake\n", "from link import blobs, wake\n"),
    ("""def render_result(result: dict, py: str, cli: str) -> str:
""",
     """def render_result(result: dict, py: str, cli: str, store: Store = None, name: str = None) -> str:
"""),
    ("""        lines += ['', head, answer.get('body', '')]
        if item.get('via_archive'):
""",
     """        lines += ['', head, answer.get('body', '')]
        extra = blobs.render_lines(store, name, answer) if store is not None and name else None
        if extra is not None:
            lines += [extra]
        if item.get('via_archive'):
"""),
    ("""        lines += ['', '还没回：%s。对方空闲时要先被叫醒，会慢一些；也可能它用普通消息回了，可以看看 link inbox。'
                  % '、'.join(missing)]
""",
     """        lines += ['', '还没回：%s。对方空闲时要先被叫醒，会慢一些；也可能它用普通消息回了，可以看看 link inbox。'
                  % '、'.join(missing)]
        if result.get('held'):
            lines.append('这条提问带着附件，还在往对方那台电脑传送；送到了才会投给对方。')
"""),
    ("""    return {'ask': ask_id, 'body': rec['body'], 'waited': waited, 'complete': not rest,
            'pending_in_queue': _queued(store, rest), 'items': items}
""",
     """    return {'ask': ask_id, 'body': rec['body'], 'waited': waited, 'complete': not rest,
            'pending_in_queue': _queued(store, rest), 'held': _held(store, rest), 'items': items}
"""),
    ("""    return {'ask': ask_id, 'body': rec['body'], 'waited': waited, 'complete': not rest,
            'pending_in_queue': _queued(store, rest), 'items': fresh, 'missing': [i['cap'] for i in rest]}
""",
     """    return {'ask': ask_id, 'body': rec['body'], 'waited': waited, 'complete': not rest,
            'pending_in_queue': _queued(store, rest), 'held': _held(store, rest), 'items': fresh,
            'missing': [i['cap'] for i in rest]}
"""),
    ("""def _queued(store: Store, rest: list[dict]) -> list[str]:
""",
     """def _held(store: Store, rest: list[dict]) -> list[str]:
    \"\"\"还没交还的项里，提问消息还在中心暂存等文件的编号（render_result 拿它提一句「附件还在传送」）。
    提问方在对面上时读不到中心的 holding/，这里恒为空——它那边看不到，也不乱说。\"\"\"
    from link import transfer   # 函数内 import：ask 在钩子热路径上
    return [i['id'] for i in rest if transfer.is_held(store, i['id'])]


def _queued(store: Store, rest: list[dict]) -> list[str]:
"""),
    ("""                     % (py, cli, items[0]['name'], items[1]['name']))
    lines.append('调用时把 Bash 的 timeout 设为 360000 毫秒：对方空闲时要先被叫醒，通常要等一两分钟。'
""",
     """                     % (py, cli, items[0]['name'], items[1]['name']))
    lines.append('要带文件（截图、二维码、安装包都行）：命令里加 --file <路径>，可重复，单个最大 1 GB。')
    lines.append('调用时把 Bash 的 timeout 设为 360000 毫秒：对方空闲时要先被叫醒，通常要等一两分钟。'
"""),
]

ROUTER = [
    ("""        '发消息（盲发，不带收件人，由中心按接线分发）：',
        '%s \"%s\" send --body \"<内容>\"' % (py, cli),
""",
     """        '发消息（盲发，不带收件人，由中心按接线分发）：',
        '%s \"%s\" send --body \"<内容>\"' % (py, cli),
        '带文件发（截图、二维码、安装包都行；--file 可重复，单个最大 1 GB）：',
        '%s \"%s\" send --body \"<内容>\" --file <路径>' % (py, cli),
"""),
]

if __name__ == '__main__':
    replace(ROOT / 'link/cli.py', CLI)
    replace(ROOT / 'link/ask.py', ASK)
    replace(ROOT / 'link/router.py', ROUTER)
```

- [ ] **Step 4: 欢迎信金样加两行**——`tests/test_router.py` 的 `test_welcome_body_without_record_matches_constants`，`expected` 里 `send --body "<内容>"` 那行之后插入：

```python
# tests/test_router.py　原文＋改成（金样两行）
            '带文件发（截图、二维码、安装包都行；--file 可重复，单个最大 1 GB）：',
            '%s "%s" send --body "<内容>" --file <路径>' % (router.PY, router.CLI),
```

- [ ] **Step 5: 跑测试确认全绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli tests.test_ask tests.test_router`
Expected: `Ran 234 tests … OK`

- [ ] **Step 6: 提交**

```bash
git add link/cli.py link/ask.py link/router.py tests/test_cli.py tests/test_ask.py tests/test_router.py
git commit -m "feat(inbox): 收信侧的附件段与本机路径、结果里的「附件还在传送」、欢迎信与清单教 --file"
```

### Task 9: 界面——快照里的取件单、进度与失败；附件行与芯片

**Files:**
- Modify: `link/ui.py`（顶层 import 加 `blobs`、`transfer`；`_messages` 整函数换成认暂存的版本；新增 `_files_of`／`_transit_of`）、`link/static/workflow.js`（`humanSize`、`filePreview`、`buildMessage` 附件行与芯片）、`link/static/ui.css`（`.msg-file`）
- Test: `tests/test_ui.py`（追加 `TestMessagesFiles`）、`tests/test_ui_page.py`（追加 `TestWorkflowFiles`）

**Interfaces:**
- Produces: 每条消息多 `files`（钉成 `{name, size, type}`，坏形状给 `[]`）、`transit`（`null` 或 `{done, total}`）、`failed`（`null` 或一句原因）；暂存消息进它该在的群（在等的目标 ∪ 失败的目标 ∪ 已持有的成员，按群成员过滤）

- [ ] **Step 1: 写失败测试**——两个文件各追加：

```python
# tests/test_ui.py　追加（文件末尾，空两行接上；文件头补 import hashlib、from link import 里补 blobs）
def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


class TestMessagesFiles(_SnapshotTest):
    """快照里的取件单、进度与失败原因（设计 §5.11）：坏类型钉成安全形状，一条坏消息不拖垮整份快照。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def entry(self, sha, **override):
        item = {'sha': sha, 'name': 'qr.png', 'size': 24, 'type': 'image/png'}
        item.update(override)
        return item

    def snap_msgs(self, ts=1000.0):
        snap = ui.snapshot(self.store, ts=ts)
        [group] = snap['groups']
        return {m['id']: m for m in group['messages']}

    def test_delivered_message_carries_the_manifest(self):
        sha = _sha_of(self.PNG)
        self.store.deliver('C', msg('m1', 'A', '二维码在附件里', 100.0,
                                    files=[self.entry(sha)]))
        got = self.snap_msgs()['m1']
        self.assertEqual(got['files'], [{'name': 'qr.png', 'size': 24, 'type': 'image/png'}])
        self.assertIsNone(got['transit'])
        self.assertIsNone(got['failed'])

    def test_bad_manifests_are_pinned_to_safe_shapes(self):
        sha = _sha_of(self.PNG)
        self.store.deliver('C', msg('m1', 'A', 'x', 100.0, files=[self.entry(sha, size='24')]))
        self.store.deliver('C', msg('m2', 'A', 'x', 101.0, files='junk'))
        self.store.deliver('C', msg('m3', 'A', 'x', 102.0))
        got = self.snap_msgs()
        self.assertEqual(got['m1']['files'], [{'name': 'qr.png', 'size': 0, 'type': 'image/png'}])
        self.assertEqual(got['m2']['files'], [])
        self.assertEqual(got['m3']['files'], [])

    def test_held_message_shows_the_waiting_target_and_progress(self):
        self.store.register('R', 'sid-R', 'OFFICE-PC', '在对面')          # 等文件的目标得是群成员
        self.store.add_edge('A', 'R')
        sha = _sha_of(self.PNG)
        held = {'msg': msg('m1', 'A', '给对面的', 100.0, files=[self.entry(sha)]),
                'ts': 100.0, 'from_machine': 'local', 'targets': {},
                'failed': {}, 'failed_ts': 100.0}
        self.store.deliver('C', dict(held['msg'], id='copy'))   # 让 A、C 成群（暂存的目标在对面）
        held['targets']['R'] = {'machine': 'OFFICE-PC', 'got': []}
        write_json(self.store.root / 'holding' / 'msgs' / 'm1.json', held)
        write_json(self.store.root / 'holding' / 'progress.json',
                   {'OFFICE-PC/' + sha: {'size': 24, 'done': 10, 'dir': 'push', 'since': 100.0}})
        got = self.snap_msgs()['m1']
        self.assertEqual(got['to'], ['R'])
        self.assertEqual(got['transit'], {'done': 10, 'total': 24})
        self.assertIsNone(got['failed'])

    def test_failed_message_shows_the_reason_and_no_progress(self):
        self.store.register('R', 'sid-R', 'OFFICE-PC', '在对面')          # 失败也要让人看见：R 得在群里
        self.store.add_edge('A', 'R')
        held = {'msg': msg('m1', 'A', '给对面的', 100.0, files=[self.entry(_sha_of(self.PNG))]),
                'ts': 100.0, 'from_machine': 'local', 'targets': {}, 'failed': {},
                'failed_ts': 100.0}
        held['targets'] = {}
        held['failed'] = {'R': '附件没送到 R：那台电脑的磁盘空间不够'}
        write_json(self.store.root / 'holding' / 'msgs' / 'm1.json', held)
        self.store.deliver('C', msg('copy', 'A', '给本机的', 101.0))
        got = self.snap_msgs()['m1']
        self.assertEqual(got['failed'], '附件没送到 R：那台电脑的磁盘空间不够')
        self.assertIsNone(got['transit'])
        self.assertEqual(got['to'], ['R'])

    def test_local_targets_that_already_have_the_file_do_not_count(self):
        sha = self.put_blob()
        held = {'msg': msg('m1', 'A', '给本机的', 100.0, files=[self.entry(sha)]),
                'ts': 100.0, 'from_machine': 'local', 'targets': {'C': {'machine': 'local', 'got': []}},
                'failed': {}}
        write_json(self.store.root / 'holding' / 'msgs' / 'm1.json', held)
        got = self.snap_msgs()['m1']
        self.assertIsNone(got['transit'])       # 本机文件库里就有：不欠传送

    def put_blob(self):
        from link import blobs
        folder = blobs.dir_of(self.store)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _sha_of(self.PNG)).write_bytes(self.PNG)
        return _sha_of(self.PNG)
```

```python
# tests/test_ui_page.py　追加（文件末尾，空两行接上；文件头补 import hashlib、from link import 里补 blobs；
# _sha_of 与本类一起追加）
def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


class TestWorkflowFiles(UiChromeCase):
    """工作流页的附件行、进度与失败芯片、左栏预览（设计 §5.11）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '发送方')
        self.store.register('C', 'sid-C', 'local', '接收方')
        self.store.add_edge('A', 'C')

    def open_workflow(self):
        self.open_ui()
        self.click('#tab-workflow')
        self.wait("document.querySelectorAll('#flows .row').length === 1")
        self.js("document.querySelector('#flows .row').click()")
        self.wait("!document.getElementById('pane-workflow').hidden")

    def hold(self, mid, targets, failed=None):
        entry = {'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}
        rec = {'msg': msg(mid, 'A', '给对面的', 100.0, files=[entry]),
               'ts': 100.0, 'from_machine': 'local', 'targets': targets,
               'failed': failed or {}, 'failed_ts': 100.0}
        write_json(self.store.root / 'holding' / 'msgs' / (mid + '.json'), rec)
        return rec

    def test_attachment_rows_and_the_pending_chip(self):
        self.store.deliver('C', msg('m1', 'A', '二维码在附件里', 100.0,
                                    files=[{'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24,
                                            'type': 'image/png'}]))
        self.open_workflow()
        rows = self.texts('#flow-messages .msg-file')
        self.assertEqual(rows, ['📎 qr.png · 24 B · A → C'])
        self.assertIn('待收', self.texts('#flow-messages .msg .chip'))

    def test_transit_chip_shows_progress_then_the_failed_chip_shows_the_reason(self):
        self.hold('m1', {'C': {'machine': 'local', 'got': []}})
        write_json(self.store.root / 'holding' / 'progress.json',
                   {'local/' + _sha_of(self.PNG): {'size': 24, 'done': 10, 'dir': 'push', 'since': 100.0}})
        self.open_workflow()
        self.assertIn('传输中 10 B / 24 B', self.texts('#flow-messages .msg .chip'))
        # 进度退到 0：芯片跟着变（页面每 2 秒重画一次）
        write_json(self.store.root / 'holding' / 'progress.json',
                   {'local/' + _sha_of(self.PNG): {'size': 24, 'done': 0, 'dir': 'push', 'since': 100.0}})
        self.wait("document.querySelector('#flow-messages .msg .chip').textContent.includes('传输中 0 B / 24 B')")
        # 传失败：红色芯片加原因
        rec = json.loads((self.store.root / 'holding' / 'msgs' / 'm1.json').read_text(encoding='utf-8'))
        rec['targets'] = {}
        rec['failed'] = {'C': '附件没送到 C：那台电脑的磁盘空间不够'}
        rec['failed_ts'] = 100.0
        (self.store.root / 'holding' / 'msgs' / 'm1.json').write_text(
            json.dumps(rec, ensure_ascii=False), encoding='utf-8')
        self.wait("document.querySelector('#flow-messages .msg .chip').textContent.includes('传送失败')")
        self.assertIn('附件没送到 C：那台电脑的磁盘空间不够', self.texts('#flow-messages .msg-file'))

    def test_bodyless_file_message_previews_its_name_in_the_left_list(self):
        self.store.deliver('C', msg('m1', 'A', '', 100.0,
                                    files=[{'sha': _sha_of(self.PNG), 'name': 'setup.exe', 'size': 204800000,
                                            'type': 'application/octet-stream'}]))
        self.open_ui()
        self.click('#tab-workflow')
        self.wait("document.querySelectorAll('#flows .row').length === 1")
        self.assertIn('📎 setup.exe', self.texts('#flows .row')[0])
```

- [ ] **Step 2: 跑测试确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_ui.TestMessagesFiles tests.test_ui_page.TestWorkflowFiles`
Expected: FAIL／ERROR（快照里没有 `files` 键；页面上没有 `.msg-file`）

- [ ] **Step 3: 实现**——锚点替换脚本（ui.py 的 `_messages` 整函数替换）：

```python
# patch_t9.py　新建（一次性脚本，跑完即删）
"""T9 的参考改动：界面的附件行（ui.py 的 _messages、workflow.js、ui.css）。"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent

OLD_MESSAGES_START = "def _messages(store, members) -> tuple[list[dict], bool]:\n"
OLD_MESSAGES_END = "    return msgs[-MAX_MESSAGES:], len(msgs) > MAX_MESSAGES\n"

NEW = '''def _files_of(rec) -> list:
    """取件单钉成页面上安全的形状：[{name, size, type}]（名字与类型是字符串、大小是非负整数）；
    不成形、不是列表给 []——一条手改坏的消息不能让整份快照失败。"""
    files = rec.get('files')
    if not isinstance(files, list):
        return []
    out = []
    for f in files:
        if not isinstance(f, dict):
            continue
        size = f.get('size')
        out.append({'name': _text(f.get('name'), ''),
                    'size': int(size) if _finite_number(size) and size >= 0 else 0,
                    'type': _text(f.get('type'), 'application/octet-stream')})
    return out


def _transit_of(store, rec, progress):
    """一条暂存记录的传输进度：还在等的目标各自欠的文件大小之和（同一台机器欠同一份文件只算一次）
    与其中在途已传的字节。没有在等的目标（都投了、或全失败）给 None。"""
    targets = rec.get('targets')
    if not isinstance(targets, dict) or not targets:
        return None
    msg = rec.get('msg') or {}
    sizes = {f['sha']: f['size'] for f in _files_of(msg) if isinstance(f.get('sha'), str)}
    pairs = {}
    for info in targets.values():
        if not isinstance(info, dict):
            continue
        machine = info.get('machine')
        got = info.get('got') or []
        for sha, size in sizes.items():
            if sha in got or (machine == dept.LOCAL and blobs.has(store, sha)):
                continue
            pairs.setdefault((machine, sha), size)
    if not pairs:
        return None
    done = 0
    for (machine, sha) in pairs:
        item = progress.get('%s/%s' % (machine, sha))
        if isinstance(item, dict):
            value = item.get('done')
            if _finite_number(value) and value > 0:
                done += int(value)
    return {'done': done, 'total': sum(size for size in pairs.values() if isinstance(size, int))}


def _messages(store, members) -> tuple[list[dict], bool]:
    """一个群的聊天记录 (消息, truncated)：逐个成员读它的收件箱与归档里的 *.json，按 id 去重；
    中心的暂存记录（holding/msgs，等文件的消息）也进来——它的 to 是「已经持有它的成员 ∪ 还在等它的目标」。

    一条消息发给几个人，每人那里一份：to 是持有它的成员，unread 是它还在收件箱里的成员（都排序）。
    读不出、不是字典、id 不是字符串的跳过。from、body、kind 一定是字符串（_text：缺失或为 None 时
    前两个为 ''、kind 为 'msg'，别的类型转成字符串）；ts 不是时间戳（NaN、Infinity、别的类型，或大到浏览器
    会读成 Infinity 的数，见 _time_or_none）按 0.0——字段类型固定，整份快照也才能按合法 JSON 发出去。
    每条消息另有三样（带附件那期）：files 是取件单 [{name, size, type}]（没有是 []）、transit 是
    {"done", "total"}（不在传是 None）、failed 是一句失败原因（没有是 None）。
    按 (ts, id) 升序，只留最后 MAX_MESSAGES 条；原总数超过 MAX_MESSAGES 时 truncated 为 True。"""
    found = {}  # id → (记录, 持有它的成员, 它还在收件箱里的成员)
    for member in members:
        folders = ((store.inbox_dir(member), True), (store.archive_dir(member), False))
        for folder, in_inbox in folders:
            for f in folder.glob('*.json'):
                try:
                    rec = json.loads(read_text_retry(f))
                except (OSError, ValueError):
                    continue  # 刚好被收走、被占用读不出，或内容不是 JSON：当它不存在
                mid = rec.get('id') if isinstance(rec, dict) else None
                if not isinstance(mid, str):
                    continue
                _rec, to, unread = found.setdefault(mid, (rec, set(), set()))
                to.add(member)
                if in_inbox:
                    unread.add(member)
    # 暂存中（等文件）的消息：把「还在等它的目标」并进 to，进度与失败原因单独记
    progress = transfer.progress(store)
    transit, failed = {}, {}
    holding = store.root / 'holding' / 'msgs'
    for f in sorted(holding.glob('*.json')) if holding.is_dir() else []:
        try:
            rec = json.loads(read_text_retry(f))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get('msg'), dict):
            continue
        msg = rec['msg']
        mid = msg.get('id')
        if not isinstance(mid, str):
            continue
        waiting = {t for t in rec.get('targets', {}) if t in members}
        _rec, to, _unread = found.setdefault(mid, (msg, set(), set()))
        to |= waiting
        transit[mid] = _transit_of(store, rec, progress)
        failed[mid] = transfer.failed_text(rec) or None
    msgs = []
    for mid, (rec, to, unread) in found.items():
        ts = _time_or_none(rec.get('ts'))
        msgs.append({'id': mid, 'ts': 0.0 if ts is None else ts,
                     'from': _text(rec.get('from'), ''), 'kind': _text(rec.get('kind'), 'msg') or 'msg',
                     'body': _text(rec.get('body'), ''), 'to': sorted(to), 'unread': sorted(unread),
                     'files': _files_of(rec), 'transit': transit.get(mid), 'failed': failed.get(mid)})
    msgs.sort(key=lambda m: (m['ts'], m['id']))
    return msgs[-MAX_MESSAGES:], len(msgs) > MAX_MESSAGES
'''

UI = [
    ("from link import dept, machines, ops, remote, router, wake\n",
     "from link import blobs, dept, machines, ops, remote, router, transfer, wake\n"),
]

JS = [
    ("""// 一条消息：发送者、时间（MM-DD HH:MM）、正文；还在收件箱里的标“待收”。
// link 发来的（退回、拒绝、没人能答的代答）是灰色的系统消息：一行“系统消息（发给 C）：正文”，时间跟在后面。
// from、body 先 String(...)：一条类型不对的消息不能让工作流这一页失效
function buildMessage(m) {
  const from = String(m.from);
  const body = String(m.body);
  const system = from === 'link';
  const row = el('div', system ? 'msg system' : 'msg');
  const unread = m.unread.length > 0 ? chip('pending', '待收') : null;
  if (system) {
    const to = m.to.length ? '（发给 ' + m.to.join('、') + '）' : '';
    row.append(el('span', 'msg-from', '系统消息' + to + '：'), el('span', 'msg-body', body),
               el('span', 'msg-time', '（' + clock(m.ts) + '）'));
    if (unread) row.append(unread);
  } else {
    const head = el('div', 'msg-head');
    head.append(el('span', 'msg-from', from), el('span', 'msg-time', clock(m.ts)));
    if (unread) head.append(unread);
    row.append(head, el('div', 'msg-body', body));
  }
  return row;
}
""",
     """// 附件大小的人话（与 link/blobs.py 的 human 同一规则）
function humanSize(n) {
  if (n < 1024) return n + ' B';
  if (n < 1048576) return Math.max(1, Math.floor((n + 512) / 1024)) + ' KB';
  if (n < 1073741824) return (Math.round(n / 1048576 * 10) / 10).toFixed(1) + ' MB';
  return (Math.round(n / 1073741824 * 10) / 10).toFixed(1) + ' GB';
}

// 一条消息：发送者、时间（MM-DD HH:MM）、正文；还在收件箱里的标“待收”，带附件还在传的标进度，
// 传失败的标「传送失败」（原因跟在附件行后面）。正文下面每个文件一行：📎 名字 · 大小 · 从谁到谁。
// link 发来的（退回、拒绝、没人能答的代答）是灰色的系统消息：一行“系统消息（发给 C）：正文”，时间跟在后面。
// from、body 先 String(...)：一条类型不对的消息不能让工作流这一页失效
function buildMessage(m) {
  const from = String(m.from);
  const body = String(m.body);
  const system = from === 'link';
  const row = el('div', system ? 'msg system' : 'msg');
  const unread = m.transit ? chip('pending', '传输中 ' + humanSize(m.transit.done) + ' / ' + humanSize(m.transit.total))
              : (m.failed ? chip('stuck', '传送失败')
              : (m.unread.length > 0 ? chip('pending', '待收') : null));
  if (system) {
    const to = m.to.length ? '（发给 ' + m.to.join('、') + '）' : '';
    row.append(el('span', 'msg-from', '系统消息' + to + '：'), el('span', 'msg-body', body),
               el('span', 'msg-time', '（' + clock(m.ts) + '）'));
    if (unread) row.append(unread);
  } else {
    const head = el('div', 'msg-head');
    head.append(el('span', 'msg-from', from), el('span', 'msg-time', clock(m.ts)));
    if (unread) head.append(unread);
    row.append(head, el('div', 'msg-body', body));
    for (const f of m.files || []) {
      const to = m.to.length ? ' · ' + from + ' → ' + m.to.join('、') : '';
      row.append(el('div', 'msg-file', '📎 ' + f.name + ' · ' + humanSize(f.size) + to));
    }
    if (m.failed) row.append(el('div', 'msg-file', m.failed));
  }
  return row;
}
"""),
    ("""    const shown = visibleMessages(entry.messages);
    const last = shown[shown.length - 1];
    const preview = last ? previewOf(last.body) : (entry.lone ? '未接线' : '还没有消息');
""",
     """    const shown = visibleMessages(entry.messages);
    const last = shown[shown.length - 1];
    // 正文为空的带附件消息：左栏预览显示第一个文件名
    const preview = last ? (last.body ? previewOf(last.body) : filePreview(last))
                   : (entry.lone ? '未接线' : '还没有消息');
"""),
    ("""// 最后一条消息是几天前：不到一天算今天
""",
     """// 正文为空的带附件消息：左栏的预览是第一个文件名
function filePreview(m) {
  const files = m.files || [];
  return files.length ? '📎 ' + files[0].name + (files.length > 1 ? ' …' : '') : '';
}

// 最后一条消息是几天前：不到一天算今天
"""),
]

CSS = [
    (""".msg.system { color: #999; }
""",
     """.msg.system { color: #999; }
.msg-file { font-size: 12px; color: var(--muted); overflow-wrap: anywhere; }
"""),
]

def replace(path, pairs):
    text = path.read_text(encoding='utf-8')
    for old, new in pairs:
        assert text.count(old) == 1, (path.name, text.count(old), old[:70])
        text = text.replace(old, new)
    path.write_text(text, encoding='utf-8', newline='')
    print('patched', path.name, len(pairs))


if __name__ == '__main__':
    ui = ROOT / 'link/ui.py'
    text = ui.read_text(encoding='utf-8')
    if 'def _files_of' not in text:          # ui.py 已在上一次运行里改好就跳过（脚本可重跑）
        for old, new in UI:
            assert text.count(old) == 1, ('ui import', text.count(old))
            text = text.replace(old, new)
        a = text.index(OLD_MESSAGES_START)
        b = text.index(OLD_MESSAGES_END) + len(OLD_MESSAGES_END)
        assert text.count(OLD_MESSAGES_START) == 1 and text.count(OLD_MESSAGES_END) == 1
        text = text[:a] + NEW + text[b:]
        ui.write_text(text, encoding='utf-8', newline='')
        print('patched link/ui.py')
    else:
        print('link/ui.py already patched')
    for path, pairs in (('link/static/workflow.js', JS), ('link/static/ui.css', CSS)):
        t = (ROOT / path).read_text(encoding='utf-8')
        if 'function humanSize' in t or '.msg-file' in t:
            print(path, 'already patched')
            continue
        replace(ROOT / path, pairs)
```

- [ ] **Step 4: 跑测试确认全绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_ui tests.test_ui_page`
Expected: 全绿（`tests.test_ui` 约 253 条、`tests.test_ui_page` 约 41 条；页面测试要无头 Chrome）

- [ ] **Step 5: 提交**

```bash
git add link/ui.py link/static/workflow.js link/static/ui.css tests/test_ui.py tests/test_ui_page.py
git commit -m "feat(ui): 附件行、进度与失败芯片、左栏文件预览——快照多 files/transit/failed"
```

### Task 10: 收尾——status 一行、两条端到端流、全量回归

**Files:**
- Modify: `link/cli.py`（`_cmd_status` 加文件库一行）、`tests/test_e2e.py`（追加 `TestFileTransferFlow`）
- Test: 全量

- [ ] **Step 1: status 一行**——锚点：

```python
# link/cli.py　原文＋改成（_cmd_status 里「队列：」那行之后）
    print('队列：msgs=%d regs=%d topo=%d' % (
        len(store.pending('msgs')), len(store.pending('regs')),
        len(store.pending('topo'))))
```
改成
```python
    print('队列：msgs=%d regs=%d topo=%d' % (
        len(store.pending('msgs')), len(store.pending('regs')),
        len(store.pending('topo'))))
    from link import transfer   # 函数内 import（模块头纪律：不加重顶层依赖）
    print('文件库：已用 %s / 上限 %s；等文件的消息：%d 条' % (
        blobs.human(blobs.usage(store)), blobs.human(blobs.BLOB_CAP),
        len(transfer.held_ids(store))))
```

- [ ] **Step 2: 端到端流**——`tests/test_e2e.py` 追加（文件末尾，空两行接上；文件头补 `contextlib/hashlib/io/os`、
`from link import … blobs, transfer`、`from link.store import Store`、`from tests.test_transfer import _FakeChannel`、
`_sha_of` 助手；注意 `hook_of` 的第二个参数是数据根的 **Path**）：

```python
# tests/test_e2e.py　追加

class TestFileTransferFlow(_CliTestBase):
    """带附件消息的两条端到端流（设计 §5.4–§5.6、§5.9）：对面的 agent 发图给本机的 agent、
    本机的 agent 发大文件给对面。同步的那一步（对面队列 ⇄ 中心、中心收件箱 ⇄ 对面）照对账同步
    的归属表手工搬（夹具里没有 ssh）；传送用假通道（两个数据根之间拷文件）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)
    BIG = bytes(range(256)) * 4096          # 1 MiB

    def setUp(self):
        super().setUp()
        self.remote = Store(self.tmp / 'OFFICE-PC')
        write_json(self.remote.root / 'machine.json', {'machine': 'OFFICE-PC', 'installed_at': 1.0})
        self.store.register('main', 'sid-main', 'local', '')
        self.store.register('main2', 'sid-main2', 'OFFICE-PC', '')
        self.store.add_edge('main', 'main2')
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True,
                                python='py.exe', cli='cli.py')
        # 对面那份注册表的镜像：对账同步会把本中心写的主记录推过去，这里照搬
        mirror = self.remote.root / 'agents'
        mirror.mkdir(parents=True, exist_ok=True)
        record = json.loads((self.store.root / 'agents' / 'main2.json').read_text(encoding='utf-8'))
        write_json(mirror / 'main2.json', record)
        self.now = [now()]
        patcher = mock.patch.object(transfer, 'now', side_effect=lambda: self.now[0])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.channel = _FakeChannel({'local': self.store, 'OFFICE-PC': self.remote})
        self.sched = transfer.Scheduler(self.store, channel=self.channel)

    def pump(self, rounds=8):
        for _ in range(rounds):
            if not self.sched.step():
                return
            self.sched.wait_idle()
        raise AssertionError('推了 %d 轮还有活' % rounds)

    def sync_like(self, src, dst, prefix):
        """照对账同步的归属表搬一类文件（对面正本 → 中心，或中心正本 → 对面）。"""
        for f in sorted((src.root / prefix).glob('*.json')):
            target = dst.root / prefix / f.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f.read_text(encoding='utf-8'), encoding='utf-8')

    def run_remote(self, argv):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.remote.root)
        env['ZCODE_SESSION_ID'] = 'sid-main2'
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def hook_of(self, sid, data_root):
        # data_root 传的是数据根目录（Path），不是 Store 对象
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(Path(data_root))
        env['ZCODE_SESSION_ID'] = sid
        with mock.patch.dict(os.environ, env, clear=True):
            return cli.hook('UserPromptSubmit', {'session_id': sid, 'prompt': '你好'})

    def test_remote_agent_sends_a_screenshot_to_the_center_agent(self):
        # 对面的 main2：截图二维码发给本机的 main
        src = self.remote.root / 'qr.png'
        src.write_bytes(self.PNG)
        rc, out, err = self.run_remote(['send', '--body', '内网要登企业微信，帮我扫一下', '--file', str(src)])
        self.assertEqual(rc, 0, err)
        self.sync_like(self.remote, self.store, 'queue/msgs')           # 对账：对面的队列到中心
        run_once(self.store)                                            # router：main 收；文件还没到 → 暂存
        self.assertEqual(self.store.pending('msgs'), [])
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual((rec['from_machine'], list(rec['targets'])), ('OFFICE-PC', ['main']))
        self.assertEqual(self.inbox('main'), [])
        self.pump()                                                     # 专线：把图取回中心
        self.assertEqual([(j.direction, j.machine) for j in self.channel.calls], [('pull', 'OFFICE-PC')])
        text = self.hook_of('sid-main', self.store.root)                # main 开口：注入里有路径
        self.assertIn('附件 1 个（已放到本机', text)
        self.assertIn('1. qr.png  24 B  图片 —— %s' % (self.tmp / 'files' / 'main' / rec['msg']['id'] / '1-qr.png'),
                      text)
        self.assertIn('（用 Read 工具读这个路径就能看到画面）', text)
        self.assertTrue((self.tmp / 'files' / 'main' / rec['msg']['id'] / '1-qr.png').is_file())

    def test_center_agent_sends_a_big_file_to_the_remote_agent(self):
        src = self.tmp / 'setup.bin'
        src.write_bytes(self.BIG)
        rc, out, err = self._run(['send', '--body', '安装包发你', '--file', str(src)], sid='sid-main')
        self.assertEqual(rc, 0, err)
        run_once(self.store)                                            # main2 在对面：暂存
        self.pump()                                                     # 专线：送到对面的文件库
        self.assertEqual([(j.direction, j.machine) for j in self.channel.calls], [('push', 'OFFICE-PC')])
        sha = _sha_of(self.BIG)
        self.assertTrue((self.remote.root / 'blobs' / sha).is_file())
        self.sync_like(self.store, self.remote, 'inbox/main2')          # 对账：收件箱到对面
        text = self.hook_of('sid-main2', self.remote.root)
        self.assertIn('附件 1 个（已放到本机', text)
        self.assertIn('1. setup.bin  1.0 MB', text)
        self.assertNotIn('（用 Read 工具', text)                          # 不是图片：不给看图提示

    def inbox(self, name):
        folder = self.store.inbox_dir(name)
        return sorted(p.name for p in folder.glob('*.json')) if folder.is_dir() else []
```

- [ ] **Step 3: 全量回归**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest discover -s tests -t .`
Expected: `Ran 1076 tests in ~265s … OK`（基线 921＋新增 155）

- [ ] **Step 4: spec 对代码**

按《writing-plans 的教训》第 12 条：过一遍 spec 与代码——§5 的签名与本计划 Interfaces 一致；§12 裁定逐条指认得到测试。

- [ ] **Step 5: 提交**

```bash
git add link/cli.py tests/test_e2e.py
git commit -m "feat(status): 文件库用量与等文件的消息数；两条带附件的端到端流"
```

---

## 做完之后（不在本计划的执行范围，交给控制者与用户）

按 spec §11：中心上线（合并 → 用户重跑 `link install` → 重启 router）→ 真机测速（对面 %TEMP% 临时目录，两个方向各 200 MB；取的方向不通则按 §5.7 备选补「标准输出回传」）→ 对面上线（用户在界面里删 harness 再新建，重建 agent 与接线）→ 验收 A1–A7 → 数字回填 spec §11／§8。另外：本功能等 `ask-stuck-notify` 并回 main 之后再合。
## 裁定的实现期备注

- 投递闸的判定顺序以 §5.5 表的行序为准（参考实现第一版把「同一台电脑」排在本机判定之前，被 Task 6 的测试抓回）。
- 暂存记录没有 `need` 键：还缺什么按取件单全集减去（本机看实存、对面看 `got`）。
- 调度里「通道」的属性叫 `_chan`、取通道的方法叫 `_channel`——同名会互相盖掉（参考实现踩过）。
- 机器记录已不在的欠账在 `step()` 里当场放弃（`_run` 里的检查永远轮不到——调度根本不会给没有记录的机器派活）。
- 暂存消息进群与 `to` 的口径见 §5.11（含全失败的消息：人要看得见失败原因）。
