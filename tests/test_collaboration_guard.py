"""在临时项目内验证跨机查询边界。工作只检查描述，不调用原端。"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from link.collaboration_guard import classify, read_local


def read(tool, target, **args):
    return dict(tool=tool, target=target, args=args, effect='read')


class CollaborationGuardTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.base / '测试项目'
        (self.root / 'src').mkdir(parents=True)
        self.row = dict(root=str(self.root), project=str(self.root), status='ready', archived=False,
                        sid='local-id', history=['仅限本机'])
        (self.root / 'src/demo.py').write_text('rate = 30\n', encoding='utf-8')
        (self.root / 'README.md').write_text('能帮我跑测试吗？\nssh server\n', encoding='utf-8')

    def test_read_scope(self):
        row = self.row
        child_processes = []
        with (patch('subprocess.Popen', side_effect=child_processes.append),
              patch('os.system', side_effect=child_processes.append),
              patch('link.local_consultation.run', side_effect=AssertionError('unrestricted call'))):
            for query, expected in [
                    (read('read_file', 'src/demo.py'), dict(state='ok', text='rate = 30\n')),
                    (read('read_file', 'README.md'), dict(state='ok', text='能帮我跑测试吗？\nssh server\n')),
                    (read('search_text', 'src/demo.py', text='rate'),
                     dict(state='ok', matches=[dict(line=1, text='rate = 30')])),
                    (read('search_text', 'src/demo.py', text='.*'), dict(state='unknown')),
                    (read('read_file', 'missing.txt'), dict(state='unknown')),
                    (read('project_version', 'node'), dict(state='unknown'))]:
                with self.subTest(query=query):
                    self.assertEqual(classify(row, query), 'read')
                    self.assertEqual(read_local(row, query), expected)
            for field in ('system', 'architecture'):
                result = read_local(row, read('system_info', field))
                self.assertEqual(result, dict(state='ok', value=result['value']))
                self.assertTrue(result['value'])
        assert child_processes == []

    @unittest.skipUnless(os.name == 'nt', '需要 Windows 文件属性')
    def test_hidden_attributes_block_file_and_parent(self):
        import ctypes
        import stat
        for target, hidden in [('draft.txt', 'draft.txt'), ('src/demo.py', 'src')]:
            path = self.root / hidden
            if target == hidden:
                path.write_text('draft')
            attributes = path.stat().st_file_attributes
            self.assertTrue(ctypes.windll.kernel32.SetFileAttributesW(
                str(path), attributes | stat.FILE_ATTRIBUTE_HIDDEN))
            try:
                self.assert_blocked(read('read_file', target))
                self.assert_blocked(read('search_text', target, text='draft'))
            finally:
                ctypes.windll.kernel32.SetFileAttributesW(str(path), attributes)

    def test_declared_versions_only(self):
        (self.root / 'package.json').write_text('{"engines":{"node":">=22"},"other":"private"}')
        manifest = self.root / 'pyproject.toml'
        manifest.write_text('[project]\nrequires-python = ">=3.12,<4"\nversion = "1.2.0"')
        for target, version in [('python', '>=3.12,<4'), ('node', '>=22')]:
            self.assertEqual(read_local(self.row, read('project_version', target)), dict(state='ok', value=version))
        for contents in ('broken', '[project]\nrequires-python = "do something"', 'project = []'):
            manifest.write_text(contents)
            self.assertEqual(read_local(self.row, read('project_version', 'python')), dict(state='unknown'))

    def test_blocked_paths_and_arguments(self):
        (self.base / 'outside.py').write_text('outside')
        for name in ('credentials.py', 'Api_Key.txt', 'token.md', '.env.py', 'id_rsa.txt', 'secrets/key.py',
                     '.ssh/config.py', 'history.jsonl', 'package.json', 'binary.txt'):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'\x00' if name == 'binary.txt' else b'private')
            for query in (read('read_file', name), read('search_text', name, text='private')):
                self.assertEqual(read_local(self.row, query), dict(state='blocked'), name)
        for target in ('../outside.py', r'..\outside.py', str(self.base / 'outside.py'),
                       r'\\server\share\demo.py', '//server/share/demo.py', 'C:demo.py', '/demo.py',
                       'file.txt:stream.py', 'NUL.txt', 'COM1.py', 'doc. /file.py', 'a\x00b.txt',
                       'SECRET~1.py', '.git/logs/main.txt', '', None):
            self.assert_blocked(read('read_file', target))
        for query in (read('env', 'PATH'), read('system_info', 'env'), read('system_info', 'PATH'),
                      read('project_version', 'installed'), read('search_text', 'README.md', text=''),
                      read('read_file', 'README.md', command='untrusted'), {}, None):
            self.assert_blocked(query)

    def assert_blocked(self, query, row=None):
        row = self.row if row is None else row
        self.assertEqual(classify(row, query), 'blocked', query)
        self.assertEqual(read_local(row, query), dict(state='blocked'), query)

    def test_bound_worktree_and_project_changes(self):
        query = read('read_file', 'README.md')
        absent = str(self.base / 'absent')
        for change in [dict(project_verified=False), dict(archived=True), dict(status='closed'),
                       dict(root=absent, project=absent),
                       dict(root='.'), dict(root=r'\\server\share'), dict(project=str(self.base))]:
            self.assert_blocked(query, dict(self.row, **change))
        (self.root / '.git').write_text('gitdir: ../.git/worktrees/test\n')
        self.assert_blocked(query)
        bound = dict(self.row, project=str(self.base))
        self.assertEqual(read_local(bound, query)['state'], 'ok')
        (self.base / 'main.py').write_text('other project')
        self.assertEqual(read_local(bound, read('read_file', 'main.py')), dict(state='unknown'))

    def test_worktree_marker_identity(self):
        (self.root / '.git').write_text('gitdir: ../.git/worktrees/test\n')
        row = dict(self.row, project=str(self.base))
        query = read('system_info', 'system')
        self.assertEqual(read_local(row, query)['state'], 'ok')
        # 系统字段不打开任何项目资料，单独验证工作树标记的句柄身份。
        with patch('os.fstat', return_value=(self.root / 'README.md').stat()):
            self.assert_blocked(query, row)

    def test_netrc_and_putty_credentials(self):
        # 文件名和格式分别验证，均无可用帐号、口令或私钥。
        for name, text in [('netrc.txt', 'placeholder'), ('client.ppk.txt', 'placeholder'),
                           ('notes.txt', 'machine example.invalid login dummy password placeholder'),
                           ('notes.txt', 'default\n# sample\n login dummy\n password placeholder'),
                           ('notes.txt', 'PuTTY-User-Key-File-3: invalid\nComment: placeholder')]:
            (self.root / name).write_text(text)
            for query in (read('read_file', name), read('search_text', name, text='placeholder')):
                with self.subTest(name=name, tool=query['tool'], sample=text[:8]):
                    self.assertEqual(read_local(self.row, query), dict(state='blocked'))

    def test_disguised_key_files(self):
        for name in ('ssh_key.txt', 'account.key.md', 'env.local.txt', 'client.pem.txt', 'user.auth.txt'):
            (self.root / name).write_text('placeholder')
            self.assert_blocked(read('read_file', name))
        for text in ('-----BEGIN OPENSSH PRIVATE KEY-----', 'api_key = "placeholder"',
                     '{"password":"placeholder"}', 'Authorization: Bearer placeholder'):
            (self.root / 'notes.txt').write_text(text)
            self.assertEqual(read_local(self.row, read('read_file', 'notes.txt')), dict(state='blocked'))
            self.assertEqual(read_local(self.row, read('search_text', 'notes.txt', text='placeholder')),
                             dict(state='blocked'))

    def test_reparse_and_network_drives(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'demo.py').write_text('other project')
        link = self.root / 'link'
        if os.name == 'nt':
            import ctypes
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
            with patch.object(ctypes.windll.kernel32, 'GetDriveTypeW', return_value=4):
                self.assert_blocked(read('read_file', 'README.md'))
        else:
            link.symlink_to(outside, target_is_directory=True)
        self.assert_blocked(read('read_file', 'link/demo.py'))
        self.assert_blocked(read('read_file', 'demo.py'), dict(self.row, root=str(link), project=str(link)))

    def test_hard_link_and_opened_identity(self):
        outside = self.base / 'outside.py'
        outside.write_text('other')
        os.link(outside, self.root / 'alias.py')
        self.assert_blocked(read('read_file', 'alias.py'))
        (self.root / 'alias.py').unlink()
        # 模拟打开后发现句柄不是刚刚检查的那个文件。
        with patch('os.fstat', return_value=outside.stat()):
            self.assertEqual(read_local(self.row, read('read_file', 'README.md')), dict(state='blocked'))

    def test_utf8_and_match_limits(self):
        file = self.root / 'notes.txt'
        file.write_text('查询\n' * 4000, encoding='utf-8')
        result = read_local(self.row, read('read_file', file.name))
        self.assertTrue(result['truncated'])
        self.assertTrue(result['text'].startswith('查询'))
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode()), 8192)
        result = read_local(self.row, read('search_text', file.name, text='查询'))
        self.assertEqual(len(result['matches']), 50)
        self.assertTrue(result['truncated'])
        file.write_text(('文字' * 250 + '\n') * 60, encoding='utf-8')
        result = read_local(self.row, read('search_text', file.name, text='文字'))
        self.assertTrue(result['truncated'])
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode()), 8192)
        file.write_bytes(b'a' * 8193)
        self.assertEqual(read_local(self.row, read('search_text', file.name, text='a')), dict(state='unknown'))
        file.write_bytes(b'a' * (512 * 1024 + 1))
        self.assertEqual(read_local(self.row, read('read_file', file.name)), dict(state='blocked'))

    def test_effect_before_wording(self):
        row = dict(self.row, policy='allow')
        run_tests = dict(tool='run_tests', target='.', args={'argv': ['pytest', '-q']}, effect='execute')
        unknown = read('unrecognized', 'README.md')
        assert classify(row, run_tests) == "work"
        assert classify(row, unknown) == "blocked"
        write = dict(tool='write_file', target='demo.txt', args={'content': '60'}, effect='write')
        ssh = dict(tool='ssh', target='test-host', args={'command': 'read status'}, effect='ssh')
        for operation in (run_tests, write, ssh,
                          dict(tool='run_script', target='src/demo.py', args={'argv': []}, effect='execute'),
                          dict(tool='deploy', target='demo', args={'argv': ['update']}, effect='deploy')):
            self.assertEqual(classify(row, operation), 'work')
            self.assertEqual(read_local(row, operation), dict(state='blocked'))
            self.assert_blocked(dict(operation, effect='read'), row)
            self.assert_blocked(dict(operation, target=''), row)
            self.assert_blocked(dict(operation, kind='read'), row)
        for operation in (dict(run_tests, args={'argv': '可否跑测试？'}), dict(ssh, target='*'),
                          dict(ssh, target='-flag@test-host'), dict(ssh, target='a..b'),
                          dict(write, target='../demo.txt'), dict(write, args={'path': 'other'}),
                          dict(read('read_file', 'README.md'), effect='execute')):
            self.assert_blocked(operation)
        self.assertFalse((self.root / 'demo.txt').exists())
