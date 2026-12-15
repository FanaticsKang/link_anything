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


class TestFailedText(_XferTest):
    """failed_text 的钉型：非字符串的原因值跳过（手改坏的记录不能炸读快照的界面）。"""

    def test_non_string_reasons_are_skipped(self):
        rec = {'targets': {}, 'failed': {'R': 5, 'Q': None, 'B': '那台电脑的磁盘空间不够'}}
        self.assertEqual(transfer.failed_text(rec), '那台电脑的磁盘空间不够')
        self.assertEqual(transfer.failed_text({'targets': {}, 'failed': {'R': ['x']}}), '')


class _FakeChannel:
    """测试用的专线：把两个数据根之间的传送真的做掉（拷文件），不走 ssh。
    fail：{(方向, 机器, 指纹): 异常}——每次都抛；once：同一形状的键，只抛第一次；
    gate：键 → threading.Event，先报一点进度、等它被放行（验「一台机器一次只传一个」）。"""

    def __init__(self, stores):
        self.stores = stores
        self.calls = []
        self.fail = {}
        self.once = set()
        self.gate = {}

    def run(self, rec, job, report):
        self.calls.append(job)
        key = (job.direction, job.machine, job.sha)
        gate = self.gate.get(key)
        if gate is not None:
            report(3)
            gate.wait(5)
        if key in self.once:
            self.once.discard(key)
            raise transfer.TransferError('对面的命令退出码 1')
        if key in self.fail:
            raise self.fail[key]
        src, dst = ((self.stores['local'], self.stores[job.machine]) if job.direction == 'push'
                   else (self.stores[job.machine], self.stores['local']))
        data = (src.root / 'blobs' / job.sha).read_bytes()
        folder = dst.root / 'blobs'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / job.sha).write_bytes(data)
        report(len(data))


class _SchedTest(_XferTest):
    """两台对面各有一个自己的数据根；中心里两台机器都已就绪。transfer.now 换成可拨的钟。"""

    def setUp(self):
        super().setUp()
        self.now = [now()]
        patcher = mock.patch.object(transfer, 'now', side_effect=lambda: self.now[0])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.remote = self._side('OFFICE-PC')
        self.other = self._side('OTHER-PC')
        for machine in ('OFFICE-PC', 'OTHER-PC'):
            machines.new_machine_record(self.store, machine, 'kang@' + machine.lower())
            machines.update_machine(self.store, machine, phase='ready', hooks_installed=True,
                                    python='py.exe', cli='cli.py')
        self.store.remove_edge('A', 'Q')      # 调度测试只按 A–R 这条线算账；要用 Q 的测试自己接回来
        self.channel = _FakeChannel({'local': self.store, 'OFFICE-PC': self.remote, 'OTHER-PC': self.other})
        self.sched = transfer.Scheduler(self.store, channel=self.channel)

    def tearDown(self):
        for gate in self.channel.gate.values():      # 堵在闸门上的传送别拖住临时目录的清理
            gate.set()
        self.sched.wait_idle()                       # 传送线程收干净，临时目录才删得掉
        super().tearDown()

    def _side(self, machine):
        side = Store(self.tmp / machine)
        write_json(side.root / 'machine.json', {'machine': machine, 'installed_at': 1.0})
        return side

    def put_on(self, side, data=PNG):
        folder = side.root / 'blobs'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _sha_of(data)).write_bytes(data)
        return _sha_of(data)

    def pump(self, rounds=8):
        """推进到没有新活可派为止。"""
        for _ in range(rounds):
            if not self.sched.step():
                return
            self.sched.wait_idle()
        raise AssertionError('推了 %d 轮还有活' % rounds)

    def tick(self, seconds):
        self.now[0] += seconds


class TestScheduler(_SchedTest):

    def test_center_to_remote_pushes_then_releases(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        self.assertEqual(self.inbox('R'), [])
        self.pump()
        self.assertEqual([(j.direction, j.machine, j.sha) for j in self.channel.calls],
                         [('push', 'OFFICE-PC', _sha_of(PNG))])
        self.assertEqual(self.inbox('R'), [msg['id'] + '.json'])
        self.assertTrue(blobs.has(self.remote, _sha_of(PNG)))
        self.assertEqual(transfer.records(self.store), [])
        self.assertEqual(transfer.progress(self.store), {})

    def test_remote_to_local_pulls_then_releases(self):
        self.put_on(self.remote)
        msg = self.store.enqueue_msg('R', '从对面发来的', [self.entry()])      # 对面队列的记录经同步到了中心
        run_once(self.store)
        self.assertEqual(self.inbox('A'), [])
        self.pump()
        self.assertEqual([(j.direction, j.machine) for j in self.channel.calls], [('pull', 'OFFICE-PC')])
        self.assertTrue(blobs.has(self.store, _sha_of(PNG)))
        self.assertEqual(self.inbox('A'), [msg['id'] + '.json'])

    def test_between_two_remotes_pulls_then_pushes(self):
        self.put_on(self.remote)
        self.store.add_edge('A', 'Q')                 # Q 要收到：把线接回来
        self.store.add_edge('R', 'Q')
        msg = self.store.enqueue_msg('R', '给另一台对面', [self.entry()])
        run_once(self.store)
        self.pump()
        self.assertEqual([(j.direction, j.machine) for j in self.channel.calls],
                         [('pull', 'OFFICE-PC'), ('push', 'OTHER-PC')])
        self.assertEqual((self.inbox('A'), self.inbox('Q')), ([msg['id'] + '.json'], [msg['id'] + '.json']))

    def test_a_message_waits_for_all_of_its_files(self):
        zip_sha = self.put_on(self.store, ZIP)
        png_sha = self.put()
        files = [dict(self.entry(PNG), sha=png_sha), dict(self.entry(ZIP, 'pack.zip'), sha=zip_sha)]
        msg = self.store.enqueue_msg('A', '两个文件', files)
        self.channel.once.add(('push', 'OFFICE-PC', zip_sha))              # 第二个文件第一次没送到
        run_once(self.store)
        self.pump()
        self.assertEqual(self.inbox('R'), [])                              # 第一个到了，第二个还在重试
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual(rec['targets']['R']['got'], [png_sha])
        self.tick(transfer.BACKOFF[0])
        self.pump()
        self.assertEqual(self.inbox('R'), [msg['id'] + '.json'])
        self.assertEqual(transfer.records(self.store), [])

    def test_retry_backoff_then_give_up_with_one_bounce(self):
        self.put()
        key = ('push', 'OFFICE-PC', _sha_of(PNG))
        self.channel.fail[key] = transfer.TransferError(transfer.CAUSE_DISK)
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        self.pump()
        self.assertEqual(len(self.channel.calls), 1)
        self.assertEqual(self.inbox('A'), [])                              # 还没放弃：不退回
        for wait in transfer.BACKOFF:
            self.tick(wait)
            self.pump()
        self.assertEqual(len(self.channel.calls), transfer.MAX_TRIES)
        reason = '附件没送到 R：那台电脑的磁盘空间不够'
        self.assertEqual(self.bounce_body('A', msg['id']), '退回：%s（原消息编号 %s）' % (reason, msg['id']))
        self.assertEqual(len(self.messages('A')), 1)                       # 一条消息一条退回
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual((rec['targets'], rec['failed']), ({}, {'R': reason}))

    def test_give_up_on_a_pull_bounces_the_reason_once(self):
        # 取（pull）方向的退回原因不含目标名：两个目标欠同一份，退回正文里同句只说一次
        msg = self.msg(sender='R', mid='m1')
        transfer.deliver(self.store, 'A', msg)                             # 文件没到：两处都暂存
        transfer.deliver(self.store, 'B', msg)
        transfer.give_up(self.store, transfer.Job('pull', 'OFFICE-PC', _sha_of(PNG), len(PNG)),
                         '对面没有回应成功')
        body = self.bounce_body('R', 'm1')                                 # 退回发给件人
        self.assertEqual(body, '退回：附件没能取回：对面没有回应成功（原消息编号 m1）')
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual(rec['targets'], {})
        self.assertEqual(sorted(rec['failed']), ['A', 'B'])

    def test_success_clears_the_failure_count(self):
        self.put()
        key = ('push', 'OFFICE-PC', _sha_of(PNG))
        self.channel.fail[key] = transfer.TransferError('connect failed')
        self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        self.pump()
        attempts = self.store.root / 'holding' / 'attempts.json'
        self.assertEqual(json.loads(attempts.read_text(encoding='utf-8'))['OFFICE-PC/' + _sha_of(PNG)]['tries'], 1)
        self.tick(transfer.BACKOFF[0])
        del self.channel.fail[key]
        self.pump()
        self.assertEqual(len(self.inbox('R')), 1)
        self.assertEqual(json.loads(attempts.read_text(encoding='utf-8')), {})

    def test_a_permanent_failure_is_not_retried(self):
        self.put_on(self.remote)
        self.channel.fail[('pull', 'OFFICE-PC', _sha_of(PNG))] = transfer.Permanent(transfer.CAUSE_SENDER_LOST)
        msg = self.store.enqueue_msg('R', '从对面发来的', [self.entry()])
        run_once(self.store)
        self.pump()
        self.assertEqual(len(self.channel.calls), 1)
        self.assertEqual(self.bounce_body('R', msg['id']),    # 退回发给发件人（在对面）
                         '退回：附件没能取回：发件人那台电脑的文件库里已经没有它（原消息编号 %s）' % msg['id'])

    def test_one_transfer_at_a_time_per_machine_parallel_across_machines(self):
        self.store.add_edge('A', 'Q')                                      # 两台对面都有份：看并行与串行
        zip_sha, png_sha = self.put_on(self.store, ZIP), self.put()
        files = [dict(self.entry(PNG), sha=png_sha), dict(self.entry(ZIP, 'pack.zip'), sha=zip_sha)]
        msg = self.store.enqueue_msg('A', '两个文件', files)
        run_once(self.store)                                               # B 本机当时就收到；R、Q 各欠两段
        release = threading.Event()
        self.channel.gate[('push', 'OFFICE-PC', png_sha)] = release
        self.assertEqual(self.sched.step(), 2)                             # R 一段、Q 一段：同时出发
        self._until(lambda: 'OFFICE-PC/' + png_sha in transfer.progress(self.store))
        self._until(lambda: blobs.has(self.other, png_sha))                # Q 的第一段真的到了
        self._until(lambda: 'OTHER-PC' not in self.sched.busy_machines())
        self.assertEqual(self.sched.step(), 1)                             # Q 的第二段派得出；R 的还堵着
        self._until(lambda: blobs.has(self.other, zip_sha))                # Q 的两段都到了
        self._until(lambda: 'OTHER-PC' not in self.sched.busy_machines())  # 工作线程的记账（清进度）也收了尾
        self.assertEqual([j.sha for j in self.channel.calls if j.machine == 'OFFICE-PC'], [png_sha])
        self.assertEqual(self.sched.step(), 0)                             # R 的那段还在堵着：R 不派第二段
        self.assertEqual({k: (v['size'], v['done'], v['dir']) for k, v in transfer.progress(self.store).items()},
                         {'OFFICE-PC/' + png_sha: (24, 3, 'push')})
        release.set()
        self.sched.wait_idle()
        self.pump()                                                        # 剩下的三段
        self.assertEqual((self.inbox('R'), self.inbox('Q')),
                         ([msg['id'] + '.json'], [msg['id'] + '.json']))
        self.assertEqual(transfer.progress(self.store), {})

    def _until(self, cond, timeout=5.0):
        deadline = time.monotonic() + timeout
        while not cond():
            if time.monotonic() > deadline:
                self.fail('等的事情没有发生')
            time.sleep(0.01)

    def test_a_machine_that_is_not_ready_waits(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        machines.update_machine(self.store, 'OFFICE-PC', phase='deploying')
        self.pump()
        self.assertEqual(self.channel.calls, [])
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True)
        self.pump()
        self.assertEqual(self.inbox('R'), [msg['id'] + '.json'])

    def test_machine_record_gone_gives_up_at_once(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        machines.delete_machine(self.store, 'OFFICE-PC')
        self.pump()
        self.assertEqual(self.channel.calls, [])
        self.assertIn('那台电脑的机器记录已经不在了', self.bounce_body('A', msg['id']))

    def test_restart_resumes_what_was_left_waiting(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        self.sched = transfer.Scheduler(self.store, channel=self.channel)   # router 重启：新的调度，账都在盘上
        self.pump()
        self.assertEqual(self.inbox('R'), [msg['id'] + '.json'])

    def test_center_store_full_refuses_the_pull(self):
        self.put_on(self.remote)
        msg = self.store.enqueue_msg('R', '从对面发来的', [self.entry()])
        run_once(self.store)
        with mock.patch.object(blobs, 'BLOB_CAP', 1):
            self.pump()
        self.assertEqual(self.channel.calls, [])
        self.assertEqual(self.bounce_body('R', msg['id']),    # 退回发给发件人（在对面）
                         '退回：附件没能取回：本机的文件库已满（上限 1 B）（原消息编号 %s）' % msg['id'])

    def test_local_sender_whose_blob_vanished_fails_at_once(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        blobs.path_of(self.store, _sha_of(PNG)).unlink()                   # 手工删掉了中心的那份
        self.pump()
        self.assertEqual(self.channel.calls, [])
        self.assertIn('发件人那台电脑的文件库里已经没有它', self.bounce_body('A', msg['id']))

    def test_a_stalled_attempt_is_retried_and_then_summarised(self):
        self.put()
        msg = self.store.enqueue_msg('A', '带文件的消息', [self.entry()])
        run_once(self.store)
        self.channel.fail[('push', 'OFFICE-PC', _sha_of(PNG))] = transfer.TransferError('传送卡住（120 秒没有进度）')
        for wait in transfer.BACKOFF:
            self.pump()
            self.tick(wait)
        self.pump()
        self.assertEqual(len(self.channel.calls), transfer.MAX_TRIES)
        self.assertEqual(self.bounce_body('A', msg['id']),
                         '退回：附件没送到 R：传送反复卡住（120 秒没有进度），已重试 5 次（原消息编号 %s）' % msg['id'])

    def test_part_residue_is_swept_once_a_day(self):
        folder = blobs.dir_of(self.store)
        folder.mkdir(parents=True, exist_ok=True)
        stale = folder / 'stale.part'
        stale.write_bytes(b'x')
        fresh = folder / 'fresh.part'
        fresh.write_bytes(b'y')
        born = time.time() - transfer.PART_STALE - 60
        os.utime(stale, (born, born))                                      # mtime 拨到一天多以前
        self.pump()                                                        # 还没到每天的清理点：都不动
        self.assertTrue(stale.exists())
        self.assertTrue(fresh.exists())
        self.tick(transfer.PART_SWEEP)
        self.pump()
        self.assertFalse(stale.exists())                                   # 到点清掉：只清超龄的
        self.assertTrue(fresh.exists())


class _Proc:
    """假的 ssh 子进程：polls_left 大于 0 时前几次 communicate 假装还没结束。"""

    def __init__(self, out=b'', err=b'', rc=0, polls=0):
        self.out, self.err, self.returncode = out, err, rc
        self.polls_left = polls
        self.killed = False

    def communicate(self, timeout=None):
        if self.killed:
            return b'', b''
        if self.polls_left > 0:
            self.polls_left -= 1
            raise subprocess.TimeoutExpired('ssh', timeout)
        return self.out, self.err

    def kill(self):
        self.killed = True


class TestSshChannel(unittest.TestCase):
    """真的 SshChannel＋真的对面子命令＋真的 FileServer；只有 ssh 那一条被换成一个进程内的调用。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.center = Store(self.tmp / 'center')
        self.side = Store(self.tmp / 'OFFICE-PC')
        write_json(self.side.root / 'machine.json', {'machine': 'OFFICE-PC', 'installed_at': 1.0})
        self.reports = []

    @staticmethod
    def rec():
        return {'machine': 'OFFICE-PC', 'host': 'kang@office-pc', 'python': 'py.exe', 'cli': 'cli.py'}

    def put(self, store, data=PNG):
        folder = store.root / 'blobs'
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / _sha_of(data)
        path.write_bytes(data)
        return path

    def run_channel(self, job, runner, clock=time.monotonic):
        channel = transfer.SshChannel(self.center, runner=runner, poll=0, clock=clock)
        channel.run(self.rec(), job, self.reports.append)

    def side_cli(self, argv):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.side.root)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as e:
                rc = e.code if isinstance(e.code, int) else 1
        return rc, out.getvalue(), err.getvalue()

    def runner_that_really_runs_the_side(self, seen):
        """对面的子命令真的跑：命令行里的 --url 指的是对面的上端口（隧道口），测试里隧道不存在，
        换成中心的端口直连。"""
        def runner(host, port, key, *, remote_port, center_port, command):
            seen.update(host=host, remote_port=remote_port, command=command)
            words = command.split(' --url ')
            argv = [w.strip('"') for w in shlex.split(words[0], posix=False)][2:]
            url = words[1].replace('127.0.0.1:%d' % remote_port, '127.0.0.1:%d' % center_port)
            argv.append('--url')
            argv.append(url)
            rc, out, err = self.side_cli(argv)
            return _Proc(out=out.encode('utf-8'), err=err.encode('utf-8'), rc=rc)
        return runner

    def test_push_serves_the_blob_and_waits_for_the_ok_line(self):
        self.put(self.center)
        seen = {}
        job = transfer.Job('push', 'OFFICE-PC', _sha_of(PNG), 24)
        self.run_channel(job, self.runner_that_really_runs_the_side(seen))
        self.assertEqual(seen['host'], 'kang@office-pc')
        self.assertEqual(seen['remote_port'], 48206)                      # 40000 + crc32('OFFICE-PC') % 20000
        self.assertIn('"py.exe" "cli.py" blob-fetch --machine OFFICE-PC --sha %s --size 24 --url '
                      'http://127.0.0.1:48206/' % _sha_of(PNG), seen['command'])

        self.assertTrue(blobs.has(self.side, _sha_of(PNG)))

    def test_blob_commands_use_posix_style_for_source_machine(self):
        self.put(self.center)
        seen = {}
        rec = dict(self.rec(), python='/usr/bin/python3',
                   cli='/root/.link_anything/link/cli.py', kind='source')
        channel = transfer.SshChannel(self.center, runner=self.runner_that_really_runs_the_side(seen),
                                      poll=0, clock=time.monotonic)
        channel.run(rec, transfer.Job('push', 'OFFICE-PC', _sha_of(PNG), 24), self.reports.append)
        self.assertTrue(seen['command'].startswith(
            '/usr/bin/python3 /root/.link_anything/link/cli.py blob-fetch --machine OFFICE-PC '
            '--sha %s --size 24 --url http://' % _sha_of(PNG)))
        self.assertNotIn('"', seen['command'])
        self.put(self.side)
        seen.clear()
        channel.run(rec, transfer.Job('pull', 'OFFICE-PC', _sha_of(PNG), 24), self.reports.append)
        self.assertTrue(seen['command'].startswith(
            '/usr/bin/python3 /root/.link_anything/link/cli.py blob-send --machine OFFICE-PC '
            '--sha %s --url http://' % _sha_of(PNG)))
        self.assertNotIn('"', seen['command'])

    def test_pull_uploads_and_the_center_verifies(self):
        self.put(self.side)
        seen = {}
        job = transfer.Job('pull', 'OFFICE-PC', _sha_of(PNG), 24)
        self.run_channel(job, self.runner_that_really_runs_the_side(seen))
        self.assertIn('blob-send --machine OFFICE-PC --sha %s --url http://' % _sha_of(PNG), seen['command'])
        self.assertEqual(blobs.path_of(self.center, _sha_of(PNG)).read_bytes(), PNG)
        self.assertEqual(sorted(p.name for p in blobs.dir_of(self.center).iterdir()), [_sha_of(PNG)])

    def test_pull_with_the_wrong_content_is_rejected_and_nothing_lands(self):
        path = self.put(self.side, PNG)
        path.write_bytes(b'x' * 24)                                        # 对面文件库里那份被改坏了
        job = transfer.Job('pull', 'OFFICE-PC', _sha_of(PNG), 24)
        with self.assertRaises(transfer.TransferError) as ctx:
            self.run_channel(job, self.runner_that_really_runs_the_side({}))
        self.assertEqual(str(ctx.exception), transfer.CAUSE_MISMATCH)
        self.assertEqual(blobs.usage(self.center), 0)
        self.assertEqual(sorted(p.name for p in blobs.dir_of(self.center).iterdir()), [])

    def test_classify_reads_the_markers_before_the_exit_code(self):
        full = transfer.CAUSE_STORE_FULL % '10.0 GB'
        cases = [(0, 'LINK_BLOB_OK %s\n' % _sha_of(PNG), '', (None, False)),
                 (1, 'LINK_BLOB_ERR nospace\n', '错误：磁盘空间不够', (transfer.CAUSE_DISK, False)),
                 (1, 'LINK_BLOB_ERR storefull\n', '', (full, False)),
                 (1, 'LINK_BLOB_ERR missing\n', '', (transfer.CAUSE_SENDER_LOST, True)),
                 (1, 'LINK_BLOB_ERR mismatch\n', '', (transfer.CAUSE_MISMATCH, False)),
                 (1, 'LINK_BLOB_ERR fetch\n', 'ssh: connect to host failed', ('ssh: connect to host failed', False)),
                 (2, '', "link.py: error: argument command: invalid choice: 'blob-fetch'", (transfer.CAUSE_OLD, False)),
                 (255, '', 'kang@office-pc: Permission denied', ('kang@office-pc: Permission denied', False)),
                 (0, '', '', (transfer.CAUSE_NO_REPLY, False))]
        for rc, out, err, want in cases:
            with self.subTest(out=out, rc=rc):
                self.assertEqual(transfer.classify(rc, out, err), want)

    def test_port_is_bumped_once_when_the_tunnel_cannot_be_opened(self):
        self.put(self.center)
        ports = []

        def runner(host, port, key, *, remote_port, center_port, command):
            ports.append(remote_port)
            if len(ports) == 1:
                return _Proc(err=b'forwarding failed for listen 48206\r\n', rc=255)
            return self.runner_that_really_runs_the_side({})(host, port, key, remote_port=remote_port,
                                                            center_port=center_port, command=command)
        self.run_channel(transfer.Job('push', 'OFFICE-PC', _sha_of(PNG), 24), runner)
        self.assertEqual(ports, [48206, 48207])
        self.assertTrue(blobs.has(self.side, _sha_of(PNG)))

    def test_stall_without_progress_kills_the_process(self):
        self.put(self.center)
        proc = _Proc(polls=1000)
        tick = [0.0]

        def clock():
            tick[0] += 30.0
            return tick[0]
        with self.assertRaises(transfer.TransferError) as ctx:
            self.run_channel(transfer.Job('push', 'OFFICE-PC', _sha_of(PNG), 24),
                             lambda *a, **k: proc, clock=clock)
        self.assertEqual(str(ctx.exception), '传送卡住（120 秒没有进度）')
        self.assertTrue(proc.killed)

    def test_watch_reports_progress_as_it_grows(self):
        counter = remote._Progress()
        step = [0]

        class _Growing(_Proc):
            def communicate(self, timeout=None):
                step[0] += 1
                counter.done = 10 * step[0]
                return super().communicate(timeout)

        seen = []
        channel = transfer.SshChannel(self.center, poll=0)
        result = channel._watch(_Growing(polls=2, out=b'LINK_BLOB_OK x\n'), counter, seen.append)
        self.assertEqual(result, (0, 'LINK_BLOB_OK x\n', ''))
        self.assertEqual(seen, [10, 20])

    def test_stop_kills_in_flight_processes(self):
        proc = _Proc(polls=1000)
        channel = transfer.SshChannel(self.center)
        channel.procs.append(proc)
        transfer.Scheduler(self.center, channel=channel).stop()
        self.assertTrue(proc.killed)


if __name__ == '__main__':
    unittest.main()
