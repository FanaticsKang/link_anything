"""bridgegw：WorkBuddy 模型网关的协议纯函数区（设计 §6.9/§6.10/§6.11/§6.16）。

ZCode 把网关当 anthropic-messages 供应商用（spike 实测，spec §3 事实 3-7）：POST
/v1/messages，body 是 {model, max_tokens, metadata{user_id}, system[块], messages[
{role, content[块]}], stream, tools, tool_choice, thinking}，头 x-zcode-query-source
分三种——main_turn（主回合，SSE，唯一允许转发的）、session_title（首回合完成后
的起标题请求，非流式，本地答）、project_memory_extract（每回合完成后的记忆提取，
非流式，本地跳过）。本模块只放无 IO、无线程的纯函数，先把协议形状钉死在这里；
HTTP 线程、ask 回路、SSE 保活是 Gateway 类（后续任务）的事，那层应该薄成胶水。

规矩逐条对应设计：①允许清单（§6.16）只认 main_turn，其余（含头缺失的 None）一律
local——后台调用（记忆提取每回合都来、起标题每会话一次、将来的摘要类）不得污染
WorkBuddy 话题、不得占用串行队列，未知来源默认拒绝；②user 消息文本剥
<system-reminder> 块再作为 q 转发（§6.10，首条 user 可含 23k 环境注入；「剥净」＝
删块再去首尾空白，剥完为空的由调用侧按空问题回错误文本）；③session_title 取问题
前 30 字回 {"title": …}（§6.9——spike 实测纯文本也会被直接用作标题，按请求自带
契约回 JSON 只是更稳）；④答案一次交付的六事件 SSE（§6.11）与非流式整段 JSON 两种
形态都被客户端原生接受；⑤compact_ctx 把除当前问外的历史压成 '用户：…\\n助手：…'
（降级新建话题时补上下文用，§6.5），三上限（轮数/每轮/总量）保住 ask body 不随
全量历史膨胀——每轮重发的 anthropic 请求 body 实测可到 201KB，不压就爆。
"""
import json
import re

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
