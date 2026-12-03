"""bridgegw.py 测试：纯函数区（允许清单分类、取当前问、reminder 剥净、本地标题、
LOCAL_MINIMAL 占位、ask body 编码与超限预算、ctx 压缩三上限、SSE 帧编码、六事件
序列与非流式整段响应——断言逐字面量）＋ Gateway 类（HTTP 线程、ask 回路、SSE ping
保活、e2e 全回路、并发、失败路径、身份时序）。纯函数夹具照 spike 实测形状
（spec §3 事实 3-7）：main_turn 全量历史带 23k 环境注入、session_title 的
Generate a concise title system、project_memory_extract 来源、content 块数组。
build_body 与 Task 5 的 parse_ask_body 互通钉一处（网关编码侧与桥解码侧共用
同一契约）。

Gateway 用例一律真本地端口（urllib 直连 127.0.0.1，ProxyHandler({}) 绕开本机
常驻代理）、临时数据根；路由由测试侧线程每 20ms 跑一轮 run_once（模拟 serve
循环），桥挂假驱动（tests.test_bridge 的 _Sync：记 ask(q, new_topic) 动作、回
「答：<问>」）；网关的 sleep 压到 20ms 操舵启动与等待。ping 间隔与挂等超时不起
真 10 秒／200 秒——间隔用假时钟注入（_ping_sleep 的 now_fn）或把常量补丁成 0，
超时把 GW_WAIT_TIMEOUT 补丁成 0.2 秒。"""
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from link import bridgegw
from link.bridge import (BRIDGE_HARNESS, CAP_NAME, ERR_CONNECT, GW_HARNESS,
                         GW_SID, Bridge, parse_ask_body, startup_service)
from link.bridgegw import (EMPTY_QUESTION_TEXT, Gateway, LOCAL_MINIMAL,
                           answer_events, build_body, classify, compact_ctx,
                           fit_body, json_response, latest_user_text,
                           local_title, sse_chunk, strip_reminders)
from link.router import run_once
from link.store import MAX_BODY
from link.wbcdp import ConnectError
from tests.test_bridge import _Sync, _nosleep
from tests.test_cli import _CliTestBase


def _env_reminder() -> str:
    """首条 user 消息的 23k 环境注入形状（spike 实测整块 23,692 字＝
    17 开标签＋23,657 正文＋18 闭标签）。"""
    return '<system-reminder>%s</system-reminder>' % ('x' * 23657)


def _main_turn_payload() -> dict:
    """main_turn 主回合请求（spike 形状）：全量历史重发、tools/tool_choice/thinking
    照带（网关忽略之）、stream True、metadata.user_id 带 ZCode 会话 ID、首条 user
    混 23k 环境注入、末条 user 是当前问（也混一个新 reminder）。"""
    return {
        'model': 'workbuddy:chat',
        'max_tokens': 128000,
        'metadata': {'user_id': 'sess-main-1'},
        'system': [{'type': 'text', 'text': '你是问答助手'}],
        'messages': [
            {'role': 'user', 'content': [
                {'type': 'text', 'text': '第一问\n\n' + _env_reminder()}]},
            {'role': 'assistant', 'content': [
                {'type': 'text', 'text': '第一答'}]},
            {'role': 'user', 'content': [
                {'type': 'text', 'text':
                 '<system-reminder>新提醒</system-reminder>\n\n帮我把这段代码改成异步'}]},
        ],
        'stream': True,
        'tools': [{'name': 'search', 'description': '搜索',
                   'input_schema': {'type': 'object', 'properties': {}}}],
        'tool_choice': {'type': 'auto'},
        'thinking': {'type': 'adaptive'},
    }


def _title_payload() -> dict:
    """session_title 起标题请求（spike 形状）：system 首词 Generate a concise
    title…、非流式、max_tokens 5000，user 消息混环境 reminder 与真正的问题。"""
    return {
        'model': 'workbuddy:chat',
        'max_tokens': 5000,
        'metadata': {'user_id': 'sess-main-1'},
        'system': [{'type': 'text',
                    'text': 'Generate a concise title for this conversation'}],
        'messages': [{'role': 'user', 'content': [
            {'type': 'text', 'text': _env_reminder() + '\n\n怎么导出飞书表格'}]}],
        'stream': False,
    }


def _memory_payload() -> dict:
    """project_memory_extract 记忆提取请求（spike 形状）：每回合完成后触发、带
    全量历史＋末条 user 是提取指令、非流式——允许清单外，网关本地跳过。"""
    return {
        'model': 'workbuddy:chat',
        'max_tokens': 128000,
        'metadata': {'user_id': 'sess-main-1'},
        'system': [{'type': 'text', 'text': '从对话中提取值得记住的记忆'}],
        'messages': [
            {'role': 'user', 'content': [
                {'type': 'text', 'text': '第一问\n\n' + _env_reminder()}]},
            {'role': 'assistant', 'content': [
                {'type': 'text', 'text': '第一答'}]},
            {'role': 'user', 'content': [
                {'type': 'text', 'text': '从上述对话提取值得记住的记忆'}]},
        ],
        'stream': False,
    }


class TestClassify(unittest.TestCase):
    """允许清单逐字面量（§6.16）：只有 main_turn 放行、session_title 走本地标题、
    其余（含头缺失 None、记忆提取、未知来源）一律 local。"""

    def test_main_turn_forwards(self):
        self.assertEqual(classify('main_turn'), 'turn')

    def test_session_title_local_title(self):
        self.assertEqual(classify('session_title'), 'title')

    def test_memory_extract_is_local(self):
        self.assertEqual(classify('project_memory_extract'), 'local')

    def test_missing_header_is_local(self):
        self.assertEqual(classify(None), 'local')

    def test_unknown_and_empty_sources_are_local(self):
        self.assertEqual(classify('summary_request'), 'local')
        self.assertEqual(classify(''), 'local')


class TestLatestUserText(unittest.TestCase):
    """取当前问：messages 里最后一条 role=='user' 的 content 文本块拼接，reminder
    原文保留（剥离是调用侧显式过 strip_reminders，两步分开各自可测）。"""

    def test_last_user_message_wins(self):
        payload = {'messages': [
            {'role': 'user', 'content': [{'type': 'text', 'text': '第一问'}]},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': '第一答'}]},
            {'role': 'user', 'content': [{'type': 'text', 'text': '第二问'}]}]}
        self.assertEqual(latest_user_text(payload), '第二问')

    def test_text_blocks_are_concatenated_in_order(self):
        payload = {'messages': [{'role': 'user', 'content': [
            {'type': 'text', 'text': '前半'},
            {'type': 'tool_result', 'content': []},
            {'type': 'text', 'text': '后半'}]}]}
        self.assertEqual(latest_user_text(payload), '前半后半')

    def test_main_turn_fixture_keeps_reminder_raw(self):
        text = latest_user_text(_main_turn_payload())
        self.assertTrue(text.startswith('<system-reminder>新提醒</system-reminder>'))
        self.assertTrue(text.endswith('帮我把这段代码改成异步'))
        self.assertEqual(strip_reminders(text), '帮我把这段代码改成异步')

    def test_string_content_is_text_itself(self):
        payload = {'messages': [{'role': 'user', 'content': '纯文本问题'}]}
        self.assertEqual(latest_user_text(payload), '纯文本问题')

    def test_no_user_message_returns_empty(self):
        payload = {'messages': [{'role': 'assistant', 'content': [
            {'type': 'text', 'text': '答'}]}]}
        self.assertEqual(latest_user_text(payload), '')

    def test_missing_or_malformed_messages_returns_empty(self):
        self.assertEqual(latest_user_text({}), '')
        self.assertEqual(latest_user_text({'messages': '怪形状'}), '')


class TestStripReminders(unittest.TestCase):
    """reminder 剥净：删 <system-reminder>…</system-reminder> 块（re.S 非贪婪、
    跨行也吃）再去首尾空白；纯 reminder 剥完是空串（调用侧按空问题回，§6.10）。"""

    def test_removes_block_between_text(self):
        self.assertEqual(
            strip_reminders('问题前\n<system-reminder>提醒</system-reminder>\n问题后'),
            '问题前\n\n问题后')

    def test_multiline_block_removed(self):
        self.assertEqual(
            strip_reminders('问\n<system-reminder>第一行\n第二行</system-reminder>\n答后'),
            '问\n\n答后')

    def test_multiple_blocks_non_greedy_keeps_text_between(self):
        # 非贪婪钉：贪婪正则会把两块之间的「保留我」一并吃掉
        self.assertEqual(
            strip_reminders('<system-reminder>甲</system-reminder>保留我'
                            '<system-reminder>乙</system-reminder>'),
            '保留我')

    def test_23k_injection_stripped_clean(self):
        self.assertEqual(len(_env_reminder()), 23692)    # 夹具钉 23k 形状
        self.assertEqual(strip_reminders('第一问\n\n' + _env_reminder()), '第一问')

    def test_title_fixture_strips_to_bare_question(self):
        self.assertEqual(strip_reminders(latest_user_text(_title_payload())),
                         '怎么导出飞书表格')

    def test_pure_reminder_strips_to_empty(self):
        self.assertEqual(strip_reminders(_env_reminder()), '')
        self.assertEqual(
            strip_reminders('\n\n<system-reminder>x</system-reminder>\n\n'), '')

    def test_leading_trailing_whitespace_trimmed(self):
        self.assertEqual(
            strip_reminders('  <system-reminder>x</system-reminder>\n\n真正的问题  '),
            '真正的问题')


class TestLocalTitleAndMinimal(unittest.TestCase):
    """本地标题（§6.9）：问题前 30 字、{"title": …} 契约形状、中文不转义；
    LOCAL_MINIMAL 占位常量逐字面量（§6.16）。"""

    def test_short_question_whole(self):
        self.assertEqual(local_title('怎么导出飞书表格'),
                         '{"title": "怎么导出飞书表格"}')

    def test_long_question_truncated_to_30_chars(self):
        q = '一二三四五六七八九十一二三四五六七八九十一二三四五六七八九十一二三四五'  # 35 字
        self.assertEqual(local_title(q), '{"title": "%s"}' % q[:30])
        self.assertEqual(len(json.loads(local_title(q))['title']), 30)

    def test_title_flow_on_spike_fixture(self):
        q = strip_reminders(latest_user_text(_title_payload()))
        self.assertEqual(local_title(q), '{"title": "怎么导出飞书表格"}')

    def test_local_minimal_constant(self):
        self.assertEqual(LOCAL_MINIMAL, '（桥接会话的后台调用，本地跳过）')


class TestBuildBody(unittest.TestCase):
    """ask body 编码（§6.12）：JSON{conv,q,ctx} 三字段、中文原样（ensure_ascii=False）、
    桥侧 parse_ask_body 能原样解回——两入口共用同一契约。"""

    def test_literal_body(self):
        self.assertEqual(build_body('sess-main-1', '帮我把这段代码改成异步', ''),
                         '{"conv": "sess-main-1", "q": "帮我把这段代码改成异步", "ctx": ""}')

    def test_round_trips_with_parse_ask_body(self):
        from link.bridge import parse_ask_body
        body = build_body('c1', '问', '上下文')
        self.assertEqual(json.loads(body), {'conv': 'c1', 'q': '问', 'ctx': '上下文'})
        self.assertEqual(parse_ask_body(body),
                         {'conv': 'c1', 'q': '问', 'ctx': '上下文'})


class TestFitBody(unittest.TestCase):
    """fit_body 预算（终审 F1，ask 通道 MAX_BODY 硬限 §6.13）：不超原样；超限先砍
    ctx 保 q 完整；q 自己超才截 q 并逐字带 '[问题超长已截断]'；换行密集 ctx（JSON
    转义 \\n 翻倍形状）按编码后长度生效；任何形状返回的都是合法 JSON 且 ≤ limit
    ——不预算的话 store 会把超长 JSON 无脑截到 MAX_BODY，截坏的 body 桥侧
    parse_ask_body 认不出协议、整块垃圾当问题打给 WorkBuddy。"""

    def test_within_limit_returns_build_body_verbatim(self):
        # 不超：原样返回（默认上限就是 store 的 MAX_BODY，显式传同值同结果）
        self.assertEqual(fit_body('c1', '问题', '历史'),
                         build_body('c1', '问题', '历史'))
        self.assertEqual(fit_body('c1', '问题', '历史', MAX_BODY),
                         build_body('c1', '问题', '历史'))

    def test_over_limit_cuts_ctx_keeps_q_complete(self):
        # 超限：先砍 ctx——q 一字不少，ctx 截尾缩到能放下；返回仍是桥认得出的协议
        q, ctx = '问题' * 30, '历史' * 400       # 编码后远超 200
        body = fit_body('c1', q, ctx, 200)
        self.assertLessEqual(len(body), 200)
        parsed = parse_ask_body(body)
        self.assertIsNotNone(parsed, '预算后必须仍是合法协议 JSON')
        self.assertEqual(parsed['conv'], 'c1')
        self.assertEqual(parsed['q'], q)                   # q 完整保住
        self.assertTrue(ctx.startswith(parsed['ctx']))     # ctx 是原 ctx 的前缀（截尾）
        self.assertLess(len(parsed['ctx']), len(ctx))

    def test_q_alone_over_limit_truncates_with_marker(self):
        # q 自己就超（ctx 已是空）：截 q 到能放下并逐字追加标记（标记也占预算）
        q = '甲' * 300
        body = fit_body('c1', q, '', 100)
        self.assertLessEqual(len(body), 100)
        parsed = json.loads(body)
        self.assertTrue(parsed['q'].endswith('[问题超长已截断]'))   # 标记文本逐字
        self.assertTrue(q.startswith(parsed['q'][:-11]))           # 截的是前缀＋标记
        self.assertLess(len(parsed['q']), len(q))

    def test_newline_dense_ctx_escaping_doubles_still_fits(self):
        # 换行密集 ctx：每个 \n 编码成两字，6000 字 ctx 能编到 ~9000——预算必须按
        # 编码后长度算，砍完刚好放得下且 q 完整
        q, ctx = '问题', '\n' * 900
        self.assertGreater(len(build_body('c1', q, ctx)), 300)     # 转义翻倍形状钉住
        body = fit_body('c1', q, ctx, 300)
        self.assertLessEqual(len(body), 300)
        parsed = json.loads(body)
        self.assertEqual(parsed['q'], q)
        self.assertEqual(set(parsed['ctx']), {'\n'})
        self.assertLess(len(parsed['ctx']), 900)

    def test_degenerate_shapes_keep_json_valid_within_limit(self):
        # conv 异常巨大（x-session-id 是客户端给的，不设防）：连 conv 一起截仍保
        # 协议形状；limit 连最小形状都容不下：极限兜底 '{}'——不变式（合法 JSON
        # 且 ≤ limit）任何形状不破
        body = fit_body('x' * 500, '问', '', 60)
        self.assertLessEqual(len(body), 60)
        parsed = parse_ask_body(body)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed['q'], '[问题超长已截断]')   # 只放得下标记本身
        tiny = fit_body('x' * 500, '问', '', 10)
        self.assertLessEqual(len(tiny), 10)
        self.assertEqual(json.loads(tiny), {})             # 合法 JSON 兜底


class TestCompactCtx(unittest.TestCase):
    """ctx 压缩（§6.5 降级补上下文）：格式 '用户：…\\n助手：…'、当前问不算历史、
    轮数/每轮/总量三上限、历史文本同样剥 reminder（23k 注入不进压缩历史）。"""

    def _msgs(self, pairs):
        """(问, 答) 轮序列＋一条当前问 → messages 列表（每问一条 user、每答一条
        assistant，照 anthropic 形状的 content 块数组）。"""
        msgs = []
        for u, a in pairs:
            msgs.append({'role': 'user',
                         'content': [{'type': 'text', 'text': u}]})
            msgs.append({'role': 'assistant',
                         'content': [{'type': 'text', 'text': a}]})
        msgs.append({'role': 'user',
                     'content': [{'type': 'text', 'text': '当前问'}]})
        return msgs

    def test_basic_format_and_excludes_current_question(self):
        self.assertEqual(
            compact_ctx(self._msgs([('问一', '答一'), ('问二', '答二')])),
            '用户：问一\n助手：答一\n用户：问二\n助手：答二')

    def test_no_history_returns_empty(self):
        self.assertEqual(compact_ctx([{'role': 'user',
                                       'content': [{'type': 'text',
                                                    'text': '当前问'}]}]), '')
        self.assertEqual(compact_ctx([]), '')

    def test_turn_cap_keeps_most_recent_six(self):
        msgs = self._msgs([('问%d' % i, '答%d' % i) for i in range(1, 9)])  # 8 轮
        ctx = compact_ctx(msgs)
        self.assertNotIn('问1', ctx)
        self.assertNotIn('问2', ctx)
        self.assertIn('问3', ctx)
        self.assertIn('问8', ctx)

    def test_turn_cap_custom_max_turns(self):
        msgs = self._msgs([('问%d' % i, '答%d' % i) for i in range(1, 5)])
        self.assertEqual(compact_ctx(msgs, max_turns=2),
                         '用户：问3\n助手：答3\n用户：问4\n助手：答4')

    def test_per_turn_cap_truncates_formatted_turn(self):
        # 整轮 1407 字（3+700+1+3+700），截到 1000 落在答区：3+700+1+3+293
        long_q, long_a = '问' * 700, '答' * 700
        ctx = compact_ctx(self._msgs([(long_q, long_a)]))
        self.assertEqual(len(ctx), 1000)
        self.assertEqual(ctx, '用户：%s\n助手：%s' % ('问' * 700, '答' * 293))

    def test_total_cap_truncates_whole_context(self):
        msgs = self._msgs([('问%d' % i, '答%d' % i) for i in range(1, 9)])
        ctx = compact_ctx(msgs, max_turns=8, per_turn=1000, total=50)
        self.assertEqual(len(ctx), 50)

    def test_multi_assistant_messages_join_into_one_line(self):
        msgs = [
            {'role': 'user', 'content': [{'type': 'text', 'text': '问'}]},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': '答一'}]},
            {'role': 'assistant', 'content': [{'type': 'text', 'text': '答二'}]},
            {'role': 'user', 'content': [{'type': 'text', 'text': '当前问'}]},
        ]
        self.assertEqual(compact_ctx(msgs), '用户：问\n助手：答一\n答二')

    def test_main_turn_fixture_history_is_clean(self):
        # 首轮 user 的 23k 环境注入不进压缩历史（历史文本同样过剥净）
        self.assertEqual(compact_ctx(_main_turn_payload()['messages']),
                         '用户：第一问\n助手：第一答')

    def test_memory_fixture_history_is_clean(self):
        self.assertEqual(compact_ctx(_memory_payload()['messages']),
                         '用户：第一问\n助手：第一答')


class TestSseChunk(unittest.TestCase):
    """SSE 帧编码逐字节：event/data 两行＋空行收尾、UTF-8 字节、中文原样不转义。"""

    def test_ascii_frame_literal(self):
        self.assertEqual(sse_chunk('message_stop', {'type': 'message_stop'}),
                         b'event: message_stop\ndata: {"type": "message_stop"}\n\n')

    def test_chinese_stays_raw_utf8(self):
        data = {'type': 'content_block_delta', 'index': 0,
                'delta': {'type': 'text_delta', 'text': '你好'}}
        expected = ('event: content_block_delta\ndata: '
                    + json.dumps(data, ensure_ascii=False)
                    + '\n\n').encode('utf-8')
        self.assertEqual(sse_chunk('content_block_delta', data), expected)
        self.assertIn('你好'.encode('utf-8'), sse_chunk('content_block_delta', data))

    def test_ping_frame_shape(self):
        self.assertEqual(sse_chunk('ping', {'type': 'ping'}),
                         b'event: ping\ndata: {"type": "ping"}\n\n')


class TestAnswerEvents(unittest.TestCase):
    """六事件（§6.11 spike 实测形态）：名字序列、每个 data 的 type 与事件名一致、
    单个 content_block_delta 装答案全文、字段与 json_response 同源（id/usage/
    stop_reason）。"""

    def test_event_name_sequence(self):
        self.assertEqual([name for name, _ in answer_events('答', 'workbuddy:chat')],
                         ['message_start', 'content_block_start', 'content_block_delta',
                          'content_block_stop', 'message_delta', 'message_stop'])

    def test_single_delta_carries_whole_answer(self):
        answer = '第一行\n第二行（含中文与 "引号"）'
        events = answer_events(answer, 'workbuddy:chat')
        self.assertEqual(events[2][1],
                         {'type': 'content_block_delta', 'index': 0,
                          'delta': {'type': 'text_delta', 'text': answer}})

    def test_message_start_shape(self):
        self.assertEqual(answer_events('答', 'workbuddy:chat')[0][1],
                         {'type': 'message_start',
                          'message': {'id': 'msg_wbgw', 'type': 'message',
                                      'role': 'assistant', 'content': [],
                                      'model': 'workbuddy:chat',
                                      'stop_reason': None, 'stop_sequence': None,
                                      'usage': {'input_tokens': 1,
                                                'output_tokens': 5}}})

    def test_remaining_event_shapes(self):
        events = answer_events('答', 'workbuddy:chat')
        self.assertEqual(events[1][1],
                         {'type': 'content_block_start', 'index': 0,
                          'content_block': {'type': 'text', 'text': ''}})
        self.assertEqual(events[3][1], {'type': 'content_block_stop', 'index': 0})
        self.assertEqual(events[4][1],
                         {'type': 'message_delta',
                          'delta': {'stop_reason': 'end_turn',
                                    'stop_sequence': None},
                          'usage': {'output_tokens': 5}})
        self.assertEqual(events[5][1], {'type': 'message_stop'})

    def test_type_field_matches_event_name(self):
        for name, data in answer_events('答', 'workbuddy:chat'):
            self.assertEqual(data['type'], name)

    def test_frames_round_trip_through_sse_chunk(self):
        blob = b''.join(sse_chunk(name, data)
                        for name, data in answer_events('完整答案', 'workbuddy:chat'))
        self.assertIn(b'event: message_start\n', blob)
        self.assertIn('完整答案'.encode('utf-8'), blob)
        self.assertTrue(blob.endswith(
            b'event: message_stop\ndata: {"type": "message_stop"}\n\n'))


class TestJsonResponse(unittest.TestCase):
    """非流式整段响应逐字段（§6.11 spike 实测同可用）：id 'msg_wbgw'、
    content 一个 text 块装全文、stop_reason 'end_turn'、usage 占位 1/5。"""

    def test_full_literal(self):
        self.assertEqual(json_response('答案文本', 'workbuddy:chat'), {
            'id': 'msg_wbgw', 'type': 'message', 'role': 'assistant',
            'content': [{'type': 'text', 'text': '答案文本'}],
            'model': 'workbuddy:chat', 'stop_reason': 'end_turn',
            'stop_sequence': None, 'usage': {'input_tokens': 1, 'output_tokens': 5}})

    def test_same_source_fields_as_message_start(self):
        resp = json_response('答', 'workbuddy:chat')
        start = answer_events('答', 'workbuddy:chat')[0][1]['message']
        self.assertEqual(resp['id'], start['id'])
        self.assertEqual(resp['usage'], start['usage'])
        self.assertEqual(resp['stop_reason'], 'end_turn')


class TestSpikeShapeFlows(unittest.TestCase):
    """三种来源在纯函数层的分流组合（HTTP 分流是后续任务的 Gateway，这里钉语义链：
    来源头→分类→取问→剥净→标题/body/ctx）。"""

    def test_session_title_flow(self):
        self.assertEqual(classify('session_title'), 'title')
        q = strip_reminders(latest_user_text(_title_payload()))
        self.assertEqual(local_title(q), '{"title": "怎么导出飞书表格"}')

    def test_memory_extract_flow_is_local(self):
        # 允许清单语义钉：记忆提取与一切未知来源绝不转发，应答就是 LOCAL_MINIMAL
        self.assertEqual(classify('project_memory_extract'), 'local')
        self.assertEqual(classify(None), 'local')

    def test_main_turn_flow_builds_protocol_body(self):
        payload = _main_turn_payload()
        self.assertEqual(classify('main_turn'), 'turn')
        q = strip_reminders(latest_user_text(payload))
        self.assertEqual(q, '帮我把这段代码改成异步')
        body = build_body('sess-main-1', q, compact_ctx(payload['messages']))
        self.assertEqual(json.loads(body), {
            'conv': 'sess-main-1', 'q': '帮我把这段代码改成异步',
            'ctx': '用户：第一问\n助手：第一答'})


# ---- Gateway（HTTP 线程与 ask 回路）的夹具与替身 ----

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 绕开本机常驻代理：直连本地端口


def _fast_sleep(_secs=None):
    """快睡：把轮询/等待的间隔压到 20ms（真实时钟，测试操舵）。"""
    time.sleep(0.02)


class _RouterThread(threading.Thread):
    """测试侧的 serve 替身：每 20ms 一轮 run_once，把注册、能力、提问、回答一路
    路由到位（生产里这是 serve 主循环的活）。stop() 先置事件再 join，收干净。"""

    def __init__(self, store):
        super().__init__(daemon=True)
        self.store = store
        # 名字避开 Thread._stop()：Python 3.12.9 的 join→_wait_for_tstate_lock
        # 会调它，被 Event 遮住就 TypeError——17 个测试曾全在收尾 join 处炸
        self._stop_evt = threading.Event()

    def run(self):
        while not self._stop_evt.is_set():
            run_once(self.store)
            time.sleep(0.02)

    def stop(self):
        self._stop_evt.set()
        self.join(2.0)


class TestGatewayConstants(unittest.TestCase):
    """网关常量逐字（计划钉的值）。"""

    def test_gateway_constants(self):
        self.assertEqual(bridgegw.GW_WAIT_TIMEOUT, 200.0)
        self.assertEqual(bridgegw.GW_PING_INTERVAL, 10.0)
        self.assertEqual(bridgegw.GW_DESC, '桥接用法：WorkBuddy 模型网关（serve 宿）')
        self.assertEqual(bridgegw.EMPTY_QUESTION_TEXT, '（空问题）本次请求没有可转发的正文')


class TestStartupService(_CliTestBase):
    """模块级 startup_service 契约（从 Bridge.startup 抽出，Bridge 与 Gateway
    共用）：注册确认→发 caps（caps_spec 为 None 时只注册）；停止事件→False
    且未发 caps。cli 是注入的（各服务自己的身份与子进程通道），这里用假件零子进程。"""

    def _fake_cli(self, calls):
        def cli(args, input=None):
            calls.append(list(args))
            return 0, ''
        return cli

    def test_confirmed_sends_caps_and_returns_true(self):
        self.store.register('svc', 'link-bridge-svc', 'local', '')   # 注册已落地
        calls, logs = [], []
        ok = startup_service(self.store, 'svc', 'link-bridge-svc', '说明', 'workbuddy',
                             '能干=啥都能干', self._fake_cli(calls),
                             threading.Event(), _nosleep, logs.append)
        self.assertTrue(ok)
        self.assertEqual(calls, [
            ['register', '--name', 'svc', '--desc', '说明', '--harness', 'workbuddy'],
            ['caps', '--add', '能干=啥都能干']])
        self.assertTrue(any('注册请求已入队' in l for l in logs))
        self.assertTrue(any('能力项请求已入队：能干' in l for l in logs))

    def test_none_caps_spec_registers_only(self):
        self.store.register('svc', 'link-bridge-svc', 'local', '')
        calls = []
        ok = startup_service(self.store, 'svc', 'link-bridge-svc', '说明', 'workbuddy',
                             None, self._fake_cli(calls),
                             threading.Event(), _nosleep, lambda _t: None)
        self.assertTrue(ok)
        self.assertEqual(calls, [
            ['register', '--name', 'svc', '--desc', '说明', '--harness', 'workbuddy']])

    def test_stop_event_pre_set_returns_false_without_cli_call(self):
        stop = threading.Event()
        stop.set()
        calls = []
        ok = startup_service(self.store, 'svc', 'link-bridge-svc', '说明', 'workbuddy',
                             '能干=啥', self._fake_cli(calls), stop,
                             _nosleep, lambda _t: None)
        self.assertFalse(ok)
        self.assertEqual(calls, [])      # 连注册都没发

    def test_stop_during_registration_wait_returns_false(self):
        # 注册请求已入队、确认未落地时停止：False、不发 caps（照 Bridge 的时序语义）
        calls, ticks = [], []
        stop = threading.Event()

        def stop_after_two(_secs=None):
            ticks.append(1)
            if len(ticks) >= 2:
                stop.set()

        ok = startup_service(self.store, 'svc', 'link-bridge-svc', '说明', 'workbuddy',
                             '能干=啥', self._fake_cli(calls), stop,
                             stop_after_two, lambda _t: None)
        self.assertFalse(ok)
        self.assertEqual([c[0] for c in calls], ['register'])   # 只注册过，没发 caps


class TestPingSleep(_CliTestBase):
    """ping 保活的等待 sleep（假时钟注入，不起线程）：距上次 ping 满
    GW_PING_INTERVAL（10.0 常量）才写一帧；write=None（非流式）永不写；停止
    事件置位即刻抛 _Stopping（在途请求回「桥正在停止」的机关）。"""

    def test_pings_exactly_at_interval(self):
        slept, frames, t = [], [], [0.0]
        gw = Gateway(self.store, port=0, sleep=slept.append)
        tick = gw._ping_sleep(frames.append, now_fn=lambda: t[0])
        tick(0.3)
        self.assertEqual(frames, [])                       # 0 秒：未满间隔
        self.assertEqual(slept, [0.3])                     # 照睡 ASK_POLL 的秒数
        t[0] = 9.9
        tick(0.3)
        self.assertEqual(frames, [])                       # 9.9 秒仍不满（间隔 10 秒）
        t[0] = 10.0
        tick(0.3)
        self.assertEqual(frames, [sse_chunk('ping', {'type': 'ping'})])  # 满间隔→一帧
        t[0] = 19.9
        tick(0.3)
        self.assertEqual(len(frames), 1)                   # 从上次 ping 起算
        t[0] = 30.0
        tick(0.3)
        self.assertEqual(len(frames), 2)

    def test_no_writer_never_pings(self):
        gw = Gateway(self.store, port=0, sleep=lambda _s: None)
        t = [100.0]
        tick = gw._ping_sleep(None, now_fn=lambda: t[0])
        tick(0.3)                                          # 非流式：隔多久都不写 ping
        self.assertFalse(gw.stop_event.is_set())

    def test_stop_event_raises_stopping(self):
        gw = Gateway(self.store, port=0, sleep=lambda _s: None)
        gw.stop_event.set()
        tick = gw._ping_sleep(None, now_fn=lambda: 0.0)
        with self.assertRaises(bridgegw._Stopping):
            tick(0.3)


class TestGatewayStartup(_CliTestBase):
    """网关身份时序（照 test_bridge 的时序用例形状）：先注册 workbuddy-gw
    （register --harness workbuddy、desc「桥接用法：WorkBuddy 模型网关（serve 宿）」、
    无 caps）确认后才开 HTTP；停止事件＝注册未完成即收尾。"""

    def test_registers_before_http_without_caps(self):
        calls, holder = [], []

        def count_then_stop(_secs=None):
            calls.append(1)
            if len(calls) >= 3:
                holder[0].stop()

        gw = Gateway(self.store, port=0, sleep=count_then_stop)  # 注册走真子进程
        holder.append(gw)
        gw.run()                        # 主线程直接跑：停在注册等待，不起 HTTP
        regs = [json.loads(p.read_text(encoding='utf-8'))
                for p in self.store.pending('regs')]
        self.assertEqual(len(regs), 1)  # 没重试（名字没被占，只是没人路由）
        self.assertEqual(regs[0]['name'], GW_HARNESS)
        self.assertEqual(regs[0]['session_id'], GW_SID)
        self.assertEqual(regs[0]['desc'], bridgegw.GW_DESC)
        self.assertEqual(regs[0]['harness'], 'workbuddy')
        self.assertEqual(self.store.pending('caps'), [])   # 网关不声明能力项
        self.assertFalse(gw._serving.is_set())             # HTTP 未开局

    def test_serves_http_after_registration_lands(self):
        router = _RouterThread(self.store)
        router.start()
        self.addCleanup(router.stop)
        gw = Gateway(self.store, port=0, sleep=_fast_sleep)
        gw.start()
        self.addCleanup(lambda: gw.join(10.0))
        self.addCleanup(gw.stop)
        self.assertTrue(gw._serving.wait(10.0), '网关 10 秒内未开局')
        self.assertGreater(gw.port, 0)                     # port=0 反查系统分配的端口
        rec = self.store.agent(GW_HARNESS)
        self.assertEqual(rec['session_id'], GW_SID)
        self.assertEqual(rec['harness'], 'workbuddy')
        self.assertEqual(self.store.pending('caps'), [])   # 注册确认后也不发 caps


class _GatewayTestBase(_CliTestBase):
    """e2e 夹具：临时数据根＋路由线程（每 20ms 一轮 run_once 模拟 serve）＋可挂
    桥与网关（port=0 系统分配、sleep 压 20ms、网关日志收集进 self.gwlog）。"""

    def setUp(self):
        super().setUp()
        self.actions = []    # 假驱动记的 ask/switch/title 动作
        self.gwlog = []      # 网关日志（注入收集）
        self.addCleanup(time.sleep, 0.25)   # 守在最后：给残留的请求线程收尸时间
        self.router = _RouterThread(self.store)
        self.router.start()
        self.addCleanup(self.router.stop)

    def _mount_gateway(self):
        gw = Gateway(self.store, port=0, sleep=_fast_sleep, log=self.gwlog.append)
        gw.start()
        self.addCleanup(lambda: gw.join(10.0))
        self.addCleanup(gw.stop)
        self.assertTrue(gw._serving.wait(10.0), '网关 10 秒内未开局')
        return gw

    def _mount_bridge(self, driver_factory):
        b = Bridge(self.store, driver_factory, sleep=_fast_sleep)
        b.start()
        self.addCleanup(lambda: b.join(10.0))
        self.addCleanup(b.stop)
        self._wait_bridge_caps()
        # 网关↔桥接线（生产里是挂载侧的活，Task 8）：ask 找提供方按双向边判
        self.store.add_edge(GW_HARNESS, BRIDGE_HARNESS)
        return b

    def _wait_bridge_caps(self):
        deadline = time.time() + 15.0
        while time.time() < deadline:
            if any(c['name'] == CAP_NAME for c in self.store.caps(BRIDGE_HARNESS)):
                return
            time.sleep(0.02)
        self.fail('桥的能力项 15 秒内未落地（注册/能力路由没跑通）')

    def _url(self, gw):
        return 'http://127.0.0.1:%d/api/v1/messages' % gw.port

    def _turn(self, q, history=(), stream=True):
        """主回合请求（简化自 spike 形状）：可选历史轮＋当前问、model workbuddy:chat。"""
        msgs = []
        for u, a in history:
            msgs.append({'role': 'user', 'content': [{'type': 'text', 'text': u}]})
            msgs.append({'role': 'assistant', 'content': [{'type': 'text', 'text': a}]})
        msgs.append({'role': 'user', 'content': [{'type': 'text', 'text': q}]})
        return {'model': 'workbuddy:chat', 'max_tokens': 100, 'stream': stream,
                'metadata': {'user_id': 'sess-gw'}, 'messages': msgs}

    def _post(self, gw, payload, source='main_turn', session='sess-gw', timeout=30.0):
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers = {'Content-Type': 'application/json'}
        if source is not None:
            headers['x-zcode-query-source'] = source
        if session is not None:
            headers['x-session-id'] = session
        req = urllib.request.Request(self._url(gw), data=data, method='POST',
                                     headers=headers)
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.headers.get('Content-Type', ''), resp.read()


class TestHandlerRouting(_GatewayTestBase):
    """允许清单分流四路（HTTP 层，真端口直连）：session_title 本地标题；
    project_memory_extract 与未知来源本地占位＋记一行来源＋不进队列；
    main_turn 走 ask 回路（流式 SSE 六事件＋等待期 ping；非流式整段 JSON）。"""

    def test_session_title_answered_locally(self):
        gw = self._mount_gateway()
        status, ctype, body = self._post(gw, _title_payload(), source='session_title')
        self.assertEqual(status, 200)
        self.assertIn('application/json', ctype)
        self.assertEqual(body.decode('utf-8'), '{"title": "怎么导出飞书表格"}')
        self.assertEqual(self.store.pending('msgs'), [])   # 不进队列

    def test_memory_extract_answered_locally_without_ask(self):
        gw = self._mount_gateway()
        status, ctype, body = self._post(gw, _memory_payload(),
                                         source='project_memory_extract')
        self.assertEqual(status, 200)
        self.assertEqual(body.decode('utf-8'), LOCAL_MINIMAL)
        self.assertEqual(self.store.pending('msgs'), [])   # 队列里没有 ask 入队
        self.assertTrue(any('本地跳过' in l and 'project_memory_extract' in l
                            for l in self.gwlog))          # log 记一行来源

    def test_unknown_source_answered_locally(self):
        gw = self._mount_gateway()
        status, ctype, body = self._post(gw, _memory_payload(), source=None)  # 头缺失
        self.assertEqual(body.decode('utf-8'), LOCAL_MINIMAL)
        self.assertEqual(self.store.pending('msgs'), [])

    def test_other_paths_get_404(self):
        gw = self._mount_gateway()
        req = urllib.request.Request(
            'http://127.0.0.1:%d/health' % gw.port,
            data=json.dumps(self._turn('问题')).encode('utf-8'), method='POST',
            headers={'Content-Type': 'application/json'})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            _OPENER.open(req, timeout=10.0)
        self.assertEqual(ctx.exception.code, 404)

    def test_main_turn_stream_delivers_sse_with_pings(self):
        gw = self._mount_gateway()
        self._mount_bridge(lambda: _Sync(self.actions))
        with mock.patch.object(bridgegw, 'GW_PING_INTERVAL', 0.0):
            status, ctype, body = self._post(
                gw, self._turn('<system-reminder>新提醒</system-reminder>\n\n帮我把这段代码改成异步'))
        self.assertEqual(status, 200)
        self.assertEqual(ctype, 'text/event-stream')       # SSE 头
        text = body.decode('utf-8')
        for event in ('message_start', 'content_block_start', 'content_block_delta',
                      'content_block_stop', 'message_delta', 'message_stop'):
            self.assertIn('event: %s\n' % event, text)     # 六事件一次交付
        self.assertIn('答：帮我把这段代码改成异步', text)   # reminder 剥净后的问题与答案
        # 等待期 ping：出现在答案事件之前（补丁把间隔缩成 0＝每拍都 ping）
        self.assertLess(text.index('event: ping'), text.index('event: message_start'))
        self.assertTrue(text.endswith('event: message_stop\ndata: {"type": "message_stop"}\n\n'))

    def test_main_turn_non_stream_delivers_whole_json(self):
        gw = self._mount_gateway()
        self._mount_bridge(lambda: _Sync(self.actions))
        status, ctype, body = self._post(
            gw, self._turn('第二问', history=[('第一问', '答：第一问')], stream=False))
        self.assertEqual(status, 200)
        self.assertIn('application/json', ctype)
        # 新 conv 首问带 ctx：压缩历史前缀逐字进了首条（先前对话：…）再回到整段 JSON
        expected = '先前对话：\n用户：第一问\n助手：答：第一问\n\n第二问'
        self.assertEqual(json.loads(body.decode('utf-8')),
                         json_response('答：' + expected, 'workbuddy:chat'))

    def test_pure_reminder_user_message_gets_empty_question_text(self):
        gw = self._mount_gateway()
        self._mount_bridge(lambda: _Sync(self.actions))
        payload = self._turn('<system-reminder>纯提醒</system-reminder>', stream=False)
        status, ctype, body = self._post(gw, payload)
        resp = json.loads(body.decode('utf-8'))
        self.assertEqual(resp['content'][0]['text'], EMPTY_QUESTION_TEXT)
        self.assertEqual(self.store.pending('msgs'), [])   # 空问题不入队
        self.assertEqual(self.actions, [])                 # 驱动根本没被调到


class TestGatewayE2E(_GatewayTestBase):
    """全回路 e2e（spec T4-T7）：HTTP→ask 入队→run_once→桥认领→假驱动→answer
    入队→run_once→网关取到→响应；同 conv 续问、并发不串、失败三路（驱动炸／桥
    不挂／挂等超时）、纯 reminder 空问题、客户端断开兜底、停止收尾的在途回话。"""

    def test_same_conv_second_request_continues_topic(self):
        gw = self._mount_gateway()
        self._mount_bridge(lambda: _Sync(self.actions))
        status, _, body = self._post(gw, self._turn('第一问'))
        self.assertIn('答：第一问', body.decode('utf-8'))
        status, _, body = self._post(gw, self._turn('第二问',
                                                    history=[('第一问', '答：第一问')]))
        self.assertIn('答：第二问', body.decode('utf-8'))
        asks = [a for a in self.actions if a[0] == 'ask']
        self.assertEqual(asks, [('ask', '第一问', True), ('ask', '第二问', False)])
        # 第二问＝续问：不点新建、ctx 前缀也不进（直接打 '第二问'）

    def test_two_concurrent_requests_answer_serially_without_crossing(self):
        gw = self._mount_gateway()
        self._mount_bridge(lambda: _Sync(self.actions))
        out = {}

        def one(tag, q, conv):
            out[tag] = self._post(gw, self._turn(q, stream=False), session=conv)

        t1 = threading.Thread(target=one, args=('a', '问甲', 'conv-a'))
        t2 = threading.Thread(target=one, args=('b', '问乙', 'conv-b'))
        t1.start()
        t2.start()
        t1.join(30.0)
        t2.join(30.0)
        self.assertFalse(t1.is_alive() or t2.is_alive())
        ra = json.loads(out['a'][2].decode('utf-8'))
        rb = json.loads(out['b'][2].decode('utf-8'))
        self.assertEqual(ra['content'][0]['text'], '答：问甲')   # 各自的答案，不串
        self.assertEqual(rb['content'][0]['text'], '答：问乙')
        self.assertEqual(sorted(a[1] for a in self.actions if a[0] == 'ask'),
                         ['问乙', '问甲'])                       # 假驱动把两条都答了

    def test_driver_connect_error_returns_err_connect_text(self):
        gw = self._mount_gateway()

        class _Refuse:
            def ask(self, q, new_topic=True):
                raise ConnectError('端口不通')

        self._mount_bridge(lambda: _Refuse())
        status, _, body = self._post(gw, self._turn('问题', stream=False))
        self.assertIn(ERR_CONNECT, body.decode('utf-8'))        # 错误文本原样透传＝响亮失败

    def test_bridge_absent_returns_no_provider_auto_answer(self):
        gw = self._mount_gateway()            # 只挂网关：桥不挂
        status, _, body = self._post(gw, self._turn('问题', stream=False))
        text = body.decode('utf-8')
        self.assertIn('没有人声明这项能力', text)                # ask 机制既有代答回到会话
        self.assertIn('workbuddy问答', text)

    def test_wait_timeout_returns_timeout_text(self):
        gw = self._mount_gateway()
        self.router.stop()                    # 停路由：ask 无人处理，必超时
        with mock.patch.object(bridgegw, 'GW_WAIT_TIMEOUT', 0.2):
            status, _, body = self._post(gw, self._turn('问题', stream=False), timeout=10.0)
        self.assertIn('桥 0 秒内未归答案', body.decode('utf-8'))  # 0.2 秒取整成 0

    def test_stop_during_wait_answers_stopping_text(self):
        gw = self._mount_gateway()

        class _Hung:
            def ask(self, q, new_topic=True):
                time.sleep(5.0)
                return '迟到的答案'

        self._mount_bridge(lambda: _Hung())
        out = {}

        def go():
            out['r'] = self._post(gw, self._turn('在途问题'))

        t = threading.Thread(target=go)
        t.start()
        time.sleep(0.5)                       # 请求已进入等待期
        gw.stop()                             # 停网关：在途请求尽力回停止文本
        t.join(30.0)
        self.assertFalse(t.is_alive())
        self.assertIn(bridgegw.GW_STOPPING_TEXT, out['r'][2].decode('utf-8'))

    def test_client_disconnect_mid_stream_logged_and_server_survives(self):
        gw = self._mount_gateway()

        class _Slow:
            def ask(self, q, new_topic=True):
                time.sleep(1.0)               # 拉开等待期：ping 有得写
                return '慢答：' + q

        self._mount_bridge(lambda: _Slow())
        data = json.dumps(self._turn('慢问题'), ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(
            self._url(gw), data=data, method='POST',
            headers={'Content-Type': 'application/json',
                     'x-zcode-query-source': 'main_turn', 'x-session-id': 'sess-gw'})
        with mock.patch.object(bridgegw, 'GW_PING_INTERVAL', 0.0):
            resp = _OPENER.open(req, timeout=30.0)
            try:
                self.assertEqual(resp.headers.get('Content-Type'), 'text/event-stream')
            finally:
                resp.close()                  # 客户端中断：连接断，后续 ping/答案写入必失败
        # 写失败记一行（轮询日志最多等 5 秒）
        deadline = time.time() + 5.0
        while time.time() < deadline and not any('响应写入失败' in l for l in self.gwlog):
            time.sleep(0.05)
        self.assertTrue(any('响应写入失败' in l for l in self.gwlog))
        # 线程不崩：网关照常答下一条
        status, _, body = self._post(gw, self._turn('再来一问'))
        self.assertIn('答：再来一问', body.decode('utf-8'))

    def test_long_q_and_dense_ctx_body_stays_valid_json_under_cap(self):
        # 终审 F1 回归钉：长 q（贴代码/日志形状）＋换行密集长 ctx——编码后超
        # MAX_BODY（8000），网关预算先砍 ctx 保 q 完整；桥收到的 body 必须仍是
        # 合法 JSON 且 ≤8000（不预算的话 store 无脑截到 8000，截坏的 JSON 被桥
        # 当旧语义垃圾问题打给 WorkBuddy，还会清掉 conv 指针让下轮话题分叉）
        gw = self._mount_gateway()
        self._mount_bridge(lambda: _Sync(self.actions))
        q = '问' * 2000
        turns = [('问%d\n' % i + '行\n' * 490, '答%d\n' % i + '行\n' * 490)
                 for i in range(1, 7)]        # 6 轮换行密集历史 → compact_ctx 压满 6000 字
        payload = self._turn(q, history=turns, stream=False)
        full_ctx = compact_ctx(payload['messages'])
        self.assertGreater(len(build_body('sess-big', q, full_ctx)), 8000)  # 必须超限才有效
        with mock.patch.object(self.store, 'enqueue_ask',
                               wraps=self.store.enqueue_ask) as spy:
            status, _, body = self._post(gw, payload, session='sess-big')
        self.assertEqual(status, 200)
        self.assertEqual(spy.call_count, 1)
        sent = spy.call_args.args[3]          # 网关发进 ask 通道的正文
        self.assertLessEqual(len(sent), 8000)                 # ≤ ask 通道上限
        parsed = parse_ask_body(sent)
        self.assertIsNotNone(parsed, '入队 body 必须仍是合法协议 JSON（没被截坏）')
        self.assertEqual(parsed['conv'], 'sess-big')
        self.assertEqual(parsed['q'], q)                       # q 完整保住
        self.assertTrue(full_ctx.startswith(parsed['ctx']))    # ctx 砍剩的是前缀
        self.assertLess(len(parsed['ctx']), len(full_ctx))
        self.assertTrue(any('ask body 超限截断' in l for l in self.gwlog))  # 截断记一行
        # 回路照常走完：桥按协议解出（新 conv 带 ctx 前缀），整问完整进驱动
        asks = [a for a in self.actions if a[0] == 'ask']
        self.assertEqual(len(asks), 1)
        self.assertTrue(asks[0][1].startswith('先前对话：'))
        self.assertTrue(asks[0][1].endswith(q))
        text = json.loads(body.decode('utf-8'))['content'][0]['text']
        self.assertTrue(text.startswith('答：'))


if __name__ == '__main__':
    unittest.main()
