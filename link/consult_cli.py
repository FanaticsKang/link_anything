"""已授权原会话的本机提问入口。命令不接触 Center 或工作台凭据。"""
import argparse
import http.client
import json
import os
from pathlib import Path
import secrets
import sys
import time

from link.ported import read_json

DEVICE_OPS = ('pairs', 'send', 'respond', 'result')


def _call(config, identity, *, device=False, **payload):
    conn = http.client.HTTPConnection('127.0.0.1', config['port'], timeout=5)
    try:
        headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + config['token']}
        # 原本机 DSH 的回报也叫 result，按入口选择路由，不能只看操作名。
        action = 'device_command' if device else 'qa_command'
        raw = json.dumps(identity | payload, ensure_ascii=False).encode()
        if device and len(raw) > 65536:
            return dict(error='body_too_large')
        conn.request('POST', '/api/desktop/' + action, raw, headers)
        response = conn.getresponse()
        if response.status != 200:
            return dict(error='request_failed')
        return json.loads(response.read())
    finally:
        conn.close()


def main(argv, root):
    parser = argparse.ArgumentParser(prog='link consult', allow_abbrev=False)
    commands = parser.add_subparsers(dest='op', required=True)
    discover = commands.add_parser('discover', help='Find authorized agents')
    discover.add_argument('query', nargs='?', default='')
    ask = commands.add_parser('ask', help='Ask one discovered agent')
    ask.add_argument('target', help='Agent ID')
    ask.add_argument('--cap', required=True)
    ask.add_argument('--body', required=True, help='Question, or - for stdin')
    ask.add_argument('--conversation')
    collect = commands.add_parser('collect', help='Wait for an existing answer')
    collect.add_argument('id')
    local = commands.add_parser('local', help='Ask the paired local DSH session')
    local.add_argument('target')
    reply = commands.add_parser('reply', help='Answer a local follow-up question')
    reply.add_argument('id')
    commands.add_parser('pairs', help='List this session’s cross-device pairs')
    send = commands.add_parser('send', allow_abbrev=False, help='Send one message to a paired session')
    send.add_argument('pair_id')
    respond = commands.add_parser('respond', allow_abbrev=False, help='Answer a follow-up in the original turn')
    respond.add_argument('question_id')
    commands.add_parser('result', help='Read progress or a result').add_argument('message_id')
    for cmd in (local, reply, send, respond):
        cmd.add_argument('--body', required=True, help='Message, or - for stdin')
    for cmd in (ask, collect):
        cmd.add_argument('--timeout', type=int, default=300, help='Seconds to wait (0-600)')
    args = parser.parse_args(argv)
    timeout = vars(args).pop('timeout', 0)
    if not 0 <= timeout <= 600:
        parser.error('Timeout must be between 0 and 600 seconds.')
    if getattr(args, 'body', None) == '-':
        args.body = sys.stdin.read()
    if args.op in ('local', 'reply'):
        from link import local_consultation
        result = local_consultation.run(args, root)
        print(json.dumps(result), flush=True)
        return int(result.get('status') != ('complete' if args.op == 'local' else 'queued'))
    try:
        device = args.op in DEVICE_OPS
        folder = 'collaboration' if device else 'consultation'
        config = read_json(root / 'desktop_observer' / folder / 'command.json')
        sid = os.environ.get('CODEX_THREAD_ID')
        if not config:
            result = dict(error='offline')
        elif not sid or os.environ.get('CLAUDE_CODE_SESSION_ID') or os.environ.get('DSH_SESSION_ID'):
            result = dict(error='unauthorized')
        else:
            home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').resolve()
            identity = dict(runtime='codex', sid=sid, home=str(home), cwd=str(Path.cwd()))
            if not device:
                identity['client'] = secrets.token_hex(16)
            result = _call(config, identity, device=device, **vars(args))
            deadline = time.monotonic() + timeout
            while (result.get('status') in ('sending', 'queued', 'waiting_confirmation', 'processing')
                   and time.monotonic() < deadline):
                if args.op == 'ask':
                    print(json.dumps(result), flush=True)
                    args.op = 'collect'
                time.sleep(min(.5, max(0, deadline - time.monotonic())))
                result = _call(config, identity, op='collect', id=result['id'])
    except (OSError, http.client.HTTPException, TypeError, KeyError, ValueError):
        result = dict(error='offline')
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if not device and result.get('status') == 'answered':
        # 输出成功后确认。确认丢失时允许原调用者重取，未确认正文同样受截止时间约束。
        try:
            _call(config, identity, op='received', id=result['id'])
        except (OSError, http.client.HTTPException, ValueError):
            pass
    return int('error' in result or result.get('status') == 'failed')
