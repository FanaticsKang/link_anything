"""breaker：值守熔断——值守会话自己的模型连续失败时，让闸门把巡检全部拦下、定时放一条空巡检去试探。

为什么要有它（2026-12-18 真机）：值守是全部唤醒与代建操作的唯一执行者，它的模型一坏整条链就停摆；
而每分钟的巡检定时任务照旧往会话里送提示，带活的那一轮要重试约 6 分钟才失败，期间后到的巡检在
会话里排成行、失败后大多不补送（一场六小时的故障 35 轮失败，库里三天积了 3870 条排队行）。
熔断让值守在故障期间安静地停着：巡检照到、钩子照跑（不报失联），但什么都不认领、什么都不送进模型，
只在排定的时刻放一条不带活的空巡检去试——模型回了 OK 就解除，下一分钟的巡检照常带活。

三件事各在一处：
- 谁开谁关：路由器的应用日志扫描（applog.scan）看到本机值守会话 turn.failed 就记一笔、
  turn.completed 就解除、session.model.updated 就把试探提前到下一轮（note_failure／note_success／
  note_model_changed）。
- 闸门怎么用：wake.gate 在认领与拼装之前先问 admit——拦下，或放一条空巡检。
- 操作者怎么看、怎么提前试：页面的「模型故障」芯片与「刷新」按钮、status 的那一句（view／summary／
  request_probe）。

熔断记录挂在值守登记 doorkeepers/<部门 ID>.json 的 breaker 键上：钩子写、路由器写、随现有同步走，
与 last_patrol／failed 同一把目录锁（store.update_harness_doorkeeper）。

自身出错一律放行（设计反目标「误拦」）：记录不成形、登记换了会话、试探结果等不回来——都当作没有
熔断，退回没有这个功能时的行为。
"""
import math

# 打开后第一次试探的等待（秒）：短故障多在十分钟内自愈，先试一次再说
PROBE_FIRST = 600.0
# 之后每轮失败后到下一次试探的间隔（秒）：与 wake.STUCK_RETRY_SECONDS 同一个量级
PROBE_INTERVAL = 1800.0
# 放出试探后多久没等到结果就当作日志不可信（秒）：实测失败的一轮 342–403 秒，留了余量
PROBE_RESULT_WAIT = 900.0

# 熔断记录在值守登记里的键
KEY = 'breaker'
# 时刻的量级上限（秒）：1e15 秒≈三千万年，比这大的数看着像数字、其实不是时刻。同一个上限定在
# anomaly._is_num 与 ui._time_or_none，三处是同一条规矩（这里内联一份：闸门不该为一个判数函数去依赖界面的账）
_TS_MAX = 1e15

# admit 的三种裁决
CONTINUE, PROBE, BLOCK = 'continue', 'probe', 'block'
# 试探在途时闸门拦下的那一句（ZCode 会话里显示为 hooks_prompt_block 横幅）
IN_FLIGHT_TEXT = '[link] 值守巡检：值守模型故障，本轮拦下（放出去的试探还没有结果）。'

# view 下发的七个键：前四个是时刻（对面部门的要补差成本机时钟），后三个原样
TIMES = ('since', 'failed_at', 'next_probe', 'probe_sent')
FIELDS = TIMES + ('fails', 'reason', 'probe_now')

# request_probe 的三种结果
OK, NO_DOORKEEPER, NO_BREAKER = 'ok', 'no_doorkeeper', 'no_breaker'


def _num(v) -> bool:
    """是不是可用的时刻：数值、有限、量级不离谱，且不是布尔（布尔不算时刻）。
    int 与 float 分开问：拿一个手改出来的超大整数去问 math.isfinite 反而会溢出。"""
    if type(v) is int:
        return abs(v) < _TS_MAX
    return type(v) is float and math.isfinite(v) and abs(v) < _TS_MAX


def valid(b) -> bool:
    """一笔熔断记录成不成形：是字典，八个键的类型都对（设计 §5.1）。任何一项不对就整笔不成形——
    读的一方按「没有熔断」处理，不让半个坏记录把值守拦在门外。"""
    if not isinstance(b, dict):
        return False
    return (isinstance(b.get('session_id'), str) and bool(b['session_id'])
            and isinstance(b.get('reason'), str)
            and type(b.get('fails')) is int and b['fails'] >= 1
            and type(b.get('probe_now')) is bool
            and _num(b.get('since')) and _num(b.get('failed_at')) and _num(b.get('next_probe'))
            and (b.get('probe_sent') is None or _num(b.get('probe_sent'))))


def of(store, dept):
    """某个部门当前有效的熔断记录；没有、不成形返回 None。登记读不出原样抛（OSError／ValueError）：
    闸门那边本来就把「读登记出错」当闸门出错处理，这里不替它吞。"""
    rec = store.doorkeeper_of(dept)
    b = rec.get(KEY) if isinstance(rec, dict) else None
    return b if valid(b) else None


def malformed(store, dept) -> bool:
    """登记里有 breaker 这个键、却不成形：True。页面据此把这个登记文件报进 errors（按没有熔断显示）。"""
    rec = store.doorkeeper_of(dept)
    return isinstance(rec, dict) and rec.get(KEY) is not None and not valid(rec.get(KEY))


def _in_words(seconds: float) -> str:
    """一段时间的人话：不到一分钟「不到 1 分钟」，不到一小时「N 分钟」，再长「N 小时 M 分钟」。
    负数按 0（时钟回拨、手改的记录不该让页面上出现「-3 分钟」）。"""
    s = max(0, int(seconds))
    if s < 60:
        return '不到 1 分钟'
    if s < 3600:
        return '%d 分钟' % (s // 60)
    return '%d 小时 %d 分钟' % (s // 3600, s % 3600 // 60)


def admit(store, dept, sid, ts) -> tuple[str, str]:
    """闸门在熔断期间的裁决（设计 §5.3）。返回 (动作, 原因)：
    - (CONTINUE, '')：没有熔断，或这笔已经作废——照旧往下走 patrol_text；
    - (PROBE, '')：放一条空巡检——不注入、不认领，模型只看到巡检提示原句、回一句 OK；
    - (BLOCK, 原因)：拦下。
    sid 是收到这条巡检的会话：熔断记的 session_id 与它不同，说明登记换了值守会话，这笔作废。
    拦下与放试探都先盖巡检章（last_patrol）——熔断期间巡检提示照样到，wake.patrol_stale 不报失联。
    """
    rec = store.doorkeeper_of(dept)
    b = rec.get(KEY) if isinstance(rec, dict) else None
    if b is None:
        return CONTINUE, ''
    if not valid(b):
        return CONTINUE, ''            # 不成形：当作没有熔断（反目标「误拦」）；页面会把这份登记报进 errors
    if b['session_id'] != sid:
        store.update_harness_doorkeeper(dept, **{KEY: None})       # 换了值守会话：这笔作废
        return CONTINUE, ''
    store.update_harness_doorkeeper(dept, last_patrol=ts)          # 巡检章照盖
    sent = b['probe_sent']
    if sent is not None:
        if ts - sent > PROBE_RESULT_WAIT:
            store.update_harness_doorkeeper(dept, **{KEY: None})   # 试探结果一直没回到日志：日志不可信，别拦
            return CONTINUE, ''
        return BLOCK, IN_FLIGHT_TEXT    # 试探在途：一律拦下，probe_now 原样留着（等结果回来再生效）
    if b['probe_now'] or ts >= b['next_probe']:
        store.update_harness_doorkeeper(dept, **{KEY: dict(b, probe_now=False,
                                                           next_probe=ts + PROBE_INTERVAL, probe_sent=ts)})
        return PROBE, ''
    return BLOCK, ('[link] 值守巡检：值守模型故障，本轮拦下（下次试探在 %s后）。'
                   % _in_words(b['next_probe'] - ts))


def note_failure(store, dept, reason, ts) -> bool:
    """应用日志里值守会话的一轮失败了（turn.failed）。已有有效熔断就记一笔（fails 加一、排下一次
    试探、probe_sent 清空，probe_now 不动）；没有就新开一笔——但要有证据：reason 是这一轮的模型失败
    原句。没有熔断又没有原句就不开（人手动打断那一类不该让值守停 10 分钟）。新开的 session_id 取
    登记里现在的值守会话；记的是别的会话的旧熔断不续，按新的开。
    登记不在、不成形、写不进去都返回 False：这本是给闸门看的附注，不能让路由器这一轮出错。"""
    try:
        rec = store.doorkeeper_of(dept)
    except (OSError, ValueError):
        return False
    if not isinstance(rec, dict):
        return False                    # 登记已经没了（注销、删除）：不凭一条失败造出一个部门
    sid = rec.get('session_id')
    if not isinstance(sid, str) or not sid:
        return False                    # 登记本身不成形：轮不到熔断来管
    old = rec.get(KEY)
    old = old if valid(old) and old['session_id'] == sid else None
    if old is None and not isinstance(reason, str):
        return False                    # 没有熔断、又没有证据：不开
    if old is None:
        new = {'session_id': sid, 'since': ts, 'fails': 1, 'reason': reason, 'failed_at': ts,
               'next_probe': ts + PROBE_FIRST, 'probe_now': False, 'probe_sent': None}
    else:
        new = dict(old, fails=old['fails'] + 1, failed_at=ts, next_probe=ts + PROBE_INTERVAL, probe_sent=None)
        if isinstance(reason, str):
            new['reason'] = reason      # 新的一轮有原句就用新的；没有就留着上一句
    try:
        store.update_harness_doorkeeper(dept, **{KEY: new})
    except (OSError, ValueError):
        return False
    return True


def note_success(store, dept) -> bool:
    """值守会话的一轮成功了（turn.completed）：熔断解除。没有有效熔断、写不进去都返回 False。
    值守会话的回合是串行的，失败之后出现的成功回合只能是试探、或操作者手动聊的一句。"""
    try:
        if of(store, dept) is None:
            return False
        store.update_harness_doorkeeper(dept, **{KEY: None})
    except (OSError, ValueError):
        return False
    return True


def note_model_changed(store, dept) -> bool:
    """值守会话换了模型（session.model.updated）：下一轮巡检就放试探，不等排定的时间。"""
    try:
        b = of(store, dept)
        if b is None or b['probe_now']:
            return False                # 没有熔断，或者已经排上了：不白写一次盘
        store.update_harness_doorkeeper(dept, **{KEY: dict(b, probe_now=True)})
    except (OSError, ValueError):
        return False
    return True


def request_probe(store, dept) -> str:
    """操作者点「刷新」：下一轮巡检就放试探。登记在、熔断有效才改（返回 OK）；登记不在或读不出
    返回 NO_DOORKEEPER；登记在但没有有效熔断返回 NO_BREAKER。写不进去把 OSError／ValueError 抛给
    调用方（页面那头回 500）——操作者点了按钮，不能悄悄当成功。"""
    try:
        rec = store.doorkeeper_of(dept)
    except (OSError, ValueError):
        return NO_DOORKEEPER
    if not isinstance(rec, dict) or not rec:
        return NO_DOORKEEPER
    b = rec.get(KEY)
    if not valid(b):
        return NO_BREAKER
    if not b['probe_now']:
        store.update_harness_doorkeeper(dept, **{KEY: dict(b, probe_now=True)})
    return OK


def view(store, dept, clock_offset=0.0) -> dict | None:
    """给页面看的熔断：FIELDS 那七个键，没有有效熔断返回 None。四个时刻补上 clock_offset
    （本机时钟 − 写记录的那台机器的时钟）：对面部门的熔断是对面时钟写的，页面按本机时钟算相对时间；
    本机部门补差是 0。probe_sent 是 None 时原样是 None。"""
    b = of(store, dept)
    if b is None:
        return None
    out = {}
    for key in FIELDS:
        value = b[key]
        out[key] = value + clock_offset if key in TIMES and value is not None else value
    return out


def summary(b, ts, clock_offset=0.0) -> str:
    """status 那一句的正文（不含「模型故障」四个字与括号）：<原因>，已暂停派活 <多久>，<下次试探何时>。
    b 是有效的熔断记录；clock_offset 同 view。"""
    paused = ts - (b['since'] + clock_offset)
    wait = b['next_probe'] + clock_offset - ts
    if b['probe_now']:
        when = '下一轮巡检就试探'
    elif b['probe_sent'] is not None:
        when = '试探在途'
    else:
        when = '下次试探在 %s后' % _in_words(wait)
    return '%s，已暂停派活 %s，%s' % (b['reason'], _in_words(paused), when)
