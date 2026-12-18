"""applog：ZCode 应用日志（`~/.zcode/cli/log/zcode-<日期>.jsonl`）的增量读取、失败原因映射与"会话是谁"的辨认。

界面要显示"某个 agent 跑不动了"，最可信的原料是应用自己写的日志：里面按 `sessionId` 记着
失败的 `reason`／`statusCode`／`statusMessage`（提供方那句原话），比从外面猜"它好像不干活"确定得多。
本模块四件事：按字节增量 tail 日志（`read_new`）、把一条失败记录归一成一句给人看的话（`reason_text`）、
把日志里的 `sessionId` 对回我们自己的 actor（`targets`——它要读 store 的注册表 `agents/` 与本地预登记标记），
以及扫一轮把认出来的失败记进部门账（`scan`）。日志本身只读；写账一律转交 `anomaly.record`（借 store 的锁），
所以这里没有自己的事务／锁：调用方每轮跑一次，跨零点换文件、日志被清空，都只是 offset 对不上、重来一遍；
store 那边被人并发改写，最坏也只是这一轮看到旧映射。
"""
import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from link import anomaly, breaker, dept
from link.ported import read_json, valid_key, write_json

# 照 cli.py 的 CONFIG_PATH 写法：优先环境变量（测试与多机场景要指到别处），否则 Windows 用户目录下的 ZCode 日志。
LOG_DIR = Path(os.environ.get('LINK_ZCODE_LOG_DIR') or
               (Path(os.environ.get('USERPROFILE') or Path.home()) / '.zcode' / 'cli' / 'log'))
REASON_MAX = 200                # 原因截断长度：提供方原话可能很长，页面上只留一行能读完的一截
LOG_NAME_FMT = 'zcode-%s.jsonl'  # %s 是 %Y-%m-%d：应用一天换一个文件，读的时候要同时看昨天
# 已消费字节的游标文件（`{日志文件名: 字节数}`），放数据根：跨重启接着读，日志里的老失败不重记
OFFSETS_NAME = 'applog.state.json'

# 只有这两个事件带 reason／statusCode／statusMessage（spec §5.1 并列的两类：请求失败与网络失败，
# 映射同一套；同一场故障两者常常成对出现，`scan` 的 `(kind, key, 文本)` 去重会把它们并成一笔）。
# turn.failed 不带原因，归别的任务管。
_FAILED_EVENTS = ('model.request.failed', 'model.network.failed')
_QUOTA_PREFIX = '套餐／额度用尽：'
_AUTH_PREFIX = '凭据或权限被拒：'
_AUTH_REASONS = ('auth', 'forbidden', 'unauthorized', 'authentication')
# C0／DEL／C1 控制字符：提供方那句话里可能有换行、制表符，甚至在复制时混进来的转义字符。
# 页面是一行显示，留着它们会把行撑破，所以统一清掉（不是转义，是删掉）。
_CTRL_RE = re.compile(r'[\x00-\x1f\x7f-\x9f]')


def read_new(path: Path, offset: int) -> tuple[list[dict], int | None]:
    """从 `path` 的 `offset` 字节处读到 EOF，返回 `(新记录, 新 offset)`。

    只消费到最后一个换行符为止：进程正在写的那半行不算已消费，下次接着读——否则半行会被当成
    坏行丢掉，这条失败就永远看不到了。文件比 `offset` 短（被清空／轮转）时从 0 重来：
    重复读一遍旧记录也强过漏掉。
    读不出、不是 JSON、不是对象的行一律跳过并继续——一条坏记录不能把整轮观察拖垮（仓库通用纪律）。

    尺寸读不出来（文件不在、刚被删、被锁住、被占）时返回 `([], None)`：这一刻给不出可信的游标，
    调用方必须**保留原来那份**，别把 None 当 0 落盘。归零的代价是下一轮从头重读整份（实测 0.82 秒、
    224 MB 常驻），对"昨天"那份更是废掉"首见从末尾读"的规矩——最多 24 小时前的旧失败会被重新
    记成活异常。
    """
    try:
        size = path.stat().st_size
    except OSError:
        return [], None                 # 尺寸读不出：游标无可信值，留给调用方原有的那份
    if offset < 0 or size < offset:
        offset = 0                      # 负 offset 是调用方的错，重来比抛出去强
    try:
        with open(path, 'rb') as f:     # 按字节读：日志是追加写的，字节偏移才是稳的
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    end = data.rfind(b'\n')
    if end < 0:
        return [], offset               # 尾部没有完整的一行，一个字节都不消费
    consumed = end + 1
    recs = []
    for raw in data[:consumed].split(b'\n'):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            continue                    # 解不成 UTF-8／不是 JSON：跳过
        if isinstance(obj, dict):
            recs.append(obj)            # 非对象的 JSON 行不是日志记录，收了只会让下游崩
    return recs, offset + consumed


def reason_text(rec: dict) -> str | None:
    """一条日志记录 → 页面上那句话；不该报的（人自己打断／别的会话事件）返回 None。

    分类词是给读者省事的：看到"套餐／额度用尽"就知道不是自己代码坏了。所以按 reason／statusCode
    归到最贴近的那一句，`statusMessage` 照抄提供方原话——转述会丢信息，而排查的人正需要原话。
    """
    if not isinstance(rec, dict) or rec.get('event') not in _FAILED_EVENTS:
        return None
    ctx = rec.get('context')
    if not isinstance(ctx, dict):
        ctx = {}
    reason = ctx.get('reason')
    if reason == 'cancelled':
        return None                     # 人手动打断／换模型，不是异常
    code = ctx.get('statusCode')
    if not isinstance(code, int) or isinstance(code, bool):
        code = None
    msg = _clean(ctx.get('statusMessage'))
    if reason == 'rate_limited' or code == 429:
        if msg:
            return _QUOTA_PREFIX + msg
        if code is not None:
            return '套餐／额度用尽（HTTP %d）' % code
        return '套餐／额度用尽'         # 日志里连码都没有：只报分类词，别硬造一个 429 出来
    if code in (401, 403) or reason in _AUTH_REASONS:
        if msg:
            return _AUTH_PREFIX + msg
        if code is not None:
            return '凭据或权限被拒（HTTP %d）' % code
        return '凭据或权限被拒'
    head = reason if isinstance(reason, str) and reason else '模型请求失败'  # 兜底：日志里 reason 缺了也得是句人话
    if code is not None:
        head += '（HTTP %d）' % code
    if msg:
        return head + '：' + msg
    return head                         # 没有原文就省掉冒号后半段，别留个空冒号


def _clean(raw) -> str:
    """`statusMessage` → 能放进一行的原文：去控制字符、去首尾空白，超长截到 REASON_MAX（截断加 …）。"""
    if not isinstance(raw, str):
        return ''                       # 字段类型不对就当没有原文，别让下游拿 int 去做字符串运算
    msg = _CTRL_RE.sub('', raw).strip()
    if len(msg) > REASON_MAX:
        msg = msg[:REASON_MAX - 1] + '…'    # 省略号算在 REASON_MAX 里：分类前缀已经另计，整句不封顶
    return msg


# ---- 会话 → agent／请求：日志里的 sessionId 是应用给的，得换回我们自己的名字 ----

def preagents_dir(store) -> Path:
    """预登记标记目录（`preagents/`）：标记由 cli 侧写（link/cli.py 的 `_preagents_dir`），
    本模块只读。路径字面在这边再写一份，是为了 applog 不反向 import cli——一个读日志的模块
    不该把 cli 的重依赖链（router、wake 等）拖进来。"""
    return store.root / 'preagents'


def targets(store, machine: str) -> dict[str, tuple[str, str]]:
    """会话 ID → 我们自己的 actor：`('agent', 名字)` 或 `('request', 请求编号)`。

    界面要显示"某条会话跑不动了"，先得知道它是谁。只有两种可能：已注册的 agent（会话 ID 落了库），
    或者建它的请求还挂着、新会话刚念完开场白还没注册——后者靠预登记标记里的请求编号认出来
    （标记是 cli 侧写的，见 `link/cli.py::_pre_register`）。

    只认 `machine` 这台机器上的 actor（本机 `''` 与 `'local'` 同义，比机器名走 `dept.norm_machine`）：
    日志是本机应用写的，别把对面机器上会话的故障算到本机头上。
    只回确定的映射：标记缺编号、编号已销账、记录读不出，一律不报——猜错了比不显示更糟。
    坏文件名／坏标记／坏 agent 记录一律跳过并继续：一条坏记录不能把整轮观察拖垮（仓库通用纪律）。
    """
    want = dept.norm_machine(machine)
    out = {}
    # 这里直接扫 agents/ 而不用 store.list_agents()：那一个是裸推导（read_json 读不出就抛），
    # 一份被截断／被锁住／手改坏的记录会让 targets 整个抛出去，把调用方这一轮观察全拖垮。
    # 纪律与 _markers 一致：坏文件跳过，继续下一个。
    if store.agents_dir.is_dir():
        for f in sorted(store.agents_dir.glob('*.json')):
            try:
                rec = read_json(f)
            except (OSError, ValueError):
                continue                # 读不出（被占着、写一半、解不成 UTF-8、不是 JSON）：跳过
            if not isinstance(rec, dict):
                continue                # JSON 是数组／字符串（手改过）：没法当记录用
            sid, name = rec.get('session_id'), rec.get('name')
            if not (isinstance(sid, str) and valid_key(sid) and isinstance(name, str) and name):
                continue                # 拼不出可用映射的记录：跳过
            if dept.norm_machine(rec.get('machine')) != want:
                continue
            out[sid] = ('agent', name)
    for sid, request in _markers(store):
        if sid in out:
            continue                    # 注册成功后旧标记还在：agent 的映射说了算，别退回请求
        if store.request_any(request) is None:
            continue                    # 请求已销账（注册完成／取消）：这条会话不再是它的
        out[sid] = ('request', request)
    return out


def _markers(store) -> list[tuple[str, str]]:
    """预登记标记目录 → `[(会话 ID, 请求编号)]`：文件名是会话 ID，记录里的 `request` 是编号。

    没有 `request` 字段的标记（升级前写的旧文件）、字段类型不对的、读不出的、JSON 不是对象的
    一律跳过——那些标记本来就代表"不知道对应哪条请求"，编不出来。
    """
    d = preagents_dir(store)
    out = []
    if not d.is_dir():
        return out                      # 目录还没建（没人开过新会话）：没有标记可看
    for f in sorted(d.glob('*.json')):
        sid = f.stem
        if not valid_key(sid):
            continue                    # 文件名不是合法会话 ID：映射出来也指向不存在的会话
        try:
            rec = read_json(f)
        except (OSError, ValueError):
            continue                    # 读不出（被占着、写一半、不是 JSON）：跳过
        if not isinstance(rec, dict):
            continue
        request = rec.get('request')
        if isinstance(request, str) and request:
            out.append((sid, request))
    return out


# ---- 扫一轮：把日志里认出来的失败记进部门账（路由器每轮跑一次） ----

def scan(store, ts: float, log_dir: Path | None = None) -> int:
    """扫一遍应用日志，把本机上 agent／创建请求的失败记进账；返回写了几笔，不因坏文件抛出去。

    读今天与昨天两份（先昨天后今天，见 `_day_files`）：应用一天换一个文件，跨零点时昨天那份
    还在写尾巴、今天那份刚开张。`ts` 是调用方（路由器）的此刻，只用于"账里的东西还活不活着"
    的比较；文件名一律取真实时钟——测试传假时刻，文件名也还是真今天。

    同一场故障会重试很多次、每次原因一样：靠两层去重压成一笔——盘上已有的账（`anomaly.detect`，
    上一轮或别的机器报的）与本次扫描自己记下的 `seen`。去重键是 `(kind, key, 原因文本)`：换了原因
    说明是新情况，照记。

    目标是"谁"由 `targets` 给（注册过的 agent，或建它的请求）；再回盘上读一次那条记录取部门
    （`anomaly.dept_of`）——记录已经没了（注销、取消、注册完成）就跳过：编不出部门，宁可不报。

    逐条记账包在 `try/except Exception` 里、游标在 `finally` 里无条件落盘：任何一条记录记不上
    （账那边抛了、竞态），代价只能是"丢这一条"，绝不能是"游标卡住、此后每轮白扫"。`except
    Exception` 兜的是这一条记录，不是整轮；`KeyboardInterrupt` 那类照旧往外走。
    """
    log_dir = LOG_DIR if log_dir is None else Path(log_dir)
    names = _day_files()
    offsets = _read_offsets(store)
    recs = []
    for name in names:
        path = log_dir / name
        got, off = read_new(path, _offset_for(offsets, name, path, names[-1]))
        recs += got                     # 坏行由 read_new 跳过：一条坏记录不能把整轮观察拖垮
        if off is not None:
            offsets[name] = off         # stat 不了的那一份不动游标（见 read_new）：归零＝下一轮重读整份

    # 日志是本机应用写的，只认本机 actor：本机的身份写法是 'local'（装成对面才有 machine.json，
    # 见 cli 的 enqueue_reg 与 ui 快照，两边归一同一份规矩）。不用 ops.this_machine()——那是操作系统
    # 的主机名，只当显示名用，从不落进 agent 记录，拿它比会一个都匹配不上。
    tgt = targets(store, store.machine_token() or dept.LOCAL)
    reported = anomaly.detect(store, ts)        # 已经报过的底：同一场故障的重试不再记第二笔
    seen = set()
    count = 0
    try:
        for rec in recs:
            try:
                sid = rec.get('sessionId')
                text = reason_text(rec)
                if text is None or not isinstance(sid, str):
                    continue            # 不是失败事件（人自己打断、别的会话事件）或没有会话 ID
                target = tgt.get(sid)
                if target is None:
                    continue            # 不是我们自己人的会话（别的机器、别的工具）：不记
                kind, key = target
                try:
                    trec = store.agent(key) if kind == 'agent' else store.request_any(key)
                except (OSError, ValueError):
                    continue            # 记录读不出（手改坏、写一半）：认不出部门，跳过
                if not isinstance(trec, dict):
                    continue            # 目标已经销账（注销、取消、注册完成）：跳过
                if (kind, key, text) in seen:
                    continue            # 本次扫描里刚记过：同一场故障的十几次重试只算一笔
                was = reported[kind].get(key)
                if isinstance(was, dict) and was.get('text') == text:
                    continue            # 账里已经有同 key 同原因：那笔还活着，不再记
                anomaly.record(store, anomaly.dept_of(trec), key, kind, 'applog', text,
                               _record_ts(rec, ts))
                seen.add((kind, key, text))
                count += 1
            except Exception:
                continue                # 这一条没记上：丢它一条，别让游标也跟着卡住（见 docstring）
        # 熔断：本机值守会话自己的回合结果（同一条游标、同一批记录）。放在记账之后——它出任何错都不能
        # 让前面的账少记；改了几笔也不计进返回值（那是账的笔数，路由器与测试都按它核对）
        _watch_doorkeeper(store, recs, ts)
    finally:
        try:
            write_json(store.root / OFFSETS_NAME, offsets)   # 无论怎么退出都落游标：写不进去下一轮重读
        except OSError:
            pass
    return count


def _watch_doorkeeper(store, recs: list[dict], ts: float) -> int:
    """这一批新记录里，本机值守会话自己的回合结果交给熔断（link.breaker）。返回改了几笔熔断记录。

    只认本机登记的值守会话（list_doorkeepers 里 machine 是本机的那些）——本机应用日志里只会出现本机
    session，对面部门的会话 ID 不进这张表。四种记录：
    - model.request.failed／model.network.failed 带原因原句：记在 (会话, queryId) 上，只在本批内有效；
    - turn.failed：breaker.note_failure。已有熔断照记；没有熔断要有同一 queryId 的原句才开——人手动
      打断那一类不该让值守停 10 分钟。原句与 turn.failed 被扫描恰好隔开时这一场不开，下一场照开；
    - turn.completed：breaker.note_success（值守会话的回合是串行的，失败之后出现的成功回合就是试探
      成功了，或操作者手动聊了一句）；
    - session.model.updated：breaker.note_model_changed（换了模型，下一轮巡检就试）。
    单条记录出错只丢这一条：一条坏记录不能拖垮整轮扫描（仓库通用纪律）。"""
    local = {}
    for rec in store.list_doorkeepers():
        if rec.get('machine') == dept.LOCAL and isinstance(rec.get('session_id'), str):
            local[rec['session_id']] = dept.dept_id(rec['machine'], rec['harness'])
    reasons = {}
    changed = 0
    for rec in recs:
        try:
            sid = rec.get('sessionId')
            if not isinstance(sid, str) or sid not in local:
                continue
            event = rec.get('event')
            ctx = rec.get('context')
            qid = ctx.get('queryId') if isinstance(ctx, dict) else None
            if event in _FAILED_EVENTS:
                text = reason_text(rec)
                if text is not None and isinstance(qid, str):
                    reasons[(sid, qid)] = text
            elif event == 'turn.failed':
                changed += breaker.note_failure(store, local[sid], reasons.get((sid, qid)),
                                                _record_ts(rec, ts))
            elif event == 'turn.completed':
                changed += breaker.note_success(store, local[sid])
            elif event == 'session.model.updated':
                changed += breaker.note_model_changed(store, local[sid])
        except Exception:
            continue                # 这一条没记上：丢它一条，不让后面的记录跟着漏掉
    return changed


def _day_files() -> list[str]:
    """今天与昨天两份日志的文件名（先昨天后今天）。日期取真实时钟，不取调用方传的 `ts`。

    昨天先读是为了同一场故障跨零点延续时，账上留的是故障起点那笔（`anomaly.record` 只有
    同原因才保留更早的时刻）；今天那份首次见到从 0 读（安装前当天早些时候的失败也算），
    昨天那份首次见到从末尾读（不翻旧账）。
    """
    today = date.today()
    return [LOG_NAME_FMT % (today - timedelta(days=1)).isoformat(),
            LOG_NAME_FMT % today.isoformat()]


def _read_offsets(store) -> dict:
    """游标文件 → `{日志文件名: 已消费字节}`。没有、坏 JSON、不是对象（手改坏、写一半）一律当空：
    从头算起比抛出去强，大不了重复读一遍旧记录（账那边还有一层去重兜着）。
    """
    try:
        rec = read_json(store.root / OFFSETS_NAME)
    except (OSError, ValueError):
        return {}
    return rec if isinstance(rec, dict) else {}


def _offset_for(offsets: dict, name: str, path: Path, today: str) -> int:
    """这份日志从哪个字节开始读：游标里有（且是合法非负整数）就接着读；首次见到时，
    `today` 那份（`_day_files` 的第二个）从 0 读，更早的从文件末尾读——不翻旧账。
    """
    off = offsets.get(name)
    if isinstance(off, int) and not isinstance(off, bool) and off >= 0:
        return off                      # 上一轮读到哪儿，接着读（跨重启也算：游标在盘上）
    if name == today:
        return 0
    try:
        return path.stat().st_size
    except OSError:
        return 0                        # 文件不在：没账可翻，等它出现


def _record_ts(rec: dict, fallback: float) -> float:
    """这笔账的时刻：用日志记录自己的 `timestamp`（ISO UTC，如 `2026-12-14T06:39:16.743Z`）——
    页面上"从什么时候开始跑不动"要按真时刻显示；解不出时刻（字段缺了、手改坏）退回 `fallback`。

    兜 `OSError`／`OverflowError` 是为了 Windows：naive（不带时区）且早于 1970 的值会让
    `timestamp()` 走本地 mktime 抛 OSError，年份离谱的值也可能溢出。真日志都带 `Z`＝aware，
    走不到那儿，但一行手改／截断的坏行不该让这一条记不上。
    """
    raw = rec.get('timestamp')
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw).timestamp()
        except (ValueError, OSError, OverflowError):
            return fallback
    return fallback
