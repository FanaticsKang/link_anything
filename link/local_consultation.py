"""当前 Codex 任务与已配对 DSH 桌面会话之间的短期本机问答。"""
from contextlib import closing
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

from link import consult_runtime, desktop_observer, local_pairs, transcript
from link.consult_cli import _call
from link.desktop_consultation import LIFETIME, _id, _text
from link.ported import locked, read_json, write_json


def _report(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


class Exchange:
    """单线程处理一次问答。消息交出后即使应答丢失也不重发。"""

    def __init__(self, pair, body, valid):
        self.pair = pair
        self.valid = valid
        self.deadline = time.monotonic() + LIFETIME
        self.item = dict(id=_id(), body=body, reply=False)
        self.status = 'queued'
        self.done = False
        self.save = lambda *items: True

    def handle(self, data):
        if self.done or any(data.get(k) != v for k, v in self.pair.items()):
            return dict(error='unauthorized')
        if time.monotonic() >= self.deadline or not self.valid():
            self.done = True
            self.status = 'expired' if time.monotonic() >= self.deadline else 'revoked'
            return dict(error=self.status)
        before = self.status
        result = self._process(data)
        if result.get('error') or before == self.status:
            return result
        messages = []
        if data['op'] == 'reply':
            messages.append(('reply', data['body']))
        if self.status in ('answered', 'question'):
            messages.append(('answer', data['answer']))
            if self.status == 'question':
                messages.append(('question', data['question']))
        if not self.save(*messages):
            self.done, self.status = True, 'revoked'
            return dict(error=self.status)
        if messages and messages[0][0] == 'answer':
            _report(status='answered', id=data['id'], answer=data['answer'])
            if self.status == 'question':
                _report(status=self.status, id=self.item['id'], question=data['question'])
        return result

    def _process(self, data):
        op = data.get('op')
        if op == 'pull':
            if data.get('state') == 'closed':
                self.done = True
                self.status = 'waiting_confirmation'
                return dict(status=self.status)
            if self.status != 'queued' or data.get('state') == 'busy':
                return dict(status=self.status)
            if data.get('state') != 'idle':
                return dict(error='invalid')
            self.status = 'processing'
            return self.item.copy()
        if data.get('id') != self.item['id']:
            return dict(error='invalid')
        if op == 'reply' and self.status == 'question' and _text(data.get('body'), 8192):
            self.item.update(body=data['body'])
            self.status = 'queued'
            return dict(status=self.status)
        if op != 'result' or self.status != 'processing':
            return dict(error='invalid')
        if data.get('error') == 'busy':
            # 插件只在尚未调用 followup 时报告忙碌。投递结果未知时禁止重发。
            self.status = 'queued'
            return dict(status=self.status)
        if data.get('error'):
            self.done = True
            self.status = 'waiting_confirmation' if data['error'] == 'closed' else 'failed'
            return dict(status=self.status)
        answer, question = data.get('answer'), data.get('question', '')
        if not _text(answer, 8192) or (question != '' and not _text(question, 8192)):
            return dict(error='invalid')
        if not question:
            self.done = True
            self.status = 'answered'
            return dict(status=self.status)
        self.item = dict(id=_id(), reply=True)
        self.status = 'question'
        return dict(status=self.status, id=self.item['id'])


def _row(sid):
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').resolve()
    return dict(runtime='codex', home=str(home), sid=sid, root=str(Path.cwd()), archived=False)


def _turn(sid, cache):
    path = consult_runtime._local(_row(sid))
    result = transcript.load(cache, 'codex', Path.cwd(), sid, path)
    if result.get('task') == 'running':
        return cache['decoder'].turn


def _caller(sid, op, target):
    if (not sid or os.environ.get('DSH_SESSION_ID') or os.environ.get('CLAUDE_CODE_SESSION_ID')
            or os.environ.get('CODEX_THREAD_ID') != sid):
        return False
    return bool(consult_runtime.invocation(_row(sid), op, target))


def _valid(folder, pair):
    if 'uid' in pair:
        path = folder.parent / 'desktop_monitor.sqlite3'
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            current = local_pairs.resolve(db, _row(pair['codex']), target=pair['dsh'])
        if not current or current != pair:
            return False
        archived = desktop_observer._archives(Path(pair['home']))
        return archived is not None and pair['dsh'] not in archived
    if read_json(folder / 'dsh_plugin' / 'pair.json') != pair:
        return False
    path = folder.parent / 'desktop_monitor.sqlite3'
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
        rows = db.execute("SELECT home, root FROM sessions WHERE key=? AND runtime='dsh' "
                          "AND sid=? AND archived=0", (pair['key'], pair['dsh'])).fetchall()
    if len(rows) != 1 or rows[0][1] != pair['root']:
        return False
    archived = desktop_observer._archives(Path(rows[0][0]))
    return archived is not None and pair['dsh'] not in archived


class _Handler(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        if (self.path != '/api/desktop/qa_command' or 'Origin' in self.headers
                or self.headers.get_all('Authorization') != ['Bearer ' + server.token]
                or self.headers.get_content_type() != 'application/json' or 'Transfer-Encoding' in self.headers):
            return self.send_error(403)
        try:
            size = int(self.headers['Content-Length'])
            if not 0 < size <= 65536:
                return self.send_error(413)
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                return self.send_error(400)
        except (ValueError, TypeError, RecursionError):
            return self.send_error(400)
        if data.get('op') == 'reply' and not _caller(server.link.pair['codex'], 'reply', data.get('id')):
            result = dict(error='unauthorized')
        else:
            result = server.link.handle(data)
        raw = json.dumps(result, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _exchange(args, folder, pair, db):
    identity = dict(codex=pair['codex'], dsh=pair['dsh'])
    managed = db is not None
    address = folder / ('routes.json' if managed else 'local.json')
    if args.op == 'reply':
        routes = read_json(address, {})
        config = routes.get(pair['dsh']) if managed else routes
        if not config or not _caller(pair['codex'], 'reply', args.id):
            return dict(error='unauthorized')
        return _call(config, identity, op='reply', id=args.id, body=args.body)
    if args.target != pair['dsh'] or not _caller(pair['codex'], 'local', args.target):
        return dict(error='unauthorized')
    cache = {}
    turn = _turn(pair['codex'], cache)
    if not turn:
        return dict(error='inactive')

    def valid():
        return _valid(folder, pair) and _turn(pair['codex'], cache) == turn

    with HTTPServer(('127.0.0.1', 0), _Handler) as server:
        server.timeout = 1
        server.token = secrets.token_urlsafe(32)
        server.link = link = Exchange(identity, args.body, valid)
        job = link.item['id']
        config = dict(port=server.server_port, token=server.token, expires=time.time() + LIFETIME)
        if managed:
            config.update(identity, root=pair['root'])

        def save(*messages):
            if not managed:
                return True
            return local_pairs.record(db, pair['uid'], link.status, messages, job=job,
                                      question=link.item['id'] if link.status == 'question' else None,
                                      finished=link.done)

        link.save = save
        if managed and not local_pairs.claim(db, pair['uid'], job, config['expires'], args.body):
            return dict(error='busy')
        try:
            _report(status='queued', id=job)
            # 同一接收端按进入队列的时间一次处理一轮，反问期间仍由原任务持有。
            while True:
                if time.monotonic() >= link.deadline or not link.valid():
                    link.status = 'expired' if time.monotonic() >= link.deadline else 'revoked'
                    return dict(error=link.status)
                if not managed or local_pairs.first(db, pair['uid'], job):
                    with locked(folder):
                        routes = read_json(address, {}) if managed else {}
                        existing = routes.get(pair['dsh'], {}) if managed else read_json(address, {})
                        if not managed and existing.get('expires', 0) > time.time():
                            return dict(error='busy')
                        if managed:
                            # 只有数据库当前队首可发布地址。死进程遗留的端口不能阻塞新授权。
                            if not local_pairs.first(db, pair['uid'], job):
                                continue
                            routes[pair['dsh']] = config
                        write_json(address, routes if managed else config)
                        break
                time.sleep(.25)
            while not link.done:
                if time.monotonic() >= link.deadline or not link.valid():
                    link.status = 'expired' if time.monotonic() >= link.deadline else 'revoked'
                    break
                server.handle_request()
            if link.status in ('expired', 'revoked'):
                return dict(error=link.status)
            return dict(status='complete' if link.status == 'answered' else link.status)
        finally:
            if not link.done:
                link.done = True
                if link.status not in ('expired', 'revoked'):
                    link.status = 'failed'
                save()
            with locked(folder):
                entries = read_json(address, {})
                if managed and entries.get(pair['dsh']) == config:
                    del entries[pair['dsh']]
                    write_json(address, entries)
                elif not managed and entries == config:
                    address.unlink(missing_ok=True)


def run(args, root):
    folder = root.resolve() / 'desktop_observer' / 'consultation'
    path = folder.parent / 'desktop_monitor.sqlite3'
    try:
        if not _text(args.body, 8192):
            return dict(error='invalid')
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=2)) as db:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA foreign_keys=ON')
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_pairs'").fetchone():
                    sid = os.environ.get('CODEX_THREAD_ID')
                    if not sid:
                        return dict(error='unauthorized')
                    pair = local_pairs.resolve(db, _row(sid), getattr(args, 'target', None), getattr(args, 'id', None))
                    if not pair:
                        return dict(error='unauthorized' if args.op == 'reply' else 'not_paired')
                    if not _valid(folder, pair):
                        return dict(error='not_paired')
                    return _exchange(args, folder, pair, db)
        # 旧托盘尚未升级时沿用原配置。新库撤权后绝不回退到旧授权。
        pair = read_json(folder / 'dsh_plugin' / 'pair.json')
        if not pair or not _valid(folder, pair):
            return dict(error='not_paired')
        return _exchange(args, folder, pair, None)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, http.client.HTTPException):
        return dict(error='offline')
