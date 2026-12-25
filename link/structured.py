"""显式启用的本机结构化对话。仅在内存中持有当前进程、授权和消息。"""
import base64
from pathlib import Path
import threading

from link import provider_switch, providers, sessions, terminal, transcript
from link import structured_claude, structured_codex, structured_dsh
from link.adapters import child_env
from link.ported import valid_key, write_json
from link.structured_stream import BUSY, Stream, key


PROTOCOLS = dict(claude=structured_claude, codex=structured_codex, dsh=structured_dsh)
REGISTRY_LOCK = threading.RLock()


def _key(data, field):
    value = data.get(field)
    if not valid_key(value):
        raise ValueError('会话、页面或请求标识无效')
    return value


def _chats(server):
    return server.__dict__.setdefault('structured_chats', {})


def in_use(server, runtime, sid):
    """调用方在工作台锁内检查，握手和切换期间也保留原会话的单写权。"""
    with REGISTRY_LOCK:
        return bool(sid) and any(c.runtime == runtime and c.sid == sid and
                                 (c.changing or c.stream and not c.stream.exited)
                                 for c in _chats(server).values())


def _check_free(server, runtime, sid):
    if in_use(server, runtime, sid):
        raise RuntimeError('该会话已在独立对话中打开')
    for row in server.terminals.list_terminals():
        if row['runtime'] != runtime or row['exited']:
            continue
        item = server.terminals._get(row['terminal_id'])
        if sid in (item.resume_id, item.provider.sid):
            raise RuntimeError('请先退出原会话终端')
    for row in sessions.list_sessions(server.store):
        if row['runtime'] == runtime and terminal.session_uuid(sessions.native_id(
                server.store, row['agent_id'])) == sid:
            raise RuntimeError('请先解除原会话绑定')


def _selection(runtime, choice):
    if choice is None:
        if runtime == 'dsh':
            return dict(id='default', label='CLI 默认', provider='', model='', stamp='')
        return providers.catalog(runtime)[0]
    return providers.resolve(runtime, choice)


def _restore(s, sid):
    history = transcript.read_history(s.runtime, s.root, sid)
    if history.get('sid') == sid and history['status'] == 'ready':
        s.turns = history['turns']
        s.usage = history.get('usage') or {}
        if history.get('more'):
            s.turns.insert(0, dict(id=key(), role='status', text='仅显示最近的会话记录'))
        return
    if s.runtime == 'claude':
        raise RuntimeError('当前项目中没有可核实的 Claude 原会话记录')
    s.message('status', '已恢复原生会话，未取得可核对的历史消息')


def _turn_ids(s):
    return list(dict.fromkeys(row['turn_id'] for row in s.turns
                              if row['role'] == 'user' and row.get('turn_id')))


def _validate_input(data, caps):
    text = data.get('text', '')
    images = data.get('images', [])
    if not isinstance(text, str) or not isinstance(images, list) or not text.strip() and not images:
        raise ValueError('请输入消息或选择图片')
    if images and not caps['images'] or data.get('plan') and not caps['plan']:
        raise ValueError('当前会话不支持图片或计划模式')
    if data.get('effort') and data['effort'] not in caps['efforts']:
        raise ValueError('当前模型不支持所选推理强度')
    if len(images) > 20 or len(text.encode()) > 6 * 1024 * 1024:
        raise ValueError('消息过大')
    for image in images:
        if not isinstance(image, dict) or image.get('mime') not in (
                'image/png', 'image/jpeg', 'image/webp', 'image/gif'):
            raise ValueError('图片类型无效')
        raw = image.get('data')
        if not isinstance(raw, str) or not raw or len(raw) > 6 * 1024 * 1024:
            raise ValueError('图片数据无效')
        try:
            base64.b64decode(raw, validate=True)
        except ValueError:
            raise ValueError('图片编码无效') from None
    return text


class Chat:
    def __init__(self, owner, project, runtime, sid, request, data_root):
        self.owner, self.runtime, self.sid = owner, runtime, sid
        self.data_root = data_root
        self.project_id, self.root = project['project_id'], Path(project['root'])
        self.chat_id, self.open_request = key(), request
        self.stream, self.changing = None, True
        self.generation = 0
        self.requests = set()
        self.preview = None
        self.lock = threading.Lock()

    def remember(self, s):
        # 只保存已核验的公开选项。普通关闭或意外退出后也要按原模型恢复。
        if not s.target['provider']:
            return
        path = provider_switch._path(self.data_root, self.project_id, self.runtime, s.sid)
        choice = dict(s.target, model=s.target['model'] or s.model)
        try:
            write_json(path, provider_switch.public(choice))
        except OSError:
            raise RuntimeError('无法保存会话的供应商配置') from None

    def start(self, target, fork=False, before=''):
        if self.root.resolve() != self.root or not self.root.is_dir():
            raise ValueError('原项目目录已失效')
        s = Stream(self.runtime, self.root, target, PROTOCOLS[self.runtime])
        try:
            argv = terminal.launch_argv(self.runtime) if self.runtime != 'dsh' else None
            if self.sid and self.runtime == 'claude':
                # --resume 可跨项目找记录。先验证项目路径、记录中的 cwd 与 UUID。
                _restore(s, self.sid)
            s.protocol.start(s, argv, child_env(), self.sid, fork, before)
            if self.runtime == 'dsh' and not target['provider']:
                try:
                    entries = providers.catalog('dsh')
                except (ValueError, RuntimeError):
                    entries = []
                s.target = next((dict(c, model=s.model) for c in entries if c['provider'] == s.provider
                                 and s.model in c['models']), target)
            if self.sid and self.runtime == 'dsh':
                _restore(s, self.sid)
            with s.changed:
                if s.exited:
                    raise RuntimeError('CLI 在握手时退出')
                if not fork:
                    self.remember(s)
                s.status = 'ready'
            return s
        except Exception as exc:
            s.stop()
            if isinstance(exc, (RuntimeError, ValueError)) and not isinstance(exc, (UnicodeError,)):
                raise
            raise RuntimeError('无法启动结构化对话，请检查本机 CLI 版本和配置') from None

    def capabilities(self):
        s = self.stream
        busy = s.status in BUSY
        ready = not busy and not s.exited and not self.changing
        active = busy and s.status != 'interrupting' and not self.changing
        interrupt = active and (self.runtime != 'codex' or bool(s.turn))
        resumable = s.resumable and bool(s.target['provider'])
        return dict(s.features, interrupt=interrupt, resume=ready and resumable,
                    switch=ready and (resumable or self.runtime == 'dsh'),
                    fork=ready and s.resumable and s.features['fork'],
                    rewind=ready and s.resumable and s.features['rewind'] and bool(_turn_ids(s)),
                    steer=interrupt and not s.cards and self.runtime == 'codex')

    def snapshot(self, brief=False, revision=None):
        s = self.stream
        with s.changed:
            current = self.generation * 10**9 + s.revision
            if type(revision) is int and revision == current:
                return dict(unchanged=True, revision=current)
            state = dict(chat_id=self.chat_id, open_request=self.open_request,
                         project_id=self.project_id, runtime=self.runtime,
                         status=s.status, exited=s.exited, selection=provider_switch.public(s.target),
                         provider=s.provider, model=s.model)
            if brief:
                return state
            return dict(state, sid=s.sid, generation=self.generation, revision=current,
                        busy=s.status in BUSY or self.changing, error=s.error,
                        capabilities=self.capabilities(), usage=s.usage.copy(),
                        card=s.cards[0][1] if s.cards else None, turns=[row.copy() for row in s.turns])

    def switch(self, choice):
        s = self.stream
        target = providers.resolve(self.runtime, choice)
        if self.runtime == 'codex' and target['id'] != s.target['id']:
            raise ValueError('Codex 已有会话只支持在原配置下换模型')
        self.changing = True
        try:
            if self.runtime == 'dsh':
                original = s.target
                try:
                    with s.changed:
                        structured_dsh.select(s, target)
                        self.remember(s)
                        s.error = ''
                except RuntimeError:
                    try:
                        with s.changed:
                            # 原请求超时后仍可能已生效，不能只相信进程内缓存。
                            structured_dsh.select(s, original, force=True)
                            self.remember(s)
                            s.error = '切换失败，已恢复原模型'
                    except (RuntimeError, ValueError):
                        s.stop('切换失败，原模型也未能恢复')
                return
            s.stop()
            try:
                self.stream = self.start(target)
            except (ValueError, RuntimeError):
                try:
                    original = providers.resolve(self.runtime, s.target)
                    self.stream = self.start(original)
                    self.stream.error = '切换失败，已恢复原会话和模型'
                except (ValueError, RuntimeError):
                    s.error, s.status = '切换失败，原会话也未能恢复', 'failed'
        finally:
            self.generation += 1
            self.changing = False

    def branch(self, data):
        s = self.stream
        before = ''
        if data['action'] == 'rewind':
            turns, count = _turn_ids(s), data.get('count')
            if type(count) is not int or not 1 <= count <= len(turns):
                raise ValueError('回退轮数无效')
            before = turns[-count]
            if 'confirm' not in data:
                token = key()
                self.preview = (token, before, count, self.generation)
                removed = set(turns[-count:])
                messages = [row['text'] for row in s.turns
                            if row['role'] == 'user' and row.get('turn_id') in removed]
                return dict(self.snapshot(), preview=dict(count=count, token=token, messages=messages))
            if self.preview != (data['confirm'], before, count, self.generation):
                raise RuntimeError('回退范围已改变，请重新确认')
        self.preview = None
        target = providers.resolve(self.runtime, s.target)
        candidate = self.start(target, fork=True, before=before)
        try:
            if before and _turn_ids(candidate) != turns[:-count]:
                raise RuntimeError('未能核实分支的回退范围，已保留原会话')
            self.remember(candidate)
        except Exception:
            candidate.stop()
            raise
        s.stop()
        self.stream, self.sid = candidate, candidate.sid
        self.generation += 1

    def act(self, server, data):
        action, s = data['action'], self.stream
        if action == 'read':
            return self.snapshot(revision=data.get('revision'))
        if (data.get('sid') != s.sid or type(data.get('generation')) is not int
                or data.get('generation') != self.generation):
            raise RuntimeError('会话已更换，请刷新后再操作')
        if action == 'close':
            if data.get('handoff'):
                with s.changed:
                    if not self.capabilities()['resume'] or s.cards:
                        raise RuntimeError('当前会话暂不可转交')
                    providers.resolve(self.runtime, s.target)
                    self.remember(s)
            s.stop()
            with REGISTRY_LOCK:
                _chats(server).pop(self.chat_id, None)
            return self.snapshot()
        request = None
        if action in ('send', 'steer', 'switch', 'fork'):
            request = _key(data, 'request_id')
            if request in self.requests:
                return self.snapshot()
        with s.changed:
            caps = self.capabilities()
            if s.exited or self.changing:
                raise RuntimeError('会话不可写')
            if action in ('interrupt', 'steer', 'switch', 'fork', 'rewind') and not caps[action]:
                raise RuntimeError('当前状态不允许此操作')
            if action in ('send', 'steer'):
                if action == 'send' and s.status in BUSY:
                    raise RuntimeError('上一轮尚未完成')
                text = _validate_input(data, caps)
                if action == 'send':
                    s.items.clear()
                    s.status, s.error = 'running', ''
                row = s.message('user', text or '〔图片〕')
                try:
                    s.protocol.send(s, dict(data, text=text), row)
                except (RuntimeError, ValueError):
                    row['status'] = 'failed'
                    if not s.exited:
                        s.finish('failed', '本次输入未发送')
                    raise
            elif action == 'interrupt':
                s.protocol.interrupt(s)
                s.status = 'interrupting'
            elif action == 'answer':
                s.answer(data)
            elif action not in ('fork', 'rewind', 'switch'):
                raise ValueError('不支持的结构化操作')
            s.revision += 1
        if action in ('fork', 'rewind'):
            preview = self.branch(data)
            if preview:
                return preview
        else:
            self.preview = None
        if action == 'switch':
            self.switch(data.get('choice'))
        if request:
            self.requests.add(request)
        return self.snapshot()


def _open(server, owner, data):
    from link import workspace
    project = workspace._project(server.store, data)
    runtime = data['runtime']
    sid = terminal.session_uuid(data.get('resume_id'))
    if data.get('resume_id') not in ('', None) and not sid:
        raise ValueError('原会话 UUID 无效')
    request = _key(data, 'request_id') if 'request_id' in data else ''
    with server.workspace_lock, REGISTRY_LOCK:
        if getattr(server, 'structured_closed', False):
            raise RuntimeError('工作台已关闭')
        chats = _chats(server)
        for c in chats.values():
            if request and owner == c.owner and request == c.open_request:
                if c.changing:
                    raise RuntimeError('正在启动独立对话')
                return c.snapshot()
        if sid:
            _check_free(server, runtime, sid)
        chat = Chat(owner, project, runtime, sid, request, server.store.root)
        chats[chat.chat_id] = chat
    with chat.lock:
        try:
            if getattr(server, 'structured_closed', False):
                raise RuntimeError('工作台已关闭')
            choice = data.get('choice')
            if sid and choice is None:
                choice = provider_switch.saved(server.store.root, chat.project_id, runtime, sid)
            stream = chat.start(_selection(runtime, choice))
            with REGISTRY_LOCK:
                chat.stream, chat.sid, chat.changing = stream, stream.sid, False
            return chat.snapshot()
        except Exception:
            with REGISTRY_LOCK:
                chats.pop(chat.chat_id, None)
            raise


def handle(server, data):
    owner = _key(data, 'client_id')
    action = data.get('action')
    if action == 'open':
        return _open(server, owner, data)
    with REGISTRY_LOCK:
        chats = _chats(server)
        if action == 'list':
            owned = [c for c in chats.values() if c.owner == owner]
            return dict(chats=[c.snapshot(brief=True) for c in owned if c.stream],
                        opening=[c.open_request for c in owned if not c.stream and c.open_request])
        chat = chats[_key(data, 'chat_id')]
    if chat.owner != owner:
        raise PermissionError('此独立对话属于其他页面')
    with chat.lock:
        return chat.act(server, data)


def close(server):
    with REGISTRY_LOCK:
        server.structured_closed = True
        chats = list(_chats(server).values())
        _chats(server).clear()
    for chat in chats:
        with chat.lock:
            if chat.stream:
                chat.stream.stop()
