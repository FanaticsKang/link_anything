"""把已核对归属的本地记录按原始顺序投影为对话，不保留模型内部上下文。"""
from collections import OrderedDict, deque
from datetime import datetime
import difflib
import hashlib
import json
import os
from pathlib import Path
import re

from link.providers import MODEL_ID

MAX_CACHE_BYTES = 4 * 1024**2
MAX_ROW_BYTES = 256 * 1024
MAX_ROWS = 5000
ROUND_MARGIN = 32


def _object(value):
    return value if isinstance(value, dict) else {}


def native_path(value):
    if os.name == 'nt' and isinstance(value, str):
        value = value.removeprefix('\\\\?\\')
    return Path(value)


def _blocks(value):
    for block in value if isinstance(value, list) else [value]:
        if isinstance(block, str):
            yield dict(type='text', text=block)
        elif isinstance(block, dict):
            yield block


def _text(value):
    return '\n'.join(part['text'] for part in _blocks(value)
                     if part.get('type') in ('text', 'Text', 'input_text', 'output_text', 'summary_text')
                     and isinstance(part.get('text'), str))


def _string(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _usage(data, **fields):
    result = {}
    for key, alias in [('input_tokens', 'inputTokens'), ('output_tokens', 'outputTokens')]:
        value = data.get(key, data.get(alias))
        if type(value) is int and value >= 0:
            result[key] = value
    for key, value in fields.items():
        if (key == 'model' and isinstance(value, str) and MODEL_ID.fullmatch(value)) or (type(value) is int and value >= 0):
            result[key] = value
    return result


def _edit_patch(fields):
    path = fields.get('file_path', fields.get('filePath'))
    before = fields.get('old_string', fields.get('oldString'))
    after = fields.get('new_string', fields.get('newString'))
    if not all(isinstance(s, str) for s in (path, before, after)):
        return ''
    return '\n'.join(difflib.unified_diff(before.splitlines(), after.splitlines(), path, path, lineterm=''))


def _file_changes(changes):
    lines = []
    for path, change in _object(changes).items():
        change = _object(change)
        lines.append(path)
        if isinstance(change.get('unified_diff'), str):
            lines.append(change['unified_diff'])
        elif isinstance(change.get('content'), str):
            prefix = '-' if change.get('type') == 'delete' else '+'
            lines.extend(prefix + line for line in change['content'].splitlines())
    return '\n'.join(lines)


def _claude_prompt(text):
    # 仅解包完整粘贴块。正文内引用的标签和斜杠命令照原样保留。
    paste = re.fullmatch(r'<pasted_content( id="[^"<>\r\n]{1,64}"|)>\r?\n(.*?)\r?\n</pasted_content\1>',
                         text, re.DOTALL)
    if paste:
        return paste[2]
    bash = re.fullmatch(r'<bash-input>(.*?)</bash-input>', text, re.DOTALL)
    if bash:
        return '!' + bash[1]
    command = re.fullmatch(r'<command-name>(/[^<\s]+)</command-name>\s*'
                           r'<command-message>[^<]*</command-message>'
                           r'(?:\s*<command-args>(.*?)</command-args>)?', text, re.DOTALL)
    if command:
        return command[1] + (' ' + command[2] if command[2] else '')
    if text.lstrip().startswith(('<task-notification>', '<local-command-caveat>')):
        return ''
    return re.sub(r'^\s*<system-reminder>.*?</system-reminder>(?:\r?\n)?', '', text, flags=re.DOTALL)


def _dsh_id(data):
    if type(data.get('turn')) is int and type(data.get('step')) is int:
        return f"dsh:turn:{data['turn']}:{data['step']}"
    return ''


def _codex_echoes(events, responses):
    """在同轮、同角色、同文的两路消息中，找出本次展示可隐藏的回显。"""
    sides = ((events, responses), (responses, events))
    # 相同原生编号已在解析时合并。剩余带编号的消息只能和无编号的消息配对。
    for source, other in sides:
        for (phase, native), rows in source.items():
            if not phase or not native:
                continue
            echoes = other.get((phase, False))
            while rows and echoes:
                yield max(rows.popleft(), echoes.popleft())[1]

    # 暂存同阶段、都无编号的配对，剩余明确阶段的消息优先接收带编号的无阶段回显。
    paired = []
    for (phase, native), rows in events.items():
        if not phase or native:
            continue
        echoes = responses.get((phase, False))
        while rows and echoes:
            paired.append(max(rows.popleft(), echoes.popleft())[1])
    for source, other in sides:
        echoes = other.get(('', True))
        for (phase, native), rows in source.items():
            if not phase or native:
                continue
            while rows and echoes:
                rows.popleft()
                yield echoes.popleft()[1]

    # 通用回显先留给明确阶段的消息，再与无阶段的编号消息配对。
    for source, other in sides:
        echoes = other.get(('', False))
        for (phase, _), rows in source.items():
            if not phase:
                continue
            while rows and echoes:
                rows.popleft()
                yield echoes.popleft()[1]
        rows = source.get(('', True))
        while rows and echoes:
            yield max(rows.popleft(), echoes.popleft())[1]

    # 通用回显耗尽后，只有两侧仍各缺一条回显时，拆开同阶段配对才能增加配对数。
    left, right = events.get(('', True)), responses.get(('', True))
    for uid in paired:
        if left and right:
            yield left.popleft()[1]
            yield right.popleft()[1]
        else:
            yield uid

    left, right = events.get(('', False)), responses.get(('', False))
    while left and right:
        yield max(left.popleft(), right.popleft())[1]


class TranscriptDecoder:
    """对同一文件逐行更新。按消息标识覆盖，顺序由首次出现的位置决定。"""

    def __init__(self, runtime, root, sid, capacity):
        self.runtime, self.root, self.sid = runtime, root, sid
        self.capacity = capacity
        self.discarded = 0
        self._rows = OrderedDict()
        self.sizes = {}
        self.total_bytes = 0
        self.usage = {}
        self.line = 0
        self.verified = False
        self.paginated = False
        self.turn = ''
        self.pending = {'event_msg': {}, 'response_item': {}}
        self.branch = {}
        self.rebuild = False

    def _discard(self, uid):
        self._rows.pop(uid, None)
        self.total_bytes -= self.sizes.pop(uid, 0)
        for pending in self.pending.values():
            pending.pop(uid, None)

    def _store(self, uid, row):
        # 以含转义的 JSON 大小做保守预算。工具更新和首次插入都必须核算。
        if not isinstance(uid, str) or len(uid) > 1024:
            raise ValueError()
        size = len(json.dumps(row)) + 2
        if size > MAX_ROW_BYTES:
            row = dict(id=uid, role='status', state='truncated', text='单条记录过长，请回到原终端查看完整内容')
            size = len(json.dumps(row)) + 2
        self._rows[uid] = row
        self.total_bytes += size - self.sizes.get(uid, 0)
        self.sizes[uid] = size
        # Codex 每条可见消息最多对应两路原始记录，字节预算仍按实际缓存计算。
        max_rows = min(self.capacity + ROUND_MARGIN, MAX_ROWS) * (2 if self.runtime == 'codex' else 1)
        while len(self._rows) > max_rows or self.total_bytes > MAX_CACHE_BYTES:
            self._discard(next(iter(self._rows)))
            self.discarded += 1

    def add(self, uid, role, text, **fields):
        if isinstance(text, str) and text.strip():
            if role == 'user' and uid not in self._rows and self.runtime != 'codex':
                self.usage = {}
                self.turn = uid
            self._store(uid, dict(id=uid, role=role, text=text, **fields))

    def status(self, uid, state):
        text = {'interrupted': '本轮已中止', 'completed': '本轮已完成', 'compacted': '上下文已压缩',
                'failed': '本轮执行失败', 'resumed': '已恢复会话'}[state]
        self.add(uid, 'status', text, state=state)

    def plan(self, fields):
        # 计划工具和公开事件提供的是全量快照。同一轮的更新覆盖旧清单。
        if isinstance(fields, str):
            try:
                fields = json.loads(fields)
            except ValueError:
                return
        fields = _object(fields)
        tasks = fields.get('plan', fields.get('todos', fields.get('steps')))
        if not isinstance(tasks, list):
            return
        uid = 'plan:' + self.turn
        if not tasks:
            self._discard(uid)
            return
        lines = []
        for task in tasks:
            item = _object(task)
            label = item.get('step') or item.get('content') or item.get('title')
            if not isinstance(label, str) or not label.strip():
                continue
            status = item.get('status')
            mark = 'x' if status in ('completed', 'done') else ' '
            suffix = {'in_progress': '（进行中）', 'inProgress': '（进行中）',
                      'failed': '（失败）', 'skipped': '（已跳过）'}.get(status, '')
            lines.append(f'- [{mark}] {label}{suffix}')
        self.add(uid, 'progress', '\n'.join(lines), name='计划')

    def tool(self, call_id, name=None, args=None, output=None, patch='', **fields):
        if not isinstance(call_id, str) or not call_id:
            return
        uid = 'tool:' + call_id
        row = self._rows.get(uid, dict(id=uid, role='tool', call_id=call_id, name='', text='', output='', patch=''))
        if row.get('state') == 'truncated':
            return
        if isinstance(name, str) and name:
            row['name'] = name
        if args is not None:
            row['text'] = _string(args)
            if name in ('update_plan', 'update_steps', 'TodoWrite'):
                self.plan(args)
        if output is not None:
            row['output'] = _text(output)
        if patch:
            row['patch'] = patch
        if fields.get('error') is True:
            fields['error'] = '工具调用失败'
        row.update({key: value for key, value in fields.items() if isinstance(value, (str, bool, int))})
        self._store(uid, row)

    def append(self, record):
        self.line += 1
        if not isinstance(record, dict) or not isinstance(record.get('type'), str):
            raise ValueError()
        if self.runtime == 'claude':
            self.claude(record)
            return
        codex = self.runtime == 'codex'
        header = 'session_meta' if codex else 'session'
        if self.line == 1:
            meta = _object(record.get('payload')) if codex else record
            if (record['type'] != header or meta.get('id') != self.sid or native_path(meta.get('cwd', '')) != self.root
                    or meta.get('origin') == 'subagent' or meta.get('delegationDepth', 0) != 0
                    or 'subagent' in _object(meta.get('source'))):
                raise ValueError()
            if not codex and (type(meta.get('version', 0)) is not int or not 0 <= meta.get('version', 0) <= 4):
                raise ValueError()
            self.paginated = meta.get('history_mode') == 'paginated'
            self.verified = True
            return
        if record['type'] == header:
            raise ValueError()
        if codex:
            self.codex(record)
        else:
            self.dsh(record)

    def claude(self, row):
        role = row['type']
        if row.get('isSidechain') or role not in ('user', 'assistant', 'system', 'attachment'):
            return
        if ('sessionId' in row and row['sessionId'] != self.sid) or ('cwd' in row and native_path(row['cwd']) != self.root):
            raise ValueError()
        if row.get('sessionId') and row.get('cwd'):
            self.verified = True
        if not self.verified:
            return
        uid = row.get('uuid') or f'claude:{self.line}'
        parent = row.get('parentUuid')
        # 保留所有已核验分支的父指针和行号。用户可在后续追加中重新接回旧分支。
        if not isinstance(uid, str) or len(uid) > 128 or len(self.branch) >= 131072:
            raise ValueError()
        if uid not in self.branch:
            previous = next(reversed(self.branch), None)
            if row.get('subtype') == 'compact_boundary' or parent not in self.branch:
                parent = previous
            self.rebuild |= parent != previous
            self.branch[uid] = parent, self.line
        if role == 'system':
            state = {'compact_boundary': 'compacted', 'resume': 'resumed'}.get(row.get('subtype'))
            if state:
                self.status(uid, state)
            return
        message = _object(row.get('message'))
        if role == 'attachment':
            attachment = _object(row.get('attachment'))
            if (attachment.get('type') == 'queued_command' and attachment.get('commandMode') == 'prompt'
                    and _object(attachment.get('origin')).get('kind', 'human') == 'human'):
                self.add(uid, 'user', _text(attachment.get('prompt')))
            return
        if row.get('interruptedMessageId'):
            self.status(uid, 'interrupted')
            return
        if row.get('isApiErrorMessage'):
            self.status(uid, 'failed')
            return
        hidden = (row.get('isMeta') or row.get('isCompactSummary') or row.get('isSynthetic')
                  or message.get('model') == '<synthetic>' or _object(row.get('origin')).get('kind') == 'task-notification')
        if role == 'assistant' and not hidden:
            self.usage = _usage(_object(message.get('usage')), model=message.get('model'))
        prompts = []
        for index, part in enumerate(_blocks(message.get('content'))):
            key = f'{uid}:{index}'
            kind = part.get('type')
            if kind == 'tool_result':
                detail = _object(row.get('toolUseResult'))
                self.tool(part.get('tool_use_id'), output=part.get('content'), error=part.get('is_error'),
                          duration_ms=detail.get('durationMs'), patch=_edit_patch(detail))
            elif kind == 'tool_use' and role == 'assistant':
                args = part.get('input')
                self.tool(part.get('id'), part.get('name'), args, patch=_edit_patch(_object(args)))
            elif not hidden and kind == 'text' and isinstance(part.get('text'), str):
                text = part['text']
                if role == 'assistant':
                    if message.get('id') and type(part.get('index')) is int:
                        key = f"claude:{message['id']}:{part['index']}"
                    self.add(key, 'agent', text)
                elif text.startswith(('<local-command-stdout>', '<local-command-stderr>')):
                    self.add(key, 'status', re.sub(r'</?local-command-std(out|err)>', '', text))
                else:
                    prompt = _claude_prompt(text)
                    if prompt:
                        prompts.append(prompt)
        if prompts:
            self.add(uid, 'user', '\n'.join(prompts))

    @property
    def rows(self):
        # 编号不全时只在当前视图配对，后续记录仍可补上真实阶段或编号。
        if not all(self.pending.values()):
            return self._rows
        groups = {}
        for source, pending in self.pending.items():
            for key, (scope, phase, native, line) in pending.items():
                group = groups.setdefault(scope, {})
                queues = group.setdefault(source, {})
                queues.setdefault((phase, bool(native)), deque()).append((line, key))
        view = self._rows.copy()
        for group in groups.values():
            if len(group) < 2:
                continue
            for uid in _codex_echoes(group['event_msg'], group['response_item']):
                del view[uid]
        return view

    def codex_message(self, source, data, role, text):
        if not text.strip():
            return
        explicit = data.get('id') or data.get('message_id')
        phase = data.get('phase') or ''
        visible = 'progress' if phase == 'commentary' else role
        if not isinstance(phase, str) or len(phase) > 64 or not isinstance(self.turn, str) or len(self.turn) > 256:
            raise ValueError()
        uid = f'codex:{self.turn}:{role}:{phase}:{explicit}' if explicit else f'codex:{self.line}'
        if source not in self.pending:
            self.add(uid, visible, text)
            return
        # 展示可能截断长文。按原始文本摘要、轮次和角色识别同文，不缓存额外正文。
        scope = self.turn, role, hashlib.sha256(text.encode()).digest()
        other = self.pending['response_item' if source == 'event_msg' else 'event_msg']
        match = explicit and next((key for key, (prior, stage, native, _) in other.items()
                                   if native == explicit and scope[:2] == prior[:2]
                                   and (not phase or not stage or phase == stage)), None)
        if match:
            _, stage, _, _ = other.pop(match)
            old = self._rows[match]
            if phase and not stage:
                # 原生编号已核实，内容由正式记录提供，位置和展示编号跟随明确阶段。
                self._discard(match)
                match = uid
            if source == 'response_item':
                self.add(match, visible if phase or old.get('state') == 'truncated' else old['role'], text)
            elif phase:
                role = old['role'] if old.get('state') == 'truncated' else visible
                self._store(match, dict(old, id=match, role=role))
            return
        self.add(uid, visible, text)
        self.pending[source][uid] = scope, phase, explicit, self.line

    def codex(self, row):
        source = row['type']
        data = _object(row.get('payload'))
        if data.get('thread_id', self.sid) != self.sid:
            raise ValueError()
        if source == 'turn_context':
            if isinstance(data.get('model'), str) and MODEL_ID.fullmatch(data['model']):
                self.usage['model'] = data['model']
            return
        if source == 'compacted':
            self.status(f'codex:{self.turn}:compacted', 'compacted')
            return
        if source not in ('event_msg', 'response_item'):
            return
        self.turn = data.get('turn_id') or self.turn
        kind = data.get('type')
        if kind == 'item_completed':
            source = kind
            data = _object(data.get('item'))
            kind = data.get('type')
        if kind == 'task_started':
            self.turn = data.get('turn_id') or str(self.line)
            self.usage = _usage({}, context_window=data.get('model_context_window'))
            return
        if kind in ('model_reroute', 'model_rerouted'):
            target = data.get('to_model', data.get('toModel'))
            if isinstance(target, str) and MODEL_ID.fullmatch(target):
                self.usage['model'] = target
                self.add(f'codex:{self.turn}:model', 'status', f'本轮已切换至 {target}', state='model_rerouted')
            return
        if kind in ('plan_update', 'plan_updated'):
            self.plan(data)
            return
        if kind == 'token_count':
            info = _object(data.get('info'))
            tokens = _object(info.get('last_token_usage'))
            self.usage.update(_usage(tokens, context_tokens=tokens.get('total_tokens'),
                                     context_window=info.get('model_context_window')))
            primary = _object(_object(data.get('rate_limits')).get('primary'))
            reset = primary.get('resets_at')
            if type(reset) is int and 0 < reset < 2**32:
                self.usage['resets_at'] = datetime.fromtimestamp(reset).strftime('%Y-%m-%d %H:%M:%S')
            return
        if kind in ('message', 'UserMessage', 'user_message', 'AgentMessage', 'agent_message'):
            if self.paginated and source != 'item_completed':
                return
            role = {'user': 'user', 'assistant': 'agent'}.get(data.get('role')) if kind == 'message' else (
                'user' if kind in ('user_message', 'UserMessage') else 'agent')
            text = _text(data.get('content', data.get('message')))
            if not role or (kind == 'message' and role == 'user' and text.lstrip().startswith(
                    ('<skill>', '<environment_context>', '<turn_aborted>', '<subagent_notification>',
                     '# AGENTS.md instructions for ', '# AGENTS.md instructions\n<INSTRUCTIONS>'))):
                return
            self.codex_message(source, data, role, text)
            return
        uid = str(data.get('id') or f'codex:{self.line}')
        state = {'turn_aborted': 'interrupted', 'task_complete': 'completed', 'turn_complete': 'completed',
                 'context_compacted': 'compacted', 'ContextCompaction': 'compacted', 'error': 'failed'}.get(kind)
        if state:
            turn = data.get('turn_id') or self.turn
            self.status(f'codex:{turn}:{state}' if turn or state == 'compacted' else uid, state)
            return
        if kind == 'reasoning':
            self.add(uid, 'progress', _text(data.get('summary')))
            return
        call_id = data.get('call_id', data.get('id'))
        if kind in ('function_call', 'local_shell_call', 'custom_tool_call'):
            args = data.get('arguments', data.get('input', data.get('action')))
            name = data.get('name', 'local_shell')
            self.tool(call_id, name, args, patch=args if name == 'apply_patch' and isinstance(args, str) else '')
        elif kind in ('function_call_output', 'custom_tool_call_output'):
            value = data.get('output')
            obj = _object(value)
            self.tool(call_id, output=obj.get('content', obj.get('output', value)),
                      error=True if obj.get('success') is False else obj.get('is_error'))
        elif kind in ('exec_command_begin', 'exec_command_end', 'CommandExecution', 'FileChange',
                      'patch_apply_begin', 'patch_apply_end'):
            duration = _object(data.get('duration'))
            millis = data.get('duration_ms')
            if type(duration.get('secs')) is int and type(duration.get('nanos', 0)) is int:
                millis = duration['secs'] * 1000 + duration.get('nanos', 0) // 1000000
            command = data.get('command')
            file_change = kind in ('FileChange', 'patch_apply_begin', 'patch_apply_end')
            self.tool(call_id, 'apply_patch' if file_change else 'exec_command', command,
                      data.get('aggregated_output', data.get('stdout')), patch=_file_changes(data.get('changes')),
                      duration_ms=millis, exit_code=data.get('exit_code'), cwd=data.get('cwd'),
                      error=True if data.get('success') is False or data.get('status') == 'failed' else None)

    def dsh(self, row):
        kind = row['type']
        data = _object(row.get('data'))
        message = _object(data.get('message'))
        uid = str(data.get('id') or message.get('id') or f"dsh:{row.get('seq', self.line)}")
        if kind == 'user/message':
            if data.get('source') is None or _object(data['source']).get('kind') == 'user':
                self.add(uid, 'user', _text(data.get('content')))
        elif kind == 'assistant/message':
            source = _object(message.get('source'))
            if source.get('kind') == 'dsh-tui-recap':
                return
            self.add(_dsh_id(data) or uid, 'agent', _text(message.get('content')))
            self.usage = _usage(_object(data.get('usage')), model=source.get('model'))
        elif kind == 'tool/call':
            args = data.get('arguments')
            try:
                fields = _object(json.loads(args)) if isinstance(args, str) else _object(args)
            except ValueError:
                fields = {}
            patch = fields.get('input') if data.get('name') == 'apply_patch' else _edit_patch(fields)
            self.tool(data.get('callId'), data.get('name'), args,
                      patch=patch if isinstance(patch, str) else '', cwd=fields.get('cwd'))
        elif kind == 'tool/result':
            error = (_object(data.get('error')).get('reason') or '工具调用失败') if message.get('isError') else None
            self.tool(message.get('toolCallId'), output=message.get('content'), error=error,
                      duration_ms=data.get('durationMs'))
        elif kind == 'turn/end':
            reason = _object(data.get('reason')).get('kind')
            state = {'completed': 'completed', 'aborted': 'interrupted', 'error': 'failed'}.get(reason)
            if state:
                self.status(uid, state)
        elif kind == 'todo/write':
            self.plan(data)
        elif kind == 'compaction/end':
            key = data.get('compactionId') or uid
            if data.get('error'):
                self.add(key, 'status', '上下文压缩失败', state='failed')
            else:
                self.status(key, 'compacted')
