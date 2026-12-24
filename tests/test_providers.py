"""使用隔离的原生配置验证本机选择，测试凭据绝不用于网络请求。"""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from link import providers


class ProviderConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(CODEX_HOME=tmp.name, CLAUDE_CONFIG_DIR=tmp.name)
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.config = self.root / 'config.toml'
        self.config.write_text('model="base"\n[model_providers.zai]\n'
                               'base_url="https://example.invalid/api"\nenv_key="TEST_KEY"\n',
                               encoding='utf8')
        self.settings = self.root / 'work.settings.json'
        self.work = {'ANTHROPIC_BASE_URL': 'https://example.invalid',
                     'ANTHROPIC_AUTH_TOKEN': 'test-secret', 'ANTHROPIC_MODEL': 'work-model'}
        self.settings.write_text(json.dumps({'env': self.work}), encoding='utf8')

    def test_codex_profiles(self):
        (self.root / 'office.config.toml').write_text('model_provider="zai"\nmodel="glm-5"')
        choices = {c['id']: c for c in providers.catalog('codex')}
        self.assertEqual(choices['default']['provider'], 'openai')
        self.assertEqual(choices['profile:office']['provider'], 'zai')
        self.assertEqual(choices['provider:zai']['model'], '')
        selected = providers.resolve('codex', dict(choices['provider:zai'], model='glm-5'))
        argv = providers.prepare('codex', ['codex'], {}, self.root, selected, '')
        self.assertIn('model_provider="zai"', argv)
        self.assertIn('glm-5', argv)
        profile = providers.resolve('codex', choices['profile:office'])
        args = providers.prepare('codex', ['codex'], {}, self.root, profile, 'thread')
        self.assertEqual(args[1:3], ['--profile', 'office'])
        self.assertIn('resume', args)
        self.assertIn('thread', args)
        self.assertNotIn('example.invalid', str(choices))
        for bad in ('', '--help', 'a b', 'a\rb', 'b\x1b', 'a;exit', 12):
            with self.assertRaises(ValueError):
                providers.resolve('codex', dict(selected, model=bad))

    def test_claude_isolation(self):
        os.environ['ANTHROPIC_API_KEY'] = 'previous'
        choices = providers.catalog('claude')
        self.assertNotIn('test-secret', str(choices))
        self.assertNotIn('example.invalid', str(choices))
        target = providers.resolve('claude', choices[1])
        env = dict(os.environ)
        argv = providers.prepare('claude', ['claude'], env, self.root, target, 'thread')
        self.assertEqual(env['ANTHROPIC_AUTH_TOKEN'], 'test-secret')
        self.assertFalse(env.get('ANTHROPIC_API_KEY'))
        self.assertEqual(os.environ['ANTHROPIC_API_KEY'], 'previous')
        self.assertNotIn('test-secret', str(argv))
        self.assertNotIn('test-secret', str(target))
        self.assertEqual(argv[-2:], ['--resume', 'thread'])
        self.assertIn(str(self.settings), argv)
        self.assertNotIn('test-secret', (self.root / 'hooks/hooks.json').read_text(encoding='utf8'))

    def test_changed_config(self):
        choice = providers.catalog('claude')[1]
        self.work['ANTHROPIC_BASE_URL'] += '/other'
        self.settings.write_text(json.dumps({'env': self.work}), encoding='utf8')
        with self.assertRaises(ValueError):
            providers.resolve('claude', choice)
        self.settings.unlink()
        with self.assertRaises(ValueError):
            providers.resolve('claude', choice)
        with self.assertRaises(ValueError):
            providers.resolve('claude', dict(choice, id='../work'))

    def test_claude_extra_auth_isolation(self):
        extra = {'ANTHROPIC_CUSTOM_HEADERS': 'X-Proxy-Auth: old-secret',
                 'CLAUDE_CODE_OAUTH_TOKEN': 'old-secret'}
        os.environ.update(extra)
        default, target = providers.catalog('claude')
        env = dict(os.environ)
        providers.prepare('claude', ['claude'], env, self.root, default, '')
        self.assertEqual(env, dict(os.environ))
        self.assertEqual(default['route'], providers.route_stamp(env))
        providers.prepare('claude', ['claude'], env, self.root, target, '')
        self.assertEqual(providers.route_stamp(env), target['route'])
        for key, value in extra.items():
            self.assertNotIn(key, env)
            self.assertNotEqual(providers.route_stamp({**env, key: value}), target['route'])
        self.assertNotIn('old-secret', str(providers.catalog('claude')))

    def test_claude_extra_auth_in_settings(self):
        project = self.root / 'project'
        folder = project / '.claude'
        folder.mkdir(parents=True)
        for path in (self.root / 'settings.json', folder / 'settings.json', folder / 'settings.local.json'):
            for key in ('ANTHROPIC_CUSTOM_HEADERS', 'CLAUDE_CODE_OAUTH_TOKEN'):
                with self.subTest(file=path, key=key):
                    path.write_text(json.dumps({'env': {key: 'old-secret'}}))
                    with self.assertRaisesRegex(ValueError, '冲突'):
                        providers.prepare('claude', ['claude'], {}, self.root, providers.catalog('claude')[1],
                                          '', project)
                    path.unlink()

    def test_conflicting_claude_user_settings(self):
        for key in ('ANTHROPIC_API_KEY', 'CLAUDE_CODE_USE_VERTEX', 'ANTHROPIC_DEFAULT_OPUS_MODEL'):
            (self.root / 'settings.json').write_text(json.dumps({'env': {key: '1'}}))
            with self.assertRaisesRegex(ValueError, '冲突'):
                providers.prepare('claude', ['claude'], {}, self.root, providers.catalog('claude')[1], '')

    def test_codex_account_or_profile_moved(self):
        profile = self.root / 'work.config.toml'
        profile.write_text('openai_base_url="https://one.invalid"')
        old = providers.catalog('codex')[-1]
        profile.write_text('openai_base_url="https://two.invalid"')
        with self.assertRaises(ValueError):
            providers.resolve('codex', old)
        old = providers.catalog('codex')[-1]
        (self.root / 'auth.json').write_text('{"tokens":{"account_id":"other"}}')
        with self.assertRaises(ValueError):
            providers.resolve('codex', old)

    def test_broken_config_does_not_leak(self):
        self.settings.write_text('{"env": "secret"}')
        self.assertEqual(len(providers.catalog('claude')), 1)
        self.work['ANTHROPIC_API_KEY'] = 'second'
        self.settings.write_text(json.dumps({'env': self.work}))
        self.assertEqual(len(providers.catalog('claude')), 1)
        self.config.write_text('model="bad')
        with self.assertRaisesRegex(ValueError, 'Codex'):
            providers.catalog('codex')
