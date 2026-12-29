"""独立通讯队列的单轮处理。"""
import time
import traceback
from pathlib import Path

from link import applog, ask, transfer, wake
from link.ported import now, replace_retry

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
    msg['body'] = f'{name} 已注册，当前未接线。'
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
