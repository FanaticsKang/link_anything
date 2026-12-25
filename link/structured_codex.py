"""Codex app-server 的线程校验、分支、回退与消息事件。"""
import json
from pathlib import Path

from link import providers, terminal
from link.structured_stream import BUSY, summary


def _settings(target):
    args = {'modelProvider': target['provider']}
    if target['model']:
        args['model'] = target['model']
    if not target['id'].startswith('profile:'):
        return args
    # app-server 不接受 CLI 的 --profile。仅使用已校验的本机配置名，按线程传递。
    import tomllib
    name = target['id'].split(':', 1)[1]
    home = providers._home('CODEX_HOME', '.codex')
    path = home / (name + '.config.toml')
    if path.is_symlink() or path.parent != home:
        raise ValueError('Codex 配置路径无效')
    try:
        config = tomllib.loads(path.read_text(encoding='utf-8-sig'))
        json.dumps(config, allow_nan=False)
    except (ValueError, TypeError, OSError):
        raise ValueError('无法读取独立会话的 Codex 配置') from None
    args['config'] = config
    return args


def _check(thread, root, expected=''):
    sid = terminal.session_uuid(thread.get('id'))
    if not sid or expected and sid != expected or Path(thread.get('cwd') or '') != root:
        raise RuntimeError('Codex 返回了不同的会话或项目目录')
    if thread.get('canAcceptDirectInput') is False or thread.get('parentThreadId'):
        raise RuntimeError('不能向子任务写入')
    return sid


def _item(s, item, turn_id, history=False):
    kind, ident = item['type'], item.get('id', '')
    if kind == 'userMessage':
        if history:
            text = '\n'.join(p['text'] for p in item['content'] if p.get('type') == 'text')
            s.message('user', text or '〔图片〕', ident, turn_id=turn_id)
        return
    if kind in ('agentMessage', 'plan'):
        s.message('agent' if kind == 'agentMessage' else 'progress', item.get('text', ''), ident)
        return
    if kind == 'contextCompaction':
        s.message('status', '上下文压缩', ident)
        return
    status = item.get('status', '')
    if kind == 'commandExecution':
        extra = dict(status=status, cwd=item.get('cwd'), duration_ms=item.get('durationMs'),
                     exit_code=item.get('exitCode'))
        if item.get('aggregatedOutput') is not None:
            extra['output'] = item['aggregatedOutput']
        s.tool(ident, kind, item.get('command'), **extra)
    elif kind == 'fileChange':
        changes = item.get('changes', [])
        patch = '\n'.join(f"{c.get('path', '')}\n{c.get('diff', '')}" for c in changes)
        paths = [c.get('path') for c in changes]
        names = ', '.join(paths) if all(isinstance(p, str) and p.strip() for p in paths) else ''
        s.tool(ident, kind, names, status=status, patch=patch)
    elif kind in ('mcpToolCall', 'dynamicToolCall', 'collabAgentToolCall', 'webSearch'):
        name = item.get('tool', kind)
        result = item.get('error') or item.get('result') or item.get('contentItems')
        s.tool(ident, name, name + ' ' + summary(item.get('arguments') or item.get('query', '')),
               status=status, output=summary(result) if result else '', duration_ms=item.get('durationMs'))


def start(s, argv, env, resume, fork, before):
    args = _settings(s.target)
    s.start([*argv, 'app-server', '--listen', 'stdio://'], env)
    s.call('initialize', dict(clientInfo=dict(name='link_anything', version='1.0'),
                              capabilities=dict(experimentalApi=True)))
    s.post(method='initialized')
    method = 'thread/start'
    if resume:
        # 先核对只含元数据的响应，不能用 cwd 覆盖目标后再校验。
        meta = s.call('thread/read', dict(threadId=resume, includeTurns=False))['thread']
        _check(meta, s.root, resume)
        if not fork and meta.get('modelProvider') != s.provider:
            raise RuntimeError('Codex 原会话的供应商与所选配置不符')
        if (meta.get('status') or {}).get('type') == 'active':
            raise RuntimeError('Codex 原会话仍在运行')
        method = 'thread/fork' if fork else 'thread/resume'
        args.update(threadId=resume, excludeTurns=False)
        if before:
            args['beforeTurnId'] = before
    else:
        args.update(cwd=str(s.root), threadSource='user', allowProviderModelFallback=False)
    result = s.call(method, args)
    thread = result['thread']
    s.sid = _check(thread, s.root, '' if fork else resume)
    if fork and (s.sid == resume or thread.get('forkedFromId') != resume):
        raise RuntimeError('Codex 未确认已从原会话创建分支')
    model = result.get('model')
    if result.get('modelProvider') != s.provider or not model or s.model and model != s.model:
        raise RuntimeError('Codex 实际供应商或模型不匹配')
    s.model = model
    s.resumable = bool(resume)
    s.features.update(fork=True, rewind=True, plan=True)
    if resume:
        s.features['commands'] = ['/compact']
    turns = thread.get('turns', [])
    if resume and thread.get('historyMode') == 'paginated' and not turns:
        page = s.call('thread/turns/list', dict(threadId=s.sid, limit=200, sortDirection='desc'))
        turns = list(reversed(page['data']))
    # 压缩等系统轮次没有用户消息，不能从显示行推断它们是否已结束。
    s.finished_turns = {old['id'] for old in turns}
    for old in turns:
        s.items.clear()
        for item in old.get('items', []):
            _item(s, item, old['id'], history=True)
    if resume and not turns and not before:
        s.message('status', 'Codex 未返回可显示的历史消息')
    try:
        catalog = s.call('model/list', {}, timeout=5)
    except RuntimeError:
        return
    for entry in catalog.get('data', []):
        if entry.get('model') != s.model and entry.get('id') != s.model:
            continue
        s.features['images'] = 'image' in entry.get('inputModalities', [])
        s.features['efforts'] = [e['reasoningEffort'] for e in entry.get('supportedReasoningEfforts', [])]
        break


def send(s, data, row):
    steer = data['action'] == 'steer'
    if not steer and data['text'].strip() == '/compact' and not data.get('images'):
        if not s.resumable:
            raise ValueError('请完成首轮后再压缩上下文')
        s.current = row

        def compacted(packet):
            if packet.get('error') and s.current is row:
                s.finish('failed', 'Codex 不支持本轮压缩')

        s.request('thread/compact/start', dict(threadId=s.sid), compacted)
        return
    content = [dict(type='text', text=data['text'], text_elements=[])] if data['text'] else []
    for image in data.get('images', []):
        content.append(dict(type='image', url=f"data:{image['mime']};base64,{image['data']}"))
    params = dict(threadId=s.sid, input=content, clientUserMessageId=row['id'])
    if steer:
        params['expectedTurnId'] = s.turn
    else:
        settings = dict(model=s.model, reasoning_effort=data.get('effort'), developer_instructions=None)
        params.update(collaborationMode=dict(mode='plan' if data.get('plan') else 'default', settings=settings))
        if data.get('effort'):
            params['effort'] = data['effort']

    def started(packet):
        if packet.get('error'):
            row['status'] = 'failed'
            if steer:
                s.error = 'Codex 没有接受本次追加输入'
            elif s.status in BUSY and s.current is row:
                s.finish('failed', 'Codex 没有接受本次输入')
            return
        turn = packet['result'].get('turnId') if steer else packet['result']['turn']['id']
        row['turn_id'] = turn
        # 该轮可能已结束，迟到的回执不得覆盖下一轮状态。
        if s.status in BUSY and not steer and s.current is row:
            if not turn or s.turn and turn != s.turn:
                raise ValueError('Codex 轮次不一致')
            s.turn = turn

    if not steer:
        s.current = row
    s.request('turn/steer' if steer else 'turn/start', params, started)


def interrupt(s):
    s.request_interrupt('turn/interrupt', dict(threadId=s.sid, turnId=s.turn))


def _prompt(s, method, params, uid):
    if method == 'item/permissions/requestApproval':
        permissions = {k: v for k, v in params['permissions'].items()
                       if k in ('network', 'fileSystem') and v}
        text = '\n'.join(filter(None, [params.get('reason'), params.get('cwd'), summary(permissions)]))
        options = [('accept', '仅本轮允许'), ('decline', '拒绝')] if permissions else [('decline', '拒绝')]
        s.prompt(uid, '本轮权限申请', text, lambda value: s.post(id=uid, result=dict(
            permissions=permissions if value == 'accept' else {}, scope='turn')), options)
        return
    if method == 'item/tool/requestUserInput':
        questions = []
        for q in params['questions']:
            options = [dict(id=str(i), label=o['label']) for i, o in enumerate(q.get('options') or [])]
            questions.append(dict(id=q['id'], text=q['question'], multiple=False, options=options,
                                  freeform=not options or bool(q.get('isOther')), secret=bool(q.get('isSecret'))))
        s.prompt(uid, '请回答', '', lambda values: s.post(id=uid, result={
            'answers': {k: {'answers': v} for k, v in values.items()}}), questions=questions)
        return
    if method not in ('item/commandExecution/requestApproval', 'item/fileChange/requestApproval'):
        s.prompt(uid, '此请求需在原生终端处理', method, None)
        return
    actual = params.get('availableDecisions')
    actions = ['accept', 'decline', 'cancel'] if actual is None else actual
    labels = {'accept': '仅本次允许', 'decline': '拒绝', 'cancel': '取消本轮'}
    options = [(a, labels[a]) for a in actions if isinstance(a, str) and a in labels]
    item = s.items.get(params.get('itemId'), {})
    # 工具没有正文时会回显类型名。类型名、工作目录和理由都不能作为授权范围。
    kind = method.split('/')[1]
    if item.get('name') != kind:
        item = {}
    target = item.get('text') if item.get('text') != kind else None
    if kind == 'commandExecution':
        target = params.get('command') or target
        network = params.get('networkApprovalContext')
        scoped = isinstance(network, dict) and all(isinstance(network.get(key), str) and network[key].strip()
                                                   for key in ('host', 'protocol'))
    else:
        scoped = isinstance(params.get('grantRoot'), str) and params['grantRoot'].strip()
    if not scoped and not (isinstance(target, str) and target.strip()):
        options = [entry for entry in options if entry[0] != 'accept']
    details = [target, params.get('cwd'), params.get('grantRoot'), params.get('reason'), item.get('patch')]
    for field in ('networkApprovalContext', 'additionalPermissions'):
        if params.get(field):
            details.append(summary(params[field]))
    text = '\n'.join(d for d in details if isinstance(d, str) and d)
    s.prompt(uid, '授权本次操作', text, lambda value: s.post(id=uid, result=dict(decision=value)), options)


def receive(s, packet):
    method, p = packet.get('method'), packet.get('params') or {}
    if not s.sid or p.get('threadId') != s.sid or s.status not in BUSY:
        return
    turn_id = p.get('turnId') or (p.get('turn') or {}).get('id')
    if s.turn and turn_id and s.turn != turn_id:
        return
    if turn_id in s.finished_turns or not turn_id and method in ('turn/started', 'turn/completed'):
        return
    if method == 'turn/started':
        s.turn = turn_id
        if s.current['text'].strip() != '/compact':
            s.current['turn_id'] = turn_id
    elif method == 'turn/completed':
        s.finished_turns.add(turn_id)
        status = p['turn']['status']
        s.resumable = True
        s.features['commands'] = ['/compact']
        s.finish(status if status in ('completed', 'interrupted') else 'failed',
                 'Codex 执行失败' if status == 'failed' else '')
    elif 'id' in packet:
        _prompt(s, method, p, packet['id'])
    elif method == 'serverRequest/resolved':
        s.dismiss(p['requestId'])
    elif method in ('item/started', 'item/completed'):
        _item(s, p['item'], turn_id)
    elif method in ('item/agentMessage/delta', 'item/plan/delta'):
        ident = p['itemId']
        text = s.items.get(ident, {}).get('text', '') + p['delta']
        s.message('agent' if 'agentMessage' in method else 'progress', text, ident)
    elif method == 'item/commandExecution/outputDelta':
        item = s.items.get(p['itemId'])
        if item:
            item['output'] = item.get('output', '') + p['delta']
    elif method == 'thread/tokenUsage/updated':
        usage = p['tokenUsage']
        last = usage.get('last') or {}
        s.usage = dict(input_tokens=last.get('inputTokens'), output_tokens=last.get('outputTokens'),
                       context_used=last.get('totalTokens'), context_window=usage.get('modelContextWindow'))
    elif method == 'turn/plan/updated':
        text = '\n'.join(('✓ ' if step['status'] == 'completed' else '· ') + step['step'] for step in p['plan'])
        s.message('progress', text, 'plan')
