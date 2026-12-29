"""Router 的认证中转线程，只处理目录和结构化问答。"""
import http.client
import json
import threading
from urllib.parse import urlsplit

from link import peers, remote_ask
from link.ported import locked, valid_key

POLL_WAIT = 1
IO_TIMEOUT = 5
MAX_BATCH = 30


class MailError(ValueError):
    """通讯接口返回的明确拒绝。"""


def _post(store, settings, path, request, *, guard=None):
    # 直接连接，避免代理或重定向把 Bearer 凭据带到其他站点。
    parts = urlsplit(settings['url'])
    if parts.scheme == 'https':
        connection = http.client.HTTPSConnection
    elif parts.scheme == 'http' and parts.hostname == '127.0.0.1':
        connection = http.client.HTTPConnection
    else:
        raise ValueError('中转需要 HTTPS')
    conn = connection(parts.hostname, parts.port, timeout=IO_TIMEOUT)
    try:
        data = {'v': 2, 'instance': settings['instance'], **request}
        headers = {'Authorization': 'Bearer ' + settings['token'], 'Content-Type': 'application/json'}
        if guard is not None:
            # 桌面问答只保存在内存，写入前用同一把锁核对名片和问题是否仍有效。
            conn.connect()
            with guard(data) as valid:
                if not valid:
                    return None
                conn.sock.settimeout(1)
                conn.request('POST', '/v2/' + path, json.dumps(data, ensure_ascii=False).encode('utf-8'), headers)
                conn.sock.settimeout(IO_TIMEOUT)
        elif path == 'send':
            # DNS、握手和等待响应都在锁外，只有最后的授权检查和写入使用同一把锁。
            conn.connect()
            with locked(store.root / 'native'):
                if settings != peers.config(store):
                    return None
                data['items'][:] = remote_ask.recheck(store, data['items'])
                if not data['items']:
                    return None
                conn.sock.settimeout(1)
                conn.request('POST', '/v2/send', json.dumps(data, ensure_ascii=False).encode('utf-8'), headers)
                conn.sock.settimeout(IO_TIMEOUT)
        else:
            conn.request('POST', '/v2/' + path, json.dumps(data, ensure_ascii=False).encode('utf-8'), headers)
        response = conn.getresponse()
        if response.status != 200:
            if path == 'poll' and 'expected_user_id' in request and response.status == 409:
                if json.loads(response.read()).get('error') == 'account_changed':
                    raise ValueError('account_changed')
            if path.startswith('mail/'):
                if response.status == 404:
                    raise MailError('unsupported')
                if response.status in (400, 401, 409):
                    raise MailError(json.loads(response.read())['error'])
                raise OSError('Mail service unavailable.')
            raise ValueError('中转拒绝请求（%d）' % response.status)
        payload = json.loads(response.read())
        if (not isinstance(payload, dict) or payload.get('v') != 2 or payload.get('ok') is not True
                or not valid_key(payload.get('user_id'))):
            raise ValueError('中转响应无效')
        return payload
    finally:
        conn.close()


def exchange(store, settings, timeout=POLL_WAIT):
    """每次轮询携带最新发布。收到目录后再决定哪些待发记录仍在授权范围内。"""
    agents = peers.card(store, peers.state(store)['user_id'])
    payload = _post(store, settings, 'poll', dict(agents=agents, timeout=timeout))
    if settings != peers.config(store):
        return
    user = payload['user_id']
    if not isinstance(payload.get('agents'), list) or not isinstance(payload.get('items'), list):
        raise ValueError('中转响应无效')
    peers.update(store, settings, user, payload['agents'])
    remote_ask.receive(store, payload['items'])
    pending = remote_ask.pending(store)
    for start in range(0, len(pending), MAX_BATCH):
        if settings != peers.config(store):
            return
        batch = pending[start:start + MAX_BATCH]
        response = _post(store, settings, 'send', {'items': batch})
        if response is None:
            continue
        results = response['results']
        if response['user_id'] != user or len(results) != len(batch):
            raise ValueError('中转回执无效')
        accepted = [item for item, result in zip(batch, results)
                    if result.get('ok') is True and result.get('id') == item['id']]
        remote_ask.confirm(store, accepted)


class Supervisor:
    """随 Router 启停。断线清空可见目录，重连依赖本地记录重试未确认的问答。"""

    def __init__(self, store):
        self.store = store
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=IO_TIMEOUT + POLL_WAIT + 1)

    def _logout(self, settings):
        if not settings:
            return
        peers.update(self.store, settings)
        try:
            _post(self.store, settings, 'poll', {'logout': True})
        except (OSError, http.client.HTTPException, ValueError):
            pass

    def _loop(self):
        active = {}
        delay = 1
        try:
            while not self._stop.is_set():
                try:
                    settings = peers.config(self.store)
                    if active != settings:
                        self._logout(active)
                        active = settings
                        delay = 1
                    if not active:
                        self._stop.wait(1)
                        continue
                    exchange(self.store, active)
                    delay = 1
                except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
                    peers.update(self.store, active, error='中转连接失败，请检查地址、证书、凭据和实例占用')
                    self._stop.wait(delay)
                    delay = min(8, delay * 2)
        finally:
            self._logout(active)
