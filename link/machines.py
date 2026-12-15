"""机器记录与同步状态：中心这边的两份内部文件（spec §5.1／§5.6）。

data/machines/<机器名>.json 是机器记录：界面进程写 phase 那组字段（流程走到哪），
router 的同步线程写 sync 那组字段（同步健康）——两拨写者共用一份文件，每次写都持
machines/ 目录锁、整份读改写，只动归自己的字段（update_machine／update_sync 把关，
谁也不越界）。data/sync/<机器名>.json 是同步状态（上次清单、待删与整删名单、失败
计数），归 router；set_sync_state／merge_sync_state／queue_del／note_deleted／
queue_purge 持同一把 sync/ 目录锁互斥。两个目录
Store 构造时只记路径，都由这里的写入方按需建（locked／write_json 会建目录）。
"""
from link.dept import LOCAL
from link.ported import locked, now, read_json, write_json

# 界面流程的四个相位（spec §5.1）：等输密码 → 部署中 → 就绪；harness 删光后回到 idle
PHASES = ('awaiting_password', 'deploying', 'ready', 'idle')
# 机器记录里归界面进程的字段；下面那组归 router——两组互不越界
MACHINE_FIELDS = ('machine', 'host', 'port', 'key', 'computer', 'python', 'cli',
                  'config', 'hooks_installed', 'phase', 'created_at', 'deployed_at',
                  'python_version', 'kind')
# 机器记录里归 router 的字段（同步健康：状态、原因、最近成功时间、时钟差）
SYNC_FIELDS = ('sync', 'reason', 'last_sync', 'clock_offset')
# 同步状态文件（sync/<机器名>.json）的缺省形状：文件不在、读不出时按这份算；
# 文件里缺的键也照它补齐——读的一方不用判键在不在
SYNC_STATE_DEFAULTS = {'listing': {}, 'pending_del': [], 'pending_purge': [],
                       'last_ok': None, 'failures': 0, 'offset': 0.0, 'best_rtt': None}
# 撞名重名的提示（spec §5.1）：机器名就是部门的默认显示名，撞名会让通讯录里同名
_SAME_NAME = '已有同名机器，请改那台电脑的计算机名'
# 'new' 是界面表单里「另一台电脑」的哨兵值（不分大小写占住）：一台规范化后叫 new 的
# 电脑会让表单把它当哨兵误判，单独给一句清楚的拒绝原因
_NEW_RESERVED = '对面计算机名规范化后是 new，与界面的保留值冲突，请改那台电脑的计算机名'


def machine_slug(name: str) -> str:
    """机器名的规范化：ASCII 字母数字之外的字换成 -、连续的并成一个、去首尾 -、
    截到 64 字。对面的 COMPUTERNAME 直接进来，也得到一个能当文件名的字。"""
    cleaned = ''.join(ch if ch.isascii() and ch.isalnum() else '-' for ch in name)
    slug = '-'.join(part for part in cleaned.split('-') if part)
    return slug[:64]


def slug_problem(slug, host, center_name, store):
    """这个机器名（规范化之后的 slug）能不能用：有问题给中文原因，没有给 None。
    空／local／link（不分大小写）／含 __ → 机器名不合法；new（不分大小写）与界面的
    保留值冲突；与中心自己的计算机名不分大小写相同，或已有同名记录而 ssh 目标不同
    → 撞名（目标相同是沿用：操作者手填了一台连过的电脑的目标）。"""
    if not slug or slug.lower() in (LOCAL, 'link') or '__' in slug:
        return '机器名不合法'
    if slug.lower() == 'new':
        return _NEW_RESERVED
    if center_name and slug.lower() == center_name.lower():
        return _SAME_NAME
    rec = get_machine(store, slug)
    if rec is not None and rec.get('host') != host:
        return _SAME_NAME
    return None


def _record_path(store, machine):
    """机器记录的文件路径 machines/<机器名>.json：机器名过一遍 machine_slug——
    合法的名字原样不变，别的值也拼不出越界的路径。"""
    return store.machines_dir / (machine_slug(machine) + '.json')


def _sync_path(store, machine):
    return store.sync_dir / (machine_slug(machine) + '.json')


def new_machine_record(store, machine, host, port=None, key=None, kind=None) -> dict:
    """新建并落盘一条机器记录：MACHINE_FIELDS 与 SYNC_FIELDS 的每个键都在——界面
    不用判键在不在。phase 从等输密码起步，钩子没装，同步健康是 none；host／port／
    key 照给（port 与 key 缺着就是 ssh 的默认端口与默认密钥）；kind 给了就在这第一
    次写里落定（source 记录不必分两次写，崩在两次写之间不会留下半份记录）。"""
    rec = dict.fromkeys(MACHINE_FIELDS)
    rec.update(machine=machine, host=host, port=port, key=key, kind=kind,
               hooks_installed=False, phase='awaiting_password', created_at=now())
    rec.update(sync='none', reason=None, last_sync=None, clock_offset=0.0)
    with locked(store.machines_dir):
        write_json(_record_path(store, machine), rec)
    return rec


def list_machines(store) -> list:
    """全部机器记录，按文件名（即机器名）排序；读不出的文件（不是 JSON、被占着）、
    读出来不成形（手改过、写一半）的跳过——清单不该被一个坏文件拖垮。"""
    d = store.machines_dir
    if not d.is_dir():
        return []
    recs = []
    for f in sorted(d.glob('*.json')):
        try:
            rec = read_json(f)
        except (ValueError, OSError):
            continue  # 读不出
        if isinstance(rec, dict):
            recs.append(rec)
    return recs


def get_machine(store, machine):
    """一条机器记录；没有文件、读不出、不成形都给 None。"""
    try:
        rec = read_json(_record_path(store, machine))
    except (ValueError, OSError):
        return None
    return rec if isinstance(rec, dict) else None


def _update(store, machine, fields, allowed, owner) -> dict:
    """持 machines/ 目录锁整份读改写（update_machine 与 update_sync 共用）：只许改
    allowed 里归 owner 的那组字段，别的键抛 ValueError——两个进程共用一份记录，
    越界写会把对方的状态搅乱。记录不在也抛：记录由 new_machine_record 起头，不在
    说明流程或手改出了岔子，静默新建一份缺字段的记录反而骗人。"""
    bad = [k for k in fields if k not in allowed]
    if bad:
        raise ValueError('字段不归%s写：%s' % (owner, '，'.join(bad)))
    with locked(store.machines_dir):
        rec = get_machine(store, machine)
        if rec is None:
            raise ValueError('机器记录不在：%s' % machine)
        rec.update(fields)
        write_json(_record_path(store, machine), rec)
        return rec


def update_machine(store, machine, **fields) -> dict:
    """界面进程改机器记录：只许 MACHINE_FIELDS（phase 那组），碰 sync 那组抛
    ValueError；返回改完的整份记录。"""
    return _update(store, machine, fields, MACHINE_FIELDS, '界面进程')


def update_sync(store, machine, **fields) -> dict:
    """router 的同步线程改机器记录：只许 SYNC_FIELDS（sync 那组），碰 phase 那组抛
    ValueError；返回改完的整份记录。"""
    return _update(store, machine, fields, SYNC_FIELDS, 'router')


def delete_machine(store, machine) -> bool:
    """删掉机器记录（machines/<机器名>.json）；删到了 True，没有或被占着删不掉
    False。同步状态文件（sync/<机器>.json）不在这里动——删 harness 机器记录留着
    （§5.9），真要删机器是上层流程的收尾。"""
    with locked(store.machines_dir):
        try:
            _record_path(store, machine).unlink()
        except FileNotFoundError:
            return False
        except PermissionError:
            return False  # 被别的进程占着删不掉：没删成，留给下一次
        return True


def _default_state() -> dict:
    """缺省同步状态的一份深拷贝（listing 与两个名单是可变容器——不能把
    SYNC_STATE_DEFAULTS 里的对象直接给出去，读的一方就地改会污染往后每一次的
    缺省值）。"""
    return {k: dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v
            for k, v in SYNC_STATE_DEFAULTS.items()}


def sync_state(store, machine) -> dict:
    """某台机器的同步状态（sync/<机器名>.json）：文件不在、读不出、不成形都给缺省
    形状；文件里缺的键也照缺省补齐（读的一方不用判键在不在）。返回的整份归调用
    方——就地改不影响下一次读。"""
    state = _default_state()
    try:
        rec = read_json(_sync_path(store, machine))
    except (ValueError, OSError):
        rec = None
    if isinstance(rec, dict):
        state.update(rec)
    return state


def set_sync_state(store, machine, state: dict) -> None:
    """整份写某台机器的同步状态；持 sync/ 目录锁——与 queue_purge 同一把，两处都是
    读改写，不互斥会互相冲掉对方的待删名单。"""
    with locked(store.sync_dir):
        write_json(_sync_path(store, machine), state)


def merge_sync_state(store, machine, state: dict) -> dict:
    """一轮跑完，把新状态在 sync/ 目录锁内合并进文件（读改写，没有窗口）：
    listing／offset／best_rtt／last_ok／failures 以传入的 state 为准；pending_del／
    pending_purge 取并集，但两边身份不同——传入 state 里已有的条目按本轮清单划掉
    （本轮送到的不再留），文件里多出来的条目是本轮不知道、note_deleted／queue_del／
    queue_purge 刚排的，照收不冲掉（Center 的常驻内存态整份覆盖会把它们静默抹掉）。
    返回合并后的状态，调用方把它当最新状态用。"""
    with locked(store.sync_dir):
        cur = sync_state(store, machine)
        merged = dict(state)
        # kept_del 的元素都在 state['pending_del'] 里（kept_purge 同理）——「文件里多出来的
        # 条目」拿 `p not in state['pending_del']` 一道判据就够了，不用再查 kept 名单
        kept_del = [p for p in state['pending_del'] if p in state['listing']]
        merged['pending_del'] = kept_del + [p for p in cur['pending_del']
                                            if p not in state['pending_del']]
        kept_purge = [p for p in state['pending_purge']
                      if any(q.startswith(p) for q in state['listing'])]
        merged['pending_purge'] = kept_purge + [p for p in cur['pending_purge']
                                                if p not in state['pending_purge']]
        write_json(_sync_path(store, machine), merged)
        return merged


def queue_purge(store, machine, prefixes) -> None:
    """把若干整删前缀并进同步状态的 pending_purge（去重、保序）；持 sync/ 目录锁
    读改写。中心删了就算删（§5.6）：前缀留在名单上，每轮都放进 purge，直到对面
    报的清单里不再有它才划掉。"""
    with locked(store.sync_dir):
        state = sync_state(store, machine)
        merged = list(state['pending_purge'])
        for p in prefixes:
            if p not in merged:
                merged.append(p)
        state['pending_purge'] = merged
        write_json(_sync_path(store, machine), state)


def queue_del(store, machine, paths) -> None:
    """把若干路径并进同步状态的 pending_del（去重、保序）；持 sync/ 目录锁读改写。
    中心这边删掉了对面上也有正本的文件时，把对面的那份排队删掉（中心赢，§5.6）。"""
    with locked(store.sync_dir):
        state = sync_state(store, machine)
        merged = list(state['pending_del'])
        for p in paths:
            if p not in merged:
                merged.append(p)
        state['pending_del'] = merged
        write_json(_sync_path(store, machine), state)


def note_deleted(store, path) -> None:
    """中心删掉一个文件之后调：sync/ 里每份同步状态的上次清单含有这个路径的，把
    路径记进那份的 pending_del（已记过的不重复）；目录不在或里面没有状态文件
    （还没同步过任何机器）直接返回，也不建目录。中心删的可能是镜像（queue/ 消费
    掉的、wakestate 清零的），删的就是对面的正本——按清单对号入座。"""
    d = store.sync_dir
    if not d.is_dir():
        return
    with locked(d):
        for f in sorted(d.glob('*.json')):
            state = sync_state(store, f.stem)   # 文件名就是机器名（machine_slug 幂等）
            if path not in state['listing'] or path in state['pending_del']:
                continue
            state['pending_del'].append(path)
            write_json(f, state)
