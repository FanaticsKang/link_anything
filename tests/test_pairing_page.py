"""用隔离工作台验证用户自行授权、共享连接与按组查看问答。"""
from contextlib import closing
import sqlite3
import threading

from link import local_pairs, ui
from tests.test_local_pairs import PairFiles
from tests.uichrome import UiChromeCase, cdp


class PairPageTest(PairFiles, UiChromeCase):
    def setUp(self):
        super().setUp()
        self.monitor.rename(self.a, '远程连接')
        self.monitor.rename(self.b, '部署检查')
        self.monitor.rename(self.x, '运行 hello.py 脚本')
        self.monitor.rename(self.y, '查看服务日志')
        self.monitor.close()
        self.server = ui.make_server(self.home)
        self.monitor = self.server.monitor
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.page = cdp.CDPPage(cdp.find_page(self.port, '', timeout=10), timeout=10)
        self.addCleanup(self.page.close)
        self.page.send('Page.navigate', {'url': self.server.url})
        self.wait(f"location.origin === '{self.server.url.split('/#')[0]}' && rows.length === 4 "
                  "&& rows.every(r => r.status === 'ready')")
        self.assertTrue(self.js("!!by_id('pair_open')"), '缺少本机配对入口')

    def test_group_lifecycle(self):
        self.click('#pair_open')
        self.wait("!!by_id('pair_new')")
        self.click('#pair_new')
        self.click(f'#pair_editor [value="{self.a}"]')
        self.click(f'#pair_editor [value="{self.x}"]')
        self.click(f'#pair_editor [value="{self.y}"]')
        self.click('#pair_save')
        self.wait("!by_id('pair_editor').open && document.querySelectorAll('.pair_group').length === 1")
        self.assertEqual(len(self.view()['pairs']), 2)
        self.click('#pair_new')
        self.click(f'#pair_editor [value="{self.b}"]')
        self.click(f'#pair_editor [value="{self.x}"]')
        self.click('#pair_save')
        self.wait("document.querySelectorAll('.pair_group').length === 2")
        self.assertEqual(self.js("document.querySelectorAll('.pair_shared').length"), 2)
        self.wait(f"""document.querySelector('#sessions [data-key="{self.x}"] .pair_badge')?.textContent === '2'
                   && by_id('pair_count').textContent === '3'""", timeout=3)
        self.click(f'.pair_group[data-key="{self.a}"] .pair_source')
        self.wait("!!by_id('pair_log')")
        self.assertIn('暂无', self.js("by_id('pair_log').textContent"))
        with closing(sqlite3.connect(self.monitor.path)) as db:
            for edge in self.view()['pairs']:
                body = '私有反问' if edge['codex'] == self.b else '版本' if edge['dsh'] == self.x else '<img src=x>日志'
                local_pairs.record(db, edge['id'], 'answered', [('ask', body), ('answer', '收到')])
        self.wait("by_id('pair_log').textContent.includes('日志')")
        self.assertFalse(self.js("by_id('pair_log').innerHTML.includes('私有反问') || !!by_id('pair_log').querySelector('img')"))
        self.click(f'.pair_target[data-key="{self.x}"]')
        self.wait("!by_id('pair_log').textContent.includes('日志')")
        self.assertIn('版本', self.js("by_id('pair_log').textContent"))
        self.click('#pair_all')
        self.assertIn('日志', self.js("by_id('pair_log').textContent"))
        self.click('#pair_back')
        self.wait("!!document.querySelector('.pair_group')")
        self.click(f'.pair_group[data-key="{self.b}"] .pair_target[data-key="{self.x}"]')
        self.wait("by_id('pair_log').textContent.includes('私有反问')")
        self.assertNotIn('版本', self.js("by_id('pair_log').textContent"))
        self.click('.pair_cut')
        self.click('#pair_cancel')
        self.assertEqual(len(self.view()['pairs']), 3)
        self.click('.pair_cut')
        self.click('#pair_disconnect')
        self.wait("!by_id('pair_removal').open && !by_id('pair_log') && document.querySelectorAll('.pair_group').length === 1")
        self.assertEqual(len(self.view()['pairs']), 2)
        self.assertFalse(self.js("!!document.querySelector('.pair_shared')"))
        self.click('#sessions .session')
        self.wait("!by_id('feed').hidden && by_id('pair_view').hidden")

    def test_reconnect_invalidates_selected_filter(self):
        self.add(self.a, self.x, self.y)
        self.click('#pair_open')
        self.wait("!!document.querySelector('.pair_target')")
        self.click(f'.pair_target[data-key="{self.x}"]')
        self.wait("!!by_id('pair_log')")
        old = next(e for e in self.view()['pairs'] if e['dsh'] == self.x)
        self.drop(old['id'])
        self.add(self.a, self.x)
        with closing(sqlite3.connect(self.monitor.path)) as db:
            for edge in self.view()['pairs']:
                local_pairs.record(db, edge['id'], 'answered', [('answer', 'other')])
        self.wait("by_id('pair_log').textContent.includes('已断开')", timeout=3)
        self.assertNotIn('other', self.js("by_id('pair_log').textContent"))
        self.click('#pair_all')
        self.assertIn('other', self.js("by_id('pair_log').textContent"))

    def test_narrow(self):
        self.page.send('Emulation.setDeviceMetricsOverride', dict(width=390, height=820, deviceScaleFactor=1, mobile=True))
        self.addCleanup(self.page.send, 'Emulation.clearDeviceMetricsOverride', {})
        self.add(self.a, self.x, self.y)
        self.click('#pair_open')
        self.wait("!!document.querySelector('.pair_source')")
        self.assertTrue(self.js("by_id('sidebar').hidden && !document.querySelector('main').inert"))
        self.click('.pair_source')
        self.wait("!!by_id('pair_log')")
        self.assertTrue(self.js("by_id('pair_view').scrollWidth <= by_id('pair_view').clientWidth"))
        self.click('#pair_back')
        self.click('#pair_new')
        self.assertTrue(self.js("by_id('pair_editor').open"))
