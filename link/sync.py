"""对账式同步：归属表、路径校验、清单哈希、协议校验、对面侧应答与中心侧对账循环。

中心（本机）与另一台 Windows 电脑（对面）各有一份数据根，靠对账式同步保持一致：
中心 router 给每台对面机器开一个同步线程，一轮跑一条 ssh，送一行 JSON 请求、收
一行 JSON 应答。哪类文件归谁写由归属表定死（见下面几组常数）：CENTER_PREFIXES
里的文件中心是正本、按机器过滤后镜像推给对面；REMOTE_ACTIVE_PREFIXES 里的文件
对面是正本、由对面报给中心；archive/ 是收件人读过归档的凭证，只从对面流回中心。

前半是对面那一侧：serve_remote 先整份校验请求——任何一条路径不合法整轮拒收、
什么都不动——然后按 purge（整删目录）→ del（删文件）→ push（写文件）落盘，报
一次路由器心跳，再组 put 与清单回给中心。后半是中心那一侧：build_request 从
「对面上次报的清单」推出这轮要推什么、删什么、点名取什么，apply_response 把应答
整份校验后落盘、判消费、做镜像删除、修时钟差，Center.cycle 把两头串成一轮。
"""
import hashlib
import json
import math
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from link.dept import LOCAL, dept_id, dept_of_record, dept_split, norm_machine
from link.ported import (
    is_reserved_device,
    now,
    read_json,
    read_text_retry,
    replace_retry,
    write_json,
)
from link import remote
from link.remote import FileServer, SshError, clean_stderr, sync_command

# ---- 归属表（目录前缀都以 / 结尾；单个文件名是特例：projects.json） ----

PROTOCOL_VERSION = 1
# 中心是正本的文件：按机器过滤（center_paths）后镜像推给对面
CENTER_PREFIXES = ('agents/', 'edges/', 'caps/', 'asks/', 'inbox/', 'spool/',
                   'queue/wake/', 'requests/pending/')
# 对面是正本的活跃文件：对面自己写，中心只收（projects.json 是单个文件）
REMOTE_ACTIVE_PREFIXES = ('requests/claimed/', 'queue/msgs/', 'queue/regs/', 'queue/caps/',
                          'doorkeepers/', 'wakestate/', 'hb/', 'projects.json')
# 归档：收件人已读的凭证，只从对面流回中心
ARCHIVE_PREFIXES = ('archive/',)
# 收走即逝的文件：消费掉的一方可以删自己的那份（对账按清单判断两边是否都收过）
CONSUMABLE_PREFIXES = ('inbox/', 'spool/', 'queue/wake/', 'requests/pending/', 'asks/',
                       'requests/claimed/')
# wire 路径的首段白名单（projects.json 是根级单个文件，也放这里）
ALLOWED_TOP = {'agents', 'edges', 'caps', 'asks', 'inbox', 'spool', 'queue', 'requests',
               'doorkeepers', 'wakestate', 'hb', 'archive', 'projects.json'}
# 允许整删的目录根
PURGE_ROOTS = ('archive/', 'outbox/', 'wakestate/')

# 路径每一段的形状：用 \A…\Z 而非 ^…$——$ 还会匹配尾随换行之前的位置
_SEG_RE = re.compile(r'\A[A-Za-z0-9_.-]+\Z')
# 整删前缀的首段（PURGE_ROOTS 去掉尾斜杠）
_PURGE_TOPS = tuple(r[:-1] for r in PURGE_ROOTS)


def _seg_ok(seg) -> bool:
    """一个路径段合不合法：只含 [A-Za-z0-9_.-]（整段锚定，$ 会放过尾随换行），且不是
    . 与 ..——pathlib 构造时会把 . 收敛掉（root/'archive/./' 就是 archive 整根），
    段级一并排除，整删前缀才删不出归属表之外的根。Windows 的保留设备名（con 一类）
    也不放行：名叫 con 的 agent 会让 inbox/con/ 建不出目录（OSError），serve_remote
    当场崩。check_path 与 check_purge 共用。"""
    return (bool(_SEG_RE.match(seg)) and seg not in ('.', '..')
            and not is_reserved_device(seg))


# ---- 路径与整删前缀的校验（wire 上来的路径一律先过这两道） ----

def check_path(path: object) -> bool:
    """数据根下的相对路径是否合法：字符串；不以 / 开头、不含反斜杠；每段只含
    [A-Za-z0-9_.-] 且不是 . 与 .. 段；首段在 ALLOWED_TOP 里；projects.json 只许单独
    一条；其余以 .json 结尾。请求与应答里任何一条路径不过这道，整轮拒收。"""
    if not isinstance(path, str) or not path:
        return False
    if path.startswith('/') or '\\' in path:
        return False
    parts = path.split('/')
    if parts[0] not in ALLOWED_TOP:
        return False
    if parts[0] == 'projects.json':
        return len(parts) == 1  # 根级单个文件，不带子路径
    if len(parts) == 1 or not path.endswith('.json'):
        return False
    return all(_seg_ok(seg) for seg in parts[1:])


def check_purge(prefix: object) -> bool:
    """整删目录的前缀是否合法：字符串、以 / 结尾（archive/a 这种少了末尾斜杠的不行）、
    不含 .. 与反斜杠；每段不得为 . 与 ..（archive/./ 经 pathlib 收敛就是整根 archive/）；
    首段必须是 PURGE_ROOTS 之一；archive/ 与 outbox/ 整根不许删（里面装着所有 agent
    的文件，删根会越出这台机器的范围），wakestate/ 整根可以。"""
    if not isinstance(prefix, str) or not prefix.endswith('/'):
        return False
    if '..' in prefix or '\\' in prefix:
        return False
    parts = prefix[:-1].split('/')
    if parts[0] not in _PURGE_TOPS or not all(_seg_ok(p) for p in parts):
        return False
    return len(parts) > 1 or parts[0] == 'wakestate'


def hash_bytes(data: bytes) -> str:
    """文件正文的哈希（sha1 十六进制）：清单与 ack 都拿它比对两边是否一致。"""
    return hashlib.sha1(data).hexdigest()


def is_consumable(path: str) -> bool:
    """收走即逝的文件（收件箱、spool、唤醒、待办、提问登记、已认领请求）。"""
    return any(path.startswith(p) for p in CONSUMABLE_PREFIXES)


def is_remote_owned(path: str) -> bool:
    """对面是正本的路径：活跃（对面自己写的那几类）或归档。"""
    return (any(path.startswith(p) for p in REMOTE_ACTIVE_PREFIXES)
            or any(path.startswith(p) for p in ARCHIVE_PREFIXES))


# ---- 清单：两边各算一遍、按哈希比对的「我这边有哪些文件」 ----

def machine_agents(store, machine) -> dict[str, dict]:
    """machine 这台机器的 agent 记录（名字 → 记录）：记录 machine 字段规范化后等于
    machine（缺失／空／'local' 都算本机，对面的记录带自己的机器名）。"""
    out = {}
    for rec in store.list_agents():
        name = rec.get('name')
        if isinstance(name, str) and name and norm_machine(rec.get('machine')) == machine:
            out[name] = rec
    return out


def _json_files_under(store, rel) -> list[str]:
    """root 下 rel 目录里实际存在的 .json 文件（含子目录），posix 相对路径、排序；
    目录不在给空表。check_path 不过的（手改出来的怪文件名）跳过：它们进了清单，
    每一轮都会被对面整份拒收，同步就永远卡死。"""
    d = Path(store.root) / rel
    if not d.is_dir():
        return []
    return sorted(p.relative_to(store.root).as_posix() for p in d.rglob('*.json')
                  if p.is_file() and check_path(p.relative_to(store.root).as_posix()))


def _prefix_files(store, prefixes) -> list[str]:
    """一组归属前缀下实际存在的文件：目录前缀递归收 *.json，单个文件名（projects.json）
    在就用它。"""
    out = []
    for prefix in prefixes:
        if prefix.endswith('/'):
            out += _json_files_under(store, prefix)
        elif (Path(store.root) / prefix).is_file():
            out.append(prefix)
    return out


def _existing(store, rel):
    """root 下 rel 这个文件在就返回 rel，不在给 None（调用方统一滤掉）。"""
    return rel if (Path(store.root) / rel).is_file() else None


def _read_json_rel(store, rel):
    """宽容读 root 下 rel 的 JSON：读不出（没有、坏 JSON、解不成 UTF-8、被占着）给
    None——认不出归属的文件不进清单，也不让一个坏文件拖垮整份清单。"""
    try:
        return json.loads(read_text_retry(Path(store.root) / rel))
    except (OSError, ValueError):
        return None


def center_paths(store, machine) -> list[str]:
    """中心归属里 machine 这台机器该有的路径（实际存在的才算）：agents/、inbox/、
    queue/wake/ 只有自己的 agent；spool/ 只有自己的 agent 的会话目录；requests/pending/
    只推拆出机器是这台的请求（machine 是 None 的建部门请求没处推，不推）；asks/ 只推
    提问方（记录的 from）是自己 agent 的登记；edges/ 与 caps/ 整目录都要。收集时跳过
    check_path 不过的文件——整轮拒收是防对面发来的坏输入，不能让自己数据根里一个
    手改的怪文件名把每一轮对账都卡死。"""
    agents = machine_agents(store, machine)
    names = set(agents)
    paths = []
    for name in sorted(names):
        paths.append(_existing(store, 'agents/%s.json' % name))
        paths += _json_files_under(store, 'inbox/' + name)
        paths.append(_existing(store, 'queue/wake/%s.json' % name))
    sessions = {rec.get('session_id') for rec in agents.values()
                if isinstance(rec.get('session_id'), str) and rec.get('session_id')}
    for sid in sorted(sessions):
        paths += _json_files_under(store, 'spool/' + sid)
    paths += _json_files_under(store, 'edges')
    paths += _json_files_under(store, 'caps')
    for path in _json_files_under(store, 'asks'):
        rec = _read_json_rel(store, path)
        if isinstance(rec, dict) and rec.get('from') in names:
            paths.append(path)
    for path in _json_files_under(store, 'requests/pending'):
        rec = _read_json_rel(store, path)
        if not isinstance(rec, dict) or rec.get('machine') is None:
            continue  # machine 是 None（新机器的建部门请求，还没探到机器名）：不推
        if dept_split(dept_of_record(rec))[0] == machine:
            paths.append(path)
    return sorted(p for p in paths if p and check_path(p))


def center_hashes(store, machine) -> dict[str, str]:
    """中心归属里这台机器该有的文件的哈希清单。"""
    return listing_hashes(store, center_paths(store, machine))


def remote_paths(store) -> list[str]:
    """本数据根（对面那一侧）此刻持有的全部可同步文件：中心归属里属于自己机器的
    （machine_token 缺了按 'local'）＋ 对面正本的活跃文件（projects.json 是单个文件）
    ＋ archive/ 下的归档。check_path 不过的（手改的怪文件名）不进清单——它们上了
    wire，每一轮都会被对面整份拒收，同步就永远卡死。"""
    paths = center_paths(store, store.machine_token() or LOCAL)
    paths += _prefix_files(store, REMOTE_ACTIVE_PREFIXES)
    paths += _prefix_files(store, ARCHIVE_PREFIXES)
    return sorted(p for p in set(paths) if check_path(p))


def listing_hashes(store, paths) -> dict[str, str]:
    """paths 里每个读得出 UTF-8 正文的文件给一条哈希；读不到或解不出的当作不存在，
    不进清单、不抛。"""
    out = {}
    for path in paths:
        body = _read_body(store.root, path)
        if body is not None:
            out[path] = hash_bytes(body.encode('utf-8'))
    return out


# ---- 协议校验与对面侧应答 ----

def validate_request(request: object) -> str | None:
    """整份请求的协议校验：有一处不过就给中文原因，全过给 None。路径类字段（push 条目、
    del、purge、need、ack 与 listing 的键）逐条过 check_path／check_purge——调用方凭
    「原因非 None」整轮拒收、什么都不落盘。"""
    if not isinstance(request, dict):
        return '请求不是 JSON 对象'
    v = request.get('v')
    if isinstance(v, bool) or v != PROTOCOL_VERSION:
        return '不认得的协议版本'
    machine = request.get('machine')
    if not isinstance(machine, str) or not machine:
        return 'machine 不是非空字符串'
    for key in ('push', 'del', 'purge', 'need'):
        if not isinstance(request.get(key), list):
            return '%s 不是列表' % key
    for item in request['push']:
        if (not isinstance(item, dict) or not check_path(item.get('path'))
                or not isinstance(item.get('body'), str)):
            return 'push 里有不合法的条目'
    for path in request['del']:
        if not check_path(path):
            return 'del 里有不合法的路径'
    for prefix in request['purge']:
        if not check_purge(prefix):
            return 'purge 里有不合法的目录前缀'
    for path in request['need']:
        if not check_path(path):
            return 'need 里有不合法的路径'
    for key in ('ack', 'listing'):
        mapping = request.get(key)
        if mapping is None:
            continue  # 这两样可以不带（当空表用）
        if not isinstance(mapping, dict):
            return '%s 不是对象' % key
        for path, digest in mapping.items():
            if not check_path(path) or not isinstance(digest, str):
                return '%s 的键不是合法路径或值不是字符串' % key
    return None


def _archive_twin(path):
    """收件箱路径的归档孪生：inbox/<agent>/<文件>.json → archive/<agent>/<文件>.json，
    与 poll_inbox 的收取去向一致。"""
    return 'archive/' + path[len('inbox/'):]


# 重推查重的孪生去向（收件箱归档查重推广到其余三处）：对面的可消费文件被消费之后
# 去的地方。一轮里推过去、对面已应用、应答丢了（网络闪断，命令却已完成）→ 下一轮
# 按旧清单原样重推 → 值守正挂等的话重复叫醒几乎必然、建 agent 请求被二次认领会多建
# 一个 ZCode 会话、spool 重投让拒绝消息显示两遍。孪生在**且正文哈希一致**才跳过——
# 正文不同（新的唤醒带新的 ts、改过的请求）是新的内容，照写
_CONSUMED_TWINS = (('inbox/', 'archive/'), ('queue/wake/', 'archive/wake/'),
                   ('spool/', 'archive/spool/'), ('requests/pending/', 'requests/claimed/'))


def _consumed_twin(path):
    """path 消费之后的孪生路径；不是有孪生的可消费文件给 None。"""
    for src, dst in _CONSUMED_TWINS:
        if path.startswith(src):
            return dst + path[len(src):]
    return None


def _twin_holds_body(root, path, body) -> bool:
    """重推的这份是不是对面已经消费过的同一份：孪生在、且它的正文哈希与推来的一致
    才算——孪生存的是改名认领时的原文，重放的同一份哈希必然一致。"""
    twin = _consumed_twin(path)
    if twin is None:
        return False
    twin_body = _read_body(root, twin)
    return (twin_body is not None
            and hash_bytes(twin_body.encode('utf-8')) == hash_bytes(body.encode('utf-8')))


def _write_body(root, path, body):
    """把字符串正文原子写进 root 下的 path（临时文件＋os.replace，父目录按需建）。
    数据根下的正文都是 UTF-8 文本，与 write_json（dict）分开写。"""
    target = Path(root) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name('%s.%s.tmp' % (target.name, uuid.uuid4().hex[:8]))
    tmp.write_text(body, encoding='utf-8')
    replace_retry(tmp, target)


def _read_body(root, path):
    """读 root 下 path 的 UTF-8 正文；文件不在、被占着、解不成 UTF-8 都给 None（当作
    不存在，不抛）——清单与 put 不能被一个坏文件拖垮。"""
    try:
        return read_text_retry(Path(root) / path)
    except (OSError, ValueError):
        return None


def serve_remote(store, request: dict) -> dict:
    """对面的应答函数（cli sync 子命令与测试的假传输都调它）。先整份校验——任何一条
    路径不合法整轮拒收、什么都不动；过了再按 purge（整删目录）→ del（删文件，没有
    静默）→ push（可消费文件按孪生查重后原子写：收件箱的归档查重推广到唤醒、请求与
    spool，见 _CONSUMED_TWINS）落盘，报一次路由器心跳，然后组 put（活跃的对面正本里
    哈希与 ack 对不上或 ack 没有的，加 need 点名的对面归属与归档文件）与清单。成功回
    {'ok': True, 'machine': …, 'now': …, 'put': […], 'listing': {…}}，拒收回
    {'ok': False, 'machine': …, 'now': …, 'error': 原因}。"""
    me = store.machine_token()
    reason = validate_request(request)
    if reason is not None:
        return {'ok': False, 'machine': me, 'now': now(), 'error': reason}
    for prefix in request['purge']:
        # 整删目录：ignore_errors——目录已经不在（重复的整删指令）不算错
        shutil.rmtree(store.root / prefix, ignore_errors=True)
    for path in request['del']:
        try:
            (store.root / path).unlink()
        except OSError:
            pass  # 不在就静默；被占着删不掉也留给下一轮对账
    for item in request['push']:
        path = item['path']
        if path.startswith('inbox/') and (store.root / _archive_twin(path)).exists():
            # 收件人已经读过并归档：再投一遍是重复投递——不写收件箱，把残留的清掉
            try:
                (store.root / path).unlink()
            except OSError:
                pass
            continue
        if _twin_holds_body(store.root, path, item['body']):
            continue   # 已消费且正文一致的重推：跳过这次写入（新内容照写，见 _CONSUMED_TWINS）
        try:
            _write_body(store.root, path, item['body'])
        except OSError:
            # 单条落盘失败（Windows 保留名建不出目录之类）：那一条退化成「一个文件
            # 不同步」，整轮照常应答——一条坏文件不能让这台机器的同步永久 offline
            continue
    store.write_heartbeat()
    ack = request.get('ack') or {}
    put = []
    sent = set()
    for path in _prefix_files(store, REMOTE_ACTIVE_PREFIXES):
        body = _read_body(store.root, path)
        if body is None or ack.get(path) == hash_bytes(body.encode('utf-8')):
            continue  # 刚被删掉读不出，或中心 ack 的哈希与这边一致：不用再送
        put.append({'path': path, 'body': body})
        sent.add(path)
    for path in request['need']:
        if path in sent or not is_remote_owned(path):
            continue  # 中心归属的路径不许经 need 取走：忽略
        body = _read_body(store.root, path)
        if body is None:
            continue  # 点名的文件不在此刻的对面：跳过
        put.append({'path': path, 'body': body})
        sent.add(path)
    return {'ok': True, 'machine': me, 'now': now(), 'put': put,
            'listing': listing_hashes(store, remote_paths(store))}


# ---- 节奏常数（spec 的 Global Constraints，逐字）。块挪在传输两个类之前：SshTransport
# 的 exchange 缺省要引用 CYCLE_TIMEOUT，常数在后面定义就接不上 ----

PUSH_CHECK = 0.5        # 每段等待的上限（秒）：新排的推送最迟半秒后就被看到
MIN_CYCLE = 1.0         # 两轮对账的最小间隔（秒）
ACTIVE_INTERVAL = 3.0   # 活跃期（最近有过改动）每 3 秒一轮
IDLE_INTERVAL = 15.0    # 空闲期每 15 秒一轮保底对账
ACTIVE_WINDOW = 120.0   # 距最近一次改动多久以内算活跃期（秒）
CYCLE_TIMEOUT = 20.0    # 一轮 exchange 的超时（秒）：SshTransport.exchange 的缺省就是它
BACKOFF = (5.0, 10.0, 20.0, 40.0, 60.0)   # 连续失败按第几次退避（封顶 60 秒）
CLOCK_WARN = 300.0      # 时钟差警告阈（秒）：界面提示用


# ---- 中心侧：请求构造、应答落盘、消费判定、镜像删除、时钟差与一轮对账 ----

def center_path(machine: str, path: str) -> str:
    """对面的路径在中心落在哪：projects.json 在对面是根级正本，中心收进
    machines/<机器>/projects.json（与 Store 的多机注册表读法一致）；其余两边同名。"""
    if path == 'projects.json':
        return 'machines/%s/projects.json' % machine
    return path


def build_request(store, machine, state: dict, wall: float) -> dict:
    """从「对面上次报的清单」（state['listing']）推出这一轮的请求：push＝中心归属里
    这台机器该有、而清单里没有或哈希对不上的；del＝待删名单加上次清单里属于中心
    归属、中心此刻已没有的（对面的镜像照单删）；purge＝待整删名单原样带上；ack＝
    中心此刻持有的活跃对面归属文件的哈希（projects.json 经 center_path 取中心那
    份），对面据此不再重发没变的；need＝上次清单里的归档路径中中心没有的（归档只
    点名取，不进对面的主动 put）。纯读函数，不改 state。"""
    old = state['listing']
    paths = center_paths(store, machine)
    hashes = listing_hashes(store, paths)
    push = []
    for p in paths:
        if old.get(p) == hashes.get(p):
            continue  # 清单里就有且哈希没变：对面已有同一份
        body = _read_body(store.root, p)
        if body is not None:
            push.append({'path': p, 'body': body})
    del_paths = set(state['pending_del'])
    del_paths |= {p for p in old
                  if any(p.startswith(prefix) for prefix in CENTER_PREFIXES)
                  and not (Path(store.root) / p).is_file()}
    ack = {}
    for prefix in REMOTE_ACTIVE_PREFIXES:
        if prefix.endswith('/'):
            for p in _json_files_under(store, prefix):
                body = _read_body(store.root, p)
                if body is not None:
                    ack[p] = hash_bytes(body.encode('utf-8'))
        else:  # projects.json：中心那份在 machines/<机器>/ 下
            body = _read_body(store.root, center_path(machine, prefix))
            if body is not None:
                ack[prefix] = hash_bytes(body.encode('utf-8'))
    need = [p for p in sorted(old)
            if any(p.startswith(prefix) for prefix in ARCHIVE_PREFIXES)
            and not (Path(store.root) / p).is_file()]
    return {'v': PROTOCOL_VERSION, 'machine': machine, 'now': wall,
            'push': push, 'del': sorted(del_paths), 'purge': list(state['pending_purge']),
            'ack': ack, 'need': need}


# 心跳并入的写入阈（秒）：offset 样本随 rtt 抖动（毫秒级），换了个更好的样本就把
# last_seen 重写一遍会让对账永远到不了不动点——亚秒级的偏差不值得写，纠偏的场景
# （时钟没对齐、记录陈旧）偏差是分钟级，远在阈之上
_HB_EPSILON = 1.0


def merge_heartbeat(store, name: str, hb: dict, offset: float) -> bool:
    """把对面报的心跳并进中心的 agent 记录：last_seen／last_poll／last_tool 是数字才更新为
    「对面时间戳 ＋ offset」；记录不在（还没注册、已删）或读不出就跳过。新值与现有
    值差在 _HB_EPSILON 之内就不重写——对面的 hb 文件中心不落盘（文件照留在对面），
    每轮的 put 都会带着它，不能让它每轮都把 agent 记录写一遍。动过记录返回 True。

    last_tool 也要并：中心侧的异常判定读的是 agent 记录，对面机器上的「模型出活」
    只有并过来才看得见。"""
    try:
        rec = read_json(store.agents_dir / (name + '.json'))
    except (ValueError, OSError):
        return False
    if not isinstance(rec, dict) or not isinstance(hb, dict):
        return False
    changed = False
    for key in ('last_seen', 'last_poll', 'last_tool'):
        value = hb.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            updated = value + offset
            old = rec.get(key)
            if (not isinstance(old, (int, float)) or isinstance(old, bool)
                    or abs(updated - old) > _HB_EPSILON):
                rec[key] = updated
                changed = True
    if changed:
        write_json(store.agents_dir / (name + '.json'), rec)
    return changed


def _check_response(response: object) -> str | None:
    """应答的整份校验（写任何一个字节之前做）：put 的每条路径必须是合法路径且对面
    归属（is_remote_owned 已含 projects.json——中心归属的路径不许对面推过来），
    body 必须是字符串；listing 的键必须过 check_path、值必须是字符串。有一处不过
    给中文原因，调用方整轮拒收（抛 ValueError），一个字节都不写。"""
    if not isinstance(response, dict):
        return '应答不是 JSON 对象'
    put = response.get('put')
    if not isinstance(put, list):
        return 'put 不是列表'
    listing = response.get('listing')
    if not isinstance(listing, dict):
        return 'listing 不是对象'
    for item in put:
        if not isinstance(item, dict):
            return 'put 里有不成形的条目'
        if (not check_path(item.get('path')) or not is_remote_owned(item['path'])
                or not isinstance(item.get('body'), str)):
            return 'put 里有不合法的条目：%r' % (item.get('path'),)
    for p, digest in listing.items():
        if not check_path(p) or not isinstance(digest, str):
            return 'listing 的键不是合法路径或值不是字符串'
    return None


def _apply_response(store, machine, state: dict, response: dict, pushed: dict,
                    wall: float, rtt: float):
    """apply_response 的本体：返回（新状态，这一轮有没有落盘／消费／镜像删除）。先整
    份校验（不过抛 ValueError，一个字节都不写），过了才按序：修时钟差（先算，put 里
    并入心跳要用刚算出的 offset，冷启动首轮才不会把对面时钟原样写进记录）→ put 逐条
    收下 → 换新清单 → 消费判定 → 镜像删除。wall 是应答到达时的中心时间——对面打戳
    发生在 wall − rtt/2 附近，样本才不带 −rtt 的偏差；待删／待整删名单原样带给落盘
    合并（merge_sync_state），划掉与新排条目的收并都在那里做。对面那一侧（serve_remote）
    的 put 正文与 listing 对同一个文件各读一次：两读之间文件变了，应答里 body 与哈希
    就不一致——本轮照收、下一轮清单对齐时自愈。"""
    from link import machines   # 函数内 import：钩子热路径不经这里（与 Center 同纪律）
    reason = _check_response(response)
    if reason is not None:
        raise ValueError(reason)
    old = state['listing']
    pending_del = list(state['pending_del'])
    pending_purge = list(state['pending_purge'])
    # 时钟差：对面打戳发生在中心时间的 wall − rtt/2 附近，样本＝(wall − rtt/2) −
    # 对面的 now；best_rtt 更小才采纳（rtt 有抖动，别让坏样本冲掉好样本）。
    # 不是有限的数字就当没有这个样本（json.loads 接受 NaN／Infinity——NaN 的 offset
    # 写进状态与机器记录之后，心跳并入从此静默失效）
    offset, best_rtt = state['offset'], state['best_rtt']
    remote_now = response.get('now')
    if (isinstance(remote_now, (int, float)) and not isinstance(remote_now, bool)
            and math.isfinite(remote_now)):
        sample = (wall - rtt / 2) - remote_now
        if best_rtt is None or rtt < best_rtt:
            offset, best_rtt = sample, rtt
    wrote = False
    # R32：抑制集在 put 循环之前重读一次盘上状态——一轮对账进行中 router 经接线排进
    # 文件的新待删（note_deleted／queue_del），Center 的内存态里还没有；只查内存态的
    # 话，本轮迟到的 put 会被收下、中心镜像复活一轮
    disk = machines.sync_state(store, machine)
    suppress_del = set(pending_del) | set(disk['pending_del'])
    suppress_purge = tuple(pending_purge) + tuple(disk['pending_purge'])
    for item in response['put']:
        path = item['path']
        if path in suppress_del or any(path.startswith(p) for p in suppress_purge):
            continue  # 中心已删或已整删的路径：迟到的旧应答不收（下一轮清单会对齐）
        if path.startswith('hb/'):
            # 心跳只并入 agent 记录（对面时间戳加刚算出的 offset）；hb 文件本身不在
            # 中心落盘
            try:
                hb = json.loads(item['body'])
            except ValueError:
                hb = None  # 解不出就当没有心跳
            if isinstance(hb, dict) and merge_heartbeat(store, path[len('hb/'):-len('.json')],
                                                        hb, offset):
                wrote = True
            continue
        _write_body(store.root, center_path(machine, path), item['body'])
        wrote = True
    listing = response['listing']
    consumed = 0
    # 消费判定：候选整体过「中心归属、可消费」——pushed 与旧清单两边一视同仁；
    # agents/edges/caps 这三类非消费的镜像哪怕清单里瞬态缺席（对面读清单时被占等），
    # 也绝不能被当「已消费」删掉
    candidates = {p for p in set(pushed) | set(old)
                  if is_consumable(p)
                  and any(p.startswith(prefix) for prefix in CENTER_PREFIXES)}
    for p in sorted(candidates):
        if p in listing:
            continue  # 对面还没收走：留着下一轮再推
        expected = pushed.get(p, old.get(p))
        body = _read_body(store.root, p)
        if body is None or hash_bytes(body.encode('utf-8')) != expected:
            continue  # 中心这边又改过（或已经不在）：不删，下一轮再推新的
        try:
            (Path(store.root) / p).unlink()
        except OSError:
            continue  # 被占着删不掉：留着，下一轮清单还会对一次
        consumed += 1
    # 镜像删除（中心赢的另一半）：只看旧清单里有、属于对面归属（活跃或归档）、新清单
    # 里没有的——中心自己的本机文件（如本机 agent 的归档）从没进过任何清单，碰不到
    mirrored = 0
    for p in sorted(old):
        if p in listing or not is_remote_owned(p):
            continue
        try:
            (Path(store.root) / center_path(machine, p)).unlink()
        except OSError:
            continue  # 中心本来就没有，或被占着删不掉
        mirrored += 1
    # 名单原样带给 merge_sync_state：在那里按本轮清单划掉送到的、收下本轮不知道的新排
    state = {'listing': listing, 'pending_del': pending_del, 'pending_purge': pending_purge,
             'last_ok': wall, 'failures': 0, 'offset': offset, 'best_rtt': best_rtt}
    return state, bool(wrote or consumed or mirrored)


def apply_response(store, machine, state: dict, response: dict, pushed: dict,
                   wall: float, rtt: float) -> dict:
    """把对面的一轮应答并进中心的同步状态，返回新的状态字典（不落盘）。校验不过抛
    ValueError（调用方按失败算、什么都不写）；pushed 是这一轮请求里 push 的
    「路径 → 哈希」，供消费判定比对；wall 是应答到达时的中心时间。时钟差、落盘、
    消费与镜像删除的细则见 _apply_response；待删／待整删名单原样带出，划掉送到的与
    收下新排的都发生在落盘合并（machines.merge_sync_state）里。对面那一侧 put 正文
    与 listing 对同一个文件各读一次，两读之间文件变了会让应答里 body 与哈希不一致
    （下一轮清单对齐时自愈）。"""
    return _apply_response(store, machine, state, response, pushed, wall, rtt)[0]


def reap_joined_requests(store, machine) -> int:
    """收掉「对面上早就 doorkeeper-join 办完了、中心这份还留着」的建 harness 请求
    （R40，Center.cycle 每轮开头调）。真机的触发窗口：run_create 的最后一步
    set_step('paste') 改了请求、还没推到对面，对面紧接着贴话 join 把自己那份销账——
    下一轮 build_request 见「清单里的哈希对不上」把改过的请求又推回去，apply_response
    见「对面清单里还有」就留着（那段代码的注释是「中心这边又改过：不删，下一轮再推新
    的」），请求两边都复活、永远收不了尾。判据：pending 与 claimed 里 kind 是 harness、
    机器归一后是这台，而那个部门已经有值守登记——登记是对面写的正本、随上一轮对账回
    到中心，有登记就说明对面上 join 已经办完。删掉中心这份，再 note_deleted 让对面那份
    下一轮照单删（清单里有它的那些状态才记得上，同 note_deleted 的既有语义）。返回删到
    的条数：删到了就算这一轮有改动，cycle 不能因为它提前返回 False。"""
    from link import machines   # 函数内 import：钩子热路径不经这里（与 Center 同纪律）
    reaped = 0
    for rec in store.pending_requests() + store.claimed_requests():
        if rec.get('kind') != 'harness' or norm_machine(rec.get('machine')) != machine:
            continue
        try:
            joined = store.doorkeeper_of(
                dept_id(machine, rec.get('harness'))) is not None
        except (ValueError, OSError):
            joined = False   # 登记读不出（手改坏、被占着）：不当作已登记，请求照旧
        if not joined or not store.cancel_request(rec.get('id') or ''):
            continue   # 对面还没 join（请求照旧走流程），或这份刚好被别的写者删了
        machines.note_deleted(store, 'requests/pending/%s.json' % rec['id'])
        reaped += 1
    return reaped


def classify_failure(exc_or_text) -> str:
    """一轮同步失败的原因归一（给界面看）：超时；认证失败；host key 对不上；连接
    被拒；对面应答 ok 为假的按 error 归一（含「协议」是版本旧，别的原样带上）；
    其余给 stderr（或异常文字）的首行。SshError 取它的 reason，别的异常取 str()。"""
    if isinstance(exc_or_text, SshError):
        text = exc_or_text.reason
    elif isinstance(exc_or_text, BaseException):
        text = str(exc_or_text)
    elif isinstance(exc_or_text, dict):
        error = exc_or_text.get('error')
        if not exc_or_text.get('ok') and isinstance(error, str) and error:
            if '协议' in error:
                return '对面的 link 版本旧，删掉重新新建'
            return '对面回的错误：' + error
        text = str(exc_or_text)
    else:
        text = exc_or_text
    if not isinstance(text, str):
        text = str(text)
    if '超时' in text:
        return '超时'
    if 'Permission denied' in text:
        return '认证失败'
    if 'Host key verification failed' in text:
        return 'host key 对不上'
    if ('Connection refused' in text or 'Connection timed out' in text
            or 'Connection reset' in text):
        return '连接被拒'
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ''


class DirectTransport:
    """测试与假 ssh 用的直连传输：exchange 直接调对面的 serve_remote，不经 ssh。"""

    def __init__(self, remote_store):
        self.remote_store = remote_store

    def exchange(self, request, timeout=None) -> dict:
        return serve_remote(self.remote_store, request)


class SshTransport:
    """真机传输：对面的 sshd 标准输入不可用（真机实测），请求改经反向隧道让对面用
    HTTP 取（中心起一个临时 FileServer，URL 拼进对面的 sync 命令行），应答是对面
    标准输出的一行 JSON。对面的上端口缺省按机器名算（稳定可预期），被占（stderr
    含 forwarding failed，不分大小写）就 +1、FileServer 重开一个原地再试一次。"""

    def __init__(self, rec: dict, remote_port=None):
        self.rec = rec
        if remote_port is None:
            import zlib
            remote_port = 20000 + zlib.crc32(rec['machine'].encode('ascii')) % 20000
        self.remote_port = remote_port

    def exchange(self, request, timeout=CYCLE_TIMEOUT) -> dict:
        body = json.dumps(request, ensure_ascii=True).encode('ascii')
        for _attempt in (0, 1):
            with FileServer() as fs:
                fs.add('req.json', body)
                url = 'http://127.0.0.1:%d%s' % (self.remote_port, fs.url_path('req.json'))
                style = 'posix' if self.rec.get('kind') == 'source' else 'cmd'
                command = sync_command(self.rec['python'], self.rec['cli'],
                                       self.rec['machine'], url, style=style)
                # 经模块属性取（remote.run_tunnel_ssh）：测试 patch link.remote 的
                # 这个名字才拦得住——用点取的是调用时刻的模块属性
                rc, out, err = remote.run_tunnel_ssh(host=self.rec['host'],
                                                     port=self.rec.get('port'),
                                                     key=self.rec.get('key'),
                                                     remote_port=self.remote_port,
                                                     center_port=fs.port,
                                                     command=command, timeout=timeout)
            # 只在命令真的失败（退出码非 0）且 stderr 含 forwarding failed 时才换端口：
            # OpenSSH 对转发失败默认只是警告、命令照跑，成功的一轮不该重跑
            if rc == 0 or 'forwarding failed' not in err.lower():
                break
            self.remote_port += 1  # 对面的上端口被占：换下一个，重开 FileServer 再试
        if rc != 0:
            raise SshError(clean_stderr(err) or '对面的 sync 命令失败')
        lines = out.splitlines()
        if not lines:
            raise SshError('对面没有回应')
        response = json.loads(lines[0])
        if isinstance(response, dict) and not response.get('ok'):
            # 对面整轮拒收：把它的原因归一后抛出，调用方按失败算
            raise SshError(classify_failure(response))
        return response


class Center:
    """一台对面机器的对账循环（Task 9 的同步线程每轮调一次 cycle）。state 启动时从
    sync/<机器名>.json 读；cycle() 跑一轮（开头收掉已就位的建 harness 请求，再
    build_request → 传输 → apply_response → merge_sync_state 落盘），成功把合并后的
    状态写回文件与内存、并把机器记录的 sync 组置为 online，返回这一轮有没有改动
    （收请求、推送、删除、落盘、消费、镜像删除任一非空）；失败只抛（SshError／
    ValueError），由调用方记失败。clock 缺省单调钟（量
    rtt），wall 缺省挂钟：exchange 之前取一次组请求的 now，之后取的 wall_end 是
    「应答到达时的中心时间」，时钟差样本、last_ok 与机器记录的 last_sync 都用它。"""

    def __init__(self, store, machine, transport, clock=time.monotonic, wall=time.time):
        from link import machines   # 函数内 import：不进钩子热路径（与 router 同纪律）
        self.store = store
        self.machine = machine
        self.transport = transport
        self.clock = clock
        self.wall = wall
        self.state = machines.sync_state(store, machine)

    def cycle(self) -> bool:
        from link import machines
        # R40：每轮开头先把「对面上已经 join 办完、中心这份还留着」的建 harness 请求
        # 收掉（reap_joined_requests）——放在 build_request 之前，中心改过的请求才不会
        # 先被当「清单里哈希对不上」重推回对面、把已收尾的流程复活
        reaped = reap_joined_requests(self.store, self.machine)
        wall = self.wall()
        request = build_request(self.store, self.machine, self.state, wall)
        started = self.clock()
        response = self.transport.exchange(request)
        rtt = self.clock() - started
        wall_end = self.wall()   # 应答到达时的中心时间：对面打戳发生在 wall_end − rtt/2 附近
        pushed = {item['path']: hash_bytes(item['body'].encode('utf-8'))
                  for item in request['push']}
        state, changed = _apply_response(self.store, self.machine, self.state,
                                         response, pushed, wall_end, rtt)
        # 落盘在 sync/ 目录锁内合并：别的写者（note_deleted／queue_del／queue_purge）
        # 本轮排进文件的条目照收，不整份覆盖冲掉
        self.state = machines.merge_sync_state(self.store, self.machine, state)
        machines.update_sync(self.store, self.machine, sync='online', reason=None,
                             last_sync=wall_end, clock_offset=self.state['offset'])
        return bool(reaped or request['push'] or request['del'] or request['purge'] or changed)


def due(store, machine, state) -> bool:
    """这轮有没有该送的东西（push／del／purge 任一非空）：Task 9 的节奏拿它决定
    是真跑一轮 ssh 还是歇着。"""
    request = build_request(store, machine, state, now())
    return bool(request['push'] or request['del'] or request['purge'])


# ---- 节奏与线程：router 常驻进程里每台对面机器一个同步线程（Task 9） ----

def _log_sync_error(store, note):
    """同步侧往 router 的错误日志记一条（router 顶层 import sync，这里只能函数里
    import）。日志写不出（OSError 之外再出什么意外也不管）只放弃这一条——记账绝不能
    反过来把总管／同步线程打死：线程死了没有日志也没有同步。"""
    try:
        from link import router
        router._log_router_error(store, note)
    except Exception:  # noqa: BLE001  见上：写不出就放弃，不追
        pass


def next_delay(state: dict, now: float, last_cycle, last_change) -> float:
    """距下一轮对账还要等多少秒：失败过按 BACKOFF 退避；两个方向最近 ACTIVE_WINDOW
    内有过变化（按 cycle() 的返回值判定——心跳文件的 put 每轮都来但值没变不算）给
    ACTIVE_INTERVAL，否则 IDLE_INTERVAL；再减掉离上一轮已经过去的时间，最小 0。
    线程自己还没有过一轮（last_cycle 为 None）给 0——开局先对一轮账，把线程的节奏
    立起来：照搬整段间隔的话，重启时盘面恰好无差异（due 为假）的机器永远到不了
    时刻，同步从此不再跑（R46，真机 2026-12-07 抓到：17:39 一次空闲中的重启让同步
    停了 80 分钟；重启在退避期内时，这一轮也只多试一次 ssh，之后 BACKOFF 照常倒数）。
    state 的冷启动（从没成功过也没失败过）同样给 0。"""
    if last_cycle is None:
        return 0.0
    failures = state.get('failures') or 0
    if not state.get('last_ok') and not failures:
        return 0.0
    if failures:
        interval = BACKOFF[min(failures, len(BACKOFF)) - 1]
    elif last_change is not None and now - last_change <= ACTIVE_WINDOW:
        interval = ACTIVE_INTERVAL
    else:
        interval = IDLE_INTERVAL
    return max(0.0, interval - (now - last_cycle))


# 对面要跑 link 的全部模块（sync-probe 逐个 import 的清单）
LINK_MODULES = ('ported', 'dept', 'store', 'wake', 'ask', 'blobs', 'ops', 'machines', 'remote',
                'sync', 'transfer', 'router', 'cli', 'ui', 'breaker')


class SyncThread:
    """一台对面机器的同步线程：机器记录 phase == 'ready' 且钩子已装才干活，否则
    循环退出（机器回到 ready 由 Supervisor 的 rescan 再把线程起起来）。循环体
    run_once_if_ready 每次只推进一小步（跑一轮或歇一小段）；等待分段走注入的
    sleep（每段不超过 0.5 秒、段间看停止标记）——stop() 在缺省 time.sleep 下也能
    半秒内生效。每轮新起一个 Center：状态从盘上读，线程不攒状态。transport 缺省
    SshTransport(rec)（真 ssh）；测试必须注入假传输，绝不许连真机。"""

    def __init__(self, store, machine, clock=time.monotonic, wall=time.time,
                 sleep=time.sleep, transport=None):
        self.store = store
        self.machine = machine
        self.clock = clock
        self.wall = wall
        self._sleep = sleep
        self._transport = transport
        self._stop = threading.Event()
        self._last_cycle = None      # 本线程上一轮开始（成功或失败都算）的时刻
        self._last_change = None     # 上一轮 cycle() 返回 True（有改动）的时刻
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self.run, name='sync-' + self.machine,
                                        daemon=True)
        self._thread.start()
        return self._thread

    def stop(self):
        self._stop.set()

    def join(self, timeout=None):
        """等线程退出：线程没起过就立即返回。"""
        if self._thread is not None:
            self._thread.join(timeout)

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def run(self):
        while not self._stop.is_set():
            try:
                if not self.run_once_if_ready():
                    break
            except Exception:  # noqa: BLE001  非预期的异常先记一条再照旧抛出：线程退出的语义不变
                # （总管的下一轮扫描把它重起），但 router 日志里留得住原因——traceback
                # 只有在 except 里调 _log_sync_error 才带
                _log_sync_error(self.store,
                                '同步线程 %s 意外退出（下一轮扫描重起）' % self.machine)
                raise

    def _nap(self, seconds):
        """分段等待：每段不超过 0.5 秒，段间看停止标记——stop() 不必等长睡睡完。"""
        remaining = max(0.0, seconds)
        while remaining > 0 and not self._stop.is_set():
            self._sleep(min(PUSH_CHECK, remaining))
            remaining -= PUSH_CHECK

    def run_once_if_ready(self) -> bool:
        """推进一小步：记录不合格返回 False（循环就此退出）、什么都不写；合格时该跑
        就跑一轮、不该跑歇一小段，都返回 True。「该跑」＝距上一轮满 MIN_CYCLE，且
        到了 next_delay 给的时刻、或（没在退避期内）有该送的东西（due）——活跃期里
        新排的推送不等整段间隔；退避期内 due 也不抢跑，按 BACKOFF 的节奏重试，不能
        对着一台连不上的机器每秒捶一遍。"""
        from link import machines   # 函数内 import：钩子热路径不经这里
        rec = machines.get_machine(self.store, self.machine)
        if rec is None or rec.get('phase') != 'ready' or not rec.get('hooks_installed'):
            return False
        state = machines.sync_state(self.store, self.machine)
        now = self.clock()
        delay = next_delay(state, now, self._last_cycle, self._last_change)
        spaced = self._last_cycle is None or now - self._last_cycle >= MIN_CYCLE
        failing = bool(state.get('failures'))
        if spaced and (delay <= 0 or (not failing and due(self.store, self.machine, state))):
            return self._run_cycle(rec)
        self._nap(min(PUSH_CHECK, delay))
        return True

    def _run_cycle(self, rec) -> bool:
        """跑一轮对账：成功轮 Center.cycle 自己把记录置 online；失败（SshError／
        ValueError／OSError）把状态里的 failures 加一并把记录置 offline（原因归一）。
        其它异常照旧往上抛——线程死掉比带着错状态继续跑安全，Supervisor 的 rescan
        会把它重新起起来。"""
        from link import machines
        self._last_cycle = self.clock()
        transport = self._transport if self._transport is not None else SshTransport(rec)
        try:
            changed = Center(self.store, self.machine, transport,
                             clock=self.clock, wall=self.wall).cycle()
        except (SshError, ValueError, OSError) as e:
            # failures 加一经锁内合并落盘（同 R29 的纪律）：读与写之间别的写者排进
            # 名单的条目照收，不整份覆盖冲掉
            state = machines.sync_state(self.store, self.machine)
            state['failures'] = int(state.get('failures') or 0) + 1
            machines.merge_sync_state(self.store, self.machine, state)
            machines.update_sync(self.store, self.machine, sync='offline',
                                 reason=classify_failure(e))
            return True
        if changed:
            self._last_change = self._last_cycle
        return True


class Supervisor:
    """router 常驻进程里的同步总管：每 2 秒扫一遍机器记录，phase == 'ready' 且钩子
    已装的机器各保活一个 SyncThread（threads 里同名且还活着的不重起——扫描每 2 秒
    一轮，不能每次新建），其余的 stop() 并从 threads 里摘掉；挂了的线程由下一轮
    扫描补起（60 秒窗口内反复退出的有护栏：最多补起 4 次，第 5 次起暂停到窗口过去，
    防一台一起就死的机器把补起刷成风暴）。扫描与线程的意外异常经 router 的错误日志
    记账（连续相同只记一次），不再静默。transport_factory 缺省 None＝用真
    SshTransport(rec)；测试注入假厂，绝不连真 ssh。"""

    RESCAN_INTERVAL = 2.0
    # 重起风暴的护栏：60 秒窗口内同一台机器最多（重新）起这么多次，第 5 次起暂停
    RESTART_WINDOW = 60.0
    RESTART_LIMIT = 4

    def __init__(self, store, sleep=time.sleep, transport_factory=None, clock=time.monotonic):
        self.store = store
        self._sleep = sleep
        self._transport_factory = transport_factory
        self.clock = clock
        self.threads = {}
        self._starts = {}               # 机器 → 窗口内（重新）起线程的时刻：护栏的计数
        self._guard_logged = set()      # 本窗口已记过护栏日志的机器：每个窗口只记一条
        self._last_scan_error = None    # 上一条扫描异常的文本：连续相同只记第一次
        self._scanned_ok_since = False  # 上一次异常之后有没有成功扫过一轮：成功过再记
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._loop, name='sync-supervisor',
                                        daemon=True)
        self._thread.start()
        return self._thread

    def stop(self):
        self._stop.set()
        # 锁内拷一份名单、锁外逐个停：SyncThread.stop() 只设事件、不会回头拿总管的锁，
        # 放在锁外才不会把自己堵在锁里（另一线程正 rescan() 时 stop() 也要能马上返回）
        with self._lock:
            threads = list(self.threads.values())
        for t in threads:
            t.stop()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.rescan()
                self._scanned_ok_since = True   # 成功扫过一轮：同一种异常再出现时重新记
            except Exception as e:  # noqa: BLE001  一轮扫描出错不拖垮总管：记日志（连续相同只记一次）、歇一下再扫
                self._log_scan_error(e)
            self._nap(self.RESCAN_INTERVAL)

    def _log_scan_error(self, exc):
        """扫描异常记进 router 错误日志：必须在 _loop 的 except 里调才带 traceback。
        连续相同的异常文本只记第一次——文本变了、或中间成功扫过一轮，才再记
        （ui.UiServer.report_state_error 对轮询错误的去重同思路：同一个故障不该每轮刷一行）。"""
        text = str(exc) or type(exc).__name__
        if text == self._last_scan_error and not self._scanned_ok_since:
            return
        self._last_scan_error = text
        self._scanned_ok_since = False
        _log_sync_error(self.store, '同步总管扫描异常（已继续）')

    def _guard_allows(self, name):
        """重起风暴的护栏：60 秒窗口内同一台机器被（重新）起过 RESTART_LIMIT 次之后，
        第 5 次想起时记一条日志、不再起（返回 False）——等窗口过去再起；日志每个窗口
        只记一条。时刻取注入的 clock（测试推时钟用）。"""
        now = self.clock()
        stamps = [t for t in self._starts.get(name, []) if now - t < self.RESTART_WINDOW]
        if len(stamps) >= self.RESTART_LIMIT:
            if name not in self._guard_logged:
                self._guard_logged.add(name)
                _log_sync_error(self.store,
                                '同步线程 %s 一分钟内反复退出，已暂停重起' % name)
            self._starts[name] = stamps
            return False
        stamps.append(now)
        self._starts[name] = stamps
        self._guard_logged.discard(name)   # 新窗口开始了：再拦时允许重新记一条
        return True

    def _nap(self, seconds):
        """分段等待（同 SyncThread）：每段不超过 0.5 秒，段间看停止标记。"""
        remaining = max(0.0, seconds)
        while remaining > 0 and not self._stop.is_set():
            self._sleep(min(PUSH_CHECK, remaining))
            remaining -= PUSH_CHECK

    def _transport(self, rec):
        if self._transport_factory is not None:
            return self._transport_factory(rec)
        return SshTransport(rec)

    def rescan(self):
        """按当前机器记录对齐 threads：该跑的机器保证各有一个活线程，不该跑的停掉
        摘除。加锁串行化——循环线程与外部的直接 rescan（测试）并发时不会起重。"""
        from link import machines
        wanted = {}
        for rec in machines.list_machines(self.store):
            name = rec.get('machine')
            if name and rec.get('phase') == 'ready' and rec.get('hooks_installed'):
                wanted[name] = rec
        with self._lock:
            for name in list(self.threads):
                if name not in wanted:
                    self.threads.pop(name).stop()
            for name, rec in wanted.items():
                t = self.threads.get(name)
                if t is not None and t.is_alive():
                    continue   # 同名线程还活着：不重起
                if not self._guard_allows(name):
                    continue   # 一分钟内反复退出：暂停重起（见 _guard_allows）
                t = SyncThread(self.store, name, sleep=self._sleep,
                               transport=self._transport(rec))
                self.threads[name] = t
                t.start()
