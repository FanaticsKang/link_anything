"""bridgegw.py 纯函数区测试：允许清单分类、取当前问、reminder 剥净、本地标题、
LOCAL_MINIMAL 占位、ask body 编码、ctx 压缩三上限、SSE 帧编码、六事件序列与
非流式整段响应——断言逐字面量。夹具照 spike 实测形状（spec §3 事实 3-7）：main_turn
全量历史带 23k 环境注入、session_title 的 Generate a concise title system、
project_memory_extract 来源、content 块数组。全部纯函数零 IO：不起线程、不碰盘、
不进队列——HTTP 分流与 ask 回路是 Gateway 类（后续任务）的事。build_body 与
Task 5 的 parse_ask_body 互通钉一处（网关编码侧与桥解码侧共用同一契约）。
"""
import json
import unittest

from link.bridgegw import (LOCAL_MINIMAL, answer_events, build_body,
                           classify, compact_ctx, json_response,
                           latest_user_text, local_title, sse_chunk,
                           strip_reminders)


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


if __name__ == '__main__':
    unittest.main()
