"""工作台只在明确授权后启用问答，凭据和待确认问题不保存在浏览器里。"""
from tests.test_transcript import DesktopFiles, SID, lines
from tests.uichrome import UiChromeCase, cdp


class ConsultPageTest(DesktopFiles, UiChromeCase):
    def setUp(self):
        super().setUp()
        self.codex()
        self.file.write_bytes(lines(self.header))
        self.start_ui()
        monitor = self.server.monitor
        self.key = monitor.discover()[0]['key']
        monitor.add(self.key)
        self.page = cdp.CDPPage(cdp.find_page(self.port, '', timeout=10), timeout=10)
        self.addCleanup(self.page.close)
        self.page.send('Page.navigate', {'url': self.server.url})
        self.wait(f"location.origin === '{self.server.url.split('/#')[0]}' && !!document.querySelector('#sessions button')")
        self.assertTrue(self.js("!!by_id('qa_center')"), '工作台缺少在线问答入口')

    def mock_center(self):
        # 保留真实的监控数据与页面服务，仅替代依赖远端账号的接口。
        self.js("""window.qa_calls = [];
            window.remote = {url:'https://center.example', connected:true, user_id:'bob', connection:'initial',
                error:'', supported:['codex'], bindings:[], pending:[]};
            window.original_api = api;
            api = async (action, body) => {
              if (!action.startsWith('qa_')) return original_api(action, body);
              if (action === 'qa_state') return structuredClone(remote);
              qa_calls.push([action, body]);
              if (action === 'qa_configure') remote.connection = 'updated';
              if (action === 'qa_bind' && window.unsafe) return {error:'unsafe_runtime'};
              if (action === 'qa_bind') remote.bindings = [{...body, revision:'first'}];
              if (action === 'qa_remove') {
                remote.bindings = [];
                remote.pending = [];
                return {archived:false};
              }
              if (action === 'qa_decide' && body.decision !== 'later')
                remote.pending = remote.pending.filter(item => item.id !== body.id);
              return {};
            }; true""")
        self.wait("by_id('qa_center').innerText.includes('已连接')")

    def test_credentials(self):
        self.wait("by_id('qa_center').innerText.includes('未连接')")
        self.mock_center()
        self.click('#qa_center')
        self.assertIn('bob', self.js("by_id('qa_config').innerText"))
        self.assertFalse(self.js("by_id('qa_reset').checkVisibility()"))
        self.assertEqual(self.js("by_id('qa_url').value"), 'https://center.example')
        self.assertEqual(self.js("by_id('qa_token').type"), 'password')
        self.js("by_id('qa_token').value = 'sensitive_test_token_123456789123456'")
        self.click('#qa_connect')
        self.wait("!by_id('qa_config').open")
        self.assertEqual(self.js("qa_calls"), [['qa_configure', {
            'url': 'https://center.example', 'token': 'sensitive_test_token_123456789123456',
            'connection': 'initial'}]])
        self.click('#qa_center')
        self.assertFalse(self.js("""by_id('qa_token').value ||
            (location.href + document.body.innerText + JSON.stringify([sessionStorage,localStorage]))
                .includes('sensitive_test_token')"""))
        self.click('#qa_disconnect')
        self.wait('qa_calls.length === 2')
        self.assertEqual(self.js("qa_calls[1]"), ['qa_configure', {'url': '', 'token': '', 'connection': 'updated'}])

    def test_stale_connection(self):
        self.mock_center()
        # 另一个窗口只换了凭据，账号和 Center 地址均不变。
        self.click('#qa_center')
        self.js("by_id('qa_token').value = 'old_credential'; remote.connection = 'second'")
        self.wait("!by_id('qa_config').open && !by_id('qa_token').value")
        self.click('#qa_disconnect')
        self.click('#qa_role')
        self.js("remote.connection = 'third'")
        self.wait("!by_id('qa_binding').open")
        self.click('#qa_bind')
        self.assertEqual(self.js('qa_calls'), [])

    def test_authorization(self):
        self.mock_center()
        self.click('#qa_role')
        self.click('#qa_serving')
        self.js("""by_id('qa_name').value = '示例服务';
            by_id('qa_description').value = '诊断导入问题';
            by_id('qa_caps').value = '数据，诊断,数据';
            by_id('qa_users').value = '  ,  '""")
        self.click('#qa_bind')
        self.assertEqual(self.js('qa_calls'), [])
        self.js("by_id('qa_users').value = 'alice, jane，alice'")
        self.click('#qa_bind')
        self.wait("by_id('qa_role').innerText.includes('答疑')")
        self.assertEqual(self.js('qa_calls'), [['qa_bind', {
            'key': self.key, 'role': 'serving', 'name': '示例服务', 'description': '诊断导入问题',
            'connection': 'initial', 'previous_revision': '',
            'capabilities': ['数据', '诊断'], 'users': ['alice', 'jane']}]])
        self.click('#qa_role')
        self.assertIn('alice', self.js("by_id('qa_users').value"))
        self.click('#qa_private')
        self.click('#qa_bind')
        self.wait("by_id('qa_role').innerText.includes('提问')")
        self.assertEqual(self.js('qa_calls[1]'), ['qa_bind', {
            'key': self.key, 'role': 'private', 'connection': 'initial', 'previous_revision': 'first'}])
        self.click('#qa_center')
        self.assertTrue(self.js("by_id('qa_reset').checkVisibility()"))
        self.click('#qa_disconnect')
        self.assertEqual(self.js('qa_calls.length'), 2)
        self.click('#qa_config [data-close]')
        self.click('#qa_role')
        self.js("remote.url = 'https://different.example'")
        self.wait("!by_id('qa_binding').open")
        self.click('#qa_bind')
        self.assertEqual(self.js('qa_calls.length'), 2)
        self.js("remote.supported = []; remote.bindings = []")
        self.wait("by_id('qa_role').hidden")
        self.assertEqual(self.js("by_id('remove').innerText"), '解除监控')

    def test_unsafe_runtime(self):
        self.mock_center()
        self.click('#qa_role')
        self.click('#qa_serving')
        self.js("""window.unsafe = true;
            by_id('qa_name').value = '资料库';
            by_id('qa_description').value = '诊断导入问题';
            by_id('qa_caps').value = '数据';
            by_id('qa_users').value = 'alice'""")
        self.click('#qa_bind')
        self.wait("by_id('qa_binding').open && !by_id('qa_binding').inert")
        self.assertIn('未开放', self.js("by_id('qa_binding').querySelector('[role=alert]').innerText"))
        self.assertIn('allowed_web_search_modes = ["disabled"]', self.js("by_id('qa_binding').innerText"))
        self.assertEqual(self.js("by_id('qa_users').value"), 'alice')
        self.assertEqual(self.js("by_id('remove').innerText"), '解除监控')

    def test_recovery(self):
        self.mock_center()
        self.js("""remote.bindings = [{key:current, role:'serving', name:'资料库', description:'查询',
                   users:['alice'], capabilities:['查询'], revision:'r1'}];
            remote.pending = ['q1','q2','expired'].map(id => ({
                id, key:current, from:'alice', body:'<img src=x> 提问 ' + id,
                status:'waiting_confirmation', reason:'closed',
                expires_at:Date.now()/1000 + (id === 'expired' ? -1 : 300)
            })); true""")
        self.wait("!by_id('qa_pending').hidden")
        self.click('#qa_pending')
        text = self.js("by_id('qa_inbox').innerText")
        for value in ('alice', SID, '<img src=x> 提问 q1', '资料库'):
            self.assertIn(value, text)
        self.assertNotIn('expired', text)
        self.assertFalse(self.js("""by_id('qa_inbox').querySelector('img') ||
            JSON.stringify([sessionStorage,localStorage]).includes('提问 q1')"""))
        self.click('#qa_inbox [data-decision=later]')
        self.wait("!by_id('qa_inbox').open")
        self.click('#qa_pending')
        # 原生 close 事件可能排在下一次打开之后才到达。
        self.js("by_id('qa_inbox').dispatchEvent(new Event('close'))")
        self.assertTrue(self.js("!!document.querySelector('#qa_inbox [data-decision=resume]')"))
        self.click('#qa_inbox [data-decision=resume]')
        self.wait("!by_id('qa_inbox').textContent.includes('提问 q1')")
        if not self.js("by_id('qa_inbox').open"):
            self.click('#qa_pending')
        self.click('#qa_inbox [data-decision=reject]')
        self.wait("by_id('qa_pending').hidden")
        self.assertEqual(self.js('qa_calls'), [
            ['qa_decide', {'id': 'q1', 'decision': 'later'}],
            ['qa_decide', {'id': 'q1', 'decision': 'resume'}],
            ['qa_decide', {'id': 'q2', 'decision': 'reject'}]])

    def test_remove(self):
        self.mock_center()
        self.js("""remote.bindings = [{key:current, role:'serving', name:'资料库', description:'查询',
                   capabilities:['查询'], users:['alice'], revision:'r1'}]; true""")
        self.wait("by_id('remove').innerText.includes('断开')")
        self.click('#info')
        self.click('#remove')
        self.assertTrue(self.js("by_id('qa_removal').open"))
        self.assertIn('子会话', self.js("by_id('qa_removal').innerText"))
        self.js("remote.bindings[0].revision = 'r2'")
        self.wait("!by_id('qa_removal').open")
        self.click('#qa_archive')
        self.assertEqual(self.js("qa_calls"), [])
        self.click('#info')
        self.click('#remove')
        self.click('#qa_archive')
        self.wait("document.body.innerText.includes('已断开，未归档')")
        self.assertEqual(self.js('qa_calls'), [
            ['qa_remove', {'key': self.key, 'archive': True, 'revision': 'r2'}]])
        self.js("""remote.bindings = [{key:current, role:'private', revision:'r3'}];
            remote.connected = false; remote.error = 'offline'""")
        self.wait("by_id('remove').innerText.includes('断开')")
        self.click('#info')
        self.click('#remove')
        self.click('#qa_unlink')
        self.wait("qa_calls.length === 2")
        self.assertEqual(self.js('qa_calls[1]'),
                         ['qa_remove', {'key': self.key, 'archive': False, 'revision': 'r3'}])
