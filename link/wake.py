"""唤醒域的纯逻辑：巡检（sweep）、认领（claim）、挂等（wait）、闸门（gate；熔断期间先问 breaker.admit：拦下或放一条不带活的空巡检，不认领）、建完 agent 就挂等与挂等见新待办让路（create-then-wait），以及给 status 用的查询。

IO 全部从 store 的目录出发，文件原语取自 link.ported；本模块不取锁（认领与值守登记在 store 里各自持锁）。
agent 记录是逐个文件读的，坏文件跳过——不让一个坏文件拖垮整轮（见 _readable_agents）。
唤醒请求与名单只有 agent 名、会话 ID、时间，不含任何消息内容。
时间默认取 link.ported.now，休眠默认 time.sleep；wait 把两者作为参数注入，测试用假时钟，不真睡。
"""
import json
import math
import time

from link import breaker
from link.dept import dept_of_record, dept_split
from link.ported import now, read_text_retry, valid_key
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


def claim(store, ts=None, dept=None):
    """读走唤醒请求（给了 dept 只读那个部门的，见 Store.claim_wake），逐个记一笔认领
    （重试计数加一、记冷却时间戳）。

    返回名单：只留 name 与 session_id，按名字排序，不含任何消息内容。
    """
    ts = now() if ts is None else ts
    roster = []
    for req in store.claim_wake(dept):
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
    空名单只属于超时、预算用完、换了值守会话、本部门来了新的待办四种情形。前三种之外若把
    「别部门的请求挂着」也算进去，反复调用 wait 的循环（wake-wait 的用法）就会不睡地空转；
    第四种不会：值守一见 [] 就结束本轮，待办留给下一轮巡检的闸门认领（create-then-wait）。
    待办只看不动（store.claimable_requests，判据同 claim_requests）：挂等不认领待办。
    负数超时按 0 处理；NaN 当作默认值 WAIT_MAX（±inf 不另作处理：+inf 被夹到上限，-inf 按负数立刻返回）。
    认领与记账（巡检章、本轮预算）都按部门：本会话是哪个部门的值守（经 doorkeeper_by_session
    反查）就只认领哪个部门的请求，章也只盖在那个部门的登记上。传了 sid（值守会话的 ID）时，
    每轮都重解一次身份：挂等期间换了值守会话（sid 不再登记在任何部门名下），旧的这一次直接
    返回 []——不认领，也不再盖巡检章。没传 sid 是老用法：按 DEFAULT_HARNESS 那个部门算
    （值守记录按部门存之前也只有这一份账）。"""

    def current_dept():
        # 本会话是哪个部门的值守；没传 sid 的老用法按默认部门算
        return DEFAULT_HARNESS if sid is None else store.doorkeeper_by_session(sid)

    def stamp(dept):
        # 盖巡检章：解不出部门（sid 没登记在任何部门名下）时是空操作
        if dept is not None:
            store.update_harness_doorkeeper(dept, last_patrol=clock())

    dept = current_dept()
    stamp(dept)  # 值守还活着；未登记时是空操作
    # NaN 当作默认值：NaN 的任何比较都是假，流到下面的超时判断会让它永不成立，挂等停不下来。
    # 只拦 NaN、不拦 ±inf：交给下面的夹取就是对的（+inf → WAIT_MAX，-inf → 0），「负数按 0 处理」对 -inf 也成立
    t = float(timeout)
    if math.isnan(t):
        t = WAIT_MAX
    effective = min(max(t, 0.0), WAIT_MAX)
    if dept is not None:
        rec = store.doorkeeper_of(dept)
        if rec and rec.get('wait_started') is not None:
            # 本轮预算由闸门放行时起算（wait_started），这里扣掉已经用掉的
            effective = min(effective, WAIT_MAX - (clock() - rec['wait_started']))
    if effective <= 0:
        return []
    deadline = clock() + effective
    while True:
        # 每轮重解一次部门：换了值守会话（sid 不再登记在名下）就到此为止；本会话被改登到
        # 别的部门名下则认领跟着走过去。current_dept() 与 is_doorkeeper 是同一个反查，这里一次取回
        dept = current_dept()
        if sid is not None and dept is None:
            return []  # 挂等期间换了人：这一批留给新的值守会话
        if store.pending_wake():
            roster = claim(store, ts=clock(), dept=dept)
            if roster:
                stamp(dept)
                return roster
            # 认领回空：挂着的都是别部门的请求（认领按部门过滤，见 claim_wake），或刚好被
            # 别的收取者抢走——都不算「有请求」，继续等本部门的，到点才超时
        if store.claimable_requests(dept):
            # 本部门的闸门现在就会认领的待办来了：结束挂等让值守收工，下一轮巡检去处理它
            stamp(dept)
            return []
        if clock() >= deadline:
            stamp(dept)
            return []
        sleep(WAIT_POLL)


DOOR_WAIT_TIMEOUT = 1800.0   # doorkeeper-wait 缺省挂等秒数
HEARTBEAT_INTERVAL = 30.0    # 挂等期间每这么久盖一次巡检章（≤60，600 秒失联阈值留足余量）
WAIT_TIMEOUT_HINT = '【link 值守】挂等超时：没有待办。请用 Bash 以后台方式重新运行同一条 doorkeeper-wait 命令，然后结束本轮。'
WAIT_STOPPED_HINT = '【link 值守】本会话已不是值守会话，停止挂等。'


def doorkeeper_wait(store, sid, py, cli, timeout=DOOR_WAIT_TIMEOUT, sleep=time.sleep, clock=now):
    """doorkeeper-wait 的挂等（source 版值守用，会话没有 CronCreate）：每 WAIT_POLL 秒
    重解一次值守身份与部门，按 HEARTBEAT_INTERVAL 盖巡检章，看本部门有没有可注入的
    待办/名单/同步块——有就返回注入文本并退出（后台 Bash 任务退出即唤醒空闲会话）；
    超时返回 WAIT_TIMEOUT_HINT；挂等期间本会话不再是值守会话（换了人）返回
    WAIT_STOPPED_HINT。认领与拼装复用 patrol_text，挂等自己不另行认领。
    负数超时按 0 处理（立刻看一眼再超时）；clock/sleep 注入给测试。"""
    deadline = clock() + max(0.0, float(timeout))
    last_stamp = None
    while True:
        dept = store.doorkeeper_by_session(sid)
        if dept is None:
            return WAIT_STOPPED_HINT
        t = clock()
        if last_stamp is None or t - last_stamp >= HEARTBEAT_INTERVAL:
            store.update_harness_doorkeeper(dept, last_patrol=t)
            last_stamp = t
        text = patrol_text(store, dept, py, cli, ts=t, stamp=False)
        if text is not None:
            return text
        if t >= deadline:
            return WAIT_TIMEOUT_HINT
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
# 投递检查四行（R9）：名单段（render_wake）与挂等段（render_wait）共用，逐字相同
DELIVER_CHECKS = [
    '然后，逐个检查 SendToSession 的返回值：只有 admission 是 accepted 才算送达。',
    '如果某个会话的 admission 是 rejected（原因多为 sessionNotFound：该会话空闲太久，已被应用卸载），就对该会话调用一次 OpenSession。',
    '必须等 OpenSession 的结果返回后，再单独对该会话重发一次同样的 SendToSession，不要把这两步放在同一批调用里。',
    '重发仍被拒就跳过它，继续处理下一个。其它返回值也算未送达：不要重试，直接处理下一个。',
]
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


def patrol_text(store, dept, py, cli, ts=None, *, stamp=True):
    """一次巡检的认领与拼装：认领本部门的唤醒名单与待办、盖巡检章，返回注入文本；
    三段（同步块/待办段/名单段）全空返回 None。

    认领与记账都按部门（dept）：认领按部门——本部门的唤醒名单（claim）加本部门的
    创建请求（claim_requests）；巡检时间盖在本部门的登记上（拦与放都记，供 status
    判断值守还在）。名单与请求都空时只可能因注册表到期而注入同步块。
    放行后值守要挂等的两种情形都起算本轮预算（wait_started）：有名单；或待办里有一条
    会被真正建出来的「创建 agent」（create-then-wait——跳过的块不算，归档不挂等；
    建 harness 的请求自 Task 10 起根本不是待办）。注入先待办段（render_jobs）后名单
    （render_wake），两段之间空一行；只有其一就只注入那一段。只有创建待办、没有名单时，
    待办段之后再接一段挂等段（render_wait）。ui4：should_sync_projects(ts) 为 True
    （注册表过期且过了退避；判定与写全局尝试标记一体）时同步块（projects_sync_block）
    是 parts[0]——先同步后待办/名单；三段全空才返回 None，安静系统也靠这一轮建起注册表。

    承接 Task 2 评审指针：pending 里解不成 UTF-8 的请求文件会让整轮认领抛
    UnicodeDecodeError（ValueError 子类）——这里接住（OSError 一并），这一轮的待办段按空
    处理：巡检照常走，唤醒名单不被一个手改文件扣为人质，坏文件留在原地等下一次巡检。

    stamp=False 不进巡检章：doorkeeper_wait 按 HEARTBEAT_INTERVAL 自己盖心跳章，
    免得挂等每 WAIT_POLL 秒就把 last_patrol 重写一遍（闸门默认 stamp=True，行为不变）。
    """
    ts = now() if ts is None else ts
    roster = claim(store, ts=ts, dept=dept)
    try:
        jobs = store.claim_requests(dept)
    except (ValueError, OSError):
        jobs = []  # 这一轮的待办按空处理：巡检继续，名单不被人质，坏文件留原地
    if stamp:
        store.update_harness_doorkeeper(dept, last_patrol=ts)
    creates_agent = any(kind == 'agent' for kind, _block in _job_blocks(jobs, py, cli, store))
    guard = bool(roster) or creates_agent          # 本轮放行后值守要挂等
    parts = []
    if store.should_sync_projects(ts):
        parts.append(projects_sync_block(py, cli))
    if jobs:
        parts.append(render_jobs(jobs, py, cli, store, wait_follows=guard and not roster))
    if guard:
        store.update_harness_doorkeeper(dept, wait_started=ts)   # 放行即起算：建 agent 花的时间算在内
        if not roster:
            parts.append(render_wait(py, cli))
        else:
            parts.append(render_wake(roster, py, cli))
    if not parts:
        return None
    return '\n\n'.join(parts)


def gate(store, sid, prompt, py, cli, ts=None):
    """UserPromptSubmit 的闸门。不是巡检返回 None，其余 prompt 的行为完全不变。

    认领与拼装在 `patrol_text`，闸门只判提示与拦下。
    巡检落在未登记的会话：拦下，请求原地不动。
    落在登记的值守会话（doorkeeper_by_session 反查它属于哪个部门）：先过熔断（breaker.admit）——
    值守自己的模型连续失败时，这里就拦下（照盖巡检章、什么都不认领），或到了试探时刻放一条不带活
    的空巡检（直接返回 None，不注入任何文本）；没有熔断才交给 patrol_text 认领本部门的唤醒名单与
    创建请求、记巡检时间并拼装注入文本；三段全空才拦。
    返回 str（注入文本）或 Blocked，由 cli 的 IO 层分别放行、退出 2。
    """
    if not is_patrol(prompt):
        return None
    dept = store.doorkeeper_by_session(sid)
    if dept is None:
        return Blocked('[link] 值守巡检：本会话不是登记的值守会话，本轮拦下。')
    action, why = breaker.admit(store, dept, sid, now() if ts is None else ts)
    if action == breaker.PROBE:
        return None                     # 空巡检：不注入、不认领，模型只看到巡检提示原句、回一句 OK
    if action == breaker.BLOCK:
        return Blocked(why)
    text = patrol_text(store, dept, py, cli, ts=ts)
    if text is None:
        return Blocked('[link] 值守巡检：没有待唤醒的 agent，也没有待执行的操作，本轮拦下。')
    return text


def patrol_stale(store, dept, ts=None, clock_offset=0.0):
    """某部门（部门 ID）的值守是否失联：超过 PATROL_STALE_SECONDS 没有巡检过。

    从没巡检过就从登记时间算起；那个部门没有登记返回 False。clock_offset 是中心时钟
    −对面时钟（机器记录 sync 那组里的同一个数）：doorkeepers/ 是对面写的正本，巡检章
    盖的是对面的时钟——登记的时间戳（last_patrol，没有就用登记的 ts）先补差再比，不然
    对面时钟慢的活值守被误判失联、快的死值守漏判（R38）。本机部门补差是 0，行为不变。
    """
    rec = store.doorkeeper_of(dept)
    if not rec:
        return False
    ts = now() if ts is None else ts
    seen = rec.get('last_patrol') or rec.get('ts')
    return seen is not None and ts - (seen + clock_offset) > PATROL_STALE_SECONDS


def render_wake(names, py, cli):
    """注入值守会话的名单：只有 agent 名与会话 ID，外加固定触发语和后续步骤，不含任何消息内容。"""
    lines = ['【link 值守】有 %d 个 agent 待唤醒：' % len(names)]
    lines += ['- %s（会话 ID：%s）' % (n['name'], n['session_id']) for n in names]
    lines += [
        '',
        '请先对上面每个会话各调用一次 SendToSession，prompt 必须原样使用下面这一句（不要改写、不要附加内容）：',
        TRIGGER,
        '',
    ]
    lines += DELIVER_CHECKS
    lines += [
        '',
        '全部处理完后，用 Bash 运行下面这条命令，并把 Bash 的 timeout 设为 600000 毫秒：',
        '%s "%s" wake-wait --timeout 540' % (py, cli),
        '它最多等 540 秒，本轮的总挂等预算也是 540 秒。输出非空名单：同样处理后再运行一次这条命令；',
        '输出 []：本轮预算用完，直接结束本轮。',
    ]
    return '\n'.join(lines)


def render_wait(py, cli):
    """create-then-wait 的挂等段：闸门放行了会被真正建出来的「创建 agent」待办、又没有名单时，
    接在待办段之后。自包含——值守建完 agent 后照它运行 wake-wait；输出名单就按名单段同一种
    投递步骤（TRIGGER＋DELIVER_CHECKS）处理，再运行一次，[] 结束本轮。不含任何消息内容。"""
    lines = [
        '【link 值守】上面的操作全部完成后，进入挂等：',
        '用 Bash 运行下面这条命令，并把 Bash 的 timeout 设为 600000 毫秒：',
        '%s "%s" wake-wait --timeout 540' % (py, cli),
        '它最多等 540 秒，本轮的总挂等预算也是 540 秒。输出是非空名单（JSON 数组，每项的 name 是 agent 名、'
        'session_id 是它的会话 ID）：对名单里的每个会话各调用一次 SendToSession，'
        'prompt 必须原样使用下面这一句（不要改写、不要附加内容）：',
        TRIGGER,
        '',
    ]
    lines += DELIVER_CHECKS
    lines += [
        '',
        '全部处理完后，再运行一次上面这条 wake-wait 命令。',
        '输出 []：本轮挂等结束，直接结束本轮。',
    ]
    return '\n'.join(lines)


def _plain(rec, key):
    """请求记录里当文本用的字段（编号/部门名/令牌/会话 ID）：非空字符串原样取用，其余
    （缺字段、手改出的怪类型）按「?」——不让一个手改文件把渲染抛垮。"""
    v = rec.get(key)
    return v if isinstance(v, str) and v else '?'


def _agent_prompt(rid, py, cli, caps_mode):
    """给新 agent 会话的 CreateSession prompt（brief 逐字模板）。caps_mode 为 'auto' 用自动档
    （注册后自己探索仓库、自我声明能力项）；其余一切取值——含缺字段的手改记录——都按
    manual 档：保守的一档，新会话少做事。正文只有编号与命令路径，不含任何表单值。
    ui4：两档末尾都加自改名一步——按 register 输出里「建议：」开头的那一行（按标记找，
    不按行位置）调用 RenameSession 把会话标题改成 <名字>@link；名字不进本模板，
    由 register 输出按它自己入队的名字给全。"""
    if caps_mode == 'auto':
        return '\n'.join([
            '你是 link_anything 的 agent。先用 Bash 运行 "%s" "%s" register --request %s。' % (py, cli, rid),
            '注册完成后：探索当前工作目录的仓库（README、设计文档、目录结构），总结你能回答什么，'
            '再用 Bash 运行 "%s" "%s" caps --add "名字=说明"（一条一项、可重复）自我声明 3～8 条能力项——'
            '说明里不要写路径、会话 ID——然后按 register 输出里「建议：」开头的那一行调用 RenameSession 工具'
            '改本会话标题，最后结束本轮。' % (py, cli),
        ])
    return ('你是 link_anything 的 agent。用 Bash 运行 "%s" "%s" register --request %s，'
            '注册完成后按输出里「建议：」开头的那一行调用 RenameSession 工具改本会话标题，'
            '然后结束本轮，不要做别的。' % (py, cli, rid))


def render_jobs(jobs, py, cli, store=None, wait_follows=False):
    """注入值守会话的待办段（brief 逐字模板＋终审裁定）：已认领的创建请求按编号排序
    逐条一段，末尾一句交代与唤醒名单的衔接。注入只含受控值——编号、部门名、令牌、
    会话 ID——表单值（名字/说明/能力）一个字不进（设计 §5.7 防注入）：agent 行的
    标签不带名字（裁定：计划模板里的 {name} 无从合法填充，删去），任务由请求编号标识
    已足够，register --request 自会从请求文件读。
    认不出的 kind（手改过的记录）整块跳过且不进条数；字段缺了按「?」兜底，不抛。
    ui4：store 传项目注册表（gate 恒传）；agent 请求带 project（注册表标题）时项目行换成
    注册表里的 CreateSession project 对象字面量——内容全是注册表受控值（projectId/
    sourceServerId），标题本身不进注入。标题查不到时整块跳过且不进条数，与认不出的
    kind 同待遇；没有 project、非字符串、store 为 None（当没有注册表，一切按默认档）
    时项目行仍是现行那句默认文案。
    wait_follows 为 True（后面跟着挂等段）时尾句改成指向挂等说明；默认 False，输出与从前逐字相同。"""
    blocks = _job_blocks(jobs, py, cli, store)
    lines = ['【link 值守】有 %d 项操作待执行：' % len(blocks)]
    lines += [block for _kind, block in blocks]
    lines.append(
        '全部处理完后：下面有唤醒名单就按名单下方的说明执行；没有名单就按下面的挂等说明执行。'
        if wait_follows else
        '全部处理完后：下面有唤醒名单就按名单下方的说明执行；没有名单就结束本轮。')
    return '\n'.join(lines)


def _job_blocks(jobs, py, cli, store=None):
    """render_jobs 的逐条渲染：按编号排序，每条渲染成 (kind, 块文本)。认不出的 kind（含
    建 harness 的请求——Task 10 起它们不走值守注入：创建走 flows 流程线程、登记走
    doorkeeper-join）、项目在注册表里查不到的创建请求整块跳过，不在返回值里——跳过规则
    只写在这一处：render_jobs 的条数与闸门判断「有没有会被真正建出来的创建 agent」
    （create-then-wait）都从这份结果来。"""
    blocks = []
    for rec in sorted(jobs, key=lambda r: _plain(r, 'id')):
        rid = _plain(rec, 'id')
        kind = rec.get('kind')
        if kind == 'agent':
            proj = rec.get('project')
            if isinstance(proj, str) and proj and store is not None:
                # 注册表按请求部门的机器查（dept_of_record 拆出机器）：对面部门的创建
                # 请求查 machines/<机器>/projects.json，本机部门查根目录正本
                machine = dept_split(dept_of_record(rec))[0]
                entry = store.project_by_title(proj, machine)
                if entry is None:
                    continue  # 注册表里找不到（项目已删/改名）：整块跳过、不进条数
                project_line = ('project 参数原样传 {"kind": "app", "projectId": "%s", '
                                '"sourceServerId": "%s"}，'
                                % (entry['project_id'], entry['source_server_id']))
            else:
                project_line = 'project 参数传你所在的项目（可用 ListProjects 查到），'
            blocks.append((kind, '\n'.join([
                '- 请求编号 %s（创建 agent）：调用 CreateSession，' % rid
                + project_line
                + 'prompt 必须原样使用下面这一段（别的参数都不要传）：',
                _agent_prompt(rid, py, cli, rec.get('caps_mode')),
            ])))
        elif kind == 'archive':
            sid = _plain(rec, 'session_id')
            blocks.append((kind, '- 请求编号 %s（归档会话 %s）：对会话 %s 调用 SetSessionArchived'
                                 '（archived 填 true），完成后用 Bash 运行 "%s" "%s" request-done %s。'
                                 % (rid, sid, sid, py, cli, rid)))
    return blocks


def projects_sync_block(py, cli):
    """项目清单同步块（brief 逐字模板）：项目注册表到期时注入的第一段（parts[0]）。
    值守照它把 ListProjects 返回的每个项目逐条 projects-add 进暂存、最后 projects-commit
    换正本——安静系统（没待办没名单）也靠这一段建起注册表。文案里只有受控值（PY/CLI
    路径）与固定格式样例，不含任何表单值（设计 §5.7 防注入）。"""
    return '\n'.join([
        '先做项目清单同步，三步：',
        '第 1 步：调用 ListProjects。',
        '第 2 步：对返回的每一个项目，用 Bash 运行一条命令（一项一条，参数整体带引号）：',
        '"%s" "%s" projects-add "标题=projectId=sourceServerId"' % (py, cli),
        '第 3 步：全部运行完后，用 Bash 运行 "%s" "%s" projects-commit' % (py, cli),
    ])


def _opening_tail(py, cli):
    """开场白的后半段（第 2、3 步与之后的规则）：手工值守版与 harness 版逐字共用。"""
    return '\n'.join([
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


def opening_prompt(py, cli):
    """值守会话的开场白：让它报出会话 ID、建每分钟的定时任务。"""
    return '\n'.join([
        '你是 link_anything 的值守会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。',
        '现在只做下面三步，不做任何别的事。',
        '',
        '第 1 步：用 Bash 运行下面这条命令，把输出的会话 ID 原样告诉我：',
        '%s "%s" whoami' % (py, cli),
        '',
        _opening_tail(py, cli),
    ])


def opening_prompt_harness(label, machine, harness, token, py, cli):
    """贴给那台机器上新 ZCode 会话的开场白（brief 逐字模板）：新会话第 1 步自己跑
    doorkeeper-join，凭建 harness 请求里的令牌登记成守护会话。machine 是命令里 --machine
    的值（本机 'local'、对面机器名），label 是首句里的显示名（本机给这台机器自己的名字，
    对面给机器名）。只有 flows 的贴话流程用它（flows.opening_text）。"""
    return '\n'.join([
        '你是 link_anything %s 机器上 %s 部门的守护会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。' % (label, harness),
        '现在只做下面三步，不做任何别的事。',
        '',
        '第 1 步：用 Bash 运行下面这条命令：',
        '"%s" "%s" doorkeeper-join --machine %s --harness %s --token %s' % (py, cli, machine, harness, token),
        '',
        _opening_tail(py, cli),
    ])


def opening_prompt_harness_source(label, machine, harness, token, py, cli):
    """贴给那台机器上新 ZCode 会话的开场白（source 版，brief 逐字模板）：会话没有
    CronCreate，不做定时巡检——第 1 步跑 doorkeeper-join 登记，第 2 步以后台方式
    跑 doorkeeper-wait 挂等；之后每收到「【link 值守】」文本按说明执行，每轮做完
    再后台挂等一次。machine/label 的含义同 opening_prompt_harness。"""
    return '\n'.join([
        '你是 link_anything %s 机器上 %s 部门的守护会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。' % (label, harness),
        '现在只做下面两步，不做任何别的事。',
        '',
        '第 1 步：用 Bash 运行下面这条命令：',
        '"%s" "%s" doorkeeper-join --machine %s --harness %s --token %s' % (py, cli, machine, harness, token),
        '',
        '第 2 步：用 Bash 运行下面这条命令，并且设 run_in_background=true（后台运行，不要等它）：',
        '"%s" "%s" doorkeeper-wait --timeout 1800' % (py, cli),
        '然后只回复「已就绪」，结束本轮。',
        '',
        '之后的规则：',
        '- 每当收到以「【link 值守】」开头的文本（来自后台任务的返回，或来自用户消息），严格按它下面的说明执行，不要做它没要求的事。',
        '- 每轮把该做的全部做完之后（包括最后一条按说明执行的命令），再用 Bash 以后台方式运行同一条 doorkeeper-wait --timeout 1800 命令一次，然后结束本轮。',
        '- 若后台任务返回的是挂等超时或出错提示：不要做别的，重新以后台方式运行同一条 doorkeeper-wait --timeout 1800 命令，然后结束本轮。',
    ])


def leave_prompt_harness(label, machine, harness, token, py, cli, sessions, doorkeeper_sid):
    """贴给某部门守护会话的收尾话（brief 逐字模板）：归档部门里每个 agent 的会话、删自己的
    定时任务、跑 doorkeeper-leave 注销登记，最后归档它自己。sessions 是中心这边记下的、
    要归档的 agent 会话 ID；doorkeeper_sid 是守护会话自己的会话 ID（不合法时第 4 步换成
    「对你自己这个会话」的说法）。只有 flows 的贴话流程用它（flows.leave_text）。"""
    lines = [
        '你是 link_anything %s 机器上 %s 部门的守护会话，操作者要删除这个 harness。请按下面的步骤收尾，不做任何别的事。' % (label, harness),
        '',
        '第 1 步：对下面每一个会话各调用一次 SetSessionArchived（archived 填 true）：',
    ]
    lines += ['- %s' % sid for sid in sessions] or ['（一个都没有就跳过这一步。）']
    last = ('第 4 步：对会话 %s 调用 SetSessionArchived（archived 填 true）——这就是你自己的会话。' % doorkeeper_sid
            if isinstance(doorkeeper_sid, str) and valid_key(doorkeeper_sid) else
            '第 4 步：对你自己这个会话调用 SetSessionArchived（archived 填 true）。')
    lines += [
        '第 2 步：调用 CronList，把标题是「link 值守巡检 每分钟」的每一条定时任务都用 CronDelete 删除。',
        '第 3 步：用 Bash 运行下面这条命令（报错也继续做第 4 步）：',
        '"%s" "%s" doorkeeper-leave --machine %s --harness %s --token %s' % (py, cli, machine, harness, token),
        last,
    ]
    return '\n'.join(lines)


def leave_prompt_harness_source(label, machine, harness, token, py, cli, sessions, doorkeeper_sid):
    """贴给某部门守护会话的收尾话（source 版，brief 逐字模板）：归档部门里每个 agent 的
    会话、跑 doorkeeper-leave 注销登记，最后归档它自己。会话没有 CronDelete，所以没有删
    定时任务那一步，步骤编号顺次提前一位。sessions/doorkeeper_sid 的处理同
    leave_prompt_harness。"""
    lines = [
        '你是 link_anything %s 机器上 %s 部门的守护会话，操作者要删除这个 harness。请按下面的步骤收尾，不做任何别的事。' % (label, harness),
        '',
        '第 1 步：对下面每一个会话各调用一次 SetSessionArchived（archived 填 true）：',
    ]
    lines += ['- %s' % sid for sid in sessions] or ['（一个都没有就跳过这一步。）']
    last = ('第 3 步：对会话 %s 调用 SetSessionArchived（archived 填 true）——这就是你自己的会话。' % doorkeeper_sid
            if isinstance(doorkeeper_sid, str) and valid_key(doorkeeper_sid) else
            '第 3 步：对你自己这个会话调用 SetSessionArchived（archived 填 true）。')
    lines += [
        '',
        '第 2 步：用 Bash 运行下面这条命令（报错也继续做第 3 步）：',
        '"%s" "%s" doorkeeper-leave --machine %s --harness %s --token %s' % (py, cli, machine, harness, token),
        '',
        last,
    ]
    return '\n'.join(lines)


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
        '   给特定部门登记（手工换值守也走这条路）：同一命令加 --harness <部门 ID>，省略时登记到 zcode 部门。',
        '停止值守：在应用的「自动化」页面删除定时任务。',
        '重建值守会话：先删除旧会话的定时任务，再新建会话登记；值守会话不保存任何状态。',
        '====',
        opening_prompt(py, cli),
        '====',
    ])
