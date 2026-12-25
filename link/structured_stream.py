"""本机独立对话的逐行协议、工具配对、权限与消息快照。"""
import ctypes
import json
import os
import queue
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

from link import terminal


BUSY = ('running', 'tool', 'permission', 'question', 'interrupting')


def key():
    return uuid.uuid4().hex


def summary(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


class Stream:
    def __init__(self, runtime, root, target, protocol):
        self.runtime, self.root, self.target, self.protocol = runtime, root, target, protocol
        self.provider, self.model = target['provider'], target['model']
        self.temp = tempfile.TemporaryDirectory(prefix='link-structured-', ignore_cleanup_errors=True)
        self.folder = Path(self.temp.name)
        self.process = self.job = None
        self.changed = threading.Condition()
        self.outbox = queue.SimpleQueue()
        self.pending = {}
        self.status, self.error = 'starting', ''
        self.revision = 0
        self.exited = self.resumable = False
        self.sid = self.turn = ''
        self.turns, self.cards = [], []
        self.items, self.usage, self.features = {}, {}, {}
        self.features.update(images=False, plan=False, efforts=[], commands=[], fork=False, rewind=False, steer=False)

    def start(self, argv, env):
        self.process = subprocess.Popen(argv, cwd=self.root, env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if os.name == 'nt':
            # 与 PTY 采用相同的作业对象，连同 npm 启动的子进程一起回收。
            self.job = terminal._own_process_tree(self)
        self.reader = threading.Thread(target=self._drain, daemon=True)
        self.writer = threading.Thread(target=self._write, daemon=True)
        self.writer.start()
        self.reader.start()

    @property
    def pid(self):
        return self.process.pid

    def isalive(self):
        return self.process.poll() is None

    def _write(self):
        try:
            while (packet := self.outbox.get()) is not None:
                self.process.stdin.write(json.dumps(packet, ensure_ascii=False).encode() + b'\n')
                self.process.stdin.flush()
        except (OSError, ValueError):
            self.stop('结构化会话写入失败')

    def _drain(self):
        try:
            for line in self.process.stdout:
                if not line.strip():
                    continue
                packet = json.loads(line)
                if not isinstance(packet, dict):
                    break
                with self.changed:
                    if self.exited:
                        return
                    if packet.get('type') == 'control_response':
                        response = packet['response']
                        packet = dict(id=response['request_id'], result=response.get('response', {}),
                                      error=response.get('subtype') != 'success')
                    if 'id' in packet and 'method' not in packet:
                        receiver = self.pending.pop(packet['id'], None)
                        if receiver:
                            receiver(packet)
                    else:
                        self.protocol.receive(self, packet)
                    self.revision += 1
                    self.changed.notify_all()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, IndexError):
            # 异常原文可能包含账号、命令或会话正文。
            pass
        finally:
            self.stop('本机 CLI 已退出或返回了无效的协议消息')

    def stop(self, error=''):
        with self.changed:
            if self.exited:
                return
            self.finish('failed' if error else 'closed', error)
            self.outbox.put(None)
            if self.job:
                ctypes.windll.kernel32.TerminateJobObject(self.job, 1)
                ctypes.windll.kernel32.CloseHandle(self.job)
            if self.process:
                if self.isalive():
                    self.process.kill()
                self.process.wait(timeout=4)
            self.exited = True
            self.changed.notify_all()
        for worker in (getattr(self, 'reader', None), getattr(self, 'writer', None)):
            if worker and worker != threading.current_thread():
                worker.join(1)
        if self.process:
            self.process.stdin.close()
            self.process.stdout.close()
        self.temp.cleanup()

    def post(self, **packet):
        if self.exited:
            raise RuntimeError('会话已退出')
        if self.runtime == 'dsh':
            packet['jsonrpc'] = '2.0'
        self.outbox.put(packet)

    def request(self, method, params, receiver):
        uid = key()
        self.pending[uid] = receiver
        if self.runtime == 'claude':
            self.post(type='control_request', request_id=uid, request=dict(params, subtype=method))
        else:
            self.post(id=uid, method=method, params=params)

    def request_interrupt(self, method, params):
        turn, status = self.turn, self.status

        def received(packet):
            if not packet.get('error') or self.status != 'interrupting' or turn != self.turn:
                return
            self.status = self.cards[0][1]['kind'] if self.cards else 'tool' if status == 'tool' else 'running'
            self.error = 'CLI 拒绝中断，请继续处理本轮请求'

        self.request(method, params, received)

    def call(self, method, params, timeout=20):
        replies = []
        with self.changed:
            self.request(method, params, replies.append)
            self.changed.wait_for(lambda: replies or self.exited, timeout)
            if self.exited or not replies:
                raise RuntimeError(f'本机 CLI 在 {method} 时退出或未在时限内响应')
            result = replies[0].get('result')
            if replies[0].get('error') or not isinstance(result, dict):
                raise RuntimeError(f'本机 CLI 拒绝了 {method}，请检查版本、登录或会话配置')
            return result

    def message(self, role, text, item_id='', **extra):
        # 原生标识仅在本轮中配对，两个相同文本也应分别显示。
        item = self.items.get(item_id) if item_id else None
        if item is None:
            item = dict(id=key(), role=role, text=text)
            self.turns.append(item)
            if item_id:
                self.items[item_id] = item
        item.update(text=text, **extra)
        return item

    def tool(self, call_id, name, text, **extra):
        if not call_id:
            return
        previous = self.items.get(call_id, {})
        name = name or previous.get('name', '')
        desc = text or previous.get('text', '') or name
        self.message('tool', desc, call_id, name=name, call_id=call_id, **extra)
        if self.status not in ('running', 'tool'):
            return
        self.status = 'running' if extra.get('status') in ('completed', 'failed', 'declined') else 'tool'

    def prompt(self, wire_id, title, text, answer, options=(), questions=()):
        if self.status not in BUSY:
            return
        # 同一请求的选项变化后生成新卡，旧页面不能再回答。
        self.dismiss(wire_id)
        kind = 'question' if questions else 'permission'
        if not options and not questions:
            title = '停止本轮后可尝试转回终端'
        card = dict(id=key(), kind=kind, title=title, text=text, questions=list(questions),
                    options=[dict(id=code, label=label) for code, label in options])
        self.cards.append((wire_id, card, answer))
        if self.status != 'interrupting':
            self.status = self.cards[0][1]['kind']

    def dismiss(self, wire_id):
        self.cards = [entry for entry in self.cards if entry[0] != wire_id]
        if self.status in ('permission', 'question'):
            self.status = self.cards[0][1]['kind'] if self.cards else 'running'

    def answer(self, data):
        if self.status == 'interrupting':
            raise RuntimeError('请等待中断结果')
        if not self.cards or self.cards[0][1]['id'] != data.get('card_id'):
            raise RuntimeError('授权或问答已过期')
        wire_id, card, respond = self.cards[0]
        value = data.get('option_id')
        if card['questions']:
            answers = data.get('answers')
            if not isinstance(answers, dict) or len(answers) != len(card['questions']):
                raise ValueError('请回答所有问题')
            value = {}
            for question in card['questions']:
                qid = question['id']
                choices = answers.get(qid)
                if not isinstance(choices, list) or not choices or not question['multiple'] and len(choices) != 1:
                    raise ValueError('回答数量无效')
                labels = {opt['id']: opt['label'] for opt in question['options']}
                if any(not isinstance(c, str) or not c.strip() or c not in labels and not question['freeform']
                       for c in choices):
                    raise ValueError('回答不在可选范围内')
                value[qid] = [labels.get(c, c) for c in choices]
        elif value not in [opt['id'] for opt in card['options']]:
            raise ValueError('授权选项无效')
        respond(value)
        self.dismiss(wire_id)

    def finish(self, status, error=''):
        self.status, self.error = status, error
        self.turn = ''
        self.cards.clear()
        self.revision += 1
