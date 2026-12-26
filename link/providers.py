"""解析用户目录的原生供应商。对外只提供可选择的标识，启动时重新读取凭据。"""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import sys
import time
from urllib.parse import urlsplit

from link.adapters.provider_hook import CLAUDE_EXTRA_AUTH, route_stamp
from link.ported import read_json, write_json


MODEL_ID = re.compile(r'[\w][\w./:+@\-\[\]]{0,191}')
CLAUDE_KEYS = ('ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_API_KEY')
CLAUDE_BASE = 'ANTHROPIC_BASE_URL'
CLAUDE_MODEL = 'ANTHROPIC_MODEL'
CLAUDE_ALIASES = tuple(f'ANTHROPIC_DEFAULT_{tier}_MODEL' for tier in ('HAIKU', 'SONNET', 'OPUS', 'FABLE'))
CLAUDE_ENV = (*CLAUDE_KEYS, CLAUDE_BASE, CLAUDE_MODEL, *CLAUDE_ALIASES,
              'ANTHROPIC_SMALL_FAST_MODEL', 'CLAUDE_CODE_SUBAGENT_MODEL')
CLAUDE_CLOUD = ('CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY',
                'CLAUDE_CODE_USE_ANTHROPIC_AWS')
_proxy_models = {}


def remember_proxy_models(stamp, models):
    """仅允许在同一供应商配置下使用后台刚从本机代理核实的模型。"""
    _proxy_models[stamp] = (time.monotonic() + 300, tuple(models))


def _option(key, label, provider, model, identity, models=()):
    stamp = hashlib.sha256(json.dumps([key, provider, model, identity], sort_keys=True,
                                     default=str).encode()).hexdigest()
    return dict(id=key, label=label, provider=provider, model=model, stamp=stamp,
                models=list(dict.fromkeys(m for m in models if m)))


def _home(variable, subdir):
    return Path(os.environ.get(variable) or Path.home() / subdir)


def _codex_catalog(routes=None):
    try:
        import tomllib
    except ImportError:
        raise RuntimeError('读取 Codex 配置需要 Python 3.11 及以上版本') from None
    root = _home('CODEX_HOME', '.codex')
    base = root / 'config.toml'
    try:
        config = tomllib.loads(base.read_text(encoding='utf-8-sig')) if base.exists() else {}
    except (OSError, ValueError):
        raise ValueError('无法读取 Codex 配置，请检查 config.toml') from None
    entries = config.get('model_providers', {})
    current = config.get('model_provider', 'openai')
    if not isinstance(entries, dict) or not isinstance(current, str):
        raise ValueError('Codex 供应商配置格式错误')

    def option(key, label, provider, model, profile=None):
        profile = profile or {}
        extra = profile.get('model_providers', {}).get(provider)
        entry = entries.get(provider, {})
        if not isinstance(entry, dict) or not isinstance(extra or {}, dict):
            raise ValueError('Codex 供应商定义格式错误')
        entry = {**entry, **(extra or {})}
        if not isinstance(model, str):
            raise ValueError('Codex 模型格式错误')
        account = None
        if provider == 'openai' or entry.get('requires_openai_auth'):
            try:
                auth = read_json(root / 'auth.json', {})
                account = (auth.get('tokens') or {}).get('account_id')
            except (ValueError, OSError, AttributeError):
                raise ValueError('无法核对 Codex 账号') from None
        identity = [str(root), entry.get('base_url'), entry.get('env_key'), entry.get('wire_api'),
                    entry.get('requires_openai_auth'), profile.get('openai_base_url', config.get('openai_base_url')),
                    account, os.environ.get('OPENAI_BASE_URL')]
        if routes is not None:
            routes[key] = (entry.get('base_url') or identity[5] or identity[7] or '', entry.get('env_key'))
        return _option(key, label, provider, model, identity)

    yield option('default', 'CLI 默认', current, config.get('model', ''))
    for provider in sorted({'openai', *entries} - {current}):
        if MODEL_ID.fullmatch(provider):
            yield option('provider:' + provider, provider, provider, '')
    for path in sorted(root.glob('*.config.toml')):
        name = path.name[:-len('.config.toml')]
        if not name or name.startswith('-') or path.is_symlink():
            continue
        try:
            profile = tomllib.loads(path.read_text(encoding='utf-8-sig'))
            provider = profile.get('model_provider', current)
            model = profile.get('model', config.get('model', '') if provider == current else '')
            if isinstance(provider, str) and MODEL_ID.fullmatch(provider):
                yield option('profile:' + name, name + ' · ' + provider, provider, model, profile)
        except (OSError, ValueError, TypeError, AttributeError):
            continue


def _claude_configs():
    root = _home('CLAUDE_CONFIG_DIR', '.claude')
    default = root / 'settings.json'
    for path in [default, *sorted(root.glob('*.settings.json'))]:
        primary = path == default
        if not primary and path.is_symlink():
            continue
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
            values = data.get('env', {})
            if not isinstance(values, dict):
                raise ValueError()
            if primary:
                values = {**os.environ, **values}
            env = {key: values[key] for key in CLAUDE_ENV if values.get(key)}
            if not all(isinstance(v, str) and '\0' not in v for v in env.values()):
                raise ValueError()
            model = env.get(CLAUDE_MODEL) or data.get('model', '')
            if not isinstance(model, str):
                raise ValueError()
            url = env.get(CLAUDE_BASE, '')
            auth = [key for key in CLAUDE_KEYS if key in env]
            if primary:
                auth.extend(key for key in CLAUDE_EXTRA_AUTH if values.get(key))
            if not primary:
                parsed = urlsplit(url)
                if (set(data) - {'env', 'model', '$schema'} or set(values) - set(CLAUDE_ENV)
                        or parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
                        or len(auth) != 1 or not MODEL_ID.fullmatch(model)):
                    continue
            name = 'CLI 默认' if primary else path.name[:-len('.settings.json')]
            key = 'default' if primary else 'settings:' + name
            identity = [str(path), url, auth, [env.get(k) for k in CLAUDE_ALIASES],
                        [values.get(k) for k in CLAUDE_CLOUD], data.get('apiKeyHelper')]
            models = [model, *(env.get(k) for k in CLAUDE_ALIASES)]
            yield dict(_option(key, name, key, model, identity, models), route=route_stamp(values)), env
        except (OSError, ValueError, AttributeError):
            if primary:
                raise ValueError('无法读取 Claude Code 用户设置') from None


def catalog(runtime):
    if runtime == 'codex':
        return list(_codex_catalog())
    if runtime == 'claude':
        choices = [choice for choice, _ in _claude_configs()]
        for choice in choices:
            expires, extra = _proxy_models.get(choice['stamp'], (0, ()))
            if expires > time.monotonic():
                choice['models'] = list(dict.fromkeys([*choice['models'], *extra]))
        return choices
    if runtime == 'dsh':
        from link.adapters import dsh_provider
        return [_option('default', 'CLI 默认', '', '', ''), *dsh_provider.catalog()]
    raise ValueError('未知终端类型')


def resolve(runtime, choice, entries=None):
    """重建可信选择，忽略浏览器传入的其他字段。"""
    if not isinstance(choice, dict):
        raise ValueError('供应商选择无效')
    for entry in catalog(runtime) if entries is None else entries:
        if entry['id'] != choice.get('id') or entry['stamp'] != choice.get('stamp'):
            continue
        model = choice.get('model', entry['model'])
        if not model and entry['id'] == 'default' and not entry['model']:
            return entry
        if not isinstance(model, str) or not MODEL_ID.fullmatch(model):
            raise ValueError('请填写有效的模型 ID')
        if entry['models'] and model not in entry['models'] and not (
                runtime == 'claude' and entry['id'] == 'default' and not entry['model']):
            raise ValueError('模型已不可用，请重新选择')
        return dict(entry, model=model)
    raise ValueError('供应商配置已更改或删除，请检查原配置')


def check_claude(selection, project=None):
    """Claude 会合并各层设置。阻止不匹配的旧凭据或模型别名流入目标进程。"""
    if not selection or selection['id'] == 'default':
        return
    root = _home('CLAUDE_CONFIG_DIR', '.claude')
    path = root / (selection['label'] + '.settings.json')
    files = [root / 'settings.json']
    if project:
        files.extend(project / '.claude' / name for name in ('settings.json', 'settings.local.json'))
    try:
        values = read_json(path)['env']
        for file in files:
            data = read_json(file, {})
            existing = {key.upper(): value for key, value in data.get('env', {}).items()}
            if (data.get('apiKeyHelper') or any(existing.get(k) for k in (*CLAUDE_CLOUD, *CLAUDE_EXTRA_AUTH))
                    or any(existing.get(k) and not values.get(k) for k in CLAUDE_KEYS)
                    or any(existing.get(k) and k not in values for k in CLAUDE_ENV if k != CLAUDE_MODEL)):
                raise ValueError()
    except (ValueError, OSError, AttributeError, TypeError, KeyError):
        raise ValueError('Claude Code 设置冲突，请检查认证类型、云服务和模型别名') from None
    return path


def _claude_args(folder, selection, env, project):
    model = ''
    args = []
    if selection and selection['id'] != 'default':
        source = next((values for entry, values in _claude_configs()
                       if entry['stamp'] == selection['stamp']), None)
        if not source:
            raise ValueError('Claude Code 供应商配置已更改')
        if any(env.get(k) == '1' for k in CLAUDE_CLOUD):
            raise ValueError('Claude Code 当前云服务与所选接口冲突')
        # Claude 用户设置的 env 可覆盖继承值，目标文件需同时作为本次命令行设置。
        args.extend(['--settings', str(check_claude(selection, project))])
        for key in CLAUDE_EXTRA_AUTH:
            env.pop(key, None)
        for key in CLAUDE_ENV:
            env[key] = source.get(key, '')
        model = selection['model']
        env[CLAUDE_MODEL] = model
    elif selection:
        model = selection['model']
    # 钩子只报告当前进程的会话身份、模型和忙闲状态，不接收浏览器提供的命令。
    hook = Path(__file__).parent / 'adapters' / 'provider_hook.py'
    python = Path(sys.executable)
    if python.name.lower() == 'pythonw.exe':
        python = python.with_name('python.exe')
    command = shlex.join([python.as_posix(), '-I', hook.as_posix(), folder.as_posix()])
    handler = [{'hooks': [{'type': 'command', 'command': command}]}]
    config = folder / 'hooks' / 'hooks.json'
    write_json(folder / '.claude-plugin' / 'plugin.json', {'name': 'link-status', 'version': '1.0.0'})
    write_json(config, {'hooks': {name: handler for name in ('SessionStart', 'UserPromptSubmit', 'Stop', 'StopFailure')}})
    args.extend(['--plugin-dir', str(folder)])
    if model:
        args.extend(['--model', model])
    return args


def prepare(runtime, argv, env, folder, selection, resume_id, project=None, entries=None):
    """组装本次启动参数。原生 UUID 始终作为单独参数传给 CLI。"""
    args = list(argv)
    if selection:
        selection = resolve(runtime, selection, entries)
    if runtime == 'codex' and selection:
        if selection['id'].startswith('profile:'):
            args.extend(['--profile', selection['id'].split(':', 1)[1]])
        else:
            args.extend(['-c', 'model_provider=' + json.dumps(selection['provider'], ensure_ascii=False)])
        if selection['model']:
            args.extend(['--model', selection['model']])
    elif runtime == 'claude':
        args.extend(_claude_args(folder, selection, env, project))
    elif runtime == 'dsh':
        from link.adapters import dsh_provider
        args.extend(dsh_provider.prepare(folder, selection if selection and selection['provider'] else None))
    if resume_id:
        args.extend(['resume' if runtime == 'codex' else '--resume', resume_id])
    if runtime == 'codex':
        # 只覆盖本次 TUI 的状态栏，线程身份还必须和本机数据库中的项目、供应商相符。
        args.extend(['-c', 'tui.status_line=["session-id","model-name"]'])
    return args


CODEX_LINE = re.compile(r'\x1b\[\d+;[13]H(?:\x1b\[[\d;]*m| )+([a-f0-9-]{36})'
                        r'(?:\x1b\[[\d;]*[Hm]| )+·(?:\x1b\[[\d;]*[Hm]| )+'
                        r'([\w./:+@\-\[\]]{1,192})\x1b')


def codex_status(root, session_id, model):
    """状态栏先于首轮持久化出现。只按 ID 查询元数据，禁止读写对话正文。"""
    db = _home('CODEX_HOME', '.codex') / 'state_5.sqlite'
    if not session_id or not db.is_file():
        return {}
    try:
        con = sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=.05)
        try:
            row = con.execute('SELECT cwd,model_provider FROM threads WHERE id=?', (session_id,)).fetchone()
        finally:
            con.close()
        if row and Path(row[0]).samefile(root):
            return dict(session_id=session_id, provider=row[1], model=model)
    except (OSError, ValueError, sqlite3.Error):
        pass
    return {}


def status(runtime, folder):
    if runtime == 'dsh':
        from link.adapters import dsh_provider
        return dsh_provider.status(folder)
    try:
        report = read_json(folder / 'status.json', {})
        return report if isinstance(report, dict) else {}
    except (OSError, ValueError):
        return {}
