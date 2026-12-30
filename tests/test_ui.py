"""本机服务访问控制、正文边界与清理。"""
import http.client
import json
import re
import threading
from unittest.mock import patch

from link import ui
from tests.test_transcript import DesktopFiles, lines


class ServerTest(DesktopFiles):
    def setUp(self):
        super().setUp()
        self.server = self.enterContext(ui.make_server(self.home))
        self.host, self.port = self.server.server_address
        threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def request(self, name, body=b'{}', status=200, method='POST', **headers):
        path = name if name.startswith('/') else '/api/desktop/' + name
        conn = http.client.HTTPConnection(self.host, self.port, timeout=3)
        try:
            conn.putrequest(method, path, skip_host=True)
            fields = {'Host': f'{self.host}:{self.port}', 'Authorization': 'Bearer ' + self.server.token,
                      'Content-Type': 'application/json', 'Content-Length': str(len(body)), **headers}
            for field, values in fields.items():
                for value in values if isinstance(values, list) else [values]:
                    conn.putheader(field, value)
            conn.endheaders(body)
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.status, status, path)
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            self.assertEqual(response.getheader('X-Content-Type-Options'), 'nosniff')
            self.assertIsNone(response.getheader('Access-Control-Allow-Origin'))
            if path == '/' and method == 'GET' and status == 200:
                policy = response.getheader('Content-Security-Policy')
                self.assertIn("frame-ancestors 'none'", policy)
                for rule in ("default-src 'none'", "script-src 'self'", "style-src 'self'", "connect-src 'self'"):
                    self.assertIn(rule, policy.split('; '))
                self.assertNotIn('unsafe-inline', policy)
            return data
        finally:
            conn.close()

    def test_plan_quota_auth(self):
        rows = [{'name': 'GLM', 'detail': '暂无法查询'}]
        with patch('link.plan_quota._query') as query:
            self.request('plan_quota', status=403, Authorization='')
            query.assert_not_called()
        with patch('link.workspace.get_plan_quotas', return_value=rows):
            self.assertEqual(json.loads(self.request('plan_quota')), {'items': rows})

    def test_access(self):
        self.assertEqual(self.host, '127.0.0.1')
        self.assertTrue(re.fullmatch(r'[A-Za-z0-9_-]{43}', self.server.token))
        with ui.make_server(self.home / 'other') as other:
            self.assertNotEqual(other.token, self.server.token)
        with self.assertRaises(ValueError):
            ui.UiServer(self.home, '')
        for port in (True, 80, -1, 65536):
            self.assertTrue(ui.port_problem(port))
        for field, value in [('Host', []), ('Host', 'evil.example'), ('Origin', 'null'),
                             ('Host', [f'{self.host}:{self.port}'] * 2),
                             ('Authorization', []), ('Authorization', 'Bearer wrong'),
                             ('Authorization', ['Bearer ' + self.server.token] * 2)]:
            self.request('snapshot', status=403, **{field: value})
        self.request('snapshot', Host=f'localhost:{self.port}')
        self.request('snapshot', status=405, method='OPTIONS')
        self.request('snapshot', status=405, method='PUT')
        self.request('snapshot', status=415, **{'Content-Type': 'text/plain'})
        for length in ([], ['2', '2'], '2_0'):
            self.request('snapshot', status=400, **{'Content-Length': length})
        self.request('snapshot', b'a' * 10000, 413)
        for body in (b'[]', b'{', b'\xff', b'[' * 2000):
            self.request('snapshot', body, 400)

    def test_token_and_browser_boundaries(self):
        token = self.server.token
        for host in ('evil.example', f'evil.example:{self.port}', '127.0.0.1', []):
            self.request('/', method='GET', Host=host, status=403)
        for value in ('', token, 'bearer ' + token, 'Bearer  ' + token, 'Bearer ' + token + ' '):
            self.request('snapshot', Authorization=value, status=403)
        self.request('snapshot')
        for path in self.home.rglob('*'):
            self.assertNotIn(token, path.name)
            if path.is_file():
                self.assertNotIn(token.encode(), path.read_bytes())

    def test_routes(self):
        self.assertNotIn(self.server.token.encode(), self.request('/', method='GET'))
        for script in ['markdown-it.min.js', 'highlight.min.js']:
            self.assertTrue(self.request('/static/vendor/' + script, method='GET'))
        self.request('/static/vendor/README.md', method='GET', status=404)
        for path in ['/static/app.js', '/static/../ui.py', '//workspace', '/api/state', '/api/router/start',
                     '/api/terminal/input', '/api/workspace', '/api/desktop/open', '/api/harness/create']:
            for method in ('GET', 'POST'):
                self.request(path, method=method, status=404)

    def test_binding(self):
        self.codex()
        self.file.write_bytes(lines(self.header))
        self.request('add', b'{"key":"madeup"}', 404)
        self.request('add', b'{"key":"madeup","path":"."}', 400)
        row, = json.loads(self.request('discover'))
        data = json.dumps(dict(key=row['key'])).encode()
        rename = json.dumps(dict(key=row['key'], name='本地')).encode()
        self.request('rename', rename, 403, Authorization=[])
        self.request('rename', rename, 403, Host='evil.example')
        self.request('rename', rename, 404)
        self.request('add', data)
        self.request('rename', data, 400)
        renamed = json.loads(self.request('rename', rename))
        self.assertEqual(renamed['display_name'], '本地')
        self.assertNotIn('turns', renamed)
        self.request('add', data)
        bound, = json.loads(self.request('snapshot'))
        self.assertNotIn('turns', bound)
        self.assertNotIn('home', bound)
        self.assertIn('turns', json.loads(self.request('detail', data)))
        self.request('remove', data)
        self.request('rename', rename, 404)
        self.request('detail', data, 404)
        self.assertEqual(json.loads(self.request('snapshot')), [])
