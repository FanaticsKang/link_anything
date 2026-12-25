"""dsh ACP 的进程级配置、会话更新与权限回调。"""
import json
from pathlib import Path
import re

from link import terminal
from link.adapters import node_argv
from link.structured_stream import BUSY, summary


CONFIG_TIMEOUT = 20


def launch_argv(folder):
    node, script = node_argv('dsh', '@deepseek-ai/dsh/lib/bin.js')
    entry = Path(__file__).parent / 'adapters' / 'structured_dsh.mjs'
    return [node, str(entry), script, str(folder), '--profile', 'acp']


def _configure(s, options, expected=None):
    option = next((entry for entry in options if entry['id'] == 'model'), None)
    if not option:
        raise RuntimeError('dsh 未返回当前模型')
    pair = json.loads(option['currentValue'])
    if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(x, str) and x for x in pair):
        raise RuntimeError('dsh 模型路由无效')
    if expected and tuple(pair) != expected:
        raise RuntimeError('dsh 未确认目标供应商和模型')
    s.provider, s.model = pair
    s.routes = {}
    for group in option['options']:
        for item in group.get('options', [group]):
            route = json.loads(item['value'])
            s.routes[tuple(route)] = item['value']
    effort = next((entry for entry in options if entry['id'] == 'reasoning_effort'), {})
    s.features['efforts'] = [o['value'] for o in effort.get('options', []) if o.get('value')]
    s.effort = effort.get('currentValue', '')


def _set(s, name, value):
    params = dict(sessionId=s.sid, configId=name, value=value)
    result = s.call('session/set_config_option', params, timeout=CONFIG_TIMEOUT)
    try:
        _configure(s, result['configOptions'], s.pending_route or (s.provider, s.model))
    except (KeyError, TypeError, ValueError, AttributeError, RuntimeError) as exc:
        if name == 'reasoning_effort':
            # 调整强度没有模型切换的回设流程，路由无法核实时必须停止后续写入。
            s.stop('dsh 调整推理强度后无法核实当前供应商和模型，请重新打开会话')
            raise RuntimeError(s.error) from None
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError('dsh 未返回有效的配置确认') from None


def select(s, target, force=False):
    if not target['provider']:
        raise ValueError('请选择明确的 dsh 供应商和模型')
    pair = (target['provider'], target['model'])
    if pair not in s.routes:
        raise ValueError('当前 dsh ACP 会话不支持该模型')
    with s.changed:
        if force or (s.provider, s.model) != pair:
            s.pending_route = pair
            try:
                _set(s, 'model', s.routes[pair])
            finally:
                s.pending_route = None
        s.target = target


def start(s, argv, env, resume, fork, before):
    env.pop('DSH_PERMISSION_MODE', None)
    s.start(launch_argv(s.folder), env)
    hello = s.call('initialize', dict(protocolVersion=1, clientCapabilities={},
                                     clientInfo=dict(name='link_anything', version='1.0')), timeout=45)
    caps = hello.get('agentCapabilities', {})
    if hello.get('protocolVersion') != 1:
        raise RuntimeError('不支持此 ACP 协议版本')
    s.features['images'] = bool(caps.get('promptCapabilities', {}).get('image'))
    s.resumable = 'resume' in caps.get('sessionCapabilities', {})
    params = dict(cwd=str(s.root), mcpServers=[])
    if resume:
        if not s.resumable:
            raise RuntimeError('此版本的 dsh 不支持会话恢复')
        params['sessionId'] = resume
    result = s.call('session/resume' if resume else 'session/new', params)
    s.pending_route = None
    # ACP 的 session/resume 成功应答不重复 ID，服务端已按 sessionId 和 cwd 核验。
    s.sid = terminal.session_uuid(result.get('sessionId', resume))
    if not s.sid or resume and s.sid != resume:
        raise RuntimeError('dsh 返回的会话身份不匹配')
    _configure(s, result['configOptions'])
    if s.target['provider']:
        select(s, s.target)


def send(s, data, row):
    if data.get('effort') and data['effort'] != s.effort:
        _set(s, 'reasoning_effort', data['effort'])
        if s.effort != data['effort']:
            raise RuntimeError('dsh 未确认推理强度')
    content = [dict(type='text', text=data['text'])] if data['text'] else []
    content.extend(dict(type='image', mimeType=i['mime'], data=i['data']) for i in data.get('images', []))

    def received(packet):
        reason = (packet.get('result') or {}).get('stopReason')
        if reason == 'cancelled':
            s.finish('interrupted')
        elif reason == 'end_turn':
            s.finish('completed')
        else:
            s.finish('failed', 'dsh 本轮未完成，请检查模型和认证配置')

    s.request('session/prompt', dict(sessionId=s.sid, prompt=content), received)


def interrupt(s):
    s.post(method='session/cancel', params=dict(sessionId=s.sid))


def receive(s, packet):
    p = packet.get('params') or {}
    if not s.sid or p.get('sessionId') != s.sid:
        return
    method = packet.get('method')
    update = p.get('update', {})
    kind = update.get('sessionUpdate')
    if kind == 'config_option_update':
        # 无请求编号的通知不能当作切换回执，迟到的不同路由必须停止写入。
        try:
            _configure(s, update['configOptions'], s.pending_route or (s.provider, s.model))
        except RuntimeError:
            s.stop('dsh 路由已改变，无法核实当前供应商，请重新打开会话')
        return
    if kind == 'available_commands_update':
        s.features['commands'] = ['/' + c['name'] for c in update.get('availableCommands', [])
                                  if re.fullmatch(r'[\w:-]+', c.get('name', ''))]
        return
    if s.status not in BUSY:
        return
    if method == 'session/request_permission':
        tool = p['toolCall']
        row = s.items.get(tool['toolCallId'], {})
        uid = packet['id']
        text = row.get('text') or summary(tool.get('rawInput', ''))
        options = [(o['optionId'], o['name']) for o in p['options']
                   if o['kind'] in ('allow_once', 'reject_once') and (text or o['kind'] == 'reject_once')]
        s.prompt(uid, row.get('name') or '授权本次操作', text, lambda value: s.post(
            id=uid, result=dict(outcome=dict(outcome='selected', optionId=value))), options)
    elif kind == 'agent_message_chunk':
        block = update['content']
        if block.get('type') == 'text':
            if s.turns and s.turns[-1]['role'] == 'agent':
                s.turns[-1]['text'] += block['text']
            else:
                s.message('agent', block['text'])
    elif kind in ('tool_call', 'tool_call_update'):
        extra = dict(status=update.get('status', ''))
        if 'content' in update:
            extra['output'] = '\n'.join(x.get('content', {}).get('text', '') for x in update['content']
                                       if x.get('type') == 'content')
        s.tool(update['toolCallId'], update.get('title'), summary(update.get('rawInput', '')), **extra)
    elif kind == 'usage_update':
        s.usage = dict(context_used=update.get('used'), context_window=update.get('size'))
    elif kind == 'plan':
        s.message('progress', '\n'.join(x['content'] for x in update['entries']), 'plan')
