"""常驻工作台的模型和账户快照。"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from link import model_catalog


class TestModelCatalog(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = {k:os.environ[k] for k in ('SYSTEMROOT','WINDIR','PATH') if k in os.environ}
        env.update(dict.fromkeys(('USERPROFILE','HOME','CODEX_HOME','CLAUDE_CONFIG_DIR'), str(self.home)))
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.cache = model_catalog.Catalog()

    def test_models_before_quota_and_stale_on_failure(self):
        (self.home / 'config.toml').write_text('model="base"\n[model_providers.local]\nname="Other"')
        (self.home / 'models_cache.json').write_text(json.dumps({'models':[
            {'slug':'base'}, {'slug':'other','visibility':'list'}, {'slug':'secret','visibility':'hide'}]}))
        waiting = threading.Event()
        release = threading.Event()

        def blocked():
            waiting.set()
            release.wait(5)
            return '5 小时 剩余 73%'

        with patch('link.adapters.codex.read_quota', side_effect=blocked):
            worker = threading.Thread(target=self.cache.refresh, args=('codex',))
            worker.start()
            try:
                self.assertTrue(waiting.wait(2))
                rows = self.cache.snapshot()['codex']
                self.assertEqual(rows[0]['models'], ['base','other'])
                self.assertEqual(rows[1]['models'], [])
            finally:
                release.set()
                worker.join(5)
        with patch('link.adapters.codex.read_quota', return_value=''):
            self.cache.refresh('codex')
        current, local = self.cache.snapshot()['codex']
        self.assertIn('73%', current['quota'])
        self.assertTrue(current['stale'])
        self.assertFalse(local.get('quota'))
        (self.home / 'auth.json').write_text('{"tokens":{"account_id":"new-account"}}')
        with patch('link.adapters.codex.read_quota', return_value=''):
            self.cache.refresh('codex')
        self.assertNotIn('73%', str(self.cache.snapshot()))

    def test_codex_without_models_cache_uses_native_list(self):
        script = r"""
import json
init = json.loads(input())
print(json.dumps(dict(id=init['id'],result={})),flush=True)
assert json.loads(input())['method']=='initialized'
request = json.loads(input())
assert request['method']=='model/list'
models = [dict(id='model-a',model='first',description='private'), dict(id='hidden',hidden=True)]
print(json.dumps(dict(id=request['id'],result=dict(data=models))),flush=True)
"""
        import sys
        with patch('link.adapters.codex.launch_argv', return_value=[sys.executable,'-u','-c',script]), \
                patch('link.adapters.codex.read_quota',return_value=''):
            self.cache.refresh('codex')
        self.assertEqual(self.cache.snapshot()['codex'][0]['models'], ['first'])
        self.assertNotIn('private', str(self.cache.snapshot()))

    def test_claude_proxy_does_not_query_official_account(self):
        (self.home / 'settings.json').write_text(json.dumps({'env':{
            'ANTHROPIC_BASE_URL':'https://proxy.invalid', 'ANTHROPIC_AUTH_TOKEN':'never-publish',
            'ANTHROPIC_MODEL':'glm', 'ANTHROPIC_DEFAULT_OPUS_MODEL':'second'}}))
        with patch('link.model_catalog._get') as get:
            self.cache.refresh('claude')
            get.assert_not_called()
        self.assertEqual(self.cache.snapshot()['claude'][0]['models'], ['glm','second'])
        self.assertNotIn('never-publish', str(self.cache.snapshot()))

    def test_claude_plan_and_zai_plan(self):
        (self.home / '.credentials.json').write_text('{"claudeAiOauth":{"accessToken":"private-token"}}')
        with patch('link.model_catalog._get', return_value={'five_hour':{'utilization':25}}):
            self.cache.refresh('claude')
        self.assertIn('75%', self.cache.snapshot()['claude'][0]['quota'])
        self.assertNotIn('private-token', str(self.cache.snapshot()))
        (self.home / 'config.toml').write_text('model_provider="zai"\n[model_providers.zai]\n'
            'base_url="https://open.bigmodel.cn/api/coding/paas/v4"\nenv_key="ZAI_API_KEY"')
        os.environ['ZAI_API_KEY'] = 'private-token'
        with patch('link.model_catalog._get', return_value={'data':{'limits':[
                {'type':'TOKENS_LIMIT','percentage':33}]}}), patch('link.adapters.codex.read_quota',return_value=''):
            self.cache.refresh('codex')
        self.assertIn('67%', self.cache.snapshot()['codex'][0]['quota'])
        self.assertNotIn('private-token', str(self.cache.snapshot()))

    def test_local_claude_models_are_scoped_to_their_route(self):
        from link import providers
        path = self.home / 'settings.json'
        env = dict(ANTHROPIC_BASE_URL='http://127.0.0.1:18080', ANTHROPIC_AUTH_TOKEN='secret', ANTHROPIC_MODEL='base')
        path.write_text(json.dumps({'env':env}))
        with patch('link.model_catalog._get', return_value={'data':[{'id':'other'}, {'id':'bad\ncommand'}]}):
            self.cache.refresh('claude')
        row = self.cache.snapshot()['claude'][0]
        self.assertEqual(row['models'], ['base','other'])
        self.assertTrue(row['custom'])
        self.assertEqual(providers.resolve('claude', dict(row,model='other'))['model'], 'other')
        env['ANTHROPIC_BASE_URL'] = 'http://127.0.0.1:18081'
        path.write_text(json.dumps({'env':env}))
        with self.assertRaises(ValueError):
            providers.resolve('claude', dict(providers.catalog('claude')[0],model='other'))
