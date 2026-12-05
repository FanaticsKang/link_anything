"""router：唯一裁决与投递执行点。

扫中心队列 → decision()（v1 = 查出边 fan-out）→ 投递或退回；提问与回答交给 ask.py 的路由处理器；
处理注册请求、能力变更（caps 队列）与接线变更事件；崩溃后从 processing/ 恢复。
serve() 每轮开头认停止标记（数据根下的 router.stop），看到就删掉并退出；
开局按数据根的 bridge.json 挂桥线程（bridge.Bridge）与网关线程（bridgegw.Gateway），
退出路径停止收尾（先网关后桥，各有界 join）。
投递只发生在本模块与 ask.py 的路由处理器里，且都只由 router 调用。

bridge/bridgegw/wbcdp 只在挂载点（_mount/serve 收尾）懒加载：cli 顶层 import 本模块，
而 cli 又被 UserPromptSubmit/PostToolUse 钩子每次冷导入——顶层拉起这三个模块会连带
http.server、wbcdp 的 urllib 重链，桥开不开都要多付 ~130ms/次（终审 F2 实测）；挪进
用点后钩子链回落到 ask/wake 的旧重量。测试 patch 的 link.bridge.Bridge /
link.bridgegw.Gateway 照旧拦得住——用点取的是调用时刻的模块属性。
"""
import os
import time
import traceback
from pathlib import Path

from link import ask, wake
from link.ported import now, read_json, replace_retry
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
# 桥开关配置（cli 的 bridge on/off 写它，serve 开局读它）：形如 {"workbuddy": true, "port": 8765}
BRIDGE_CONF_NAME = 'bridge.json'
# bridge.json 不给 port（或缺字段、类型怪）时的网关端口
BRIDGE_DEFAULT_PORT = 8765
# serve 收尾时网关的 join 上限（秒）：HTTP 收尾快，不用像桥那样等在制问答答完
GW_JOIN_TIMEOUT = 10.0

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
        store.deliver(t, msg)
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


def _bridge_conf(store) -> dict:
    """bridge.json 的宽容读法：读不出（没有文件、坏 JSON、被占死）、读出来不是
    对象——一律当作空配置；开着时形如 {"workbuddy": true, "port": 8765}。"""
    try:
        rec = read_json(store.root / BRIDGE_CONF_NAME)
    except (ValueError, OSError):
        return {}
    return rec if isinstance(rec, dict) else {}


def _bridge_on(store) -> bool:
    """桥开关（v1 只认 workbuddy 项）：配置读不出或 workbuddy 不真，一律按关。"""
    return bool(_bridge_conf(store).get('workbuddy'))


def _bridge_port(store) -> int:
    """网关端口：bridge.json 的 port 字段；缺了或不是 0~65535 的整数按默认
    BRIDGE_DEFAULT_PORT。"""
    port = _bridge_conf(store).get('port')
    if isinstance(port, int) and not isinstance(port, bool) and 0 <= port <= 65535:
        return port
    return BRIDGE_DEFAULT_PORT


def _mount(store):
    """按数据根的 bridge.json 决定挂不挂桥与网关。宽容读法见 _bridge_on：关着就返回
    None。开着则构造 Bridge（driver_factory 一问一个新 WorkBuddyDriver 实例）与
    Gateway（端口 _bridge_port）；本函数只构造不启动，启动由 serve() 负责。
    bridge/bridgegw/wbcdp 在这里才 import（钩子热路径不付重链，见模块头）；两个
    类都走模块属性访问（bridge.Bridge、bridgegw.Gateway）：测试 patch
    link.bridge.Bridge / link.bridgegw.Gateway 才拦得到。"""
    if not _bridge_on(store):
        return None
    from link import bridge, bridgegw, wbcdp    # 懒加载（终审 F2）：只在真挂载时拉起重链
    return bridge.Bridge(store, lambda: wbcdp.WorkBuddyDriver()), \
        bridgegw.Gateway(store, port=_bridge_port(store))


def serve():
    """常驻路由循环。开局清掉残留的停止标记、恢复 processing/ 残留、按 bridge.json
    挂桥线程与网关线程；每轮开头看到停止标记就删掉并退出，Ctrl+C 同样干净退出——
    两条退出路径都走 finally 收尾：先网关后桥（网关 stop 后 serve 循环 ≤0.3 秒自查
    收尾、在途请求尽力回「桥正在停止」，HTTP 收尾快，join 上限 GW_JOIN_TIMEOUT；
    桥不再认领新信、在制的那条问答照常答完，join 上限 BRIDGE_JOIN_TIMEOUT），join
    到点线程还活着＝收尾超时，各记 log/router-errors.log 后照退（两个线程都是守护
    线程，病态卡死拦不住进程退出）；循环内异常记日志继续，不退出。每轮路由之后做
    一次唤醒巡检（maybe_sweep 自带间隔节流）。"""
    root = Path(os.environ.get('LINK_DATA') or DATA_ROOT)
    store = Store(root)
    store.clear_stop()  # 上一次没被消费的停止标记：不清掉，循环第一轮就会退出
    store.reclaim_processing()
    mounted = _mount(store)
    from link import sync as sync_mod   # 懒加载（同 bridge 一族）：钩子热路径不付重链
    syncer = sync_mod.Supervisor(store)   # 同步总管：每台 ready 的对面机器一个对账线程
    syncer.start()
    threads = (None, None)          # start 返回的线程句柄：收尾判 join 超时用
    if mounted is not None:
        threads = (mounted[0].start(), mounted[1].start())   # 先桥后网关，顺序照 _mount 的元组
    last_hb = 0.0
    sweep_state = {}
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
                    maybe_sweep(store, sweep_state)
                except Exception:  # noqa: BLE001  serve 不因单轮异常退出
                    _log_router_error(store, 'serve 循环异常（已继续）')
                time.sleep(SCAN_INTERVAL)
        except KeyboardInterrupt:
            pass
    finally:
        syncer.stop()   # 总管最先收：不再起新的对账线程、手上的也停（在网关与桥之前）
        if mounted is not None:
            from link.bridge import BRIDGE_JOIN_TIMEOUT   # 懒加载配套（终审 F2）：收尾才取桥的 join 上限
            svc_bridge, svc_gw = mounted
            svc_gw.stop()   # 网关先收：HTTP 收尾快，等待中的在途请求尽力回「桥正在停止」
            svc_gw.join(GW_JOIN_TIMEOUT)
            if threads[1] is not None and threads[1].is_alive():
                # join 到上限网关线程还活着：记日志后照退（守护线程，病态卡死拦不住进程退出）
                _log_router_error(store, '网关收尾超时：join %.0f 秒后网关线程仍在，照常退出'
                                  % GW_JOIN_TIMEOUT)
            svc_bridge.stop()   # 桥后收：不再认领新信，在制的那条问答照常答完
            svc_bridge.join(BRIDGE_JOIN_TIMEOUT)
            if threads[0] is not None and threads[0].is_alive():
                # join 到上限桥线程还活着：记日志后照退，当条提问按设计的边界处理
                _log_router_error(store, '桥收尾超时：join %.0f 秒后桥线程仍在，照常退出'
                                  % BRIDGE_JOIN_TIMEOUT)
