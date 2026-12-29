"""原生会话的独立通讯入口。"""
import argparse
import http.client
import json
import time
import uuid

from link import mail_files, mail_store as mail, mail_sync


def _parse(argv):
    parser = argparse.ArgumentParser(prog='link mail', allow_abbrev=False)
    parser.add_argument('--json', action='store_true')
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('contacts', 'connect', 'connections', 'disconnect', 'send', 'reply', 'inbox', 'history',
                    'take'):
        sub = commands.add_parser(command, allow_abbrev=False)
        sub.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
        if command in ('connect', 'disconnect', 'send', 'reply'):
            sub.add_argument('target')
        if command in ('send', 'reply'):
            sub.add_argument('--body', required=True)
            sub.add_argument('--type', choices=('message', 'request', 'notify'), default='message',
                             help='A notify message needs no courtesy reply.')
            sub.add_argument('--image', action='append', default=[])
            sub.add_argument('--file', action='append', default=[])
        if command in ('send', 'history'):
            sub.add_argument('--conversation')
        if command == 'history':
            sub.add_argument('--before', type=int)
        if command == 'take':
            sub.add_argument('--event', required=True)
    return parser.parse_args(argv)


def local_items(store, items):
    for item in items:
        item['attachments'] = [{'path': str(mail_files.path(store, item, a).resolve())}
                               for a in item.get('attachments', [])]
    return {'items': items}


def _recipient(store, target, scope):
    parts = target.split('/')
    if len(parts) == 3 and all(parts):
        return dict(zip(('user_id', 'device_id', 'agent_id'), parts))
    cards = mail_sync.call(store, 'contacts', {}, scope=scope)['contacts']
    matches = [card for card in cards if card['name'] == target]
    if len(matches) != 1:
        raise ValueError('Specify user/device/agent.')
    return {key: matches[0][key] for key in ('user_id', 'device_id', 'agent_id')}


def _send(store, session, agent, args):
    if not args.body.strip() or len(args.body) > 32000:
        raise ValueError('Invalid body.')
    if args.command == 'reply':
        source = mail.reply_target(store, session, args.target)
        item = dict(connection_id=source['connection_id'], recipient=source['sender'],
                    conversation_id=source['conversation_id'], reply_to=args.target)
    else:
        peer = mail.connections(store, session, lookup=args.target)
        if not peer:
            rows = mail_sync.call(store, 'connections', agent)['connections']
            mail.connections(store, session, refresh=rows)
            peer = mail.connections(store, session, lookup=args.target)
        if not peer:
            raise ValueError('Unknown connection.')
        item = dict(connection_id=args.target, recipient=peer, reply_to=None)
        item['conversation_id'] = args.conversation or uuid.uuid4().hex
    files = mail_files.snapshot(store, args.image, 'images') if args.image else []
    if args.file:
        files.extend(mail_files.snapshot(store, args.file))
    item.update(kind=args.type, body=args.body, created_at=time.time(), attachments=files)
    message_id = mail.enqueue(store, session, item)
    return dict(message_id=message_id, conversation_id=item['conversation_id'], status='pending')


def _notice(db, store, session):
    mail._scope(db, store)
    owner = mail.bound_identity(db, session['agent_id'])
    key = (owner['agent_id'], owner['binding_version'])
    db.execute('INSERT OR IGNORE INTO mail_notices(agent_id,version) VALUES(?,?)', key)
    row = db.execute('SELECT * FROM mail_notices WHERE agent_id=? AND version=?', key).fetchone()
    if not row:
        raise ValueError('Mail binding changed.')
    return row


def handover(store, session):
    with mail.transaction(store) as db:
        row = _notice(db, store, session)
        if not row['handover']:
            return None
        if mail.needs_handover(db, session['agent_id']):
            return row['handover']
        db.execute('UPDATE mail_notices SET handover=NULL WHERE agent_id=?', (row['agent_id'],))
        return None


def take(store, session, event):
    if event and event.startswith('h'):
        with mail.transaction(store) as db:
            row = _notice(db, store, session)
            if row['handover'] != event:
                raise ValueError('Invalid handover.')
            db.execute('UPDATE mail_notices SET handover=NULL WHERE agent_id=?', (row['agent_id'],))
            return []
    if not event or mail_sync.check(store, session) != event:
        raise ValueError('Invalid mail event.')
    return mail.take(store, session, event)


def _run(args, store, session):
    owner = mail.identity(store, session)
    agent = dict(agent_id=owner['agent_id'])
    command = args.command
    if command == 'history':
        return local_items(store, mail.history(store, session, args.conversation, args.before))
    if command == 'inbox':
        return {'items': mail.inbox(store, session), 'event': mail.event(store, session),
                'handover': handover(store, session)}
    if command == 'take':
        items = take(store, session, args.event)
        if not items:
            return {'handover': 'Check history and verify prior actions before continuing pending requests.'}
        return local_items(store, items)
    if command in ('send', 'reply'):
        return _send(store, session, agent, args)
    if command == 'connect':
        scope = mail.context(store)
        peer = _recipient(store, args.target, scope)
        # 查名期间可能换绑后又切回，必须复核原账号实例和绑定版本。
        with mail.transaction(store) as db:
            mail._scope(db, store, scope)
            if mail.bound_identity(db, session['agent_id']) != owner:
                raise ValueError('Mail binding changed.')
        result = mail_sync.call(store, command, dict(agent, recipient=peer), scope=scope)
        mail.connections(store, session, add=(result['connection_id'], peer))
        return {'connection_id': result['connection_id']}
    if command == 'disconnect':
        mail_sync.call(store, command, dict(agent, connection_id=args.target))
        mail.connections(store, session, remove=args.target)
        return {'connection_id': args.target}
    rows = mail_sync.call(store, command, {} if command == 'contacts' else agent)[command]
    if command == 'connections':
        mail.connections(store, session, refresh=rows)
    return {command: rows}


def main(argv, store, session):
    args = _parse(argv)
    try:
        result = _run(args, store, session)
    except (ValueError, OSError, http.client.HTTPException) as exc:
        print(json.dumps({'error': str(exc)}))
        return 1
    print(json.dumps(result, indent=None if args.json else 2))
    return 0
