"""桌面观察器启动入口及独立通信命令。"""
import argparse
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)


CHANNEL_CN = {'send': '只能发', 'recv': '只能收', 'both': '双向', 'none': '未接线'}
DATA_ROOT = Path.home() / '.link_anything' / 'data'
PY = Path(sys.executable).as_posix()
SELF = Path(__file__).resolve().as_posix()


def _data_root():
    return Path(os.environ.get('LINK_DATA') or DATA_ROOT)


def _store():
    from link.store import Store
    return Store(_data_root())


def _stamp(ts):
    return time.strftime('%H:%M:%S', time.localtime(ts or 0))


def require_session():
    """取环境里的会话 ID；缺失打印错误并返回 None（调用方 return 1）。"""
    sid = os.environ.get('ZCODE_SESSION_ID') or ''
    if not sid:
        print('错误：缺少 ZCODE_SESSION_ID（不在 zcode 会话内执行？）', file=sys.stderr)
        return None
    return sid


def _warn_router(store):
    if not store.router_alive():
        print('router 不在线，消息/注册将在其启动后处理。')


def _auto_name(store):
    taken = {r['name'] for r in store.list_agents()}
    n = 1
    while 's%d' % n in taken:
        n += 1
    return 's%d' % n


def _cmd_register(args):
    from link.ported import valid_key
    sid = require_session()
    if not sid:
        return 1
    store = _store()
    if args.harness is not None and not valid_key(args.harness):
        print('错误：部门名不合法（只允许字母、数字、下划线、连字符，长度不超过 80）：%r' % args.harness,
              file=sys.stderr)
        return 1
    name = args.name or _auto_name(store)
    # machine 盖本机身份：中心是 'local'，对面是自己的机器名（machine.json），router 落记录时带上
    store.enqueue_reg(name, sid, store.machine_token() or 'local',
                      args.desc or '', args.harness or '')
    print('注册请求已入队（名字 %s）。' % name)
    _warn_router(store)
    return 0


def _body_of(args) -> str:
    """--body 的内容：- 读标准输入；没给 --body 时，带了 --file 就当空串（不去读标准输入——发个文件不该卡在等输入上），
    否则照旧读标准输入。"""
    if args.body is None and getattr(args, 'file', None):
        return ''
    if args.body not in (None, '-'):
        return args.body
    if hasattr(sys.stdin, 'buffer') and not sys.stdin.isatty():
        return sys.stdin.buffer.read().decode('utf-8-sig').replace('\r\n', '\n')
    return sys.stdin.read()


def _attach(paths):
    """把 --file 的每个文件放进文件库，返回取件单（[{sha, name, size, type}]）。
    超个数、任一个入不了库：打印中文原因、回收已经入库的（这条消息发不出，不留孤儿文件）、
    返回 None——调用方什么都不入队。"""
    from link import blobs
    if len(paths) > blobs.MAX_FILES:
        print('错误：一条消息最多带 %d 个文件（现在是 %d 个），这条消息没有发出。'
              % (blobs.MAX_FILES, len(paths)), file=sys.stderr)
        return None
    store = _store()
    files = []
    for raw in paths:
        try:
            files.append(blobs.add(store, raw))
        except blobs.BlobError as e:
            if e.code == 'storefull':
                print('错误：文件库已满（上限 %s），发送被拒：请操作者清理。'
                      % blobs.human(blobs.BLOB_CAP), file=sys.stderr)
            else:
                print('错误：%s，这条消息没有发出。' % e, file=sys.stderr)
            for f in files:                     # 已经入库的回收：消息没发出去，不占库也不留孤儿
                try:
                    blobs.path_of(store, f['sha']).unlink()
                except OSError:
                    pass
            return None
    return files


def _attached(files) -> str:
    """入队回执里附件的那半句：「，附件 2 个共 204.8 MB」；没有附件是空串。"""
    from link import blobs
    if not files:
        return ''
    return '，附件 %d 个共 %s' % (len(files), blobs.human(sum(f['size'] for f in files)))


def _note_files(files) -> None:
    if files:
        print('带附件的消息要等文件送到对方那台电脑才投递，大文件会慢一些。')


def _cmd_send(args):
    sid = require_session()
    if not sid:
        return 1
    store = _store()
    rec = store.agent_by_session(sid)
    if rec is None:
        print('错误：本会话尚未注册（先执行 register）。', file=sys.stderr)
        return 1
    files = _attach(args.file)
    if files is None:
        return 1
    body = _body_of(args)
    if files and not body.strip():
        body = '发送了 %d 个文件：%s' % (len(files), '、'.join(f['name'] for f in files))
    msg = store.enqueue_msg(rec['name'], body.strip(), files)
    print('已入队（编号 %s%s）。' % (msg['id'], _attached(files)))
    _note_files(files)
    _warn_router(store)
    return 0


def _cmd_inbox(_args):
    from link import blobs
    sid = require_session()
    if not sid:
        return 1
    store = _store()
    rec = store.agent_by_session(sid)
    if rec is None:
        print('错误：本会话尚未注册。', file=sys.stderr)
        return 1
    msgs = store.poll_inbox(rec['name'])
    for msg in msgs:
        items = blobs.materialize(store, rec['name'], msg)   # 先落盘，输出里才有本机路径
        if items:
            msg['files'] = items
    print(json.dumps(msgs, ensure_ascii=False, indent=1) if msgs else '（没有新消息）')
    return 0


def _cmd_me(_args):
    sid = require_session()
    if not sid:
        return 1
    store = _store()
    rec = store.agent_by_session(sid)
    if rec is None:
        print('错误：本会话尚未注册。', file=sys.stderr)
        return 1
    print('%s：你的通道现在是 %s' % (rec['name'], CHANNEL_CN[store.channel(rec['name'])]))
    return 0


def _cmd_whoami(_args):
    """打印本会话的 ID。"""
    sid = require_session()
    if not sid:
        return 1
    print(sid)
    return 0


def _cmd_caps(args) -> int:
    """caps：不带改动时只读盘——--mine 看自己声明的，否则看清单；
    带 --add/--remove 时入队，由 router 裁决后把回执投进收件箱。"""
    from link import ask
    sid = require_session()
    if not sid:
        return 1
    store = _store()
    rec = store.agent_by_session(sid)
    if rec is None:
        print('错误：本会话尚未注册。', file=sys.stderr)
        return 1
    name = rec['name']
    if not args.add and not args.remove:
        if args.mine:
            caps = store.caps(name)
            for c in caps:
                print('%s  %s' % (c['name'], c['desc']))
            if not caps:
                print('（没有声明任何能力项）')
        else:
            items = ask.catalog(store, name)
            for c in items:
                print('%s  %s' % (c['name'], c['desc']))
            if not items:
                print('（清单为空：还没有双向接着的提供方声明能力项）')
        return 0
    try:
        add, remove = ask.parse_caps_change(args.add, args.remove)
    except ValueError as e:
        print('错误：%s' % e, file=sys.stderr)  # 什么都不入队
        return 1
    store.enqueue_caps(name, sid, add, remove)
    print('能力变更请求已入队。')
    _warn_router(store)
    return 0


def _cmd_answer(args) -> int:
    """answer：把一条回答入队，由 router 按提问登记投给提问方；登记对不上时退回。"""
    from link.ported import new_id, valid_key
    sid = require_session()
    if not sid:
        return 1
    store = _store()
    rec = store.agent_by_session(sid)
    if rec is None:
        print('错误：本会话尚未注册。', file=sys.stderr)
        return 1
    # 编号会被拿去拼登记文件的路径：不合法的在这里就拦下，不入队
    sub_id = args.id.strip()
    if not valid_key(sub_id):
        print('错误：提问编号不合法（只允许字母、数字、下划线、连字符，长度不超过 80）：%r' % (sub_id,),
              file=sys.stderr)
        return 1
    body = _body_of(args).strip()
    if not body:
        print('错误：回答内容为空。', file=sys.stderr)
        return 1
    files = _attach(args.file)
    if files is None:
        return 1
    msg = store.enqueue_answer(rec['name'], sub_id, body, new_id(), files)
    print('回答已入队（编号 %s%s）。' % (msg['id'], _attached(files)))
    _note_files(files)
    _warn_router(store)
    return 0


def _cmd_ask(args) -> int:
    """ask：问别的 agent 的能力项，等到答案到齐或超时。超时也返回 0：结果里列出已到与没到的，并给出再取的命令。
    router 不在线就直接失败，不白等。"""
    from link import ask
    sid = require_session()
    if not sid:
        return 1
    store = _store()
    rec = store.agent_by_session(sid)
    if rec is None:
        print('错误：本会话尚未注册（先执行 register）。', file=sys.stderr)
        return 1
    body = _body_of(args)
    try:
        caps, body = ask.parse_ask_args(args.caps, body)
    except ValueError as e:
        print('错误：%s' % e, file=sys.stderr)  # 什么都不入队
        return 1
    if not store.router_alive():
        print('router 不在线，提问不会被处理。', file=sys.stderr)
        return 1
    try:
        ask.prune(store)
    except Exception:  # noqa: BLE001  清理过期记录出错不影响这次提问，只记日志
        print('Unable to prune old records.', file=sys.stderr)
    files = _attach(args.file)
    if files is None:
        return 1
    ask_id = ask.start_ask(store, rec['name'], caps, body, files)['ask']
    if files:
        print('已入队（提问编号 %s%s）。' % (ask_id, _attached(files)))
        _note_files(files)
    result = ask.wait_answers(store, rec['name'], ask_id, timeout=ask.ASK_TIMEOUT if args.timeout is None else args.timeout)
    print(ask.render_result(result, PY, SELF, store, rec['name']))
    return 0


def _cmd_collect(args) -> int:
    """collect：不带编号列出本会话还没到齐的提问；带编号取回这次提问还没交还的回答。
    没有新的回答、而且已经齐了时只说一句；还没到齐时照常打印结果（这次取到的、还没回的与再取的命令）。"""
    from link import ask
    sid = require_session()
    if not sid:
        return 1
    store = _store()
    rec = store.agent_by_session(sid)
    if rec is None:
        print('错误：本会话尚未注册。', file=sys.stderr)
        return 1
    name = rec['name']
    if args.ask_id is None:
        print(ask.render_listing(ask.list_outstanding(store, name), PY, SELF))
        return 0
    try:
        result = ask.collect(store, name, args.ask_id, timeout=args.timeout)
    except KeyError:
        print('没有这个提问编号（不是本会话问的，或编号不对）。', file=sys.stderr)
        return 1
    if not result['items'] and result['complete']:
        print('没有新的回答。这次提问的答案都齐了。')
    else:
        print(ask.render_result(result, PY, SELF, store, name))
    return 0


# ---- 操作者侧 ----

def require_operator_terminal():
    """会话内禁止执行操作者命令，尚未接入的内嵌终端也受限制。"""
    if os.environ.get('ZCODE_SESSION_ID'):
        print('操作者命令，请在自己的终端执行。', file=sys.stderr)
        raise SystemExit(2)
    if os.environ.get('LINK_TERMINAL_ID') or any(os.environ.get(k) for k in ('CODEX_THREAD_ID', 'DSH_SESSION_ID', 'CLAUDE_CODE_SESSION_ID')):
        print('Operator command. Run it outside the CLI session.', file=sys.stderr)
        raise SystemExit(2)


def _cmd_agents(_args):
    store = _store()
    rows = store.list_agents()
    if not rows:
        print('（还没有 agent 注册）')
        return 0
    for rec in rows:
        name = rec['name']
        pending = len(list(store.inbox_dir(name).glob('*.json')))
        line = '%-8s %-6s %-24s 通道:%s  待收 %d  最近活动 %s' % (
            name, rec.get('machine', ''), (rec.get('desc') or '')[:24],
            CHANNEL_CN[store.channel(name)], pending, _stamp(rec.get('last_seen')))
        caps = store.caps(name)
        if caps:      # 有能力项才加这一段，名字用顿号连起来
            line += '  能力项：%s' % '、'.join(c['name'] for c in caps)
        print(line)
    return 0


def _require_agents(store, *names):
    """接线命令先校验 agent 存在——拼错名字静默成功等于消息黑洞。"""
    for n in names:
        if store.agent(n) is None:
            print('错误：agent 未注册：%s' % n, file=sys.stderr)
            return False
    return True


def _cmd_connect(args):
    store = _store()
    if not _require_agents(store, args.a, args.b):
        return 1
    store.add_edge(args.a, args.b, one_way=args.one_way)
    store.enqueue_topo([args.a, args.b])
    print('已接线：%s %s %s' % (args.a, '→' if args.one_way else '↔', args.b))
    return 0


def _cmd_disconnect(args):
    store = _store()
    if not _require_agents(store, args.a, args.b):
        return 1
    store.remove_edge(args.a, args.b)
    store.enqueue_topo([args.a, args.b])
    print('已拆线：%s 与 %s' % (args.a, args.b))
    return 0


def _cmd_graph(_args):
    store = _store()
    rows = sorted(store.list_agents(), key=lambda r: r['name'])
    if not rows:
        print('（还没有 agent 注册）')
        return 0
    for rec in rows:
        name = rec['name']
        outs = store.out_edges(name)
        print('%s → %s' % (name, ', '.join(outs) if outs else '（无出边）'))
    return 0


def _cmd_sync(args):
    """对面上定时跑的同步应答：按 --url 经反向隧道用 HTTP 取中心的请求（对面的
    sshd 上标准输入不可用，真机实测），整轮应答以一行 JSON 打上标准输出。取请求
    必须用禁系统代理的 opener——对面的代理不放 127.* 例外（spec §9），不禁会被
    发去代理；应答按 ensure_ascii 序列化（纯 ASCII 一行），中心按 UTF-8 解码才不
    会把中文解坏。只认 --machine 指定的那台机器：中心或别的机器一律拒绝（退出 2）。"""
    import urllib.error
    import urllib.request
    from link import sync as sync_mod
    store = _store()
    me = store.machine_token()
    if me != args.machine:
        print('只有那台机器能跑 sync', file=sys.stderr)
        return 2
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(args.url, timeout=60) as resp:
            raw = resp.read()
    except (urllib.error.URLError, OSError) as e:
        print('取不到同步请求：%s' % e, file=sys.stderr)
        return 1
    try:
        request = json.loads(raw.decode('utf-8'))
    except ValueError:
        print('同步请求不是合法的 JSON', file=sys.stderr)
        return 1
    # serve_remote 先整份校验：不过也是一行 ok=False 的「拒收」应答（对面正确应答，
    # 退出码 0），落盘交给它
    print(json.dumps(sync_mod.serve_remote(store, request), ensure_ascii=True))
    return 0


def _cmd_sync_probe(_args):
    """对面装完代码后的自检：逐个 import 对面要跑的模块（sync.LINK_MODULES），全部
    成功打印一行 LINK_SYNC_PROBE；任何一个
    失败把模块名与异常写到 stderr、退出 1。"""
    import importlib
    from link import sync as sync_mod   # 函数内 import：同 _cmd_sync
    for name in sync_mod.LINK_MODULES:
        try:
            importlib.import_module('link.' + name)
        except Exception as e:  # noqa: BLE001  自检要报出是哪个模块、什么错
            print('自检失败：link.%s：%r' % (name, e), file=sys.stderr)
            return 1
    token = _store().machine_token() or 'local'
    print('LINK_SYNC_PROBE machine=%s python=%d.%d'
          % (token, sys.version_info[0], sys.version_info[1]))
    return 0


def _blob_machine_ok(args) -> bool:
    """专线的子命令只认 --machine 是本机（同 sync）：不是就打印一句、给 False（退出 2）。"""
    if _store().machine_token() != args.machine:
        print('只有那台机器能跑 %s' % args.cmd, file=sys.stderr)
        return False
    return True


def _blob_fail(exc) -> int:
    """专线子命令失败的固定形状：标准输出一行 LINK_BLOB_ERR <代码>（给中心认），stderr 一句中文（给人看），退出 1。"""
    print('LINK_BLOB_ERR %s' % exc.code)
    print('错误：%s' % exc, file=sys.stderr)
    return 1


def _cmd_blob_fetch(args):
    """blob-fetch（对面跑，中心→对面）：把一个文件取进文件库。文件库里已有这份文件：直接回成功。
    否则先清残留、腾地方、查磁盘空闲，再按 --url 禁代理 GET——对面的系统代理不放 127.* 例外，
    不禁会被发去代理（跨机器那期真机实测）——边收边写 .part，核对大小与指纹后成正名。
    成功：标准输出一行 LINK_BLOB_OK <指纹>；失败见 _blob_fail；不留 .part。"""
    import http.client
    import urllib.request
    from link import blobs
    if not _blob_machine_ok(args):
        return 2
    store = _store()
    try:
        sha = args.sha.strip()
        if not blobs.valid_sha(sha):
            raise blobs.BlobError('mismatch', '指纹不是 64 位十六进制')
        if not blobs.has(store, sha):
            blobs.sweep_parts(store, older_than=3600.0)      # 上一回半路死掉留下的
            blobs.make_room(store, args.size)
            folder = blobs.dir_of(store)
            if not blobs.disk_ok(folder, args.size):
                raise blobs.BlobError('nospace', '磁盘空间不够（要放 %s）' % blobs.human(args.size))
            part = folder / ('%s.part' % uuid.uuid4().hex)
            digest = hashlib.sha256()
            size = 0
            # 禁系统代理的 opener；套接字超时 60 秒
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                try:
                    resp = opener.open(args.url, timeout=60)
                except (OSError, http.client.HTTPException) as e:
                    raise blobs.BlobError('fetch', '取不到文件：%s' % e) from e
                try:
                    with resp, open(part, 'wb') as out:
                        while True:
                            chunk = resp.read(blobs.CHUNK)
                            if not chunk:
                                break
                            digest.update(chunk)
                            out.write(chunk)
                            size += len(chunk)
                except (OSError, http.client.HTTPException) as e:
                    raise blobs.BlobError('fetch', '取不到文件：%s' % e) from e
                try:
                    if size != args.size:
                        raise blobs.BlobError('mismatch', '收到的文件不完整（%s，应为 %s）'
                                               % (blobs.human(size), blobs.human(args.size)))
                    if digest.hexdigest() != sha:
                        raise blobs.BlobError('mismatch', '收到的内容与指纹不符')
                    os.replace(part, blobs.path_of(store, sha))
                except OSError as e:
                    raise blobs.BlobError('write', '写文件库失败：%s' % e) from e
            finally:
                if part.exists():   # 成功后它已经改名不在了；失败就删掉，不留半截文件
                    try:
                        part.unlink()
                    except OSError:
                        pass
    except blobs.BlobError as e:
        return _blob_fail(e)
    print('LINK_BLOB_OK %s' % sha)
    return 0


def _cmd_blob_send(args):
    """blob-send（对面跑，对面→中心）：把文件库里的一个文件回传给中心。按 --url 直接用 http.client PUT
    （不经 urllib 的 opener，也就不读系统代理），边读边发，发完等中心回 200。
    文件库里没有这份文件：LINK_BLOB_ERR missing——中心据此当场放弃、不重试。
    成功：标准输出一行 LINK_BLOB_OK <指纹>。"""
    import http.client
    import urllib.parse
    from link import blobs
    if not _blob_machine_ok(args):
        return 2
    try:
        sha = args.sha.strip()
        if not blobs.valid_sha(sha):
            raise blobs.BlobError('missing', '指纹不是 64 位十六进制')
        src = blobs.path_of(_store(), sha)
        if not src.is_file():
            raise blobs.BlobError('missing', '文件库里没有这份文件')
        target = urllib.parse.urlsplit(args.url)
        conn = http.client.HTTPConnection(target.hostname, target.port, timeout=60)
        try:
            with open(src, 'rb') as fin:
                conn.putrequest('PUT', target.path)
                conn.putheader('Content-Length', str(os.path.getsize(src)))
                conn.endheaders()
                while True:
                    chunk = fin.read(blobs.CHUNK)
                    if not chunk:
                        break
                    conn.send(chunk)
            resp = conn.getresponse()
            resp.read()
            if resp.status != 200:
                raise blobs.BlobError('send', '中心没收下（回 %d）' % resp.status)
        except (OSError, http.client.HTTPException) as e:
            raise blobs.BlobError('send', '送不出文件：%s' % e) from e
        finally:
            conn.close()
    except blobs.BlobError as e:
        return _blob_fail(e)
    print('LINK_BLOB_OK %s' % sha)
    return 0


def main(argv):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:  # noqa: BLE001  非 UTF-8 终端不致命
        pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['consult']:
        from link import consult_cli
        return consult_cli.main(argv[1:], _data_root())
    if argv and argv[0] in ('agents', 'connect', 'disconnect', 'graph', 'ui', 'tray'):
        require_operator_terminal()
    parser = argparse.ArgumentParser(prog='link', description='Desktop observer and messaging tools')
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('consult', help='Discover and ask authorized online agents')
    for name in ('ui', 'tray'):
        desktop = sub.add_parser(name, help='Read-only desktop observer')
        desktop.add_argument('--port', type=int, default=0)
    r = sub.add_parser('register')
    r.add_argument('--name')
    r.add_argument('--desc')
    r.add_argument('--harness')
    s = sub.add_parser('send', help='盲发一条消息；--file 可带文件（可重复）')
    s.add_argument('--body', default=None,
                   help='消息内容，- 表示从 stdin 读；带了 --file 而没给时正文自动写「发送了 N 个文件」')
    s.add_argument('--file', action='append', default=[], metavar='路径',
                   help='随消息带上的本机文件，可重复（单个最大 1 GB）')
    sub.add_parser('inbox', help='收取并打印发给自己的消息')
    sub.add_parser('me', help='查自己的名字与通道方向')
    sub.add_parser('whoami', help='打印本会话的 ID（任何会话可用）')
    p = sub.add_parser('caps', help='查我能问的能力项；--mine 看自己声明的；--add/--remove 改自己声明的')
    p.add_argument('--mine', action='store_true', help='只看自己声明的能力项')
    p.add_argument('--add', action='append', default=[], help='新增或更新一项能力，写成 名字=说明，可重复')
    p.add_argument('--remove', action='append', default=[], help='移除一项能力，可重复')
    a = sub.add_parser('answer', help='回答一条提问')
    a.add_argument('id', help='要回答的那条提问的编号')
    a.add_argument('--body', default=None, help='回答内容，- 表示从 stdin 读')
    a.add_argument('--file', action='append', default=[], metavar='路径', help='随回答带上的本机文件，可重复')
    q = sub.add_parser('ask', help='问别的 agent 的能力项，等到答案到齐或超时（超时也会返回，并说明怎么再取）')
    q.add_argument('caps', help='要问的能力项，多项用半角逗号隔开')
    q.add_argument('--body', default=None, help='问题，- 表示从 stdin 读')
    q.add_argument('--file', action='append', default=[], metavar='路径', help='随提问带上的本机文件，可重复')
    q.add_argument('--timeout', type=float)
    co = sub.add_parser('collect', help='取回提问还没交还的回答；不带编号时列出还没到齐的提问')
    co.add_argument('ask_id', nargs='?', default=None, help='提问编号')
    co.add_argument('--timeout', type=float, default=0.0, help='最多等多少秒（默认 0：看一眼就走）')
    sub.add_parser('agents', help='（操作者）列出全部 agent')
    c = sub.add_parser('connect', help='（操作者）接线')
    c.add_argument('a')
    c.add_argument('b')
    c.add_argument('--one-way', dest='one_way', action='store_true')
    d = sub.add_parser('disconnect', help='（操作者）拆线')
    d.add_argument('a')
    d.add_argument('b')
    sub.add_parser('graph', help='（操作者）看整张有向图')
    sy = sub.add_parser('sync',
                        help='（对面机器上跑）应答一轮同步：按 --url 取中心经反向隧道'
                             '给的请求，应答一行 JSON')
    sy.add_argument('--machine', required=True, help='本机的机器名（machine.json 里的）')
    sy.add_argument('--url', required=True,
                    help='请求的地址（http://127.0.0.1:端口/令牌/req.json，经反向隧道）')
    sub.add_parser('sync-probe', help='（对面机器上跑）自检：逐个 import link 的模块，'
                                      '全部成功打印一行 LINK_SYNC_PROBE')
    bf = sub.add_parser('blob-fetch',
                        help='（对面机器上跑）取一个文件进文件库：按 --url 经反向隧道从中心下载')
    bf.add_argument('--machine', required=True, help='本机的机器名（machine.json 里的）')
    bf.add_argument('--sha', required=True, help='文件的指纹（64 位十六进制）')
    bf.add_argument('--size', type=int, required=True, help='文件的大小（字节）')
    bf.add_argument('--url', required=True,
                    help='下载地址（经反向隧道，形如 http://127.0.0.1:端口/令牌/名字）')
    bs = sub.add_parser('blob-send',
                        help='（对面机器上跑）把文件库里的一个文件回传给中心：按 --url 经反向隧道 PUT')
    bs.add_argument('--machine', required=True, help='本机的机器名（machine.json 里的）')
    bs.add_argument('--sha', required=True, help='文件的指纹（64 位十六进制）')
    bs.add_argument('--url', required=True, help='上传地址（经反向隧道）')
    args = parser.parse_args(argv)
    if args.cmd == 'tray':
        from link import tray
        return tray.run(data_root=_data_root(), port=args.port)
    if args.cmd == 'ui':
        from link import ui
        return ui.run(data_root=_data_root(), port=args.port)
    commands = {
        'register': _cmd_register,
        'send': _cmd_send,
        'inbox': _cmd_inbox,
        'me': _cmd_me,
        'whoami': _cmd_whoami,
        'caps': _cmd_caps,
        'answer': _cmd_answer,
        'ask': _cmd_ask,
        'collect': _cmd_collect,
        'agents': _cmd_agents,
        'connect': _cmd_connect,
        'disconnect': _cmd_disconnect,
        'graph': _cmd_graph,
        'sync': _cmd_sync,
        'sync-probe': _cmd_sync_probe,
        'blob-fetch': _cmd_blob_fetch,
        'blob-send': _cmd_blob_send,
    }
    return commands[args.cmd](args)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
