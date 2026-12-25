"""Claude Code 的 stream-json 和主机授权协议。"""
import uuid

from link import providers, terminal
from link.structured_stream import BUSY, summary


def start(s, argv, env, resume, fork, before):
    args = providers.prepare('claude', argv, env, s.folder, s.target, resume, s.root)
    args.extend(['--print', '--verbose', '--input-format', 'stream-json', '--output-format', 'stream-json',
                 '--include-partial-messages', '--permission-prompt-tool', 'stdio'])
    expected = resume
    if fork:
        args.append('--fork-session')
    elif not resume:
        expected = str(uuid.uuid4())
        args.extend(['--session-id', expected])
    s.start(args, env)
    hello = s.call('initialize', {})
    record = providers.status('claude', s.folder)
    s.sid = terminal.session_uuid(record.get('session_id'))
    source = 'fork' if fork else 'resume' if resume else 'startup'
    if not s.sid or record.get('source') != source:
        raise RuntimeError('Claude Code 未确认原生会话来源')
    if fork and s.sid == expected or not fork and s.sid != expected:
        raise RuntimeError('Claude Code 未确认原生会话身份')
    if record.get('route') != s.target['route']:
        raise RuntimeError('Claude Code 实际供应商或认证方式不匹配')
    model = record.get('model') or next((m.get('resolvedModel') for m in hello.get('models', [])
                                         if m.get('value') == (s.model or 'default')), '')
    if s.model and s.model != model:
        raise RuntimeError('Claude Code 未确认目标模型')
    s.model = model or ''
    s.features.update(images=True, fork=True, plan=True)
    s.features['commands'] = ['/' + c['name'] for c in hello.get('commands', [])
                              if c.get('name') in ('compact', 'context')]
    s.plan = hello.get('current_permission_mode') == 'plan'
    s.resumable = bool(resume and not fork)


def send(s, data, row):
    plan = bool(data.get('plan'))
    if plan != s.plan:
        s.call('set_permission_mode', dict(mode='plan' if plan else 'manual'))
        s.plan = plan
    content = [dict(type='text', text=data['text'])] if data['text'] else []
    for image in data.get('images', []):
        source = dict(type='base64', media_type=image['mime'], data=image['data'])
        content.append(dict(type='image', source=source))
    s.partial = {}
    s.post(type='user', uuid=str(uuid.uuid4()), session_id=s.sid, parent_tool_use_id=None,
           message=dict(role='user', content=content))


def interrupt(s):
    def received(packet):
        if packet.get('error') and s.status == 'interrupting':
            s.status, s.error = 'running', 'Claude Code 拒绝中断，请等待该轮结束'
    s.request('interrupt', {}, received)


def _control(s, packet):
    uid, req = packet['request_id'], packet['request']
    if req['subtype'] != 'can_use_tool':
        s.prompt(uid, '请在原生终端处理', req['subtype'], None)
        return
    name, args = req['tool_name'], req['input']

    def respond(value):
        updated = args
        if isinstance(value, dict):
            answers = {q['question']: ', '.join(value[str(i)]) for i, q in enumerate(args['questions'])}
            updated = dict(args, answers=answers)
        result = (dict(behavior='deny', message='User denied this action') if value == 'deny' else
                  dict(behavior='allow', updatedInput=updated))
        s.post(type='control_response', response=dict(subtype='success', request_id=uid, response=result))

    if name == 'AskUserQuestion' and args.get('questions'):
        questions = []
        for i, q in enumerate(args['questions']):
            options = [dict(id=str(j), label=opt['label']) for j, opt in enumerate(q['options'])]
            questions.append(dict(id=str(i), text=q['question'], options=options,
                                  multiple=bool(q.get('multiSelect')), freeform=True))
        s.prompt(uid, '请回答', '', respond, questions=questions)
        return
    s.prompt(uid, name, summary(args), respond, [('allow', '仅本次允许'), ('deny', '拒绝')])


def _message(s, packet):
    assistant = packet['type'] == 'assistant'
    role = 'status' if packet['message'].get('model') == '<synthetic>' else 'agent'
    for index, part in enumerate(packet['message'].get('content') or []):
        if not isinstance(part, dict):
            continue
        if assistant and part['type'] == 'text':
            row = s.partial.pop(index, None)
            if row:
                row['text'] = part['text']
            else:
                s.message(role, part['text'])
        elif assistant and part['type'] == 'tool_use':
            args = part.get('input', {})
            s.tool(part['id'], part['name'], part['name'] + ' ' + summary(args), status='running')
        elif not assistant and part['type'] == 'tool_result':
            content = part.get('content', '')
            if isinstance(content, list):
                content = '\n'.join(item['text'] for item in content if item.get('type') == 'text')
            s.tool(part['tool_use_id'], '', '', output=content,
                   status='failed' if part.get('is_error') else 'completed')
    if assistant:
        s.partial.clear()


def receive(s, packet):
    if packet.get('parent_tool_use_id') or s.status not in BUSY:
        return
    if packet.get('session_id') and packet['session_id'] != s.sid:
        raise RuntimeError('Claude Code 原生会话已改变')
    kind = packet.get('type')
    if kind == 'control_request':
        _control(s, packet)
    elif kind == 'control_cancel_request':
        s.dismiss(packet['request_id'])
    elif kind in ('assistant', 'user'):
        _message(s, packet)
    elif kind == 'stream_event':
        event = packet['event']
        delta = event.get('delta', {})
        if event['type'] == 'content_block_delta' and delta.get('type') == 'text_delta':
            index = event['index']
            if index not in s.partial:
                s.partial[index] = s.message('agent', '')
            s.partial[index]['text'] += delta['text']
    elif kind == 'system' and packet.get('subtype') == 'compact_boundary':
        s.message('status', '上下文已压缩', 'compact')
    elif kind == 'system' and packet.get('status') == 'compacting':
        s.message('status', '正在压缩上下文', 'compact')
    elif kind == 'system' and packet.get('subtype') in ('task_started', 'task_progress', 'task_notification'):
        text = packet.get('description') or packet.get('summary')
        if text:
            s.message('progress', text, packet.get('task_id', ''))
    elif kind == 'system' and packet.get('subtype') == 'init':
        s.model = packet.get('model') or s.model
    elif kind == 'result':
        usage = packet.get('usage') or {}
        s.usage = {k: usage[k] for k in ('input_tokens', 'output_tokens') if k in usage}
        model = (packet.get('modelUsage') or {}).get(s.model, {})
        if model.get('contextWindow'):
            s.usage['context_window'] = model['contextWindow']
        if s.status == 'interrupting':
            s.finish('interrupted')
        elif packet.get('is_error') or packet.get('subtype') != 'success':
            s.finish('failed', 'Claude Code 执行失败，请检查登录和供应商配置')
        else:
            s.resumable = True
            s.finish('completed')
