"""仅使用临时原生目录，检验记录的归属、增量读取和消息展示。"""
import json
from itertools import permutations
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from backports import zstd
from link import desktop_observer as observer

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


class DesktopFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / 'test 项目'
        self.root.mkdir()
        self.cwd = str(self.root)
        self.enterContext(patch.dict(os.environ, dict(CODEX_HOME=tmp.name, DSH_HOME=tmp.name,
                                                     ZCODE_HOME=tmp.name)))

    def read(self, limit=200):
        if not hasattr(self, 'cache'):
            self.cache = {}
        sid = SID if self.header['type'] == 'session_meta' else 'session-' + SID
        runtime = 'codex' if sid == SID else 'dsh'
        return observer.read_session(dict(runtime=runtime, home=str(self.home), root=self.cwd, sid=sid),
                                     self.cache, limit)

    def codex(self):
        self.file = self.home / 'sessions' / '2026/01/01' / f'rollout-2026-01-01T00-00-00-{SID}.jsonl'
        self.file.parent.mkdir(parents=True)
        self.db = sqlite3.connect(self.home / 'state_5.sqlite')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE threads (id, cwd, rollout_path, originator, archived)')
        self.db.execute('INSERT INTO threads VALUES (?, ?, ?, ?, 0)', (SID, self.cwd, str(self.file), 'Codex Desktop'))
        self.db.commit()
        self.header = dict(type='session_meta', payload=dict(id=SID, cwd=self.cwd))

    def dsh(self):
        slug = re.sub(r'[/\\:]+', '-', self.cwd).lstrip('-')
        slug = slug.replace(' ', '~0020').replace('项目', '~9879~76EE')
        self.file = self.home / 'sessions' / f'--{slug}--' / ('session-' + SID) / 'session.v4.jsonl.zstd'
        self.file.parent.mkdir(parents=True)
        self.header = dict(type='session', version=4, cwd=self.cwd, id='session-' + SID, delegationDepth=0)


class TranscriptTest(DesktopFiles):
    def test_dsh_title_events_do_not_change_transcript(self):
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header, dsh_event('user/message', 1, content='hi'))))
        version = self.read()['version']
        for seq, title, expected in [(3, '标题', '标题'), (5, '', None), (4, '旧名', None)]:
            with self.file.open('ab') as stream:
                stream.write(zstd.compress(lines(dsh_event('session/title', seq, title=title))))
            result = self.read()
            self.assertEqual(result['native_title'], expected)
            self.assertEqual(result['version'], version)
            self.assertEqual((result['inputs'], result['replies']), (1, 0))
            self.assertEqual(texts(result), [('user', 'hi')])

    def test_public_events_only(self):
        self.codex()
        self.file.write_bytes(lines(
            self.header, event('task_started'), event('user_message', message='hi'),
            response('message', role='user', content='# AGENTS.md instructions for secret'),
            response('reasoning', summary=[dict(type='summary_text', text='secret')]),
            response('function_call', name='shell', arguments='secret'),
            event('agent_message', phase='commentary', message='working'),
            event('plan_update', plan=[dict(step='check')]),
            event('agent_message', message='done'), event('task_complete')))
        result = self.read()
        self.assertEqual(texts(result), [('user', 'hi'), ('progress', 'working'),
                                         ('progress', '- [ ] check'), ('agent', 'done')])
        self.assertEqual((result['inputs'], result['replies'], result['task']), (1, 1, 'completed'))

    def test_frame_boundaries_and_truncation(self):
        self.dsh()
        prompt = lines(dsh_event('user/message', 1, content='hi'))
        start = zstd.compress(lines(self.header, dsh_event('turn/start', 0)) + prompt[:12])
        tail = zstd.compress(prompt[12:]) + zstd.compress(lines(
            dsh_event('assistant/message', 2, message=dict(id='a', content='part')),
            dsh_event('assistant/message', 3, message=dict(id='a', content='done')),
            dsh_event('tool/result', 4, message=dict(content='private')),
            dsh_event('turn/end', 5, reason=dict(kind='aborted'))))
        self.file.write_bytes(start + tail[:-1])
        first = self.read()
        self.assertEqual(texts(first), [('user', 'hi')])
        self.assertEqual(first['task'], 'running')
        with self.file.open('ab') as stream:
            stream.write(tail[-1:])
        result = self.read()
        self.assertEqual(texts(result), [('user', 'hi'), ('agent', 'done')])
        self.assertEqual((result['task'], result['replies']), ('interrupted', 1))
        self.assertEqual(result['cursor']['offset'], self.file.stat().st_size)
        self.file.write_bytes(zstd.compress(lines(self.header)))
        self.assertEqual(self.read()['inputs'], 0)

    def test_count_independent_of_page_and_partial_line(self):
        self.codex()
        data = lines(self.header, *(event('agent_message', message=str(i)) for i in range(600)))
        self.file.write_bytes(data[:-1])
        self.assertEqual(self.read(2)['replies'], 599)
        with self.file.open('ab') as stream:
            stream.write(data[-1:])
        page = self.read(2)
        self.assertEqual(page['replies'], 600)
        self.assertEqual(texts(page), [('agent', '598'), ('agent', '599')])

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
        page = self.read()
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
        self.assertEqual(self.read()['turns'], initial['turns'])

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
                self.assertEqual(self.read()['turns'], initial['turns'])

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
                self.assertEqual(self.read()['turns'], initial['turns'])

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
        self.assertEqual((page['inputs'], page['replies']), (100, 100))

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
        self.assertEqual(len(snap['turns']), 2)

    def test_distinct_turns_and_expired_echoes(self):
        self.codex()
        records = [self.header, event('agent_message', turn_id='one', message='same'),
                   response('message', turn_id='two', role='assistant', content='same')]
        for index in range(2500):
            records.extend([event('agent_message', message=str(index)),
                            response('message', role='assistant', content=str(index))])
        self.file.write_bytes(lines(self.header, event('user_message', message='first'), *records[1:]))
        self.assertEqual(self.read(2)['replies'], 2502)

    def test_paginated_replay_after_eviction(self):
        self.codex()
        self.header['payload']['history_mode'] = 'paginated'
        records = [event('item_completed', item=dict(type='AgentMessage', id=str(i), content='text'))
                   for i in range(5010)]
        self.file.write_bytes(lines(self.header, *records, records[0]))
        self.assertEqual(self.read(2)['replies'], 5010)

    def test_middle_rewritten_before_append(self):
        self.codex()
        start = lines(self.header, event('user_message', message='x' * 1000))
        end = lines(event('agent_message', message='y' * 2000))
        self.file.write_bytes(start + lines(event('user_message', message='old!!')) + end)
        self.assertEqual(self.read()['inputs'], 2)
        with self.file.open('r+b') as stream:
            stream.seek(len(start))
            stream.write(lines(event('agent_message', message='new!')) + end + lines(event('turn_aborted')))
        result = self.read()
        self.assertEqual(texts(result)[1], ('agent', 'new!'))
        self.assertEqual((result['inputs'], result['replies']), (1, 2))

    def test_unchanged_and_appended_lines(self):
        self.codex()
        self.file.write_bytes(lines(self.header, event('user_message', message='hi')))
        self.assertEqual(self.read()['task'], 'unknown')
        with patch('link.transcript.json.loads', wraps=json.loads) as loads:
            with patch('link.transcript._extend_digest') as digest:
                self.read()
                digest.assert_not_called()
            loads.assert_not_called()
            with self.file.open('ab') as stream:
                stream.write(lines(event('turn_aborted')))
            self.assertEqual(self.read()['task'], 'interrupted')
            self.assertEqual(loads.call_count, 1)

    def test_paired_echo_cannot_match_again_after_trim(self):
        self.codex()
        pair = lines(event('agent_message', message='same'),
                     response('message', role='assistant', content='same'))
        self.file.write_bytes(lines(self.header) + pair * 2500 + lines(event('user_message', message='next')))
        self.assertEqual(self.read()['replies'], 2500)
        with self.file.open('ab') as stream:
            stream.write(lines(response('message', role='assistant', content='same')))
        self.assertEqual(self.read()['replies'], 2501)

    def test_replay_beyond_digest_window(self):
        self.codex()
        self.header['payload']['history_mode'] = 'paginated'

        def item(index):
            return lines(event('item_completed', item=dict(type='AgentMessage', id=str(index), content='text')))

        with self.file.open('wb') as stream:
            stream.write(lines(self.header))
            stream.writelines(item(i) for i in range(72000))
        self.assertEqual(self.read()['replies'], 72000)
        with self.file.open('ab') as stream:
            stream.write(item(0))
        self.assertEqual(self.read()['replies'], 72000)

    def test_dsh_message_id_before_step(self):
        self.dsh()

        def answer(seq, uid, step, text):
            return dsh_event('assistant/message', seq, turn=1, step=step, message=dict(id=uid, content=text))

        self.file.write_bytes(zstd.compress(lines(
            self.header, answer(1, 'a', 0, 'partial'), answer(2, 'b', 0, 'second'),
            answer(3, 'a', 1, 'first'), answer(4, None, 2, 'part'), answer(5, None, 2, 'third'))))
        result = self.read()
        self.assertEqual(texts(result), [('agent', 'first'), ('agent', 'second'), ('agent', 'third')])
        self.assertEqual(result['replies'], 3)
