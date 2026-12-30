"""浏览器仅展示用户选中的会话。"""
import time
from pathlib import Path

from tests.test_transcript import SID, DesktopFiles, lines, event, zstd, dsh_event
from tests.uichrome import UiChromeCase, cdp


class PageTest(DesktopFiles, UiChromeCase):
    def open_workspace(self, init=''):
        self.start_ui()
        self.page = cdp.CDPPage(cdp.find_page(self.port, '', timeout=10), timeout=10)
        self.addCleanup(self.page.close)
        self.viewport(1177)
        if init:
            self.page.send('Page.enable')
            self.page.send('Page.addScriptToEvaluateOnNewDocument', {'source': init})
        self.page.send('Page.navigate', {'url': self.server.url})
        self.wait("document.querySelector('#import') && !location.hash")

    def viewport(self, width):
        self.page.send('Emulation.setDeviceMetricsOverride', dict(
            width=width, height=780, deviceScaleFactor=1, mobile=False))

    def test_plan_quota_bar(self):
        self.codex()
        self.file.write_bytes(lines(self.header, event('task_started')))
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header)))
        self.open_workspace("""
            const original_fetch = window.fetch;
            window.fetch = (url, opts) => url.endsWith('/plan_quota')
                ? Promise.resolve(Response.json({items: [
                    {name: 'GLM A', detail: '80%'},
                    {name: 'GLM B', detail: '<i>' + 'x'.repeat(200)}
                ]})) : original_fetch(url, opts);
        """)
        self.wait("document.querySelector('#plan_quota')?.textContent.includes('GLM B')")
        self.viewport(630)
        self.wait("plan_quota.scrollWidth > plan_quota.clientWidth")
        self.assertTrue(self.js("plan_quota.textContent.startsWith('GLM A') && !plan_quota.querySelector('i')"))
        for row in self.server.monitor.discover():
            self.server.monitor.add(row['key'])
        self.wait("!feed.hidden")
        self.wait("sessions.querySelectorAll('button[aria-pressed]').length === 2")
        self.click("#sessions button[aria-pressed=false]")
        self.wait("!feed.hidden")
        self.js("feed.scrollTop = feed.scrollHeight")
        self.assertTrue(self.js("feed.getBoundingClientRect().bottom <= plan_quota.getBoundingClientRect().top"))
        self.assertEqual(self.js("plan_quota.getBoundingClientRect().bottom"), 780)

    def test_plan_quota_refresh(self):
        self.open_workspace("""
            let now = Date.now(), calls = 0, hidden_tab = false;
            Date.now = () => now;
            Object.defineProperty(document, 'hidden', {get: () => hidden_tab});
            const original_fetch = window.fetch;
            window.fetch = (url, opts) => {
                if (!url.endsWith('/plan_quota')) return original_fetch(url, opts);
                calls++;
                if (calls === 2) return Promise.reject(new Error('offline'));
                return Promise.resolve(Response.json({items: [{name: 'GLM', detail: calls + '%'}]}));
            };
        """)
        self.wait("calls === 1 && plan_quota.textContent.includes('1%')")
        self.js("hidden_tab = true; now += 300000; refresh_plan_quota()")
        self.assertEqual(self.js("calls"), 1)
        self.js("hidden_tab = false; document.dispatchEvent(new Event('visibilitychange')); refresh_plan_quota()")
        self.wait("plan_quota.textContent.includes('暂无法查询')")
        self.assertEqual(self.js("calls"), 2)
        self.js("now += 300000; refresh_plan_quota()")
        self.wait("plan_quota.textContent.includes('3%')")

    def test_project_names_and_edit(self):
        self.cwd = str(self.home / 'alpha' / 'shared')
        self.codex()
        self.db.execute('ALTER TABLE threads ADD COLUMN name TEXT')
        self.db.execute("UPDATE threads SET name='原生标题'")
        self.db.commit()
        self.file.write_bytes(lines(self.header, event('task_started')))
        self.cwd = str(self.home / 'beta' / 'shared')
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header)))
        self.open_workspace()
        for row in self.server.monitor.discover():
            self.server.monitor.add(row['key'])
        self.wait("document.querySelectorAll('#sessions button[aria-pressed]').length === 2")
        self.assertEqual(self.js("document.querySelectorAll('#sessions [aria-expanded]').length"), 2)
        for parent in ['alpha', 'beta']:
            self.assertIn(parent, self.js("sessions.innerText"))
        self.assertRegex(self.js('sessions.innerText'), r'会话 [0-9]+')
        self.click('#sessions [aria-expanded]')
        self.assertEqual(self.js("sessions.querySelectorAll('[aria-pressed]:not([hidden])').length"), 1)
        self.click('#sessions [aria-expanded]')
        self.wait("sessions.innerText.includes('原生标题')")
        self.js("Array.from(sessions.querySelectorAll('button')).find(b => b.innerText.includes('原生标题')).click()")
        self.js("document.querySelector('#info').focus()")
        self.click('#info')
        self.assertIn('原生标题', self.js("document.querySelector('#details').innerText"))
        self.js("document.querySelector('#alias').value = '  <i>本地</i> '")
        self.click('#save')
        self.wait("document.querySelector('#identity').textContent.includes('<i>本地</i>')")
        self.assertFalse(self.js("!!document.querySelector('#identity i')"))
        self.page.send('Input.dispatchKeyEvent', dict(type='keyDown', key='Escape', windowsVirtualKeyCode=27))
        self.wait("!document.querySelector('dialog[open]') && document.activeElement.id === 'info'")
        for query in ['>本地', '原生标题']:
            self.js("document.querySelector('#search').value='%s'" % query)
            self.js("document.querySelector('#search').dispatchEvent(new Event('input'))")
            self.assertEqual(self.js("sessions.querySelectorAll('[aria-pressed=true]').length"), 1)
            self.assertNotIn('beta', self.js("sessions.innerText"))
        self.click('#info')
        self.js("""window.original_api = api;
            api = async (action, body) => {
              if (action !== 'rename') return original_api(action, body);
              api = original_api;
              const response = await original_api(action, body);
              return new Promise(resolve => window.release_name = () => resolve(response));
            }; true""")
        self.click('#restore')
        self.wait("!!window.release_name")
        self.assertTrue(self.js("['save','restore','remove','import'].every(id => document.getElementById(id).disabled)"))
        self.click('#save')
        self.click('#remove')
        self.assertFalse(self.js("document.querySelector('#removal').open"))
        self.click('#close')
        self.click('#info')
        self.js("window.release_name()")
        self.wait("document.querySelector('#identity').textContent.includes('原生标题')")
        self.assertEqual(self.js("document.activeElement.id"), 'alias')
        self.assertEqual(self.js("document.activeElement.value"), '<i>本地</i>')
        self.assertFalse(self.js("document.querySelector('#save').disabled"))
        self.click('#close')
        self.assertEqual(self.js('document.documentElement.scrollWidth'), 1177)
        self.viewport(390)
        self.wait("!sessions.offsetWidth")
        self.click('#toggle')
        self.wait("sessions.offsetWidth > 0")
        self.click('#sessions [aria-pressed=true]')
        self.wait("!sessions.offsetWidth")
        self.assertEqual(self.js('document.documentElement.scrollWidth'), 390)

    def test_worktree_sessions_join_project_group(self):
        main = self.home / 'alpha' / 'shared'
        main.mkdir(parents=True)
        (main / '.git').mkdir()
        worktree = self.home / '.codex' / 'worktrees' / '1f33' / 'shared'
        worktree.mkdir(parents=True)
        (worktree / '.git').write_text(
            'gitdir: %s\n' % str(main / '.git' / 'worktrees' / 'wt1').replace('\\', '/'))
        self.cwd = str(worktree)
        self.codex()
        self.file.write_bytes(lines(self.header))
        self.cwd = str(main)
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header)))
        self.open_workspace()
        for row in self.server.monitor.discover():
            self.server.monitor.add(row['key'])
        self.wait("document.querySelectorAll('#sessions button[aria-pressed]').length === 2")
        self.assertEqual(self.js("document.querySelectorAll('#sessions [aria-expanded]').length"), 1)
        self.assertEqual(self.js("""(() => { const b = document.querySelector('#sessions [aria-expanded]');
        return [b.querySelector('span').textContent, b.title]; })()"""), ['shared', str(main)])
        self.assertEqual(self.js("['codex','dsh'].map(n => document.querySelectorAll('#sessions button.session svg.' + n).length)"), [1, 1])
        self.js("Array.from(sessions.querySelectorAll('button.session')).find(b => b.querySelector('svg.codex')).click()")
        self.wait("document.querySelector('#sessions button.session svg.codex').closest('button').getAttribute('aria-pressed') === 'true'")
        self.click('#info')
        self.assertEqual(self.js("[document.querySelector('#path').textContent, document.querySelector('#cwd_row').hidden, document.querySelector('#cwd').textContent]"),
                         [str(main), False, str(worktree)])
        self.click('#close')
        self.js("Array.from(sessions.querySelectorAll('button.session')).find(b => b.querySelector('svg.dsh')).click()")
        self.wait("document.querySelector('#sessions button.session svg.dsh').closest('button').getAttribute('aria-pressed') === 'true'")
        self.click('#info')
        self.assertEqual(self.js("[document.querySelector('#path').textContent, document.querySelector('#cwd_row').hidden]"),
                         [str(main), True])
        self.click('#close')
        for query, count in [('alpha', 2), ('1f33', 1)]:
            self.js("document.querySelector('#search').value='%s'" % query)
            self.js("document.querySelector('#search').dispatchEvent(new Event('input'))")
            self.assertEqual(self.js("document.querySelectorAll('#sessions button[aria-pressed]').length"), count)

    def test_markdown(self):
        self.codex()
        answer = """# 本地部署大语言模型时如何估算内存、显存及固态硬盘的容量需求

## 部署 DeepSeek V4.1 Flash 需要多少内存？

| 部分 | 大小 | 放在哪里 |
| --- | ---: | --- |
| 8-bit 权重（UD-Q8_K_XL） | 508.4 GB | 内存、显存或 SSD |
| Engram 表 | 约 202.8 GB | 可放 SSD，按需读取 |
| 其余权重 | 约 305.6 GB | 需要常驻内存或显存 |

所以，**256 GB 是“能跑”的门槛**。

---
## 我的建议

1. **想省心、静音、全新保修**
2. 使用 `SSD`

> 注意内存

<script>window.injected=true</script><img src="https://example.invalid/x">
价格参考：[官方 ¥90,499]\\(https\\://www\\.apple.com.cn/shop)、[第三方](https://example.invalid/item)
[危险](javascript:alert(1))

![图片](https://example.invalid/y) [资料](https://example.invalid/z) <https://example.invalid>

```python
def example():
    return '<img>'
```

```unknown
</code><script>bad()</script>
```

```
""" + 'x' * 2000 + '\n```'
        self.file.write_bytes(lines(self.header, event('user_message', message='**原文**'),
                                    event('agent_message', phase='commentary', message='# 进度'),
                                    event('agent_message', message=answer)))
        self.open_workspace()
        self.server.monitor.add(self.server.monitor.discover()[0]['key'])
        self.wait("feed.textContent.includes('Engram')")
        self.assertEqual(self.js("Array.from(feed.querySelectorAll('th'), n => n.textContent)"),
                         ['部分', '大小', '放在哪里'])
        self.assertEqual(self.js("feed.querySelector('tbody tr td:nth-child(2)').textContent"), '508.4 GB')
        for selector in ['h2', 'p strong', 'hr', 'ol li strong', 'li code', 'blockquote', 'pre .hljs-keyword']:
            self.assertTrue(self.js(f"!!feed.querySelector('.agent {selector}')"), selector)
        self.assertEqual(self.js("feed.querySelectorAll('pre')[1].textContent.trim()"),
                         '</code><script>bad()</script>')
        self.assertFalse(self.js("!!window.injected || !!feed.querySelector('script,img,[style]')"))
        self.assertEqual(self.js("Array.from(feed.querySelectorAll('a'), a => [a.textContent,a.href])"),
                         [['官方 ¥90,499', 'https://www.apple.com.cn/shop'], ['第三方', 'https://example.invalid/item'],
                          ['资料', 'https://example.invalid/z']])
        for text in ['**原文**', '# 进度', '图片', '资料', '<script>', 'https://example.invalid']:
            self.assertIn(text, self.js("feed.innerText"))
        self.assertTrue(self.js("performance.getEntriesByType('resource').every(x => new URL(x.name).origin === location.origin)"))
        self.assertAlmostEqual(self.js('feed.scrollHeight - feed.clientHeight - feed.scrollTop'), 0, delta=1)
        self.viewport(390)
        self.assertEqual(self.js("""(() => {
            const title = feed.querySelector('h1');
            return [getComputedStyle(title, '::before').content,
                    title.offsetHeight > parseFloat(getComputedStyle(title).lineHeight) * 1.5,
                    title.scrollWidth <= title.clientWidth];
        })()"""), ['none', True, True])
        self.assertEqual(self.js('feed.scrollWidth'), self.js('feed.clientWidth'))
        self.assertTrue(self.js("""[feed.querySelector('table').parentElement, feed.querySelectorAll('pre')[2]]
            .every(n => n.scrollWidth > n.clientWidth && getComputedStyle(n).overflowX === 'auto')"""))
        self.js("window.old_table = feed.querySelector('table'); true")
        self.wait("!busy")
        self.js("refresh(); true")
        self.wait("!busy")
        self.assertTrue(self.js("old_table.isConnected"))

    def test_markdown_fallback(self):
        self.codex()
        answer = '## 标题\n\n```python\nprint("<img>")\n```'
        self.file.write_bytes(lines(self.header, event('agent_message', message=answer)))
        self.open_workspace()
        self.js("hljs.highlight = () => { throw Error() }; true")
        self.server.monitor.add(self.server.monitor.discover()[0]['key'])
        self.wait("feed.textContent.includes('标题')")
        self.assertEqual(self.js("feed.querySelector('pre').textContent.trim()"), 'print("<img>")')
        self.js("window.markdownit = undefined")
        with self.file.open('ab') as stream:
            stream.write(lines(event('agent_message', message=answer + '\n新增')))
        self.wait("feed.textContent.includes('新增')")
        self.assertIn(answer, self.js("feed.lastElementChild.textContent"))
        self.assertFalse(self.js("!!feed.querySelector('img')"))

    def test_monitor(self):
        self.codex()
        path = self.file
        path.write_bytes(lines(self.header, event('user_message', message='<img src=x>' + '正文\\n' * 400)))
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header, dsh_event(
            'assistant/message', 1, message=dict(id='x', content='另一条记录')))))
        self.open_workspace()
        for name in ['DeepSeek', 'Codex']:
            self.click('#import')
            self.wait("document.querySelectorAll('#sources button').length === 3")
            self.assertEqual(self.js("Array.from(document.querySelectorAll('#sources span'), n => n.textContent)"),
                             ['DeepSeek', 'Codex', 'ZCode'])
            self.click('#sources button:last-child')
            self.wait("!document.querySelector('#choices button')")
            self.click('#sources button:nth-child(%d)' % (1 if name == 'DeepSeek' else 2))
            self.wait("document.querySelectorAll('#choices button').length === 1")
            self.js("document.querySelector('#filter').value = '%s'" % name)
            self.js("document.querySelector('#filter').dispatchEvent(new Event('input'))")
            self.wait("document.querySelectorAll('#choices button').length === 1")
            self.click('#choices button')
            self.assertIn(SID, self.js("document.querySelector('#choices').innerText"))
            self.assertTrue(self.js("document.querySelector('#picker').open"))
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
        self.js("""api = async (action, body) => {
              if (action !== 'detail') return original_api(action, body);
              api = original_api;
              const old = await original_api(action, {key: body.key});
              return new Promise(resolve => window.release_removed = () => resolve(old));
            }; true""")
        self.wait("!!window.release_removed")
        self.js("""api = async (action, body) => {
              if (action !== 'remove') return original_api(action, body);
              api = original_api;
              const response = await original_api(action, body);
              return new Promise(resolve => window.release_write = () => resolve(response));
            }; true""")
        self.click('#info')
        self.click('#remove')
        self.click('#forget')
        self.wait("!!window.release_write")
        self.assertTrue(self.js("['alias','remove','forget','info'].every(id => document.getElementById(id).disabled)"))
        self.click('#close')
        self.click('#info')
        self.assertFalse(self.js("document.querySelector('#details').open"))
        self.click('#sessions button[aria-pressed=false]')
        self.click('#info')
        self.js("document.activeElement.value = '新会话草稿'; window.release_write()")
        self.wait("document.querySelectorAll('#sessions button[aria-pressed]').length === 1 && !feed.innerText.includes('另一条记录')")
        self.assertEqual(self.js("document.activeElement.value"), '新会话草稿')
        self.click('#close')
        self.js("window.release_removed()")
        self.assertNotIn('另一条记录', self.js('feed.innerText'))
        self.page.send('Page.navigate', {'url': 'about:blank'})
        self.wait("location.href === 'about:blank'")
        with path.open('ab') as stream:
            stream.write(lines(event('user_message', message='后台')))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and self.server.monitor.snapshot()[0]['inputs'] != 2:
            time.sleep(.02)
        self.assertEqual(self.server.monitor.snapshot()[0]['inputs'], 2)
