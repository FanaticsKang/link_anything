"""applog：ZCode 应用日志（`~/.zcode/cli/log/zcode-<日期>.jsonl`）的增量读取、失败原因映射与"会话是谁"的辨认。

界面要显示"某个 agent 跑不动了"，最可信的原料是应用自己写的日志：里面按 `sessionId` 记着
失败的 `reason`／`statusCode`／`statusMessage`（提供方那句原话），比从外面猜"它好像不干活"确定得多。
本模块三件事都只读：按字节增量 tail 日志、把一条失败记录归一成一句给人看的话、把日志里的
`sessionId` 对回我们自己的 actor（`targets`——它要读 store 的注册表 `agents/` 与本地预登记标记）。
只读，所以不需要事务／锁：调用方每轮跑一次，跨零点换文件、日志被清空，都只是 offset 对不上、重来一遍；
store 那边被人并发改写，最坏也只是这一轮看到旧映射。
"""
import json
import os
import re
from pathlib import Path

from link import dept
from link.ported import read_json, valid_key

# 照 cli.py 的 CONFIG_PATH 写法：优先环境变量（测试与多机场景要指到别处），否则 Windows 用户目录下的 ZCode 日志。
LOG_DIR = Path(os.environ.get('LINK_ZCODE_LOG_DIR') or
               (Path(os.environ.get('USERPROFILE') or Path.home()) / '.zcode' / 'cli' / 'log'))
REASON_MAX = 200                # 原因截断长度：提供方原话可能很长，页面上只留一行能读完的一截
LOG_NAME_FMT = 'zcode-%s.jsonl'  # %s 是 %Y-%m-%d：应用一天换一个文件，读的时候要同时看昨天

_FAILED_EVENT = 'model.request.failed'      # 只有它带 reason／statusCode／statusMessage；turn.failed 不带原因，归别的任务管
_QUOTA_PREFIX = '套餐／额度用尽：'
_AUTH_PREFIX = '凭据或权限被拒：'
_AUTH_REASONS = ('auth', 'forbidden', 'unauthorized', 'authentication')
# C0／DEL／C1 控制字符：提供方那句话里可能有换行、制表符，甚至在复制时混进来的转义字符。
# 页面是一行显示，留着它们会把行撑破，所以统一清掉（不是转义，是删掉）。
_CTRL_RE = re.compile(r'[\x00-\x1f\x7f-\x9f]')


def read_new(path: Path, offset: int) -> tuple[list[dict], int]:
    """从 `path` 的 `offset` 字节处读到 EOF，返回 `(新记录, 新 offset)`。

    只消费到最后一个换行符为止：进程正在写的那半行不算已消费，下次接着读——否则半行会被当成
    坏行丢掉，这条失败就永远看不到了。文件不在、或比 `offset` 短（被清空／轮转）时从 0 重来：
    重复读一遍旧记录也强过漏掉。
    读不出、不是 JSON、不是对象的行一律跳过并继续——一条坏记录不能把整轮观察拖垮（仓库通用纪律）。
    """
    try:
        size = path.stat().st_size
    except OSError:
        return [], 0                    # 文件还没生成／刚被删：从 0 算起，等下一轮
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
    if not isinstance(rec, dict) or rec.get('event') != _FAILED_EVENT:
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
        return '套餐／额度用尽（HTTP %d）' % (code if code is not None else 429)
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
