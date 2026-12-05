"""文件原语：从 zbridge 原型（hub.py）移植的已验证实现。

目录锁、PermissionError 重试、原子替换——Windows 文件语义的整套做法，
接口签名见 docs/superpowers/plans/2026-11-28-link-anything-step1.md Task 1。
"""
import contextlib
import json
import os
import re
import time
import uuid
from pathlib import Path

# 用 \A...\Z 而不是 ^...$：$ 还会匹配尾随换行之前的位置，会放过 'sid\n'
KEY_RE = re.compile(r'\A[A-Za-z0-9_-]+\Z')

# Windows 保留设备名：名字叫这些的文件／目录在 Win32 上建不出来（OSError）——agent
# 叫 con 会让 inbox/con/ 建不出目录，serve_remote 当场崩、没有应答。不分大小写、按
# 第一个点之前的词干比（con.json 也算）；console、con-1 这类只共享前缀的不受影响。
# 名单放这里：valid_key 与 sync._seg_ok 共用一张
RESERVED_DEVICE_STEMS = frozenset(
    ('con', 'prn', 'aux', 'nul',
    'com1', 'com2', 'com3', 'com4', 'com5', 'com6', 'com7', 'com8', 'com9',
    'lpt1', 'lpt2', 'lpt3', 'lpt4', 'lpt5', 'lpt6', 'lpt7', 'lpt8', 'lpt9'))


def is_reserved_device(key):
    """是不是 Windows 保留设备名：第一个点之前的词干（不分大小写）在名单里就算。"""
    return isinstance(key, str) and key.split('.', 1)[0].lower() in RESERVED_DEVICE_STEMS


def now():
    return time.time()


def new_id():
    return '%d-%s' % (int(time.time() * 1000), uuid.uuid4().hex[:8])


def valid_key(key):
    # 非字符串按不合法处理，不抛异常：入参可能来自外部 JSON，不保证是字符串
    if not isinstance(key, str):
        return False
    if is_reserved_device(key):
        return False   # Windows 保留设备名（con 一类）：用它当名字建不出收件箱目录
    return bool(key) and len(key) <= 80 and bool(KEY_RE.match(key))


def replace_retry(src, dst, tries=50, delay=0.002):
    """os.replace。Windows 上文件被别的进程占用时会报 PermissionError，重试。"""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(delay)


def read_text_retry(path, tries=50, delay=0.002):
    for i in range(tries):
        try:
            return Path(path).read_text(encoding='utf-8')
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(delay)


@contextlib.contextmanager
def locked(folder):
    """目录级互斥锁。Windows 上单靠改名认领会重复，所以收取必须持锁。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    f = open(folder / '.lock', 'a+b')
    try:
        deadline = time.time() + 2.0
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(0.005)
        yield
    finally:
        f.close()  # 关闭句柄即释放锁


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name('%s.%s.tmp' % (path.name, uuid.uuid4().hex[:8]))
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding='utf-8')
    replace_retry(tmp, path)


def read_json(path, default=None):
    try:
        return json.loads(read_text_retry(path))
    except FileNotFoundError:
        return default
