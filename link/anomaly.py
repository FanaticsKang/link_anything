"""anomaly：部门账——"某个 agent／请求跑不动了"这件事落在值守登记里的一本账，以及读它时决定哪些还活着。

界面要显示异常，得先有个地方把观察到的失败记下来。账挂在某部门的值守登记
`doorkeepers/<部门 ID>.json` 的 `failed` 映射里，不另建目录、更不写 `requests/`：
- 值守登记本来就"按部门一份"、随现有同步路径在本机与中心之间来回，写它不用新的搬运；
- `requests/` 写不得：`store.update_request` 只认 harness 类、只找 `pending/`，而 `claimed/`
  在同步表里是"对面是正本、中心只收"——写进去不是抛错就是被覆盖。

写账只走 `store.update_harness_doorkeeper`（持锁读改写、只动 `failed` 这一个键），因此与值守
自己的登记互不打架。**没有清除者**：条目只在读的时候被过滤掉（过期、agent 又动了、请求没了），
写账时顺手丢掉已过期的，把文件体积按住。

坏记录一律跳过继续：手改坏的、写一半的、类型不对的账，只能让这一条不显示，不能把整轮观察或
整个页面拖垮（仓库通用纪律）。本模块不自己写目录，只借 store 的锁与文件原语。
"""
import math

from link import dept
from link.ported import read_json

# 账最长存活：抄 transfer.FAILED_TTL 的量级（一天）。超过它再显示只会误导——盘上也没有更早
# 的证据能佐证，而且应用日志自己也只留六七天。
ANOMALY_TTL = 86400.0

# 可用时刻的量级上限（秒）：1e15 秒≈三千万年，比这大的数看着像数字、其实不是时刻，而拿它去相减
# 还会抛 OverflowError。同一个上限定在 link/ui.py::_time_or_none，两处的是同一条规矩。
_TS_MAX = 1e15

_KINDS = ('agent', 'request')   # 账里那笔失败是记在谁头上：联系人（agent 名）／进行中的请求（编号）


def dept_of(rec: dict) -> str:
    """一条记录（agent 或请求，都带 `harness`／`machine`）→ 部门 ID。

    部门 ID 的算法只有一份（`link/dept.py`）：本机就是 harness 名，对面是 `<机器>__<harness>`。
    调用方一律用它求部门，别手写 `'zcode'`——本机与对外的算法一旦分叉，账就会落到另一个部门名下。
    """
    return dept.dept_of_record(rec)


def record(store, dept: str, key: str, kind: str, source: str, reason: str, ts: float) -> None:
    """往 `dept` 的账里记一笔：`key`（agent 名／请求编号）在 `ts` 时刻因为 `reason` 跑不动了。

    没有这个部门的登记就**什么都不写**——不能凭一条失败造出一个部门（部门由值守登记代表，
    这里只是给已有部门添一笔附注）。同一场故障会重试很多次、每次 `reason` 都一样：只保留第一笔
    的 `ts`，让页面上的"从什么时候开始"是故障的起点，而不是最后一次重试。换了个 `reason` 说明
    是新情况，整条覆盖。写的时候顺手 `_prune` 掉已过期的条目。
    登记文件读不出（手改坏／写一半）时静默返回：这笔账是给页面看的附注，写不进去也不该让路由器
    这一轮出错。
    """
    if not _is_num(ts):
        return                          # 时刻不成形（NaN／巨大整数）：不落盘——见 _is_num 的说明
    try:
        rec = store.doorkeeper_of(dept)
    except (OSError, ValueError):
        return
    if rec is None:
        return
    failed = _prune(store, rec.get('failed'), ts)
    old = failed.get(key)
    if not (isinstance(old, dict) and old.get('reason') == reason):
        failed[key] = {'kind': kind, 'source': source, 'reason': reason, 'ts': ts}
    try:
        store.update_harness_doorkeeper(dept, failed=failed)
    except (OSError, ValueError):
        return


def detect(store, ts: float) -> dict[str, dict[str, dict]]:
    """现在的账：`{'agent': {名字: 条目}, 'request': {编号: 条目}}`，条目是
    `{'text', 'ts', 'kind', 'source'}`——`text` 就是给页面看的那句原因。

    读的是每个部门值守登记里的 `failed`（坏记录跳过继续），读的时候才决定一条账还活不活着：
    - 过期（`ts` 起已超过 ANOMALY_TTL）；
    - agent 类，且那个 agent 在条目之后有过工具活动；
    - request 类，且那条编号从 `requests/` 里消失了（注册成功、被取消，或本来就没这条）。
    同一个 key 出现在两个部门的账里（比如它换过部门）时，留 `ts` 新的那条。
    两个键永远都在，没有就是空字典——调用方不必再判 None。
    """
    out = {'agent': {}, 'request': {}}
    if not store.doorkeepers_dir.is_dir():
        return out
    # 与 applog._markers 同节奏：排序 glob、逐文件兜住坏记录、非 dict 跳过。一份被截断／被锁住／
    # 手改坏的登记只能少报它自己那几条，不能把整份账拖垮。
    for f in sorted(store.doorkeepers_dir.glob('*.json')):
        try:
            rec = read_json(f)
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        failed = rec.get('failed')
        if not isinstance(failed, dict):
            continue                # 没有账、或账被手改成别的类型：这份登记就没有可报的条目
        for key, entry in failed.items():
            item = _live(store, key, entry, ts)
            if item is None:
                continue
            kind = item['kind']
            old = out[kind].get(key)
            if old is not None and old['ts'] >= item['ts']:
                continue            # 同一个 key 在两份登记里：留 ts 新的那条
            out[kind][key] = item
    return out


def _prune(store, failed, ts: float) -> dict:
    """写账时顺手的清扫：`failed` → 还值得留着的条目。

    丢两样：`ts` 起超过 ANOMALY_TTL 的（太旧），以及 agent 类里那个 agent 在条目之后又有过工具
    活动的（它其实在干活，这条账是误报）。agent 记录读不到就留着——读侧还会再过滤一次，这里宁可
    多留，别把可能还有效的账删掉。
    不是 dict 的 `failed`（手改过）按空处理：写回一个干净的映射，比抛出去强。
    """
    if not isinstance(failed, dict):
        return {}
    out = {}
    for key, entry in failed.items():
        if not isinstance(entry, dict):
            continue                # 手改坏的一条：不留，写回去的是本干净的账
        ets = entry.get('ts')
        if not _is_num(ets):
            continue                # 没有可用时刻的条目读侧也用不了（判不了过期）
        if ts - ets > ANOMALY_TTL:
            continue
        if entry.get('kind') == 'agent' and _agent_moved(store, key, ets):
            continue
        out[key] = entry
    return out


def _live(store, key: str, entry, ts: float) -> dict | None:
    """一条账 → 还活着的展示条目，或 None（过期／已清除／不成形）。判据见 `detect` 的说明。"""
    if not isinstance(entry, dict):
        return None
    kind, reason, ets = entry.get('kind'), entry.get('reason'), entry.get('ts')
    if kind not in _KINDS or not isinstance(reason, str) or not _is_num(ets):
        return None                 # 类型不对的条目：页面用不了这一条，跳过
    if ts - ets > ANOMALY_TTL:
        return None
    if kind == 'agent' and _agent_moved(store, key, ets):
        return None
    if kind == 'request':
        try:
            alive = store.request_any(key)
        except (OSError, ValueError):
            alive = None            # 读不出按"找不到"：账跟着不显示，比把坏记录抛出去强
        if alive is None:
            return None
    source = entry.get('source')
    return {'text': reason, 'ts': ets, 'kind': kind,
            'source': source if isinstance(source, str) else ''}


def _is_num(v) -> bool:
    """是不是可用的时刻：数值、有限、量级不离谱，且不是布尔（布尔不算时刻，页面那边 `_time_or_none` 也是这条）。

    要比原来多挡两样：
    - 非有限值（NaN／Infinity）看着像数字，其实两处都真的坏事——TTL 判不掉它（`nan > ANOMALY_TTL`
      为假、`ts - inf` 又是负的），这种条目永不过期；而且它会一路走到页面的序列化上，那边是
      `allow_nan=False` 发严格 JSON，抛出来就是整页 500。写侧还会把它写成裸 `NaN` 落盘、随同步
      跑到对面，所以 `record` 也用这条判据挡住。
    - 量级：一个手改出来的 400 位整数是合法 JSON、也确实是 int，却会在 `ts - ets` 那次相减里抛
      OverflowError——整本账那一轮全被隐藏（读侧的兜底接得住，但一个坏条目不该连累同一本账里的
      其它条目）。上限取 `1e15` 秒（约三千万年），与 `link/ui.py::_time_or_none` 同一根线。

    有限性只对 float 问（`math.isfinite`）：int 不可能是 NaN／Infinity，而拿一个手改出来的超大整数
    去问 isfinite，反而在转换时抛 OverflowError——一条坏账不该让整本账读不出来。量级比较是
    Python 的精确 int／float 比较，不会先转成 float，所以 400 位整数在这里不会溢出。
    `type(v) is` 而不是 `isinstance`：布尔是 int 的子类，`type(True) is int` 为假，正好不用再单判一次。
    """
    if not (type(v) is int or (type(v) is float and math.isfinite(v))):
        return False
    return abs(v) < _TS_MAX


def _agent_moved(store, name: str, ts: float) -> bool:
    """那个 agent 在 `ts` 之后有过工具活动吗——有过就说明它不是跑不动，这条账该清了。

    只看 `last_tool`（只在 PostToolUse 写）：`last_seen`／`last_poll` 在拿到提示那一刻就更新，
    模型还没跑，静默死亡时它们恰恰是新鲜的——用它们判会把真正的故障当成"它还在动"。
    记录读不到（不在、读不出、不成形）一律按"没动"：宁可留着让读侧兜底，也别在这里误删。
    """
    try:
        rec = store.agent(name)
    except (OSError, ValueError):
        return False
    if not isinstance(rec, dict):
        return False
    last = rec.get('last_tool')
    return _is_num(last) and last > ts
