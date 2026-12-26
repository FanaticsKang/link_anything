"""用本机 Node 运行随进程加载的插件，所有配置均放在临时目录。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from link.adapters import dsh, dsh_provider


SESSION_ID = 'df863703-e4e9-4478-8d2f-30d6f99d0441'
TARGET = {'provider': 'second', 'model': 'common'}

# 只替换 dsh 提供的上下文，加载实际补丁，使用独立进程检查超时与回执。
HOST = """
import {readFileSync, existsSync, writeFileSync} from 'node:fs'
import {pathToFileURL} from 'node:url'
const [patch_path, id] = process.argv.slice(1)
const [{insert: [entry]}] = JSON.parse(readFileSync(patch_path))
const plugin = await import(pathToFileURL(entry.name))
const events = {}
const llm = {
  listProviders: () => ['first', 'second'].map(id => ({id})),
  listModels: async provider => [{provider, id:'common', name:'Common'}],
  resolveModelInfo: async (provider, id) => {
    if (existsSync('slow')) await new Promise(done => setTimeout(done, 350))
    return {provider, id, reasoning: {efforts:[{id:'high', name:'High'}]}}
  },
}
plugin.apply({llm, on: (name, handler) => { events[name] = handler }}, entry.config)
let route = {provider:'first', model:'common', reasoningEffort:'high'}
let creating = true
const agent = {
  session: {id, header: {id}},
  get status() { return existsSync('busy') ? 'running' : 'idle' },
  runMaintenance: async task => {
    if (creating) throw Error('already has active work')
    return task(new AbortController().signal)
  },
  model: {
    current: () => route,
    select: next => {
      if (existsSync('deny')) throw Error('private-credential')
      route = next
    },
  },
}
const source = existsSync('resume') ? 'resume' : 'startup'
await events['agent/created']({agent, source})
creating = false
await events['agent/created']({agent: {...agent, session: {id: crypto.randomUUID(),
  header:{origin:'subagent', parentSession:id}}}})
if (source === 'resume') {
  const calls = []
  for (const kind of ['dsh-tui-recap', 'user', 'dsh-tui-recap']) {
    const request = {sessionId:id, messages:[{source:{kind}}]}
    const next = () => { calls.push(kind); return [] }
    const stream = events['llm/stream'] ?? ((_, next) => next())
    await Array.fromAsync(stream(request, next))
  }
  writeFileSync('routed', JSON.stringify(calls))
}
setInterval(() => {}, 1000)
"""


@unittest.skipUnless(shutil.which('node'), '未安装 Node')
class DshProviderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.pref = self.folder / '.dsh-tui/model.json'
        self.pref.parent.mkdir()
        self.pref.write_bytes(b'{"provider":"first", "model":"common"}\n')

    def launch(self, selection=None):
        flag, filename = dsh_provider.prepare(self.folder, selection)
        self.assertEqual(flag, '--patch')
        env = dict(os.environ, HOME=str(self.folder), USERPROFILE=str(self.folder))
        host = subprocess.Popen(['node', '--input-type=module', '-e', HOST, filename, SESSION_ID],
                                cwd=self.folder, env=env)
        self.addCleanup(host.wait, timeout=3)
        self.addCleanup(host.terminate)
        for _ in range(150):
            self.assertIsNone(host.poll())
            state = dsh_provider.status(self.folder)
            if state:
                return state
            time.sleep(0.02)
        self.fail('dsh 插件未就绪')

    def test_switch_same_model(self):
        before = self.pref.read_bytes()
        state = self.launch()
        self.assertEqual((state['session_id'], state['provider']), (SESSION_ID, 'first'))
        selected = dsh_provider.switch(self.folder, SESSION_ID, TARGET, 2)
        self.assertEqual((selected['provider'], selected['model']), ('second', 'common'))
        self.assertEqual(dsh_provider.status(self.folder)['provider'], 'second')
        restored = dsh_provider.switch(self.folder, SESSION_ID, {'provider':'first', 'model':'common'}, 2)
        self.assertEqual(restored['reasoning_effort'], 'high')
        self.assertEqual(self.pref.read_bytes(), before)

    def test_reject_busy_or_wrong_session(self):
        self.launch()
        with self.assertRaises(RuntimeError):
            dsh_provider.switch(self.folder, str(uuid4()), TARGET, 2)
        (self.folder / 'busy').touch()
        with self.assertRaises(RuntimeError):
            dsh_provider.switch(self.folder, SESSION_ID, TARGET, 2)
        self.assertEqual(dsh_provider.status(self.folder)['provider'], 'first')

    def test_retry_busy_request_file(self):
        self.launch()
        replace = os.replace
        attempts = []

        def replace_after_read(src, dst):
            attempts.append(dst)
            if len(attempts) == 1:
                raise PermissionError()
            return replace(src, dst)

        with patch('os.replace', side_effect=replace_after_read):
            selected = dsh_provider.switch(self.folder, SESSION_ID, TARGET, 2)
        self.assertEqual(selected['provider'], 'second')
        self.assertEqual(len(attempts), 2)

    def test_start_and_reject_unlisted_or_failed_model(self):
        state = self.launch(TARGET)
        self.assertEqual((state['provider'], state['model']), ('second', 'common'))
        with self.assertRaises(RuntimeError):
            dsh_provider.switch(self.folder, SESSION_ID, {'provider':'first', 'model':'other'}, 2)
        (self.folder / 'deny').touch()
        with self.assertRaises(RuntimeError) as failure:
            dsh_provider.switch(self.folder, SESSION_ID, {'provider':'first', 'model':'common'}, 2)
        self.assertNotIn('private-credential', str(failure.exception))
        self.assertEqual(dsh_provider.status(self.folder)['provider'], 'second')

    def test_expired_selection_cannot_override_later_request(self):
        self.launch()
        (self.folder / 'slow').touch()
        with self.assertRaises(RuntimeError):
            dsh_provider.switch(self.folder, SESSION_ID, TARGET, 0.16)
        (self.folder / 'slow').unlink()
        dsh_provider.switch(self.folder, SESSION_ID, {'provider':'first', 'model':'common'}, 2)
        time.sleep(0.45)
        self.assertEqual(dsh_provider.status(self.folder)['provider'], 'first')

    def test_resume_does_not_send_automatic_recap_to_previous_provider(self):
        (self.folder / 'resume').touch()
        self.launch()
        routed = self.folder / 'routed'
        for _ in range(30):
            if routed.exists():
                break
            time.sleep(0.02)
        self.assertEqual(json.loads(routed.read_bytes()), ['user', 'dsh-tui-recap'])

    def test_catalog_filters_missing_credentials_and_tracks_endpoint(self):
        profile = self.folder / 'profiles/tui'
        profile.mkdir(parents=True)
        (profile / 'package.json').write_text(
            '{"dsh":{"profile":{"bundles":["@deepseek-ai/dsh-base"]}}}', encoding='utf-8')
        config = profile / 'cordis.patch.yml'
        provider = {'apiKeyEnv': 'TEST_DSH_KEY', 'api': 'openai-completions',
                    'baseURL': 'http://127.0.0.1:1/v1', 'models': [
                        {'id': 'common', 'name': 'Common', 'contextWindow': 8192,
                         'maxTokens': 1024, 'input': ['text']}]}
        providers = {'first': provider, 'missing': dict(provider, apiKeyEnv='MISSING_DSH_KEY')}
        data = [{'id': 'llm-pi-ai', 'config': {'providers': providers}}]
        config.write_text(json.dumps(data), encoding='utf-8')
        env = {'DSH_HOME': str(self.folder), 'TEST_DSH_KEY': 'private-credential',
               'DEEPSEEK_API_KEY': '', 'MISSING_DSH_KEY': ''}
        with patch.dict(os.environ, env):
            try:
                dsh.launch_argv()
            except RuntimeError:
                self.skipTest('未安装 dsh')
            rows = dsh_provider.catalog()
            self.assertEqual([(row['id'], row['models']) for row in rows], [('first', ['common'])])
            self.assertNotIn('private-credential', repr(rows))
            with patch('link.adapters.dsh_provider.subprocess.run', side_effect=AssertionError('cache miss')):
                self.assertEqual(rows, dsh_provider.catalog())
            provider['baseURL'] = 'http://127.0.0.1:2/v1'
            config.write_text(json.dumps(data), encoding='utf-8')
            self.assertNotEqual(rows[0]['stamp'], dsh_provider.catalog()[0]['stamp'])
