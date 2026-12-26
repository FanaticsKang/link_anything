"""router：唯一裁决与投递执行点。

扫中心队列 → decision()（v1 = 查出边 fan-out）→ 投递或退回；提问与回答交给 ask.py 的路由处理器；
处理注册请求、能力变更（caps 队列）与接线变更事件；崩溃后从 processing/ 恢复。
serve() 每轮开头认停止标记（数据根下的 router.stop），看到就删掉并退出。
投递只发生在本模块与 ask.py 的路由处理器里（agent 发出的消息经 link/transfer 的投递闸 transfer.deliver），
且都只由 router 调用。

sync 只在 serve() 里懒加载：cli 顶层 import 本模块，而 cli 又被 UserPromptSubmit/PostToolUse
钩子每次冷导入——顶层拉起 sync 会多付一截冷导入时间；挪进用点后钩子链回落到 ask/wake 的旧重量。
"""
import os
import time
import traceback
from pathlib import Path

from link import applog, ask, transfer, wake
from link.ported import now, replace_retry
from link.store import Store

# 钩子命令的兜底路径：只在没有安装记录（install.json 缺失）的老环境里用——
# 欢迎信给 agent 的命令行优先取装好的那份（remote.hook_paths()）
PY = 'C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe'
CLI = 'C:/Users/kang/Documents/project/link_anything/link/cli.py'
DATA_ROOT = Path(__file__).resolve().parent.parent / 'data'
SCAN_INTERVAL = 0.3
HEARTBEAT_INTERVAL = 1.0
# 同一个坏 agent 记录最多隔这么久记一次日志：巡检每 5 秒一轮，每轮都记就是每 5 秒一条，而日志没有轮转
BAD_AGENT_LOG_INTERVAL = 3600.0

BOUNCE_REASON = '消息无处投递：没有可用的发送通道，请让操作者为你接线'
CHANNEL_CN = {'send': '只能发', 'recv': '只能收', 'both': '双向', 'none': '未接线'}


def decision(msg, store):
    """v1 裁决：查出边 fan-out。返回 (targets, None) 或 (None, 原因)。"""
    targets = store.out_edges(msg['from'])
    if targets:
        return targets, None
    return None, 'no_channel'


def process_msg(msg, store):
    # 提问与回答按登记路由（设计 6.3、6.4），不走盲发的裁决
    kind = msg.get('kind')
    if kind == 'ask':
        return ask.process_ask(msg, store)
    if kind == 'answer':
        return ask.process_answer(msg, store)
    targets, _ = decision(msg, store)
    if not targets:
        store.bounce(msg['from'], BOUNCE_REASON, msg['id'])
        return 0
    for t in targets:
        transfer.deliver(store, t, msg)   # 投递闸：带附件而文件还没到的那台机器，先暂存
    return len(targets)


def _welcome_body(name, machine='', store=None):
    # 钩子命令指向装好的那份（有安装记录时）；没有记录退回仓库常量，老环境逐字不变。
    # 对面机器上的 agent（R42，真机预演抓到的缺陷）：命令行按那个 agent 所在的机器取
    # ——机器记录里部署时探到的 python 与 cli；记录不在、或缺任一字段，才退回中心
    # 这一对。欢迎信不频繁，machines／remote／dept 都在函数内 import 就行（钩子冷启动
    # 路径不多背模块）。
    from link.dept import LOCAL, norm_machine
    from link import machines, remote
    py = cli = None
    if norm_machine(machine) != LOCAL and store is not None:
        rec = machines.get_machine(store, machine)
        if isinstance(rec, dict):
            py, cli = rec.get('python'), rec.get('cli')
    if not py or not cli:
        py, cli = remote.hook_paths() or (PY, CLI)
    return '\n'.join([
        '[link] 欢迎加入 link_anything。你的名字：%s。' % name,
        '当前通道状态：未接线，发送会被退回。请操作者为你接线后才能发送。',
        '发消息（盲发，不带收件人，由中心按接线分发）：',
        '%s "%s" send --body "<内容>"' % (py, cli),
        '带文件发（截图、二维码、安装包都行；--file 可重复，单个最大 1 GB）：',
        '%s "%s" send --body "<内容>" --file <路径>' % (py, cli),
        '收取并查看：%s "%s" inbox' % (py, cli),
        '声明能力项（接着你的 agent 才能问你；说明里不要写路径、会话 ID 之类）：',
        '%s "%s" caps --add "查合同=能查合同台账"' % (py, cli),
        '看你能问什么（接线之后，每次你开口都会自动带上清单）：%s "%s" caps' % (py, cli),
        '查询自己的名字与通道方向：%s "%s" me' % (py, cli),
        '其他 agent 发来的消息会以 [link 消息] 开头出现在你的上下文。',
    ])


def process_reg(req, store):
    name = req.get('name') or ''
    # 一个会话一个身份：同 sid 换名字注册必须显式拒绝（v1 无改名机制）
    bound = store.agent_by_session(req.get('session_id') or '')
    if bound is not None and bound['name'] != name:
        store.spool(req.get('session_id', ''),
                    store.rejection_msg('注册被拒绝：本会话已注册为 %s（一个会话只能有一个身份）'
                                        % bound['name']))
        return
    existing = store.agent(name)
    if existing is None:
        try:
            store.register(name, req.get('session_id', ''),
                           req.get('machine', ''), req.get('desc', ''),
                           req.get('harness', ''), req.get('project', ''))
        except ValueError as e:
            store.spool(req.get('session_id', ''),
                        store.rejection_msg('注册被拒绝：%s' % e))
            return
    elif existing.get('session_id') != req.get('session_id'):
        store.spool(req.get('session_id', ''),
                    store.rejection_msg('注册被拒绝：名字 %s 已被占用' % name))
        return
    # 新注册，或同会话重放（崩溃恢复）：投欢迎，确定性 id 幂等
    msg = store.welcome_msg(name)
    msg['body'] = _welcome_body(name, req.get('machine', ''), store)
    store.deliver(name, msg)


def process_topo(evt, store):
    for name in evt.get('names', []):
        if store.agent(name) is None:
            continue
        text = '你的通道现在是：%s' % CHANNEL_CN[store.channel(name)]
        msg = store.notice_msg(text, id='notice-%s-%s' % (evt['id'], name))
        store.deliver(name, msg)


def _delete(path):
    try:
        Path(path).unlink()
    except (FileNotFoundError, PermissionError):
        pass


def _log_router_error(store, note):
    """router 运行日志（spec §5 职责）：错误与异常落 log/router-errors.log。"""
    try:
        path = store.log_dir / 'router-errors.log'
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a', encoding='utf-8') as f:
            f.write('%s %s\n%s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), note,
                                      traceback.format_exc(limit=3)))
    except OSError:
        pass


def _quarantine_and_log(store, subdir, path):
    """单条处理失败：隔离到 quarantine/，写日志——绝不让一条坏消息停摆全网。"""
    name = Path(path).name
    for src in (store.processing_dir / subdir / name, Path(path)):
        if src.exists():
            dst = store.quarantine_dir / subdir / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                replace_retry(src, dst)
            except OSError:
                pass
            break
    _log_router_error(store, '队列 %s/%s 处理失败，已隔离' % (subdir, name))


def _handle_one(store, subdir, path, handler):
    try:
        item = store.claim(path)
        if item is None:
            return 0
        handler(item, store)
    except Exception:  # noqa: BLE001  坏消息隔离后继续
        _quarantine_and_log(store, subdir, path)
        return 0
    if subdir in ('msgs', 'regs', 'caps'):
        # 这三路队列的正本在对面上（中心只是镜像）：中心消费掉就记进待删名单，
        # 下一轮同步删对面的那份。topo/ 不在同步归属表里，不记。记待删失败（盘上
        # 写不出等）不许让它逃出 _handle_one——否则已认领的文件滞留 processing/。
        from link import machines   # 函数内 import：钩子每次冷导入 cli 都付这份钱
        try:
            machines.note_deleted(store, 'queue/%s/%s' % (subdir, path.name))
        except OSError:
            pass  # 下一轮同步按清单比对仍会对齐，这里先保住消息路由
    _delete(store.processing_dir / subdir / path.name)
    return 1


def run_once(store):
    """处理一轮：regs → topo → caps → msgs。处理完的 processing 文件删除；单条失败隔离。"""
    count = 0
    for subdir, handler in (('regs', process_reg), ('topo', process_topo),
                            ('caps', ask.process_caps)):
        for path in store.pending(subdir):
            count += _handle_one(store, subdir, path, handler)
    for path in store.pending('msgs'):
        count += _handle_one(store, 'msgs', path, process_msg)
    return count


def maybe_sweep(store, state, ts=None):
    """唤醒巡检：距上次巡检满 wake.SWEEP_INTERVAL 秒才做一轮，返回新写的请求数；间隔内直接返回 0。
    时钟回拨（ts 早于上次巡检）不算间隔内，立刻巡检——否则巡检要停摆到追平上次的时间才恢复。
    巡检抛任何异常只记 log/router-errors.log 并返回 0——巡检出问题不能影响消息路由。
    时间在巡检之前就记进 state['last_sweep']：巡检失败也算巡检过，不会每轮重试。
    巡检跳过的坏 agent 记录由 on_bad 报出文件名，写进同一份日志；同一个文件名最多每
    BAD_AGENT_LOG_INTERVAL 秒记一次，上次记录的时间记在 state['bad_agent_logged']（文件名 → 时间）。"""
    ts = now() if ts is None else ts
    last = state.get('last_sweep')
    if last is not None and 0 <= ts - last < wake.SWEEP_INTERVAL:
        return 0
    state['last_sweep'] = ts

    def on_bad(fname):
        logged = state.setdefault('bad_agent_logged', {})
        seen = logged.get(fname)
        # 回拨时 ts - seen 为负，照样算间隔内：这里只认「同一个文件名每小时最多一条」，
        # 不像上面的巡检间隔那样对回拨放行——多记一行日志不值得，少记一行也无害
        if seen is not None and ts - seen < BAD_AGENT_LOG_INTERVAL:
            return
        logged[fname] = ts
        _log_router_error(store, '唤醒巡检：跳过读不出或处理失败的 agent 记录 %s' % fname)

    try:
        return wake.sweep(store, ts, on_bad)
    except Exception:  # noqa: BLE001  巡检异常只记日志，不拖垮消息路由
        _log_router_error(store, '唤醒巡检异常（已跳过本轮）')
        return 0


def maybe_notify(store, state, ts=None):
    """投递卡死检查：距上次满 wake.SWEEP_INTERVAL 秒才做一轮，返回本次代答条数；间隔内直接返回 0。
    节流与异常护栏同 maybe_sweep：检查出问题只记 log/router-errors.log，不拖垮消息路由。"""
    ts = now() if ts is None else ts
    last = state.get('last_notify')
    if last is not None and 0 <= ts - last < wake.SWEEP_INTERVAL:
        return 0
    state['last_notify'] = ts
    try:
        return ask.notify_stuck(store, ts)
    except Exception:  # noqa: BLE001  检查异常只记日志，不拖垮消息路由
        _log_router_error(store, '投递卡死检查异常（已跳过本轮）')
        return 0


def maybe_scan(store, state, ts=None):
    """应用日志扫描：距上次满 wake.SWEEP_INTERVAL 秒才扫一轮，返回本次记进账的笔数；间隔内直接返回 0。
    节流与异常护栏同 maybe_sweep／maybe_notify：读日志、写账出问题只记 log/router-errors.log，
    不拖垮消息路由——界面少显示一条异常，远不如消息投不出去严重。"""
    ts = now() if ts is None else ts
    last = state.get('last_scan')
    if last is not None and 0 <= ts - last < wake.SWEEP_INTERVAL:
        return 0
    state['last_scan'] = ts
    try:
        return applog.scan(store, ts)
    except Exception:  # noqa: BLE001  扫描异常只记日志，不拖垮消息路由
        _log_router_error(store, '应用日志扫描异常（已继续）')
        return 0


def serve():
    """常驻路由循环。开局清掉残留的停止标记、恢复 processing/ 残留；每轮开头看到
    停止标记就删掉并退出，Ctrl+C 同样干净退出——两条退出路径都走 finally 收尾：
    专线传送的调度最先收（杀掉在途的 ssh，暂存的记录留在盘上、下次启动接着传），然后是同步总管
    （不再起新的对账线程、手上的也停）；循环内异常记日志继续，不退出。
    每轮路由之后做一次唤醒巡检（maybe_sweep 自带间隔节流）；投递卡死检查与应用日志扫描同款节流。"""
    root = Path(os.environ.get('LINK_DATA') or DATA_ROOT)
    store = Store(root)
    store.clear_stop()  # 上一次没被消费的停止标记：不清掉，循环第一轮就会退出
    store.reclaim_processing()
    import threading
    from link import mail_sync, mail_wake, native_ask, native_wake, relaylink, workspace
    native_mode = os.environ.get('LINK_WORKSPACE') == '1'
    native_ask.interrupt(store)
    workspace.recover_orphans(store)
    relay = relaylink.Supervisor(store)
    next_check = 0.0
    from link import sync as sync_mod   # 懒加载：钩子热路径不付重链（见模块头）
    syncer = sync_mod.Supervisor(store)   # 同步总管：每台 ready 的对面机器一个对账线程
    syncer.start()
    xfer = transfer.Scheduler(store)      # 专线传送的调度：带附件的消息等它把文件送到目标那台电脑
    xfer.start()
    relay.start()
    mail_stop = threading.Event()
    mail_thread = threading.Thread(target=mail_sync.run, args=(store, mail_stop), daemon=True)
    mail_thread.start()

    def deliver_mail():
        while not mail_stop.wait(1):
            try:
                mail_wake.sweep(store)
            except Exception:
                _log_router_error(store, '通讯空闲检查失败，将重试')

    wake_thread = threading.Thread(target=deliver_mail, daemon=True)
    wake_thread.start()
    last_hb = 0.0
    sweep_state = {}
    notify_state = {}
    scan_state = {}
    try:
        try:
            while True:
                if store.stop_requested():  # 在内层 try 之外：查、删标记时抛的 OSError 不被单轮异常处理吞掉，原样让 serve() 退出
                    store.clear_stop()
                    break
                try:
                    if now() - last_hb >= HEARTBEAT_INTERVAL:
                        store.write_heartbeat()
                        last_hb = now()
                    run_once(store)
                    if time.monotonic() >= next_check:
                        next_check = time.monotonic() + 1
                        workspace.recover_orphans(store)
                        native_wake.sweep(store)
                    if not native_mode:
                        maybe_sweep(store, sweep_state)
                        maybe_notify(store, notify_state)
                        maybe_scan(store, scan_state)
                except Exception:  # noqa: BLE001  serve 不因单轮异常退出
                    _log_router_error(store, 'serve 循环异常（已继续）')
                time.sleep(SCAN_INTERVAL)
        except KeyboardInterrupt:
            pass
    finally:
        mail_stop.set()
        wake_thread.join(timeout=1)
        mail_thread.join(timeout=relaylink.IO_TIMEOUT + 1)
        relay.stop()
        xfer.stop()     # 专线最先收：杀掉在途的 ssh，暂存的记录留在盘上、下次启动接着传
        syncer.stop()   # 然后是总管：不再起新的对账线程、手上的也停
