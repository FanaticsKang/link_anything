"""界面替操作者做的事（不碰 http）：部门的推导、部门名的读取与改名、router 的启动与停止；
第三期（创建与删除）再加四件写例程——建 agent 的请求（request_agent）、建部门的请求
（request_harness，带登记令牌）、建群（create_group）、删 agent（delete_agent）。

部门 = 某台机器上的一个 harness，键是 (harness, machine)。每个 agent 归哪个部门按它的记录推导（department_of）：
记录里没有 harness 字段算 DEFAULT_HARNESS；machine 没有或是 LOCAL_MACHINE，算这台机器的名字（this_machine）。
部门名存在 <数据根>/departments.json 里，形状是 {harness: {machine: 名字}}，只有改过名的部门才有；没改过名的
部门显示 machine（display_name）。
读名字（load_departments）只读、不持目录锁：文件不存在就是没有部门改过名；读不出或形状不对时整份当作没有、
报 'departments.json' 这一项，其余照常——不让一个坏文件拖垮整页。
本模块的写入原有三处。改名（save_department_name）：持数据根的目录锁，读—改—写 departments.json 这一个文件；文件
已存在但读不出或形状不对时拒绝写（Corrupt）、原样留着——改一个部门的名字，不能把别的部门的名字冲掉。
停止 router（stop_router）：往数据根下写停止标记 router.stop，router 每一轮的开头看到它就删掉并退出。
拉起 router（spawn_router）：把 cli.py serve 交给系统单独跑——命令 [sys.executable, <link>/cli.py, 'serve']，工作目录
是项目根，环境原样继承本进程、LINK_DATA 设成数据根的绝对路径；拉起时以追加方式打开 <数据根>/log/router-stderr.log
接它的 stderr，之后由那个进程自己写。启动与停止都要等（start_router、stop_router）：等 router 写出心跳、等心跳变旧，
各最多 START_WAIT、STOP_WAIT 秒，每 WAIT_STEP 秒看一次。
第三期的四件（ui.py 的 POST 处理器照签名调）：前两件只做校验与写请求——创建是值守代建的，表单值一个字
不进任何注入，只存请求文件；建群直接落边（两两双向）＋一条 topo 事件；删 agent 按 spec §5.3 的删除面整面
直删：agents/edges/caps/wakestate 各持各的目录锁，queue 两目录不锁（与 router 的认领互斥靠改名原子性，残留
由 deliver 拒投未注册兜住），Windows 上被占着的文件按 set_caps 的重试删、仍删不掉的收进 leftovers，删完先给
该会话留注销通知（spool）再写一条 kind=archive 的请求交给值守去归档 ZCode 会话；asks/ 不动（24 小时 TTL）。
"""
import copy
import json
import os
import platform
import secrets
import subprocess
import sys
import time
import warnings
from collections.abc import Iterable
from pathlib import Path

from link import ask
from link.router import BRIDGE_CONF_NAME, BRIDGE_DEFAULT_PORT, _bridge_conf
from link.ported import locked, read_json, read_text_retry, valid_key, write_json
# agent 记录里没有 harness 字段（或它不是非空字符串）时算 DEFAULT_HARNESS。它原定义在本模块，
# 值守记录按部门存之后 store 也要用（迁移与旧三件委托），定义搬到 store.py、这里经 import 转发
# 导出——ops.DEFAULT_HARNESS 的老引用（ui.py）不动。RESERVED_NAME（'link'）与 _edge_file
#（'a__b.json'）也是 store 的规矩，这里照用不另抄一份
from link.store import DEFAULT_HARNESS, RESERVED_NAME, STOP_FILE, _edge_file

# 注册时写死的 machine：它表示"就在这台机器上"，推导部门时要换成这台机器的名字
LOCAL_MACHINE = 'local'
# 各部门的显示名（改过名的才有）存在数据根下的这个文件里
NAMES_FILE = 'departments.json'
# 部门名（去掉首尾空白之后）最多这么多字符，按 Unicode 码点计
NAME_MAX = 40
# 表单里的说明最多这么多字（设计 §5.6：表单字段上限——说明 500）
DESC_MAX = 500
# 部门名（harness）最多这么多字：比 agent 名（valid_key 的 80）紧，是设计 §5.2 的规矩
HARNESS_MAX = 64
# 拉起 router 之后等它写出心跳、写停止标记之后等心跳变旧，各最多这么多秒；等待时每 WAIT_STEP 秒看一次 router_alive()
START_WAIT = 8.0
STOP_WAIT = 8.0
WAIT_STEP = 0.1
# 拉起的 router 的 stderr 追加到数据根下的这个文件：它起不来的原因在这里
STDERR_LOG = 'log/router-stderr.log'


class Invalid(Exception):
    """名字不合法：不是字符串、太长、含控制字符、或含写不成 UTF-8 的字符（孤立的代理项）。接口回 400。"""


class NotFound(Exception):
    """没有这个部门：harness、machine 不都是字符串，或对不上任何一个现有部门。接口回 404。"""


class Corrupt(Exception):
    """departments.json 已存在但读不出是合法的形状（不是 JSON、形状不对）。接口回 500，文件原样留着。"""


class BridgeControlFailed(Exception):
    """set_bridge 中途失败。outcome 是回给接口的固定一句：'write_failed'（配置没写出去，别的没动）、
    'stop_failed'（配置写了，停止标记写不出去，router 还在跑）、'spawn_failed'（配置写了、router 停了，
    没拉起来）；exc 是原始的 OSError。"""

    def __init__(self, outcome: str, exc: OSError):
        super().__init__('%s: %s' % (outcome, exc))
        self.outcome = outcome
        self.exc = exc


def this_machine() -> str:
    """这台机器的名字：环境变量 COMPUTERNAME；没有就用 platform.node()；再没有就用 LOCAL_MACHINE。"""
    return os.environ.get('COMPUTERNAME') or platform.node() or LOCAL_MACHINE


def department_of(rec) -> tuple[str, str]:
    """一条 agent 记录属于哪个部门，返回 (harness, machine)。

    harness：记录里的 harness 字段，缺失、为空或不是字符串按 DEFAULT_HARNESS；
    machine：记录里的 machine 字段，缺失、为空、不是字符串或等于 LOCAL_MACHINE 按 this_machine()。"""
    harness = rec.get('harness')
    if not isinstance(harness, str) or not harness:
        harness = DEFAULT_HARNESS
    machine = rec.get('machine')
    if not isinstance(machine, str) or not machine or machine == LOCAL_MACHINE:
        machine = this_machine()
    return harness, machine


def display_name(names, harness, machine) -> tuple[str, str]:
    """部门的显示名与是否改过名，返回 (name, renamed)：改过名就是 names 里的名字，否则是 machine（默认名）。"""
    name = names.get(harness, {}).get(machine)
    if name is None:
        return machine, False
    return name, True


def _parse_names(text) -> dict:
    """departments.json 的正文 → {harness: {machine: 名字}}。不合形状的抛 ValueError，与文件不存在（FileNotFoundError）分开。

    形状：是一个 JSON 对象；它的每个值（一个 harness 下的各个部门）也是对象；内层的每个值（名字）是字符串。"""
    names = json.loads(text)
    if not isinstance(names, dict):
        raise ValueError('departments.json 不是 JSON 对象')
    for machines in names.values():
        if not isinstance(machines, dict):
            raise ValueError('departments.json 里 harness 底下不是 JSON 对象')
        for name in machines.values():
            if not isinstance(name, str):
                raise ValueError('departments.json 里的名字不是字符串')
    return names


def load_departments(store, errors: list | None = None) -> dict:
    """读 <数据根>/departments.json，返回 {harness: {machine: 名字}}；只读，不持目录锁。

    文件不存在：没有部门改过名，返回 {}，不报错。读不出（被占用、没有权限）、不是 JSON、形状不对（_parse_names）：
    返回 {}，errors 不为 None 时追加 'departments.json'——整份当作没有，各部门显示默认名。"""
    try:
        return _parse_names(read_text_retry(store.root / NAMES_FILE))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        if errors is not None:
            errors.append(NAMES_FILE)
        return {}


def _read_strict(store) -> dict:
    """改名前读 <数据根>/departments.json（调用方持着目录锁），返回 {harness: {machine: 名字}}。

    与 load_departments 不同，坏文件不当成没有而是抛 Corrupt：读不出就没有"现有的名字"可改，硬写会把别的部门的
    名字冲掉。只有文件不存在（FileNotFoundError——_parse_names 不吞它）才是还没有部门改过名，返回 {}。
    其余 OSError（被占用、没有权限）原样抛出。"""
    try:
        return _parse_names(read_text_retry(store.root / NAMES_FILE))
    except FileNotFoundError:
        return {}
    except ValueError as e:
        raise Corrupt('%s 读不出或形状不对：%s' % (NAMES_FILE, e)) from None


def save_department_name(store, harness, machine, name, known: Iterable[tuple[str, str]]) -> dict:
    """给部门 (harness, machine) 改名，返回 {'name': 显示名, 'renamed': 是否改过名}。

    name 去掉首尾空白（clean）：非空就存它——中间的空格保留，等于默认名也照存，不查重；为空就是恢复默认名，
    删掉存的名字（内层空了删内层）。要写的内容与文件里的一样时不写。
    校验在取锁之前，依次是：harness、machine 不都是字符串或 (harness, machine) 不在 known 里，抛 NotFound；
    name 不是字符串，或 clean 超过 NAME_MAX 个字符、含控制字符（码点 < 0x20 或 == 0x7f）、写不成 UTF-8，抛 Invalid。
    之后持数据根的目录锁读—改—写：文件坏了抛 Corrupt、不写；其余 OSError（锁超时、磁盘）原样抛出。
    known 是现有部门的 (harness, machine)，由调用方给。"""
    if not isinstance(harness, str) or not isinstance(machine, str) or (harness, machine) not in known:
        raise NotFound('没有这个部门')
    if not isinstance(name, str):
        raise Invalid('名字不是字符串')
    clean = name.strip()
    if len(clean) > NAME_MAX or any(ord(c) < 0x20 or ord(c) == 0x7f for c in clean):
        raise Invalid('名字太长，或含控制字符')
    try:
        clean.encode('utf-8')
    except UnicodeEncodeError:
        raise Invalid('名字含写不成 UTF-8 的字符') from None
    with locked(store.root):
        names = _read_strict(store)
        before = copy.deepcopy(names)
        if clean:
            names.setdefault(harness, {})[machine] = clean
        else:
            machines = names.get(harness)
            if machines and machine in machines:
                del machines[machine]
                if not machines:
                    del names[harness]
        if names != before:
            write_json(store.root / NAMES_FILE, names)
    return {'name': clean or machine, 'renamed': bool(clean)}


# ---- router 的启动与停止 ----

def _wait_alive(store, alive, wait, step) -> bool:
    """等 store.router_alive() 变成 alive：每 step 秒看一次，最多 wait 秒，返回等没等到。
    先看再等：一进来状态就已经对了就不等；wait 是 0 时只看一次。"""
    deadline = time.monotonic() + wait
    while store.router_alive() != alive:
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)
    return True


def spawn_router(store) -> subprocess.Popen:
    """把 router 拉起来（cli.py serve），交给系统单独跑，返回 Popen；不等它写出心跳（那是 start_router 的事）。

    命令是 [sys.executable, <link>/cli.py, 'serve']——cli.py 与本模块在同一个目录里；工作目录是项目根。环境原样继承
    本进程（不去任何变量），只把 LINK_DATA 设成数据根的绝对路径：子进程的工作目录不是这里，相对路径会指到别处。
    stdin、stdout 接 DEVNULL；stderr 以追加方式接 <数据根>/log/router-stderr.log（router 起不来的原因在这里），
    打不开就也接 DEVNULL。Windows 上是不带控制台的分离进程、自成进程组（终端里的 Ctrl+C 传不到它，拉起它的进程退出
    也不带着它）；别的平台另起一个会话。日志文件这一端的句柄在 Popen 返回之后关掉，子进程持有它自己那一份。
    Popen 抛的 OSError（解释器不在了、系统不让起进程）原样抛出。"""
    link_dir = Path(__file__).resolve().parent
    options = {'cwd': str(link_dir.parent), 'env': dict(os.environ, LINK_DATA=str(store.root.resolve())),
               'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL}
    if os.name == 'nt':
        options['creationflags'] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options['start_new_session'] = True
    try:
        log = open(store.root / STDERR_LOG, 'ab')
    except OSError:
        log = None                             # 日志打不开：router 的 stderr 不要了，照常拉起
    try:
        return subprocess.Popen([sys.executable, str(link_dir / 'cli.py'), 'serve'],
                                stderr=log or subprocess.DEVNULL, **options)
    finally:
        if log is not None:
            log.close()


def start_router(store, wait=START_WAIT, step=WAIT_STEP) -> str:
    """把 router 拉起来并等它写出心跳，返回结果：
      'already_running'：一进来 router 就在线，不拉起；
      'started'：拉起之后 wait 秒内等到了心跳；
      'no_heartbeat'：拉起了，但 wait 秒内没等到——多半是它一起来就退出了，原因看 <数据根>/log/router-stderr.log。
    拉起本身出错（spawn_router 抛的 OSError）原样抛出。Popen 不留：router 比本进程活得久，本进程不会去 wait 它。"""
    if store.router_alive():
        return 'already_running'
    with warnings.catch_warnings():
        # spawn_router 交回来的 Popen 一出手就放手，放手时 subprocess 会告警"子进程还在跑"（ResourceWarning）：
        # 那是有意的，不计
        warnings.simplefilter('ignore', ResourceWarning)
        spawn_router(store)
    return 'started' if _wait_alive(store, True, wait, step) else 'no_heartbeat'


def stop_router(store, wait=STOP_WAIT, step=WAIT_STEP) -> str:
    """请 router 退出并等它的心跳变旧，返回结果：
      'not_running'：一进来 router 就不在线，不写标记；
      'stopped'：写了停止标记，wait 秒内心跳变旧了（router 至多 0.3 秒看到标记、删掉并退出，心跳在最后一次写入的
      5 秒后变旧）；
      'still_running'：标记写了，但 wait 秒内心跳一直是新的——标记留着，留给 router 的下一轮。
    写标记出错（write_json 抛的 OSError）原样抛出。"""
    if not store.router_alive():
        return 'not_running'
    write_json(store.root / STOP_FILE, {})
    return 'stopped' if _wait_alive(store, False, wait, step) else 'still_running'


# ---- 桥的开关（ui5：界面 POST /api/bridge/toggle 的处理函数照这个签名调）----

def set_bridge(store, on: bool) -> dict:
    """改 workbuddy 桥的开关，router 在线就停了再拉起，让新配置生效。返回 {'outcome': …}：
      'saved'：配置写了，router 本来就不在线（或判完在线之后恰好退了——多半是别的窗口刚停了它，
               不替操作者重新拉起）——下次启动时生效；
      'still_running'：配置写了，router 没停下来（停止标记留着，给它下一轮）；
      'no_heartbeat'：停了，没重新起来（原因看 STDERR_LOG）；
      'restarted'：停了又起来了（期间别的窗口把它拉起来了也算——配置先写，谁起的都读到新开关）。
    配置的写法与 link bridge on|off 一致：开的时候没有 port 就补默认端口，已有的 port 与别的键不动。
    中途失败抛 BridgeControlFailed（outcome 说出在哪一步），不吞。"""
    conf = _bridge_conf(store)
    conf['workbuddy'] = bool(on)
    if on:
        conf.setdefault('port', BRIDGE_DEFAULT_PORT)
    try:
        write_json(store.root / BRIDGE_CONF_NAME, conf)
    except OSError as exc:
        raise BridgeControlFailed('write_failed', exc) from exc
    if not store.router_alive():
        return {'outcome': 'saved'}
    try:
        stopped = stop_router(store)
    except OSError as exc:
        raise BridgeControlFailed('stop_failed', exc) from exc
    if stopped == 'still_running':
        return {'outcome': 'still_running'}
    if stopped == 'not_running':
        return {'outcome': 'saved'}
    try:
        started = start_router(store)
    except OSError as exc:
        raise BridgeControlFailed('spawn_failed', exc) from exc
    return {'outcome': 'no_heartbeat' if started == 'no_heartbeat' else 'restarted'}


# ---- 界面的写请求、建群与删除（ui3：ui.py 的 POST 处理器照这些签名调）----

def request_agent(store, harness, name, desc, caps_mode, caps, project=None) -> dict:
    """把"添加成员"的表单值校验后整成一条创建 agent 的请求写进 pending，返回写下的完整记录
    （编号、时间是 store.write_request 补的，只在返回值里）。

    校验任何一条不过就抛 Invalid（中文消息）、一条都不写，依次是：
    ① 部门：harness 是字符串且已登记值守（doorkeeper_of 非空）——没值守的部门建不了成员，
      先建部门（值守代建是创建的唯一通道）；② 名字：过 valid_key、不叫 link、不含 '__'
      （边文件名的分隔符）、没被注册占（store.agent 为空）、pending/claimed 里也没有同名
      的 agent 请求在途；③ 说明是字符串且不超过 DESC_MAX 字；④ 能力档是 manual 或 auto；
    ⑤ manual 时 caps 是不超过 ask.MAX_CAPS 条的 [{name, desc}]、每条过 ask._cap_problem
      （校验过的原值入请求——裁决时的归一在 ask 那边，一层一层各管各的）；auto 时 caps 整个
      忽略：不校验、也不落进请求（能力由新会话自己总结声明）；
    ⑥ project（第四期，可省）：为 None 或空串不落字段；非空字符串必须与项目注册表
      （store.projects，Task 2 的宽容读）里的某个标题精确相等——不是字符串（手工构造的
      请求体里可能塞进数字）、或清单里没有，都抛 Invalid；过了随请求落 rec['project']。"""
    if not isinstance(harness, str) or not store.doorkeeper_of(harness):
        raise Invalid('该部门没有值守，先建立部门')
    if not valid_key(name):
        raise Invalid('名字不合法：只含字母、数字、下划线、连字符，且不超过 80 字')
    if name == RESERVED_NAME:
        raise Invalid('名字不能叫 link')
    if '__' in name:
        raise Invalid('名字里不能含 "__"：它是边文件名里的分隔符')
    if store.agent(name) is not None:
        raise Invalid('名字已被占用：%s' % name)
    for rec in store.pending_requests() + store.claimed_requests():
        if rec.get('kind') == 'agent' and rec.get('name') == name:
            raise Invalid('名字已有创建请求在途：%s' % name)
    if not isinstance(desc, str):
        raise Invalid('说明不是字符串')
    if len(desc) > DESC_MAX:
        raise Invalid('说明不能超过 %d 字' % DESC_MAX)
    if caps_mode not in ('manual', 'auto'):
        raise Invalid('能力档只能是 manual（手填）或 auto（自动）')
    if project is not None and project != '':
        # ⑥ 空串当没填；非空时必须是字符串、且在项目注册表的标题里——手工构造的请求体
        # 可能塞进数字等非字符串，同样按不在清单里整条拒绝
        titles = [p.get('title') for p in store.projects() if isinstance(p.get('title'), str)]
        if not isinstance(project, str) or project not in titles:
            raise Invalid('项目不在清单里：%s' % (project,))
    rec = {'kind': 'agent', 'harness': harness, 'name': name, 'desc': desc,
           'caps_mode': caps_mode}
    if project:
        rec['project'] = project            # None/空串不落字段：没填就是没填
    if caps_mode == 'manual':
        if not isinstance(caps, list):
            raise Invalid('能力项清单不是列表')
        if len(caps) > ask.MAX_CAPS:
            raise Invalid('能力项最多 %d 条' % ask.MAX_CAPS)
        clean = []
        for item in caps:
            if not isinstance(item, dict):
                raise Invalid('能力项要写成 {name, desc}')
            problem = ask._cap_problem(item.get('name'), item.get('desc'))
            if problem is not None:
                raise Invalid(problem)
            clean.append({'name': item.get('name'), 'desc': item.get('desc')})
        rec['caps'] = clean
    return store.write_request(rec)


def request_harness(store, harness) -> dict:
    """把"新建部门"的表单值校验后写一条建部门请求（kind=harness）进 pending，返回写下的
    完整记录。登记令牌用 secrets.token_urlsafe(24) 随请求下发：新值守会话跑 doorkeeper-join
    时凭它对上才登记——挡住别的会话抢值守位。

    校验不过抛 Invalid、什么都不写：harness 过 valid_key、不超过 HARNESS_MAX 字、不叫
    link、不含 '__'，且不与现有部门重名。现有部门＝agents 记录推出来的（记录没写 harness
    字段按 DEFAULT_HARNESS，与 department_of 同一条规则）∪ list_doorkeepers() 登记的
    ∪ pending/claimed 里还挂着的建部门请求的。"""
    if not valid_key(harness):
        raise Invalid('部门名不合法：只含字母、数字、下划线、连字符，且不超过 80 字')
    if len(harness) > HARNESS_MAX:
        raise Invalid('部门名不能超过 %d 字' % HARNESS_MAX)
    if harness == RESERVED_NAME:
        raise Invalid('部门名不能叫 link')
    if '__' in harness:
        raise Invalid('部门名里不能含 "__"')
    existing = set()
    for rec in store.list_agents():
        h = rec.get('harness') if isinstance(rec, dict) else None
        if not isinstance(h, str) or not h:
            h = DEFAULT_HARNESS
        existing.add(h)
    existing.update(rec['harness'] for rec in store.list_doorkeepers())
    for rec in store.pending_requests() + store.claimed_requests():
        if rec.get('kind') == 'harness' and isinstance(rec.get('harness'), str):
            existing.add(rec['harness'])
    if harness in existing:
        raise Invalid('部门已存在：%s' % harness)
    return store.write_request({'kind': 'harness', 'harness': harness,
                                'token': secrets.token_urlsafe(24)})


def create_group(store, members) -> dict:
    """建群：去重排序后两两互接（每个无序成员对一次 add_edge，双向）＋一条带全部成员的
    topo 事件，返回 {'members': 去重排序后的名单, 'pairs': 互接的对数}。

    members 要是字符串数组；去重之后不足两人抛 Invalid（一个人不成群）；有成员没注册抛
    NotFound（把没注册的那个名字写进消息）——名字先过 valid_key，不过也按未注册抛（与
    store 按编号的方法同款）：'../x' 这类名字不先拦，store.agent 会读到 agents/ 之外、
    add_edge 会写到 edges/ 之外。全部成员先查完注册再落第一对边——半截的群
    不落盘。单向接线仍是终端 connect 的细活，表单不碰。"""
    if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
        raise Invalid('成员名单要是字符串数组')
    unique = sorted(set(members))
    if len(unique) < 2:
        raise Invalid('建群至少要两名成员（去重之后）')
    for member in unique:
        if not valid_key(member) or store.agent(member) is None:
            raise NotFound('没有这个 agent：%s' % member)
    for i in range(len(unique)):
        for j in range(i + 1, len(unique)):
            store.add_edge(unique[i], unique[j])
    store.enqueue_topo(unique)
    return {'members': unique, 'pairs': len(unique) * (len(unique) - 1) // 2}


def _unlink_retry(path, leftovers) -> None:
    """删一个文件，被占着时按 set_caps 的重试（50×0.002 秒）。文件不在（FileNotFoundError）
    静默；重试完仍删不掉的收进 leftovers、不抛——删除例程不能被一个占着的文件半途叫停。"""
    for i in range(50):
        try:
            path.unlink()
            break
        except FileNotFoundError:
            break
        except PermissionError:
            if i == 49:
                leftovers.append(str(path))
                break
            time.sleep(0.002)


def _sweep_queue(store, kind, field, name, leftovers) -> None:
    """queue/<kind>/ 里逐个读内容、只删 field 等于 name 的文件（regs 按请求的 name、msgs
    按消息的 from）。

    不加锁：与 router 的认领互斥靠改名原子性（claim 先读后改名，抢不到算没认领），删不掉
    的残留由 deliver 拒投未注册兜住。读不出的文件（不是 JSON、被占着）跳过——认不出是
    谁的，不动它。"""
    folder = store.queue_dir / kind
    if not folder.is_dir():
        return
    for f in sorted(folder.glob('*.json')):
        try:
            rec = read_json(f)
        except (ValueError, OSError):
            continue
        if isinstance(rec, dict) and rec.get(field) == name:
            _unlink_retry(f, leftovers)


def _rmtree_retry(folder, leftovers) -> None:
    """整删一个目录（收件箱/归档/提问方本地记录）：先把里面的文件按重试删，空了再 rmdir。
    文件按 iterdir 全删、不只 *.json——poll_inbox 这类收取会往目录里留 .lock（locked 的
    机制文件，锁一放就没人管它），按扩展名挑会漏掉它、目录永远删不空。rmdir 的其它错
    （目录里还有删不掉的文件之类）把目录本身收进 leftovers，不让删除面断在半路；
    目录不在时静默。"""
    folder = Path(folder)
    if not folder.is_dir():
        return
    for f in sorted(folder.iterdir()):
        if f.is_file():
            _unlink_retry(f, leftovers)
    try:
        folder.rmdir()
    except FileNotFoundError:
        pass
    except OSError:
        leftovers.append(str(folder))


def delete_agent(store, name) -> dict:
    """删掉一个 agent 的全部身份文件（spec §5.3 的删除面），返回 {'name', 'session_id',
    'leftovers'}。未注册（含名字不合法——合法的名字才注册得进来）抛 NotFound。

    删除面，按序：agents/<名>.json（持 agents 锁）→ 两方向的全部边（edges 锁）→
    caps/<名>.json（caps 锁）→ wakestate/<名>.json（wakestate 锁）→ wake/<名>.json
    （不锁，认领互斥靠改名）→ queue/regs 里 name 相同的请求、queue/msgs 里 from 是它的
    消息（逐个读内容比对，都不锁）→ inbox/<名>/、archive/<名>/、outbox/<名>/ 三个目录
    整删。删前从记录取 session_id 与 harness（没写按 DEFAULT_HARNESS，与 department_of
    同一条规则）。asks/ 不动：按编号归属、router 是唯一写者、24 小时 TTL 自己清。
    删完先给它的会话留一条注销通知（spool——哪天会话被恢复，钩子一收就知道发生了什么；
    记录缺合法会话 ID 时跳过这步，通知无处投），再写一条 kind=archive 的请求（带会话 ID
    与部门）交给值守去归档 ZCode 会话。
    Windows 上被占着的文件按 set_caps 的重试删，仍删不掉的收进 leftovers：其余照删、
    照通知，残留等下次删除或下轮刷新再清。"""
    if not isinstance(name, str) or not valid_key(name):
        raise NotFound('没有这个 agent：%s' % (name,))
    rec = store.agent(name)
    if rec is None:
        raise NotFound('没有这个 agent：%s' % (name,))
    session_id = rec.get('session_id')
    harness = rec.get('harness')
    if not isinstance(harness, str) or not harness:
        harness = DEFAULT_HARNESS
    leftovers = []
    with locked(store.agents_dir):
        _unlink_retry(store.agents_dir / (name + '.json'), leftovers)
    with locked(store.edges_dir):
        for pattern in (_edge_file(name, '*'), _edge_file('*', name)):
            for f in sorted(store.edges_dir.glob(pattern)):
                _unlink_retry(f, leftovers)
    with locked(store.caps_dir):
        _unlink_retry(store.caps_dir / (name + '.json'), leftovers)
    with locked(store.wake_state_dir):
        _unlink_retry(store.wake_state_dir / (name + '.json'), leftovers)
    _unlink_retry(store.wake_dir / (name + '.json'), leftovers)
    _sweep_queue(store, 'regs', 'name', name, leftovers)
    _sweep_queue(store, 'msgs', 'from', name, leftovers)
    for folder in (store.inbox_dir(name), store.archive_dir(name), store.outbox_root / name):
        _rmtree_retry(folder, leftovers)
    # 注销通知只投得给有合法会话 ID 的记录：手工改坏的记录缺 session_id（或它不是合法键）时
    # 跳过 spool 这一步——通知本来无处投，硬写会把整面删除掀翻（身份已删、通知与归档请求
    # 都没写）；归档请求照写、其余流程照走
    if isinstance(session_id, str) and valid_key(session_id):
        store.spool(session_id, store.notice_msg(
            '你已注销：agent %s 已被操作者删除，你不再是 link 的 agent' % name))
    store.write_request({'kind': 'archive', 'name': name, 'session_id': session_id,
                         'harness': harness})
    return {'name': name, 'session_id': session_id, 'leftovers': leftovers}
