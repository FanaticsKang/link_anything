"""wbcdp.py 测试：find_page 命中/不命中/连不上/绕开系统代理；CDPPage 的
evaluate 往返、exceptionDetails、无 id 事件通知跳过后照样对上号、error
响应、等待超时＝整趟 send 失败且连接作废（再发立刻报错而非错读残流）。"""
import json
import os
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from link import wbcdp
from tests.wbhelpers import FakeWSServer

# 固定的 /json/list 内容：①同 url 特征的 iframe（必须被 type 过滤掉）、
# ②type 对但 url 不含特征、③命中项——钉「type==page 且子串匹配、取第一个」
PAGES = [
    {'type': 'iframe', 'url': 'https://x.example/app.asar/renderer/index.html',
     'webSocketDebuggerUrl': 'ws://127.0.0.1:1/devtools/page/iframe'},
    {'type': 'page', 'url': 'https://x.example/other.html',
     'webSocketDebuggerUrl': 'ws://127.0.0.1:2/devtools/page/other'},
    {'type': 'page', 'url': 'https://web.example/app.asar/renderer/index.html',
     'webSocketDebuggerUrl': 'ws://127.0.0.1:9/devtools/page/abc'},
]
HIT_WS_URL = 'ws://127.0.0.1:9/devtools/page/abc'
URL_PATTERN = 'app.asar/renderer'


class JsonListHandler(BaseHTTPRequestHandler):
    """回固定 PAGES 的假 /json/list：HTTP/1.0 下必须带 Content-Length 且一次写完。"""

    def do_GET(self):
        if self.path != '/json/list':          # 路径不对 404：钉住 find_page 必须请求 /json/list
            self.send_response(404)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        body = json.dumps(PAGES).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass                                   # 测试输出保持干净


def dead_port():
    """拿一个此刻没人监听的回环端口（bind 拿号后立刻关掉）。"""
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestFindPage(unittest.TestCase):

    def _start_json_list(self):
        """起假 /json/list HTTP 服务器；清理顺序 LIFO：shutdown → server_close → join。"""
        httpd = HTTPServer(('127.0.0.1', 0), JsonListHandler)
        httpd.port = httpd.server_address[1]   # HTTPServer 没有 .port，对齐 FakeWSServer 的叫法
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd

    def test_hit_returns_first_matching_page_ws_url(self):
        httpd = self._start_json_list()
        self.assertEqual(wbcdp.find_page(httpd.port, URL_PATTERN), HIT_WS_URL)

    def test_miss_raises_connect_error(self):
        httpd = self._start_json_list()
        with self.assertRaises(wbcdp.ConnectError):
            wbcdp.find_page(httpd.port, '没有这个页面')

    def test_unreachable_port_raises_connect_error(self):
        with self.assertRaises(wbcdp.ConnectError):
            wbcdp.find_page(dead_port(), URL_PATTERN, timeout=1.0)

    def test_local_discovery_ignores_system_proxy(self):
        # 常驻代理（Clash 之类）在用户机器上常见；回环调试端口必须直连。
        # 挂一个死代理再请求：走了代理就连不上、直连才命中。
        for key in ('HTTP_PROXY', 'http_proxy'):
            os.environ[key] = 'http://127.0.0.1:1'
            self.addCleanup(os.environ.pop, key, None)
        httpd = self._start_json_list()
        self.assertEqual(wbcdp.find_page(httpd.port, URL_PATTERN), HIT_WS_URL)


class TestCDPPage(unittest.TestCase):

    def _connect(self, handler=None, timeout=5.0):
        """起假 ws 服务器并让 CDPPage 完成握手；两边都挂到清理链上（先关 page 再收 server）。"""
        server = FakeWSServer(handler=handler)
        server.start()
        self.addCleanup(server.stop)
        page = wbcdp.CDPPage('ws://127.0.0.1:%d/devtools/page/abc' % server.port,
                             timeout=timeout)
        self.addCleanup(page.close)
        return server, page

    def test_connect_failure_raises_connect_error(self):
        with self.assertRaises(wbcdp.ConnectError):
            wbcdp.CDPPage('ws://127.0.0.1:%d/devtools/page/abc' % dead_port(), timeout=1.0)

    def test_evaluate_roundtrip(self):
        seen = []

        def handler(server):                   # 读一条命令、按同 id 回一个 result
            while True:
                frame = server.read_frame()
                if frame is None or frame[1] == 8:
                    break
                seen.append(json.loads(frame[2].decode('utf-8')))
                server.send_frame(1, json.dumps(
                    {'id': seen[-1]['id'], 'result': {'result': {'value': '好'}}}
                ).encode('utf-8'))

        server, page = self._connect(handler)
        self.assertEqual(page.evaluate('document.title'), '好')
        self.assertEqual(seen, [{'id': 1, 'method': 'Runtime.evaluate',
                                 'params': {'expression': 'document.title',
                                            'returnByValue': True}}])

    def test_exception_details_raise_cdp_error(self):
        def handler(server):
            frame = server.read_frame()
            if frame is None:
                return
            req = json.loads(frame[2].decode('utf-8'))
            server.send_frame(1, json.dumps({'id': req['id'], 'result': {
                'result': {'type': 'object'},
                'exceptionDetails': {'text': 'Uncaught',
                                     'exception': {'description': 'ReferenceError: x'}}}
            }).encode('utf-8'))

        server, page = self._connect(handler)
        with self.assertRaises(wbcdp.CDPError) as ctx:
            page.evaluate('boom()')
        self.assertIn('Uncaught', str(ctx.exception))
        self.assertNotIsInstance(ctx.exception, wbcdp.ConnectError)

    def test_event_notifications_are_skipped(self):
        def handler(server):                   # 先发一条无 id 的事件，再回本趟结果
            frame = server.read_frame()
            if frame is None:
                return
            req = json.loads(frame[2].decode('utf-8'))
            server.send_frame(1, json.dumps(
                {'method': 'Runtime.consoleAPICalled', 'params': {'x': 1}}).encode('utf-8'))
            server.send_frame(1, json.dumps(
                {'id': req['id'], 'result': {'ok': 1}}).encode('utf-8'))

        server, page = self._connect(handler)
        self.assertEqual(page.send('Runtime.enable'), {'ok': 1})

    def test_error_response_raises_cdp_error(self):
        def handler(server):
            frame = server.read_frame()
            if frame is None:
                return
            req = json.loads(frame[2].decode('utf-8'))
            server.send_frame(1, json.dumps(
                {'id': req['id'], 'error': {'code': -32000, 'message': 'x'}}
            ).encode('utf-8'))

        server, page = self._connect(handler)
        with self.assertRaises(wbcdp.CDPError) as ctx:
            page.send('Runtime.evaluate', {'expression': '1'})
        self.assertIn('x', str(ctx.exception))
        self.assertNotIsInstance(ctx.exception, wbcdp.ConnectError)

    def test_send_timeout_fails_whole_send_and_voids_connection(self):
        server = FakeWSServer()                # 无 handler：握完手什么都不回
        server.start()
        self.addCleanup(server.stop)
        page = wbcdp.CDPPage('ws://127.0.0.1:%d/devtools/page/abc' % server.port,
                             timeout=0.3)
        self.addCleanup(page.close)
        with self.assertRaises(wbcdp.CDPError) as ctx:
            page.send('Runtime.evaluate', {'expression': '1'})
        self.assertNotIsInstance(ctx.exception, wbcdp.ConnectError)
        with self.assertRaises(wbcdp.CDPError):        # 连接已作废：立刻失败，而非错读残流
            page.send('Runtime.evaluate', {'expression': '1'})


if __name__ == '__main__':
    unittest.main()
