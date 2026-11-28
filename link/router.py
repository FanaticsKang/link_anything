"""router：唯一裁决与投递执行点。

扫中心队列 → decision()（v1 = 查出边 fan-out）→ 投递或退回；
处理注册请求与接线变更事件；崩溃后从 processing/ 恢复。
只写 inbox/ 的进程（除本模块外无任何代码投递）。
"""
import os
import time
from pathlib import Path

from link.ported import now
from link.store import Store

PY = 'C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe'
CLI = 'C:/Users/kang/Documents/project/link_anything/link/cli.py'
DATA_ROOT = Path(__file__).resolve().parent.parent / 'data'
SCAN_INTERVAL = 0.3
HEARTBEAT_INTERVAL = 1.0

BOUNCE_REASON = '消息无处投递：没有可用的发送通道，请让操作者为你接线'
CHANNEL_CN = {'send': '只能发', 'recv': '只能收', 'both': '双向', 'none': '未接线'}


def decision(msg, store):
    """v1 裁决：查出边 fan-out。返回 (targets, None) 或 (None, 原因)。"""
    targets = store.out_edges(msg['from'])
    if targets:
        return targets, None
    return None, 'no_channel'


def process_msg(msg, store):
    targets, _ = decision(msg, store)
    if not targets:
        store.bounce(msg['from'], BOUNCE_REASON, msg['id'])
        return 0
    for t in targets:
        store.deliver(t, msg)
    return len(targets)


def _welcome_body(name):
    return '\n'.join([
        '[link] 欢迎加入 link_anything。你的名字：%s。' % name,
        '当前通道状态：未接线，发送会被退回。请操作者为你接线后才能发送。',
        '发消息（盲发，不带收件人，由中心按接线分发）：',
        '%s "%s" send --body "<内容>"' % (PY, CLI),
        '收取并查看：%s "%s" inbox' % (PY, CLI),
        '查询自己的名字与通道方向：%s "%s" me' % (PY, CLI),
        '其他 agent 发来的消息会以 [link 消息] 开头出现在你的上下文。',
    ])


def process_reg(req, store):
    name = req.get('name') or ''
    existing = store.agent(name)
    if existing is None:
        try:
            store.register(name, req.get('session_id', ''),
                           req.get('machine', ''), req.get('desc', ''))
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
    msg['body'] = _welcome_body(name)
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


def run_once(store):
    """处理一轮：regs → topo → msgs。处理完的 processing 文件删除。"""
    count = 0
    for subdir, handler in (('regs', process_reg), ('topo', process_topo)):
        for path in store.pending(subdir):
            item = store.claim(path)
            if item is None:
                continue
            handler(item, store)
            _delete(store.processing_dir / subdir / path.name)
            count += 1
    for path in store.pending('msgs'):
        msg = store.claim(path)
        if msg is None:
            continue
        process_msg(msg, store)
        _delete(store.processing_dir / 'msgs' / path.name)
        count += 1
    return count


def serve():
    """常驻路由循环。开局恢复 processing/ 残留；Ctrl+C 干净退出。"""
    root = Path(os.environ.get('LINK_DATA') or DATA_ROOT)
    store = Store(root)
    store.reclaim_processing()
    last_hb = 0.0
    try:
        while True:
            if now() - last_hb >= HEARTBEAT_INTERVAL:
                store.write_heartbeat()
                last_hb = now()
            run_once(store)
            time.sleep(SCAN_INTERVAL)
    except KeyboardInterrupt:
        pass
