"""只投影已核验会话中的公开消息和任务状态。"""
from collections import OrderedDict, deque
import hashlib
import os
import sqlite3
import weakref
from pathlib import Path

MAX_CACHE_BYTES = 4 * 1024**2
MAX_ROWS = 5000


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
                     if part.get('type') in ('text', 'Text', 'input_text', 'output_text')
                     and isinstance(part.get('text'), str))


def _codex_echoes(events, responses):
    """在同轮、同角色、同文的两路消息中，依次返回保留项和隐藏项。"""
    sides = ((events, responses), (responses, events))
    # 相同原生编号已在解析时合并。剩余带编号的消息只能和无编号的消息配对。
    for source, other in sides:
        for (phase, native), rows in source.items():
            if not phase or not native:
                continue
            echoes = other.get((phase, False))
            while rows and echoes:
                yield sorted((rows.popleft(), echoes.popleft()))

    # 暂存同阶段、都无编号的配对，剩余明确阶段的消息优先接收带编号的无阶段回显。
    paired = []
    for (phase, native), rows in events.items():
        if not phase or native:
            continue
        echoes = responses.get((phase, False))
        while rows and echoes:
            paired.append((rows.popleft(), echoes.popleft()))
    for source, other in sides:
        echoes = other.get(('', True))
        for (phase, native), rows in source.items():
            if not phase or native:
                continue
            while rows and echoes:
                yield rows.popleft(), echoes.popleft()

    # 通用回显先留给明确阶段的消息，再与无阶段的编号消息配对。
    for source, other in sides:
        echoes = other.get(('', False))
        for (phase, _), rows in source.items():
            if not phase:
                continue
            while rows and echoes:
                yield rows.popleft(), echoes.popleft()
        rows = source.get(('', True))
        while rows and echoes:
            yield sorted((rows.popleft(), echoes.popleft()))

    # 通用回显耗尽后，只有两侧仍各缺一条回显时，拆开同阶段配对才能增加配对数。
    left, right = events.get(('', True)), responses.get(('', True))
    for event, response in paired:
        if left and right:
            yield response, left.popleft()
            yield event, right.popleft()
        else:
            yield sorted((event, response))

    left, right = events.get(('', False)), responses.get(('', False))
    while left and right:
        yield sorted((left.popleft(), right.popleft()))


class TranscriptDecoder:
    """对同一文件逐行更新。按消息标识覆盖，顺序由首次出现的位置决定。"""

    def __init__(self, runtime, root, sid, capacity):
        self.runtime, self.root, self.sid = runtime, root, sid
        self.capacity = capacity
        self._rows = OrderedDict()
        self.total_bytes = 0
        self.retired = None
        self.inputs = self.replies = 0
        self.line = 0
        self.task = 'unknown'
        self.title_event = None
        self.paginated = False
        self.turn = ''
        self.pending = {'event_msg': {}, 'response_item': {}}

    def _discard(self, uid):
        old = self._rows.pop(uid, None)
        if old:
            self.total_bytes -= len(old['text'].encode())
        for pending in self.pending.values():
            pending.pop(uid, None)

    def add(self, uid, role, text):
        if not text.strip():
            return
        if len(uid) > 1024:
            raise ValueError()
        if self.retired is not None and uid not in self._rows:
            digest = hashlib.sha256(uid.encode()).digest()
            if self.retired.execute('SELECT 1 FROM seen WHERE digest=?', (digest,)).fetchone():
                return
        if role == 'user' and uid not in self._rows and self.task != 'running':
            self.task = 'unknown'
        old = self._rows.get(uid)
        if old:
            self.total_bytes -= len(old['text'].encode())
        text = text[:65536]
        self.total_bytes += len(text.encode())
        self._rows[uid] = dict(role=role, text=text)
        return True

    def trim(self):
        if len(self._rows) <= self.capacity and self.total_bytes <= MAX_CACHE_BYTES:
            return
        # 结算较早的可见消息时一并移除已配对的回显，避免截断配对后重新计数。
        view = self._view(settle=True)
        expired = [key for key in self._rows if key not in view]
        remaining = self.total_bytes - sum(len(self._rows[key]['text'].encode()) for key in expired)
        for key, row in view.items():
            if len(expired) >= len(self._rows) // 4 and remaining <= MAX_CACHE_BYTES:
                break
            self.inputs += row['role'] == 'user'
            self.replies += row['role'] == 'agent'
            expired.append(key)
            remaining -= len(row['text'].encode())
        # SQLite 空文件名创建随连接释放的临时库，只保存编号摘要，限制页缓存。
        if self.retired is None:
            self.retired = sqlite3.connect('', check_same_thread=False)
            weakref.finalize(self, self.retired.close)
            self.retired.execute('PRAGMA cache_size=-512')
            self.retired.execute('CREATE TABLE seen (digest BLOB PRIMARY KEY) WITHOUT ROWID')
        with self.retired:
            self.retired.executemany('INSERT OR IGNORE INTO seen VALUES (?)',
                                     ((hashlib.sha256(key.encode()).digest(),) for key in expired))
        for key in expired:
            self._discard(key)

    def plan(self, fields):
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
        self.add(uid, 'progress', '\n'.join(lines))

    def append(self, record):
        self.line += 1
        if not isinstance(record, dict) or not isinstance(record.get('type'), str):
            raise ValueError()
        if self.line == 1:
            check_header(record, self.runtime, self.sid, self.root)
            self.paginated = _object(record.get('payload')).get('history_mode') == 'paginated'
            return
        if record['type'] in ('session_meta', 'session'):
            raise ValueError()
        if self.runtime == 'codex':
            self.codex(record)
        else:
            self.dsh(record)
        self.trim()

    @property
    def rows(self):
        return self._view(settle=False)

    def _view(self, settle):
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
            pairs = _codex_echoes(group['event_msg'], group['response_item'])
            for (_, kept), (_, hidden) in pairs:
                del view[hidden]
                if settle:
                    for pending in self.pending.values():
                        pending.pop(kept, None)
                        pending.pop(hidden, None)
        return view

    def codex_message(self, source, data, role, text):
        if not text.strip():
            return
        explicit = data.get('id') or data.get('message_id')
        phase = data.get('phase') or ''
        if phase not in ('', 'commentary', 'final_answer'):
            return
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
                self.add(match, visible if phase else old['role'], text)
            elif phase:
                self.add(match, visible, old['text'])
            return
        if self.add(uid, visible, text):
            self.pending[source][uid] = scope, phase, explicit, self.line

    def codex(self, row):
        source = row['type']
        data = _object(row.get('payload'))
        if data.get('thread_id', self.sid) != self.sid:
            raise ValueError()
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
            self.task = 'running'
            return
        state = {'turn_aborted': 'interrupted', 'task_complete': 'completed',
                 'turn_complete': 'completed', 'error': 'failed'}.get(kind)
        if state:
            self.task = state
            return
        if kind in ('plan_update', 'plan_updated'):
            self.plan(data)
            return
        if kind in ('message', 'UserMessage', 'user_message', 'AgentMessage', 'agent_message'):
            if self.paginated and source != 'item_completed':
                return
            role = {'user': 'user', 'assistant': 'agent'}.get(data.get('role')) if kind == 'message' else (
                'user' if kind in ('user_message', 'UserMessage') else 'agent')
            text = _text(data.get('content', data.get('message')))
            if not role or (role == 'user' and text.lstrip().startswith(
                    ('<skill>', '<environment_context>', '<turn_aborted>', '<subagent_notification>',
                     '# AGENTS.md instructions', '<permissions instructions>', '<system-reminder>'))):
                return
            self.codex_message(source, data, role, text)
            return

    def dsh(self, row):
        kind = row['type']
        data = _object(row.get('data'))
        if kind == 'session/title':
            seq = row.get('seq')
            title = data.get('title')
            if type(seq) is not int or seq < 0 or 'title' not in data:
                return
            if title is not None and not isinstance(title, str):
                return
            if self.title_event is None or seq >= self.title_event[0]:
                self.title_event = seq, (title or '').strip() or None
            return
        message = _object(data.get('message'))
        native = message.get('id') or data.get('id')
        uid = f'id:{native}' if native else f"seq:{row.get('seq', self.line)}"
        if kind == 'user/message':
            if data.get('source') is None or _object(data['source']).get('kind') == 'user':
                self.turn = uid
                self.add('user:' + uid, 'user', _text(data.get('content')))
        elif kind == 'assistant/message':
            if _object(message.get('source')).get('kind') == 'dsh-tui-recap':
                return
            if not native and type(data.get('turn')) is int and type(data.get('step')) is int:
                uid = f"turn:{data['turn']}:{data['step']}"
            self.add('agent:' + uid, 'agent', _text(message.get('content')))
        elif kind == 'turn/start':
            self.task = 'running'
        elif kind == 'turn/end':
            reason = _object(data.get('reason')).get('kind')
            self.task = {'completed': 'completed', 'aborted': 'interrupted',
                         'error': 'failed'}.get(reason, 'unknown')
        elif kind == 'todo/write':
            self.plan(data)


def check_header(record, runtime, sid, root):
    codex = runtime == 'codex'
    meta = _object(record.get('payload')) if codex else record
    if (record.get('type') != ('session_meta' if codex else 'session')
            or meta.get('id') != sid or native_path(meta.get('cwd', '')) != root
            or meta.get('origin') == 'subagent' or meta.get('delegationDepth', 0) != 0
            or meta.get('source') == 'subagent' or 'subagent' in _object(meta.get('source'))):
        raise ValueError()
    version = meta.get('version', 0)
    if not codex and (type(version) is not int or not 0 <= version <= 4):
        raise ValueError()
