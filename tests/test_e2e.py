"""使用临时数据根和模拟传输通道测试双向文件传输。"""
import contextlib
import hashlib
import io
import json
import os
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from link import blobs, cli, machines, transfer
from link.ported import now, write_json
from link.router import run_once
from link.store import Store
from tests.test_cli import _CliTestBase
from tests.test_transfer import _FakeChannel

def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


class TestFileTransferFlow(_CliTestBase):
    """带附件消息的两条端到端流（设计 §5.4–§5.6、§5.9）：对面的 agent 发图给本机的 agent、
    本机的 agent 发大文件给对面。同步的那一步（对面队列 ⇄ 中心、中心收件箱 ⇄ 对面）照对账同步
    的归属表手工搬（夹具里没有 ssh）；传送用假通道（两个数据根之间拷文件）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)
    BIG = bytes(range(256)) * 4096          # 1 MiB

    def setUp(self):
        super().setUp()
        self.remote = Store(self.tmp / 'OFFICE-PC')
        write_json(self.remote.root / 'machine.json', {'machine': 'OFFICE-PC', 'installed_at': 1.0})
        self.store.register('main', 'sid-main', 'local', '')
        self.store.register('main2', 'sid-main2', 'OFFICE-PC', '')
        self.store.add_edge('main', 'main2')
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC', phase='ready', hooks_installed=True,
                                python='py.exe', cli='cli.py')
        # 对面那份注册表的镜像：对账同步会把本中心写的主记录推过去，这里照搬
        mirror = self.remote.root / 'agents'
        mirror.mkdir(parents=True, exist_ok=True)
        record = json.loads((self.store.root / 'agents' / 'main2.json').read_text(encoding='utf-8'))
        write_json(mirror / 'main2.json', record)
        self.now = [now()]
        patcher = mock.patch.object(transfer, 'now', side_effect=lambda: self.now[0])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.channel = _FakeChannel({'local': self.store, 'OFFICE-PC': self.remote})
        self.sched = transfer.Scheduler(self.store, channel=self.channel)

    def pump(self, rounds=8):
        for _ in range(rounds):
            if not self.sched.step():
                return
            self.sched.wait_idle()
        raise AssertionError('推了 %d 轮还有活' % rounds)

    def sync_like(self, src, dst, prefix):
        """照对账同步的归属表搬一类文件（对面正本 → 中心，或中心正本 → 对面）。"""
        for f in sorted((src.root / prefix).glob('*.json')):
            target = dst.root / prefix / f.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f.read_text(encoding='utf-8'), encoding='utf-8')

    def run_remote(self, argv):
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.remote.root)
        env['ZCODE_SESSION_ID'] = 'sid-main2'
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_remote_agent_sends_a_screenshot_to_the_center_agent(self):
        # 对面的 main2：截图二维码发给本机的 main
        src = self.remote.root / 'qr.png'
        src.write_bytes(self.PNG)
        rc, out, err = self.run_remote(['send', '--body', '内网要登企业微信，帮我扫一下', '--file', str(src)])
        self.assertEqual(rc, 0, err)
        self.sync_like(self.remote, self.store, 'queue/msgs')           # 对账：对面的队列到中心
        run_once(self.store)                                            # router：main 收；文件还没到 → 暂存
        self.assertEqual(self.store.pending('msgs'), [])
        [(_mid, rec)] = transfer.records(self.store)
        self.assertEqual((rec['from_machine'], list(rec['targets'])), ('OFFICE-PC', ['main']))
        self.assertEqual(self.inbox('main'), [])
        # 中间态：取（pull）的那段先报一点进度就停在闸门前——界面 transit 的 done 要在涨
        #（进度记在发件人机器名下，plan 的 Job('pull', 发件人机器, …)；缺口曾让界面永远「传输中 0 B」）
        gate = threading.Event()
        self.channel.gate[('pull', 'OFFICE-PC', _sha_of(self.PNG))] = gate
        self.sched.step()                                               # 派出取的那段
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            m = next(iter(transfer.progress(self.store).values()), {})
            if m.get('done') == 3:
                break
            time.sleep(0.05)
        gate.set()                                                      # 先放行：失败也不留悬着的传送线程
        self.assertEqual((m['done'], m['size']), (3, 24))
        self.sched.wait_idle()                                          # 在途的那段收了尾（送完会自己放行）
        self.pump()                                                     # 取完、放行、送达
        self.assertEqual([(j.direction, j.machine) for j in self.channel.calls], [('pull', 'OFFICE-PC')])
        rc, out, err = self._run(['inbox'], sid='sid-main')
        self.assertEqual(rc, 0, err)
        self.assertFalse(json.loads(out)[0]['files'][0]['missing'])
        self.assertTrue((self.tmp / 'files' / 'main' / rec['msg']['id'] / '1-qr.png').is_file())

    def test_center_agent_sends_a_big_file_to_the_remote_agent(self):
        src = self.tmp / 'setup.bin'
        src.write_bytes(self.BIG)
        rc, out, err = self._run(['send', '--body', '安装包发你', '--file', str(src)], sid='sid-main')
        self.assertEqual(rc, 0, err)
        run_once(self.store)                                            # main2 在对面：暂存
        self.pump()                                                     # 专线：送到对面的文件库
        self.assertEqual([(j.direction, j.machine) for j in self.channel.calls], [('push', 'OFFICE-PC')])
        sha = _sha_of(self.BIG)
        self.assertTrue((self.remote.root / 'blobs' / sha).is_file())
        self.sync_like(self.store, self.remote, 'inbox/main2')          # 对账：收件箱到对面
        msg, = self.remote.poll_inbox('main2')
        item, = blobs.materialize(self.remote, 'main2', msg)
        self.assertEqual(Path(item['path']).read_bytes(), self.BIG)

    def inbox(self, name):
        folder = self.store.inbox_dir(name)
        return sorted(p.name for p in folder.glob('*.json')) if folder.is_dir() else []


if __name__ == '__main__':
    unittest.main()
