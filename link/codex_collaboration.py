"""原线程身份和发起命令核验。实测版本不能证明无工具采样，跨机只允许探测。"""
import json
import re
import shlex

from link import consult_runtime, transcript
from link.ported import valid_key


def state(row: dict) -> str:
    try:
        with consult_runtime._session(row) as (rpc, status):
            if status == 'idle':
                consult_runtime._latest(rpc, row['sid'])
            return status
    except ValueError as exc:
        return 'busy' if str(exc) == 'busy' else 'unavailable'


def _active(row):
    # 监控中的运行标识和未读记录只可阻止投递，不能替代原端正在执行的证据。
    native = dict(row, task=None, cursor=None)
    with consult_runtime._session(native) as (rpc, status):
        if status != 'busy':
            return None
        turn, = rpc('thread/turns/list', threadId=row['sid'], limit=1, sortDirection='desc',
                    itemsView='notLoaded')['data']
        if turn['status'] != 'inProgress' or not valid_key(turn['id']):
            return None
        return turn['id']


def _command(payload, op, target, body):
    if (payload.get('type') not in ('function_call', 'custom_tool_call')
            or payload.get('name') not in ('exec_command', 'exec', 'shell', 'shell_command')):
        return False
    command = payload.get('input')
    if not command:
        params = json.loads(payload['arguments'])
        command = params.get('cmd') or params.get('command')
    if isinstance(command, str):
        # 只认独立的直接调用，不能从打印、注释、引文或另一条命令里截取。
        if '\n' in command or '\r' in command:
            return False
        command = shlex.split(command, posix=False)
        if command[:1] == ['&']:
            command = command[1:]
        command = [s[1:-1] if s.startswith(("'", '"')) and s[-1] == s[0] else s for s in command]
    if (not isinstance(command, list) or not command
            or not re.fullmatch(r'(?:[^;&|<>$\x60\r\n]*[\\/])?python(?:3(?:\.\d+)?)?(?:\.exe)?',
                                command[0], re.IGNORECASE)):
        return False
    expected = ['-m', 'link.cli', 'consult', op]
    if op != 'pairs':
        expected.append(target)
    if op in ('send', 'respond'):
        return command[1:-2] == expected and command[-2] == '--body' and command[-1] in (body, '-')
    return command[1:] == expected


def _pending(row, turn_id, call=None, command=None):
    path = consult_runtime._local(row)
    active = pending = False
    cursor = {}
    with path.open('rb') as stream:
        size = transcript._stat(stream, path).st_size
        for entry in transcript._records(stream, size, path, cursor):
            data = entry.get('payload', {})
            if data.get('thread_id', row['sid']) != row['sid']:
                return False
            kind = data.get('type')
            if entry.get('type') == 'event_msg':
                if kind == 'task_started':
                    active, pending = data.get('turn_id') == turn_id, False
                elif kind in ('task_complete', 'turn_complete', 'turn_aborted', 'error'):
                    active = False
                continue
            if (active and call and entry.get('type') == 'response_item' and data.get('call_id') == call):
                pending = data.get('turn_id', turn_id) == turn_id and _command(data, *command)
        if (cursor.get('offset') != size or cursor.get('partial')
                or transcript._stat(stream, path).st_size != size):
            return False
    return active and (not call or pending)


def turn_active(row: dict, turn_id: str) -> bool:
    try:
        return valid_key(turn_id) and _active(row) == turn_id and _pending(row, turn_id)
    except consult_runtime._ERRORS:
        return False


def invocation(row: dict, op: str, target='', body=None):
    """返回已核实的原生轮次和未结束调用编号，只能在本机使用。"""
    if (op not in ('pairs', 'send', 'respond', 'result') or (op != 'pairs' and not valid_key(target))
            or (op in ('send', 'respond') and (not isinstance(body, str) or not body.strip()))):
        return None
    try:
        call = consult_runtime.invocation(row, op, target)
        if not call:
            return None
        turn_id = _active(row)
        if turn_id and _pending(row, turn_id, call, (op, target, body)):
            return turn_id, call
    except consult_runtime._ERRORS:
        return None
    return None
