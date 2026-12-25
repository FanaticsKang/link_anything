"""本地协议对端，仅在临时目录内运行，不接触网络或真实配置。"""
import json
import os
from pathlib import Path
import sys
import uuid


runtime = sys.argv[1]
flags = sys.argv[2:]
sid = str(uuid.uuid4())
turn = ''
model = 'gpt-test'
prompt = ''
call_id = None
old_interrupt = None
option = '["glm","test"]'
fake = os.environ.get('TEST_CLI_FAILURE', '')


def emit(**packet):
    print(json.dumps(packet), flush=True)


def reply(**result):
    emit(id=packet['id'], result=result)


def send(method, **params):
    emit(method=method, params=dict(params, threadId=sid, turnId=turn))


def finish(status='completed'):
    send('turn/completed', turn=dict(id=turn, status=status))


def thread_info(source='', turns=None):
    return dict(id=sid, cwd=os.getcwd(), modelProvider='example' if model == 'custom' else 'openai',
                forkedFromId=source or None, turns=turns or [], status={'type': 'idle'})


def codex(method, params):
    global sid, model, turn, old_interrupt
    if method == 'initialize':
        reply(userAgent='link_anything/0.180.0')
    elif method == 'thread/read':
        if fake == 'slow':
            import time
            Path('waiting').touch()
            while not Path('release').exists():
                time.sleep(.01)
        info = thread_info()
        info['id'] = params['threadId']
        if fake == 'cwd':
            info['cwd'] = str(Path.cwd().parent)
        reply(thread=info)
    elif method in ('thread/start', 'thread/resume', 'thread/fork'):
        model = params.get('model') or model
        if model == 'custom':
            assert params['config']['model_providers']['example']['base_url'] == 'http://localhost:1'
            assert params['modelProvider'] == 'example' and '--profile' not in flags
        if model == 'broken':
            emit(id=packet['id'], error={'code': -1, 'message': 'PRIVATE_ERROR'})
            return
        if method == 'thread/resume':
            sid = params['threadId']
            turn = '2'
        if fake == 'id':
            sid = str(uuid.uuid4())
        if fake == 'empty':
            sid = ''
        previous = params.get('threadId', '') if method == 'thread/fork' else ''
        history = []
        if method != 'thread/start':
            for i in range(1, 3):
                if str(i) == params.get('beforeTurnId') and not fake:
                    break
                item = dict(type='userMessage', id='u' + str(i), content=[dict(type='text', text=str(i))])
                history.append(dict(id=str(i), status='completed', items=[item]))
        info = thread_info(previous, history)
        reply(thread=info, model=model, modelProvider=info['modelProvider'])
    elif method == 'model/list':
        reply(data=[dict(model=model, inputModalities=['text', 'image'],
                         supportedReasoningEfforts=[dict(reasoningEffort='high')])])
    elif method == 'turn/start':
        turn = '3' if turn == 'compress' else str(int(turn or 0) + 1)
        text = params['input'][0]['text']
        if text == 'exit':
            sys.exit(3)
        if text == 'bad':
            emit(id=packet['id'], error={'code': -1, 'message': 'PRIVATE_ERROR'})
            return
        if text == 'late':
            emit(method='turn/completed', params=dict(threadId=sid, turn=dict(id='1', status='completed')))
        if text == 'late_compact':
            emit(method='turn/completed', params=dict(threadId=sid, turn=dict(id='compress', status='completed')))
        item = dict(id='echo', type='userMessage', content=params['input'])
        send('turn/started', turn=dict(id=turn, status='inProgress'))
        send('item/started', item=item)
        send('item/completed', item=item)
        if text == 'plan':
            assert params['collaborationMode']['mode'] == 'plan'
            assert params['effort'] == 'high'
            assert params['input'][1]['url'].startswith('data:image/png;base64,')
        if text == 'access':
            args = dict(threadId=sid, turnId=turn, itemId='access', cwd=os.getcwd(), reason='network',
                        permissions={'network': {'enabled': True}, 'fileSystem': None})
            emit(method='item/permissions/requestApproval', id=43, params=args)
        elif text == 'replace':
            args = dict(command='echo old', threadId=sid, turnId=turn, itemId='cmd')
            emit(method='item/commandExecution/requestApproval', id=42, params=args)
            args.update(command='echo replacement', availableDecisions=['decline'])
            emit(method='item/commandExecution/requestApproval', id=42, params=args)
            send('turn/plan/updated', plan=[dict(step='replaced', status='completed')])
        elif text == 'permission':
            send('item/started', item=dict(type='commandExecution', id='cmd', command='echo ok'))
            args = dict(command='echo ok', threadId=sid, turnId=turn, itemId='cmd',
                        availableDecisions=['accept', 'decline'])
            emit(method='item/commandExecution/requestApproval', id=42, params=args)
        elif text == 'question':
            args = dict(threadId=sid, turnId=turn, questions=[
                dict(id='q', question='Which?', options=[dict(label='a'), dict(label='b')], isOther=False)])
            emit(method='item/tool/requestUserInput', id=41, params=args)
        elif text == 'unknown':
            emit(method='unknown/request', id=45, params=dict(threadId=sid, turnId=turn))
        elif text not in ('wait', 'late', 'late_compact'):
            emit(method='item/agentMessage/delta', params=dict(threadId='wrong', itemId='a', delta='leak'))
            send('item/agentMessage/delta', itemId='a', delta='好')
            send('item/completed', item=dict(type='agentMessage', id='a', text='好的！'))
            send('thread/tokenUsage/updated', tokenUsage=dict(last=dict(inputTokens=7, outputTokens=2,
                 totalTokens=9), modelContextWindow=2000))
            finish()
        # 故意把回执置于事件之后。
        reply(turn=dict(id=turn, status='inProgress'))
    elif method == 'turn/steer':
        assert params['expectedTurnId'] == turn
        reply(turnId=turn)
    elif method == 'thread/compact/start':
        assert params['threadId'] == sid
        turn = 'compress'
        reply()
        send('turn/started', turn=dict(id=turn, status='inProgress'))
        send('item/started', item=dict(type='contextCompaction', id='cc'))
        send('item/completed', item=dict(type='contextCompaction', id='cc', completedAtMs=10))
        finish()
    elif method == 'turn/interrupt':
        assert params['turnId'] == turn and params['threadId'] == sid
        if fake == 'reject':
            emit(id=packet['id'], error={'code': -1})
            return
        if fake == 'delayed_reject':
            if not old_interrupt:
                old_interrupt = packet['id']
                finish('interrupted')
                return
            emit(id=old_interrupt, error={'code': -1})
            send('turn/plan/updated', plan=[dict(step='old rejection', status='completed')])
            return
        reply()
        finish('interrupted')
    elif not method and packet['id'] == 42:
        assert packet['result'] == {'decision': 'decline'}
        send('item/completed', item=dict(type='commandExecution', id='cmd', command='echo ok',
             aggregatedOutput='denied', exitCode=1, status='failed', durationMs=12))
        finish()
    elif not method and packet['id'] == 41:
        assert packet['result'] == {'answers': {'q': {'answers': ['b']}}}
        finish()
    elif not method and packet['id'] == 43:
        assert packet['result'] == {'permissions': {'network': {'enabled': True}}, 'scope': 'turn'}
        finish()
    elif 'id' in packet:
        emit(id=packet['id'], error={'code': -32601, 'message': 'unknown'})


def claude():
    global sid
    if packet['type'] == 'control_request':
        if packet['request']['subtype'] == 'interrupt' and fake == 'reject':
            emit(type='control_response', response=dict(subtype='error', request_id=packet['request_id']))
            return
        if packet['request']['subtype'] == 'initialize':
            requested = '--resume' in flags
            sid = flags[flags.index('--resume' if requested else '--session-id') + 1]
            if '--fork-session' in flags:
                sid = str(uuid.uuid4())
            source = 'resume' if requested else 'startup'
            if '--fork-session' in flags:
                source = 'fork'
            record = dict(session_id=sid, model='claude-test', source=source,
                          route=os.environ['TEST_ROUTE'])
            folder = Path(flags[flags.index('--plugin-dir') + 1])
            (folder / 'status.json').write_text(json.dumps(record), encoding='utf-8')
            assert flags[flags.index('--permission-prompt-tool') + 1] == 'stdio'
        commands = [dict(name='clear'), dict(name='compact'), dict(name='context'), dict(name='unknown')]
        emit(type='control_response', response=dict(subtype='success', request_id=packet['request_id'],
                                                    response={'models': [], 'commands': commands}))
    elif packet['type'] == 'user':
        assert packet['session_id'] == sid
        emit(type='stream_event', session_id=sid,
             event=dict(type='content_block_delta', index=0, delta=dict(type='text_delta', text='Hi')))
        emit(type='assistant', session_id=sid, message=dict(content=[
            dict(type='text', text='Hi!'), dict(type='tool_use', id='tool', name='Bash', input={'command': 'dir'})]))
        emit(type='control_request', request_id='abc',
             request=dict(subtype='can_use_tool', tool_name='Bash', input={'command': 'dir'}))
    elif packet['type'] == 'control_response':
        response = packet['response']
        assert response['request_id'] == 'abc'
        assert response['response']['updatedInput'] == {'command': 'dir'}
        emit(type='user', session_id=sid, message=dict(content=[
            dict(type='tool_result', tool_use_id='tool', content='ok')]))
        emit(type='result', session_id=sid, subtype='success', result='Hi!',
             usage=dict(input_tokens=10, output_tokens=4))


def config():
    return [dict(id='model', currentValue=option, options=[
        dict(group='glm', options=[dict(value='["glm","test"]'), dict(value='["glm","next"]')])]),
        dict(id='reasoning_effort', currentValue='high', options=[dict(value='high')])]


def dsh(method, params):
    global sid, option, call_id
    assert packet['jsonrpc'] == '2.0'
    if method == 'initialize':
        assert '--profile' in flags and 'acp' in flags
        reply(protocolVersion=1, agentCapabilities=dict(promptCapabilities={'image': False},
                                                       sessionCapabilities={'resume': {}}))
    elif method == 'session/new':
        reply(sessionId=sid, configOptions=config())
    elif method == 'session/resume':
        sid = params['sessionId']
        reply(configOptions=config())
    elif method == 'session/set_config_option':
        assert params['sessionId'] == sid
        if params['configId'] == 'model':
            option = params['value']
            if fake in ('lost_reply', 'restore_failed') and json.loads(option)[1] == 'next':
                return
            if fake == 'restore_failed':
                emit(id=packet['id'], error={'code': -1})
                return
        reply(configOptions=config())
    elif method == 'session/prompt':
        assert params['sessionId'] == sid
        call_id = packet['id']
        if fake == 'lost_reply':
            assert json.loads(option)[1] == 'test'
        if fake == 'late_config':
            option = '["glm","next"]'
            emit(method='session/update', params=dict(sessionId=sid, update=dict(
                sessionUpdate='config_option_update', configOptions=config())))
        emit(method='session/update', params=dict(sessionId=sid, update=dict(
            sessionUpdate='available_commands_update', availableCommands=[dict(name='test'), dict(name='bad cmd')])))
        for part in ['好', '的']:
            emit(method='session/update', params=dict(sessionId=sid, update=dict(
                sessionUpdate='agent_message_chunk', content=dict(type='text', text=part))))
        emit(method='session/update', params=dict(sessionId=sid, update=dict(
            sessionUpdate='tool_call', toolCallId='x', title='Bash', rawInput={'command': 'dir'})))
        emit(method='session/request_permission', id='acp', params=dict(sessionId=sid,
             toolCall={'toolCallId': 'x'}, options=[dict(optionId='once', kind='allow_once', name='Allow')]))
    elif not method:
        assert packet['result'] == {'outcome': {'outcome': 'selected', 'optionId': 'once'}}
        emit(id=call_id, result=dict(stopReason='end_turn'))
    elif method == 'session/cancel':
        emit(id=call_id, result=dict(stopReason='cancelled'))


for line in sys.stdin.buffer:
    packet = json.loads(line)
    if runtime == 'claude':
        claude()
    else:
        (codex if runtime == 'codex' else dsh)(packet.get('method'), packet.get('params', {}))
