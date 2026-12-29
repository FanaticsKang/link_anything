"""用临时桌面记录验证发现、只读跟随和身份隔离。"""
from link import workspace
from tests import cdp, uichrome, test_transcript as fixtures
from tests.test_transcript import SID, OTHER, lines, event, dsh_event, zstd
import threading
from types import SimpleNamespace
import unittest


class DesktopObserverTest(unittest.TestCase):
    setUp = fixtures.TranscriptTest.setUp
    bind = fixtures.TranscriptTest.bind
    codex = fixtures.TranscriptTest.codex
    dsh = fixtures.TranscriptTest.dsh

    def observe(self, **data):
        if not hasattr(self, 'server'):
            self.server = SimpleNamespace(desktop_lock=threading.Lock(), desktop_sessions={}, desktop_cache={})
        return workspace.handle(self.server, '/api/desktop/observe', data)

    def test_codex(self):
        self.codex()
        self.db.execute('ALTER TABLE threads ADD COLUMN originator')
        self.db.execute("UPDATE threads SET originator='Codex Desktop'")
        self.db.commit()
        self.file.write_bytes(lines(self.header, event('user_message', message='private question')))
        listing = self.observe()
        self.assertNotIn('private question', str(listing))
        key = listing['sessions'][0]['key']
        first = self.observe(key=key)
        self.assertEqual(first['turns'], [dict(role='user', text='private question')])
        self.assertNotIn('turns', self.observe(key=key, version=first['version']))
        with self.file.open('ab') as stream:
            stream.write(lines(event('agent_message', message='answer')))
        self.assertEqual(self.observe(key=key)['turns'][-1]['text'], 'answer')
        self.file.write_bytes(lines(dict(type='session_meta', payload=dict(id=OTHER, cwd=self.cwd))))
        self.assertEqual(self.observe(key=key)['status'], 'unavailable')
        with self.assertRaises(KeyError):
            self.observe(key='../unexpected')

    def test_dsh(self):
        self.dsh()
        sid = 'session-' + SID
        self.file = self.file.parent.parent / sid / 'session.v4.jsonl.zstd'
        self.file.parent.mkdir()
        header = dict(self.header, id=sid)
        self.file.write_bytes(zstd.compress(lines(header, dsh_event('user/message', 0, content='question'))))
        row, = self.observe()['sessions']
        self.assertEqual(row['sid'], sid)
        first = self.observe(key=row['key'])
        self.assertEqual(first['turns'], [dict(role='user', text='question')])
        with self.file.open('ab') as stream:
            stream.write(zstd.compress(lines(dsh_event('assistant/message', 1, message=dict(content='reply')))))
        self.assertEqual(self.observe(key=row['key'])['turns'][-1]['text'], 'reply')
        self.file.write_bytes(zstd.compress(lines(dict(header, delegationDepth=1))))
        self.assertFalse(self.observe()['sessions'])


class DesktopPageTest(uichrome.UiChromeCase):
    setUp = fixtures.TranscriptTest.setUp
    bind = fixtures.TranscriptTest.bind
    dsh = fixtures.TranscriptTest.dsh

    def test_follow(self):
        self.dsh()
        self.file.write_bytes(lines(self.header, dsh_event('user/message', 0, content='<b>question</b>')))
        self.start_ui()
        self.page = cdp.CDPPage(cdp.find_page(self.port, ''))
        self.addCleanup(self.page.close)
        self.page.send('Page.navigate', {'url': self.server.workspace_url})
        self.wait("document.readyState==='complete' && !!document.querySelector('#desktop-open')")
        self.click('#desktop-open')
        self.wait("document.querySelector('#desktop-list button') !== null")
        self.click('#desktop-list button')
        self.wait("document.querySelector('#desktop-feed').textContent.includes('<b>question</b>')")
        self.assertFalse(self.js("!!document.querySelector('#desktop-feed b')"))
        with self.file.open('ab') as stream:
            stream.write(lines(dsh_event('assistant/message', 1, message=dict(content='reply'))))
        self.wait("document.querySelector('#desktop-feed').textContent.includes('reply')")
        self.click('#desktop-close')
        self.wait("!document.querySelector('#desktop-feed').textContent")
