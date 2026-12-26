"""托盘在后台读取本机模型清单与账户额度。页面只读已完成的快照。"""
import http.client
import json
import os
import threading
import time
from urllib.parse import urlsplit

from link import providers, provider_switch
from link.adapters import codex, dsh_provider
from link.ported import read_json


def _get(url, headers):
    # 只由下方已核实的供应商调用。禁止自动跟随跳转，响应及认证信息不写日志。
    parsed = urlsplit(url)
    connection = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
    client = connection(parsed.hostname, parsed.port, timeout=6)
    try:
        client.request('GET', parsed.path, headers=headers)
        response = client.getresponse()
        if response.status == 200:
            return json.loads(response.read(1024 * 1024))
    finally:
        client.close()
    return {}


def _models(values):
    return list(dict.fromkeys(v for v in values if isinstance(v, str) and providers.MODEL_ID.fullmatch(v)))[:128]


def _remaining(label, used):
    if type(used) in (int, float) and 0 <= used <= 100:
        return f'{label} 剩余 {100 - used:g}%'
    return ''


def _claude_quota():
    root = providers._home('CLAUDE_CONFIG_DIR', '.claude')
    token = os.environ.get('CLAUDE_CODE_OAUTH_TOKEN') or (
        read_json(root / '.credentials.json', {}).get('claudeAiOauth') or {}).get('accessToken')
    if not token:
        return ''
    data = _get('https://api.anthropic.com/api/oauth/usage', {
        'Authorization': 'Bearer ' + token, 'anthropic-beta': 'oauth-2025-04-20'})
    return ' · '.join(filter(None, (
        _remaining(label, (data.get(key) or {}).get('utilization'))
        for key, label in [('five_hour', '5 小时'), ('seven_day', '本周')])))


def _zai_quota(host, token):
    data = _get('https://' + host + '/api/monitor/usage/quota/limit', {'Authorization': token})
    limits = (data.get('data') or {}).get('limits') or []
    return ' · '.join(filter(None, (
        _remaining('智谱套餐', limit.get('percentage')) for limit in limits if limit.get('type') == 'TOKENS_LIMIT')))


def _routes(runtime):
    if runtime == 'codex':
        routes = {}
        choices = list(providers._codex_catalog(routes))
        root = providers._home('CODEX_HOME', '.codex')
        try:
            entries = read_json(root / 'models_cache.json', {}).get('models', [])
            models = [m.get('slug') for m in entries if m.get('visibility', 'list') == 'list']
        except (AttributeError, TypeError, ValueError, OSError):
            models = []
        for choice in choices:
            url, key = routes[choice['id']]
            official = choice['provider']=='openai' and not choice['id'].startswith('profile:') and (
                not url or url.rstrip('/') == 'https://api.openai.com/v1')
            if official:
                choice['models'] = models
            token = os.environ.get(key) if key in ('ZAI_API_KEY', 'ZHIPU_API_KEY', 'ZHIPUAI_API_KEY') else None
            yield choice, url, token, codex.read_quota if official else None
    elif runtime == 'claude':
        for choice, env in providers._claude_configs():
            url = env.get(providers.CLAUDE_BASE, '')
            token = next((env[k] for k in providers.CLAUDE_KEYS if env.get(k)), None)
            official = (url.rstrip('/') in ('', 'https://api.anthropic.com') and not token and
                        not any(os.environ.get(k) for k in providers.CLAUDE_CLOUD))
            if official:
                choice['models'].extend(['sonnet','opus','haiku'])
            yield choice, url, token, _claude_quota if official else None
    else:
        for choice in providers.catalog('dsh'):
            reader = dsh_provider.read_balance if choice['id']=='deepseek-official' else None
            yield choice, '', None, reader


class Catalog:
    def __init__(self):
        self._rows = {}
        self._stop = threading.Event()

    def start(self):
        for runtime in ('codex', 'claude', 'dsh'):
            threading.Thread(target=self._run, args=(runtime,), daemon=True, name='catalog-' + runtime).start()

    def _run(self, runtime):
        while not self._stop.is_set():
            try:
                self.refresh(runtime)
            except (ValueError, RuntimeError, OSError, TypeError, AttributeError):
                self._rows[runtime] = []
            if self._stop.wait(120):
                break

    def close(self):
        self._stop.set()

    def snapshot(self):
        return self._rows.copy()

    def refresh(self, runtime):
        routes = list(_routes(runtime))
        previous = {row['stamp']:row for row in self._rows.get(runtime, [])}
        rows = []
        work = []
        now = int(time.time()*1000)
        for choice, url, token, read in routes:
            row = provider_switch.public(choice)
            old = previous.get(row['stamp'], {})
            row['models'] = _models([row['model'], *choice['models']])
            parsed = urlsplit(url)
            if token and parsed.netloc in ('open.bigmodel.cn','api.z.ai') and parsed.scheme == 'https':
                read = lambda host=parsed.hostname, key=token: _zai_quota(host,key)
            if read:
                row['pending'] = True
                if old.get('quota') and now-old['at'] < 600000:
                    row.update(quota=old['quota'],at=old['at'])
            rows.append(row)
            work.append((read,url,token,not choice['models'] and read is codex.read_quota and row['id']=='default'))
        # 每次替换整份列表。慢账户接口不会阻塞工作台快照，也不会让已发布的对象发生变化。
        self._rows[runtime] = rows
        for index, (read,url,token,query_models) in enumerate(work):
            if self._stop.is_set():
                break
            row = dict(rows[index])
            if query_models:
                row['models'] = _models([*row['models'], *codex.read_models()])
                rows = [*rows[:index], dict(row), *rows[index+1:]]
                self._rows[runtime] = rows
            if read:
                try:
                    quota = read()
                except (ValueError, RuntimeError, OSError, AttributeError, TypeError, http.client.HTTPException):
                    quota = ''
                if quota:
                    row.update(quota=quota,at=int(time.time()*1000))
                else:
                    row['stale'] = True
                row.pop('pending')
            parsed = urlsplit(url)
            if token and parsed.hostname in ('127.0.0.1','::1','localhost') and parsed.scheme in ('http','https'):
                try:
                    base = url.rstrip('/')
                    endpoint = base + ('/models' if base.endswith('/v1') else '/v1/models')
                    data = _get(endpoint, {'Authorization':'Bearer ' + token})
                    row['models'] = _models([*row['models'], *(m.get('id') for m in data.get('data', []))])
                    if runtime == 'claude' and data.get('data'):
                        row['custom'] = True
                        providers.remember_proxy_models(row['stamp'], row['models'])
                except (ValueError, OSError, AttributeError, TypeError, http.client.HTTPException):
                    pass
            rows = [*rows[:index], row, *rows[index+1:]]
            self._rows[runtime] = rows
