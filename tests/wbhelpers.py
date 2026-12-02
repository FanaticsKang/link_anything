"""回环假 WebSocket 服务器（tests 共用件）：wbws / wbcdp 测试的对端。

只做假服务器这一件事：listen 127.0.0.1 随机端口、accept 一次、自己完成
HTTP 升级握手（回 101＋按对端 Sec-WebSocket-Key 算出的 Accept）。握手完成后
两种用法：①构造时注入 handler，它在服务器线程里跑（收到的参数就是 server
自身，用 server.send_frame / server.read_frame 驱动对端，适合要与客户端并发
交互的用例）；②不给 handler，服务器挂起等 stop()，测试线程直接用
send_frame / read_frame 驱动。帧规则与客户端一致但服务端不掩码；read_frame
会解开客户端帧的掩码，并把该帧是否带掩码位记到 last_frame_masked
（供测试钉「客户端→服务器帧必须掩码」）。断言一律写在各 test 文件里。
"""
import base64
import hashlib
import socket
import struct
import threading

# 与 link/wbws.py 同值的握手常量；这里故意独立定义——假服务器不 import 被测代码
GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'


class FakeWSServer(threading.Thread):

    def __init__(self, handler=None):
        super().__init__(daemon=True)
        self._handler = handler
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.bind(('127.0.0.1', 0))
        self._srv.listen(1)
        self.port = self._srv.getsockname()[1]
        self._conn = None
        self._rbuf = b''                  # 多读出的字节（一次 recv 可能带出整帧）
        self._park = threading.Event()
        self.last_frame_masked = None     # read_frame 每次成功读完后更新：该帧是否带掩码位

    def run(self):
        try:
            conn, _ = self._srv.accept()
        except OSError:
            return                          # stop() 先关了 listener：正常收尾
        self._conn = conn
        try:
            self._handshake(conn)
            if self._handler is not None:
                self._handler(self)
            else:
                self._park.wait()          # 无 handler：挂起，测试线程直接驱动
        except OSError:
            pass                            # stop() 断开连接打断阻塞，属正常收尾
        finally:
            _close(conn)

    def stop(self):
        """收服务器：唤醒挂起、断 listener 与已接受连接、回收线程。可重复调用。"""
        self._park.set()
        _close(self._srv)
        _close(self._conn)
        if self.is_alive():
            self.join(timeout=5)

    def send_frame(self, opcode, payload, fin=True):
        """发一帧（服务端规则：不掩码），长度 7 位/16 位/64 位三档。"""
        conn = self._conn
        if conn is None:
            raise RuntimeError('连接尚未建立：accept 还没完成')
        n = len(payload)
        first = (0x80 if fin else 0x00) | opcode
        if n < 126:
            head = bytes([first, n])
        elif n <= 0xFFFF:
            head = bytes([first, 126]) + struct.pack('>H', n)
        else:
            head = bytes([first, 127]) + struct.pack('>Q', n)
        conn.sendall(head + payload)

    def read_frame(self):
        """读一帧，返回 (fin, opcode, payload)；对端断开或读不完整返回 None。

        客户端帧带掩码（协议要求），这里按掩码位解开；读完后 last_frame_masked
        记录该帧是否带了掩码位。
        """
        conn = self._conn
        if conn is None:
            raise RuntimeError('连接尚未建立：accept 还没完成')
        try:
            head = self._recv_exact(conn, 2)
            fin = bool(head[0] & 0x80)
            opcode = head[0] & 0x0F
            masked = bool(head[1] & 0x80)
            length = head[1] & 0x7F
            if length == 126:
                length = struct.unpack('>H', self._recv_exact(conn, 2))[0]
            elif length == 127:
                length = struct.unpack('>Q', self._recv_exact(conn, 8))[0]
            mask = self._recv_exact(conn, 4) if masked else b''
            payload = self._recv_exact(conn, length)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        except OSError:
            return None                     # 对端断开，或 stop() 拆了连接
        self.last_frame_masked = masked
        return fin, opcode, payload

    def _recv_exact(self, conn, n):
        """从 conn 读足 n 字节（recv 可能短读）；多读的字节留在缓冲里。"""
        while len(self._rbuf) < n:
            chunk = conn.recv(65536)
            if not chunk:
                raise OSError('对端断开')
            self._rbuf += chunk
        data, self._rbuf = self._rbuf[:n], self._rbuf[n:]
        return data

    def _handshake(self, conn):
        """读客户端的升级请求（读到空行），回 101＋正确的 Sec-WebSocket-Accept。"""
        while b'\r\n\r\n' not in self._rbuf:
            chunk = conn.recv(4096)
            if not chunk:
                raise OSError('握手期间客户端断开')
            self._rbuf += chunk
        head, _, self._rbuf = self._rbuf.partition(b'\r\n\r\n')
        key = None
        for line in head.decode('latin-1').split('\r\n'):
            name, sep, value = line.partition(':')
            if sep and name.strip().lower() == 'sec-websocket-key':
                key = value.strip()
        if key is None:
            raise OSError('升级请求缺 Sec-WebSocket-Key')
        digest = hashlib.sha1((key + GUID).encode('ascii')).digest()
        accept = base64.b64encode(digest).decode('ascii')
        conn.sendall(('HTTP/1.1 101 Switching Protocols\r\n'
                      'Upgrade: websocket\r\n'
                      'Connection: Upgrade\r\n'
                      'Sec-WebSocket-Accept: %s\r\n\r\n' % accept).encode('ascii'))


def _close(sock):
    if sock is not None:
        try:
            sock.close()
        except OSError:
            pass
