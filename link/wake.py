"""唤醒域的纯逻辑：巡检（sweep）、认领（claim）、挂等（wait），以及给 status 用的查询。

IO 全部经 store，本模块不碰文件、不取锁（认领与值守登记在 store 里各自持锁）。
唤醒请求与名单只有 agent 名、会话 ID、时间，不含任何消息内容。
时间默认取 link.ported.now，休眠默认 time.sleep；wait 把两者作为参数注入，测试用假时钟，不真睡。
"""
import time

from link.ported import now

# 巡检间隔（秒）：router 多久扫一遍全部 agent
SWEEP_INTERVAL = 5.0
# 空闲阈值（秒）：last_seen 距今超过它才算空闲
IDLE_SECONDS = 60.0
# 冷却（秒）：认领后这么久内不重复写请求，防止目标还没醒来就被反复叫
COOLDOWN_SECONDS = 90.0
# 重试上限：连续被认领这么多次，就判为「叫不醒」
MAX_ATTEMPTS = 3
# 叫不醒之后的重试间隔（秒）：只降频、不完全停
STUCK_RETRY_SECONDS = 1800.0
# 挂等的单次上限，也是每轮的总预算（秒）
WAIT_MAX = 540.0
# 挂等时看一眼队列的间隔（秒）：轮询不进紧循环
WAIT_POLL = 0.3


def sweep(store, ts=None):
    """巡检一轮：给「收件箱有信 + 空闲 + 不在冷却期」的 agent 写唤醒请求。返回新写的请求数。"""
    ts = now() if ts is None else ts
    pending = {r.get('name') for r in store.pending_wake()}  # 已有未认领请求的 agent
    count = 0
    for rec in store.list_agents():
        name = rec['name']
        if ts - rec['last_seen'] <= IDLE_SECONDS:
            store.clear_wake_state(name)  # 不空闲：一有新的活动就重新计数
            continue
        # 收件箱里有 *.json 才算有信；投递中的临时文件以 .tmp 结尾，不会被误计
        if name in pending or not any(store.inbox_dir(name).glob('*.json')):
            continue
        state = store.wake_state(name)
        cooldown = (STUCK_RETRY_SECONDS if state.get('claims', 0) >= MAX_ATTEMPTS
                    else COOLDOWN_SECONDS)
        claimed_at = state.get('claimed_at')
        if claimed_at is not None and ts - claimed_at < cooldown:
            continue  # 冷却中；叫不醒的按 STUCK_RETRY_SECONDS 降频重试
        store.request_wake(name, rec['session_id'])
        count += 1
    return count


def claim(store, ts=None):
    """读走全部唤醒请求，逐个记一笔认领（重试计数加一、记冷却时间戳）。

    返回名单：只留 name 与 session_id，按名字排序，不含任何消息内容。
    """
    ts = now() if ts is None else ts
    roster = []
    for req in store.claim_wake():
        name = req['name']
        state = store.wake_state(name)
        state['claims'] = state.get('claims', 0) + 1
        state['claimed_at'] = ts
        store.set_wake_state(name, state)
        roster.append({'name': name, 'session_id': req['session_id']})
    return sorted(roster, key=lambda r: r['name'])


def wait(store, timeout=WAIT_MAX, sleep=time.sleep, clock=now):
    """挂等：每 WAIT_POLL 秒看一眼队列，一有请求立刻认领并返回名单；超时或本轮预算用完返回 []。"""
    store.update_doorkeeper(last_patrol=clock())  # 值守还活着；未登记时是空操作
    effective = min(max(float(timeout), 0.0), WAIT_MAX)
    rec = store.doorkeeper()
    if rec and rec.get('wait_started') is not None:
        # 本轮预算由闸门放行时起算（wait_started），这里扣掉已经用掉的
        effective = min(effective, WAIT_MAX - (clock() - rec['wait_started']))
    if effective <= 0:
        return []
    deadline = clock() + effective
    while True:
        if store.pending_wake():
            roster = claim(store, ts=clock())
            store.update_doorkeeper(last_patrol=clock())
            return roster
        if clock() >= deadline:
            store.update_doorkeeper(last_patrol=clock())
            return []
        sleep(WAIT_POLL)


def stuck(store):
    """「叫不醒」的 agent：连续被认领 MAX_ATTEMPTS 次以上。按名字排序。"""
    return sorted(rec['name'] for rec in store.list_agents()
                  if store.wake_state(rec['name']).get('claims', 0) >= MAX_ATTEMPTS)


def last_claim(store):
    """全部 agent 中最近的认领时间；都没有返回 None。"""
    latest = None
    for rec in store.list_agents():
        claimed_at = store.wake_state(rec['name']).get('claimed_at')
        if claimed_at is not None and (latest is None or claimed_at > latest):
            latest = claimed_at
    return latest
