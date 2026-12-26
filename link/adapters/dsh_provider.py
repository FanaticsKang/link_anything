"""通过独占目录与当前 dsh 进程的原生插件通信。"""
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from uuid import uuid4

from link.adapters import child_env, dsh
from link.ported import replace_retry


PLUGIN = Path(__file__).resolve().with_suffix('.mjs')
ERRORS = {
    'session': 'dsh 主会话已变更',
    'busy': 'dsh 主会话正在处理任务',
    'model': 'dsh 未提供目标模型或所需能力',
    'expired': 'dsh 切换请求已过期',
    'unsupported': '此版本 dsh 缺少主会话模型选择接口',
    'selection': 'dsh 未能确认目标供应商和模型',
}


_catalog_lock = threading.Lock()
_cache = {}


def _query(argv, action):
    node, script, _, profile = argv
    try:
        result = subprocess.run(
            [node, str(PLUGIN), script, profile, action], env=child_env(), timeout=12,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError('无法读取 dsh 供应商配置') from None


def _signature(files):
    values = []
    for path in files:
        try:
            stat = os.stat(path)
            values.append((stat.st_mtime_ns, stat.st_size))
        except OSError:
            values.append(None)
    return values


def catalog() -> list[dict]:
    """复用最近一次解析结果，配置、插件或凭据文件变化时立即重新解析。"""
    argv = dsh.launch_argv()
    key = (argv, os.environ.get('DSH_HOME'), hash(tuple(child_env().items())))
    with _catalog_lock:
        if (_cache.get('key') == key and time.monotonic() < _cache['until']
                and _signature(_cache['files']) == _cache['signature']):
            return _cache['rows']
        data = _query(argv, 'catalog')
        files = [PLUGIN, argv[1], *data['files']]
        _cache.update(key=key, files=files, signature=_signature(files),
                      rows=data['rows'], until=time.monotonic()+150)
        return data['rows']


def read_balance():
    return _query(dsh.launch_argv(), 'balance')


def _target(selection: dict) -> dict:
    return {'provider': selection['provider'], 'model': selection['model']}


def prepare(folder: Path, selection: dict | None) -> list[str]:
    folder = folder.resolve()
    config = {'folder': str(folder), 'selection': _target(selection) if selection else None}
    entry = {'id': 'link-dsh-provider', 'name': str(PLUGIN), 'config': config}
    filename = folder / 'link.patch.yml'
    filename.write_text(json.dumps([{'insert': [entry]}]), encoding='utf-8')
    return ['--patch', str(filename)]


def _read(filename: Path) -> dict:
    try:
        data = json.loads(filename.read_bytes())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if data.get('error'):
        data['error'] = ERRORS.get(data['error'], ERRORS['selection'])
    return data


def status(folder: Path) -> dict:
    return _read(folder / 'status.json')


def switch(folder: Path, session_id: str, selection: dict, timeout: float) -> dict:
    """写入带期限的请求，只接受同一请求和同一主会话的回执。"""
    deadline = time.monotonic() + timeout
    request_id = uuid4().hex
    target = _target(selection)
    request = dict(target, session_id=session_id, id=request_id,
                   expires=int((time.time() + timeout) * 1000))
    try:
        temp = folder / f'{request_id}.tmp'
        temp.write_text(json.dumps(request), encoding='utf-8')
        # Windows 上插件可能正在读取上一条请求，只重试同一编号的原子替换。
        replace_retry(temp, folder / 'request.json')
    except OSError:
        raise RuntimeError('无法联系 dsh 主会话') from None
    while time.monotonic() < deadline:
        reply = _read(folder / 'reply.json')
        if reply.pop('id', None) != request_id:
            time.sleep(0.025)
            continue
        if reply.get('error'):
            raise RuntimeError(reply['error'])
        if reply.get('session_id') != session_id or _target(reply) != target:
            raise RuntimeError(ERRORS['selection'])
        return reply
    raise RuntimeError('等待 dsh 确认切换超时')
