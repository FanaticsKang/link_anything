"""bridgegw：WorkBuddy 模型网关——协议纯函数区（设计 §6.9/§6.10/§6.11/§6.16）
＋ Gateway HTTP 线程与 ask 回路（§5/§6.2/§6.4/§6.17，Task 8 的 serve 挂载用）。

ZCode 把网关当 anthropic-messages 供应商用（spike 实测，spec §3 事实 3-7）：POST
{baseUrl}/v1/messages（baseUrl 形如 http://127.0.0.1:8765/api，路径即
/api/v1/messages），body 是 {model, max_tokens, metadata{user_id}, system[块],
messages[{role, content[块]}], stream, tools, tool_choice, thinking}，头
x-zcode-query-source 分三种——main_turn（主回合，SSE，唯一允许转发的）、
session_title（首回合完成后的起标题请求，非流式，本地答）、project_memory_extract
（每回合完成后的记忆提取，非流式，本地跳过）。纯函数先把协议形状钉死；Gateway
那层薄成胶水：分流调 classify、应答调 local_title/answer_events/json_response、
转发的 body 用 build_body＋compact_ctx 编码、超限过 fit_body 预算。

规矩逐条对应设计：①允许清单（§6.16）只认 main_turn，其余（含头缺失的 None）一律
local——后台调用（记忆提取每回合都来、起标题每会话一次、将来的摘要类）不得污染
WorkBuddy 话题、不得占用串行队列，未知来源默认拒绝；②user 消息文本剥
<system-reminder> 块再作为 q 转发（§6.10，首条 user 可含 23k 环境注入；「剥净」＝
删块再去首尾空白，剥完为空的按空问题错误文本直接回，不打扰 WorkBuddy）；③
session_title 取问题前 30 字回 {"title": …}（§6.9——spike 实测纯文本也会被直接
用作标题，按请求自带契约回 JSON 只是更稳）；④答案一次交付的六事件 SSE（§6.11）
与非流式整段 JSON 两种形态都被客户端原生接受，等待期每 GW_PING_INTERVAL 秒一帧
ping 保活（170 秒生产形态已证）；⑤compact_ctx 把除当前问外的历史压成 '用户：…
\\n助手：…'（降级新建话题时补上下文用，§6.5），三上限（轮数/每轮/总量）保住
ask body 不随全量历史膨胀——每轮重发的 anthropic 请求 body 实测可到 201KB，
不压就爆；⑥队列不抄近路（§6.2）：网关以 workbuddy-gw 的 link 身份发 ask
（start_ask/wait_answers 进程内直调）、桥 answer 入队，全部复用既有路由；
⑦失败要响（§6.7）：答案文本原样透传——夹在 answer 里的 ERR_*、问不到的代答、
挂等超时文本都照发；⑧停止收尾（§6.17）：置停止事件，serve 循环 ≤0.3 秒自查
收尾、在途请求尽力回「桥正在停止」。鉴权 v1 不校验（仅绑 127.0.0.1，§6.16）。
fit_body 是压缩之后的第二道闸：compact_ctx 只保形状不保硬限——多轮长问或换行
密集的历史（JSON 转义 \\n 翻倍）编码后仍可能超 ask 通道的 MAX_BODY（§6.13 钉死
不许动），超了就在网关侧先砍 ctx 保 q 完整、q 自己超才截 q 带标记，截断记一行
日志——不预算的话 store 会把超长 JSON 无脑截到 MAX_BODY，截完不再是合法 JSON，
桥侧 parse_ask_body 认不出协议、整块垃圾当问题打给 WorkBuddy。
"""
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from link import ask
from link.bridge import (BRIDGE_HARNESS, CAP_NAME, GW_HARNESS, GW_SID,
                         run_cli, startup_service)
from link.store import MAX_BODY

LOCAL_MINIMAL = '（桥接会话的后台调用，本地跳过）'   # 后台来源的本地占位答案（§6.16）
REMINDER_RE = re.compile(r'<system-reminder>.*?</system-reminder>', re.S)


def classify(query_source) -> str:
    """允许清单（§6.16）：x-zcode-query-source 头值 → 三分类。'main_turn'→'turn'
    （主回合，唯一允许转发进队列的）；'session_title'→'title'（本地起标题）；
    其余一切（含头缺失的 None、project_memory_extract、未知来源、空串）→'local'
    （本地占位跳过，绝不转发）。只看值不看内容——后台调用宁可错杀不可放行。"""
    if query_source == 'main_turn':
        return 'turn'
    if query_source == 'session_title':
        return 'title'
    return 'local'


def latest_user_text(payload: dict) -> str:
    """请求 messages 里最后一条 role=='user' 的 content 文本（当前问）：content 块
    数组取 type=='text' 的 text 逐块拼接（tool_result 等非文本块忽略——取问只关心
    文字）；纯字符串 content 当文本本身（anthropic 允许的另一种形状）。没有 user
    消息、messages 缺失或形状怪 → ''。注意返回值带着 <system-reminder> 原文——
    剥离是调用侧显式过 strip_reminders，取问与剥净两步分开、各自可测。"""
    msgs = payload.get('messages') if isinstance(payload, dict) else None
    if not isinstance(msgs, list):
        return ''
    for msg in reversed(msgs):
        if isinstance(msg, dict) and msg.get('role') == 'user':
            return _text_of(msg.get('content'))
    return ''


def strip_reminders(text: str) -> str:
    """剥净 <system-reminder>…</system-reminder> 块（re.S 非贪婪，跨行块也吃）再去
    首尾空白。剥净＝剥完就是干净的问题文本：纯 reminder 消息剥完是空串（调用侧按
    「空问题」错误文本回，§6.10）；块前后的正文保留、正文之间的换行不动。非字符串
    输入当空串——网关线程不该为形状怪的请求冒异常。"""
    if not isinstance(text, str):
        return ''
    return REMINDER_RE.sub('', text).strip()


def local_title(question: str) -> str:
    """session_title 的本地应答（§6.9）：问题（调用侧先剥净）前 30 字，按请求自带
    契约回 {"title": …} 文本——spike 实测纯文本也会被客户端直接当标题用，JSON
    形状只是更稳。ensure_ascii=False，中文原样。"""
    return json.dumps({'title': question[:30]}, ensure_ascii=False)


def build_body(conv: str, q: str, ctx: str) -> str:
    """主回合转发的 ask body（§6.12）：JSON {conv: x-session-id 会话 ID, q: 剥净的
    问题, ctx: 压缩历史（可空）}。与网络面旧语义共用一个解析口（桥侧
    parse_ask_body），这里只管编码成串；ensure_ascii=False，中文原样。"""
    return json.dumps({'conv': conv, 'q': q, 'ctx': ctx}, ensure_ascii=False)


# 截 q 时逐字追加的标记（终审钉死文本）：看见它就知道问题被预算截过
Q_TRUNC_MARK = '[问题超长已截断]'


def fit_body(conv: str, q: str, ctx: str, limit: int = MAX_BODY) -> str:
    """预算版 build_body（ask 通道 MAX_BODY 硬限，§6.13）：返回的总是合法 JSON
    且 len ≤ limit。编码后不超 → 原样返回 build_body 的结果；超了先砍 ctx——q
    完整保留，ctx 缩到能放下（砍剩的截尾即可，旧的在前的更值钱）；重编码仍超
    （q 自己就超）才截 q——截到能放下并逐字追加 Q_TRUNC_MARK（标记也占预算）；
    conv 异常巨大（头是客户端给的，怪形状不设防）连最小形状都放不下时连 conv
    一起截，极限兜底回 '{}'——任何情况下都不发会被 store 截坏的非法 JSON。
    截的口径是字符不是字节：store 的 MAX_BODY 本就按字符切（str(body)[:MAX_BODY]），
    两边一致。截断本身不记日志——handler 持有网关的 _log，由它记。"""
    body = build_body(conv, q, ctx)
    if len(body) <= limit:
        return body
    keep = _max_fit(len(ctx), lambda k: len(build_body(conv, q, ctx[:k])) <= limit)
    body = build_body(conv, q, ctx[:keep])
    if len(body) <= limit:
        return body                         # 砍 ctx 就放下了：q 完整
    keep = _max_fit(len(q),
                    lambda k: len(build_body(conv, q[:k] + Q_TRUNC_MARK, '')) <= limit)
    body = build_body(conv, q[:keep] + Q_TRUNC_MARK, '')
    if len(body) <= limit:
        return body                         # 截 q 带标记
    keep = _max_fit(len(conv),
                    lambda k: len(build_body(conv[:k], Q_TRUNC_MARK, '')) <= limit)
    body = build_body(conv[:keep], Q_TRUNC_MARK, '')
    if len(body) <= limit:
        return body                         # conv 异常巨大：连 conv 一起截
    return '{}'                             # limit 连最小形状都容不下：合法 JSON 兜底


def _max_fit(n: int, fits) -> int:
    """0..n 里最大的 k 使 fits(k) 成立（二分；不成立也返回 0）。fits 必须单调——
    k 变大更难成立。对「编码长度 ≤ limit」这类谓词天然成立：JSON 字符串的转义逐
    字符独立（每个字符贡献 ≥1 个输出字符），前缀的编码长度随前缀单调不减。"""
    lo, hi = 0, n
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fits(mid):
            lo = mid
        else:
            hi = mid - 1
    return lo


def compact_ctx(messages, max_turns=6, per_turn=1000, total=6000) -> str:
    """请求 messages → 压缩历史：除最后一条 user 消息（当前问）外的先前轮，每轮
    '用户：<问>\\n助手：<答>'，轮与轮 '\\n' 相接；没有历史 → ''。三上限（§6.5 降级
    补上下文的量界）：只留最近 max_turns 轮（丢旧保新——离当前问最近的上下文最
    值钱）、每轮截 per_turn 字、总量截 total 字。历史文本同样过 strip_reminders
    （首轮 23k 环境注入不进压缩历史，否则一轮预算全被注入吃掉）。"""
    turns = _history_turns(messages)
    if max_turns <= 0:
        turns = []
    elif len(turns) > max_turns:
        turns = turns[-max_turns:]
    pieces = [('用户：%s\n助手：%s' % (u, a))[:per_turn] for u, a in turns]
    return '\n'.join(pieces)[:total]


def sse_chunk(event: str, data: dict) -> bytes:
    """一帧 SSE：event/data 两行加空行收尾（anthropic-messages 事件流帧式）。data
    用 json.dumps(ensure_ascii=False)，中文原样进帧；返回 UTF-8 字节——写进 wfile
    就是一个完整帧（Gateway 的 ping 保活与答案交付共用此编码）。"""
    return ('event: %s\ndata: %s\n\n'
            % (event, json.dumps(data, ensure_ascii=False))).encode('utf-8')


def answer_events(answer: str, model: str) -> list[tuple[str, dict]]:
    """答案一次交付的六事件（§6.11 spike 实测形态）：message_start →
    content_block_start → 单个 content_block_delta（text_delta 装答案全文——不做
    真流式分片，客户端收到即整段渲染）→ content_block_stop → message_delta →
    message_stop。每个 data 的 type 与事件名一致（anthropic 惯例）；message 字段
    与 json_response 同源（id 'msg_wbgw'、usage 占位 input 1/output 5、
    stop_reason 'end_turn'）。返回 (事件名, data) 序列，逐帧配 sse_chunk 写出。"""
    return [
        ('message_start', {
            'type': 'message_start',
            'message': {'id': 'msg_wbgw', 'type': 'message', 'role': 'assistant',
                        'content': [], 'model': model, 'stop_reason': None,
                        'stop_sequence': None,
                        'usage': {'input_tokens': 1, 'output_tokens': 5}}}),
        ('content_block_start', {
            'type': 'content_block_start', 'index': 0,
            'content_block': {'type': 'text', 'text': ''}}),
        ('content_block_delta', {
            'type': 'content_block_delta', 'index': 0,
            'delta': {'type': 'text_delta', 'text': answer}}),
        ('content_block_stop', {
            'type': 'content_block_stop', 'index': 0}),
        ('message_delta', {
            'type': 'message_delta',
            'delta': {'stop_reason': 'end_turn', 'stop_sequence': None},
            'usage': {'output_tokens': 5}}),
        ('message_stop', {'type': 'message_stop'}),
    ]


def json_response(answer: str, model: str) -> dict:
    """非流式请求的整段 anthropic-messages 响应（§6.11 spike 实测同可用）：content
    一个 text 块装全文、stop_reason 'end_turn'＝正常答完。usage 是占位数（1/5）——
    网关不经模型，token 数无意义，钉个最小形状即可；id 'msg_wbgw' 网关自造。"""
    return {'id': 'msg_wbgw', 'type': 'message', 'role': 'assistant',
            'content': [{'type': 'text', 'text': answer}], 'model': model,
            'stop_reason': 'end_turn', 'stop_sequence': None,
            'usage': {'input_tokens': 1, 'output_tokens': 5}}


def _text_of(content) -> str:
    """一条消息的 content → 文本：块数组取 type=='text' 且 text 是 str 的逐块拼接
    （tool_result/tool_use 等非文本块忽略——取问与压缩历史都只关心文字）；纯字符
    串 content 当文本本身；其余形状当空。"""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ''
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get('type') == 'text' \
                and isinstance(block.get('text'), str):
            parts.append(block['text'])
    return ''.join(parts)


def _history_turns(messages) -> list[tuple[str, str]]:
    """messages → (问文本, 答文本) 轮列表：user 开新轮，其后的 assistant 消息归入
    该轮（多条 '\\n' 相接进同一轮）；只算到最后一条 user 消息之前——那条是当前问，
    不算历史。头部没跟 user 的孤儿 assistant、其它角色、形状怪的条目一律丢弃——
    压缩历史丢了只丢降级层的上下文质量，不该让网关答不了题。文本统一过
    strip_reminders（环境注入不进历史）。"""
    if not isinstance(messages, list):
        return []
    cut = len(messages)          # 没有 user 消息时全量当历史（孤儿会被丢弃，实为空）
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], dict) and messages[i].get('role') == 'user':
            cut = i
            break
    turns, user, asst = [], None, []
    for msg in messages[:cut]:
        if not isinstance(msg, dict):
            continue
        role = msg.get('role')
        text = strip_reminders(_text_of(msg.get('content')))
        if role == 'user':
            if user is not None:
                turns.append((user, '\n'.join(asst)))
            user, asst = text, []
        elif role == 'assistant' and user is not None:
            asst.append(text)
    if user is not None:
        turns.append((user, '\n'.join(asst)))
    return turns


# ---------------------------------------------------------------------------
# Gateway：HTTP 线程与 ask 回路（设计 §5、§6.2/§6.4/§6.7/§6.11/§6.17）。纯函数区
# 在上，这一层薄成胶水。身份零重构：注册时序复用 bridge.startup_service（网关身份
# GW_SID 经 run_cli 的 sid 参数注入子进程，与桥同一套注册→等确认→能力三步，只是
# 无 caps）；提问与取答在进程内直调 ask（网关不是会话，没有 cli 入口）。桥侧串行
# 由 Task 5 的既有结构保证；网关侧每请求一线程各自挂等（ThreadingHTTPServer），
# wait_answers 的收件箱锁冲突自带容错（拿不到锁当本轮没认领到）。
# ---------------------------------------------------------------------------

GW_DESC = '桥接用法：WorkBuddy 模型网关（serve 宿）'
GW_WAIT_TIMEOUT = 200.0                     # 挂等答案的上限（桥 180 秒硬超时＋余量）
GW_PING_INTERVAL = 10.0                     # SSE 等待期 ping 保活的间隔
EMPTY_QUESTION_TEXT = '（空问题）本次请求没有可转发的正文'
GW_STOPPING_TEXT = '桥正在停止'              # 停止收尾时在途请求的尽力应答（§6.17）
_MESSAGES_PATH = '/api/v1/messages'         # baseUrl（http://127.0.0.1:<port>/api）＋ /v1/messages


class _ClientGone(Exception):
    """客户端已断开（ping/答案写入失败）：已记一行日志，本请求线程到此收尸。"""


class _Stopping(Exception):
    """等待期命中停止事件：在途请求尽力回「桥正在停止」。"""


class _ServeStopped(Exception):
    """serve 循环看到停止事件：从 serve_forever 里退出来收尾（不用 shutdown()——
    它要求 serve_forever 已在跑，先停后开的竞态下会死等）。"""


class _GwServer(ThreadingHTTPServer):
    """网关 HTTP 服务器（仅绑 127.0.0.1）：每请求一线程（daemon——§6.4 网关线程
    按请求并发挂等）。serve 循环每 0.3 秒一拍 service_actions，在那里轮询停止
    事件——置位就抛出来收尾；顺带把「已开局」立到网关的 _serving 上（挂载方与
    测试等这个）。请求线程没被 handler 接住的异常兜底记一行日志（不打 stderr 栈，
    网关的响亮失败都进 bridge.log）。"""

    daemon_threads = True

    def __init__(self, addr, handler, gateway=None):
        self.gateway = gateway
        super().__init__(addr, handler)

    def service_actions(self):
        gw = self.gateway
        if gw is None:
            return
        gw._serving.set()
        if gw.stop_event.is_set():
            raise _ServeStopped()

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if self.gateway is not None:
            self.gateway._log('请求线程异常（已吞）：%s: %s' % (type(exc).__name__, exc))


class _GwHandler(BaseHTTPRequestHandler):
    """一个 POST 的处理（ThreadingHTTPServer 每请求一线程；网关经 self.server.gateway
    拿到）。流程照简报：允许清单分流——title 本地起标题、local 本地占位（记一行
    来源）、turn 走 ask 回路（流式先发 200＋text/event-stream 头再挂等，等待期
    ping 保活，答案到后六事件一次交付；非流式整段 JSON）。答案文本原样透传：
    夹在 answer 里的 ERR_*、问不到的代答、超时文本都照发（响亮失败）；所有响应
    写入过 _write_frame——客户端断开（BrokenPipeError/ConnectionResetError 一类
    OSError）记一行日志、结束本请求线程，网关线程不崩。"""

    protocol_version = 'HTTP/1.1'

    def do_POST(self):
        gw = self.server.gateway
        self._head_sent = False
        try:
            self._handle()
        except _ClientGone:
            pass                        # 已记一行日志：客户端断开，本请求线程收尸
        except OSError as exc:          # 头部阶段的断开（send_header 直接写 socket）
            gw._log('响应写入失败（客户端已断开）：%s: %s' % (type(exc).__name__, exc))
        except Exception as exc:        # noqa: BLE001  请求线程永不把异常抛给服务循环
            gw._log('请求处理异常（已吞）：%s: %s' % (type(exc).__name__, exc))
            if not self._head_sent:     # 还没回过头：尽力回 500（回过头的没法再回）
                try:
                    self._respond(500, json.dumps(
                        {'type': 'error',
                         'error': {'type': 'api_error', 'message': '网关内部错误'}},
                        ensure_ascii=False), 'application/json')
                except (_ClientGone, OSError):
                    pass

    def _handle(self):
        gw = self.server.gateway
        # 先把请求体吃净再应答：不读就关连接，Windows 会用 RST 收尾——连着还没送达
        # 的响应字节一起被丢（客户端 WinError 10053）。404/title/local 用不上正文，
        # 也得先读完再回
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length) if length else b''
        if self.path.split('?', 1)[0] != _MESSAGES_PATH:
            self._respond(404, '（网关只服务 %s）' % _MESSAGES_PATH,
                          'text/plain; charset=utf-8')
            return
        try:
            payload = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            payload = {}                # 坏 body 当空请求：分类照走（多半落 local）
        if not isinstance(payload, dict):
            payload = {}
        source = self.headers.get('x-zcode-query-source')
        kind = classify(source)
        if kind == 'title':             # 起标题：本地生成，不进队列、不打 WorkBuddy
            self._respond(200, local_title(strip_reminders(latest_user_text(payload))),
                          'application/json')
            return
        if kind == 'local':             # 后台调用：本地占位跳过，记一行来源
            gw._log('本地跳过（x-zcode-query-source=%s）：%s' % (source, LOCAL_MINIMAL))
            self._respond(200, LOCAL_MINIMAL, 'text/plain; charset=utf-8')
            return
        # 主回合：唯一允许转发的来源
        model = payload.get('model') if isinstance(payload.get('model'), str) else ''
        stream = bool(payload.get('stream'))
        q = strip_reminders(latest_user_text(payload))
        if stream:
            self._start_sse()           # 先发头：客户端立刻拿到 200＋事件流
        if q:
            conv_id = self.headers.get('x-session-id') or ''
            ctx = compact_ctx(payload.get('messages'))
            body = build_body(conv_id, q, ctx)
            if len(body) > MAX_BODY:   # ask 通道硬限（§6.13）：先预算再入队，否则 store 无脑截坏 JSON
                fitted = fit_body(conv_id, q, ctx, MAX_BODY)
                gw._log('ask body 超限截断：原文 %d 字 → %d 字'
                        % (len(body), len(fitted)))
                body = fitted
            rec = ask.start_ask(gw.store, GW_HARNESS, [CAP_NAME], body)
            wait_sleep = gw._ping_sleep(self._write_frame if stream else None)
            try:
                result = ask.wait_answers(gw.store, GW_HARNESS, rec['ask'],
                                          timeout=GW_WAIT_TIMEOUT, sleep=wait_sleep)
            except _Stopping:           # 等待期命中停止：尽力回停止文本
                answer = GW_STOPPING_TEXT
            else:
                answer = _answer_text(result)
        else:                           # 剥完为空：空问题错误文本，不问 WorkBuddy
            answer = EMPTY_QUESTION_TEXT
        if stream:
            for event, data in answer_events(answer, model):
                self._write_frame(sse_chunk(event, data))
        else:
            self._respond(200, json.dumps(json_response(answer, model),
                                          ensure_ascii=False), 'application/json')

    # ---- 应答写出（都过 _write_frame 兜底断开） ----

    def _respond(self, status, text, content_type):
        """整段应答（非流式）：Content-Length 齐的 HTTP/1.1 响应。"""
        data = text.encode('utf-8') if isinstance(text, str) else text
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self._head_sent = True
        self._write_frame(data)

    def _start_sse(self):
        """流式开局：200＋text/event-stream＋Connection: close（无 Content-Length，
        关连接收尾——spike 已验可用）；此后 ping 帧与六事件逐帧写。"""
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('Connection', 'close')
        self.end_headers()
        self._head_sent = True

    def _write_frame(self, data: bytes):
        """写一帧并兜底：客户端断开（BrokenPipeError/ConnectionResetError 一类
        OSError）记一行日志、抛 _ClientGone 结束本请求线程——网关线程不崩。"""
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except OSError as exc:
            self.server.gateway._log('响应写入失败（客户端已断开）：%s: %s'
                                     % (type(exc).__name__, exc))
            raise _ClientGone() from exc

    def log_message(self, format, *args):   # noqa: A002  基类签名如此
        """http.server 默认把访问日志打去 stderr：网关日志走 bridge.log，这里静音。"""


def _answer_text(result: dict) -> str:
    """wait_answers 的结果 → 答案文本：items[0]['answer']['body'] 原样透传——
    夹在 answer 消息里的 ERR_*（桥连不上/选择器失效）与问不到的代答都照发
    （响亮失败，会话里看得见）；answer 是 None＝挂等到点未归，回超时文本
    （'桥 %d 秒'＝实际等待上限取整）。"""
    items = result.get('items') or []
    got = items[0].get('answer') if items else None
    if isinstance(got, dict):
        return got['body'] if isinstance(got.get('body'), str) else ''
    return '桥 %d 秒内未归答案' % int(GW_WAIT_TIMEOUT)


class Gateway:
    """WorkBuddy 模型网关（serve 宿线程，Task 8 挂载用 .start()/.stop()/.join()）。
    本地 HTTP 收 anthropic-messages 请求，允许清单分流后以 workbuddy-gw 的 link
    身份发 ask、挂等答案（流式等待期 ping 保活，上限 GW_WAIT_TIMEOUT）。停止＝置
    停止事件：serve 循环 ≤0.3 秒自查收尾、等待中的在途请求由 _ping_sleep 的停止
    检查尽力回「桥正在停止」。sleep 可注入（测试操舵启动与等待节奏）。"""

    def __init__(self, store, port=8765, stop_event=None, sleep=time.sleep, log=None):
        self.store = store
        self.port = port
        self.stop_event = stop_event if stop_event is not None else threading.Event()
        self.sleep = sleep
        self._log_fn = log
        self._thread = None
        self._server = None
        self._serving = threading.Event()    # HTTP 已开局（注册确认之后）

    # ---- 线程生命周期 ----

    def start(self) -> threading.Thread:
        """守护线程跑 run()，返回该线程（serve 收尾时 join 用）。"""
        self._thread = threading.Thread(target=self.run,
                                        name='link-bridge-%s' % GW_HARNESS, daemon=True)
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        """置停止事件：serve 循环 ≤0.3 秒内自查到并收尾（不再接新请求）；
        等待中的在途请求由 _ping_sleep 的停止检查回「桥正在停止」。"""
        self.stop_event.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def run(self) -> None:
        """线程主循环：先走注册时序（startup_service，注册确认前不开 HTTP——早开
        也只会攒一堆问不到的 ask），再绑 127.0.0.1 起 serve（serve_forever 换成
        停止事件轮询：service_actions 每拍查、置位即收尾）。绑定失败与循环异常
        都只记日志退出——网关线程不把异常带给 serve 进程。"""
        self._log('网关线程启动：%s' % GW_SID)
        try:
            ok = startup_service(self.store, GW_HARNESS, GW_SID, GW_DESC,
                                 BRIDGE_HARNESS, None, self._cli,
                                 self.stop_event, self.sleep, self._log)
            if not ok:
                self._log('停止收尾（注册未完成，HTTP 未开局）')
                return
            server = _GwServer(('127.0.0.1', self.port), _GwHandler, gateway=self)
            self._server = server
            self.port = server.server_address[1]   # port=0 时反查系统分配的端口
            server.serve_forever(poll_interval=0.3)  # 停止＝service_actions 抛出收尾
        except _ServeStopped:
            pass                                    # 正常停止路径
        except OSError as exc:
            self._log('HTTP 绑定/服务失败（127.0.0.1:%s）：%s' % (self.port, exc))
        except Exception as exc:  # noqa: BLE001  网关线程永不冒异常出去
            self._log('网关线程异常（已吞）：%s: %s' % (type(exc).__name__, exc))
        finally:
            if self._server is not None:
                self._server.server_close()
            self._log('停止收尾')

    # ---- 等待侧的注入件 ----

    def _ping_sleep(self, write=None, now_fn=time.monotonic):
        """wait_answers 的 sleep 注入点（ping 保活与停止检查都挂在等待循环上）：
        每次被叫（ASK_POLL=0.3 一拍）先看停止事件（置位抛 _Stopping，在途请求由
        handler 回「桥正在停止」），距上次 ping 满 GW_PING_INTERVAL 且带 write
        （流式）才写一帧 ping，然后照睡 secs——轮询拍与 ping 间隔在此解耦。
        now_fn 可注入假时钟（测试钉间隔），默认单调钟。"""
        last = [now_fn()]

        def tick(secs):
            if self.stop_event.is_set():
                raise _Stopping()
            if write is not None and now_fn() - last[0] >= GW_PING_INTERVAL:
                write(sse_chunk('ping', {'type': 'ping'}))
                last[0] = now_fn()
            self.sleep(secs)

        return tick

    # ---- 身份子进程与日志 ----

    def _cli(self, args, input=None):
        """以网关身份（GW_SID）跑一次 cli 子进程（注册用；提问与取答在进程内直调
        ask，不走子进程）：rc≠0 记一行失败日志（与 Bridge._cli 同款），绝不抛。"""
        rc, out, err = run_cli(self.store.root, args, input=input, sid=GW_SID)
        if rc != 0:
            self._log('cli 子进程失败（%s）：rc=%d，stderr：%s'
                      % (args[0], rc, ' '.join(err.split())[-200:]))
        return rc, out

    def _log(self, text: str) -> None:
        """一行一条写 <数据根>/log/bridge.log（与桥同一份——网关的事件也进
        bridge.log，§6.16）；注入了 log 就直调它（测试收集）。写不出不拖垮网关。"""
        if self._log_fn is not None:
            self._log_fn(text)
            return
        try:
            path = self.store.log_dir / 'bridge.log'
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, 'a', encoding='utf-8') as f:
                f.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'),
                                     ' '.join(str(text).split())))
        except OSError:
            pass
