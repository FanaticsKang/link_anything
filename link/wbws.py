"""极简 WebSocket 客户端：只做 ws 传输，不懂上层协议。

给 wbcdp 的 CDP 通道当底座：handshake() 发 HTTP 升级请求并校验 101 与
Sec-WebSocket-Accept；send_text/recv_text 按帧收发文本——客户端→服务器帧
一律掩码（RFC 6455 要求），长度 7 位/16 位/64 位三档；recv_text 里收到 ping
自动回 pong、pong 忽略、分片重组后再返回；对端发 close 帧则回一帧 close 再
抛 WSError('connection closed')，等待超时抛 TimeoutError。逐块读足长度
（recv 可能短读），接收时连握手响应尾巴一起缓冲。纯标准库实现。
"""
import base64
import hashlib
import os
import socket
import struct

# RFC 6455 握手拼接用的魔串
GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

# 帧操作码：0 续帧、1 文本、2 二进制、8 关闭、9 ping、10 pong
OP_CONT = 0
OP_TEXT = 1
OP_BINARY = 2
OP_CLOSE = 8
OP_PING = 9
OP_PONG = 10


class WSError(Exception):
    """WebSocket 传输层错误（握手失败、对端关闭、收到不支持的帧）。"""


class WSClient:

    def __init__(self, host, port, path, timeout=10.0):
        self._host = host
        self._port = port
        self._path = path
        self._timeout = timeout
        self._sock = None
        self._rbuf = b''          # 提前读出的字节（握手响应尾巴、上一帧没读完的余量）

    def handshake(self):
        """连对端并完成 HTTP 升级握手；非 101 或 Accept 不对抛 WSError。"""
        sock = socket.create_connection((self._host, self._port), timeout=self._timeout)
        self._sock = sock
        self._rbuf = b''
        key = base64.b64encode(os.urandom(16)).decode('ascii')
        request = ('GET %s HTTP/1.1\r\n'
                   'Host: %s:%d\r\n'
                   'Upgrade: websocket\r\n'
                   'Connection: Upgrade\r\n'
                   'Sec-WebSocket-Key: %s\r\n'
                   'Sec-WebSocket-Version: 13\r\n'
                   '\r\n') % (self._path, self._host, self._port, key)
        try:
            sock.sendall(request.encode('ascii'))
            buf = b''
            while b'\r\n\r\n' not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise WSError('握手期间连接断开')
                buf += chunk
            head, _, rest = buf.partition(b'\r\n\r\n')
            self._rbuf = rest                    # 101 之后可能已跟着帧数据
            lines = head.decode('latin-1').split('\r\n')
            parts = lines[0].split()
            if len(parts) < 2 or parts[1] != '101':
                raise WSError('握手失败：%s' % lines[0])
            accept = None
            for line in lines[1:]:
                name, sep, value = line.partition(':')
                if sep and name.strip().lower() == 'sec-websocket-accept':
                    accept = value.strip()
            expected = base64.b64encode(
                hashlib.sha1((key + GUID).encode('ascii')).digest()).decode('ascii')
            if accept != expected:
                raise WSError('Sec-WebSocket-Accept 校验失败')
        except Exception:
            self._drop_socket()
            raise

    def send_text(self, text):
        """发一条文本消息（opcode 1、FIN、客户端帧必须掩码）。"""
        if self._sock is None:
            raise WSError('connection closed')
        self._send_frame(OP_TEXT, text.encode('utf-8'))

    def recv_text(self, timeout=None):
        """收一条完整文本消息（分片自动重组，收到 ping 自动回 pong）。

        timeout 为 None 时用构造时的默认超时；等待超时抛 TimeoutError，
        对端发 close 帧或断开抛 WSError('connection closed')。
        """
        sock = self._sock
        if sock is None:
            raise WSError('connection closed')
        sock.settimeout(self._timeout if timeout is None else timeout)
        parts = []
        try:
            while True:
                fin, opcode, payload = self._read_frame()
                if opcode == OP_PING:
                    self._send_frame(OP_PONG, payload)    # 收 ping 即回 pong，payload 原样
                    continue
                if opcode == OP_PONG:
                    continue                             # 本客户端不主动 ping，忽略
                if opcode in (OP_TEXT, OP_CONT):
                    parts.append(payload)
                    if fin:
                        return b''.join(parts).decode('utf-8')
                    continue
                if opcode == OP_CLOSE:
                    try:
                        self._send_frame(OP_CLOSE, payload)   # 按协议回一帧 close
                    except OSError:
                        pass                             # 对端已断，回不了就算了
                    self._drop_socket()
                    raise WSError('connection closed')
                if opcode == OP_BINARY:
                    raise WSError('收到二进制帧，本客户端只收文本')
                raise WSError('收到不支持的帧：opcode %d' % opcode)
        except socket.timeout:
            raise TimeoutError('等待消息超时') from None
        except OSError as exc:
            raise WSError('connection closed') from exc

    def close(self):
        """主动关闭：补发一帧 close 后断 TCP。幂等，重复调用无副作用。"""
        if self._sock is None:
            return
        try:
            self._send_frame(OP_CLOSE, b'')
        except OSError:
            pass
        self._drop_socket()

    # ---- 帧编解码 ----

    def _send_frame(self, opcode, payload, fin=True):
        """发一帧。客户端帧必须掩码：4 字节随机掩钥逐字节异或 payload。"""
        n = len(payload)
        mask = os.urandom(4)
        first = (0x80 if fin else 0x00) | opcode
        if n < 126:
            head = bytes([first, 0x80 | n])
        elif n <= 0xFFFF:
            head = bytes([first, 0x80 | 126]) + struct.pack('>H', n)
        else:
            head = bytes([first, 0x80 | 127]) + struct.pack('>Q', n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(head + mask + masked)

    def _read_frame(self):
        """读一帧并解开，返回 (fin, opcode, payload)；对端掩码与否都照解。"""
        head = self._recv_exact(2)
        fin = bool(head[0] & 0x80)
        opcode = head[0] & 0x0F
        masked = bool(head[1] & 0x80)
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack('>H', self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack('>Q', self._recv_exact(8))[0]
        mask = self._recv_exact(4) if masked else b''
        payload = self._recv_exact(length)
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return fin, opcode, payload

    def _recv_exact(self, n):
        """读足 n 字节（recv 可能短读），先消耗已缓冲的字节。"""
        while len(self._rbuf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise WSError('connection closed')
            self._rbuf += chunk
        data, self._rbuf = self._rbuf[:n], self._rbuf[n:]
        return data

    def _drop_socket(self):
        """断 TCP 并把连接标记为已关（此后收发都报 WSError）。"""
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
