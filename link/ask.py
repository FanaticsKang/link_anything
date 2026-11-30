"""ask：按需提问的逻辑与文案——能力项：名字与说明的规则、caps 队列的处理器。

router 是唯一写 caps/ 的进程，名字全网唯一的检查只在 process_caps 里做；回执经 store.deliver
进该 agent 的收件箱，id 由请求编号决定，崩溃重放不产生第二条。
本模块不 import router 与 cli（是它们 import 本模块）。
"""
from link.store import Store

MAX_CAPS = 20           # 每个 agent 最多声明多少项
CAP_NAME_MAX = 40       # 能力项的名字最多多少个字
CAP_DESC_MAX = 200      # 说明最多多少个字


def valid_cap_name(name) -> bool:
    """能力项的名字：非空、不超过 CAP_NAME_MAX 个字、只含文字/数字/下划线/连字符、不以连字符开头。
    非字符串按不合法处理：入参可能来自外部 JSON。"""
    if not isinstance(name, str) or not 1 <= len(name) <= CAP_NAME_MAX or name.startswith('-'):
        return False
    return all(ch.isalnum() or ch in '_-' for ch in name)


def parse_cap(spec: str) -> tuple[str, str] | None:
    """--add 的一项：按第一个 = 分成名字和说明，两头去空白；缺任何一头返回 None。"""
    if not isinstance(spec, str) or '=' not in spec:
        return None
    name, desc = spec.split('=', 1)
    name, desc = name.strip(), desc.strip()
    return (name, desc) if name and desc else None


def _cap_problem(name, desc) -> str | None:
    """一项新增能力的格式问题；没有问题返回 None。parse_caps_change 与 process_caps 用同一套规则。"""
    if not valid_cap_name(name):
        return '能力名不合法：%s' % (name,)
    if not isinstance(desc, str) or not desc.strip():
        return '说明不能为空：%s' % (name,)
    if len(desc) > CAP_DESC_MAX:
        return '说明不能超过 %d 字：%s' % (CAP_DESC_MAX, name)
    return None


def parse_caps_change(adds: list[str], removes: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """把 --add 与 --remove 的原文解析成 ([(名字, 说明), …], [名字, …])；removes 去空白、去重。
    不合法抛 ValueError（中文消息）：命令行原样报给用户，什么都不入队。"""
    add = []
    for spec in adds:
        cap = parse_cap(spec)
        if cap is None:
            raise ValueError('能力项要写成 名字=说明（两头都不能为空）：%s' % (spec,))
        problem = _cap_problem(*cap)
        if problem:
            raise ValueError(problem)
        add.append(cap)
    remove = []
    for raw in removes:
        name = raw.strip() if isinstance(raw, str) else raw
        if not valid_cap_name(name):
            raise ValueError('能力名不合法：%s' % (name,))
        if name not in remove:
            remove.append(name)
    return add, remove


def process_caps(req: dict, store: Store) -> None:
    """caps 队列的处理器（router 调用）：核对身份 → 校验整条改动 → 写 caps/ 并投回执。
    任何一条不过，整条拒绝，原来的能力项不动。回执的 id 由请求编号决定：崩溃重放不产生第二条。"""
    name = req.get('name') or ''
    rec = store.agent(name)
    sid = req.get('session_id', '')
    if rec is None:
        store.spool(sid, store.rejection_msg('能力变更被拒绝：%s 没有注册（先执行 register）' % (name,)))
        return
    if rec.get('session_id') != req.get('session_id'):
        # 原因里不写注册会话的 ID：那是别人的会话 ID
        store.spool(sid, store.rejection_msg('能力变更被拒绝：本会话不是 %s 的注册会话' % (name,)))
        return
    reasons, fresh = [], []
    for item in req.get('add') or []:
        problem = _cap_problem(item.get('name'), item.get('desc'))
        if problem:
            reasons.append(problem)
        else:
            fresh.append({'name': item['name'], 'desc': item['desc']})
    # 名字全网唯一：别的 agent 声明过的都算被占，注册记录已不在的孤儿文件也算；
    # 自己声明过的可以再声明（改说明）
    taken = {c['name'] for owner, caps in store.all_caps().items() if owner != name
             for c in caps}
    reasons += ['能力名已被占用：%s' % c['name'] for c in fresh if c['name'] in taken]
    # 改动后的名单，按名字去重：原有的留在原位（重新声明的原位换说明），移除的去掉，新的排在后面
    removes = req.get('remove') or []
    caps = {}
    for c in store.caps(name):
        if c['name'] not in removes:
            caps[c['name']] = c
    for c in fresh:
        caps[c['name']] = c
    if len(caps) > MAX_CAPS:
        reasons.append('能力项超过上限 %d 项（改动后共 %d 项）' % (MAX_CAPS, len(caps)))
    receipt = 'caps-%s' % req['id']
    if reasons:
        store.deliver(name, store.notice_msg('能力变更被拒：%s' % '；'.join(reasons), id=receipt))
        return
    caps = list(caps.values())
    store.set_caps(name, caps)
    if caps:
        body = '能力已更新，你现在提供：\n' + '\n'.join(
            '“%s”：%s' % (c['name'], c['desc']) for c in caps)
    else:
        body = '能力已更新，你现在没有声明任何能力项'
    store.deliver(name, store.notice_msg(body, id=receipt))
