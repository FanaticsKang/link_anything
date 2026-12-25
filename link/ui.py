"""可视化界面：snapshot 把 data/ 组装成一份 JSON 快照（数据层），UiServer 起只听 127.0.0.1 的 http 服务
（页面本身、不需要令牌的 /logo/<harness>.png、带令牌的 /api/state，与带令牌的十六条 POST：/api/department/name、
/api/router/start、/api/router/stop，十二个写接口 /api/agent/create、/api/harness/create、/api/group/create、
/api/agent/delete、/api/request/cancel、/api/request/resend，四条 harness 流程的 /api/harness/delete、
/api/harness/delete/force、/api/harness/cancel、/api/harness/retry，两条连线／拆线的 /api/wire/create、
/api/wire/delete，一条值守熔断「刷新」的 /api/doorkeeper/probe），run 是 link ui 的入口。

快照只读：读文件不改名、不删除、不持目录锁，不调用任何收取类函数（poll_inbox、poll_spool、claim*）；待收的消息
留在收件箱里，等 agent 自己收取。写入原有三处：改名（POST /api/department/name）经 ops.save_department_name
持数据根的目录锁，读—改—写 departments.json（取锁会在数据根下留一个 .lock 文件，同其它目录锁）；停止 router
（POST /api/router/stop）经 ops.stop_router 往数据根下写停止标记 router.stop（router 看到就删掉并退出）；启动 router
（POST /api/router/start）经 ops.start_router 把 cli.py serve 当作后台进程拉起来，拉起时以追加方式打开
<数据根>/log/router-stderr.log（之后由那个进程自己写）。第三期再加六个写接口（页面的写操作，都验过令牌才动盘）：
建 agent（/api/agent/create）与建部门（/api/harness/create）各写一条请求进 requests/pending/（创建走值守代建）；
建群（/api/group/create）两两双向落边＋一条 topo 事件；删 agent（/api/agent/delete）按删除面直删该 agent 的文件、
给它的会话留注销通知、写一条归档请求；取消请求（/api/request/cancel）删 pending/claimed 里的请求文件、并把这次创建已经建出来的会话写成一条归档请求交给值守（200 回执带 archived）；重发
（/api/request/resend）把 claimed 里的请求挑回 pending。
跨机器那期（Task 12）再加四条 harness 流程接口：删除（/api/harness/delete，确认即删身份＋一条
kind=harness-delete 的请求，flows 的监视线程盯收尾）、强删（/api/harness/delete/force，守护会话不在了
时直接清登记与请求）、取消与重试（/api/harness/cancel、/api/harness/retry，对在建的请求）；建部门
（/api/harness/create）同批重写成 {machine, harness, host?, port?, key?, machine_id?} 的完整表单。
五条 harness 路由的错误约定与旧写接口不同（spec §5.3、§7 要求界面给出具体原因）：Invalid 400 带原因、
NotFound／编号找不到 404、登记没删成 409——旧写接口那句固定的「参数不合法」不带原因，只留给建 agent、
建群等旧接口。除写接口写下的请求文件与机器记录（经 ops／flows）之外，不写、不改名、不删除任何文件。
第四期给"添加成员"的请求体加可选字段 project（值必须在项目注册表的标题里，缺席或空串当没填，
见 _body_project 与 ops.request_agent 的 ⑥）。
Store(data_root) 与其它 link 命令一样，在新的或空的数据根下会建出标准骨架目录。正在被写、被挪走的
文件读不到就当它不存在，下一轮刷新再看。
快照的字段（页面按它取值，名字固定）：
  now、router_alive、errors：当前时间、router 在不在线、读不出或不可用的记录（每项一个文件）；
  departments：每个部门（某台机器上的一个 harness）一块，按 (harness, machine) 排序，含 harness、machine、
    machine_id（跨机器那期：'local' 或机器名——页面对着机器发请求用）、
    name（显示名：改过名是改过的名字，否则是 machine）、renamed（是否改过名）、logo（图标的地址
    '/logo/<harness>.png'，没有图标是 null）、doorkeeper（registered / last_patrol / stale）、agents；
    sync（跨机器那期：本机部门 null；对面部门 {state, reason, last_sync, clock_offset}——机器记录里
    router 那组同步健康）、projects（那台机器注册表里的项目标题数组）；
    每个 agent 含 name、harness、desc、session_id、enrolled_at、last_seen、channel、pending、stuck、groups、
    project（第四期：所属项目的标题，记录里带非空字符串才有，否则 null）、
    anomaly（这个 agent 的部门账条目「跑不动了」：{text, ts, kind, source}，没有就是 null）。
    部门从 agent 记录推导，∪ 上只有值守登记、还没有 agent 的 harness（machine 取本机、agents 空数组）——
    值守登记了哪个部门，页面就看得见哪个部门；
  groups：接着线的 agent 连成的一组，含 id（成员名用逗号连接）、members、wires（from / to）、truncated、messages；
    每条消息含 id、ts、from、kind、body、to（持有它的成员）、unread（它还在收件箱里的成员）。
  requests：进行中的操作（界面写下的请求），pending 与 claimed 合并、按 id 排序，每项含 id、kind、
    harness（记录里没有按 ''，不推导成 zcode）、name（记录里带 name 才有，哪种 kind 都可能带）、
    state（'pending' 或 'claimed'）、ts、
    failed／failed_ts（部门账里这条请求的失败原因与时刻，没有就是 null：页面据此显示「创建失败」与原因）；
    建 harness 与删 harness 的两类请求不在这里——它们走 harness_flows
    （跨机器那期）。
  machines：连过的机器（跨机器那期，machines.list_machines，按机器名排序），每项含 machine、host、port、
    phase、sync、reason、last_sync、clock_offset（界面与 router 两组字段的并）；
  harness_flows：在建与在删的 harness（跨机器那期，flows.flow_views——两类 harness 请求各一块）；
  clock_warn：同步时钟差的警告阈值（秒，sync.CLOCK_WARN——页面判「请校时」用这个数，不把常数抄进页面）。
  projects：项目注册表的标题数组（第四期，注册表顺序）；注册表还没同步出来是空数组——正常状态，
    不报 errors。
http 服务：只监听 127.0.0.1；令牌用 secrets 生成，只存在服务进程的内存里，地址形如
http://127.0.0.1:<端口>/#token=<令牌>。GET 只有四条路：/ 返回页面壳（标记＋对样式与脚本的引用，不含任何数据）；
/api/state 验过令牌后返回 snapshot 的 JSON，读数据出错回 500（原因在终端留一行，连续相同的只打一次）；
/logo/<harness>.png 返回部门的图标，不需要令牌（图里没有任何数据）；/static/<名字> 返回壳引用的样式或脚本
文件（静态资产，同样不带任何数据）。POST 有十六条：/api/department/name、十二个写接口（建 agent、建部门、建群、
删 agent、取消与重发请求，跨机器那期再加删 harness、强删、取消与重试建 harness，连线那期再加连线与拆线，
熔断那期再加值守的「刷新」）
都收一个 JSON 请求体——Host、路径、令牌依次验过之后才读（最多 MAX_BODY 字节）与解析（_read_json_body，改名与
写接口共用）；/api/router/start 与 /api/router/stop——同样验过之后启停 router，都不接收请求体
（带了就 400）。十六条都回 200，或出错时一句说明（JSON）——旧写接口是固定的一句，五条 harness 路由带具体
原因（见上面那段）；处理函数里 ops 抛的意外异常都回 500 固定正文（不枚举异常类型），原因经 report_state_error
在终端留一行。
启动与停止 router 共用一把锁（UiServer.start_lock）：同一时刻只许一个请求在启停 router，其余回 409。
验过令牌之后、发出任何回应之前，先把声明的请求体读完（最多 DRAIN_MAX）。拒绝的请求与被拒的其它方法（PUT、DELETE、
PATCH、HEAD）则在回应发出之后、关连接之前，把声明了却还没读的请求体限时读掉（只丢不解析，至多 DRAIN_SECONDS、
DRAIN_MAX；没声明请求体或已读完的不碰套接字）——这是回应（包括拒绝）能到达客户端的机制：Windows 上带着没读的
数据关连接会发 RST，刚发出的回应就丢了。本服务按 HTTP/1.0 应答（没设 protocol_version，用的是 BaseHTTPRequestHandler
的默认，也就没有 keep-alive），每条连接只服务一个请求；排空结束时还有没读的请求体（长度不明，或到时限、出错、读满
DRAIN_MAX 时声明的还没读完）就把 close_connection 置真——这句现在没有作用，是防御性不变量：将来若升级 HTTP/1.1
真有长连接，带残余请求体的连接也不许被复用。
防线（拿不准一律拒绝）：Host 头不是 127.0.0.1:<端口> 或 localhost:<端口> 的 403；Authorization 头与
'Bearer <令牌>' 不是整串相等的 403；POST 只认 POST_ROUTES 里的路径，检查顺序与 GET 一致（Host、路径、令牌）；
PUT、DELETE、PATCH、HEAD 回 405，其余方法（含 OPTIONS）由标准库回 501，同样是拒绝；其余路径 404；不返回 CORS 头；
/logo/<harness>.png：路径只认 LOGO_PATH_RE（不做百分号解码），且文件存在才 200，否则 404；
/static/<名字>：名字只认 STATIC_TYPES 名单（不做百分号解码），读得出才 200，否则 404；
响应带 Cache-Control: no-store，页面响应另带 CSP（脚本与样式都收紧为 'self'：壳引用的文件与图标也是本服务给的）。
"""
import json
import math
import os
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from link import anomaly, blobs, breaker, dept, machines, ops, remote, router, transfer, wake
from link.ported import now, read_json, read_text_retry, valid_key
from link.store import Store
from link import workspace

# http 服务只监听本机回环地址：别的机器连不上
HOST = '127.0.0.1'
# 每个群只返回最近这么多条消息。它只限制响应的条数：_messages 每一轮仍要读取并解析归档里的每一个文件，耗时随
# 归档线性增长（约 0.14 毫秒一个文件）；读取的优化留待后续迭代（见《2026-11-29-link-anything-ui-design.md》第 9 节）
MAX_MESSAGES = 200
INDEX = Path(__file__).resolve().parent / 'static' / 'index.html'
# 各部门的图标（每个 harness 一张，文件名是 <harness>.png）放在这里；以后接新的 harness，放一张图进去就行
LOGO_DIR = Path(__file__).resolve().parent / 'static' / 'logos'
# 页面拆分后（2026-12-03）：壳 index.html 引用的样式与脚本也在 static/ 下；GET /static/<名字> 只认这张表里
# 的名字（页面按功能拆成多个文件，每个不超过 800 行——这条约束有测试钉着）
STATIC_DIR = Path(__file__).resolve().parent / 'static'
STATIC_TYPES = {
    'ui.css': 'text/css; charset=utf-8',
    'app.js': 'text/javascript; charset=utf-8',
    'contacts.js': 'text/javascript; charset=utf-8',
    'workflow.js': 'text/javascript; charset=utf-8',
    'forms.js': 'text/javascript; charset=utf-8',
    'wire.js': 'text/javascript; charset=utf-8',
    'boot.js': 'text/javascript; charset=utf-8',
}


def _agent_records(store, errors) -> list[tuple[str, dict]]:
    """合法的 agent 记录：[(名字, 记录)]，按名字排序；读不出或不可用的报进 errors（'agents/<文件名>'）后跳过。

    读法复用 wake._readable_agents（读不出、读出来不是字典的它已经跳过，文件名交给 on_bad）。
    这里再验名字：记录里的 name 必须合法（valid_key）且与文件名一致——名字要拿来拼收件箱目录、
    当群号的成分，对不上就只报错，不用它。"""
    def on_bad(fname):
        errors.append('agents/' + fname)

    recs = []
    for fname, rec in wake._readable_agents(store, on_bad):
        name = rec.get('name')
        if name != fname[:-5] or not valid_key(name):
            errors.append('agents/' + fname)
            continue
        recs.append((name, rec))
    return sorted(recs, key=lambda r: r[0])


def _wires(store) -> list[tuple[str, str]]:
    """全部接线 [(from, to)]，从边文件名 <from>__<to>.json 解析（同 store.out_edges 的读法，不读文件内容）。

    两个名字都合法（valid_key）才算，自己接自己的不算线；对端在不在注册表由调用方过滤。"""
    wires = []
    for f in store.edges_dir.glob('*.json'):
        parts = f.name[:-5].split('__')
        if len(parts) != 2 or parts[0] == parts[1]:
            continue  # 不是 <a>__<b>.json 的形状，或自己接自己
        if valid_key(parts[0]) and valid_key(parts[1]):
            wires.append(tuple(parts))
    return wires


def _groups(names, wires) -> list[list[str]]:
    """连通块 [[成员, …], …]：把 agent 当点、接线当线（不分方向），连在一起的一组是一个群。

    成员排序，群与群之间按各自最小的成员排序；不足两个成员的不算群。
    wires 的两端都已在 names 里（调用方过滤过）。"""
    neighbors = {n: set() for n in names}
    for a, b in wires:
        neighbors[a].add(b)
        neighbors[b].add(a)
    seen = set()
    groups = []
    for start in sorted(names):
        if start in seen:
            continue
        block, stack = [], [start]
        seen.add(start)
        while stack:
            member = stack.pop()
            block.append(member)
            for other in neighbors[member]:
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        if len(block) > 1:
            groups.append(sorted(block))
    return groups


def _text(value, default):
    """记录里的一个文字字段（消息的 body、from、kind，agent 的 desc）：缺失或为 None 用 default，不是字符串的转成字符串。
    手写或损坏的文件里什么类型都可能有；快照对外承诺这几个字段一定是字符串，页面才不必再防。"""
    if value is None:
        return default
    return value if isinstance(value, str) else str(value)


def _body_project(req):
    """写接口请求体里的可选字段 project（第四期）：值是非空字符串就照传，缺席、空串或别的类型
    （页面发不出、手工构造的请求体才可能有）都按 None——当没填。在不在项目清单里是
    ops.request_agent 的事，这一层只把值钉成"非空字符串或 None"。"""
    value = req.get('project')
    return value if isinstance(value, str) and value else None


def _finite_number(value):
    """是不是有限的数字：int 或 float，不含布尔值、NaN、Infinity。"""
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _time_or_none(value):
    """记录里的一个时间字段（最近活动、注册时间、巡检时间）：有限的数字、且绝对值小于 1e15 秒才原样给出，否则 None。
    不设上限的话任意大的整数会原样发出（它是合法 JSON），浏览器却把它读成 Infinity，时间显示成 NaN-NaN NaN:NaN；
    页面拿到 None 显示"未知"。"""
    return value if _finite_number(value) and abs(value) < 1e15 else None


def _files_of(rec) -> list:
    """取件单钉成页面上安全的形状：[{name, size, type}]（名字与类型是字符串、大小是非负整数）；
    不成形、不是列表给 []——一条手改坏的消息不能让整份快照失败。"""
    files = rec.get('files')
    if not isinstance(files, list):
        return []
    out = []
    for f in files:
        if not isinstance(f, dict):
            continue
        size = f.get('size')
        out.append({'name': _text(f.get('name'), ''),
                    'size': int(size) if _finite_number(size) and size >= 0 else 0,
                    'type': _text(f.get('type'), 'application/octet-stream')})
    return out


def _transit_of(store, rec, progress):
    """一条暂存记录的传输进度：还在等的目标各自欠的文件大小之和（同一台机器欠同一份文件只算一次）
    与其中在途已传的字节（送的那段记在目标机器名下、取的那段记在发件人机器名下——transfer.plan 的
    Job 就是这么拼进度键的）。没有在等的目标（都投了、或全失败）给 None。"""
    targets = rec.get('targets')
    if not isinstance(targets, dict) or not targets:
        return None
    msg = rec.get('msg') or {}
    # sha 只在原始取件单里有（_files_of 钉给页面的形状把它去掉了）：欠什么、欠多少按原始清单算
    raw = msg.get('files') if isinstance(msg.get('files'), list) else []
    sizes = {f['sha']: f.get('size') for f in raw
             if isinstance(f, dict) and isinstance(f.get('sha'), str)}
    pairs = {}
    for info in targets.values():
        if not isinstance(info, dict):
            continue
        machine = info.get('machine')
        got = info.get('got') or []
        for sha, size in sizes.items():
            if sha in got or (machine == dept.LOCAL and blobs.has(store, sha)):
                continue
            pairs.setdefault((machine, sha), size)
    if not pairs:
        return None
    sender = dept.norm_machine(rec.get('from_machine'))
    done = 0
    counted = set()
    for (machine, sha) in pairs:
        key = '%s/%s' % (machine, sha)
        if machine != sender and not isinstance(progress.get(key), dict):
            # 目标键上没有在途项：欠的那段多半是取（pull，中心还没有这份文件），记在发件人机器名下——
            # 不补查的话，对面发文件给本机在界面上永远「传输中 0 B」
            key = '%s/%s' % (sender, sha)
        if key in counted:      # 几台目标欠同一份、中心还没有：取的是同一段，已传的字节只数一次
            continue
        counted.add(key)
        item = progress.get(key)
        if isinstance(item, dict):
            value = item.get('done')
            if _finite_number(value) and value > 0:
                done += int(value)
    return {'done': done, 'total': sum(size for size in pairs.values() if isinstance(size, int))}


def _messages(store, members) -> tuple[list[dict], bool]:
    """一个群的聊天记录 (消息, truncated)：逐个成员读它的收件箱与归档里的 *.json，按 id 去重；
    中心的暂存记录（holding/msgs，等文件的消息）也进来——它的 to 是「已经持有它的成员 ∪ 还在等它的目标 ∪ 已传送失败的目标」。

    一条消息发给几个人，每人那里一份：to 是持有它的成员，unread 是它还在收件箱里的成员（都排序）。
    读不出、不是字典、id 不是字符串的跳过。from、body、kind 一定是字符串（_text：缺失或为 None 时
    前两个为 ''、kind 为 'msg'，别的类型转成字符串）；ts 不是时间戳（NaN、Infinity、别的类型，或大到浏览器
    会读成 Infinity 的数，见 _time_or_none）按 0.0——字段类型固定，整份快照也才能按合法 JSON 发出去。
    每条消息另有三样（带附件那期）：files 是取件单 [{name, size, type}]（没有是 []）、transit 是
    {"done", "total"}（不在传是 None）、failed 是一句失败原因（没有是 None）。
    按 (ts, id) 升序，只留最后 MAX_MESSAGES 条；原总数超过 MAX_MESSAGES 时 truncated 为 True。"""
    found = {}  # id → (记录, 持有它的成员, 它还在收件箱里的成员)
    for member in members:
        folders = ((store.inbox_dir(member), True), (store.archive_dir(member), False))
        for folder, in_inbox in folders:
            for f in folder.glob('*.json'):
                try:
                    rec = json.loads(read_text_retry(f))
                except (OSError, ValueError):
                    continue  # 刚好被收走、被占用读不出，或内容不是 JSON：当它不存在
                mid = rec.get('id') if isinstance(rec, dict) else None
                if not isinstance(mid, str):
                    continue
                _rec, to, unread = found.setdefault(mid, (rec, set(), set()))
                to.add(member)
                if in_inbox:
                    unread.add(member)
    # 暂存中（等文件）的消息：把「还在等它的目标 ∪ 已传送失败的目标」并进 to，进度与失败原因单独记
    progress = transfer.progress(store)
    transit, failed = {}, {}
    holding = store.root / 'holding' / 'msgs'
    for f in sorted(holding.glob('*.json')) if holding.is_dir() else []:
        try:
            rec = json.loads(read_text_retry(f))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get('msg'), dict):
            continue
        msg = rec['msg']
        mid = msg.get('id')
        if not isinstance(mid, str):
            continue
        targets = rec.get('targets')
        if not isinstance(targets, dict):
            targets = {}                               # 手改坏的记录按没有：一条坏记录不能 500 整份快照
        lost = rec.get('failed')
        if not isinstance(lost, dict):
            lost = {}                                  # 同上；已作废的目标也算在 to 里：失败要让人看见
        waiting = {t for t in targets if t in members}
        failed_to = {t for t in lost if t in members}
        _rec, to, _unread = found.setdefault(mid, (msg, set(), set()))
        to |= waiting | failed_to
        transit[mid] = _transit_of(store, rec, progress)
        failed[mid] = transfer.failed_text(rec) or None
    msgs = []
    for mid, (rec, to, unread) in found.items():
        ts = _time_or_none(rec.get('ts'))
        msgs.append({'id': mid, 'ts': 0.0 if ts is None else ts,
                     'from': _text(rec.get('from'), ''), 'kind': _text(rec.get('kind'), 'msg') or 'msg',
                     'body': _text(rec.get('body'), ''), 'to': sorted(to), 'unread': sorted(unread),
                     'files': _files_of(rec), 'transit': transit.get(mid), 'failed': failed.get(mid)})
    msgs.sort(key=lambda m: (m['ts'], m['id']))
    return msgs[-MAX_MESSAGES:], len(msgs) > MAX_MESSAGES


def _doorkeeper(store, key, ts, errors, clock_offset=0.0) -> dict:
    """部门标题栏的字段：registered、last_patrol、stale、breaker、probe；key 是部门的键 (harness, machine)。

    值守登记按部门 ID 存（doorkeeper_of）：key 里的 machine 是显示名，本机（machine 就是这台
    机器的名字）部门的 ID 是 harness 名，对面是 机器__harness。last_patrol 不是时间戳
    （_time_or_none）按空值。读登记、判失联出错（文件读不出、不是 JSON、记录不是字典、
    last_patrol 不是数字）时只报 'doorkeepers/<部门 ID>.json'，按未登记处理。clock_offset
    是对面机器的时钟差（中心 − 对面）：登记是对面写的正本、巡检章按对面时钟盖，失联判定
    先补差（R38）；last_patrol 照原值下发——页面的相对时间自己补差，不双重修正。

    breaker（值守自己的模型连续失败时的熔断）：有效的那笔由 breaker.view 给出，四个时刻已按
    clock_offset 补成本机时钟；登记里有这笔却不成的按没有熔断显示，并把登记文件名报进 errors。
    probe 为 True 才渲染「刷新」按钮：登记是本机写的才改得动，对面部门的正本在那台机器上。"""
    info = {'registered': False, 'last_patrol': None, 'stale': False, 'breaker': None, 'probe': False}
    # 部门 ID 从 (harness, machine) 拼：本机的 machine 在 key 里是显示名，先归回 'local'
    did = dept.dept_id(dept.LOCAL if key[1] == ops.this_machine() else key[1], key[0])
    try:
        rec = store.doorkeeper_of(did)
        if isinstance(rec, dict) and rec:
            # 先把三样都算出来再改 info：任何一步抛错时 info 还是"未登记"，不会被改了一半
            stale = wake.patrol_stale(store, did, ts, clock_offset)
            tripped = breaker.view(store, did, clock_offset)
            broken = tripped is None and breaker.malformed(store, did)
            info.update(registered=True, last_patrol=_time_or_none(rec.get('last_patrol')), stale=stale,
                        breaker=tripped)
            if broken:
                errors.append('doorkeepers/%s.json' % did)
    except (OSError, ValueError, TypeError, AttributeError):
        errors.append('doorkeepers/%s.json' % did)
    info['probe'] = key[1] == ops.this_machine()
    return info


def _requests(store, errors) -> list[dict]:
    """进行中的操作（界面写下的请求）：pending 与 claimed 两处合并，每项
    {id, kind, harness, name?, state: 'pending'|'claimed', ts}，按 id 排序。

    读法照 _agent_records 的样式（逐个文件、按文件名排序）：读不出的（不是 JSON、解不成
    UTF-8、被占着）与读出来不是对象（手改过、写一半）的报 'requests/<文件名>' 进 errors 后
    跳过；正好被认领走、被取消的（FileNotFoundError）当它不存在，下一轮刷新再看。
    id 从记录里来，记录里没有可用的（缺失、不是非空字符串）按文件名——requests/ 里它就叫
    这个名字，页面拿 id 才指得回这条请求。kind 与 harness 是页面要直接显示的文字字段，照
    _text 钉成字符串（缺失为 ''；harness 缺失不推导成 zcode——请求还没有 agent 记录）。
    name 记录里带了才有（哪种 kind 都可能带，删 agent 写的 archive 请求也带），照 _text 钉成字符串——
    手改的请求文件里它什么类型都可能有（JSON 的 NaN 读成 float），照原样下发会让整份快照发不成合法 JSON。
    ts 是 store 写请求时补的浮点，照 _time_or_none 防一道（手改坏的按 None，不下发 NaN/Infinity）。"""
    items = []
    for state, folder in (('pending', store.requests_dir / 'pending'),
                          ('claimed', store.requests_dir / 'claimed')):
        if not folder.is_dir():
            continue
        for f in sorted(folder.glob('*.json')):
            try:
                rec = json.loads(read_text_retry(f))
            except FileNotFoundError:
                continue  # 正好在被认领、被取消：当它不存在
            except (OSError, ValueError):
                errors.append('requests/' + f.name)
                continue
            if not isinstance(rec, dict):
                errors.append('requests/' + f.name)
                continue
            rid = rec.get('id')
            if not (isinstance(rid, str) and rid):
                rid = f.name[:-5]
            if rec.get('kind') in ('harness', 'harness-delete'):
                continue   # 建/删 harness 的两类请求走 harness_flows（跨机器那期）：不进"进行中的操作"
            item = {'id': rid, 'kind': _text(rec.get('kind'), ''),
                    'harness': _text(rec.get('harness'), '')}
            name = rec.get('name')
            if name is not None:
                item['name'] = _text(name, '')   # 不是字符串的转成字符串：快照要一直是合法 JSON
            item['state'] = state
            item['ts'] = _time_or_none(rec.get('ts'))
            items.append(item)
    items.sort(key=lambda r: r['id'])
    return items


def _doorkeeper_depts(store, errors) -> list[tuple[str, str]]:
    """有值守登记的部门 (harness, machine)，按文件名排序——部门推导的另一半：只有值守、
    还没有 agent 的部门也算一个。文件名就是部门 ID（本机 zcode、对面 机器__harness），用
    dept_split 拆成 (harness, machine)；本机部门的 machine 是 'local'，出部门块时再换成
    本机名（snapshot 的并集处）。

    读法照 _requests：读不出的（不是 JSON、解不成 UTF-8、被占着）与读出来不是对象的报
    'doorkeepers/<文件名>' 进 errors 后跳过（这样的部门认不出来，出不了部门块）；
    正好在被改写、被替换的（FileNotFoundError）当它不存在。"""
    if not store.doorkeepers_dir.is_dir():
        return []
    depts = []
    for f in sorted(store.doorkeepers_dir.glob('*.json')):
        try:
            rec = json.loads(read_text_retry(f))
        except FileNotFoundError:
            continue  # 正好在被改写：当它不存在
        except (OSError, ValueError):
            errors.append('doorkeepers/' + f.name)
            continue
        if isinstance(rec, dict):
            machine, harness = dept.dept_split(f.name[:-5])
            depts.append((harness, machine))
        else:
            errors.append('doorkeepers/' + f.name)
    return depts


def logo_url(harness: object) -> str | None:
    """一个 harness 的图标地址 '/logo/<harness>.png'；没有图标是 None。

    要三样都齐：harness 是字符串；拼出来的路径匹配 LOGO_PATH_RE（名字只许 1 到 64 个字母、数字、下划线、连字符，
    名字里有别的字符的 harness 永远没有 logo）；LOGO_DIR/<harness>.png 是文件。快照与 GET /logo/ 用的是同一条正则，
    快照里给出的地址路由一定认。判不出是不是文件（OSError，比如没有权限看这个目录）也当作没有图标。"""
    if not isinstance(harness, str):
        return None
    url = '/logo/%s.png' % harness
    if not LOGO_PATH_RE.match(url):
        return None
    try:
        found = (LOGO_DIR / (harness + '.png')).is_file()
    except OSError:
        found = False   # 判不出是不是文件：当作没有
    return url if found else None


def _sync_fields(rec) -> dict:
    """机器记录里 router 那组同步字段的钉型版本 {state, reason, last_sync, clock_offset}：
    state、reason 非字符串按 None，last_sync 不是时间戳按 None（_time_or_none），clock_offset
    不是有限数字按 0.0。记录是 new_machine_record 建齐四键的，手改坏也照旧下发——页面的
    同步一栏不能因为一个坏值空掉，整份快照也不能混进 NaN（allow_nan=False 会整页 500）。"""
    offset = rec.get('clock_offset')
    return {'state': rec.get('sync') if isinstance(rec.get('sync'), str) else None,
            'reason': rec.get('reason') if isinstance(rec.get('reason'), str) else None,
            'last_sync': _time_or_none(rec.get('last_sync')),
            'clock_offset': offset if _finite_number(offset) else 0.0}


def _machines_section(store) -> list[dict]:
    """连过的机器（跨机器那期）：machines.list_machines 整理成 {machine, host, port, phase,
    kind, sync, reason, last_sync, clock_offset}，按机器名排序——页面的「连过的机器」，port、
    机器类型与同步健康都要显示。host、phase、kind 非字符串（或空串）按 None，port 不是
    有限数字按 None；手改坏的记录连自己是谁（machine）都不知道的不出块。"""
    items = []
    for rec in machines.list_machines(store):
        name, host, phase, port = rec.get('machine'), rec.get('host'), rec.get('phase'), rec.get('port')
        if not isinstance(name, str) or not name:
            continue
        # sync 给机器记录里的原值（'none'/'online'/…），departments[].sync 才是 _sync_fields
        # 那份 {state, …}——两处名字不同，页面按各自的一栏取
        healthy = _sync_fields(rec)
        items.append({'machine': name,
                      'host': host if isinstance(host, str) else None,
                      'port': port if _finite_number(port) else None,
                      'phase': phase if isinstance(phase, str) else None,
                      'kind': (rec.get('kind') if isinstance(rec.get('kind'), str)
                               and rec.get('kind') else None),
                      'sync': healthy['state'], 'reason': healthy['reason'],
                      'last_sync': healthy['last_sync'], 'clock_offset': healthy['clock_offset']})
    items.sort(key=lambda item: item['machine'])
    return items


def snapshot(store, ts=None) -> dict:
    """把 data/ 组装成一份快照（只读）；ts 省略时取当前时间。

    一个坏记录只报进 errors（每项一个文件），其余照常——不让一个坏文件拖垮整页。
    第四期加两项：顶层 projects（项目注册表的标题数组，store.projects 宽容读——注册表
    还没同步出来是空数组，不报 errors）与每个 agent 的 project（记录里带非空字符串
    才有，否则 None）。跨机器那期（Task 12）再加：machines（连过的机器）、harness_flows
    （在建与在删的 harness，flows.flow_views——flows 在函数里 import，与 run() 同一条
    纪律）、clock_warn（sync.CLOCK_WARN，页面判「请校时」），部门的 machine_id、sync
    （对面的同步健康）与 projects（那台机器注册表里的项目）；R36 又加 pubkeys（本机
    ~/.ssh 里公钥的名字，新建表单的密钥下拉用——remote 已在顶层 import）。异常那期再加：
    每个 agent 的 anomaly（部门账里「这个 agent 跑不动了」的那条，没有就是 None）与每行请求的
    failed／failed_ts（创建请求失败的原因与时刻，没有就是 None）——两样都取自 anomaly.detect。"""
    ts = now() if ts is None else ts
    errors = []
    # 部门账读一次就够（页面约每 2 秒轮询一次，别每行重算）：detect 已把各部门的账并成按
    # 名字／编号索引的两只映射，这里只取用。读侧的过滤（过期、agent 又动了、请求没了、跨部门
    # 取新 ts）都在 detect 里，不在这里重复判。它自己已逐文件兜坏记录；外面这层是最后的保险：
    # 账读崩了只当作没有账（报 'anomaly' 进 errors），页面照常出，绝不因一本账 500
    try:
        led = anomaly.detect(store, ts)
    except Exception:  # noqa: BLE001  接任何异常：账读不出来只是少显示，不能让整页 500
        led = {'agent': {}, 'request': {}}
        errors.append('anomaly')
    try:
        router_alive = store.router_alive()
    except (OSError, ValueError, TypeError, AttributeError):
        # 心跳文件读不出、不是 JSON，或读出来不是字典、ts 不是数字：按不在线算，只报错不外抛
        router_alive = False
        errors.append('router.heartbeat')

    # 桥的服务身份不进通讯录与工作流（第五期）：滤掉之后再推导部门与群
    records = _agent_records(store, errors)
    names = {name for name, _rec in records}
    # 两端都在注册表里的线才进群：对端已不在的边文件不算群里的线
    wires = [w for w in _wires(store) if w[0] in names and w[1] in names]
    blocks = _groups(names, wires)
    # 连通块互不相交，一个 agent 最多在一个群里
    group_of = {name: ','.join(members) for members in blocks for name in members}

    try:
        stuck = set(wake.stuck(store))
    except (OSError, ValueError, TypeError, AttributeError):
        # 重试状态文件读不出、不是 JSON 或读出来形状不对；或某个记录的 name 含文件名非法字符——
        # wake.stuck 不验名字，拿它拼路径时抛 OSError。都按没有叫不醒的处理，只报错不外抛
        stuck = set()
        errors.append('wakestate')

    requests = _requests(store, errors)   # 进行中的操作：pending 与 claimed 里的请求
    # 账里记过的请求行带上原因与时刻（前端据此显示「创建失败」并解禁重发）：detect 的映射已按
    # 编号索引，取不到就是 None。两列每行都写——前端不必先判键在不在；_requests 本身不动，
    # 它只管把两个目录读成行。时刻照本文件的规矩过一道 _time_or_none：账是盘上会被人手改的
    # 文件，NaN／Infinity 若漏到这里，allow_nan=False 会把整页打成 500
    for row in requests:
        entry = led['request'].get(row['id'])
        row['failed'] = entry['text'] if entry is not None else None
        row['failed_ts'] = _time_or_none(entry.get('ts')) if entry is not None else None

    dept_names = ops.load_departments(store, errors)   # {harness: {machine: 名字}}：读不出时已报进 errors、当作没有
    by_department = {}
    for name, rec in records:
        harness, machine = ops.department_of(rec)
        # 这个 agent 的账（没有就是 None，前端据此显示红芯片与原因行）：按名字取——detect 已把
        # 各部门的账合成一只映射，快照这边不算部门 ID。账是盘上会被人手改的文件，时刻照本文件
        # 的规矩过一道 _time_or_none（非有限的按 None 下发），不能让 NaN 混进 allow_nan=False
        anomaly_entry = led['agent'].get(name)
        if anomaly_entry is not None:
            anomaly_entry = {**anomaly_entry, 'ts': _time_or_none(anomaly_entry.get('ts'))}
        by_department.setdefault((harness, machine), []).append({
            'name': name,
            'harness': harness,
            'desc': _text(rec.get('desc'), ''),
            'session_id': rec.get('session_id'),
            'enrolled_at': _time_or_none(rec.get('enrolled_at')),
            'last_seen': _time_or_none(rec.get('last_seen')),
            'channel': store.channel(name),  # 同 agent 自己执行 link me 看到的一致
            'pending': len(list(store.inbox_dir(name).glob('*.json'))),
            'stuck': name in stuck,
            'groups': [group_of[name]] if name in group_of else [],
            # 第四期：agent 所属项目——记录里带的是非空字符串才有，老记录/手改坏的按 None
            'project': rec.get('project') if isinstance(rec.get('project'), str)
                       and rec.get('project') else None,
            # 异常那期：这个 agent 跑不动的账（上面已算好；没有就是 None）
            'anomaly': anomaly_entry,
        })

    # 门部门∪值守：只有值守登记、还没有 agent 的部门也出一块（agents 空数组）——值守在哪个
    # 部门，页面就看得见哪个部门。登记文件名（部门 ID）拆出的 machine 是 'local'（本机登记文件）
    # 时换成本机显示名；按换完之后的部门键判重：本机有值守、agent 都在别的机器上的 harness，
    # 本机这个部门照样出一块空块——那是个真的部门，不是重复
    for harness, machine in _doorkeeper_depts(store, errors):
        key = (harness, ops.this_machine() if machine == dept.LOCAL else machine)
        if key not in by_department:
            by_department[key] = []

    # 部门按 (harness, machine) 排序，不按显示名：改名不挪动部门的位置
    departments = []
    for key in sorted(by_department):
        harness, machine = key
        display, renamed = ops.display_name(dept_names, harness, machine)
        # 跨机器那期：machine_id 是发请求时对得回机器记录的那个名字（本机 'local'，key 里的
        # machine 是显示名、本机就是这台机器自己的名字）；对面的部门带上机器记录里 router
        # 那组同步健康，项目清单按部门的机器读各自的注册表
        machine_id = dept.LOCAL if machine == ops.this_machine() else machine
        mrec = machines.get_machine(store, machine_id) or {} if machine_id != dept.LOCAL else {}
        sync = None if machine_id == dept.LOCAL else _sync_fields(mrec)
        departments.append({
            'harness': harness,
            'machine': machine,
            'machine_id': machine_id,
            'name': display,
            'renamed': renamed,
            'logo': logo_url(harness),
            # 对面部门的失联判定补上那台机器的时钟差（R38）——就是 sync 里那个数，不再读一遍记录
            'doorkeeper': _doorkeeper(store, key, ts, errors,
                                      0.0 if sync is None else sync['clock_offset']),
            'agents': by_department[key],
            'sync': sync,
            'projects': [p.get('title') for p in store.projects(machine_id)
                         if isinstance(p.get('title'), str)],
        })
    groups = []
    for members in blocks:
        messages, truncated = _messages(store, members)
        inside = set(members)
        groups.append({
            'id': ','.join(members),
            'members': members,
            'wires': [{'from': a, 'to': b} for a, b in sorted(wires)
                      if a in inside and b in inside],
            'truncated': truncated,
            'messages': messages,
        })
    # 跨机器那期：flows 与 sync 都在函数里 import——flows 的函数里要 import ops（顶层互
    # import 会成环），sync 顶层拖着 remote；ui 不在钩子热路径上，这两个 import 不付热路径的钱
    from link import flows
    from link import sync    # 只取 CLOCK_WARN 一个常数
    return {'now': ts, 'router_alive': router_alive, 'errors': errors,
            'departments': departments, 'groups': groups, 'requests': requests,
            # 第四期：项目注册表的标题数组（注册表顺序）。注册表还没同步出来（值守头一轮
            # 巡检之前）是空数组——那是正常状态，不报 errors；读不出的 store.projects 同样宽容成 []
            'projects': [p.get('title') for p in store.projects()
                         if isinstance(p.get('title'), str)],
            # 跨机器那期：连过的机器、在建/在删的 harness 流程、时钟差的警告阈值
            'machines': _machines_section(store),
            'harness_flows': flows.flow_views(store),
            'clock_warn': sync.CLOCK_WARN,
            # R36：新建 harness 表单里密钥下拉的候选——只有 ~/.ssh/*.pub 的文件名（去掉 .pub），
            # 没有密钥内容；pubkey_choices 本就按名字排序，这里再排一遍不依赖那个约定
            'pubkeys': sorted(remote.pubkey_choices())}


# ---- http 服务与防线 ----

# 页面响应的内容安全策略：壳引用的脚本与样式文件、数据请求与图标（/logo/）都只来自本服务——脚本与样式从
# 拆分起走外部文件，收紧掉 'unsafe-inline'；其余来源一概不许
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
       "connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'")
# 拒绝时的正文：各一句中文说明（text/plain），不带请求里的任何内容
_DENIED = '拒绝访问\n'.encode('utf-8')         # 403：Host 不对或令牌不对，正文不区分是哪一个
_NOT_FOUND = '没有这个路径\n'.encode('utf-8')   # 404
_GET_ONLY = '只接受 GET\n'.encode('utf-8')      # 405
# /api/state 读数据出错时的正文：固定一句说明，不带异常内容（页面显示"读取失败"，下一轮重试）
_STATE_ERROR = json.dumps({'error': '读取数据失败，稍后重试'}, ensure_ascii=False).encode('utf-8')
# Content-Length 只能恰好是一行、全是 ASCII 数字。用 \A...\Z 而不是 ^...$：$ 还会放过尾随换行；
# 不拿 int() 判：它接受 '5_0' 与全角数字
_LENGTH_RE = re.compile(r'\A[0-9]+\Z')
# POST 的请求体最多这么多字节：声明的 Content-Length 超过它就拒绝。8192 放得下一张顶格的"添加成员"表单
# （20 项能力、说明 500 字，JSON 约 6KB）；第三期加写接口之前是 4096，放不下
MAX_BODY = 8192
# 验过令牌后、发回应之前最多读完这么多字节，超出的丢掉：不读完就关连接，客户端有一定概率收不到回应
DRAIN_MAX = 65536
# 回应发出之后还剩声明了却没读的请求体时，关连接之前最多再花这么多秒把它读掉（_drain_left）。
# 是总时长而不是单次读的超时：对端慢慢发，循环也要在时限内自己停
DRAIN_SECONDS = 0.5
# POST 只认这些路径，其余 404（前三个是改名与 router 的启停；中间六个是第三期的写接口；
# 再四条是跨机器那期的 harness 流程——删、强删、取消、重试；再两条是连线那期的连线与拆线；
# 最后一条是熔断那期值守的「刷新」）
POST_ROUTES = ('/api/department/name', '/api/router/start', '/api/router/stop',
               '/api/agent/create', '/api/harness/create', '/api/group/create',
               '/api/agent/delete', '/api/request/cancel', '/api/request/resend',
               '/api/harness/delete', '/api/harness/delete/force', '/api/harness/cancel',
               '/api/harness/retry', '/api/wire/create', '/api/wire/delete',
               '/api/doorkeeper/probe')
# GET /logo/<harness>.png 只认这个形状，其余 404：harness 是图标文件的文件名，只许 1 到 64 个字母、数字、下划线、
# 连字符——名字里有别的字符的 harness 永远没有 logo（logo_url 用的是同一条）。不做百分号解码，%2F、%20 都不认。
# 用 \A...\Z 而不是 ^...$：$ 还会放过尾随换行（同 _LENGTH_RE）
LOGO_PATH_RE = re.compile(r'\A/logo/([A-Za-z0-9_-]{1,64})\.png\Z')


class _Handler(BaseHTTPRequestHandler):
    """只处理十九个请求：GET /（页面壳，不含任何数据）、GET /api/state（验过令牌后的快照 JSON）、
    GET /logo/<harness>.png（部门的图标，不需要令牌）、GET /static/<名字>（壳引用的样式与脚本文件，
    不需要令牌）；十六条 POST——/api/department/name（验过令牌后给
    部门改名）、/api/router/start 与 /api/router/stop（验过令牌后启动、停止 router），与十二个收 JSON 请求体的
    写接口（验过令牌后才读：建 agent、建部门、建群、删 agent、取消与重发请求、删 harness、强删、取消与重试建
    harness、连线与拆线、值守熔断的「刷新」）。
    其余一律拒绝；拿不准的请求（头缺失、畸形、对不上）也一律拒绝。

    带着没读完的请求体关连接，Windows 会发 RST，客户端有一定概率收不到刚发出的回应。所以 POST 与被拒的其它方法
    （PUT、DELETE、PATCH、HEAD）都在回应发出之后、关连接之前，把声明了却还没读的请求体限时读掉（_drain_left，只丢
    不解析）——这是回应（包括拒绝）能到达客户端的机制。拒绝的决定仍然是不读请求体就做出并发出的，读只为送达；
    没声明请求体的、_read_body 已经读完的，不碰套接字。本服务按 HTTP/1.0 应答（没设 protocol_version，用的是
    BaseHTTPRequestHandler 的默认），每条连接只服务一个请求：连接总是回完就关。do_POST 与 _drain_left 里那几句
    close_connection = True 在此之下是重复保险——它们真正的作用是防御性不变量：将来若升级 HTTP/1.1 真有长连接，
    带残余请求体（排空结束时还有没读的）的连接也不许被复用。"""

    def do_GET(self):
        if not self._host_ok():   # 先验 Host：不对的请求连页面也不给
            self._reply(403, _DENIED)
            return
        path = self._path()
        logo = LOGO_PATH_RE.match(path)
        if path == '/':
            self._reply(200, INDEX.read_bytes(), 'text/html; charset=utf-8', csp=True)
        elif path == '/workspace':
            self._reply(200, (STATIC_DIR / 'workspace.html').read_bytes(),
                        'text/html; charset=utf-8', csp='workspace')
        elif path == '/api/workspace':
            self._state(native=True)
        elif path == '/api/state':
            self._state()
        elif logo:
            self._logo(logo.group(1))
        elif path.startswith('/static/'):
            self._static(path[len('/static/'):])
        else:
            self._reply(404, _NOT_FOUND)

    def do_POST(self):
        """顺序与 GET 一致：Host 不对 403；路径不在 POST_ROUTES 里 404；令牌不对 403。
        三样都过了才由处理函数读请求体：没验过令牌的请求，不做任何取决于请求体的事。
        每条路径回完之后都由 _drain_left 把声明了却没读的请求体限时读掉再关连接（每条连接只服务一个请求，见类
        docstring）。"""
        self._body_read = 0
        try:
            if not self._host_ok():
                self._reply(403, _DENIED)
                return
            path = self._path()
            if path not in POST_ROUTES and path not in workspace.ROUTES:
                self._reply(404, _NOT_FOUND)
                return
            if not self._auth_ok():
                self._reply(403, _DENIED)
                return
            self.close_connection = True   # 本就会关（HTTP/1.0 一问一答）：重复保险，见类 docstring
            if path in workspace.ROUTES:
                self._workspace(path)
                return
            route = {'/api/department/name': self._rename,
                     '/api/router/start': self._router_start,
                     '/api/router/stop': self._router_stop,
                     '/api/agent/create': self._agent_create,
                     '/api/harness/create': self._harness_create,
                     '/api/group/create': self._group_create,
                     '/api/agent/delete': self._agent_delete,
                     '/api/request/cancel': self._request_cancel,
                     '/api/request/resend': self._request_resend,
                     '/api/harness/delete': self._harness_delete,
                     '/api/harness/delete/force': self._harness_delete_force,
                     '/api/harness/cancel': self._harness_cancel,
                     '/api/harness/retry': self._harness_retry,
                     '/api/wire/create': self._wire_create,
                     '/api/wire/delete': self._wire_delete,
                     '/api/doorkeeper/probe': self._doorkeeper_probe}.get(path)
            if route is None:
                self._reply(404, _NOT_FOUND)        # POST_ROUTES 里有、却没有处理函数的路径
            else:
                route()
        finally:
            self._drain_left()

    def _reject(self):
        """PUT、DELETE、PATCH、HEAD 走这里：Host 不对 403，否则 405；回完同样经 _drain_left 排空再关连接
        （每条连接只服务一个请求，见类 docstring）。"""
        self._body_read = 0
        try:
            if not self._host_ok():
                self._reply(403, _DENIED)
            else:
                self._reply(405, _GET_ONLY)
        finally:
            self._drain_left()

    do_PUT = do_DELETE = do_PATCH = do_HEAD = _reject

    def _path(self):
        """请求的路径：请求行里原样的目标去掉 # 与 ? 之后的部分，GET 与 POST 都拿它比。
        不用 self.path：标准库会先把开头的 // 折成 /（防开放重定向），而 // 不是我们认的路径之一，应当 404。"""
        target = self.requestline.split()[1]
        return target.split('#', 1)[0].split('?', 1)[0]

    def _host_ok(self):
        """Host 头恰好一行、且是 127.0.0.1:<端口> 或 localhost:<端口>；缺失、为空、重复、别的域名或别的端口都算不对。"""
        port = self.server.server_address[1]
        hosts = self.headers.get_all('Host') or []
        return len(hosts) == 1 and hosts[0] in ('127.0.0.1:%d' % port, 'localhost:%d' % port)

    def _auth_ok(self) -> bool:
        """Authorization 头恰好一行、且与 'Bearer <令牌>' 整串相等才放行——不做任何解析、容错或大小写处理，
        重复的头也不放行。"""
        auths = self.headers.get_all('Authorization') or []
        return len(auths) == 1 and auths[0] == 'Bearer ' + self.server.token

    def _workspace(self, path):
        origins = self.headers.get_all('Origin') or []
        if origins and origins != ['http://' + self.headers['Host']]:
            self._reply(403, _DENIED)
            return
        # 只有本机独立会话的消息可附带图片，其余接口保持原来的请求上限。
        limit = 6 * 1024 * 1024 if path == '/api/terminal/structured' else MAX_BODY
        data, problem = self._read_json_body(limit)
        if problem:
            return
        try:
            result = workspace.handle(self.server, path, data)
        except PermissionError:
            self._json(403, {'error': '只读或无操作权限'})
        except KeyError:
            self._json(404, {'error': '未找到项目、终端或会话'})
        except (ValueError, TypeError) as exc:
            self._json(400, {'error': str(exc) if type(exc) is ValueError else '参数无效'})
        except RuntimeError as exc:
            self._json(409, {'error': str(exc)})
        except OSError:
            self._json(500, {'error': '本机操作失败，请检查目录和权限'})
        else:
            self._json(200, result)

    def _state(self, native=False):
        """验过令牌（_auth_ok）再读快照。snapshot 抛任何异常、或快照序列化不成合法的 JSON
        （allow_nan=False：混进了 NaN 或 Infinity），都回 500，正文是固定的一句，不带异常内容；原因交给
        UiServer.report_state_error 在终端留一行。"""
        if not self._auth_ok():
            self._reply(403, _DENIED)
            return
        try:
            state = {} if native else snapshot(self.server.store)
            if native or (self.server.store.root / 'cli_projects.json').exists():
                state.update(workspace.snapshot(self.server))
            # allow_nan=False：混进 NaN 或 Infinity 时这里抛 ValueError，走下面 500 的路——
            # 不能回一份浏览器解析不了的 JSON（那样页面会把整份快照丢掉）
            body = json.dumps(state, ensure_ascii=False, allow_nan=False).encode('utf-8')
        except Exception as e:  # noqa: BLE001  读数据的错（含路径、文件名）不进正文，只打到终端
            self.server.report_state_error(e)
            self._reply(500, _STATE_ERROR, 'application/json; charset=utf-8')
            return
        self.server.last_state_error = None   # 快照成功：同一个错下次再出现要重新打
        self._reply(200, body, 'application/json; charset=utf-8')

    def _logo(self, harness: str) -> None:
        """GET /logo/<harness>.png（harness 已匹配 LOGO_PATH_RE）：发这个 harness 的图标，不需要令牌——图里没有任何数据。
        LOGO_DIR 里没有这张图（logo_url 为 None）、或者读的时候读不出（刚好被删了、被占用）都 404：拿不准一律拒绝。"""
        if logo_url(harness) is None:
            self._reply(404, _NOT_FOUND)
            return
        try:
            body = (LOGO_DIR / (harness + '.png')).read_bytes()
        except OSError:
            self._reply(404, _NOT_FOUND)
            return
        self._reply(200, body, 'image/png')

    def _static(self, name: str) -> None:
        """GET /static/<名字>（名字已按字面取自路径，不做百分号解码）：发壳引用的样式或脚本文件，不需要令牌——
        静态资产，不带任何数据。名字不在 STATIC_TYPES 里（多写一个字母、大小写不同、想越界拿别的文件）一律 404；
        在名单里但读不出（刚好被删了、被占用）也 404：拿不准一律拒绝。"""
        ctype = STATIC_TYPES.get(name)
        if name in workspace.ASSETS:
            ctype = workspace.ASSETS[name] + '; charset=utf-8'
        if ctype is None:
            self._reply(404, _NOT_FOUND)
            return
        try:
            body = (STATIC_DIR / name).read_bytes()
        except OSError:
            self._reply(404, _NOT_FOUND)
            return
        self._reply(200, body, ctype)

    def _declared(self):
        """请求怎么声明请求体，返回 (长度, 长度是否靠得住)；_read_body 与 _drain_left 都拿它判，两处不会走样。

          没有声明（没有 Content-Length，也没有 Transfer-Encoding）：(None, True)——没有请求体；
          Content-Length 恰好一行、全是 ASCII 数字：(n, True)；
          带了 Transfer-Encoding、Content-Length 重复或不匹配 _LENGTH_RE：(None, False)——有请求体，长度不明。
        Transfer-Encoding 最先看：带了它，请求体的长度就不由 Content-Length 说了算，有没有 Content-Length 都按不明算。"""
        if 'Transfer-Encoding' in self.headers:
            return None, False
        lengths = self.headers.get_all('Content-Length') or []
        if not lengths:
            return None, True
        if len(lengths) != 1 or not _LENGTH_RE.match(lengths[0]):
            return None, False
        # 位数多得离谱的不交给 int()（Python 对超长的数字串会抛 ValueError）：超过 10 位必然远超上限，按读满即丢处理
        digits = lengths[0]
        return (int(digits) if len(digits) <= 10 else DRAIN_MAX + 1), True

    def _read_body(self, limit=MAX_BODY) -> tuple[bytes | None, int | None, str | None]:
        """读请求体，返回 (正文, 声明的长度, 问题)。只在验过令牌之后、发任何回应之前调用。

        没有问题（第三项是 None）时把声明的字节读完，最多读到 DRAIN_MAX——不读完就关连接，客户端有一定概率收不到
        回应。三种返回（头的判法见 _declared）：
          Content-Length 缺失：(b'', None, None)，不读——要不要请求体由各路由自己定，改名路由据此回 400；
          恰好一行且匹配 _LENGTH_RE：(正文, n, None)；n 大于 MAX_BODY 时读完丢掉，(None, n, 'too_large')；
          带了 Transfer-Encoding、Content-Length 重复或不匹配 _LENGTH_RE：(None, None, 'length')，不读。
        读了多少记在 _body_read 里，_drain_left 据此算还剩多少没读。"""
        n, ok = self._declared()
        if not ok:
            return None, None, 'length'
        if n is None:
            return b'', None, None
        body = self.rfile.read(n if n <= limit else min(n, DRAIN_MAX))
        self._body_read = len(body)
        if n > limit:
            return None, n, 'too_large'
        return body, n, None

    def _drain_left(self):
        """回应已经发出：把声明了却还没读完的请求体限时读掉，只丢不解析（为什么读见类 docstring）。

        边界：没声明请求体、或 _read_body 已经读完的，不碰套接字就返回；总时长不超过 DRAIN_SECONDS，字节数不超过
        DRAIN_MAX；读的时候出了 OSError 就算完（超时、对端断了、套接字已经关了）；套接字的超时在结束前恢复原样。
        结束时还有没读的请求体——长度不明；或到时限、出错、读满 DRAIN_MAX 时声明的字节没读完——就把 close_connection
        置真。本服务按 HTTP/1.0 一问一答即关，这句现在没有作用；它是防御性不变量：将来若升级 HTTP/1.1 真有长连接，
        带残余请求体的连接也不许被复用（见类 docstring）。"""
        n, ok = self._declared()
        if ok:
            if n is None:
                return                              # 没声明请求体
            left = n - self._body_read
            if left <= 0:
                return                              # 长度是 0，或 _read_body 已经读完
            endless = left > DRAIN_MAX              # 声明的比一次排空读得下的多：读满也到不了头
            left = min(left, DRAIN_MAX)
        else:
            left = DRAIN_MAX                        # 长度不明：读到对端关、超时或读满为止
            endless = True
        conn = self.connection
        timeout = conn.gettimeout()
        deadline = time.monotonic() + DRAIN_SECONDS
        try:
            try:
                while left > 0:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break                       # 总时长到了：对端还在发也不等
                    conn.settimeout(remaining)
                    # read1：缓冲里有就只取缓冲里的，没有也只向套接字读一次。每次至多一次读，循环才守得住总时长
                    chunk = self.rfile.read1(left)
                    if not chunk:
                        break                       # 对端关了：没有别的了
                    left -= len(chunk)
            finally:
                conn.settimeout(timeout)
        except OSError:
            pass                                    # 超时、对端断了、套接字已经关了：读多少算多少
        if endless or left > 0:
            self.close_connection = True            # 还有没读的请求体：防御性不变量（见 docstring），现在没有作用

    def _json(self, status: int, obj: dict) -> None:
        """发一个 JSON 响应（POST 接口的回应都是 JSON）：application/json; charset=utf-8，照旧带 Cache-Control: no-store。"""
        self._reply(status, json.dumps(obj, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def _read_json_body(self, limit=MAX_BODY) -> tuple[dict | None, int | None]:
        """读并解析一个 JSON 请求体（改名与六条写接口共用，这段原先内联在 _rename 里）。
        返回 (解析好的对象, None)；出了问题把固定的一句回出去、返回 (None, 状态码)——调用方见第二项
        不是 None 就直接 return，回应已经发过。各道防线（头的判法见 _read_body 与 _declared）：
        长度不明或没声明 Content-Length：400 '请求体不合法'；声明的超过 MAX_BODY：413 '请求体太大'；
        Content-Type 不是 application/json：415 '只接受 JSON'；解不出（不是 UTF-8、不是 JSON、嵌套得太深）
        或解出来不是 JSON 对象：400 '请求体不是 JSON 对象'。"""
        body, length, problem = self._read_body(limit)
        if problem == 'length' or length is None:
            self._json(400, {'error': '请求体不合法'})
            return None, 400
        if problem == 'too_large':
            self._json(413, {'error': '请求体太大'})
            return None, 413
        ctype = (self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
        if ctype != 'application/json':
            self._json(415, {'error': '只接受 JSON'})
            return None, 415
        try:
            req = json.loads(body.decode('utf-8'))
        except (ValueError, RecursionError):  # 不是 UTF-8（UnicodeDecodeError）、不是 JSON，或嵌套得太深
            req = None
        if not isinstance(req, dict):
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return None, 400
        return req, None

    def _rename(self) -> None:
        """POST /api/department/name：给部门改名。请求体是一个 JSON 对象 {"harness": …, "machine": …, "name": …}，
        经 ops.save_department_name 写进 departments.json。出错的正文都是固定的一句（JSON），不带请求里的任何内容；
        保存出错的原因经 report_state_error 在终端留一行。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        # known（现有部门）也在 try 里算：_agent_records 抛的不止 OSError（agent 记录嵌套太深时 json.loads
        # 抛 RecursionError），同样走下面的兜底回 500，不让连接就这么断掉。部门＝agent 记录推导的 ∪
        # 值守登记的部门——登记了、还没有 agent 的部门也改得名。登记的 machine 本机是 'local'
        #（换成本机名）、对面是登记文件名拆出的机器名（Task 1 评审：不再一律映射到本机，
        # 否则对面部门的改名会 404）
        try:
            known = {ops.department_of(rec) for _f, rec in _agent_records(self.server.store, [])}  # 现有部门，现算
            known.update((rec['harness'],
                          ops.this_machine() if rec['machine'] in (dept.LOCAL, '') else rec['machine'])
                         for rec in self.server.store.list_doorkeepers())
            saved = ops.save_department_name(self.server.store, req.get('harness'), req.get('machine'),
                                             req.get('name'), known)
        except ops.NotFound:
            self._json(404, {'error': '没有这个部门'})
            return
        except ops.Invalid:
            self._json(400, {'error': '名字不合法'})
            return
        except Exception as e:  # noqa: BLE001  接任何异常，同 _router_start（比如嵌套太深的文件让 json.loads 抛 RecursionError）
            self.server.report_state_error(e)
            self._json(500, {'error': '保存失败，稍后重试'})
            return
        self.server.last_state_error = None   # 改名成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True, 'name': saved['name'], 'renamed': saved['renamed']})

    def _body_refused(self) -> bool:
        """router 的两个接口都不接收请求体：带了就回 400 并返回 True。没带 Content-Length、或长度是 0 才放行。
        声明了的请求体先由 _read_body 读完再回（为什么读见类 docstring）。"""
        body, _length, problem = self._read_body()
        if problem is not None or body:
            self._json(400, {'error': '不接收请求体'})
            return True
        return False

    def _router_start(self) -> None:
        """POST /api/router/start：把 router 拉起来并等它写出心跳（ops.start_router）。回应是固定的一句（JSON）：
        带了请求体 400；已有一个启动在进行（start_lock 被占着）409，不再拉起；'started'、'already_running' 200；
        拉起出错 500 'spawn_failed'；没等到心跳 500 'no_heartbeat'。后两种的原因经 report_state_error 在终端留一行。
        start_lock 在 try/finally 里释放：ops.start_router 抛错也不会留着不放；回应在释放之后才发，
        拿到回应（哪怕 500）就可以立刻重试。"""
        if self._body_refused():
            return
        if not self.server.start_lock.acquire(blocking=False):
            self._json(409, {'error': 'starting'})
            return
        # 兜底接任何异常，不只 OSError：心跳文件坏了（不是 JSON、不是对象、ts 不是数字）时 router_alive() 抛的是
        # ValueError、AttributeError、TypeError 之类，枚举总有漏的。三条 POST 与 /api/state 一致——ops 抛的任何异常
        # 都回 500 固定正文，原因只打到终端（_rename、_router_stop 同此）
        try:
            outcome = ops.start_router(self.server.store)
        except Exception as e:  # noqa: BLE001
            self.server.report_state_error(e)
            reply = (500, {'error': 'spawn_failed'}, False)
        else:
            if outcome == 'no_heartbeat':
                self.server.report_state_error(
                    RuntimeError('router 拉起后 %s 秒内没有写出心跳，原因看 log/router-stderr.log' % ops.START_WAIT))
                reply = (500, {'error': 'no_heartbeat'}, False)
            else:
                reply = (200, {'outcome': outcome}, True)
        finally:
            self.server.start_lock.release()
        # 应答在锁内算好、锁放开之后才发——次序由 test_replies_go_out_after_start_lock_is_released 钉着
        status, body, ok = reply
        if ok:
            self.server.last_state_error = None   # 启动成功：同一个错下次再出现要重新打
        self._json(status, body)

    def _router_stop(self) -> None:
        """POST /api/router/stop：请 router 退出并等它的心跳变旧（ops.stop_router）。回应是固定的一句（JSON）：
        带了请求体 400；'stopped'、'not_running' 200；没停下来 500 'still_running'；写不了停止标记 500 'stop_failed'，
        原因经 report_state_error 在终端留一行。"""
        if self._body_refused():
            return
        try:
            outcome = ops.stop_router(self.server.store)
        except Exception as e:  # noqa: BLE001  接任何异常，同 _router_start（心跳文件坏了时 router_alive() 抛的不是 OSError）
            self.server.report_state_error(e)
            self._json(500, {'error': 'stop_failed'})
            return
        if outcome == 'still_running':
            self._json(500, {'error': 'still_running'})
            return
        self.server.last_state_error = None   # 停止成功：同一个错下次再出现要重新打
        self._json(200, {'outcome': outcome})

    # ---- 六条写接口（第三期：页面的写操作，请求体都经 _read_json_body 读与解析）----

    def _agent_create(self) -> None:
        """POST /api/agent/create：把"添加成员"的表单值交给 ops.request_agent 校验后写一条创建请求进
        requests/pending/，200 回 {'ok': True, 'id': 请求编号}。请求体 {harness, name, desc, caps_mode, caps}，
        五个字段都得在（缺了 400，与体不是对象同一句，不进 ops）；第四期加可选字段 project（在项目
        清单里才收得下；缺席或空串当没填，见 _body_project）；跨机器那期加可选字段 machine（部门 ID
        按它拼——dept_id 归一，缺席按本机）。字段本身的校验是 ops 的事——
        Invalid 400 '参数不合法'，其余异常 500 固定句、原因进终端（同 _rename 的兜底）。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if not all(key in req for key in ('harness', 'name', 'desc', 'caps_mode', 'caps')):
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        # F1：harness／machine 非字符串回固定的「参数不合法」——machine=5 会被 dept_id
        # 归一成本机，对着本机部门写下一条创建请求
        if (not isinstance(req['harness'], str)
                or not (req.get('machine') is None or isinstance(req.get('machine'), str))):
            self._json(400, {'error': '参数不合法'})
            return
        try:
            rec = ops.request_agent(self.server.store, dept.dept_id(req.get('machine'), req['harness']),
                                    req['name'], req['desc'], req['caps_mode'], req['caps'],
                                    _body_project(req))
        except ops.Invalid:
            self._json(400, {'error': '参数不合法'})
            return
        except Exception as e:  # noqa: BLE001  接任何异常，同 _rename（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True, 'id': rec['id']})

    # ---- 五条 harness 流程路由（跨机器那期：错误约定见模块头——Invalid 400 带具体原因）----

    def _harness_create(self) -> None:
        """POST /api/harness/create：把"新建 harness"的表单值校验后写一条建 harness 请求
        （kind=harness，带登记令牌）进 requests/pending/，并起流程线程（flows.start_create——
        调用时才取模块属性，测试 patch link.flows.start_create 才拦得住），200 回 {'ok': True,
        'id': 请求编号}。请求体 {machine: 'local'|'new'|<机器名>, harness, host?, port?, key?,
        machine_id?, machine_kind?}：machine_id 是"连过的机器"里选中的那台（有它就以它当机器，
        host／port 从机器记录里带）；machine_kind='source' 表示对面是 ssh 项目源（交给 ops
        按 source 校验并记进请求）；key 缺或 null＝不传（ssh 默认那把），'new'＝专用密钥
        ~/.ssh/link_ed25519，别的名字必须是本机 ~/.ssh 里现成的公钥（否则 400 '没有这把密钥'）。
        校验（只支持 zcode、
        目标机器上已有、新电脑在途等）是 ops 的事。错误约定（五条 harness 路由共用）：缺必备键
        400 '请求体不是 JSON 对象'（同旧写接口）；ops.Invalid 400 {'error': str(exc)}；ops.NotFound
        404；其余异常 500 固定句、原因进终端（同 _rename 的兜底）。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if not all(key in req for key in ('harness', 'machine')):
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        from link import flows   # 函数内 import：flows 的函数里 import ops，顶层互 import 会成环
        try:
            # 密钥：'new' 拼专用密钥的路径，别的名字必须是现成公钥的名字——路径在这里拼好
            # （正斜杠形式），记进请求，重试不再重挑
            key = req.get('key')
            if key is not None:
                if key == 'new':
                    key = (remote.ssh_dir() / 'link_ed25519').as_posix()
                elif isinstance(key, str) and key and key in remote.pubkey_choices():
                    key = (remote.ssh_dir() / key).as_posix()
                else:
                    self._json(400, {'error': '没有这把密钥'})
                    return
            machine = req['machine_id'] if isinstance(req.get('machine_id'), str) \
                and req['machine_id'] else req['machine']
            rec = ops.request_harness(self.server.store, machine, req['harness'],
                                      req.get('host'), req.get('port'), key,
                                      machine_kind=req.get('machine_kind'))
            flows.start_create(self.server.store, rec['id'])
        except ops.Invalid as e:
            self._json(400, {'error': str(e)})
            return
        except ops.NotFound as e:
            self._json(404, {'error': str(e)})
            return
        except Exception as e:  # noqa: BLE001  接任何异常，同 _rename（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True, 'id': rec['id']})

    def _harness_delete(self) -> None:
        """POST /api/harness/delete：确认删除一个 harness（界面对话框）——ops.harness_delete
        当场删掉部门里每个 agent 的身份、写一条 kind=harness-delete 的请求，flows.start_delete_watch
        起监视线程盯收尾，200 回 {'ok': True, 'id': 请求编号}。请求体 {machine, harness}。
        同部门已有一条在途的删除（R35）Invalid 400 '这个 harness 的删除已经在进行中'；部门没有
        值守登记 NotFound 404；其余同 _harness_create 的错误约定。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if not all(key in req for key in ('machine', 'harness')):
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        from link import flows   # 函数内 import：同 _harness_create
        try:
            rec = ops.harness_delete(self.server.store, req['machine'], req['harness'])
            flows.start_delete_watch(self.server.store, rec['id'])
        except ops.Invalid as e:
            self._json(400, {'error': str(e)})
            return
        except ops.NotFound as e:
            self._json(404, {'error': str(e)})
            return
        except Exception as e:  # noqa: BLE001  接任何异常，同 _rename（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True, 'id': rec['id']})

    def _harness_delete_force(self) -> None:
        """POST /api/harness/delete/force：守护会话不在了时的兜底（界面的「直接删记录」）——
        ops.harness_delete_force 清掉该部门的值守登记、取消请求。请求体 {id}。先 store.request_any
        找请求：没有（编号不是字符串的也算没有，不拿去拼路径）404 '没有这个请求'；force 回 False
        到这里只剩一种原因（R34：请求不在或不是删 harness 请求——上面已排除；登记文件被占着
        没删成）→ 409 '守护会话的登记没删掉（文件被占用），稍后再试'，请求留在原地留给下一次；
        True 回 {'ok': True}。其余异常 500 固定句、原因进终端。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if 'id' not in req:
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        try:
            found = isinstance(req['id'], str) and self.server.store.request_any(req['id']) is not None
            done = ops.harness_delete_force(self.server.store, req['id']) if found else False
        except Exception as e:  # noqa: BLE001  接任何异常，同 _rename（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        if not found:
            self._json(404, {'error': '没有这个请求'})
            return
        if not done:
            self._json(409, {'error': '守护会话的登记没删掉（文件被占用），稍后再试'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True})

    def _harness_cancel(self) -> None:
        """POST /api/harness/cancel：取消一条在途的建 harness 请求（界面对话框的「取消」）——
        ops.harness_cancel 删请求，机器记录在且不是本机的顺手卸对面的钩子、放回 idle，200 回
        {'ok': True}；不是在途的 harness 请求（编号不是字符串的也算没有）404 '没有这个请求'。
        其余异常 500 固定句、原因进终端。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if 'id' not in req:
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        try:
            done = isinstance(req['id'], str) and ops.harness_cancel(self.server.store, req['id'])
        except Exception as e:  # noqa: BLE001  接任何异常，同六条写接口（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        if not done:
            self._json(404, {'error': '没有这个请求'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True})

    def _harness_retry(self) -> None:
        """POST /api/harness/retry：重试一条在途的建 harness 请求（界面对话框的「重试」）——
        ops.harness_retry 清掉 failed 与原因、重新起流程线程（机器已就绪的从等同步接上），200 回
        {'ok': True}；不是在途的 harness 请求 404 '没有这个请求'。其余异常 500 固定句、原因进终端。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if 'id' not in req:
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        try:
            done = isinstance(req['id'], str) and ops.harness_retry(self.server.store, req['id'])
        except Exception as e:  # noqa: BLE001  接任何异常，同六条写接口（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        if not done:
            self._json(404, {'error': '没有这个请求'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True})

    def _group_create(self) -> None:
        """POST /api/group/create：把成员名单交给 ops.create_group 建群（去重排序、两两双向落边＋一条
        topo 事件），200 回 {'ok': True, 'members': 去重排序后的名单, 'pairs': 互接的对数}。请求体 {members}。
        名单不是字符串数组、去重后不足两人：Invalid 400 '参数不合法'；有成员没注册：NotFound 404
        '没有这个 agent'；其余异常 500 固定句、原因进终端。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if 'members' not in req:
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        try:
            result = ops.create_group(self.server.store, req['members'])
        except ops.Invalid:
            self._json(400, {'error': '参数不合法'})
            return
        except ops.NotFound:
            self._json(404, {'error': '没有这个 agent'})
            return
        except Exception as e:  # noqa: BLE001  接任何异常，同 _rename（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True, 'members': result['members'], 'pairs': result['pairs']})

    def _wire(self, action) -> None:
        """连线与拆线共用的一段（action 是 ops.wire 或 ops.unwire）：把 {a, b} 交给它，
        200 回 {'ok': True, 'from': a, 'to': b}（就展开它回的那份）。请求体 {a, b}，缺任何一个都
        当不是 JSON 对象那句回 400。两个名字不是非空字符串、或同一个名字：Invalid 400 '参数不合法'；
        有名字没注册：NotFound 404 '没有这个 agent'；其余异常 500 固定句、原因进终端。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if 'a' not in req or 'b' not in req:
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        try:
            result = action(self.server.store, req['a'], req['b'])
        except ops.Invalid:
            self._json(400, {'error': '参数不合法'})
            return
        except ops.NotFound:
            self._json(404, {'error': '没有这个 agent'})
            return
        except Exception as e:  # noqa: BLE001  接任何异常，同 _group_create（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True, 'from': result['from'], 'to': result['to']})

    def _wire_create(self) -> None:
        """POST /api/wire/create：给两个 agent 接一条双向线（界面上点两个框的「连线」）——
        ops.wire 两个方向都落边、再落一条 topo 事件，200 回 {'ok': True, 'from': a, 'to': b}。
        回应与错误见 _wire。"""
        self._wire(ops.wire)

    def _wire_delete(self) -> None:
        """POST /api/wire/delete：拆掉两个 agent 之间的线（界面上点两个框的「拆线」）——
        ops.unwire 两个方向的边都删、再落一条 topo 事件；边本来就不在也静默成功（200，幂等）。
        回应与错误见 _wire。"""
        self._wire(ops.unwire)

    def _agent_delete(self) -> None:
        """POST /api/agent/delete：把 agent 名字交给 ops.delete_agent 按删除面整面直删（注销通知、
        归档请求都由它写），200 回 {'ok': True, 'name', 'session_id', 'leftovers': 删不掉的残留}。
        请求体 {name}。没注册（含名字不合法——合法的名字才注册得进来）NotFound 404 '没有这个 agent'；
        其余异常 500 固定句、原因进终端。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if 'name' not in req:
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        try:
            result = ops.delete_agent(self.server.store, req['name'])
        except ops.NotFound:
            self._json(404, {'error': '没有这个 agent'})
            return
        except Exception as e:  # noqa: BLE001  接任何异常，同 _rename（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True, 'name': result['name'], 'session_id': result['session_id'],
                         'leftovers': result['leftovers']})

    def _request_cancel(self) -> None:
        """POST /api/request/cancel：取消一条进行中的请求（ops.cancel_request：删请求，并把这次创建
        已经建出来的 ZCode 会话写成一条归档请求交给值守），200 回 {'ok': True, 'archived': 会话 ID 或
        None}。请求体 {id}；编号不是字符串的按没有这条请求回 404（不拿去拼路径），pending/claimed 里都
        没有也回 404 '没有这个请求'。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if 'id' not in req:
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        try:
            res = ops.cancel_request(self.server.store, req['id']) if isinstance(req['id'], str) else None
        except Exception as e:  # noqa: BLE001  接任何异常，同六条写接口的其余五条（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        if res is None:
            self._json(404, {'error': '没有这个请求'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True, 'archived': res['archived_session']})

    def _request_resend(self) -> None:
        """POST /api/request/resend：把已交值守的请求挑回 pending（store.resend_request，值守迟迟不执行时
        用户重发），200 回 {'ok': True}。请求体 {id}；不在 claimed（还没被认领、已被消费或取消）回 404
        '没有这个请求'，编号不是字符串的同样 404（不拿去拼路径）。没有 ops 包装，处理函数直接调 store。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if 'id' not in req:
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        try:
            done = isinstance(req['id'], str) and self.server.store.resend_request(req['id'])
        except Exception as e:  # noqa: BLE001  接任何异常，同六条写接口的其余五条（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        if not done:
            self._json(404, {'error': '没有这个请求'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True})

    def _doorkeeper_probe(self) -> None:
        """POST /api/doorkeeper/probe：让本机某个部门的值守下一轮巡检就放一条试探（页面上的「刷新」）。
        请求体 {harness, machine}（与改名同一个部门键）。200 回 {'ok': True}；这个部门没有值守登记
        404 '没有这个值守'；登记在但没有熔断 409 '值守没有在熔断，不需要刷新'；对面机器上的部门
        409 '对面机器上的值守请在那台机器上刷新'（那边的登记是对面的正本，这边写不进去）。
        harness 是外部请求里的字符串，马上要经 dept_id 进 store.doorkeeper_of／update_harness_doorkeeper
        拼 doorkeepers/<dept>.json 的路径——按仓库纪律（同 store.cancel_request：不合法的名字不拿去拼路径），
        先过 valid_key，不过就与「字段不是字符串」同一句 404。
        没有 ops 包装，处理函数直接调 breaker.request_probe。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        if 'harness' not in req or 'machine' not in req:
            self._json(400, {'error': '请求体不是 JSON 对象'})
            return
        harness, machine = req['harness'], req['machine']
        if not (isinstance(harness, str) and isinstance(machine, str)):
            self._json(404, {'error': '没有这个值守'})
            return
        if not valid_key(harness):
            self._json(404, {'error': '没有这个值守'})
            return
        if machine != ops.this_machine():
            self._json(409, {'error': '对面机器上的值守请在那台机器上刷新'})
            return
        try:
            outcome = breaker.request_probe(self.server.store, dept.dept_id(dept.LOCAL, harness))
        except Exception as e:  # noqa: BLE001  接任何异常，同其余写接口
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        if outcome == breaker.NO_DOORKEEPER:
            self._json(404, {'error': '没有这个值守'})
        elif outcome == breaker.NO_BREAKER:
            self._json(409, {'error': '值守没有在熔断，不需要刷新'})
        else:
            self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
            self._json(200, {'ok': True})

    def _reply(self, status, body, content_type='text/plain; charset=utf-8', csp=False):
        """发一个响应：状态行、Content-Type、Content-Length、Cache-Control: no-store，页面另带 CSP 头。
        HEAD 的响应不带正文（HTTP 的规定），Content-Length 记 0。"""
        if self.command == 'HEAD':
            body = b''
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        if csp:
            # xterm 按终端实时尺寸生成行高、字体和颜色样式，脚本仍只接受本机资源。
            policy = CSP.replace("style-src 'self'", "style-src 'self' 'unsafe-inline'") if csp == 'workspace' else CSP
            if csp == 'workspace':
                policy = policy.replace("img-src 'self'", "img-src 'self' data:")
            self.send_header('Content-Security-Policy', policy + "; frame-ancestors 'none'")
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass  # 不往终端打访问日志：页面每 2 秒轮询一次，一条一条会刷屏


def _exc_brief(exc) -> str:
    """一个异常的简述：类型与消息。消息里的换行与连续空白压成一个空格，保证只占一行。"""
    return '%s: %s' % (type(exc).__name__, ' '.join(str(exc).split()))


def _error_line(exc) -> str:
    """一个异常在终端上的一行说明：固定的前缀，加上 _exc_brief。"""
    return '界面服务处理请求出错：%s' % _exc_brief(exc)


class UiServer(ThreadingHTTPServer):
    """界面的 http 服务：只监听 127.0.0.1；令牌只存在本进程的内存里（self.token），不写任何文件。
    令牌不能为空：空令牌时 'Bearer '（尾随空格）就能通过校验，所以构造时直接拒绝。
    start_lock：同一时刻只许一个请求在拉起 router——POST /api/router/start 非阻塞地取它，取不到回 409。"""

    # Windows 上 SO_REUSEADDR 会让两个进程绑同一个端口、请求被抢：关掉它，端口被占就报错
    allow_reuse_address = False
    # 工作台首屏并发加载脚本、样式和状态快照，避免突发连接挤满默认等待队列。
    request_queue_size = 32

    def __init__(self, data_root, token, port=0):
        if not token:
            raise ValueError('token 不能为空')
        self.token = token
        self.store = Store(data_root)
        # 上一次处理请求出错时打到终端的那一行（None：那之后成功过一次）；report_state_error 拿它去重
        self.last_state_error = None
        self.start_lock = threading.Lock()
        workspace.init(self)
        # 绑定失败抛 OSError，原样交给调用方（run 据此报"端口被占用"）
        super().__init__((HOST, port), _Handler)

    @property
    def workspace_url(self):
        return self.url.replace('/#', '/workspace#')

    def service_actions(self):
        super().service_actions()
        try:
            workspace.reap(self)
        except (OSError, ValueError, RuntimeError) as exc:
            self.report_state_error(exc)

    def server_close(self):
        try:
            workspace.close(self)
        finally:
            super().server_close()

    @property
    def url(self):
        """带令牌的地址：令牌在 # 后面，浏览器不会把它放进请求。"""
        return 'http://127.0.0.1:%d/#token=%s' % (self.server_address[1], self.token)

    def report_state_error(self, exc):
        """处理请求出错（/api/state 读快照、POST /api/department/name 保存改名、POST /api/router/start 与
        /api/router/stop 启停 router、六个写接口调 ops/store 出错）：往 stderr 留一行原因，响应正文里不带，
        页面只看到固定的一句。
        连续相同的只打一次——页面每 2 秒轮询一次，同一个故障（比如数据目录指错了）不该每轮刷一行；
        请求成功一次后 _Handler 把 last_state_error 清空，这个错再出现时重新打。"""
        line = _error_line(exc)
        if line != self.last_state_error:
            print(line, file=sys.stderr)
            self.last_state_error = line

    def handle_error(self, request, client_address):
        """请求处理线程里逃出来的异常在这里收尾（socketserver 是在 except 里调它的）。
        客户端中途断开（操作者关标签页、刷新时浏览器取消请求）不算错，静默；
        其余只往 stderr 打一行（异常类型与消息）——真有 bug 仍要看得见，但不打整段 traceback。"""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        print(_error_line(exc), file=sys.stderr)


def make_server(data_root, token=None, port=0):
    """起服务但不开始服务循环（serve_forever 由调用方或测试另起线程跑）。token 省略时现生成一个。"""
    return UiServer(data_root, token or secrets.token_urlsafe(32), port)


def port_problem(port):
    """端口不合法时返回一句原因（run 与 link tray 共用这一套规则），合法返回 None。
    不合法：不是 int（bool 也算）、不在 0 到 65535 之间、或是 80——越界的端口会从 bind() 抛 OverflowError；
    80 端口上浏览器发的 Host 头不带端口号，界面服务的 Host 校验会拒绝所有请求。所以都要在起服务之前拦。"""
    if type(port) is not int or not 0 <= port <= 65535:
        return '错误：--port 必须是 0 到 65535 之间的整数（0 表示自动挑一个空闲端口），收到的是 %r' % (port,)
    if port == 80:
        return ('错误：--port 不能用 80：浏览器对 80 端口发的 Host 头不带端口号，界面服务的 Host 校验会拒绝所有请求，'
                '请换一个端口')
    return None


def run(data_root, port=0):
    """`link ui` 的入口：起服务，打印一行地址并打开浏览器，服务到 Ctrl+C；返回退出码。

    端口不合法（不是 int、不在 0 到 65535 之间、或是 80，见 port_problem）：往 stderr 报一句原因，
    不起服务、不开浏览器，返回 1。
    起服务出错（多半是 --port 指定的端口已被占用，也可能是数据目录建不了）：往 stderr 报一句
    （带系统给出的原因）、不开浏览器，返回 1。浏览器没能打开只往 stderr 留一行（地址已经打印过），照常服务。"""
    problem = port_problem(port)
    if problem is not None:
        print(problem, file=sys.stderr)
        return 1
    try:
        server = make_server(data_root, port=port)
    except OSError as e:
        print('错误：界面服务起不来（端口可能已被占用，换一个端口再试）：%s' % e, file=sys.stderr)
        return 1
    native = os.environ.get('LINK_WORKSPACE') == '1'
    url = server.workspace_url if native else server.url
    print('link 界面：%s（Ctrl+C 停止）' % url)
    from link import flows   # 函数内 import：flows 的函数里 import ops，顶层互 import 会成环
    rids = [] if native else flows.resume(server.store)
    if rids:
        print('续做：%s' % '，'.join(rids))
    try:
        try:
            opened = webbrowser.open(url)
        except Exception as e:  # noqa: BLE001  打不开浏览器不算服务的错：留一行原因，照常服务
            print('没能自动打开浏览器（%s），请手动访问：%s' % (_exc_brief(e), url), file=sys.stderr)
        else:
            if not opened:
                print('没能自动打开浏览器，请手动访问：%s' % url, file=sys.stderr)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
