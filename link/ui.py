"""仅监听回环地址的桌面会话工作台。"""
import ctypes
import hashlib
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3
import sys
import time
import webbrowser

from link import local_pairs, workspace
from link.desktop_monitor import DesktopMonitor
from link import device_link
from link.collaboration import Collaboration, CollaborationRuntime

HOST = '127.0.0.1'
STATIC_DIR = Path(__file__).resolve().parent / 'static'
ASSETS = {
    '/': ('workspace.html', 'text/html'),
    '/workspace': ('workspace.html', 'text/html'),
    '/static/workspace.css': ('workspace.css', 'text/css'),
    '/static/desktop_observer.js': ('desktop_observer.js', 'text/javascript'),
    '/static/vendor/markdown-it.min.js': ('vendor/markdown-it.min.js', 'text/javascript'),
    '/static/vendor/highlight.min.js': ('vendor/highlight.min.js', 'text/javascript'),
    '/static/consultation.js': ('consultation.js', 'text/javascript'),
    '/static/local_pairs.js': ('local_pairs.js', 'text/javascript'),
    '/static/device_pairs.js': ('device_pairs.js', 'text/javascript'),
    '/static/local_pairs.css': ('local_pairs.css', 'text/css'),
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
MAX_BODY = 8192


def _acquire_singleton(root):
    if os.name != 'nt':
        return None
    key = str(root.resolve()).casefold()
    name = 'Local\\link_anything_tray_' + hashlib.sha256(key.encode()).hexdigest()[:32]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, 0, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        kernel.CloseHandle(ctypes.c_void_p(handle))
        raise RuntimeError('LA is already running for this data directory.')
    return handle


class _Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, format, *args):
        pass

    def _reply(self, status, body=b'', mime='text/plain'):
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Content-Security-Policy', CSP)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.end_headers()
        self.wfile.write(body)

    def _request(self):
        lengths = self.headers.get_all('Content-Length', [])
        length = None
        if len(lengths) == 1 and lengths[0].isascii() and lengths[0].isdigit():
            length = int(lengths[0]) if len(lengths[0]) <= 10 else 65537
        try:
            self._dispatch(length)
        finally:
            # 每条连接只处理一次请求。限时排空，避免 Windows 丢弃拒绝响应。
            if length != 0 and not getattr(self, '_consumed', False) and (lengths or 'Transfer-Encoding' in self.headers):
                deadline = time.monotonic() + .5
                remaining = min(length or 65536, 65536)
                while remaining and time.monotonic() < deadline:
                    self.connection.settimeout(max(.001, deadline - time.monotonic()))
                    chunk = self.rfile.read1(remaining)
                    if not chunk:
                        break
                    remaining -= len(chunk)

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _request

    def _dispatch(self, length):
        port = self.server.server_port
        hosts = self.headers.get_all('Host', [])
        if len(hosts) != 1 or hosts[0] not in (f'{HOST}:{port}', f'localhost:{port}'):
            return self._reply(403)
        path = self.requestline.split()[1].split('?', 1)[0]
        if self.command == 'GET':
            if path not in ASSETS:
                return self._reply(404)
            name, mime = ASSETS[path]
            try:
                content = (STATIC_DIR / name).read_bytes()
            except OSError:
                return self._reply(404)
            return self._reply(200, content, mime)
        if self.command != 'POST':
            return self._reply(405)
        action = path.removeprefix('/api/desktop/')
        qa = self.server.consultation
        service = self.server.collaboration
        device = action in service.actions
        if path == action or not device and action not in workspace.ACTIONS | qa.actions | local_pairs.ACTIONS:
            return self._reply(404)
        command = action == 'qa_command'
        token = qa.secret if command else self.server.token
        if action in ('device_command', 'device_plugin'):
            token = service.credential(action)
        if not token or self.headers.get_all('Authorization') != ['Bearer ' + token]:
            return self._reply(403)
        if self.headers.get_all('Origin', []) not in ([], ['http://' + hosts[0]]):
            return self._reply(403)
        if length is None or 'Transfer-Encoding' in self.headers:
            return self._reply(400)
        if length > (65536 if command or device else MAX_BODY):
            return self._reply(413)
        if len(self.headers.get_all('Content-Type', [])) != 1 or self.headers.get_content_type() != 'application/json':
            return self._reply(415)
        raw = self.rfile.read(length)
        self._consumed = True
        try:
            checks = dict(object_pairs_hook=device_link._object, parse_float=device_link._finite,
                          parse_constant=device_link._finite) if device else {}
            data = json.loads(raw.decode('utf-8'), **checks)
            if len(raw) != length or not isinstance(data, dict):
                return self._reply(400)
            if device:
                # 正文可能在旧实例中开始读取，处理前须再次核对凭据。
                try:
                    result = service.handle(action, data, credential=token)
                except PermissionError:
                    return self._reply(403)
            elif action in local_pairs.ACTIONS:
                result = local_pairs.handle(self.server.monitor, action, data)
            elif action in qa.actions:
                result = qa.handle(action, data)
            else:
                result = workspace.handle(self.server.monitor, action, data)
        except (ValueError, RecursionError):
            return self._reply(400)
        except KeyError:
            return self._reply(404)
        except Exception:
            return self._reply(500)
        try:
            body = json.dumps(result, allow_nan=False).encode()
        except (TypeError, ValueError):
            return self._reply(500)
        self._reply(200, body, 'application/json')


class UiServer(ThreadingHTTPServer):
    # 等已接入的请求退出后再关闭监控库。
    daemon_threads = False

    def __init__(self, data_root, token, port=0):
        if not token:
            raise ValueError('Empty token')
        self.token = token
        root = Path(data_root)
        self.warning = workspace.check_legacy(root)
        # 固定使用独立子目录，旧版标记消失后仍能找回已有监控关系。
        self.monitor = DesktopMonitor(root / 'desktop_observer')
        self._singleton = None
        super().__init__((HOST, port), _Handler)
        try:
            self._singleton = _acquire_singleton(root)
            self.monitor.start()
            from link.desktop_consultation import DesktopConsultation
            self.consultation = DesktopConsultation(self.monitor, self.server_port)
            link = device_link.DeviceLink(self.monitor)
            runtime = CollaborationRuntime(self.monitor, link)
            link.probe = runtime.probe
            self.collaboration = Collaboration(self.monitor, link, runtime)
            self.collaboration.start(self.server_port)
        except BaseException:
            self.server_close()
            raise

    @property
    def url(self):
        return f'http://{HOST}:{self.server_port}/#token={self.token}'

    @property
    def workspace_url(self):
        return self.url.replace('/#', '/workspace#')

    def server_close(self):
        try:
            if hasattr(self, 'collaboration'):
                self.collaboration.close()
            super().server_close()
            if hasattr(self, 'consultation'):
                self.consultation.close()
            self.monitor.close()
        finally:
            if self._singleton is not None:
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._singleton))
                self._singleton = None

    def handle_error(self, request, client_address):
        # 异常内容可能包含原生记录，禁止写入日志。
        pass


def make_server(data_root, token=None, port=0):
    return UiServer(data_root, secrets.token_urlsafe(32) if token is None else token, port)


def port_problem(port):
    if type(port) is not int or not 0 <= port <= 65535 or port == 80:
        return 'Invalid port. Choose 0 to 65535 except 80.'


def run(data_root, port=0):
    problem = port_problem(port)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    try:
        server = make_server(data_root, port=port)
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        print(f'Cannot start desktop monitor: {exc}', file=sys.stderr)
        return 1
    with server:
        if server.warning:
            print('Legacy activity uncertain. Using an isolated read-only monitor.', file=sys.stderr)
        try:
            if not webbrowser.open(server.url):
                print(f'Open {server.url}')
        except (OSError, webbrowser.Error):
            print(f'Open {server.url}')
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
