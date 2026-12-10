"""transfer 的测试：投递闸与暂存（设计文档 §5.5）、传送调度与专线（§5.6、§5.7）。"""
import contextlib
import hashlib
import io
import json
import os
import shlex
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from link import ask, blobs, cli, machines, ops, remote, transfer, wake
from link.ported import now, write_json
from link.router import BOUNCE_REASON, run_once
from link.store import Store

PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)
ZIP = b'PK\x03\x04' + bytes(17)          # 21 字节，zip 文件头


def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


class _XferTest(unittest.TestCase):
    """A、B 在本机；R 在对面 OFFICE-PC、Q 在另一台对面 OTHER-PC，都与 A 双向接着。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.store = Store(self.tmp)
        for name, machine in (('A', 'local'), ('B', 'local'), ('R', 'OFFICE-PC'), ('Q', 'OTHER-PC')):
            self.store.register(name, 'sid-' + name, machine, '')
        self.store.add_edge('A', 'R')
        self.store.add_edge('A', 'Q')
        self.store.add_edge('A', 'B')

    def put(self, data=PNG):
        """把一份文件直接放进本机（中心）的文件库。"""
        d = blobs.dir_of(self.store)
        d.mkdir(parents=True, exist_ok=True)
        (d / _sha_of(data)).write_bytes(data)
        return _sha_of(data)

    def entry(self, data=PNG, name='qr.png'):
        return {'sha': _sha_of(data), 'name': name, 'size': len(data), 'type': 'image/png'}

    def msg(self, sender='A', mid='m1', **extra):
        rec = {'id': mid, 'from': sender, 'body': '装好了', 'ts': 1.0, 'files': [self.entry()]}
        rec.update(extra)
        return rec

    def inbox(self, name):
        folder = self.store.inbox_dir(name)
        return sorted(p.name for p in folder.glob('*.json')) if folder.is_dir() else []

    def messages(self, name):
        folder = self.store.inbox_dir(name)
        return [json.loads(p.read_text(encoding='utf-8')) for p in sorted(folder.glob('*.json'))]

    def bounce_body(self, name, ref):
        [bounce] = [m for m in self.messages(name) if m['id'] == 'bounce-' + ref]
        return bounce['body']

    def ask_record(self, cap='扫码', ask_id='q1', sub='s1'):
        return {'id': sub, 'ask': ask_id, 'cap': cap, 'from': 'R', 'body': '帮我扫这个码', 'ts': now(),
                'to': 'A', 'answered': False, 'answer_id': None, 'answered_ts': None}


class TestGate(_XferTest):

    def test_message_without_files_goes_straight_to_the_inbox(self):
        self.assertTrue(transfer.deliver(self.store, 'B', {'id': 'm1', 'from': 'A', 'body': 'hi', 'ts': 1.0}))
        self.assertEqual(self.inbox('B'), ['m1.json'])
        self.assertFalse((self.tmp / 'holding').exists())

    def test_malformed_manifest_is_bounced_and_not_delivered(self):
        self.assertTrue(transfer.deliver(self.store, 'B', {'id': 'm1', 'from': 'A', 'body': 'x', 'ts': 1.0,
                                                            'files': 'junk'}))
        self.assertEqual(self.inbox('B'), [])
        self.assertEqual(self.bounce_body('A', 'm1'), '退回：附件信息不成形，无法投递（原消息编号 m1）')
        self.assertEqual(transfer.records(self.store), [])

    def test_files_on_this_machine_are_delivered_right_away(self):
        self.put()
        self.assertTrue(transfer.deliver(self.store, 'B', self.msg()))
        self.assertEqual(self.inbox('B'), ['m1.json'])

    def test_missing_file_with_a_local_sender_is_bounced_not_parked(self):
        # A、B 都在本机，中心却没有这份文件：谁都取不回来
        self.assertTrue(transfer.deliver(self.store, 'B', self.msg()))
        self.assertEqual(self.inbox('B'), [])
        self.assertEqual(self.bounce_body('A', 'm1'),
                         '退回：附件没能取回：发件人那台电脑的文件库里已经没有它（原消息编号 m1）')
        self.assertEqual(transfer.records(self.store), [])

    def test_sender_and_target_on_the_same_remote_machine_need_no_transfer(self):
        self.store.register('R2', 'sid-R2', 'OFFICE-PC', '')
        self.store.add_edge('R', 'R2')
        self.assertTrue(transfer.deliver(self.store, 'R2', self.msg(sender='R')))
        self.assertEqual(self.inbox('R2'), ['m1.json'])
        self.assertEqual(transfer.records(self.store), [])

    def test_remote_sender_to_local_target_is_parked_until_the_blob_lands(self):
        self.assertFalse(transfer.deliver(self.store, 'A', self.msg(sender='R')))
        self.assertEqual(self.inbox('A'), [])
        [(mid, rec)] = transfer.records(self.store)
        self.assertEqual(mid, 'm1')
        self.assertEqual(rec['from_machine'], 'OFFICE-PC')
        self.assertEqual(rec['targets'], {'A': {'machine': 'local', 'got': []}})
        self.assertEqual(rec['msg'], self.msg(sender='R'))
        self.assertEqual(transfer.release(self.store), 0)        # 文件还没取回中心：不放行
        self.put()                                               # 调度取回来了
        self.assertEqual(transfer.release(self.store), 1)
        self.assertEqual(self.inbox('A'), ['m1.json'])
        self.assertEqual(transfer.records(self.store), [])

    def test_crash_after_the_pull_before_bookkeeping_heals_by_disk_truth(self):
        transfer.deliver(self.store, 'A', self.msg(sender='R'))
        self.put()                                               # 取回成功、记账之前崩溃：got 还是空的
        self.assertEqual(transfer.release(self.store), 1)
        self.assertEqual(self.inbox('A'), ['m1.json'])

    def test_center_sender_to_remote_target_is_parked_until_marked_got(self):
        self.put()
        self.assertFalse(transfer.deliver(self.store, 'R', self.msg()))
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual((rec['from_machine'], rec['targets']), ('local', {'R': {'machine': 'OFFICE-PC', 'got': []}}))
        self.assertEqual(transfer.release(self.store), 0)        # 文件就在中心，但对面上还没有：不放行
        self.assertEqual(transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG)), 1)
        self.assertEqual(transfer.release(self.store), 1)
        self.assertEqual(self.inbox('R'), ['m1.json'])
        self.assertEqual(transfer.records(self.store), [])

    def test_between_two_remote_machines_the_target_waits_for_its_own_push(self):
        self.store.add_edge('R', 'Q')
        transfer.deliver(self.store, 'Q', self.msg(sender='R'))
        self.put()                                               # 中心先取回来了
        self.assertEqual(transfer.release(self.store), 0)        # 但 OTHER-PC 上还没有
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))   # 送到了发件人那台：与目标不相干
        self.assertEqual(transfer.release(self.store), 0)
        transfer.note_got(self.store, 'OTHER-PC', _sha_of(PNG))
        self.assertEqual(transfer.release(self.store), 1)
        self.assertEqual(self.inbox('Q'), ['m1.json'])

    def test_park_is_idempotent_and_keeps_what_already_arrived(self):
        self.put()
        transfer.deliver(self.store, 'R', self.msg())
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))
        transfer.park(self.store, 'R', self.msg(), 'OFFICE-PC', 'local')     # 崩溃重放：同一条消息又来一遍
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual(rec['targets']['R']['got'], [_sha_of(PNG)])
        self.assertEqual(transfer.release(self.store), 1)

    def test_unregistered_target_is_not_parked(self):
        self.assertTrue(transfer.deliver(self.store, 'ghost', self.msg()))
        self.assertEqual(transfer.records(self.store), [])

    def test_router_sends_attached_messages_through_the_gate(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)                                     # B 在本机：当时就收到；R、Q 在对面：进暂存
        self.assertEqual((self.inbox('B'), self.inbox('R')), ([msg['id'] + '.json'], []))
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual((_mid, sorted(rec['targets'])), (msg['id'], ['Q', 'R']))


class TestRelease(_XferTest):

    def park_for_R(self):
        self.put()
        transfer.deliver(self.store, 'R', self.msg())
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))

    def parked_answer(self):
        self.store.set_caps('A', [{'name': '扫码', 'desc': '能扫二维码'}])
        self.store.register_ask(self.ask_record())
        self.put()
        answer = {'id': 'a1', 'kind': 'answer', 'reply_to': 's1', 'from': 'A', 'body': '扫好了', 'ts': 2.0,
                  'files': [self.entry()]}
        self.assertEqual(ask.process_answer(answer, self.store), 1)
        return answer

    def test_wire_removed_while_waiting_bounces_and_keeps_a_failed_record(self):
        self.park_for_R()
        self.store.remove_edge('A', 'R')
        self.assertEqual(transfer.release(self.store), 0)
        self.assertEqual(self.inbox('R'), [])
        self.assertEqual(self.bounce_body('A', 'm1'), '退回：%s（原消息编号 m1）' % BOUNCE_REASON)
        [(mid, rec)] = transfer.records(self.store)
        self.assertEqual((mid, rec['targets'], rec['failed']), ('m1', {}, {'R': BOUNCE_REASON}))
        self.assertEqual(transfer.failed_text(rec), BOUNCE_REASON)

    def test_only_the_targets_recorded_at_park_time_get_it(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)                                     # B 当时就收到；R、Q 进暂存
        self.store.register('C', 'sid-C', 'local', '')
        self.store.add_edge('A', 'C')                            # 等文件期间新接的线：不在当初的目标里
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))
        transfer.note_got(self.store, 'OTHER-PC', _sha_of(PNG))
        self.assertEqual(transfer.release(self.store), 2)
        self.assertEqual(self.inbox('C'), [])
        self.assertEqual(self.inbox('Q'), [msg['id'] + '.json'])

    def test_parked_answer_is_marked_answered_only_after_it_is_delivered(self):
        self.parked_answer()
        self.assertFalse(self.store.ask_record('s1')['answered'])        # 暂存中：不标
        self.assertEqual(self.inbox('R'), [])
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))
        self.assertEqual(transfer.release(self.store), 1)
        rec = self.store.ask_record('s1')
        self.assertEqual((rec['answered'], rec['answer_id']), (True, 'a1'))
        [got] = self.messages('R')
        self.assertEqual((got['kind'], got['ask'], got['cap'], got['question'], got['ok']),
                         ('answer', 'q1', '扫码', '帮我扫这个码', True))
        self.assertEqual(got['files'], [self.entry()])

    def test_parked_answer_whose_ask_was_closed_by_a_surrogate_is_bounced(self):
        self.parked_answer()
        self.store.register_ask(dict(self.store.ask_record('s1'), answered=True, answer_id='stuck-s1',
                                     answered_ts=3.0))
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))
        self.assertEqual(transfer.release(self.store), 0)
        self.assertEqual(self.inbox('R'), [])
        self.assertIn('已因「未能送达」由中心代答结案', self.bounce_body('A', 'a1'))

    def test_parked_ask_whose_registration_is_gone_is_dropped(self):
        self.store.set_caps('A', [{'name': '扫码', 'desc': '能扫二维码'}])
        ask_msg = {'id': 's1', 'kind': 'ask', 'ask': 'q1', 'cap': '扫码', 'from': 'A',
                   'body': '帮我扫这个码', 'ts': now(), 'files': [self.entry()]}
        self.assertFalse(transfer.deliver(self.store, 'R', ask_msg))      # 本机的 A 带着文件问对面的 R
        self.store.delete_ask(ask_msg['id'])
        transfer.note_got(self.store, 'OFFICE-PC', _sha_of(PNG))
        self.assertEqual(transfer.release(self.store), 0)
        self.assertEqual((self.inbox('R'), self.inbox('A')), ([], []))
        self.assertEqual(transfer.records(self.store), [])

    def test_failed_record_expires_after_a_day(self):
        self.park_for_R()
        self.store.remove_edge('A', 'R')
        transfer.release(self.store)
        [(_mid, rec)] = transfer.records(self.store)
        rec['failed_ts'] = now() - transfer.FAILED_TTL - 1
        write_json(self.tmp / 'holding' / 'msgs' / 'm1.json', rec)
        self.assertEqual(transfer.release(self.store), 0)
        self.assertEqual(transfer.records(self.store), [])


class TestStuckAndDelete(_XferTest):

    def stuck_A_with_ask_from_R(self):
        self.store.set_caps('A', [{'name': '扫码', 'desc': '能扫二维码'}])
        self.store.register_ask(self.ask_record())
        self.store.set_wake_state('A', {'claims': wake.MAX_ATTEMPTS, 'claimed_at': now()})

    def late(self):
        return ask.notify_stuck(self.store, ts=now() + ask.ASK_TIMEOUT + 1)

    def test_stuck_check_leaves_an_ask_alone_while_its_file_is_in_transit(self):
        self.stuck_A_with_ask_from_R()                           # A 带着「叫不醒」的旧标记
        ask_msg = {'id': 's1', 'kind': 'ask', 'ask': 'q1', 'cap': '扫码', 'from': 'R', 'body': '帮我扫这个码',
                   'ts': now(), 'files': [self.entry()]}
        transfer.deliver(self.store, 'A', ask_msg)
        self.assertEqual(self.late(), 0)
        self.assertEqual(self.messages('R'), [])

    def test_stuck_check_leaves_an_ask_alone_while_an_answer_is_in_transit(self):
        self.stuck_A_with_ask_from_R()
        transfer.park(self.store, 'R', {'id': 'a1', 'kind': 'answer', 'reply_to': 's1', 'from': 'A',
                                        'body': '扫好了', 'ts': now(), 'files': [self.entry()]})
        self.assertEqual(self.late(), 0)
        transfer.drop_target(self.store, 'R')                    # 记录一销，代答照旧
        self.assertEqual(self.late(), 1)

    def test_held_helpers(self):
        self.put()
        transfer.deliver(self.store, 'R', self.msg())
        self.assertTrue(transfer.is_held(self.store, 'm1'))
        self.assertFalse(transfer.is_held(self.store, '../m1'))
        self.assertEqual(transfer.held_ids(self.store), {'m1'})

    def test_deleting_an_agent_drops_it_from_holding_and_removes_its_files(self):
        self.put()
        transfer.deliver(self.store, 'R', self.msg())
        old = self.tmp / 'files' / 'R' / 'old'
        old.mkdir(parents=True)
        (old / 'x.bin').write_bytes(b'abc')
        ops.delete_agent(self.store, 'R', archive=False)
        self.assertEqual(transfer.records(self.store), [])
        self.assertFalse((self.tmp / 'files' / 'R').exists())
