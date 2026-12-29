"""浏览器仅展示用户选中的会话。"""
import time

from tests.test_transcript import DesktopFiles, lines, event, zstd, dsh_event
from tests.uichrome import UiChromeCase, cdp


class PageTest(DesktopFiles, UiChromeCase):
    def test_monitor(self):
        self.codex()
        path = self.file
        path.write_bytes(lines(self.header, event('user_message', message='<img src=x>' + '正文\\n' * 400)))
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header, dsh_event(
            'assistant/message', 1, message=dict(id='x', content='另一条记录')))))
        self.start_ui()
        self.page = cdp.CDPPage(cdp.find_page(self.port, '', timeout=10), timeout=10)
        self.addCleanup(self.page.close)
        self.page.send('Page.navigate', {'url': self.server.url})
        self.wait("document.querySelector('#import') && !location.hash")
        for name in ['DSH', 'ChatGPT']:
            self.click('#import')
            self.wait("document.querySelectorAll('#choices button').length === 2")
            self.js("document.querySelector('#filter').value = '%s'" % name)
            self.js("document.querySelector('#filter').dispatchEvent(new Event('input'))")
            self.wait("document.querySelectorAll('#choices button').length === 1")
            self.click('#choices button')
            self.click('#confirm')
            self.wait("!document.querySelector('dialog').open && !!document.querySelector('#feed article')")
        self.wait("feed.innerText.includes('<img') && feed.scrollTop > 0")
        self.assertFalse(self.js("!!feed.querySelector('img') || JSON.stringify(sessionStorage).includes('正文')"))
        self.js("feed.scrollTop = 50")
        with path.open('ab') as stream:
            stream.write(lines(event('agent_message', message='新消息')))
        self.wait("feed.innerText.includes('新消息')")
        self.assertEqual(self.js('feed.scrollTop'), 50)
        with path.open('ab') as stream:
            stream.write(lines(*(event('agent_message', message=str(i)) for i in range(198))))
        self.wait('feed.children.length === 200')
        self.js('feed.children[100].scrollIntoView(); feed.scrollTop += 16')
        top = self.js('feed.children[100].getBoundingClientRect().top')
        with path.open('ab') as stream:
            stream.write(lines(event('agent_message', message='窗口移动')))
        self.wait("feed.innerText.includes('窗口移动')")
        self.assertAlmostEqual(self.js('feed.children[99].getBoundingClientRect().top'), top, delta=1)
        # 暂存旧请求，切换完成后才交回上一条会话的正文。
        self.js("""window.original_api = api;
            api = async (action, body) => {
              if (action !== 'detail') return original_api(action, body);
              api = original_api;
              const old = await original_api(action, {key: body.key});
              return new Promise(resolve => window.release_old = () => resolve(old));
            }; true""")
        self.wait("!!window.release_old")
        self.click('#sessions button[aria-pressed=false]')
        self.wait("feed.innerText.includes('另一条记录') && !feed.innerText.includes('窗口移动')")
        self.js("window.release_old()")
        self.assertNotIn('窗口移动', self.js('feed.innerText'))
        self.click('#remove')
        self.click('#forget')
        self.wait("document.querySelectorAll('#sessions button').length === 1 && !feed.innerText.includes('另一条记录')")
        self.page.send('Page.navigate', {'url': 'about:blank'})
        self.wait("location.href === 'about:blank'")
        with path.open('ab') as stream:
            stream.write(lines(event('user_message', message='后台')))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and self.server.monitor.snapshot()[0]['inputs'] != 2:
            time.sleep(.02)
        self.assertEqual(self.server.monitor.snapshot()[0]['inputs'], 2)
