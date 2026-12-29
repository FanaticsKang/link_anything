"""工作台的本机接口。权限由 UI 服务校验，任何终端操作都不进入中转协议。"""
import sqlite3
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from link import mail_workspace, native_ask, provider_switch, sessions
from link.ported import locked, read_json, valid_key, write_json
from link.terminal import TerminalManager, host_alive, session_uuid

ROUTES = {
    '/api/desktop/observe',
    *mail_workspace.ROUTES,
    '/api/project/add', '/api/project/pick', '/api/terminal/open', '/api/terminal/resume', '/api/terminal/read',
    '/api/terminal/input', '/api/terminal/resize', '/api/terminal/close', '/api/terminal/restart',
    '/api/terminal/codex-quota', '/api/terminal/providers', '/api/terminal/switch',
    '/api/terminal/transcript', '/api/terminal/structured', '/api/project/files',
    '/api/session/join-ticket', '/api/session/publish', '/api/session/unpublish',
    '/api/session/leave', '/api/relay/config',
}
ASSETS = {
    'desktop_observer.js': 'text/javascript',
    'mail.js': 'text/javascript',
    'workspace.css': 'text/css', 'xterm.css': 'text/css',
    'xterm.js': 'text/javascript', 'addon_fit.js': 'text/javascript',
    'terminal.js': 'text/javascript', 'models.js': 'text/javascript',
    'chat.js': 'text/javascript', 'sessions.js': 'text/javascript',
    'terminal_view.js': 'text/javascript', 'terminal_view.css': 'text/css',
    'conversation.js': 'text/javascript', 'composer.js': 'text/javascript',
    'independent.js': 'text/javascript', 'conversation.css': 'text/css',
}
FOLDER_PICKER_LOCK = threading.Lock()


def projects(store):
    return read_json(store.root / 'cli_projects.json', {})


def pick_project_folder(root=''):
    """弹出本机目录选择器。使用独立进程运行 Tk，避免阻塞终端或跨线程操作界面。"""
    if not FOLDER_PICKER_LOCK.acquire(blocking=False):
        raise RuntimeError('文件夹选择器已经打开，请先完成选择')
    try:
        initial = Path(root) if isinstance(root, str) and root else Path.home()
        if not initial.is_absolute() or not initial.is_dir():
            initial = Path.home()
        script = """
import sys
import tkinter as tk
from tkinter import filedialog

window = tk.Tk()
window.withdraw()
window.attributes('-topmost', True)
window.update()
try:
    folder = filedialog.askdirectory(parent=window, title='选择项目根目录',
                                     initialdir=sys.argv[1], mustexist=True)
finally:
    window.destroy()
sys.stdout.reconfigure(encoding='utf-8')
sys.stdout.write(folder)
"""
        result = subprocess.run([sys.executable, '-I', '-c', script, str(initial)],
                                capture_output=True, encoding='utf-8', check=True,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return result.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError('无法打开系统文件夹选择器，请手动输入项目路径') from exc
    finally:
        FOLDER_PICKER_LOCK.release()


def add_project(store, root):
    if not isinstance(root, str) or not root.strip():
        raise ValueError('请填写已有项目的绝对路径')
    path = Path(root)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError('请填写已有项目的绝对路径')
    path = path.resolve(strict=True)
    with locked(store.root / 'cli_projects'):
        entries = projects(store)
        for entry in entries.values():
            if Path(entry['root']) == path:
                return entry
        pid = uuid.uuid4().hex
        entries[pid] = dict(project_id=pid, root=str(path), name=path.name or str(path))
        write_json(store.root / 'cli_projects.json', entries)
        return entries[pid]


def _key(data, field):
    value = data.get(field)
    if not isinstance(value, str) or not valid_key(value):
        raise ValueError('标识无效')
    return value


def _project(store, data):
    project = projects(store)[_key(data, 'project_id')]
    root = Path(project['root'])
    if not root.is_absolute() or not root.is_dir() or root.resolve() != root:
        raise ValueError('项目目录已失效，请检查原路径')
    if data.get('runtime') not in ('claude', 'codex', 'dsh'):
        raise ValueError('请选择受支持的 CLI')
    return project


def _join(server, data):
    from link import native_cli

    project = _project(server.store, data)
    pid, runtime = project['project_id'], data['runtime']
    tid = data.get('terminal_id')
    if tid is not None:
        info = server.terminals.info(_key(data, 'terminal_id'))
        if info['switching']:
            raise RuntimeError('请等待供应商切换结束')
        if info['exited'] or (pid, runtime) != (info['project_id'], info['runtime']):
            raise ValueError('终端已退出或与项目、运行时不匹配')
    prefix = native_cli.prefix(server.store, runtime)
    ticket = sessions.issue_join(server.store, pid, runtime, tid)
    prompt = ('请在当前会话的项目根目录执行以下本机接入命令，然后按命令输出的说明使用 Link。'
              '保留当前上下文，不启动新会话。不要把口令转发给其他人。\n'
              f'{prefix} join {ticket}\n')
    return {'prompt': prompt}


def _release(store, session):
    try:
        if session['role'] != 'private':
            from link import native_wake
            native_wake.unpublish(store, session['agent_id'])
        sessions.leave_session(store, session['agent_id'])
    except ValueError:
        # 进程退出时 UI 与路由可能同时回收。仅忽略对方已经完成的解绑。
        if sessions.get_session(store, session['agent_id']):
            raise


def recover_orphans(store):
    """恢复时保留其他活跃宿主的终端，以及所有由原窗口持有的外部会话。"""
    for session in sessions.list_sessions(store):
        tid = session['terminal_id']
        if tid and not host_alive(tid):
            _release(store, session)


def _sync_terminals(server, *, shutdown=False):
    """进程退出时回收内嵌绑定。外部进程由其原终端持有。"""
    store = server.store
    owned = {t['terminal_id']: t for t in server.terminals.list_terminals()}
    if not owned:
        return
    for session in sessions.list_sessions(store):
        tid = session['terminal_id']
        if tid not in owned:
            continue
        if not shutdown and owned[tid]['switching']:
            continue
        try:
            server.terminals.remember_session(tid, sessions.native_id(store, session['agent_id']))
        except ValueError:
            continue
        if shutdown or owned[tid]['exited']:
            _release(store, session)
            continue
        readonly = session['role'] != 'private'
        if readonly != owned[tid]['read_only']:
            server.terminals.set_read_only(tid, readonly)


def init(server):
    server.desktop_lock = threading.Lock()
    server.desktop_sessions = {}
    server.desktop_cache = {}
    server.terminals = TerminalManager(server.store.root)
    server.workspace_lock = threading.Lock()


def reap(server):
    """即便主人已经关掉浏览器，内嵌进程退出后也要撤回发布。"""
    terminals = {item['terminal_id']: item for item in server.terminals.list_terminals()}
    if terminals and (server.store.root / 'mail.sqlite3').exists():
        from link import mail_wake
        for session in sessions.list_sessions(server.store):
            tid = session['terminal_id']
            if tid not in terminals:
                continue
            try:
                sid = sessions.native_id(server.store, session['agent_id'])
                mail_wake.report(server.store, session, server.terminals.mail_busy(tid, sid))
            except (KeyError, ValueError, sqlite3.Error):
                continue
    if not any(item['exited'] for item in terminals.values()):
        return
    if not server.workspace_lock.acquire(blocking=False):
        return
    try:
        _sync_terminals(server)
    finally:
        server.workspace_lock.release()


def close(server):
    if hasattr(server, 'model_catalog'):
        server.model_catalog.close()
    if getattr(server, 'structured_started', False):
        from link import structured
        structured.close(server)
    with server.workspace_lock:
        try:
            _sync_terminals(server, shutdown=True)
        finally:
            server.terminals.shutdown()


def snapshot(server):
    from link import native_ask, native_wake, peers

    store = server.store
    with server.workspace_lock:
        _sync_terminals(server)
        terminals = server.terminals.list_terminals()
        agents = sessions.list_sessions(store)
    consultations = native_ask.summary(store)
    busy = {q['agent_id'] for q in consultations
            if q['direction'] != 'outgoing' and q['status'] == 'processing'}
    for agent in agents:
        agent['listener'] = native_wake.status(store, agent['agent_id'])
        if agent['role'] == 'serving':
            unavailable = agent['agent_id'] in busy or native_wake.waiting_for_watch(store, agent)
            agent['availability'] = 'busy' if unavailable else 'ready'
    return {
        'cli_projects': [dict(p, available=Path(p['root']).is_dir()) for p in projects(store).values()],
        'terminals': terminals, 'sessions': agents,
        'shared_agents': peers.directory(store), 'relay': peers.state(store),
        'consultations': consultations[-100:],
        'router_online': store.router_alive(),
        **({'catalog': server.model_catalog.snapshot()} if hasattr(server, 'model_catalog') else {}),
    }


def _session_op(server, action, data):
    from link import native_wake

    store = server.store
    aid = _key(data, 'agent_id')
    agent = sessions.get_session(store, aid)
    if not agent:
        raise KeyError(aid)
    tid = agent['terminal_id']
    if tid and server.terminals.info(tid)['switching']:
        raise RuntimeError('请等待供应商切换结束')
    if action == 'leave':
        if agent['role'] != 'private':
            raise ValueError('请先撤销共享')
        _release(store, agent)
        return
    if action == 'unpublish':
        native_wake.unpublish(store, aid)
        if tid:
            server.terminals.set_read_only(tid, False)
        return
    if agent['role'] != 'private':
        raise ValueError('请先撤销当前发布')
    if not store.router_alive():
        raise ValueError('请先启动路由')
    if tid:
        if server.terminals.info(tid)['exited']:
            raise ValueError('终端已退出')
        server.terminals.set_read_only(tid, True)
    try:
        native_wake.publish(store, aid, name=data.get('name'), description=data.get('description', ''),
                            capabilities=data.get('capabilities'), users=data.get('users', []))
    except Exception:
        if tid and (sessions.get_session(store, aid) or {}).get('role', 'private') == 'private':
            server.terminals.set_read_only(tid, False)
        raise


def _open_terminal(server, path, data):
    store, manager = server.store, server.terminals
    previous = None
    source = data
    resume_id = ''
    if path != '/api/terminal/open':
        _sync_terminals(server)
        if path == '/api/terminal/restart':
            previous = _key(data, 'terminal_id')
            source = manager.info(previous)
            resume_id = manager.resume_session_id(previous)
        resume_id = resume_id or session_uuid(data.get('resume_id'))
        if not resume_id:
            raise ValueError('请输入有效的原会话 UUID')
        if getattr(server, 'structured_started', False):
            from link import structured
            if structured.in_use(server, source.get('runtime'), resume_id):
                raise RuntimeError('原会话正由独立对话使用，请先完成转交')
        for agent in sessions.list_sessions(store):
            if agent['runtime'] != source.get('runtime'):
                continue
            if session_uuid(sessions.native_id(store, agent['agent_id'])) == resume_id:
                raise ValueError('此会话已接入 Link，请从项目列表打开。如原窗口已退出，请先解除绑定')
    project = _project(store, source)
    tid = manager.open_terminal(Path(project['root']), source['runtime'], data.get('cols'), data.get('rows'),
                                project_id=project['project_id'], client_id=_key(data, 'client_id'),
                                resume_id=resume_id, choice=data.get('choice') if not resume_id else None)
    if previous:
        manager.close(previous)
    return manager.info(tid)


def _check_binding(store, item, sid):
    tid = item.identity['terminal_id']
    for agent in sessions.list_sessions(store):
        if agent['terminal_id'] != tid:
            continue
        aid = agent['agent_id']
        if agent['role'] != 'private':
            raise PermissionError('请先撤销共享再切换供应商')
        if (agent['runtime'] != item.identity['runtime'] or agent['project_id'] != item.identity['project_id']
                or session_uuid(sessions.native_id(store, aid)) != sid):
            raise RuntimeError('当前原生会话与 Link 绑定不一致')
        if any(q['status'] in native_ask.ACTIVE and aid in (q.get('agent_id'), q.get('caller'))
               for q in native_ask.summary(store)):
            raise RuntimeError('请先完成当前咨询再切换供应商')


def _provider_menu(server, data):
    if 'terminal_id' not in data:
        return provider_switch.menu(data.get('runtime'))
    item = server.terminals._get(_key(data, 'terminal_id'))
    client_id = _key(data, 'client_id')
    reason = ''
    with server.workspace_lock:
        info = item.info()
        try:
            _check_binding(server.store, item, item.provider.sid)
            if item.owner != client_id:
                reason = '其他页面正在操作终端'
            elif info['exited'] or info['switching'] or info['read_only']:
                reason = '当前终端暂不可切换供应商'
        except (PermissionError, RuntimeError) as exc:
            reason = str(exc)
    return provider_switch.menu(info['runtime'], item, reason)


def _takeover(server, data):
    """用户确认且原输入通道空闲时才请求正常退出，失败保留旧终端的恢复入口。"""
    from link import structured
    tid = _key(data, 'terminal_id')
    with server.workspace_lock:
        item = server.terminals._get(tid)
        if any(s['terminal_id'] == tid for s in sessions.list_sessions(server.store)):
            raise RuntimeError('已接入 Link 的终端请先解除绑定')
        with item.input_channel():
            with item.changed:
                item.check_writer(_key(data, 'writer'), data.get('generation'))
                provider = item.provider
                info = item.info()
                if (data.get('confirmed') is not True or item.read_only or not info['verified']
                        or item.seq != data.get('seq') or not provider.sid or provider.sid != data.get('sid')):
                    raise RuntimeError('终端已变化，请核对后重试')
                report = provider.report()
                provider.check(report, provider.selection, provider.sid)
                if report.get('busy') or report.get('resumable') is False:
                    raise RuntimeError('请先完成本轮并确认会话可恢复')
                request = dict(action='open', client_id=_key(data, 'client_id'), project_id=info['project_id'],
                               runtime=info['runtime'], resume_id=provider.sid, request_id=_key(data, 'request_id'),
                               choice={key: info['selection'][key] for key in ('id', 'model', 'stamp')})
            provider_switch._exit_original(item)
    # 握手可能需要等待本机 CLI 冷启动，不占用工作台全局锁。
    result = structured.handle(server, request)
    with server.workspace_lock:
        if any(t['terminal_id'] == tid for t in server.terminals.list_terminals()):
            server.terminals.close(tid)
    return result


def handle(server, path, data):
    if path == '/api/desktop/observe':
        from link.desktop_observer import observe
        return observe(server, data)
    if path in mail_workspace.ROUTES:
        return mail_workspace.handle(server.store, path, data)
    store, manager = server.store, server.terminals
    if path == '/api/project/files':
        from link.workspace_files import project_files
        return project_files(Path(_project(store, data)['root']), data)
    if path == '/api/terminal/structured':
        from link import structured
        server.structured_started = True
        if data.get('action') == 'takeover':
            return _takeover(server, data)
        if data.get('action') == 'open' and data.get('resume_id'):
            for session in sessions.list_sessions(store):
                if (session['runtime'] == data.get('runtime') and
                        session_uuid(sessions.native_id(store, session['agent_id'])) == data.get('resume_id')):
                    raise RuntimeError('此会话已接入 Link，无法重复打开')
        return structured.handle(server, data)
    if path == '/api/project/pick':
        return {'root': pick_project_folder(data.get('root', ''))}
    if path == '/api/project/add':
        return add_project(store, data.get('root'))
    if path == '/api/relay/config':
        from link import peers
        peers.configure(store, data.get('url'), data.get('token'))
        return {}
    generation = data.get('generation', 0)
    if path == '/api/terminal/transcript':
        tid = _key(data, 'terminal_id')
        _key(data, 'client_id')
        item = manager._get(tid)
        detached = dict(status='unavailable', detached=True, reason='原生会话身份已变化，请到终端核对')
        with item.changed:
            provider = item.provider
            provider.check_generation(generation)
            info = item.info()
            sid, target = provider.sid, provider.selection
            if sid and (not info['verified'] or item.resume_id != sid):
                return detached
        if info['read_only'] or info['switching'] or not info['verified'] or not sid:
            return dict(status='waiting', reason='正在等待原生会话身份')
        from link.transcript import read_transcript
        limit = data.get('limit', 200)
        version = data.get('version', '')
        if type(limit) is not int or not 1 <= limit <= 5000 or not isinstance(version, str):
            raise ValueError('会话读取范围无效')
        result = read_transcript(item, limit, version)
        record = provider.report()
        # 读磁盘期间 CLI 也可能自行切换会话，返回正文前必须再次核对原生状态。
        if manager._get(tid) is not item:
            return detached
        with item.changed:
            provider.check_generation(generation)
            if (item.provider is not provider or provider.sid != sid or item.resume_id != sid or
                    not provider.verified or provider.selection != target or item.read_only or provider.locked):
                return detached
            if not record:
                return dict(status='waiting', reason='等待核实原生会话')
            try:
                provider.check(record, target, sid)
            except RuntimeError:
                return detached
            result['busy'] = record.get('busy')
        return result
    if path == '/api/terminal/codex-quota':
        from link.adapters import codex
        info = manager.info(_key(data, 'terminal_id'))
        if info['runtime'] != 'codex' or info['exited']:
            raise ValueError('请选择运行中的 Codex 会话')
        if info['read_only']:
            raise PermissionError('共享期间终端只读')
        if type(generation) is not int or generation != info.get('generation', 0) or info.get('switching'):
            raise RuntimeError('终端正在切换或已重启，请刷新后重试')
        # 独立的账户接口使用默认登录。其他供应商和独立配置由当前终端的 /status 查询。
        choice = info.get('selection')
        if choice and (choice['provider'] != 'openai' or choice['id'].startswith('profile:')):
            return {'quota': ''}
        return {'quota': codex.read_quota()}
    # 读写可能阻塞，只使用目标终端自己的输入锁。实际写入时管理器会再次检查只读状态。
    if path == '/api/terminal/providers':
        return _provider_menu(server, data)
    if path == '/api/terminal/read':
        tid = _key(data, 'terminal_id')
        result = manager.read(tid, data.get('after'), _key(data, 'client_id'), generation=generation)
        item = manager._get(tid)
        with item.changed:
            item.provider.check_generation(generation)
            result['cols'], result['rows'] = item.provider.size
        return result
    if path in ('/api/terminal/input', '/api/terminal/resize'):
        tid = _key(data, 'terminal_id')
        client = _key(data, 'client_id')
        if path == '/api/terminal/resize':
            manager.resize(tid, data.get('cols'), data.get('rows'), client, generation)
            return {}
        if any(s['terminal_id'] == tid and s['role'] != 'private' for s in sessions.list_sessions(store)):
            raise PermissionError('共享期间终端只读')
        return {'seq': manager.write(tid, data.get('data'), data.get('seq'), client, generation)}
    with server.workspace_lock:
        if path == '/api/session/join-ticket':
            return _join(server, data)
        if path.startswith('/api/session/'):
            _session_op(server, path.rsplit('/', 1)[1], data)
            return {}
        if path in ('/api/terminal/open', '/api/terminal/resume', '/api/terminal/restart'):
            return _open_terminal(server, path, data)
        tid = _key(data, 'terminal_id')
        if path == '/api/terminal/switch':
            _key(data, 'client_id')
            item = manager._get(tid)
            return provider_switch.submit(manager, item, data, lambda sid: _check_binding(store, item, sid))
        if path == '/api/terminal/close':
            item = manager._get(tid)
            item.provider.check_generation(generation)
            info = item.info()
            if info['switching'] and info['switch_state'] != 'recovery_failed':
                raise RuntimeError('请等待供应商切换结束')
            for session in sessions.list_sessions(store):
                if session['terminal_id'] == tid:
                    _release(store, session)
            manager.close(tid)
            return {}
        raise KeyError(path)
