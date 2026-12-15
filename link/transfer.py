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
PART_SWEEP = 86400.0               # .part 残留的清理间隔：每天一次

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
    """一条暂存记录的失败原因（给界面）：几个目标的去重后用「；」连起来；没有失败给 ''。
    不是字符串的原因值跳过——手改坏的记录不能把读快照的界面炸掉。"""
    failed = rec.get('failed')
    if not isinstance(failed, dict):
        return ''
    out = []
    for reason in failed.values():
        if isinstance(reason, str) and reason not in out:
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
                if reason not in reasons:   # 取（pull）的原因不含目标名：几个目标同欠只说一次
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
        style = 'posix' if rec.get('kind') == 'source' else 'cmd'
        for port in (base, base + 1):
            with remote.FileServer() as fs:
                if job.direction == 'push':
                    counter = fs.add_file('blob', blobs.path_of(self.store, job.sha))
                    command = remote.blob_fetch_command(rec['python'], rec['cli'], machine, job.sha,
                                                        job.size, self._url(port, fs), style=style)
                else:
                    counter, part = fs.receive('blob', blobs.dir_of(self.store), expected_size=job.size)
                    command = remote.blob_send_command(rec['python'], rec['cli'], machine, job.sha,
                                                       self._url(port, fs), style=style)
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
    channel 缺省 SshChannel（真 ssh）；测试注入假的，绝不连真机。"""

    def __init__(self, store, channel=None):
        super().__init__(name='transfer', daemon=True)
        self.store = store
        # 专线急切构造（构造不做 I/O）：懒建是没上锁的 check-then-set，两台机器并行派工时
        # 两个工作线程会各建一个，后赋值者胜——先头通道在途的 ssh 就漏出 stop() 的 kill_all 了
        self._chan = SshChannel(store) if channel is None else channel
        self._stop_evt = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._busy = {}            # 机器名 → 正在跑的那条线程
        self._last_parts = now()   # 上次清 .part 的时刻：之后每天清一次的基准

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
        ts = now()
        if ts - self._last_parts >= PART_SWEEP:   # .part 残留每天清一次；启动那回 start() 已清过头一回
            self._last_parts = ts
            blobs.sweep_parts(self.store, older_than=PART_STALE)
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
            self._chan.run(rec, job, report)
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
