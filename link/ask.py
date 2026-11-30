"""ask：按需提问的逻辑与文案——能力项：名字与说明的规则、caps 队列的处理器。

router 是唯一写 caps/ 的进程，名字全网唯一的检查只在 process_caps 里做；它读能力项文件用严格读法，
有文件却读不出或不成形就整条拒绝，不在半份名单上裁决。回执经 store.deliver 进该 agent 的收件箱，
id 由请求编号决定，崩溃重放不产生第二条。
本模块不 import router 与 cli（是它们 import 本模块）。
"""
from link.store import Store

MAX_CAPS = 20           # 每个 agent 最多声明多少项
CAP_NAME_MAX = 40       # 能力项的名字最多多少个字
CAP_DESC_MAX = 200      # 说明最多多少个字


def _quoted(text) -> str:
    """文案里写能力项的名字一律加引号（设计 6.1）；不合法的入参也照此引起来——它可能含分号。"""
    return '“%s”' % (text,)


def _norm(text):
    """去两头的空白；不是字符串的原样返回，留给校验去拒。"""
    return text.strip() if isinstance(text, str) else text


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
    name, desc = _norm(name), _norm(desc)
    return (name, desc) if name and desc else None


def _name_problem(name) -> str | None:
    """能力项的名字不合规的原因；合规返回 None。"""
    return None if valid_cap_name(name) else '能力名不合法：%s' % _quoted(name)


def _cap_problem(name, desc) -> str | None:
    """一项新增能力的格式问题；没有问题返回 None。parse_caps_change 与 process_caps 用同一套规则。"""
    problem = _name_problem(name)
    if problem:
        return problem
    if not isinstance(desc, str) or not desc.strip():
        return '说明不能为空：%s' % _quoted(name)
    # 说明是一句话：--mine、回执、清单都按行排
    if '\r' in desc or '\n' in desc:
        return '说明不能换行：%s' % _quoted(name)
    if len(desc) > CAP_DESC_MAX:
        return '说明不能超过 %d 字：%s' % (CAP_DESC_MAX, _quoted(name))
    return None


def parse_caps_change(adds: list[str], removes: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """把 --add 与 --remove 的原文解析成 ([(名字, 说明), …], [名字, …])；两头去空白，removes 去重。
    不合法抛 ValueError（中文消息）：命令行原样报给用户，什么都不入队。"""
    add = []
    for spec in adds:
        cap = parse_cap(spec)
        if cap is None:
            raise ValueError('能力项要写成 名字=说明（两头都不能为空）：%s' % _quoted(spec))
        problem = _cap_problem(*cap)
        if problem:
            raise ValueError(problem)
        add.append(cap)
    remove = []
    for raw in removes:
        name = _norm(raw)
        problem = _name_problem(name)
        if problem:
            raise ValueError(problem)
        if name not in remove:
            remove.append(name)
    return add, remove


def process_caps(req: dict, store: Store) -> None:
    """caps 队列的处理器（router 调用）：核对身份 → 严格读能力项文件 → 校验整条改动 → 写 caps/ 并投回执。
    任何一条不过，整条拒绝，一个文件都不写。回执的 id 由请求编号决定：崩溃重放不产生第二条。"""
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
    receipt = 'caps-%s' % req['id']
    # 严格读法：有文件却读不出或不成形就整条拒绝——当成“没有”会抹掉这个 agent 自己的能力项，
    # 跳过它会让重名漏过去。原因里不点任何文件、agent 或路径
    try:
        records = {}
        for f in sorted(store.caps_dir.glob('*.json')):
            items = store._read_caps(f)
            if items is not None:
                records[f.name[:-5]] = items
    except ValueError:
        store.deliver(name, store.notice_msg(
            '能力变更被拒：现在读不出能力项文件，核对不了重名，你的能力项没有动，请稍后重试，或告诉操作者。',
            id=receipt))
        return
    reasons, fresh = [], []
    for item in req.get('add') or []:
        n, d = _norm(item.get('name')), _norm(item.get('desc'))
        problem = _cap_problem(n, d)
        if problem:
            reasons.append(problem)
        else:
            fresh.append({'name': n, 'desc': d})
    # 名字全网唯一：别的 agent 声明过的都算被占，注册记录已不在的孤儿文件也算；
    # 自己声明过的可以再声明（改说明）
    taken = {c['name'] for owner, items in records.items() if owner != name
             for c in items}
    reasons += ['能力名已被占用：%s' % _quoted(c['name']) for c in fresh if c['name'] in taken]
    # 改动后的名单，按名字去重：原有的留在原位（重新声明的原位换说明），移除的去掉，新的排在后面
    removes = [_norm(r) for r in req.get('remove') or []]
    result = {}
    for c in records.get(name) or []:
        if c['name'] not in removes:
            result[c['name']] = c
    for c in fresh:
        result[c['name']] = c
    if len(result) > MAX_CAPS:
        reasons.append('能力项超过上限 %d 项（改动后共 %d 项）' % (MAX_CAPS, len(result)))
    if reasons:
        store.deliver(name, store.notice_msg('能力变更被拒：%s' % '；'.join(reasons), id=receipt))
        return
    caps = list(result.values())
    store.set_caps(name, caps)
    if caps:
        body = '能力已更新，你现在提供：\n' + '\n'.join(
            '%s：%s' % (_quoted(c['name']), c['desc']) for c in caps)
    else:
        body = '能力已更新，你现在没有声明任何能力项'
    store.deliver(name, store.notice_msg(body, id=receipt))


# ---- 清单：A 能问什么（设计 6.2）----

def catalog(store: Store, name: str) -> list[dict]:
    """name 的清单：与它双向接着、注册记录还在的 agent 的全部能力项，合并后按名字排序；不含自己的。
    纯读盘，不经 router。all_caps() 是宽容读法，读不出的文件已经跳过；单向接着的不算——只能发，等不到回答。"""
    outs = store.out_edges(name)
    items = []
    for provider, caps in store.all_caps().items():
        if provider == name or store.agent(provider) is None:
            continue
        if provider not in outs or name not in store.out_edges(provider):
            continue
        items += caps
    return sorted(items, key=lambda c: c['name'])


def render_catalog(items: list[dict], py: str, cli: str) -> str:
    """把清单排成注入的文字（设计 6.2）。items 要非空：空清单不注入，由调用方先判。
    只有能力项的名字和说明：不写提供方是谁、有几家。"""
    lines = ['[link 能力清单] 你的通道那头能问这些：']
    lines += ['  %s   %s' % (c['name'], c['desc']) for c in items]
    lines.append('什么时候问：干活时碰到自己不清楚的数据或知识，上面正好有对应的能力、确有必要，才去问；'
                 '没有对应能力就不要问，自己想办法或告诉操作者。一次问一项还是几项，由你判断。')
    lines.append('问一项："%s" "%s" ask "%s" --body "<问题>"。' % (py, cli, items[0]['name']))
    if len(items) > 1:
        lines.append('问几项："%s" "%s" ask "%s","%s" --body "<问题>"（同一个问题同时发给每一项的提供方）。'
                     % (py, cli, items[0]['name'], items[1]['name']))
    lines.append('调用时把 Bash 的 timeout 设为 360000 毫秒：对方空闲时要先被叫醒，通常要等一两分钟。'
                 '提问前用一句话告诉操作者你要问什么。')
    lines.append('清单会变，每次你开口都会带上最新的；拿不准可以先运行 "%s" "%s" caps。' % (py, cli))
    return '\n'.join(lines)


def render_message(m: dict, py: str, cli: str) -> str | None:
    """一条消息的注入文字；返回 None 表示这条按普通消息排（cli.render 原来的两行格式）。
    现在恒返回 None：提问与回答的文案在后面的任务里填。"""
    return None
