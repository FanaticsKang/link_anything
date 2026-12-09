"""tests/cdp：通用 CDP 传输层（原 link/wbws.py 全文＋link/wbcdp.py 的 CDP 客户端层
＋原 tests/wbhelpers.py 的 FakeWSServer），2026-12-09 WorkBuddy 桥移除时搬来此处。

桥删后生产不再驱动 Chrome，本文件的唯一消费者是页面测试夹具（tests/uichrome.py 起
无头 Chrome 驱动真页面）——所以落在 tests/ 而不是 link/：生产不留无消费者的代码。
代码原样搬运，只调 import（wbws 并入同文件后 CDPPage 对 WSClient 的引用不再跨模块）。

传输层（find_page / CDPPage）：目标发现与按 id 关联的命令收发，不懂上层
页面语义。find_page 向 Chrome 调试端口的 /json/list 要目标列表，挑第一个
type 为 page 且 url 含目标特征的 webSocketDebuggerUrl；CDPPage 把
WSClient 当通道：send 每次自增 id 发 {'id','method','params'}，循环收
帧直到 id 对上——中途到达的无 id 事件通知不是这趟命令的回音，跳过继续等；
收到 error 抛 CDPError。等待响应超时＝整趟 send 失败：超时后流里可能残留半
帧，续读会把余字节错当帧头（recv 的语义），所以当场关掉连接作废，
上层换新连接重来，本层不做重试。evaluate 包一层 Runtime.evaluate
(returnByValue=True)，页面脚本抛错（exceptionDetails）转 CDPError。

WebSocket 客户端：只做 ws 传输，不懂上层协议。handshake() 发 HTTP 升级请求并
校验 101 与 Sec-WebSocket-Accept；send_text/recv_text 按帧收发文本——客户端→
服务器帧一律掩码（RFC 6455 要求），长度 7 位/16 位/64 位三档；recv_text 里收到
ping 自动回 pong、pong 忽略、分片重组后再返回；对端发 close 帧则回一帧 close 再
抛 WSError('connection closed')，等待超时抛 TimeoutError。逐块读足长度
（recv 可能短读），接收时连握手响应尾巴一起缓冲。纯标准库实现。

FakeWSServer：回环假 WebSocket 服务器（cdp 测试的对端）。listen 127.0.0.1 随机
端口、accept 一次、自己完成 HTTP 升级握手（回 101＋按对端 Sec-WebSocket-Key 算出
的 Accept）。握手完成后两种用法：①构造时注入 handler，它在服务器线程里跑（收到
的参数就是 server 自身，用 server.send_frame / server.read_frame 驱动对端，适合要
与客户端并发交互的用例）；②不给 handler，服务器挂起等 stop()，测试线程直接用
send_frame / read_frame 驱动。帧规则与客户端一致但服务端不掩码；read_frame 会解
开客户端帧的掩码，并把该帧是否带掩码位记到 last_frame_masked（供测试钉「客户端→
服务器帧必须掩码」）。断言一律写在各 test 文件里。
"""
import base64
import hashlib
import json
import os
import socket
import struct
import threading
import urllib.parse
import urllib.request

# ================= WebSocket 客户端（原 link/wbws.py） =================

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


# ================= CDP 客户端层（原 link/wbcdp.py 前半） =================


class CDPError(Exception):
    """CDP 调用层错误：响应报 error、传输失败、超时作废、响应不是 JSON。"""


class ConnectError(CDPError):
    """连接不上 CDP 端点：发现请求失败、握手失败、找不到目标页面。"""


def find_page(port, url_pattern, timeout=10.0):
    """GET http://127.0.0.1:<port>/json/list，返回第一个匹配页面的调试 ws 地址。

    匹配条件：type=='page' 且 url_pattern 是 entry['url'] 的子串，取第一个。
    连不上、响应不是合法 JSON、没有匹配项，都抛 ConnectError。回环调试端口
    不走系统代理——urllib 默认会读系统代理，常驻代理（Clash 之类）会把回环
    请求路由出去，这里显式建空代理的 opener 直连。
    """
    url = 'http://127.0.0.1:%d/json/list' % port
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            data = resp.read()
    except OSError as exc:                     # URLError/HTTPError/socket 错误都在 OSError 旗下
        raise ConnectError('连不上 CDP 调试端口：%s' % exc) from exc
    try:
        entries = json.loads(data.decode('utf-8'))
    except ValueError as exc:                  # 含 UnicodeDecodeError（也是 ValueError）
        raise ConnectError('/json/list 返回的不是合法 JSON：%s' % exc) from exc
    if not isinstance(entries, list):
        raise ConnectError('/json/list 返回的不是目标列表')
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get('type') != 'page' or url_pattern not in entry.get('url', ''):
            continue
        ws_url = entry.get('webSocketDebuggerUrl')
        if ws_url:
            return ws_url
    raise ConnectError('没有 url 含「%s」的 page 目标' % url_pattern)


class CDPPage:
    """一条 CDP 命令通道：一个 ws 连接上按自增 id 一问一答。"""

    def __init__(self, ws_url, timeout=10.0):
        """解析 ws://host:port/path 并立即完成握手；连不上或握手失败抛 ConnectError。"""
        try:
            parsed = urllib.parse.urlsplit(ws_url)
            port = parsed.port
        except ValueError as exc:              # 端口段不是数字等
            raise CDPError('ws 地址不合法：%s' % ws_url) from exc
        if parsed.scheme != 'ws' or not parsed.hostname or port is None:
            raise CDPError('ws 地址不合法：%s' % ws_url)
        self._ws = WSClient(parsed.hostname, port, parsed.path or '/', timeout=timeout)
        self._id = 0
        try:
            self._ws.handshake()
        except (WSError, OSError) as exc:  # handshake 前段的连接错误不包 WSError
            raise ConnectError('CDP websocket 连不上：%s' % exc) from exc

    def send(self, method, params=None):
        """发一条命令并等到它自己的响应，返回 result 字段；失败抛 CDPError。

        无 id 的事件通知（以及迟到的旧响应）不是这趟的回音，跳过继续等；
        响应带 error 抛 CDPError。等待超时视作整趟失败并当场作废连接——
        超时后流里可能残留半帧，续读会错位，上层必须换新连接重发。
        """
        self._id += 1
        req_id = self._id
        request = {'id': req_id, 'method': method, 'params': params or {}}
        try:
            self._ws.send_text(json.dumps(request, ensure_ascii=False))
        except (WSError, OSError) as exc:
            self._ws.close()                   # 发送半途失败同样会弄脏流，作废
            raise CDPError('发送 %s 失败：%s' % (method, exc)) from exc
        while True:
            try:
                text = self._ws.recv_text()
            except TimeoutError:
                self._ws.close()               # 超时＝连接作废，不得在同一 socket 上续读
                raise CDPError('等待 %s（id=%d）响应超时，连接作废' % (method, req_id)) from None
            except (WSError, OSError) as exc:
                raise CDPError('等待 %s 响应时连接断开：%s' % (method, exc)) from exc
            try:
                message = json.loads(text)
            except ValueError as exc:
                raise CDPError('收到非 JSON 响应：%r' % text[:200]) from exc
            if not isinstance(message, dict) or message.get('id') != req_id:
                continue                       # 事件通知或别人的响应：不是这趟的回音
            if 'error' in message:
                err = message['error'] if isinstance(message['error'], dict) else {}
                raise CDPError('%s 调用失败：%s' % (method, err.get('message', message['error'])))
            return message.get('result', {})

    def evaluate(self, expr):
        """在页面里执行 JS 表达式并取回值（Runtime.evaluate，returnByValue）。

        exceptionDetails 存在＝页面脚本抛了异常，转成 CDPError；正常时返回
        result.value（无值则为 None）。
        """
        result = self.send('Runtime.evaluate', {'expression': expr, 'returnByValue': True})
        details = result.get('exceptionDetails')
        if details:
            text = details.get('text', details) if isinstance(details, dict) else details
            raise CDPError('Runtime.evaluate 执行抛错：%s' % text)
        return (result.get('result') or {}).get('value')

    def close(self):
        """关掉这条 ws 通道（幂等，重复调用无副作用）。"""
        self._ws.close()


# ================= 假 WebSocket 服务器（原 tests/wbhelpers.py） =================

# 与上面 WSClient 用的 GUID 同值；这里故意独立定义——假服务器不复用被测代码的常量
FAKE_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'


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
        digest = hashlib.sha1((key + FAKE_GUID).encode('ascii')).digest()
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
