"""隔离工作台与回环 Center，检查跨电脑配对、接收权限和当前待办。"""
import threading
import time
from unittest.mock import patch

from link import device_pairs
from link.ported import write_json
from tests import test_device_link
from tests.test_collaboration_api import CollaborationFixture
from tests.test_device_pairs import message, pair
from tests.test_transcript import lines, zstd
from tests.uichrome import UiChromeCase, cdp


class DevicePairsPageTest(CollaborationFixture, UiChromeCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('link.workspace.get_plan_quotas', return_value=[]))
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header)))
        write_json(self.home / 'storages' / 'workspace.json', dict(archivedSessionIds=[]))
        self.connected = []
        self.remote_policy = 'allow'
        self.start()
        self.server.monitor.rename(self.key, '相机驱动')
        self.service = self.server.collaboration
        self.service.runtime.state = lambda row: 'idle'
        self.page = cdp.CDPPage(cdp.find_page(self.port, '', timeout=10), timeout=10)
        self.addCleanup(self.page.close)
        self.page.send('Page.navigate', {'url': self.server.url})
        self.wait(f"location.origin === '{self.server.url.split('/#')[0]}' && rows.length === 1")
        self.assertTrue(self.js("!!by_id('device_open')"), '缺少跨电脑配对入口')
        self.click('#device_open')
        self.wait("!by_id('device_login').hidden")

    def reply(self, path, data):
        if path == 'pairs/add':
            self.connected = [self.edges[target['agent_id']] for target in data['targets']]
            return 200, dict(v=3, ok=True, pairs=self.connected)
        if path == 'pairs/remove':
            self.connected = [edge for edge in self.connected if edge['pair_id'] != data['pair_id']]
        status, result = test_device_link.DeviceLinkTest.reply(self, path, data)
        if path == 'poll' and data['cards']:
            local, = data['cards']
            self.edges = {'agent-' + uid: pair(local, uid) for uid in ('p1', 'p2')}
            result['devices'][0]['name'] = '办公室电脑'
            result['devices'][1]['name'] = '家中笔记本'
            peer = dict(local, device_id='peer', name='数据解析', project_label='decoder', policy='confirm')
            result['cards'].extend([
                dict(peer, agent_id='agent-p1', short_id='2C', card_revision='c-' + self.remote_policy,
                     policy=self.remote_policy),
                dict(peer, agent_id='agent-p2', short_id='2D', card_revision='d-confirm'),
                dict(peer, agent_id='other', short_id='2E', runtime='codex', card_revision='other',
                     capabilities=dict(identify=True, read=False, execute=False)),
            ])
            result.update(pairs=self.connected, events=self.events)
        return status, result

    def sign_in(self):
        self.js(f"""by_id('device_url').value = '{self.url}';
                    by_id('device_name').value = '办公室电脑';
                    by_id('device_user').value = 'alice';
                    by_id('device_password').value = 'test-only'""")
        self.click('#device_connect')

    def choose(self):
        self.sign_in()
        self.wait("!by_id('device_new').disabled && by_id('device_login').hidden")
        self.click('#device_new')
        self.click('#device_sources input')
        self.click('#device_targets [value="agent-p1"]')
        self.click('#device_targets [value="agent-p2"]')

    def connect(self):
        self.choose()
        self.click('#device_save')
        self.wait("document.querySelectorAll('.device_link').length === 2")

    def test_cross_device_workspace(self):
        self.assertIn('项目', self.js("by_id('device_login').innerText"))
        self.choose()
        self.assertTrue(self.js("document.querySelector('#device_targets [value=other]').disabled"))
        self.assertEqual(self.js("by_id('device_password').value"), '')
        preview = self.js("by_id('device_preview').innerText")
        for label in ['2C', '2D', '始终允许', '每次单独确认', '新来源']:
            self.assertIn(label, preview)
        self.click('#device_save')
        self.wait("document.querySelectorAll('.device_link').length === 2")
        selected_pairs = len(self.manage('state')['pairs'])
        assert selected_pairs == 2
        self.assertEqual([c['card_revision'] for p, d, _ in self.calls if p == 'pairs/add'
                          for c in d['targets']], ['c-allow', 'd-confirm'])
        displayed_policy_2d = self.js("document.querySelector('[data-pair=p2] [data-peer]').dataset.policy")
        assert displayed_policy_2d == "confirm"
        self.assertIn('执行不可用', self.js("by_id('device_connections').innerText"))
        self.click('#device_new')
        self.click('#device_sources input')
        self.assertFalse(self.js("!!document.querySelector('#device_targets input:enabled')"))
        self.click('#device_cancel')
        self.click('[data-pair=p1] .device_detail')
        work_button_count = self.js("[...document.querySelectorAll('button')].filter("
                                    "b => /请求工作|发起工作|提交任务/.test(b.textContent)).length")
        assert work_button_count == 0

        step = dict(tool='write_file', target='demo.txt', args={'content': '<b>60</b>'}, effect='write')
        self.service.runtime.inspect_message = lambda row, event: dict(kind='proposal', operation=step, body='30 Hz')
        self.service.runtime.verify_work = lambda row, event: [step, dict(step, target='more.txt')]
        body = '<img src=x>查采集频率，低于 60 Hz 就调高。' + 'x' * 1700
        self.events = [dict(message(self.edges['agent-p1']), body=body, expires_at=time.time() + 120)]
        self.wait("!by_id('device_pending').hidden")
        self.events = []
        pending, = self.manage('state')['pending']
        self.click('#device_pending')
        text = self.js("by_id('device_inbox').innerText")
        for label in ['办公室电脑', '家中笔记本', '相机驱动', '数据解析', 'decoder', 'test 项目', '截止',
                      body, 'demo.txt', 'more.txt', '写入内容', '<b>60</b>', '同意本次工作']:
            self.assertIn(label, text)
        self.assertFalse(self.js("!!document.querySelector('#device_inbox img, #device_log img')"))
        self.click('#device_later')
        self.assertEqual(self.manage('state')['pending'], [pending])
        self.click('#device_pending')
        with patch.object(self.service, 'decide', wraps=self.service.decide) as decide:
            # 截止时间已过，即使下一帧还没移除旧按钮也不能提交同意。
            self.js("""
                const now = Date.now;
                Date.now = () => now() + 600000;
                document.querySelector('.device_approve').click();
                Date.now = now;
            """)
            # 连点以及回包后、最新待办到达前的点击，都只可提交第一次决定。
            self.js("""
                const reject = document.querySelector('.device_reject');
                const saved_api = api;
                let resume, decided = false, sent = 0;
                api = async (action, ...args) => {
                  if (action === 'device_decide') sent++;
                  const data = await saved_api(action, ...args);
                  if (action === 'device_decide') decided = true;
                  if (decided && !resume && action === 'device_state') {
                    await new Promise(resolve => resume = resolve);
                  }
                  return data;
                };
                reject.click(); reject.click();
            """)
            self.wait('!!resume')
            self.js('reject.click(); resume()')
            self.wait("by_id('device_pending').hidden && by_id('device_log').innerText.includes('已拒绝')")
            decisions_sent = self.js('sent')
            assert decisions_sent == 1
            decide.assert_called_once_with(message_id='m', decision_id=pending['decision_id'], allow=False)
        self.assertFalse(self.js("!!document.querySelector('.device_approve')"))

    def test_double_click_cannot_approve_next_request(self):
        self.check_double_click(1366, 850, initial_count=3)

    def test_double_click_cannot_approve_new_arrival(self):
        self.check_double_click(2560, 1440, initial_count=1)

    def check_double_click(self, width, height, initial_count):
        self.page.send('Emulation.setDeviceMetricsOverride', dict(width=width, height=height, deviceScaleFactor=1, mobile=False))
        self.addCleanup(self.page.send, 'Emulation.clearDeviceMetricsOverride', {})
        self.connect()
        # 三个等高待办，后两条可在首次决定成功后才到达。只记录决定，不交给任何执行端。
        self.js(f"const initial_count = {initial_count}")
        self.js("""
            const real_api = api, decisions = [];
            let remaining = [1, 2, 3];
            const expires_at = Date.now() / 1000 + 120;
            api = async (action, data) => {
              if (action === 'device_decide') {
                decisions.push(data);
                await new Promise(done => setTimeout(done, 10));
                remaining = remaining.filter(i => data.decision_id !== 'dec' + i);
                return {};
              }
              const result = await real_api(action, data);
              if (action !== 'device_state') return result;
              await new Promise(done => setTimeout(done, 10));
              const edge = result.pairs[0];
              const visible = decisions.length ? remaining : remaining.slice(0, initial_count);
              result.pending = visible.map(i => ({
                key: edge.key, message_id: 'm' + i, decision_id: 'dec' + i, pair_id: edge.pair_id,
                source: {device_id: edge.peer_device_id, agent_id: edge.peer_agent_id},
                target: {device_id: result.connection.device_id, agent_id: edge.agent_id},
                body: '更新配置 ' + i, expires_at,
                operations: [{tool:'write_file', target:'demo.txt', args:{content:String(i)}, effect:'write'}]
              }));
              return result;
            };
        """)
        self.wait("by_id('device_pending').innerText.endsWith(String(initial_count))")
        self.click('#device_pending')
        point = self.js("""(() => {
            by_id('device_inbox').scrollTop = 0;
            const rect = document.querySelector('.device_approve').getBoundingClientRect();
            return {x: rect.x + rect.width / 2, y: rect.y + rect.height / 2};
        })()""")
        for count in [1, 2]:
            if count == 2:
                time.sleep(.08)
            for event in ['mousePressed', 'mouseReleased']:
                self.page.send('Input.dispatchMouseEvent', dict(type=event, button='left', clickCount=count, **point))
        self.wait("decisions.length > 0 && !by_id('device_inbox').inert")
        self.assertEqual(self.js("decisions"), [dict(message_id='m1', decision_id='dec1', allow=True)])
        self.assertTrue(self.js("document.elementFromPoint(%s, %s).disabled" % (point['x'], point['y'])))
        self.assertTrue(self.js("by_id('device_pending').innerText.endsWith('2')"))
        self.assertEqual(self.js("document.querySelectorAll('.device_approve:enabled').length"), initial_count - 1)
        if initial_count == 1:
            self.assertNotIn('更新配置 2', self.js("by_id('device_inbox').innerText"))
            self.assertIn('重新打开', self.js("by_id('device_inbox').innerText"))
        self.click('#device_later')
        self.click('#device_pending')
        self.assertEqual(self.js("document.querySelectorAll('.device_approve:enabled').length"), 2)
        self.assertNotIn('更新配置 1', self.js("by_id('device_inbox').innerText"))

    def test_logout_still_warns_about_cross_account_removal(self):
        self.connect()
        scope = self.service.link.scope
        self.click('#device_manage')
        self.click('#device_logout')
        self.click('#device_accept')
        self.wait("!by_id('device_login').hidden")
        self.assertFalse(self.manage('state')['pairs'])
        self.click('#sessions .session')
        self.click('#info')
        self.click('#remove')
        self.wait("by_id('removal').open")
        warning = self.js("by_id('removal').innerText")
        for label in ['所有', '账号', '跨电脑', '两端', '转发记录']:
            self.assertIn(label, warning)
        self.assertNotIn('alice', warning)
        self.click('#forget')
        self.wait('rows.length === 0')
        with self.server.monitor.lock:
            self.assertEqual(len(device_pairs.pending(self.server.monitor.db, scope)), 2)

    def test_stale_card_requires_reselection(self):
        self.choose()
        self.remote_policy = 'deny'
        self.wait("by_id('device_save').disabled && by_id('device_editor').innerText.includes('刷新')")
        self.click('#device_save')
        self.assertNotIn('pairs/add', [path for path, _, _ in self.calls])
        self.click('#device_cancel')
        self.click('#device_new')
        self.click('#device_sources input')
        self.click('#device_targets [value="agent-p1"]')
        self.assertIn('不接受工作', self.js("by_id('device_preview').innerText"))
        self.replies['pairs/add'] = 409, dict(v=3, ok=False, error='stale_card')
        self.click('#device_save')
        self.wait("by_id('device_save').disabled && by_id('device_editor').innerText.includes('刷新')")
        self.assertFalse(self.manage('state')['pairs'])

    def test_local_policy_and_removal(self):
        self.connect()
        self.click('[data-pair=p1] .device_detail')
        self.click('#device_edit')
        self.click('#device_policy [value=allow]')
        self.assertIn('以后', self.js("by_id('device_policy').innerText"))
        self.assertIn('额度', self.js("by_id('device_policy').innerText"))
        self.click('#device_policy_save')
        self.wait("document.querySelectorAll('.device_link [data-local][data-policy=allow]').length === 2")
        self.assertEqual(self.js("document.querySelector('[data-pair=p2] [data-peer]').dataset.policy"), 'confirm')
        self.click('#sessions .session')
        self.wait("!by_id('feed').hidden && by_id('device_view').hidden")
        self.click('#info')
        self.click('#device_access')
        self.assertTrue(self.js("document.querySelector('#device_policy [value=allow]').checked"))
        self.click('#device_policy [value=deny]')
        self.click('#device_policy_save')
        self.wait("!by_id('device_policy').open")
        self.assertEqual(self.manage('state')['cards'][0]['policy'], 'deny')
        self.click('#remove')
        self.wait("by_id('removal').innerText.includes('两端')")
        self.click('#keep')
        self.click('#close')
        self.click('#device_open')
        self.wait("!!document.querySelector('.device_cut')")
        self.click('[data-pair=p1] .device_cut')
        self.assertIn('两端', self.js("by_id('device_confirm').innerText"))
        self.click('#device_accept')
        self.wait("document.querySelectorAll('.device_link').length === 1")
        self.assertEqual([p['pair_id'] for p in self.manage('state')['pairs']], ['p2'])

    def test_narrow_history_isolated_by_pair_and_message(self):
        self.page.send('Emulation.setDeviceMetricsOverride', dict(width=390, height=820, deviceScaleFactor=1, mobile=True))
        self.addCleanup(self.page.send, 'Emulation.clearDeviceMetricsOverride', {})
        self.connect()
        monitor = self.server.monitor
        with monitor.lock, monitor.db as db:
            first = dict(message(self.edges['agent-p1']), body='<img src=x>' + 'a' * 4000)
            reply = dict(first, source=first['target'], target=first['source'])
            for event in [first, dict(message(self.edges['agent-p2']), body='另一条配对'),
                          dict(reply, kind='question', body='采集还是接收？', event_id='q', ref='m'),
                          message(self.edges['agent-p1'], 'other'),
                          dict(first, kind='supplement', body='采集', event_id='s', ref='q'),
                          dict(reply, kind='status', state='waiting_confirmation', body='', event_id='w'),
                          dict(reply, kind='status', state='running', body='', event_id='r')]:
                self.assertTrue(device_pairs.record(db, self.service.link.scope, event))
        self.click('[data-pair=p1] .device_detail')
        self.wait("document.querySelectorAll('.device_thread').length === 2")
        text = self.js("document.querySelector('.device_thread').innerText")
        for label in ['<img src=x>', '反问', '补充', '结果未知', '原应用']:
            self.assertIn(label, text)
        self.assertNotIn('body-other', text)
        self.assertNotIn('另一条配对', self.js("by_id('device_log').innerText"))
        self.assertTrue(self.js("by_id('device_pending').hidden && !document.querySelector('#device_log img')"))
        self.assertTrue(self.js("by_id('device_view').scrollWidth <= by_id('device_view').clientWidth"))
        self.click('#device_new')
        self.click('#device_sources input')
        self.assertTrue(self.js("by_id('device_editor').scrollWidth <= by_id('device_editor').clientWidth"))
        self.click('#device_cancel')
        self.click('#pair_open')
        self.wait("!by_id('pair_view').hidden && by_id('device_view').hidden && !!by_id('pair_new')")

    def test_login_failure_then_logout(self):
        self.replies['info'] = 404, {}
        self.sign_in()
        self.wait("by_id('device_login').innerText.includes('升级')")
        self.assertEqual(self.js("by_id('device_password').value"), '')
        self.replies.clear()
        self.sign_in()
        self.wait("by_id('device_login').hidden && !by_id('device_new').disabled")
        self.click('#device_manage')
        self.click('#device_logout')
        self.assertIn('保留', self.js("by_id('device_confirm').innerText"))
        self.click('#device_accept')
        self.wait("!by_id('device_login').hidden")
        self.assertFalse(self.manage('state')['connection']['device_id'])

    def test_offline_unpair(self):
        self.connect()
        self.replies['poll'] = 500, dict(v=3, ok=False, error='internal_error')
        self.replies['pairs/remove'] = self.replies['poll']
        self.wait("by_id('device_new').disabled && by_id('device_view').innerText.includes('离线')")
        self.assertEqual(self.js("document.querySelectorAll('.device_link').length"), 2)
        self.click('[data-pair=p2] .device_cut')
        self.click('#device_accept')
        self.wait("document.querySelectorAll('.device_link').length === 1 && by_id('device_view').innerText.includes('待同步')")
        self.assertEqual(self.manage('state')['connection']['revocations'], [dict(pair_id='p2', revision='rev-p2')])

    def test_remove_local_device_clears_view(self):
        self.connect()
        self.click('#device_manage')
        self.click('#device_list .danger')
        self.assertIn('办公室电脑', self.js("by_id('device_confirm').innerText"))
        self.click('#device_accept')
        self.wait("!by_id('device_login').hidden && by_id('device_login').innerText.includes('已移除')")
        self.assertFalse(self.js("!!document.querySelector('.device_link') || by_id('device_account').open"))
        self.assertFalse(self.manage('state')['connection']['device_id'])

    def test_stale_policy_cannot_override_another_window(self):
        self.connect()
        self.click('[data-pair=p1] .device_detail')
        self.click('#device_edit')
        self.click('#device_policy [value=allow]')
        card = self.manage('state')['cards'][0]
        self.manage('policy', key=self.key, expected=card['card_revision'], policy='deny')
        self.wait("by_id('device_policy_save').disabled && by_id('device_policy').innerText.includes('刷新')")
        self.click('#device_policy [value=allow]')
        self.click('#device_policy_save')
        self.assertEqual(self.manage('state')['cards'][0]['policy'], 'deny')
        self.click('#device_policy [data-dismiss]')
        self.click('#device_edit')
        self.assertTrue(self.js("document.querySelector('#device_policy [value=deny]').checked"))

    def test_failed_state_forbids_stale_changes(self):
        self.choose()
        with patch.object(self.service, '_state', side_effect=ValueError('invalid_request')):
            self.wait("by_id('device_notice').innerText.includes('读取')", timeout=4)
            self.assertFalse(self.js("by_id('device_editor').open"))
            self.assertTrue(self.js("by_id('device_dashboard').hidden"))
        self.wait("!by_id('device_dashboard').hidden")
        self.assertFalse(self.manage('state')['pairs'])

    def test_late_state_cannot_replace_newer_view(self):
        self.connect()
        # 暂扣一份旧快照，换到本机配对再回来后，晚到的响应不能恢复旧档位。
        self.js("""
            const old_api = api;
            let release, delivered = false;
            api = async (action, ...args) => {
              if (action !== 'device_state') return old_api(action, ...args);
              api = old_api;
              const data = await old_api(action, ...args);
              await new Promise(resolve => release = resolve);
              delivered = true;
              return data;
            };
        """)
        self.wait("!!release")
        self.click('#pair_open')
        self.remote_policy = 'deny'
        self.wait("!!by_id('pair_new')")
        self.click('#device_open')
        self.wait("document.querySelector('[data-pair=p1] [data-peer]')?.dataset.policy === 'deny'")
        self.js("release()")
        self.wait("delivered")
        self.assertEqual(self.js("document.querySelector('[data-pair=p1] [data-peer]').dataset.policy"), 'deny')

    def test_slow_state_still_updates(self):
        self.connect()
        # 每次回包都慢于工作台轮询间隔时，也必须能看见在另一台电脑上的改动。
        self.js("""
            const api_before_delay = api;
            api = async (action, ...args) => {
              const reply = await api_before_delay(action, ...args);
              if (action === 'device_state') await new Promise(done => setTimeout(done, 1250));
              return reply;
            };
        """)
        self.remote_policy = 'deny'
        self.wait("document.querySelector('[data-pair=p1] [data-peer]')?.dataset.policy === 'deny'", timeout=5)
