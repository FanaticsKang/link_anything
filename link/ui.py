"""可视化界面的数据层：snapshot 把 data/ 组装成一份 JSON 快照，供页面轮询。

只读：本模块只读文件——不改名、不删除、不持目录锁，不调用任何收取类函数（poll_inbox、poll_spool、claim*）；
待收的消息留在收件箱里，等 agent 自己收取。正在被写、被挪走的文件读不到就当它不存在，下一轮刷新再看。
快照的字段（页面按它取值，名字固定）：
  now、router_alive、errors：当前时间、router 在不在线、读不出或不可用的记录（每项一个文件）；
  harnesses：每个 harness 一块，含 name、doorkeeper（registered / last_patrol / stale）和 agents；
    每个 agent 含 name、harness、desc、session_id、enrolled_at、last_seen、channel、pending、stuck、groups；
  groups：接着线的 agent 连成的一组，含 id（成员名用逗号连接）、members、wires（from / to）、truncated、messages；
    每条消息含 id、ts、from、kind、body、to（持有它的成员）、unread（它还在收件箱里的成员）。
http 服务（页面本身与带令牌的 /api/state）由实施计划 Task 2 追加到本模块。
"""
import json
from pathlib import Path

from link import wake
from link.ported import now, read_text_retry, valid_key

# http 服务只监听本机回环地址（Task 2 用）
HOST = '127.0.0.1'
# 每个群只返回最近这么多条消息：归档越来越大，轮询不能跟着变慢
MAX_MESSAGES = 200
# 记录里没有 harness 字段（或它不是非空字符串）的 agent 算这个 harness；现有的那一份值守记录也算它的
DEFAULT_HARNESS = 'zcode'
INDEX = Path(__file__).resolve().parent / 'static' / 'index.html'


def _agent_records(store, errors) -> list[tuple[str, dict]]:
    """合法的 agent 记录：[(名字, 记录)]，按名字排序；读不出或不可用的报进 errors（'agents/<文件名>'）后跳过。

    读法复用 wake._readable_agents（读不出、读出来不是字典的它已经跳过，文件名交给 on_bad）。
    这里再验名字：记录里的 name 必须合法（valid_key）且与文件名一致——名字要拿来拼收件箱目录、
    当群号的成分，对不上就只报错，不用它。"""
    def on_bad(fname):
        errors.append('agents/' + fname)

    recs = []
    for fname, rec in wake._readable_agents(store, on_bad):
        name = rec.get('name')
        if name != fname[:-5] or not valid_key(name):
            errors.append('agents/' + fname)
            continue
        recs.append((name, rec))
    return sorted(recs, key=lambda r: r[0])


def _wires(store) -> list[tuple[str, str]]:
    """全部接线 [(from, to)]，从边文件名 <from>__<to>.json 解析（同 store.out_edges 的读法，不读文件内容）。

    两个名字都合法（valid_key）才算，自己接自己的不算线；对端在不在注册表由调用方过滤。"""
    wires = []
    for f in store.edges_dir.glob('*.json'):
        parts = f.name[:-5].split('__')
        if len(parts) != 2 or parts[0] == parts[1]:
            continue  # 不是 <a>__<b>.json 的形状，或自己接自己
        if valid_key(parts[0]) and valid_key(parts[1]):
            wires.append(tuple(parts))
    return wires


def _groups(names, wires) -> list[list[str]]:
    """连通块 [[成员, …], …]：把 agent 当点、接线当线（不分方向），连在一起的一组是一个群。

    成员排序，群与群之间按各自最小的成员排序；不足两个成员的不算群。
    wires 的两端都已在 names 里（调用方过滤过）。"""
    neighbors = {n: set() for n in names}
    for a, b in wires:
        neighbors[a].add(b)
        neighbors[b].add(a)
    seen = set()
    groups = []
    for start in sorted(names):
        if start in seen:
            continue
        block, stack = [], [start]
        seen.add(start)
        while stack:
            member = stack.pop()
            block.append(member)
            for other in neighbors[member]:
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        if len(block) > 1:
            groups.append(sorted(block))
    return groups


def _messages(store, members) -> tuple[list[dict], bool]:
    """一个群的聊天记录 (消息, truncated)：逐个成员读它的收件箱与归档里的 *.json，按 id 去重。

    一条消息发给几个人，每人那里一份：to 是持有它的成员，unread 是它还在收件箱里的成员（都排序）。
    读不出、不是字典、id 不是字符串的跳过。from、body 缺失为 ''，kind 缺失为 'msg'，ts 不是数字按 0.0
    （显式写成 null 的按缺失处理——页面要拿它们当字符串用）。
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
    msgs = []
    for mid, (rec, to, unread) in found.items():
        ts = rec.get('ts')
        msgs.append({'id': mid, 'ts': ts if isinstance(ts, (int, float)) else 0.0,
                     'from': rec.get('from') or '', 'kind': rec.get('kind') or 'msg',
                     'body': rec.get('body') or '', 'to': sorted(to), 'unread': sorted(unread)})
    msgs.sort(key=lambda m: (m['ts'], m['id']))
    return msgs[-MAX_MESSAGES:], len(msgs) > MAX_MESSAGES


def _doorkeeper(store, harness, ts, errors) -> dict:
    """harness 标题栏的三个字段：registered、last_patrol、stale。

    值守记录现在只有一份，算 DEFAULT_HARNESS 这个 harness 的，别的 harness 一律未登记。
    last_patrol 不是数字按空值。读登记、判失联出错（文件不是 JSON、last_patrol 不是数字）时
    只报 'doorkeeper.json'，按未登记处理。"""
    info = {'registered': False, 'last_patrol': None, 'stale': False}
    if harness != DEFAULT_HARNESS:
        return info
    try:
        rec = store.doorkeeper()
        if isinstance(rec, dict) and rec:
            last_patrol = rec.get('last_patrol')
            info.update(registered=True,
                        last_patrol=last_patrol if isinstance(last_patrol, (int, float)) else None,
                        stale=wake.patrol_stale(store, ts))
    except (ValueError, TypeError):
        errors.append('doorkeeper.json')
    return info


def snapshot(store, ts=None) -> dict:
    """把 data/ 组装成一份快照（只读）；ts 省略时取当前时间。

    一个坏记录只报进 errors（每项一个文件），其余照常——不让一个坏文件拖垮整页。"""
    ts = now() if ts is None else ts
    errors = []
    try:
        router_alive = store.router_alive()
    except (ValueError, TypeError):
        router_alive = False  # 心跳文件坏了：按不在线算
        errors.append('router.heartbeat')

    records = _agent_records(store, errors)
    names = {name for name, _rec in records}
    # 两端都在注册表里的线才算接线：对端已不在的边文件不进群，也不算通道
    wires = [w for w in _wires(store) if w[0] in names and w[1] in names]
    blocks = _groups(names, wires)
    # 连通块互不相交，一个 agent 最多在一个群里
    group_of = {name: ','.join(members) for members in blocks for name in members}

    try:
        stuck = set(wake.stuck(store))
    except ValueError:
        stuck = set()  # 重试状态文件坏了：按没有叫不醒的处理
        errors.append('wakestate')

    senders = {a for a, _b in wires}
    receivers = {b for _a, b in wires}
    by_harness = {}
    for name, rec in records:
        # 通道方向的四种取值同 store.channel，但只认上面过滤过的线
        has_out, has_in = name in senders, name in receivers
        harness = rec.get('harness')
        if not isinstance(harness, str) or not harness:
            harness = DEFAULT_HARNESS
        channel = ('both' if has_out and has_in else 'send' if has_out
                   else 'recv' if has_in else 'none')
        by_harness.setdefault(harness, []).append({
            'name': name,
            'harness': harness,
            'desc': rec.get('desc') or '',
            'session_id': rec.get('session_id'),
            'enrolled_at': rec.get('enrolled_at'),
            'last_seen': rec.get('last_seen'),
            'channel': channel,
            'pending': len(list(store.inbox_dir(name).glob('*.json'))),
            'stuck': name in stuck,
            'groups': [group_of[name]] if name in group_of else [],
        })

    harnesses = [{'name': h, 'doorkeeper': _doorkeeper(store, h, ts, errors),
                  'agents': by_harness[h]} for h in sorted(by_harness)]
    groups = []
    for members in blocks:
        messages, truncated = _messages(store, members)
        inside = set(members)
        groups.append({
            'id': ','.join(members),
            'members': members,
            'wires': [{'from': a, 'to': b} for a, b in sorted(wires)
                      if a in inside and b in inside],
            'truncated': truncated,
            'messages': messages,
        })
    return {'now': ts, 'router_alive': router_alive, 'errors': errors,
            'harnesses': harnesses, 'groups': groups}
