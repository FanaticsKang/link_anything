"""唤醒域的纯逻辑：巡检（sweep）、认领（claim）、挂等（wait）、闸门（gate），以及给 status 用的查询。

IO 全部从 store 的目录出发，文件原语取自 link.ported；本模块不取锁（认领与值守登记在 store 里各自持锁）。
agent 记录是逐个文件读的，坏文件跳过——不让一个坏文件拖垮整轮（见 _readable_agents）。
唤醒请求与名单只有 agent 名、会话 ID、时间，不含任何消息内容。
时间默认取 link.ported.now，休眠默认 time.sleep；wait 把两者作为参数注入，测试用假时钟，不真睡。
"""
import json
import math
import time

from link.ported import now, read_text_retry
from link.store import DEFAULT_HARNESS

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


def _readable_agents(store, on_bad=None):
    """逐个读 agents/*.json（按文件名排序），返回 [(文件名, 记录)]。

    一个坏文件不能拖垮整轮：FileNotFoundError（刚好被别人拿走）静默跳过；
    其他 OSError、ValueError（含 json.JSONDecodeError）以及读出来不是字典的算坏记录——
    on_bad 不为 None 时把文件名交给它——然后跳过。"""
    recs = []
    for f in sorted(store.agents_dir.glob('*.json')):
        try:
            rec = json.loads(read_text_retry(f))
        except FileNotFoundError:
            continue  # 刚好被别人拿走
        except (OSError, ValueError):
            # 在 except 里回调：router 的日志带着这次读文件的异常
            if on_bad is not None:
                on_bad(f.name)
            continue
        if isinstance(rec, dict):
            recs.append((f.name, rec))
        elif on_bad is not None:
            on_bad(f.name)  # 读出来不是字典
    return recs


def sweep(store, ts=None, on_bad=None):
    """巡检一轮：给「收件箱有信 + 空闲 + 不在冷却期」的 agent 写唤醒请求。返回新写的请求数。

    坏记录（文件读不出、读出来不是字典，或处理这一个 agent 时出错）只跳过它自己，
    并把它的文件名交给 on_bad（不为 None 时）；其余 agent 照常巡检。"""
    ts = now() if ts is None else ts
    pending = {r.get('name') for r in store.pending_wake()}  # 已有未认领请求的 agent
    count = 0
    for fname, rec in _readable_agents(store, on_bad):
        try:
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
        except (KeyError, TypeError, OSError, ValueError):
            # 这一个 agent 的记录缺字段、字段类型不对，或它的收件箱、重试状态读写失败：跳过它。
            # 没有 name 的记录报不出名字，所以这里用的是目录里的文件名
            if on_bad is not None:
                on_bad(fname)
    return count


def claim(store, ts=None, harness=None):
    """读走唤醒请求（给了 harness 只读那个部门的，见 Store.claim_wake），逐个记一笔认领
    （重试计数加一、记冷却时间戳）。

    返回名单：只留 name 与 session_id，按名字排序，不含任何消息内容。
    """
    ts = now() if ts is None else ts
    roster = []
    for req in store.claim_wake(harness):
        name = req['name']
        state = store.wake_state(name)
        state['claims'] = state.get('claims', 0) + 1
        state['claimed_at'] = ts
        store.set_wake_state(name, state)
        roster.append({'name': name, 'session_id': req['session_id']})
    return sorted(roster, key=lambda r: r['name'])


def wait(store, timeout=WAIT_MAX, sleep=time.sleep, clock=now, sid=None):
    """挂等：每 WAIT_POLL 秒看一眼队列，一有本部门的请求立刻认领并返回名单；超时或本轮预算
    用完返回 []。挂着的只有别部门的请求时不算「有请求」：继续等本部门的，到点才超时——
    空名单只属于超时、预算用完、换了值守会话三种情形，多一种的话，反复调用 wait 的循环
    （wake-wait 的用法）就会不睡地空转。
    负数超时按 0 处理；NaN 当作默认值 WAIT_MAX（±inf 不另作处理：+inf 被夹到上限，-inf 按负数立刻返回）。
    认领与记账（巡检章、本轮预算）都按部门：本会话是哪个部门的值守（经 doorkeeper_by_session
    反查）就只认领哪个部门的请求，章也只盖在那个部门的登记上。传了 sid（值守会话的 ID）时，
    每轮都重解一次身份：挂等期间换了值守会话（sid 不再登记在任何部门名下），旧的这一次直接
    返回 []——不认领，也不再盖巡检章。没传 sid 是老用法：按 DEFAULT_HARNESS 那个部门算
    （值守记录按部门存之前也只有这一份账）。"""

    def dept():
        # 本会话是哪个部门的值守；没传 sid 的老用法按默认部门算
        return DEFAULT_HARNESS if sid is None else store.doorkeeper_by_session(sid)

    def stamp(harness):
        # 盖巡检章：解不出部门（sid 没登记在任何部门名下）时是空操作
        if harness is not None:
            store.update_harness_doorkeeper(harness, last_patrol=clock())

    harness = dept()
    stamp(harness)  # 值守还活着；未登记时是空操作
    # NaN 当作默认值：NaN 的任何比较都是假，流到下面的超时判断会让它永不成立，挂等停不下来。
    # 只拦 NaN、不拦 ±inf：交给下面的夹取就是对的（+inf → WAIT_MAX，-inf → 0），「负数按 0 处理」对 -inf 也成立
    t = float(timeout)
    if math.isnan(t):
        t = WAIT_MAX
    effective = min(max(t, 0.0), WAIT_MAX)
    if harness is not None:
        rec = store.doorkeeper_of(harness)
        if rec and rec.get('wait_started') is not None:
            # 本轮预算由闸门放行时起算（wait_started），这里扣掉已经用掉的
            effective = min(effective, WAIT_MAX - (clock() - rec['wait_started']))
    if effective <= 0:
        return []
    deadline = clock() + effective
    while True:
        # 每轮重解一次部门：换了值守会话（sid 不再登记在名下）就到此为止；本会话被改登到
        # 别的部门名下则认领跟着走过去。dept() 与 is_doorkeeper 是同一个反查，这里一次取回
        harness = dept()
        if sid is not None and harness is None:
            return []  # 挂等期间换了人：这一批留给新的值守会话
        if store.pending_wake():
            roster = claim(store, ts=clock(), harness=harness)
            if roster:
                stamp(harness)
                return roster
            # 认领回空：挂着的都是别部门的请求（认领按部门过滤，见 claim_wake），或刚好被
            # 别的收取者抢走——都不算「有请求」，继续等本部门的，到点才超时
        if clock() >= deadline:
            stamp(harness)
            return []
        sleep(WAIT_POLL)


def stuck(store):
    """「叫不醒」的 agent：连续被认领 MAX_ATTEMPTS 次以上。按名字排序。
    坏记录（读不出、不是字典、没有 name）跳过：一个坏文件不能让 status 崩溃。"""
    names = []
    for _f, rec in _readable_agents(store):
        name = rec.get('name')
        if isinstance(name, str) and store.wake_state(name).get('claims', 0) >= MAX_ATTEMPTS:
            names.append(name)
    return sorted(names)


def last_claim(store):
    """全部 agent 中最近的认领时间；都没有返回 None。坏记录跳过，理由同 stuck。"""
    latest = None
    for _f, rec in _readable_agents(store):
        name = rec.get('name')
        if not isinstance(name, str):
            continue
        claimed_at = store.wake_state(name).get('claimed_at')
        if claimed_at is not None and (latest is None or claimed_at > latest):
            latest = claimed_at
    return latest


# ---- 闸门（值守会话每分钟收到一条巡检，hook 据此决定拦下还是放行）----

# 巡检标记：prompt 以它开头才算一次巡检。只认开头——引用了巡检文本的普通提示（如开场白）不算
PATROL_MARKER = '【link 值守巡检】'
PATROL_PROMPT = PATROL_MARKER + '检查有没有需要唤醒的 agent；上下文里没有「【link 值守】」的名单时，只回复 OK，不要调用任何工具。'
# 触发语：值守会话原样发给待唤醒的会话，不含任何消息内容
TRIGGER = '【link 值守唤醒】请处理收件箱中的新消息；若没有新消息，无需任何操作。'
# 失联阈值（秒）：超过这么久没有巡检，就认为值守不在了
PATROL_STALE_SECONDS = 600.0


class Blocked:
    """闸门裁决：拦下这一轮。reason 由 IO 层以 UTF-8 写到 stderr，进程退出 2。"""

    def __init__(self, reason):
        self.reason = reason


def is_patrol(prompt):
    """是不是巡检：字符串且去掉行首空白后以巡检标记开头。"""
    return isinstance(prompt, str) and prompt.lstrip().startswith(PATROL_MARKER)


def is_trigger(prompt):
    """是不是固定触发语：字符串且去掉首尾空白后以它开头（值守模型在后面润色一两句也算）。"""
    return isinstance(prompt, str) and prompt.strip().startswith(TRIGGER)


def is_doorkeeper(store, sid):
    """sid 是不是登记的值守会话：反查它是哪个部门的值守（store.doorkeeper_by_session），
    登记在任何一个部门名下都算。"""
    return store.doorkeeper_by_session(sid) is not None


def gate(store, sid, prompt, py, cli, ts=None):
    """UserPromptSubmit 的闸门。不是巡检返回 None，其余 prompt 的行为完全不变。

    巡检落在未登记的会话：拦下，请求原地不动。
    落在登记的值守会话：认领并记一笔巡检时间（拦与放都记，供 status 判断值守还在）；
    没有请求就拦下，有则起算本轮预算（wait_started）并返回要注入的名单。
    返回 str（注入文本）或 Blocked，由 cli 的 IO 层分别放行、退出 2。
    """
    if not is_patrol(prompt):
        return None
    if not is_doorkeeper(store, sid):
        return Blocked('[link] 值守巡检：本会话不是登记的值守会话，本轮拦下。')
    ts = now() if ts is None else ts
    roster = claim(store, ts=ts)
    store.update_doorkeeper(last_patrol=ts)
    if not roster:
        return Blocked('[link] 值守巡检：没有待唤醒的 agent，本轮拦下。')
    store.update_doorkeeper(wait_started=ts)
    return render_wake(roster, py, cli)


def patrol_stale(store, harness, ts=None):
    """某部门（harness）的值守是否失联：超过 PATROL_STALE_SECONDS 没有巡检过。

    从没巡检过就从登记时间算起；那个部门没有登记返回 False。
    """
    rec = store.doorkeeper_of(harness)
    if not rec:
        return False
    ts = now() if ts is None else ts
    seen = rec.get('last_patrol') or rec.get('ts')
    return seen is not None and ts - seen > PATROL_STALE_SECONDS


def render_wake(names, py, cli):
    """注入值守会话的名单：只有 agent 名与会话 ID，外加固定触发语和后续步骤，不含任何消息内容。"""
    lines = ['【link 值守】有 %d 个 agent 待唤醒：' % len(names)]
    lines += ['- %s（会话 ID：%s）' % (n['name'], n['session_id']) for n in names]
    lines += [
        '',
        '请先对上面每个会话各调用一次 SendToSession，prompt 必须原样使用下面这一句（不要改写、不要附加内容）：',
        TRIGGER,
        '',
        '然后，逐个检查 SendToSession 的返回值：只有 admission 是 accepted 才算送达。',
        '如果某个会话的 admission 是 rejected（原因多为 sessionNotFound：该会话空闲太久，已被应用卸载），就对该会话调用一次 OpenSession。',
        '必须等 OpenSession 的结果返回后，再单独对该会话重发一次同样的 SendToSession，不要把这两步放在同一批调用里。',
        '重发仍被拒就跳过它，继续处理下一个。其它返回值也算未送达：不要重试，直接处理下一个。',
        '',
        '全部处理完后，用 Bash 运行下面这条命令，并把 Bash 的 timeout 设为 600000 毫秒：',
        '%s "%s" wake-wait --timeout 540' % (py, cli),
        '它最多等 540 秒，本轮的总挂等预算也是 540 秒。输出非空名单：同样处理后再运行一次这条命令；',
        '输出 []：本轮预算用完，直接结束本轮。',
    ]
    return '\n'.join(lines)


def opening_prompt(py, cli):
    """值守会话的开场白：让它报出会话 ID、建每分钟的定时任务。"""
    return '\n'.join([
        '你是 link_anything 的值守会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。',
        '现在只做下面三步，不做任何别的事。',
        '',
        '第 1 步：用 Bash 运行下面这条命令，把输出的会话 ID 原样告诉我：',
        '%s "%s" whoami' % (py, cli),
        '',
        '第 2 步：调用 CronCreate 新建定时任务，只用下面四个参数，必须原样使用：',
        'title="link 值守巡检 每分钟"',
        'cron="* * * * *"',
        'recurring=true',
        'prompt="%s"' % PATROL_PROMPT,
        '',
        '第 3 步：只回复「已就绪」，然后结束本轮。',
        '',
        '之后的规则：每分钟会收到一条以「%s」开头的提示。上下文里没有「【link 值守】」的名单时，'
        '只回复 OK，不要调用任何工具；有名单时，严格按名单下方的说明执行。' % PATROL_MARKER,
    ])


def doorkeeper_howto(py, cli):
    """操作者建立值守会话的步骤，末尾附开场白（doorkeeper 命令打印）。"""
    return '\n'.join([
        '建立值守会话（操作者步骤）：',
        '1. 先确认已经执行过 hooks on——会话必须在装钩子之后新建，旧会话不运行后来装的钩子；',
        '2. 新建一个 zcode 会话，把下面两条「====」之间的内容原样粘贴发送；',
        '3. 建定时任务那一步可能需要你批准一次；',
        '4. 会话报出会话 ID 后，在你自己的终端登记：',
        '   %s "%s" doorkeeper --session <会话ID>' % (py, cli),
        '   登记之前，巡检会被拦下，不会唤醒任何人。',
        '停止值守：在应用的「自动化」页面删除定时任务。',
        '重建值守会话：先删除旧会话的定时任务，再新建会话登记；值守会话不保存任何状态。',
        '====',
        opening_prompt(py, cli),
        '====',
    ])
