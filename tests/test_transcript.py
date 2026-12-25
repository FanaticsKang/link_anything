"""仅使用临时原生目录，检验记录的归属、增量读取和消息展示。"""
import json
from itertools import permutations
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backports import zstd

from link.adapters import dsh_provider, provider_hook
from link.provider_switch import ProviderSession


SID = 'b5cad55f-da89-4f4b-aa79-be150b8cc41f'
OTHER = '2f12a4f8-bbd7-4a86-a8a6-162123a2b0fa'


def lines(*records):
    return b''.join((json.dumps(row, ensure_ascii=False) + '\n').encode() for row in records)


def event(name, **fields):
    return dict(type='event_msg', payload=dict(type=name, **fields))


def response(kind, **fields):
    return dict(type='response_item', payload=dict(type=kind, **fields))


def dsh_event(kind, seq, **fields):
    return dict(type=kind, seq=seq, data=fields)


def texts(snapshot):
    return [(entry['role'], entry['text']) for entry in snapshot['turns']]


class TranscriptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / 'test 项目'
        self.root.mkdir()
        self.cwd = str(self.root)
        self.enterContext(patch.dict(os.environ, dict(CODEX_HOME=tmp.name, CLAUDE_CONFIG_DIR=tmp.name,
                                                     DSH_HOME=tmp.name)))

    def bind(self, runtime):
        self.provider = ProviderSession(None, self.root, runtime, 80, 24, None)
        self.addCleanup(self.provider.cleanup)
        self.provider.sid = SID
        self.provider.verified = True
        self.item = SimpleNamespace(provider=self.provider, resume_id=SID, identity=dict(runtime=runtime))

    def read(self, **options):
        from link.transcript import read_transcript
        return read_transcript(self.item, **options)

    def codex(self):
        self.bind('codex')
        self.provider.selection = dict(provider='chosen')
        self.file = self.home / 'sessions' / '2026/01/01' / f'rollout-2026-01-01T00-00-00-{SID}.jsonl'
        self.file.parent.mkdir(parents=True)
        self.db = sqlite3.connect(self.home / 'state_5.sqlite')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE threads (id, cwd, rollout_path, model_provider, archived)')
        self.db.execute('INSERT INTO threads VALUES (?, ?, ?, ?, 0)', (SID, self.cwd, str(self.file), 'chosen'))
        self.db.commit()
        self.header = dict(type='session_meta', payload=dict(id=SID, cwd=self.cwd))

    def claude(self):
        self.bind('claude')
        self.file = self.home / 'projects' / re.sub('[^A-Za-z0-9]', '-', self.cwd) / (SID + '.jsonl')
        self.file.parent.mkdir(parents=True)
        self.hook('SessionStart', transcript_path=str(self.file), cwd=self.cwd, source='startup')

    def hook(self, kind, **payload):
        payload.update(hook_event_name=kind, session_id=SID)
        subprocess.run([sys.executable, '-I', provider_hook.__file__, str(self.provider.folder)],
                       input=lines(payload), check=True)

    def claude_row(self, uid, role, content, **extra):
        return dict(type=role, uuid=uid, cwd=self.cwd, sessionId=SID,
                    message=dict(role=role, content=content), **extra)

    def dsh(self):
        self.bind('dsh')
        slug = re.sub(r'[/\\:]+', '-', self.cwd).lstrip('-')
        slug = slug.replace(' ', '~0020').replace('项目', '~9879~76EE')
        self.file = self.home / 'sessions' / f'--{slug}--' / SID / 'session.v4.jsonl'
        self.file.parent.mkdir(parents=True)
        self.header = dict(type='session', version=4, cwd=self.cwd, id=SID, delegationDepth=0)

    def test_wait_until_verified_and_file_ready(self):
        self.codex()
        self.assertEqual(self.read()['status'], 'waiting')
        self.file.write_bytes(lines(self.header, event('user_message', message='secret')))
        self.provider.verified = False
        self.assertNotIn('secret', repr(self.read()))
        self.provider.verified = True
        self.item.resume_id = OTHER
        self.assertNotIn('secret', repr(self.read()))
        self.provider.sid = self.item.resume_id = '../bad'
        self.assertNotIn('secret', repr(self.read()))

    def test_utf8_append_truncate_rewrite_replace_and_generation(self):
        self.codex()
        first = lines(self.header, event('user_message', message='你好'))
        tail = lines(event('agent_message', message='  再见\n ▓▒ /usage\n'))
        split = tail.index('再'.encode()) + 1
        self.file.write_bytes(first + tail[:split])
        old = self.read()
        self.assertEqual((old['status'], old['sid'], texts(old)), ('ready', SID, [('user', '你好')]))
        self.assertNotIn('turns', self.read(version=old['version']))
        with self.file.open('ab') as handle:
            handle.write(tail[split:])
        new = self.read(version=old['version'])
        self.assertEqual(texts(new), [('user', '你好'), ('agent', '  再见\n ▓▒ /usage\n')])
        self.assertEqual(new['turns'][0]['id'], old['turns'][0]['id'])
        self.file.write_bytes(first)
        self.assertEqual(texts(self.read()), [('user', '你好')])
        self.file.write_bytes(lines(self.header, event('user_message', message='A' * 99)))
        self.assertEqual(texts(self.read()), [('user', 'A' * 99)])
        other = self.home / 'next'
        other.write_bytes(lines(self.header, event('user_message', message='B' * 99)))
        other.replace(self.file)
        last = self.read()
        self.assertEqual(texts(last), [('user', 'B' * 99)])
        self.provider.generation += 1
        self.assertNotEqual(self.read(version=last['version'])['version'], last['version'])

    def test_rewritten_file_same_size_and_timestamp_cannot_hide_new_records(self):
        self.codex()
        self.file.write_bytes(lines(self.header, event('user_message', message='old')))
        old = self.read()
        info = self.file.stat()
        self.file.write_bytes(lines(self.header, event('user_message', message='new')))
        os.utime(self.file, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertEqual(texts(self.read(version=old['version'])), [('user', 'new')])

    def test_more_uses_whole_turns_and_retains_identical_prompts(self):
        self.codex()
        rows = []
        for index in range(120):
            rows.extend([event('user_message', message='你好'), event('agent_message', message=str(index))])
        self.file.write_bytes(lines(self.header, *rows))
        page = self.read(limit=3)
        self.assertTrue(page['more'])
        self.assertEqual(texts(page), [('user', '你好'), ('agent', '118'), ('user', '你好'), ('agent', '119')])
        all_rows = self.read(limit=250, version=page['version'])
        self.assertEqual(len(set(row['id'] for row in all_rows['turns'])), 240)
        self.assertFalse(all_rows['more'])
        self.assertEqual(all_rows['turns'][-4:], page['turns'])

    def test_large_history_append_only_decodes_new_lines_then_expands(self):
        self.codex()
        history = [event('user_message', message=str(i)) for i in range(1500)]
        self.file.write_bytes(lines(self.header, *history))
        self.assertEqual(len(self.read()['turns']), 200)
        with self.file.open('ab') as stream:
            stream.write(lines(event('agent_message', message='latest')))
        with patch('link.transcript.json.loads', wraps=json.loads) as decode:
            page = self.read()
            self.assertEqual(texts(page)[-1], ('agent', 'latest'))
            self.assertLess(decode.call_count, 5)
        self.assertTrue(page['more'])
        self.assertEqual(len(self.read(limit=1800)['turns']), 1501)

    def test_claude_fork_from_evicted_prompt_replaces_entire_old_branch(self):
        self.claude()
        with self.file.open('wb') as stream:
            for i in range(700):
                role = 'assistant' if i % 2 else 'user'
                stream.write(lines(self.claude_row(str(i), role, str(i), parentUuid=str(i - 1) if i else None)))
        first = self.read()
        self.assertTrue(first['more'])
        with self.file.open('ab') as stream:
            stream.write(lines(self.claude_row('new', 'assistant', 'new answer', parentUuid='0')))
        for limit in (200, 1000):
            page = self.read(limit=limit, version=first['version'])
            self.assertEqual(len(page['turns']), 2)
            self.assertEqual(texts(page), [('user', '0'), ('agent', 'new answer')])
            self.assertFalse(page['more'])
        with self.file.open('ab') as stream:
            stream.write(lines(self.claude_row('more', 'user', 'continue', parentUuid='new')))
        self.assertEqual(texts(self.read()), [('user', '0'), ('agent', 'new answer'), ('user', 'continue')])

    def test_claude_returns_to_an_inactive_branch_in_the_same_read(self):
        self.claude()
        row = self.claude_row
        self.file.write_bytes(lines(row('a', 'user', 'first'), row('b', 'assistant', 'reply', parentUuid='a'),
                                    row('c', 'user', 'second', parentUuid='b'),
                                    row('d', 'assistant', 'obsolete', parentUuid='c'),
                                    row('e', 'assistant', 'different branch', parentUuid='a'),
                                    row('f', 'assistant', 'correct', parentUuid='c')))
        self.assertEqual(texts(self.read()), [('user', 'first'), ('agent', 'reply'), ('user', 'second'),
                                              ('agent', 'correct')])

    def test_claude_returns_to_a_tool_result_after_an_intermediate_read(self):
        self.claude()
        row = self.claude_row
        call = dict(type='tool_use', id='r', name='Read', input='file')
        result = dict(type='tool_result', tool_use_id='r', content='content')
        self.file.write_bytes(lines(row('a', 'user', 'first'), row('b', 'assistant', [call], parentUuid='a'),
                                    row('c', 'user', [result], parentUuid='b'),
                                    row('d', 'assistant', 'obsolete', parentUuid='c'),
                                    row('e', 'assistant', 'temporary', parentUuid='b')))
        interim = self.read()
        self.assertEqual(texts(interim), [('user', 'first'), ('tool', 'file'), ('agent', 'temporary')])
        self.assertEqual(interim['turns'][1]['output'], '')
        with self.file.open('ab') as stream:
            stream.write(lines(row('f', 'assistant', 'correct', parentUuid='c')))
        page = self.read(version=interim['version'])
        self.assertEqual(texts(page), [('user', 'first'), ('tool', 'file'), ('agent', 'correct')])
        self.assertEqual(page['turns'][1]['output'], 'content')
        with self.file.open('ab') as stream:
            stream.write(lines(row('g', 'user', 'next', parentUuid='e')))
        self.assertEqual(texts(self.read()), texts(interim) + [('user', 'next')])

    def test_many_calls_in_one_turn_cannot_override_page_size(self):
        self.codex()
        self.file.write_bytes(lines(self.header, event('user_message', message='go'),
                                    *(response('function_call_output', call_id=str(i), output='done')
                                      for i in range(1025))))
        page = self.read()
        self.assertLessEqual(len(page['turns']), 200)
        self.assertEqual(page['turns'][-1]['call_id'], '1024')
        self.assertTrue(page['more'])
        self.assertIn('终端', page['reason'])
        full = self.read(limit=1200)
        self.assertEqual(len(full['turns']), 1026)
        self.assertFalse(full['more'])

    def test_tool_output_bytes_bound_cache_and_response_even_with_large_limit(self):
        self.codex()
        output = 'x' * 65536
        with self.file.open('wb') as stream:
            stream.write(lines(self.header, event('user_message', message='go')))
            for i in range(1025):
                stream.write(lines(response('function_call_output', call_id=str(i), output=output)))
        page = self.read(limit=5000)
        self.assertLess(sum(len(x.get('output', '')) for x in page['turns']), 2 * 1024**2)
        self.assertIn('终端', page['reason'])
        self.assertEqual(page['turns'][-1]['call_id'], '1024')
        self.assertFalse(page['more'])
        from link.transcript import _CACHES
        decoder = _CACHES[self.provider][1]['decoder']
        self.assertLess(sum(len(x.get('output', '')) for x in decoder.rows.values()), 4 * 1024**2)
        with self.file.open('ab') as stream:
            stream.write(lines(response('function_call_output', call_id='last', output='中' * 500000),
                               event('agent_message', message='done')))
        page = self.read()
        self.assertLess(len(json.dumps(page)), 2 * 1024**2)
        self.assertEqual(page['turns'][-1]['text'], 'done')
        self.assertIn('终端', page['turns'][-2]['text'])

    def test_invalid_or_other_thread_does_not_reuse_cache(self):
        self.codex()
        self.file.write_bytes(lines(self.header, event('user_message', message='hello')))
        snap = self.read()
        self.assertEqual(snap['status'], 'ready')
        with self.file.open('ab') as stream:
            stream.write(lines(event('agent_message', thread_id=OTHER, message='secret')))
        bad = self.read(version=snap['version'])
        self.assertEqual(bad['status'], 'unavailable')
        self.assertNotIn('secret', repr(bad))
        self.file.write_bytes(lines(self.header, event('user_message', message='next')))
        self.assertEqual(texts(self.read()), [('user', 'next')])

    def test_codex_does_not_merge_distinct_same_text_turns_or_expose_agent_instructions(self):
        self.codex()
        self.file.write_bytes(lines(
            self.header,
            response('message', role='user', content='# AGENTS.md instructions\n<INSTRUCTIONS>secret</INSTRUCTIONS>'),
            event('agent_message', turn_id='t1', message='hello'),
            response('message', turn_id='t2', role='assistant', content='hello'),
            response('reasoning', summary=[dict(type='summary_text', text='public')], content='hidden'),
            event('token_count', rate_limits=dict(primary=dict(resets_at=1793968290)))))
        snap = self.read()
        self.assertEqual(texts(snap), [('agent', 'hello'), ('agent', 'hello'), ('progress', 'public')])
        self.assertIn('resets_at', snap['usage'])

    def test_codex_interleaved_echoes_and_phase_aware_repetition(self):
        self.codex()
        self.file.write_bytes(lines(
            self.header, event('task_started', turn_id='one'),
            event('agent_message', message='A'), event('agent_message', message='B'),
            event('agent_message', message='A')))
        preview = self.read()
        with self.file.open('ab') as stream:
            stream.write(lines(response('message', role='assistant', content='A'),
                               response('message', role='assistant', content='B'),
                               response('message', role='assistant', content='A'),
                               event('agent_message', message='same', phase='commentary'),
                               response('message', role='assistant', content='same', phase='final_answer')))
        page = self.read(version=preview['version'])
        self.assertEqual(texts(page), [('agent', 'A'), ('agent', 'B'), ('agent', 'A'),
                                       ('progress', 'same'), ('agent', 'same')])
        self.assertEqual(page['turns'][:3], preview['turns'])

    def test_codex_an_unphased_echo_cannot_consume_a_later_exact_match(self):
        self.codex()
        for last_phase in ('commentary', 'final_answer'):
            with self.subTest(last_phase=last_phase):
                self.file.write_bytes(lines(
                    self.header, event('task_started', turn_id='t'),
                    event('agent_message', message='same', phase='commentary'),
                    event('agent_message', message='same', phase='final_answer'),
                    response('message', role='assistant', content='same')))
                initial = self.read()
                self.assertEqual(texts(initial), [('progress', 'same'), ('agent', 'same')])
                with self.file.open('ab') as stream:
                    stream.write(lines(response('message', role='assistant', content='same', phase=last_phase)))
                self.assertEqual(self.read()['turns'], initial['turns'])

    def test_codex_late_echo_cannot_reorder_or_reassign_a_phased_message(self):
        self.codex()
        self.file.write_bytes(lines(self.header, response('message', role='assistant', content='same'),
                                    event('agent_message', message='same', phase='commentary'),
                                    event('agent_message', message='same', phase='final_answer')))
        initial = self.read()
        self.assertEqual(texts(initial), [('progress', 'same'), ('agent', 'same')])
        with self.file.open('ab') as stream:
            stream.write(lines(response('message', role='assistant', phase='commentary', content='same')))
        self.assertEqual(self.read(version=initial['version'])['turns'], initial['turns'])

    def test_codex_unphased_records_leave_room_for_both_declared_phases(self):
        self.codex()
        self.file.write_bytes(lines(self.header, event('agent_message', message='same', phase='commentary'),
                                    response('message', role='assistant', content='same')))
        first = self.read()
        self.assertEqual(texts(first), [('progress', 'same')])
        with self.file.open('ab') as stream:
            stream.write(lines(event('agent_message', message='same')))
        self.assertEqual(texts(self.read()), [('progress', 'same'), ('agent', 'same')])
        with self.file.open('ab') as stream:
            stream.write(lines(response('message', role='assistant', content='same', phase='final_answer')))
        final = self.read()
        self.assertEqual(texts(final), [('progress', 'same'), ('agent', 'same')])
        self.assertEqual(first['turns'][0], final['turns'][0])

    def test_codex_paired_messages_follow_declared_phase_order_in_all_arrival_orders(self):
        self.codex()
        messages = [
            event('agent_message', message='same', phase='commentary'),
            event('agent_message', message='same'),
            response('message', role='assistant', content='same'),
            response('message', role='assistant', content='same', phase='final_answer'),
        ]
        for order in permutations(range(4)):
            with self.subTest(order=order):
                self.file.write_bytes(lines(self.header, *(messages[i] for i in order)))
                wanted = ['progress', 'agent'] if order.index(0) < order.index(3) else ['agent', 'progress']
                self.assertEqual([row['role'] for row in self.read()['turns']], wanted)

    def test_codex_phase_with_native_id_keeps_its_place_after_a_tool(self):
        self.codex()
        call = response('function_call', call_id='c', name='run', arguments='dir')
        progress = event('agent_message', id='p', phase='commentary', message='working')
        self.file.write_bytes(lines(self.header, call, progress))
        expected = self.read()['turns']
        self.file.write_bytes(lines(self.header, response('message', id='p', role='assistant', content='working'),
                                    call, progress))
        self.assertEqual(self.read()['turns'], expected)

    def test_codex_echo_with_id_leaves_anonymous_echo_for_another_id(self):
        self.codex()
        for progress, answer, echo in (('commentary', 'final_answer', ''),
                                       ('commentary', 'commentary', 'commentary'), ('', '', '')):
            with self.subTest(progress=progress, answer=answer, echo=echo):
                self.file.write_bytes(lines(
                    self.header, event('agent_message', message='same', phase=progress),
                    event('agent_message', message='same', phase=answer, id='f'),
                    response('message', role='assistant', content='same', phase=echo)))
                initial = self.read()
                self.assertEqual(len(initial['turns']), 2)
                with self.file.open('ab') as stream:
                    stream.write(lines(response('message', role='assistant', content='same', phase=echo, id='p')))
                self.assertEqual(self.read(version=initial['version'])['turns'], initial['turns'])

    def test_codex_anonymous_phase_pair_can_match_two_different_unphased_ids(self):
        self.codex()
        self.file.write_bytes(lines(
            self.header, event('agent_message', message='same', phase='commentary'),
            response('message', role='assistant', content='same', phase='commentary'),
            event('agent_message', message='same', id='a'),
            response('message', role='assistant', content='same', id='b')))
        self.assertEqual(texts(self.read()), [('progress', 'same'), ('progress', 'same')])

    def test_codex_anonymous_echo_preserves_an_already_paired_progress(self):
        self.codex()
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                def message(other=False, **fields):
                    if other == reverse:
                        return event('agent_message', message='same', **fields)
                    return response('message', role='assistant', content='same', **fields)

                self.file.write_bytes(lines(self.header, message(), message(id='a'), message(phase='commentary')))
                initial = self.read()
                self.assertEqual(texts(initial), [('agent', 'same'), ('agent', 'same'), ('progress', 'same')])
                with self.file.open('ab') as stream:
                    stream.write(lines(message(True, id='b'), message(True, phase='commentary')))
                self.assertEqual(self.read(version=initial['version'])['turns'], initial['turns'])

    def test_codex_split_needed_when_another_phase_requires_the_anonymous_echo(self):
        self.codex()
        self.file.write_bytes(lines(
            self.header, event('agent_message', message='same', id='a'),
            event('agent_message', message='same', phase='commentary'),
            event('agent_message', message='same', phase='final_answer', id='f'),
            response('message', role='assistant', content='same', id='b'),
            response('message', role='assistant', content='same', phase='commentary'),
            response('message', role='assistant', content='same')))
        self.assertEqual(texts(self.read()), [('progress', 'same'), ('agent', 'same'), ('progress', 'same')])

    def test_codex_echoes_do_not_reduce_visible_page_capacity(self):
        self.codex()
        with self.file.open('wb') as stream:
            stream.write(lines(self.header))
            for i in range(100):
                stream.write(lines(event('task_started', turn_id=str(i)),
                                   event('user_message', message='question'),
                                   response('message', role='user', content='question'),
                                   response('message', role='assistant', content=str(i)),
                                   event('agent_message', message=str(i))))
        page = self.read()
        self.assertEqual(len(page['turns']), 200)
        self.assertEqual(texts(page), [row for i in range(100) for row in (('user', 'question'), ('agent', str(i)))])
        self.assertFalse(page['more'])

    def test_codex_pairs_oversized_echoes_before_display_truncation(self):
        self.codex()
        text = 'x' * (256 * 1024)
        for first, second in ((event('agent_message', message=text),
                               response('message', role='assistant', content=text)),
                              (response('message', role='assistant', content=text),
                               event('agent_message', message=text))):
            self.file.write_bytes(lines(self.header, first, second))
            result = self.read()
            self.assertEqual(len(result['turns']), 1)
            self.assertEqual(result['turns'][0]['state'], 'truncated')
            with self.file.open('ab') as stream:
                stream.write(lines(event('agent_message', message=text),
                                   response('message', role='assistant', content='different' + text)))
            self.assertEqual(len(self.read()['turns']), 3)

    def test_codex_message_ids_prevent_cross_pairing_and_permit_final_updates(self):
        self.codex()
        self.file.write_bytes(lines(
            self.header, event('task_started', turn_id='one'),
            response('message', id='a', role='assistant', content='equal'),
            event('agent_message', id='b', message='equal'),
            event('agent_message', id='c', message='partial'),
            response('message', id='c', role='assistant', content='final'),
            event('agent_message', message='progress'),
            response('message', role='assistant', content='progress', phase='commentary'),
            event('agent_message', id='d', message='same', phase='commentary'),
            response('message', id='d', role='assistant', content='same', phase='final_answer')))
        self.assertEqual(texts(self.read()), [('agent', 'equal'), ('agent', 'equal'), ('agent', 'final'),
                                              ('progress', 'progress'), ('progress', 'same'), ('agent', 'same')])

    def test_codex_checks_database_and_metadata_before_showing_message(self):
        self.codex()
        content = event('agent_message', message='secret')
        for bad in (dict(id=OTHER), dict(cwd=str(self.home)), dict(source={'subagent': {}})):
            self.file.write_bytes(lines(dict(self.header, payload={**self.header['payload'], **bad}), content))
            self.assertEqual(self.read()['status'], 'unavailable')
        self.file.write_bytes(lines(self.header, content))
        for column, value in [('archived', 1), ('cwd', str(self.home)), ('model_provider', 'other'),
                              ('rollout_path', str(self.home / self.file.name))]:
            with self.subTest(column=column):
                saved = self.db.execute(f'SELECT {column} FROM threads').fetchone()[0]
                self.db.execute(f'UPDATE threads SET {column}=?', (value,))
                self.db.commit()
                if column == 'rollout_path':
                    shutil.copyfile(self.file, value)
                snap = self.read()
                self.assertEqual(snap['status'], 'unavailable')
                self.assertNotIn('secret', repr(snap))
                self.db.execute(f'UPDATE threads SET {column}=?', (saved,))
                self.db.commit()

    def test_hard_link_to_unapproved_file_is_rejected(self):
        self.codex()
        source = self.home / 'outside'
        source.write_bytes(lines(self.header, event('user_message', message='secret')))
        os.link(source, self.file)
        self.assertEqual(self.read()['status'], 'unavailable')

    @unittest.skipUnless(os.name == 'nt', 'Windows 原生长路径')
    def test_codex_windows_namespaced_paths(self):
        self.codex()
        prefix = '\\\\?\\'
        self.db.execute('UPDATE threads SET cwd=?, rollout_path=?', (prefix + self.cwd, prefix + str(self.file)))
        self.db.commit()
        self.header['payload']['cwd'] = prefix + self.cwd
        self.file.write_bytes(lines(self.header, event('user_message', message='hi')))
        self.assertEqual(texts(self.read()), [('user', 'hi')])

    def test_unknown_claude_format_is_reported_and_recoverable(self):
        self.claude()
        self.file.write_bytes(lines(dict(type='unknown-format', content='secret')))
        self.assertEqual(self.read()['status'], 'unavailable')
        self.file.write_bytes(lines(self.claude_row('u', 'user', 'hi')))
        self.assertEqual(texts(self.read()), [('user', 'hi')])

    def test_codex_dual_records_tools_abort_and_usage(self):
        self.codex()
        self.file.write_bytes(lines(
            self.header,
            event('task_started', turn_id='t'),
            dict(type='turn_context', payload=dict(model='m', cwd=self.cwd)),
            response('message', role='user', content=[dict(type='input_text', text='<skill>injected</skill>')]),
            response('message', role='user', content=[dict(type='input_text', text='你好')]),
            event('user_message', message='你好'),
            event('agent_message', message='working', phase='commentary'),
            response('message', role='assistant', phase='commentary', content='working'),
            response('function_call', name='exec_command', arguments='ls', call_id='a'),
            response('custom_tool_call', name='apply_patch', input='@@\n-bad\n+ok', call_id='b'),
            response('custom_tool_call_output', output='changed', call_id='b'),
            event('exec_command_end', call_id='a', cwd=self.cwd, exit_code=2, aggregated_output='failed',
                  duration=dict(secs=1, nanos=3000000)),
            response('function_call_output', output='failed', call_id='a'),
            response('message', role='assistant', content='partial'),
            event('agent_message', message='partial'),
            event('token_count', info=dict(last_token_usage=dict(input_tokens=26, output_tokens=4, total_tokens=30),
                                           model_context_window=1000)),
            event('turn_aborted', turn_id='t')))
        snap = self.read()
        self.assertEqual([x['role'] for x in snap['turns']], ['user', 'progress', 'tool', 'tool', 'agent', 'status'])
        first, second = snap['turns'][2:4]
        self.assertEqual((first['output'], first['exit_code'], first['duration_ms']), ('failed', 2, 1003))
        self.assertEqual((second['patch'], second['output']), ('@@\n-bad\n+ok', 'changed'))
        self.assertEqual(snap['turns'][-1]['state'], 'interrupted')
        self.assertEqual(snap['usage'], dict(model='m', input_tokens=26, output_tokens=4, context_tokens=30,
                                             context_window=1000))

    def test_codex_paginated_replayed_ids_and_latest_completed_item(self):
        self.codex()
        self.header['payload']['history_mode'] = 'paginated'
        def completed(kind, uid, **fields):
            return event('item_completed', thread_id=SID, turn_id='t', item=dict(type=kind, id=uid, **fields))
        user = completed('UserMessage', 'u1', content=[dict(type='text', text='你好')])
        self.file.write_bytes(lines(
            self.header, response('message', role='user', content='internal'), user, user,
            completed('AgentMessage', 'a', content=[dict(type='Text', text='first')]),
            completed('AgentMessage', 'a', content=[dict(type='Text', text='final')]),
            completed('CommandExecution', 'e', command=['ls'], cwd=self.cwd, exit_code=1,
                      aggregated_output='oops', duration_ms=50),
            completed('FileChange', 'p', changes={'a.py': dict(type='update', unified_diff='@@\n-a\n+b')})))
        snap = self.read()
        self.assertEqual(texts(snap)[:2], [('user', '你好'), ('agent', 'final')])
        self.assertEqual(snap['turns'][2]['output'], 'oops')
        self.assertIn('-a\n+b', snap['turns'][3]['patch'])

    def test_explicit_codex_reroute_plan_and_compaction_are_not_answers(self):
        self.codex()
        self.file.write_bytes(lines(
            self.header, event('task_started', turn_id='t'),
            dict(type='turn_context', payload=dict(model='original')),
            event('model_reroute', from_model='original', to_model='selected'),
            response('function_call', name='update_plan', call_id='one',
                     arguments=json.dumps(dict(plan=[dict(step='check', status='in_progress')]))),
            response('function_call', name='update_plan', call_id='two',
                     arguments=json.dumps(dict(plan=[dict(step='check', status='completed'),
                                                    dict(step='verify', status='pending')]))),
            dict(type='compacted', payload=dict(message='summary')),
            event('context_compacted', turn_id='t'),
            event('item_completed', item=dict(type='ContextCompaction', id='same')),
            event('agent_message', message='model_reroute to another model')))
        snap = self.read()
        self.assertEqual(snap['usage']['model'], 'selected')
        status = [row for row in snap['turns'] if row['role'] == 'status']
        self.assertEqual([row['state'] for row in status], ['model_rerouted', 'compacted'])
        self.assertEqual([row['text'] for row in snap['turns'] if row['role'] == 'progress'],
                         ['- [x] check\n- [ ] verify'])
        self.assertEqual(snap['turns'][-1]['text'], 'model_reroute to another model')

    def test_claude_todo_and_dsh_public_snapshots(self):
        self.claude()
        todos = [dict(content='one', status='completed'), dict(content='two', status='in_progress')]
        self.file.write_bytes(lines(self.claude_row('tool', 'assistant', [
            dict(type='tool_use', id='c', name='TodoWrite', input=dict(todos=todos))])))
        plans = [entry for entry in self.read()['turns'] if entry['role'] == 'progress']
        self.assertEqual(len(plans), 1)
        self.assertIn('- [x] one', plans[0]['text'])
        self.dsh()
        self.file.write_bytes(lines(
            self.header, dsh_event('todo/write', 0, todos=todos),
            dsh_event('todo/write', 1, todos=[dict(content='two', status='completed')]),
            dsh_event('compaction/start', 2, compactionId='x'),
            dsh_event('compaction/end', 3, compactionId='x')))
        turns = self.read()['turns']
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0]['text'], '- [x] two')
        self.assertEqual(turns[1]['state'], 'compacted')

    def test_claude_hook_clamps_path_and_no_body_saved(self):
        self.claude()
        self.hook('UserPromptSubmit', prompt='secret', transcript_path=str(self.file), cwd=self.cwd)
        record = self.provider.report()
        self.assertEqual(record.get('transcript_path'), str(self.file))
        self.assertNotIn('secret', repr(record))
        for bad in (self.home / self.file.name, self.file.with_name(OTHER + '.jsonl')):
            self.hook('SessionStart', transcript_path=str(bad), cwd=self.cwd)
            self.assertNotIn('transcript_path', self.provider.report())

    def test_claude_synthetic_sidechain_tool_result_and_paste(self):
        self.claude()
        row = self.claude_row
        prompt = '<pasted_content id="a">\n  ❯ /usage\n\n</pasted_content id="a">'
        self.file.write_bytes(lines(
            dict(type='file-history-snapshot'), row('u', 'user', prompt),
            row('m', 'user', 'injected', isMeta=True),
            row('n', 'user', '<system-reminder>reminder</system-reminder>'),
            row('a', 'assistant', 'sidechain', isSidechain=True),
            row('b', 'assistant', [dict(type='text', text='start'), dict(type='thinking', thinking='hidden'),
                                   dict(type='tool_use', name='Edit', id='edit', input={'file_path': 'a.py',
                                        'old_string': 'one', 'new_string': 'two'})]),
            row('tool', 'user', [dict(type='tool_result', tool_use_id='edit', content='done')], isMeta=True),
            row('end', 'assistant', '  ❯ Settings dialog dismissed\n')))
        snap = self.read()
        self.assertEqual(texts(snap)[:2], [('user', '  ❯ /usage\n'), ('agent', 'start')])
        self.assertEqual(len(snap['turns']), 4)
        self.assertEqual(snap['turns'][2]['output'], 'done')
        self.assertIn('-one\n+two', snap['turns'][2]['patch'])
        self.assertEqual(snap['turns'][3]['text'], '  ❯ Settings dialog dismissed\n')

    def test_claude_manual_command_and_combined_text_blocks(self):
        self.claude()
        row = self.claude_row
        self.file.write_bytes(lines(
            row('cmd', 'user', '<command-name>/usage</command-name>\n<command-message>usage</command-message>'),
            row('prompt', 'user', [dict(type='text', text='normal'), dict(type='text', text='paste')]),
            row('bash', 'user', '<bash-input>dir</bash-input>'),
            row('closed', 'user', '<local-command-stdout>Settings dialog dismissed</local-command-stdout>'),
            row('answer', 'assistant', 'About <command-name>/usage</command-name>')))
        self.assertEqual(texts(self.read()), [('user', '/usage'), ('user', 'normal\npaste'), ('user', '!dir'),
                                              ('status', 'Settings dialog dismissed'),
                                              ('agent', 'About <command-name>/usage</command-name>')])

    def test_claude_updates_identified_stream_blocks_and_keeps_tool_order(self):
        self.claude()
        def assistant(uid, index, text):
            row = self.claude_row(uid, 'assistant', [dict(type='text', index=index, text=text)])
            row['message']['id'] = 'message'
            return row
        self.file.write_bytes(lines(
            assistant('first', 0, 'par'), assistant('updated', 0, 'partial'),
            self.claude_row('tool', 'assistant', [dict(type='tool_use', id='call', name='Read')]),
            assistant('final', 1, 'final')))
        self.assertEqual(texts(self.read()), [('agent', 'partial'), ('tool', ''), ('agent', 'final')])

    def test_claude_distinguishes_unmatched_and_failed_tools(self):
        self.claude()
        self.file.write_bytes(lines(
            self.claude_row('tool', 'assistant', [dict(type='tool_use', id='a', name='Read'),
                                                 dict(type='tool_use', id='b', name='Read')]),
            self.claude_row('result', 'user', [dict(type='tool_result', tool_use_id='b',
                                                  is_error=True, content='denied')])))
        first, second = self.read()['turns']
        self.assertFalse(first.get('status'))
        self.assertEqual(second['output'], 'denied')
        self.assertIsInstance(second['error'], str)

    def test_claude_branch_resume_interrupt_compaction_and_invalid_record(self):
        self.claude()
        row = self.claude_row
        final = row('new', 'assistant', 'correct', parentUuid='u')
        self.file.write_bytes(lines(row('u', 'user', 'hi', parentUuid=None),
                                    row('old', 'assistant', 'old', parentUuid='u'), final, final,
                                    row('stop', 'user', 'stop', parentUuid='new', interruptedMessageId='new'),
                                    dict(type='system', uuid='b', subtype='compact_boundary', parentUuid=None),
                                    row('m', 'user', 'summary', isCompactSummary=True, parentUuid='b')))
        snap = self.read()
        self.assertEqual(texts(snap)[:2], [('user', 'hi'), ('agent', 'correct')])
        self.assertEqual([r.get('state') for r in snap['turns'][2:]], ['interrupted', 'compacted'])
        for key, value in [('sessionId', OTHER), ('cwd', str(self.home))]:
            self.file.write_bytes(lines({**final, key: value}))
            self.assertEqual(self.read()['status'], 'unavailable')

    def test_dsh_canonical_version_fork_subagent_and_bad_header(self):
        self.dsh()
        old = self.file.with_name('session.jsonl')
        old.write_bytes(lines(dict(self.header, version=0), dsh_event('user/message', 0, content='old')))
        self.assertEqual(texts(self.read()), [('user', 'old')])
        fork = dict(self.header, parentSession=OTHER, origin='rewind')
        self.file.write_bytes(lines(fork, dsh_event('user/message', 0, content='branch')))
        self.assertEqual(texts(self.read()), [('user', 'branch')])
        for bad in [dict(id=OTHER), dict(cwd=str(self.home)), dict(origin='subagent'),
                    dict(delegationDepth=1), dict(version=5)]:
            self.file.write_bytes(lines({**self.header, **bad}, dsh_event('user/message', 0, content='bad')))
            self.assertEqual(self.read()['status'], 'unavailable')
        self.file.unlink()
        self.file.with_name('session.v5.jsonl').write_bytes(lines(dict(self.header, version=5)))
        self.assertEqual(self.read()['status'], 'unavailable')

    def test_dsh_zstd_multi_frame_partial_append_injections_and_usage(self):
        self.dsh()
        path = self.file.with_suffix('.jsonl.zstd')
        contexts = [dsh_event('user/message', i, content='context', source=dict(kind=kind))
                    for i, kind in enumerate(('runtime-context', 'skill', 'dsh-tui-recap'))]
        user = dsh_event('user/message', 3, id='u', content='hi', source=dict(kind='user'))
        answer = dsh_event('assistant/message', 4, message=dict(id='a', source=dict(provider='p', model='m'),
                            content=[dict(type='text', text='回答')]), usage=dict(inputTokens=14, outputTokens=2))
        prefix = zstd.compress(lines(self.header)) + zstd.compress(lines(*contexts, user))
        tail = zstd.compress(lines(answer, dsh_event('tool/call', 5, name='run', callId='c', arguments='args'),
                                   dsh_event('tool/result', 6, message=dict(toolCallId='c', content='bad', isError=True))))
        path.write_bytes(prefix + tail[:-1])
        self.assertEqual(texts(self.read()), [('user', 'hi')])
        with path.open('ab') as handle:
            handle.write(tail[-1:])
        snap = self.read()
        self.assertEqual(texts(snap), [('user', 'hi'), ('agent', '回答'), ('tool', 'args')])
        self.assertEqual(snap['usage'], dict(model='m', input_tokens=14, output_tokens=2))
        self.assertEqual(snap['turns'][2]['output'], 'bad')
        self.assertTrue(snap['turns'][2]['error'])

    def test_dsh_tool_failure_and_interrupted_partial_answer(self):
        self.dsh()
        self.file.write_bytes(lines(
            self.header, dsh_event('user/message', 0, content='go'),
            dsh_event('tool/call', 1, callId='c', name='apply_patch', arguments='{"input":"@@\\n-a\\n+b"}'),
            dsh_event('tool/result', 2, message=dict(toolCallId='c', content='bad', isError=True),
                      error=dict(reason='read only')),
            dsh_event('assistant/message', 3, turn=1, step=1, message=dict(content='partial'), interrupted=True),
            dsh_event('turn/end', 4, turn=1, reason=dict(kind='aborted'))))
        turns = self.read()['turns']
        self.assertEqual((turns[1]['patch'], turns[1]['error']), ('@@\n-a\n+b', 'read only'))
        self.assertEqual(turns[2]['text'], 'partial')
        self.assertEqual(turns[3]['state'], 'interrupted')
        self.assertEqual(len(turns), 4)

    def test_new_human_turn_clears_previous_token_counts(self):
        self.dsh()
        self.file.write_bytes(lines(
            self.header, dsh_event('user/message', 0, content='one'),
            dsh_event('assistant/message', 1, message=dict(content='reply'), usage=dict(inputTokens=5)),
            dsh_event('user/message', 2, content='two')))
        self.assertNotIn('input_tokens', self.read()['usage'])
        self.claude()
        first = self.claude_row('one', 'assistant', 'reply')
        first['message']['usage'] = dict(input_tokens=3)
        self.file.write_bytes(lines(first, self.claude_row('two', 'user', 'new')))
        self.assertNotIn('input_tokens', self.read()['usage'])

    def test_dsh_header_version_and_frame_integrity(self):
        self.dsh()
        self.file.write_bytes(lines(dict(self.header, version=3), dsh_event('user/message', 0, content='secret')))
        self.assertEqual(self.read()['status'], 'unavailable')
        self.file.unlink()
        path = self.file.with_suffix('.jsonl.zstd')
        path.write_bytes(zstd.compress(lines(self.header)) + b'bad frame')
        self.assertEqual(self.read()['status'], 'unavailable')

    def test_malformed_or_unreadable_file_does_not_leak_paths_and_recovers(self):
        self.dsh()
        self.file.write_bytes(b'bad json\n')
        failed = self.read()
        self.assertEqual(failed['status'], 'unavailable')
        self.assertNotIn(str(self.home), repr(failed))
        self.file.write_bytes(lines(self.header, dsh_event('user/message', 0, content='recovered')))
        with patch.object(Path, 'open', side_effect=PermissionError):
            self.assertEqual(self.read()['status'], 'unavailable')
        self.assertEqual(texts(self.read()), [('user', 'recovered')])

    def test_read_history_matches_bound_session_and_rejects_other_id(self):
        from link.transcript import read_history
        for mode in ('claude', 'dsh'):
            with self.subTest(mode=mode):
                if mode == 'claude':
                    self.claude()
                    self.file.write_bytes(lines(self.claude_row('u', 'user', 'hi')))
                else:
                    self.dsh()
                    self.file.write_bytes(lines(self.header, dsh_event('user/message', 0, content='hi')))
                self.assertEqual(texts(read_history(mode, self.root, SID)), [('user', 'hi')])
                self.assertNotEqual(read_history(mode, self.root, OTHER)['status'], 'ready')

    @unittest.skipUnless(shutil.which('node'), '未安装 Node')
    def test_live_plugin_accepts_fork_rejects_other_agent_and_removes_preview(self):
        self.dsh()
        self.file.write_bytes(lines(self.header, dsh_event('user/message', 0, content='hi')))
        script = """
import {pathToFileURL} from 'node:url'
import {createInterface} from 'node:readline'
const [path, folder, id] = process.argv.slice(1)
const {apply} = await import(pathToFileURL(path))
const events = {}
apply({on: (name, fn) => { events[name] = fn }, llm:{listProviders: () => []}}, {folder})
const agent = {session:{id,header:{id,parentSession:'other',origin:'rewind'}}, status:'running'}
await events['agent/created']({agent, source:'resume'})
const send = (frame, who=agent) => events['agent/assistant-stream']?.({agent:who, frame:{attemptId:id+':1',...frame}})
send({type:'start', turn:1, step:0, revision:1})
send({type:'chunk', index:0, revision:2, chunk:{type:'reasoning-delta',index:0,text:'hidden'}})
send({type:'chunk', index:1, revision:3, chunk:{type:'text-delta',index:1,text:'private'}}, {})
send({type:'chunk', index:1, revision:3, chunk:{type:'text-delta',index:1,text:'verified'}})
await new Promise(resolve => setTimeout(resolve, 250))
console.log('ready')
for await (const line of createInterface({input:process.stdin})) {
  if (line === 'commit') {
    send({type:'end', index:2, revision:4, outcome:{kind:'committed', eventType:'assistant/message', seq:1}})
    agent.status = 'idle'
    events['agent/status']({agent})
  } else if (line === 'retry') {
    send({type:'start', turn:2, step:0, revision:5})
    send({type:'chunk',index:0, revision:6, chunk:{type:'text-delta',index:0,text:'retrying'}})
    await new Promise(resolve => setTimeout(resolve, 150))
  } else if (line === 'fail') {
    send({type:'end', index:1, revision:7, outcome:{kind:'committed', eventType:'assistant/attempt', seq:2}})
  } else {
    events.dispose()
    break
  }
  console.log('done')
}
"""
        with subprocess.Popen(['node', '--input-type=module', '-e', script, str(dsh_provider.PLUGIN),
                               str(self.provider.folder), SID], cwd=self.home, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as host:
            def command(name):
                host.stdin.write(name + '\n')
                host.stdin.flush()
                self.assertEqual(host.stdout.readline().strip(), 'done')
            try:
                self.assertEqual(host.stdout.readline().strip(), 'ready')
                self.assertEqual(self.provider.report().get('session_id'), SID)
                self.assertNotIn('verified', repr(self.provider.report()))
                snap = self.read()
                self.assertEqual(texts(snap), [('user', 'hi'), ('agent', 'verified')])
                self.assertEqual(snap['turns'][-1]['state'], 'streaming')
                command('commit')
                self.assertEqual(texts(self.read()), texts(snap))
                with self.file.open('ab') as handle:
                    handle.write(lines(dsh_event('assistant/message', 1, turn=1, step=0,
                                                 message=dict(content='verified!'))))
                final = self.read()
                self.assertEqual(texts(final), [('user', 'hi'), ('agent', 'verified!')])
                self.assertEqual(snap['turns'][-1]['id'], final['turns'][-1]['id'])
                command('retry')
                self.assertEqual(texts(self.read())[-1], ('agent', 'retrying'))
                command('fail')
                self.assertEqual(texts(self.read()), texts(final))
            finally:
                host.communicate('done\n', timeout=5)
        self.assertFalse((self.provider.folder / 'preview.json').exists())
