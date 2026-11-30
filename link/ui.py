"""可视化界面：snapshot 把 data/ 组装成一份 JSON 快照（数据层），UiServer 起只听 127.0.0.1 的 http 服务
（页面本身与带令牌的 /api/state），run 是 link ui 的入口。

只读：本模块只读文件——不改名、不删除、不持目录锁，不调用任何收取类函数（poll_inbox、poll_spool、claim*）；
待收的消息留在收件箱里，等 agent 自己收取。Store(data_root) 与其它 link 命令一样，在新的或空的数据根下会建出
标准骨架目录；除此之外不写、不改名、不删除任何文件。正在被写、被挪走的文件读不到就当它不存在，下一轮刷新再看。
快照的字段（页面按它取值，名字固定）：
  now、router_alive、errors：当前时间、router 在不在线、读不出或不可用的记录（每项一个文件）；
  departments：每个部门（某台机器上的一个 harness）一块，按 (harness, machine) 排序，含 harness、machine、
    name（显示名：改过名是改过的名字，否则是 machine）、renamed（是否改过名）、doorkeeper（registered /
    last_patrol / stale）、agents；每个 agent 含 name、harness、desc、session_id、enrolled_at、last_seen、
    channel、pending、stuck、groups；
  groups：接着线的 agent 连成的一组，含 id（成员名用逗号连接）、members、wires（from / to）、truncated、messages；
    每条消息含 id、ts、from、kind、body、to（持有它的成员）、unread（它还在收件箱里的成员）。
http 服务：只监听 127.0.0.1；令牌用 secrets 生成，只存在服务进程的内存里，地址形如
http://127.0.0.1:<端口>/#token=<令牌>。只有两个路径：/ 返回页面本身（不含任何数据）；/api/state 验过令牌后
返回 snapshot 的 JSON，读数据出错回 500（原因在终端留一行，连续相同的只打一次）。
防线（拿不准一律拒绝）：Host 头不是 127.0.0.1:<端口> 或 localhost:<端口> 的 403；Authorization 头与
'Bearer <令牌>' 不是整串相等的 403；POST、PUT、DELETE、PATCH、HEAD 回 405，其余方法由标准库回 501，
同样是拒绝；其余路径 404；不返回 CORS 头；响应带 Cache-Control: no-store，页面响应另带 CSP。
"""
import json
import math
import secrets
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from link import ops, wake
from link.ported import now, read_text_retry, valid_key
from link.store import Store

# http 服务只监听本机回环地址：别的机器连不上
HOST = '127.0.0.1'
# 每个群只返回最近这么多条消息。它只限制响应的条数：_messages 每一轮仍要读取并解析归档里的每一个文件，耗时随
# 归档线性增长（约 0.14 毫秒一个文件）；读取的优化留待后续迭代（见《可视化界面设计.md》第 9 节）
MAX_MESSAGES = 200
INDEX = Path(__file__).resolve().parent / 'static' / 'index.html'


def _agent_records(store, errors) -> list[tuple[str, dict]]:
    """合法的 agent 记录：[(名字, 记录)]，按名字排序；读不出或不可用的报进 errors（'agents/<文件名>'）后跳过。

    读法复用 wake._readable_agents（读不出、读出来不是字典的它已经跳过，文件名交给 on_bad）。
    这里再验名字：记录里的 name 必须合法（valid_key）且与文件名一致——名字要拿来拼收件箱目录、
    当群号的成分，对不上就只报错，不用它。"""
    def on_bad(fname):
        errors.append('agents/' + fname)

    recs = []
    for fname, rec in wake._readable_agents(store, on_bad):
        name = rec.get('name')
        if name != fname[:-5] or not valid_key(name):
            errors.append('agents/' + fname)
            continue
        recs.append((name, rec))
    return sorted(recs, key=lambda r: r[0])


def _wires(store) -> list[tuple[str, str]]:
    """全部接线 [(from, to)]，从边文件名 <from>__<to>.json 解析（同 store.out_edges 的读法，不读文件内容）。

    两个名字都合法（valid_key）才算，自己接自己的不算线；对端在不在注册表由调用方过滤。"""
    wires = []
    for f in store.edges_dir.glob('*.json'):
        parts = f.name[:-5].split('__')
        if len(parts) != 2 or parts[0] == parts[1]:
            continue  # 不是 <a>__<b>.json 的形状，或自己接自己
        if valid_key(parts[0]) and valid_key(parts[1]):
            wires.append(tuple(parts))
    return wires


def _groups(names, wires) -> list[list[str]]:
    """连通块 [[成员, …], …]：把 agent 当点、接线当线（不分方向），连在一起的一组是一个群。

    成员排序，群与群之间按各自最小的成员排序；不足两个成员的不算群。
    wires 的两端都已在 names 里（调用方过滤过）。"""
    neighbors = {n: set() for n in names}
    for a, b in wires:
        neighbors[a].add(b)
        neighbors[b].add(a)
    seen = set()
    groups = []
    for start in sorted(names):
        if start in seen:
            continue
        block, stack = [], [start]
        seen.add(start)
        while stack:
            member = stack.pop()
            block.append(member)
            for other in neighbors[member]:
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        if len(block) > 1:
            groups.append(sorted(block))
    return groups


def _text(value, default):
    """记录里的一个文字字段（消息的 body、from、kind，agent 的 desc）：缺失或为 None 用 default，不是字符串的转成字符串。
    手写或损坏的文件里什么类型都可能有；快照对外承诺这几个字段一定是字符串，页面才不必再防。"""
    if value is None:
        return default
    return value if isinstance(value, str) else str(value)


def _finite_number(value):
    """是不是有限的数字：int 或 float，不含布尔值、NaN、Infinity。"""
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _time_or_none(value):
    """记录里的一个时间字段（最近活动、注册时间、巡检时间）：有限的数字、且绝对值小于 1e15 秒才原样给出，否则 None。
    不设上限的话任意大的整数会原样发出（它是合法 JSON），浏览器却把它读成 Infinity，时间显示成 NaN-NaN NaN:NaN；
    页面拿到 None 显示"未知"。"""
    return value if _finite_number(value) and abs(value) < 1e15 else None


def _messages(store, members) -> tuple[list[dict], bool]:
    """一个群的聊天记录 (消息, truncated)：逐个成员读它的收件箱与归档里的 *.json，按 id 去重。

    一条消息发给几个人，每人那里一份：to 是持有它的成员，unread 是它还在收件箱里的成员（都排序）。
    读不出、不是字典、id 不是字符串的跳过。from、body、kind 一定是字符串（_text：缺失或为 None 时
    前两个为 ''、kind 为 'msg'，别的类型转成字符串）；ts 不是时间戳（NaN、Infinity、别的类型，或大到浏览器
    会读成 Infinity 的数，见 _time_or_none）按 0.0——字段类型固定，整份快照也才能按合法 JSON 发出去。
    按 (ts, id) 升序，只留最后 MAX_MESSAGES 条；原总数超过 MAX_MESSAGES 时 truncated 为 True。"""
    found = {}  # id → (记录, 持有它的成员, 它还在收件箱里的成员)
    for member in members:
        folders = ((store.inbox_dir(member), True), (store.archive_dir(member), False))
        for folder, in_inbox in folders:
            for f in folder.glob('*.json'):
                try:
                    rec = json.loads(read_text_retry(f))
                except (OSError, ValueError):
                    continue  # 刚好被收走、被占用读不出，或内容不是 JSON：当它不存在
                mid = rec.get('id') if isinstance(rec, dict) else None
                if not isinstance(mid, str):
                    continue
                _rec, to, unread = found.setdefault(mid, (rec, set(), set()))
                to.add(member)
                if in_inbox:
                    unread.add(member)
    msgs = []
    for mid, (rec, to, unread) in found.items():
        ts = _time_or_none(rec.get('ts'))
        msgs.append({'id': mid, 'ts': 0.0 if ts is None else ts,
                     'from': _text(rec.get('from'), ''), 'kind': _text(rec.get('kind'), 'msg') or 'msg',
                     'body': _text(rec.get('body'), ''), 'to': sorted(to), 'unread': sorted(unread)})
    msgs.sort(key=lambda m: (m['ts'], m['id']))
    return msgs[-MAX_MESSAGES:], len(msgs) > MAX_MESSAGES


def _doorkeeper(store, key, ts, errors) -> dict:
    """部门标题栏的三个字段：registered、last_patrol、stale；key 是部门的键 (harness, machine)。

    值守记录现在只有一份，算 ops.DEFAULT_HARNESS 在这台机器上的那个部门的，别的部门一律未登记。
    last_patrol 不是时间戳（_time_or_none）按空值。读登记、判失联出错（文件读不出、不是 JSON、记录不是字典、
    last_patrol 不是数字）时只报 'doorkeeper.json'，按未登记处理。"""
    info = {'registered': False, 'last_patrol': None, 'stale': False}
    if key != (ops.DEFAULT_HARNESS, ops.this_machine()):
        return info
    try:
        rec = store.doorkeeper()
        if isinstance(rec, dict) and rec:
            # 先判失联再改 info：判失联要再读一次登记，可能抛错；它抛错时 info 还是"未登记"，不会被改了一半
            stale = wake.patrol_stale(store, ts)
            info.update(registered=True, last_patrol=_time_or_none(rec.get('last_patrol')), stale=stale)
    except (OSError, ValueError, TypeError, AttributeError):
        errors.append('doorkeeper.json')
    return info


def snapshot(store, ts=None) -> dict:
    """把 data/ 组装成一份快照（只读）；ts 省略时取当前时间。

    一个坏记录只报进 errors（每项一个文件），其余照常——不让一个坏文件拖垮整页。"""
    ts = now() if ts is None else ts
    errors = []
    try:
        router_alive = store.router_alive()
    except (OSError, ValueError, TypeError, AttributeError):
        # 心跳文件读不出、不是 JSON，或读出来不是字典、ts 不是数字：按不在线算，只报错不外抛
        router_alive = False
        errors.append('router.heartbeat')

    records = _agent_records(store, errors)
    names = {name for name, _rec in records}
    # 两端都在注册表里的线才进群：对端已不在的边文件不算群里的线
    wires = [w for w in _wires(store) if w[0] in names and w[1] in names]
    blocks = _groups(names, wires)
    # 连通块互不相交，一个 agent 最多在一个群里
    group_of = {name: ','.join(members) for members in blocks for name in members}

    try:
        stuck = set(wake.stuck(store))
    except (OSError, ValueError, TypeError, AttributeError):
        # 重试状态文件读不出、不是 JSON 或读出来形状不对；或某个记录的 name 含文件名非法字符——
        # wake.stuck 不验名字，拿它拼路径时抛 OSError。都按没有叫不醒的处理，只报错不外抛
        stuck = set()
        errors.append('wakestate')

    dept_names = ops.load_departments(store, errors)   # {harness: {machine: 名字}}：读不出时已报进 errors、当作没有
    by_department = {}
    for name, rec in records:
        harness, machine = ops.department_of(rec)
        by_department.setdefault((harness, machine), []).append({
            'name': name,
            'harness': harness,
            'desc': _text(rec.get('desc'), ''),
            'session_id': rec.get('session_id'),
            'enrolled_at': _time_or_none(rec.get('enrolled_at')),
            'last_seen': _time_or_none(rec.get('last_seen')),
            'channel': store.channel(name),  # 同 agent 自己执行 link me 看到的一致
            'pending': len(list(store.inbox_dir(name).glob('*.json'))),
            'stuck': name in stuck,
            'groups': [group_of[name]] if name in group_of else [],
        })

    # 部门按 (harness, machine) 排序，不按显示名：改名不挪动部门的位置
    departments = []
    for key in sorted(by_department):
        harness, machine = key
        display, renamed = ops.display_name(dept_names, harness, machine)
        departments.append({
            'harness': harness,
            'machine': machine,
            'name': display,
            'renamed': renamed,
            'doorkeeper': _doorkeeper(store, key, ts, errors),
            'agents': by_department[key],
        })
    groups = []
    for members in blocks:
        messages, truncated = _messages(store, members)
        inside = set(members)
        groups.append({
            'id': ','.join(members),
            'members': members,
            'wires': [{'from': a, 'to': b} for a, b in sorted(wires)
                      if a in inside and b in inside],
            'truncated': truncated,
            'messages': messages,
        })
    return {'now': ts, 'router_alive': router_alive, 'errors': errors,
            'departments': departments, 'groups': groups}


# ---- http 服务与防线 ----

# 页面响应的内容安全策略：页面是单个文件，脚本与样式都内联，数据请求只发往本服务，所以只放开这三样；
# 其余来源一概不许
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'")
# 拒绝时的正文：各一句中文说明（text/plain），不带请求里的任何内容
_DENIED = '拒绝访问\n'.encode('utf-8')         # 403：Host 不对或令牌不对，正文不区分是哪一个
_NOT_FOUND = '没有这个路径\n'.encode('utf-8')   # 404
_GET_ONLY = '只接受 GET\n'.encode('utf-8')      # 405
# /api/state 读数据出错时的正文：固定一句说明，不带异常内容（页面显示"读取失败"，下一轮重试）
_STATE_ERROR = json.dumps({'error': '读取数据失败，稍后重试'}, ensure_ascii=False).encode('utf-8')


class _Handler(BaseHTTPRequestHandler):
    """只处理两个请求：GET /（页面本身，不含任何数据）与 GET /api/state（验过令牌后的快照 JSON）。
    其余一律拒绝；拿不准的请求（头缺失、畸形、对不上）也一律拒绝。"""

    def do_GET(self):
        if not self._host_ok():   # 先验 Host：不对的请求连页面也不给
            self._reply(403, _DENIED)
            return
        # 路径取请求行里原样的目标，不用 self.path：标准库会先把开头的 // 折成 /（防开放重定向），
        # 而 // 不是我们认的两个路径之一，应当 404
        target = self.requestline.split()[1]
        path = target.split('#', 1)[0].split('?', 1)[0]   # 去掉 # 与 ? 之后的部分再比较
        if path == '/':
            self._reply(200, INDEX.read_bytes(), 'text/html; charset=utf-8', csp=True)
        elif path == '/api/state':
            self._state()
        else:
            self._reply(404, _NOT_FOUND)

    def do_POST(self):
        """POST、PUT、DELETE、PATCH、HEAD 都走这里（后四个是它的别名）：Host 不对 403，否则 405。"""
        if not self._host_ok():
            self._reply(403, _DENIED)
        else:
            self._reply(405, _GET_ONLY)

    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_POST

    def _host_ok(self):
        """Host 头恰好一行、且是 127.0.0.1:<端口> 或 localhost:<端口>；缺失、为空、重复、别的域名或别的端口都算不对。"""
        port = self.server.server_address[1]
        hosts = self.headers.get_all('Host') or []
        return len(hosts) == 1 and hosts[0] in ('127.0.0.1:%d' % port, 'localhost:%d' % port)

    def _state(self):
        """验过令牌再读快照。令牌：Authorization 头恰好一行、且与 'Bearer <令牌>' 整串相等才放行——不做任何解析、
        容错或大小写处理，重复的头也不放行；不相等 403。snapshot 抛任何异常、或快照序列化不成合法的 JSON
        （allow_nan=False：混进了 NaN 或 Infinity），都回 500，正文是固定的一句，不带异常内容；原因交给
        UiServer.report_state_error 在终端留一行。"""
        auths = self.headers.get_all('Authorization') or []
        if len(auths) != 1 or auths[0] != 'Bearer ' + self.server.token:
            self._reply(403, _DENIED)
            return
        try:
            state = snapshot(self.server.store)
            # allow_nan=False：混进 NaN 或 Infinity 时这里抛 ValueError，走下面 500 的路——
            # 不能回一份浏览器解析不了的 JSON（那样页面会把整份快照丢掉）
            body = json.dumps(state, ensure_ascii=False, allow_nan=False).encode('utf-8')
        except Exception as e:  # noqa: BLE001  读数据的错（含路径、文件名）不进正文，只打到终端
            self.server.report_state_error(e)
            self._reply(500, _STATE_ERROR, 'application/json; charset=utf-8')
            return
        self.server.last_state_error = None   # 快照成功：同一个错下次再出现要重新打
        self._reply(200, body, 'application/json; charset=utf-8')

    def _reply(self, status, body, content_type='text/plain; charset=utf-8', csp=False):
        """发一个响应：状态行、Content-Type、Content-Length、Cache-Control: no-store，页面另带 CSP 头。
        HEAD 的响应不带正文（HTTP 的规定），Content-Length 记 0。"""
        if self.command == 'HEAD':
            body = b''
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        if csp:
            self.send_header('Content-Security-Policy', CSP)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass  # 不往终端打访问日志：页面每 2 秒轮询一次，一条一条会刷屏


def _exc_brief(exc) -> str:
    """一个异常的简述：类型与消息。消息里的换行与连续空白压成一个空格，保证只占一行。"""
    return '%s: %s' % (type(exc).__name__, ' '.join(str(exc).split()))


def _error_line(exc) -> str:
    """一个异常在终端上的一行说明：固定的前缀，加上 _exc_brief。"""
    return '界面服务处理请求出错：%s' % _exc_brief(exc)


class UiServer(ThreadingHTTPServer):
    """界面的 http 服务：只监听 127.0.0.1；令牌只存在本进程的内存里（self.token），不写任何文件。
    令牌不能为空：空令牌时 'Bearer '（尾随空格）就能通过校验，所以构造时直接拒绝。"""

    # Windows 上 SO_REUSEADDR 会让两个进程绑同一个端口、请求被抢：关掉它，端口被占就报错
    allow_reuse_address = False

    def __init__(self, data_root, token, port=0):
        if not token:
            raise ValueError('token 不能为空')
        self.token = token
        self.store = Store(data_root)
        # 上一次快照出错时打到终端的那一行（None：上一次快照是成功的）；report_state_error 拿它去重
        self.last_state_error = None
        # 绑定失败抛 OSError，原样交给调用方（run 据此报"端口被占用"）
        super().__init__((HOST, port), _Handler)

    @property
    def url(self):
        """带令牌的地址：令牌在 # 后面，浏览器不会把它放进请求。"""
        return 'http://127.0.0.1:%d/#token=%s' % (self.server_address[1], self.token)

    def report_state_error(self, exc):
        """/api/state 读快照出错：往 stderr 留一行原因（响应正文里不带，页面只看到固定的一句）。
        连续相同的只打一次——页面每 2 秒轮询一次，同一个故障（比如数据目录指错了）不该每轮刷一行；
        快照成功一次后 _Handler 把 last_state_error 清空，这个错再出现时重新打。"""
        line = _error_line(exc)
        if line != self.last_state_error:
            print(line, file=sys.stderr)
            self.last_state_error = line

    def handle_error(self, request, client_address):
        """请求处理线程里逃出来的异常在这里收尾（socketserver 是在 except 里调它的）。
        客户端中途断开（操作者关标签页、刷新时浏览器取消请求）不算错，静默；
        其余只往 stderr 打一行（异常类型与消息）——真有 bug 仍要看得见，但不打整段 traceback。"""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        print(_error_line(exc), file=sys.stderr)


def make_server(data_root, token=None, port=0):
    """起服务但不开始服务循环（serve_forever 由调用方或测试另起线程跑）。token 省略时现生成一个。"""
    return UiServer(data_root, token or secrets.token_urlsafe(32), port)


def run(data_root, port=0):
    """`link ui` 的入口：起服务，打印一行地址并打开浏览器，服务到 Ctrl+C；返回退出码。

    端口不合法（不是 int、不在 0 到 65535 之间、或是 80）：往 stderr 报一句原因，不起服务、不开浏览器，返回 1。
    起服务出错（多半是 --port 指定的端口已被占用，也可能是数据目录建不了）：往 stderr 报一句
    （带系统给出的原因）、不开浏览器，返回 1。浏览器没能打开只往 stderr 留一行（地址已经打印过），照常服务。"""
    if type(port) is not int or not 0 <= port <= 65535:
        print('错误：--port 必须是 0 到 65535 之间的整数（0 表示自动挑一个空闲端口），收到的是 %r' % (port,),
              file=sys.stderr)
        return 1
    if port == 80:
        print('错误：--port 不能用 80：浏览器对 80 端口发的 Host 头不带端口号，界面服务的 Host 校验会拒绝所有请求，'
              '请换一个端口', file=sys.stderr)
        return 1
    try:
        server = make_server(data_root, port=port)
    except OSError as e:
        print('错误：界面服务起不来（端口可能已被占用，换一个端口再试）：%s' % e, file=sys.stderr)
        return 1
    print('link 界面：%s（Ctrl+C 停止）' % server.url)
    try:
        try:
            opened = webbrowser.open(server.url)
        except Exception as e:  # noqa: BLE001  打不开浏览器不算服务的错：留一行原因，照常服务
            print('没能自动打开浏览器（%s），请手动访问：%s' % (_exc_brief(e), server.url), file=sys.stderr)
        else:
            if not opened:
                print('没能自动打开浏览器，请手动访问：%s' % server.url, file=sys.stderr)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
