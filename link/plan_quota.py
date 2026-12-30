"""读取本机套餐额度，只返回用于展示的名称和数值。"""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.request import Request, build_opener

import yaml

SERVICES = {
    'chatgpt': ('https://chatgpt.com/backend-api/wham/usage', 'access_token'),
    'deepseek': ('https://api.deepseek.com/user/balance', 'DEEPSEEK_API_KEY'),
    'zai-coding-cn': ('https://open.bigmodel.cn/api/monitor/usage/quota/limit', 'ZAI_CODING_CN_API_KEY'),
}


def _query(url, key, account):
    request = Request(url)
    request.add_unredirected_header('Authorization', 'Bearer ' + key)
    if account:
        request.add_unredirected_header('ChatGPT-Account-Id', account)
    with build_opener().open(request, timeout=5) as response:
        return json.load(response)


def _percent(used):
    if type(used) not in (int, float) or not 0 <= used <= 100:
        return '未知'
    return f'{100 - used}%'


def _chatgpt(data):
    parts = []
    for field in ('primary_window', 'secondary_window'):
        window = data['rate_limit'].get(field)
        if not window:
            continue
        seconds = window['limit_window_seconds']
        label = '本周' if seconds == 604800 else f'{seconds / 3600:g} 小时'
        parts.append(f"{label}剩余 {_percent(window.get('used_percent'))}")
    return ' · '.join(parts) or '未知'


def _balance(data):
    parts = []
    for info in data['balance_infos']:
        currency = info['currency']
        prefix = {'CNY': '¥', 'USD': '$'}.get(currency, currency + ' ')
        amount = Decimal(str(info['total_balance']))
        if not amount.is_finite():
            raise ValueError
        value = format(amount, 'f') if 0 < abs(amount) < Decimal('0.01') else f'{amount:.2f}'
        parts.append(prefix + value)
    return '余额 ' + ' · '.join(parts) if parts else '未知'


def _glm(data):
    # 智谱的次数额度与套餐窗口分开统计。
    windows = {(item.get('unit'), item.get('number')): _percent(item.get('percentage'))
               for item in data['limits'] if isinstance(item, dict) and item.get('type') == 'TOKENS_LIMIT'}
    return f"5 小时剩余 {windows.get((3, 5), '未知')} · 本周剩余 {windows.get((6, 1), '未知')}"


def _read(path):
    try:
        return yaml.load(path.read_bytes(), Loader=yaml.BaseLoader)
    except (OSError, yaml.YAMLError, ValueError):
        return None


def _providers(home):
    providers = {}
    for profile in ('desktop', 'dsh-tui', 'headless'):
        entries = _read(home / 'profiles' / profile / 'cordis.patch.yml')
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            config = entry.get('config')
            if not isinstance(config, dict) or not isinstance(config.get('providers'), dict):
                continue
            for name, options in config['providers'].items():
                if isinstance(options, dict):
                    profiles = providers.setdefault(name, {})
                    if options not in profiles.values():
                        profiles[profile] = options
    if 'deepseek' not in providers:
        yield 'deepseek', 'DeepSeek', {}
    for name, profiles in providers.items():
        for profile, options in profiles.items():
            label = options.get('displayName') or name
            if len(profiles) > 1:
                label += f' ({profile})'
            yield name, label, options


def _service(name, options):
    base = options.get('baseURL', '').rstrip('/')
    if not base:
        return name if name in ('deepseek', 'zai-coding-cn') else None
    if base in ('https://api.deepseek.com', 'https://api.deepseek.com/v1'):
        return 'deepseek'
    if base == 'https://open.bigmodel.cn/api/coding/paas/v4':
        return 'zai-coding-cn'
    return None


def get_plan_quotas():
    codex = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex')
    home = Path(os.getenv('DSH_HOME') or Path.home() / '.dsh')
    auth = _read(codex / 'auth.json') or {}
    tokens = auth.get('tokens') or {} if isinstance(auth, dict) else {}
    credentials = _read(home / '.credentials.yaml') or {}
    refs = credentials.get('refs') or {} if isinstance(credentials, dict) else {}
    jobs = [('ChatGPT', 'chatgpt', tokens.get('access_token'), tokens.get('account_id'))]
    for name, label, options in _providers(home):
        service = _service(name, options)
        if not service:
            jobs.append((label, None, None, None))
            continue
        env = options.get('apiKeyEnv', SERVICES[service][1])
        key = options.get('apiKey') or os.getenv(env) or refs.get(env)
        jobs.append((label, service, key, None))

    def fetch(job):
        name, service, key, account = job
        detail = '不支持查询'
        if service:
            try:
                if not key:
                    raise ValueError
                data = _query(SERVICES[service][0], key, account)
                if service == 'zai-coding-cn':
                    detail = _glm(data['data'])
                elif service == 'deepseek':
                    detail = _balance(data)
                else:
                    detail = _chatgpt(data)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation):
                detail = '暂无法查询'
        return {'name': name, 'detail': detail}

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(fetch, jobs))
