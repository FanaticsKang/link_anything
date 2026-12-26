"""单个内嵌终端的供应商选择、原生证据与失败恢复。"""
import ctypes
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time

from link import providers
from link.adapters import dsh_provider
from link.ported import read_json, valid_key, write_json

START_TIMEOUT = 20
EXIT_TIMEOUT = 8
DSH_TIMEOUT = 6
PENDING = ('starting', 'waiting', 'switching', 'restoring', 'recovery_failed')
CODEX_STATE = re.compile(r'\x1b\]7501;state=(\w+):app=codex(?:\x1b\\|\x07)')


def _path(data_root, project_id, runtime, sid):
    if not data_root or not valid_key(project_id) or not sid:
        return None
    return data_root / 'cli_providers' / project_id / runtime / (sid + '.json')


def saved(data_root, project_id, runtime, sid):
    path = _path(data_root, project_id, runtime, sid)
    if not path or not path.exists():
        return None
    try:
        choice = read_json(path)
        if not isinstance(choice, dict):
            raise ValueError()
        return choice
    except (OSError, ValueError):
        raise ValueError('无法读取原会话配置，请检查本机记录') from None


def public(choice):
    return {k: choice[k] for k in ('id', 'label', 'provider', 'model', 'stamp')} if choice else None


def _reason(exc):
    if isinstance(exc, (ValueError, RuntimeError)):
        return str(exc)
    return '本机终端操作失败'


class ProviderSession:
    def __init__(self, data_root, root, runtime, cols, rows, choice):
        self.data_root, self.root, self.runtime = data_root, root, runtime
        self.size = cols, rows
        self.selection = choice
        self.explicit = False
        self.folder = Path(tempfile.mkdtemp(prefix='link-cli-'))
        self.closed = threading.Event()
        self.generation = 0
        self.marker = None
        self.state = self.message = self.request_id = ''
        self.verified = self.cancelled = False
        self.sid = ''
        self.codex_line, self.line_tail = ('', ''), ''
        self.codex_busy = None
        self.awaiting_state = False
        self.dsh_choices = []
        self.requests = set()
        self.unclosed = None

    @property
    def locked(self):
        return self.state in PENDING

    def snapshot(self):
        return dict(selection=public(self.selection), verified=self.verified, generation=self.generation,
                    switching=self.locked, switch_state=self.state, switch_message=self.message,
                    request_id=self.request_id)

    def release_marker(self):
        if self.marker:
            ctypes.windll.kernel32.CloseHandle(self.marker)
            self.marker = None

    def cleanup(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def check_generation(self, generation):
        if type(generation) is not int or generation != self.generation:
            raise RuntimeError('终端已重启，请刷新后重试')

    def prepare(self, argv, env, resume_id):
        name = Path(argv[0]).stem.lower()
        native = name == 'claude' or name == 'node' and len(argv) > 1 and Path(argv[1]).suffix == '.js'
        if not native and self.selection is None:
            # 保持其他启动器和旧版终端的恢复参数不变。
            return [*argv, 'resume' if self.runtime == 'codex' else '--resume', resume_id] if resume_id else argv
        entries = None
        if self.runtime == 'dsh':
            try:
                entries = providers.catalog(self.runtime)
                self.dsh_choices = entries[1:]
            except (ValueError, RuntimeError):
                if self.selection is not None:
                    raise
                self.message = '无法核实 dsh 供应商目录'
        target = None
        if self.selection is not None:
            target = providers.resolve(self.runtime, self.selection, entries)
            self.explicit = target['id'] != 'default' or bool(self.selection.get('model'))
            self.selection = target
        elif self.runtime != 'dsh':
            try:
                self.selection = providers.catalog(self.runtime)[0]
            except (ValueError, RuntimeError):
                self.message = '未能读取默认配置，暂不可切换'
        return providers.prepare(self.runtime, argv, env, self.folder, target, resume_id, self.root, entries)

    def observe_codex(self, data):
        text = self.line_tail + data
        for signal in CODEX_STATE.finditer(text):
            if signal.end() > len(self.line_tail):
                self.awaiting_state = False
                self.codex_busy = signal[1] not in ('idle', 'done', 'error')
        for match in providers.CODEX_LINE.finditer(text):
            line = match.groups()
            if self.codex_line != line:
                if self.codex_line[0] and self.codex_line[0] != line[0]:
                    self.codex_busy = None
                self.codex_line = line
                self.verified = False
        self.line_tail = text[-300:]

    def mail_busy(self, sid):
        if self.locked or self.closed.is_set() or self.state == 'failed' or self.awaiting_state:
            return None
        if self.runtime == 'codex':
            return self.codex_busy if self.codex_line[0] == sid else None
        record = self.report()
        if record.get('session_id') != sid or record.get('error'):
            return None
        return record.get('busy')

    def report(self):
        if self.runtime == 'codex':
            record = providers.codex_status(self.root, *self.codex_line)
            if record:
                record['busy'] = self.codex_busy
            return record
        return providers.status(self.runtime, self.folder)

    def check(self, record, target, expected='', *, resumed=False):
        from link.terminal import session_uuid
        sid = session_uuid(record.get('session_id'))
        if not sid or expected and sid != expected:
            raise RuntimeError('原生会话身份不匹配')
        if record.get('error'):
            raise RuntimeError(record['error'] if self.runtime == 'dsh' else '原生状态异常')
        if self.runtime == 'claude':
            if resumed and record.get('source') != 'resume':
                raise RuntimeError('Claude Code 没有恢复原会话')
            if record.get('route') != target['route']:
                raise RuntimeError('Claude Code 实际接口或认证方式与选择不符')
        elif record.get('provider') != target['provider']:
            raise RuntimeError('实际供应商与选择不符')
        model = record.get('model')
        if not model or target['model'] and target['model'] != model:
            raise RuntimeError('未能确认目标模型')
        return sid, dict(target, model=model)

    def accept(self, item, sid, target):
        path = _path(self.data_root, item.identity['project_id'], self.runtime, sid)
        if path:
            write_json(path, public(target))
        self.sid = item.resume_id = sid
        self.selection, self.verified = target, True

    def refresh(self, item):
        if self.locked or self.closed.is_set() or self.runtime == 'codex' and self.verified:
            return
        record = self.report()
        observed = self.codex_line[0] if self.runtime == 'codex' else record.get('session_id')
        if self.sid and observed and observed != self.sid:
            # CLI 内部打开了另一条会话，原绑定不能为新会话提供恢复依据。
            if item.resume_id == self.sid:
                item.resume_id = ''
            self.verified = False
            self.message = '原生会话已变更，请重新核对会话身份'
            return
        if not record:
            return
        target = self.selection
        if self.runtime == 'dsh' and (not target or record.get('provider') != target['provider']
                                      or record.get('model') != target['model']):
            target = next((dict(c, model=record['model']) for c in self.dsh_choices
                           if c['provider'] == record.get('provider') and record.get('model') in c['models']), None)
        if not target:
            self.verified = False
            return
        try:
            sid, target = self.check(record, target, item.resume_id, resumed=bool(item.resume_id and not self.sid))
            if not self.verified or target != self.selection:
                self.accept(item, sid, target)
        except (OSError, RuntimeError) as exc:
            self.verified = False
            self.message = _reason(exc)

    def start(self, item):
        # Codex 在首条消息后才写入线程元数据，不能为探测供应商而自动发消息。
        if self.explicit and self.runtime != 'codex':
            self.state, self.message = 'starting', '正在核对供应商和原生会话'
            threading.Thread(target=self._verify_start, args=(item,), daemon=True).start()

    def _verify_start(self, item):
        try:
            sid, target = self.wait_ready(item, item.resume_id, self.closed)
            with item.changed:
                self.accept(item, sid, target)
                self.state = self.message = ''
        except Exception as exc:
            item.stop()
            with item.changed:
                self.state, self.message = 'failed', _reason(exc)

    def wait_ready(self, item, expected, stop):
        deadline = time.monotonic() + START_TIMEOUT
        while not stop.is_set() and time.monotonic() < deadline:
            with item.changed:
                if item.exited:
                    raise RuntimeError('CLI 在确认前退出')
                record = self.report()
            if record:
                target = providers.resolve(self.runtime, self.selection)
                return self.check(record, target, expected, resumed=bool(expected))
            stop.wait(.08)
        raise RuntimeError('等待原生会话确认超时')


def menu(runtime, item=None, reason=''):
    choices = providers.catalog(runtime)
    hint = ''
    if runtime == 'codex':
        hint = 'Codex 已有会话只支持在原配置下换模型。使用其他供应商请在新建时选择。'
    elif runtime == 'claude' and len(choices) == 1:
        hint = '可在 Claude 用户配置目录添加 <名称>.settings.json，配置接口、认证和模型。'
    if item:
        with item.changed:
            item.provider.refresh(item)
            if not reason and not item.provider.verified:
                reason = '无法核实当前原生会话和配置，请先完成首轮对话并检查 CLI 状态'
            if not reason and runtime == 'claude':
                report = item.provider.report()
                if not report.get('busy') and report.get('resumable') is False:
                    reason = '请先完成首轮对话，确保原会话可恢复'
            if runtime == 'dsh':
                models = item.provider.report().get('models', {})
                stamps = {c['stamp'] for c in item.provider.dsh_choices}
                choices = [dict(c, models=[m for m in c['models'] if m in models.get(c['provider'], [])])
                           for c in choices if c['stamp'] in stamps]
                choices = [dict(c, model=c['models'][0]) for c in choices if c['models']]
    return dict(choices=[dict(public(c), models=c['models']) for c in choices], reason=reason, hint=hint)


def submit(manager, item, data, guard):
    p = item.provider
    request_id = data.get('request_id')
    action = data.get('action', 'switch')
    if not valid_key(request_id) or action not in ('switch', 'cancel', 'retry'):
        raise ValueError('切换请求无效')
    with item.input_channel(), item.changed:
        if request_id in p.requests and action != 'cancel':
            return item.info()
        p.check_generation(data.get('generation'))
        if item.owner != data.get('client_id') or item.read_only:
            raise PermissionError('当前页面无权切换供应商')
        if action == 'cancel':
            if request_id != p.request_id or p.state != 'waiting':
                raise RuntimeError('当前没有可取消的等待')
            p.cancelled = True
            return item.info()
        retry = action == 'retry'
        if p.locked and not (retry and p.state == 'recovery_failed'):
            raise RuntimeError('正在切换或恢复原会话')
        if type(data.get('seq')) is not int or item.seq != data['seq']:
            raise RuntimeError('终端输入已更新，请重新确认')
        if retry:
            if p.state != 'recovery_failed':
                raise RuntimeError('没有需要恢复的会话')
            target = p.selection
            state = 'restoring'
        else:
            item.check_writer(item.owner, p.generation)
            p.refresh(item)
            if not p.verified or not p.sid or item.resume_id != p.sid:
                raise RuntimeError('无法核实当前原生会话和配置，仍在使用原供应商')
            guard(p.sid)
            target = data.get('choice')
            if not isinstance(target, dict):
                raise ValueError('请选择目标供应商')
            if all(target.get(k) == p.selection[k] for k in ('id', 'stamp', 'model')):
                p.requests.add(request_id)
                return item.info()
            record = p.report()
            if not record.get('busy') and record.get('resumable') is False:
                raise RuntimeError('请先完成首轮对话，确保原会话可恢复')
            if data.get('confirmed') is not True:
                raise ValueError('请先确认本轮已结束，终端没有未提交内容或授权提示')
            if p.runtime == 'codex' and target.get('id') != p.selection['id']:
                raise RuntimeError('此版本的 Codex 要求使用原供应商恢复，仍在使用 ' + p.selection['provider'])
            state = 'waiting' if record.get('busy') else 'switching'
        p.request_id, p.cancelled = request_id, False
        p.requests.add(request_id)
        p.state = state
        p.message = {'waiting': '正在等待本轮结束', 'switching': '正在切换供应商',
                     'restoring': '正在恢复原供应商'}[state]
        threading.Thread(target=_run, args=(manager, item, target, guard, retry), daemon=True).start()
        return item.info()


def _validate(item, choice):
    p = item.provider
    entries = providers.catalog(p.runtime)
    providers.resolve(p.runtime, p.selection, entries)
    target = providers.resolve(p.runtime, choice, entries)
    if p.runtime == 'claude':
        providers.check_claude(p.selection, p.root)
        providers.check_claude(target, p.root)
    if p.runtime == 'dsh':
        providers.resolve(p.runtime, target, p.dsh_choices)
        loaded = p.report().get('models', {})
        if target['model'] not in loaded.get(target['provider'], []):
            raise ValueError('dsh 未加载目标模型')
    return target


def _finish(item, state, message):
    with item.changed:
        item.provider.state, item.provider.message = state, message
        if state not in PENDING:
            item.provider.release_marker()
        item.changed.notify_all()


def _wait_idle(item):
    p = item.provider
    while not p.closed.is_set():
        with item.changed:
            if p.cancelled:
                raise RuntimeError('已取消切换')
            if item.exited:
                raise RuntimeError('原终端已经退出')
            record = p.report()
            p.check(record, p.selection, p.sid)
            if not record.get('busy'):
                if record.get('resumable') is False:
                    raise RuntimeError('请先完成首轮对话，确保原会话可恢复')
                p.state, p.message = 'switching', '正在切换供应商'
                return record
            p.state, p.message = 'waiting', '正在等待本轮结束'
        p.closed.wait(.15)
    raise RuntimeError('终端已关闭')


def _exit_original(item):
    p = item.provider
    # 用户已确认原生输入为空。只向 CLI 请求退出，绝不强制终止原进程。
    item.pty.write('\x04')
    if p.runtime == 'claude' and not p.closed.wait(.35) and not item.exited:
        item.pty.write('\x04')
    item.reader.join(EXIT_TIMEOUT)
    if item.reader.is_alive() or item.pty.isalive():
        raise RuntimeError('CLI 未正常退出，请先检查终端提示')


def _activate(manager, item, target, state, message):
    p = item.provider
    if p.closed.is_set():
        raise RuntimeError('终端已关闭')
    if p.runtime == 'dsh' and not item.exited:
        target = providers.resolve(p.runtime, target)
        report = dsh_provider.switch(p.folder, p.sid, target, DSH_TIMEOUT)
        with item.changed:
            sid, target = p.check(report, target, p.sid)
            p.accept(item, sid, target)
            _finish(item, state, message)
        return
    if p.runtime == 'dsh' and state != 'restored':
        raise RuntimeError('dsh 在切换期间已退出')
    if not item.exited or item.pty.isalive():
        raise RuntimeError('原进程尚未退出')
    if p.unclosed and (p.unclosed.reader.is_alive() or p.unclosed.pty.isalive()):
        raise RuntimeError('候选进程尚未退出')
    candidate = manager.start_process(item.identity['terminal_id'], item.identity['project_id'],
                                      p.runtime, p.root, *p.size, item.owner, p.sid, target)
    try:
        replacement = candidate.provider
        sid, verified = replacement.wait_ready(candidate, p.sid, p.closed)
        with candidate.changed:
            if candidate.exited or p.closed.is_set():
                raise RuntimeError('会话已退出')
            replacement.accept(candidate, sid, verified)
            replacement.state, replacement.message = state, message
        manager.replace(item, candidate)
    except Exception:
        candidate.stop()
        if candidate.reader.is_alive() or candidate.pty.isalive():
            p.unclosed = candidate
            raise RuntimeError('候选进程尚未退出') from None
        raise


def _run(manager, item, choice, guard, retry):
    p = item.provider
    reason = ''
    if not retry:
        try:
            _wait_idle(item)
            target = _validate(item, choice)
            if target == p.selection:
                _finish(item, 'success', '已在使用所选供应商和模型')
                return
            original = _wait_idle(item)
            guard(p.sid)
            if os.name == 'nt':
                from link.terminal import _host_marker
                p.marker = _host_marker(item.identity['terminal_id'], create=True)
            if p.runtime != 'dsh':
                _exit_original(item)
        except Exception as exc:
            _finish(item, 'failed', _reason(exc) + '，仍在使用原供应商')
            return
        try:
            _activate(manager, item, target, 'success', '已切换供应商和模型')
            return
        except Exception as exc:
            reason = _reason(exc) + '，'
            if p.runtime == 'dsh' and not item.exited:
                current = p.report()
                keys = ('session_id', 'provider', 'model', 'reasoning_effort')
                if all(current.get(key) == original.get(key) for key in keys):
                    _finish(item, 'failed', reason + '仍在使用原供应商')
                    return
            _finish(item, 'restoring', reason + '正在恢复原供应商')
    if p.closed.is_set():
        return
    try:
        guard(p.sid)
        _activate(manager, item, p.selection, 'restored', reason + '已恢复原供应商')
    except Exception as exc:
        _finish(item, 'recovery_failed', reason + '原会话恢复失败，' + _reason(exc))
