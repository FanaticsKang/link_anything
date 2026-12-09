"""tests/cdp.py 测试：握手、echo、双向大帧（16 位/64 位长度档）、分片重组、
ping 回 pong 后照常收数、对端 close 抛 WSError、等待超时抛 TimeoutError。"""
import unittest

from tests import cdp as wbws
from tests.cdp import FakeWSServer


def echo_handler(server):
    """读一帧回一帧，直到对端断开或发来 close。"""
    while True:
        frame = server.read_frame()
        if frame is None or frame[1] == 8:
            break
        fin, opcode, payload = frame
        server.send_frame(opcode, payload, fin)


class TestWSClient(unittest.TestCase):

    def _connect(self, handler=None):
        """起假服务器并完成客户端握手；服务器与客户端都挂到清理链上。"""
        server = FakeWSServer(handler=handler)
        server.start()
        self.addCleanup(server.stop)
        client = wbws.WSClient('127.0.0.1', server.port, '/devtools/page/x')
        client.handshake()
        self.addCleanup(client.close)
        return server, client

    def test_handshake_and_echo(self):
        server, client = self._connect(echo_handler)
        client.send_text('你好')
        self.assertEqual(client.recv_text(), '你好')
        self.assertTrue(server.last_frame_masked)     # 客户端→服务器帧必须带掩码

    def test_large_payloads_both_directions(self):
        server, client = self._connect(echo_handler)
        s300 = '甲' * 100                       # 300 字节 → 16 位扩展长度档
        s70000 = 'x' * 70000                    # 70000 字节 → 64 位扩展长度档
        self.assertEqual((len(s300.encode()), len(s70000.encode())), (300, 70000))
        client.send_text(s300)
        self.assertEqual(client.recv_text(), s300)
        client.send_text(s70000)
        self.assertEqual(client.recv_text(), s70000)

    def test_fragmentation_is_reassembled(self):
        server, client = self._connect()       # 无 handler：测试线程直接驱动服务端
        server.send_frame(1, '前半'.encode(), fin=False)
        server.send_frame(0, '后半'.encode(), fin=True)
        self.assertEqual(client.recv_text(), '前半后半')

    def test_ping_gets_pong_then_data(self):
        seen = {}

        def handler(server):
            server.send_frame(9, b'ping!')
            seen['pong'] = server.read_frame()
            server.send_frame(1, '数据'.encode())

        server, client = self._connect(handler)
        self.assertEqual(client.recv_text(), '数据')
        self.assertEqual(seen['pong'], (True, 10, b'ping!'))
        self.assertTrue(server.last_frame_masked)     # pong 帧也必须带掩码

    def test_close_raises(self):
        server, client = self._connect()
        server.send_frame(8, b'')
        with self.assertRaises(wbws.WSError) as ctx:
            client.recv_text()
        self.assertEqual(str(ctx.exception), 'connection closed')
        with self.assertRaises(wbws.WSError):        # 关了之后再 recv 也立刻报错
            client.recv_text()

    def test_recv_timeout_raises(self):
        server, client = self._connect()       # 服务端握完手什么都不发
        with self.assertRaises(TimeoutError):
            client.recv_text(timeout=0.3)


if __name__ == '__main__':
    unittest.main()
