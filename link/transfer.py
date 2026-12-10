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
