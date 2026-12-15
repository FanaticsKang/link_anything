"""界面替操作者做的事（不碰 http）：部门的推导、部门名的读取与改名、router 的启动与停止；
第三期（创建与删除）再加四件写例程——建 agent 的请求（request_agent）、建部门的请求
（request_harness，带登记令牌）、建群（create_group）、删 agent（delete_agent）；
跨机器那期再加删 harness（harness_delete：确认即删部门里每个 agent 的身份、写一条
kind=harness-delete 的请求给守护会话收尾）与守护会话不在了时的兜底（harness_delete_force）。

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
连线那期再加两件（同批由 ui.py 的 POST 处理器照签名调）：连线（wire）与拆线（unwire）——两个名字过同一段
校验（_check_pair）之后落／删双向边，各发一条 topo 事件。界面上只做双向：单向边是终端的活，wire 遇到只有
一边时把缺的那条补上（不会多出一条重复的边），unwire 两个方向都删。
"""
import copy
import json
import os
import platform
import re
import secrets
import subprocess
import sys
import time
import warnings
from collections.abc import Iterable
from pathlib import Path

from link import ask
from link.dept import dept_id, dept_of_record, dept_split, norm_machine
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


# ---- 界面的写请求、建群与删除（ui3：ui.py 的 POST 处理器照这些签名调）----

def request_agent(store, dept, name, desc, caps_mode, caps, project=None) -> dict:
    """把"添加成员"的表单值校验后整成一条创建 agent 的请求写进 pending，返回写下的完整记录
    （编号、时间是 store.write_request 补的，只在返回值里）。dept 是部门 ID（本机 zcode、
    对面 机器__harness）；请求里落 harness 与 machine 两个字段（dept_split 拆开，和 agent
    记录同一套字段，留给闸门注入用）。

    校验任何一条不过就抛 Invalid（中文消息）、一条都不写，依次是：
    ① 部门：dept 是字符串且已登记值守（doorkeeper_of 非空）——没值守的部门建不了成员，
      先建部门（值守代建是创建的唯一通道）；② 名字：过 valid_key、不叫 link、不含 '__'
      （边文件名的分隔符）、没被注册占（store.agent 为空）、pending/claimed 里也没有同名
      的 agent 请求在途；③ 说明是字符串且不超过 DESC_MAX 字；④ 能力档是 manual 或 auto；
    ⑤ manual 时 caps 是不超过 ask.MAX_CAPS 条的 [{name, desc}]、每条过 ask._cap_problem
      （校验过的原值入请求——裁决时的归一在 ask 那边，一层一层各管各的）；auto 时 caps 整个
      忽略：不校验、也不落进请求（能力由新会话自己总结声明）；
    ⑥ project（第四期，可省）：为 None 或空串不落字段；非空字符串必须与项目注册表
      （store.projects，按部门的机器读）里的某个标题精确相等——不是字符串（手工构造的
      请求体里可能塞进数字）、或清单里没有，都抛 Invalid；过了随请求落 rec['project']。"""
    if not isinstance(dept, str) or not store.doorkeeper_of(dept):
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
    machine, harness = dept_split(dept)
    if project is not None and project != '':
        # ⑥ 空串当没填；非空时必须是字符串、且在项目注册表的标题里——手工构造的
        # 请求体可能塞进数字等非字符串，同样按不在清单里整条拒绝。清单按部门的机器读：本机
        # 部门查根目录正本，对面部门查 machines/<机器>/projects.json
        titles = [p.get('title') for p in store.projects(machine)
                  if isinstance(p.get('title'), str)]
        if not isinstance(project, str) or project not in titles:
            raise Invalid('项目不在清单里：%s' % (project,))
    rec = {'kind': 'agent', 'harness': harness, 'machine': machine,
           'name': name, 'desc': desc, 'caps_mode': caps_mode}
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


# 新建 harness 目前只支持这一种（界面表单与校验共同的范围）
HARNESS_TYPES = ('zcode',)

# ssh 目标的字符白名单：host 会裸放进 ssh 的 argv 末位（以 - 开头会被 ssh 当选项，
# -oProxyCommand=… 会在本机执行命令），也曾被拼进部署公钥弹窗的 cmd 命令行（& | ^ %
# 这类 cmd 元字符不加引号，会把命令行撕开）。只放行「真机在用」的形状：域账户写法
# 域\用户@主机（如 example\user@10.0.0.8）含反斜杠，~/.ssh/config 的别名是字母数字加 _ - .，IPv6
# 字面量带方括号与冒号
_SSH_HOST_RE = re.compile(r'\A[A-Za-z0-9 ._@:\[\]\\-]+\Z')
# 密钥名（私钥路径）要进 ssh 的 -i 与命令行：这些字符不加引号会变形，一律不放行
_KEY_BAD_CHARS = ('"', "'", '%', '&', '|', '^', ';')


def _ssh_target_problem(host, port, key):
    """表单与请求记录里的 ssh 三样过不过得了校验：有问题给中文原因，没有给 None。

    host 必须是字符串、1–255 个字符、只含白名单字符且不以 - 开头；port 缺省或 1–65535
    的整数（bool 不算）；key 缺省，或不含空白、引号与 % & | ^ ; 且不以 - 开头的字符串。
    request_harness 写请求时、flows.run_create 从请求记录取值时（防手改坏的记录走到
    ssh）各过一遍。"""
    if (not isinstance(host, str) or not 1 <= len(host) <= 255
            or not _SSH_HOST_RE.match(host) or host.startswith('-')):
        return 'ssh 目标只能写 用户@主机、主机名或 ~/.ssh/config 里的别名'
    if port is not None and (isinstance(port, bool) or not isinstance(port, int)
                             or not 1 <= port <= 65535):
        return '端口要是 1 到 65535 的整数'
    if key is not None and (not isinstance(key, str) or not key
                            or key.startswith('-') or any(c.isspace() for c in key)
                            or any(c in key for c in _KEY_BAD_CHARS)):
        return '密钥的名字不对'
    return None


def new_token() -> str:
    """登记／注销令牌（建与删 harness 请求的 token 字段）：32 个字符、字母表同
    token_urlsafe，但首字符保证是字母或数字——贴话模板里是空格写法 `--token <值>`，
    值以 `-` 开头会被命令行参数解析当成选项（「expected one argument」，R43：真实
    机器上照贴话跑的 doorkeeper-join／leave 就会失败）。token_urlsafe 的字母表里
    非字母数字的只有 `-` 与 `_`，重生成到首字符合格为止，期望一两次以内。"""
    token = secrets.token_urlsafe(24)
    while not token[0].isalnum():
        token = secrets.token_urlsafe(24)
    return token


def harness_taken(store, machine, harness, skip=None) -> bool:
    """machine 那台机器上是不是已经有 harness 这个部门了：agent 记录推导的部门 ∪ 已登记
    值守的部门 ∪ 在途的建 harness 请求（pending＋claimed），机器按 link.dept 的规矩归一
    （缺省算本机）后比对部门 ID。在途请求里 machine 是 None 的（新电脑，机器名还没探到）
    不占任何机器——它连自己是谁都还不知道，本机与已知机器都不算「已有」。request_harness
    的校验与 flows.run_create 的第 4 步共用这一条判据；skip 是要跳过的请求编号（run_create
    检查时把正在建的那条自己排除）。"""
    want = dept_id(machine, harness)
    for rec in store.list_agents():
        h = rec.get('harness') if isinstance(rec, dict) else None
        if not isinstance(h, str) or not h:
            h = DEFAULT_HARNESS
        if dept_id(rec.get('machine'), h) == want:
            return True
    for rec in store.list_doorkeepers():
        if dept_id(rec.get('machine'), rec.get('harness')) == want:
            return True
    for rec in store.pending_requests() + store.claimed_requests():
        if rec.get('kind') != 'harness' or rec.get('id') == skip:
            continue
        rec_machine = rec.get('machine')
        if not isinstance(rec_machine, str) or not rec_machine:
            continue  # 机器名未知的在建请求：不占本机、也不占任何已知机器
        if dept_id(rec_machine, rec.get('harness')) == want:
            return True
    return False


def request_harness(store, machine, harness, host=None, port=None, key=None,
                    machine_kind=None) -> dict:
    """把"新建 harness"的表单值校验后写一条建 harness 请求（kind=harness）进 pending，
    返回写下的完整记录。machine 是 'local'（本机）、'new'（还没连过的新电脑）或已有机器
    的机器名；host／port 是 ssh 目标（缺了取机器记录里的），key 是私钥文件路径（None＝
    ssh 默认那把）。登记令牌 token_urlsafe(24) 随请求下发：那台机器上的新 ZCode 会话跑
    doorkeeper-join 时凭 harness、机器、令牌三样对上才登记。machine_kind='source' 时
    machine 是对面 ssh 项目源的名字（规范化后与原名相同、slug_problem 不报、还没有同名
    机器记录），请求记下 machine_kind='source' 与来回的 ssh 目标；别的 machine_kind 值不收。

    校验不过抛 Invalid、一条都不写：machine 不是字符串（界面没送来机器）；harness 不在
    HARNESS_TYPES；ssh 目标／端口／密钥名过不了白名单（_ssh_target_problem——已知机器
    缺了取机器记录，记录里的值同样要过：手改坏的记录不得把怪值写进请求）；本机已有这种
    harness（harness_taken：agent 记录 ∪ 本机登记的值守 ∪ 在途请求）；'new' 没填 ssh
    目标，或已有一条 machine 为 None 的建 harness 请求在途；已有机器没有记录，或那台
    机器上已有这种 harness。source 请求另要求机器名合法、还没有同名机器记录、填了 ssh
    目标且白名单过得了、那台电脑上还没有这种 harness。本机请求直接停在 'paste'（贴话），
    对面的从 'key'（连接）起步。"""
    if machine_kind not in (None, 'source'):
        raise Invalid('不支持的机器类型')
    if machine_kind is None and not isinstance(machine, str):
        raise Invalid('请选择机器')   # 不是字符串：machine=='local' 等分支比不动，第一道就拦下
    if harness not in HARNESS_TYPES:
        raise Invalid('暂不支持这种 harness：只支持 zcode')
    token = new_token()
    if machine_kind == 'source':
        from link import machines   # 函数内 import：不加重 ops 的顶层依赖（与 store 同纪律）
        if (not isinstance(machine, str) or not machine
                or machines.machine_slug(machine) != machine):
            raise Invalid('机器名不合法')
        slug = machines.machine_slug(machine)
        problem = machines.slug_problem(slug, host, this_machine(), store)
        if problem:
            raise Invalid(problem)
        if machines.get_machine(store, slug) is not None:
            raise Invalid('已有同名机器：%s' % slug)
        if not host:
            raise Invalid('请填 ssh 目标')
        problem = _ssh_target_problem(host, port, key)
        if problem:
            raise Invalid(problem)
        if harness_taken(store, slug, harness):
            raise Invalid('那台电脑上已经有 zcode 了')
        rec = {'kind': 'harness', 'machine': slug, 'machine_kind': 'source',
               'harness': harness, 'token': token, 'host': host, 'port': port,
               'key': key, 'step': 'key', 'note': ''}
    elif machine == 'local':
        if harness_taken(store, machine, harness):
            raise Invalid('本机已有 zcode，要先删除才能新建')
        rec = {'kind': 'harness', 'machine': machine, 'harness': harness, 'token': token,
               'host': None, 'port': None, 'key': None, 'step': 'paste', 'note': ''}
    elif machine == 'new':
        if not host:
            raise Invalid('请填 ssh 目标')
        problem = _ssh_target_problem(host, port, key)
        if problem:
            raise Invalid(problem)
        for rec in store.pending_requests() + store.claimed_requests():
            if rec.get('kind') == 'harness' and rec.get('machine') is None:
                raise Invalid('已有一台新电脑在连接，等它完成或取消')
        rec = {'kind': 'harness', 'machine': None, 'harness': harness, 'token': token,
               'host': host, 'port': port, 'key': key, 'step': 'key', 'note': ''}
    else:
        from link import machines   # 函数内 import：不加重 ops 的顶层依赖（与 store 同纪律）
        mrec = machines.get_machine(store, machine)
        if mrec is None:
            raise Invalid('没有这台机器的记录')
        if harness_taken(store, machine, harness):
            raise Invalid('那台电脑上已经有 zcode 了')
        merged = (mrec.get('host') if host is None else host,
                  mrec.get('port') if port is None else port,
                  mrec.get('key') if key is None else key)
        problem = _ssh_target_problem(*merged)
        if problem:
            raise Invalid(problem)
        rec = {'kind': 'harness', 'machine': machine, 'harness': harness, 'token': token,
               'host': merged[0], 'port': merged[1], 'key': merged[2],
               'step': 'key', 'note': ''}
    return store.write_request(rec)


def harness_cancel(store, rid) -> bool:
    """取消一条在途的建 harness 请求（界面对话框的「取消」）：flows.cancel 删请求，机器
    记录在且不是本机的，顺手卸对面的钩子、把记录放回 idle。rid 不是在途的 harness 请求
    （已登记／已取消／别的 kind）返回 False。"""
    from link import flows   # 函数内 import：flows 的函数里要 import ops，顶层互 import 会成环
    rec = store.request_any(rid)
    if not isinstance(rec, dict) or rec.get('kind') != 'harness':
        return False
    return flows.cancel(store, rid)


def harness_retry(store, rid) -> bool:
    """重试一条在途的建 harness 请求（界面对话框的「重试」）：清掉 failed 与原因后重新起
    流程线程——机器记录已就绪且钩子已装的，run_create 会从等同步那一步接上。rid 不是
    在途的 harness 请求返回 False；在 claimed 里的也 False（request_any 认它、update_request
    却只改 pending——不清失败硬起线程，重试就会「看似接上了、原因还挂在原地」）。"""
    from link import flows   # 同 harness_cancel：顶层互 import 会成环
    rec = store.request_any(rid)
    if not isinstance(rec, dict) or rec.get('kind') != 'harness':
        return False
    if store.request(rid) is not None:   # store.request 只找 claimed：找到了说明它不在 pending
        return False
    store.update_request(rid, failed=None, note='')
    flows.start_create(store, rid)
    return True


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


def _check_pair(store, a, b) -> None:
    """连线（wire）与拆线（unwire）共用的校验：两个名字都是非空字符串、不相同，且都合法、已注册。
    类型不对或同一个名字（自己接自己）抛 Invalid；没注册（含名字过不了 valid_key）抛 NotFound——
    与 create_group 同款：名字先过 valid_key 再查注册，若不先用 valid_key 拦下 '../x' 这类名字，
    store.agent 会读到 agents/ 之外、add_edge 会写到 edges/ 之外。"""
    if not (isinstance(a, str) and isinstance(b, str)) or not a or not b:
        raise Invalid('两个名字都要是非空字符串')
    if a == b:
        raise Invalid('不能把自己接到自己')
    for name in (a, b):
        if not valid_key(name) or store.agent(name) is None:
            raise NotFound('没有这个 agent：%s' % name)


def wire(store, a, b) -> dict:
    """给两个 agent 接一条双向线（界面上的「连线」）：add_edge 两个方向都写——只有一边时
    （终端 connect --one-way 留下的那种）把缺的那条补上，已有的那条原地重写；再落一条 topo
    事件，那就是让这两个知道拓扑变了的那条路（终端 connect 与建群都走它）。"""
    _check_pair(store, a, b)
    store.add_edge(a, b)
    store.enqueue_topo([a, b])
    return {'from': a, 'to': b}


def unwire(store, a, b) -> dict:
    """拆掉两个 agent 之间的线（界面上的「拆线」）：remove_edge 两个方向的文件都删，再落一条
    topo 事件。本来就没有这条边时静默成功——拆线与连线一样幂等（页面连点两下不出第二条）。"""
    _check_pair(store, a, b)
    store.remove_edge(a, b)
    store.enqueue_topo([a, b])
    return {'from': a, 'to': b}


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


def _rmtree_deep(folder, leftovers) -> None:
    """整删一棵目录树（files/<名>/：下面按消息编号还有子目录，_rmtree_retry 只删得动一层）：
    子目录先递归清空，再按 _rmtree_retry 删本层的文件、rmdir 本层。删不掉的照旧收进
    leftovers，不让删除面断在半路；目录不在时静默。"""
    folder = Path(folder)
    if not folder.is_dir():
        return
    for f in sorted(folder.iterdir()):
        if f.is_dir():
            _rmtree_deep(f, leftovers)
    _rmtree_retry(folder, leftovers)


def cancel_request(store, rid) -> dict | None:
    """取消一条请求（界面横带那行的「取消」）：删请求，并把这次创建已经建出来的 ZCode 会话
    交给值守归档。返回 {'id': rid, 'archived_session': sid|None}；没有这条请求（编号不合法、
    pending/claimed 里都没有、被别的进程占着删不掉）返回 None，调用方按 404 处理。

    kind='agent' 且本地有新鲜的预登记标记指着本编号时：先只读地找出那些会话，删请求，再逐条写
    kind=archive 的请求（带原请求的 name/harness/machine——归档要交给同一个部门的值守）并删标记。
    顺序是先删请求、后写归档：反过来会在"写归档请求失败/被占"时留下一条假归档（请求还活着，
    值守照样会建出 agent）。真被占着导致 cancel 没成时，归档请求一个字都不写。
    已经有身份的会话（注册过的 agent、登记过的值守、regs 里排着注册的）一律跳过——标记只说明它
    收过开场白，不说明它没身份：误投/重复投的开场白会给活着的会话盖上一条带本编号的标记，
    照标记归档会把活会话（乃至值守自己）写进归档。判据只有 store.session_alive 一处。
    别的 kind（archive／建 harness 的请求）与没有标记的：只删请求，行为与 store.cancel_request 相同。"""
    rid_ok = isinstance(rid, str)
    rec = store.request_any(rid) if rid_ok else None
    sids = []
    if isinstance(rec, dict) and rec.get('kind') == 'agent':
        sids = [s for s in store.preagent_sessions(rid) if not store.session_alive(s)]
    if not store.cancel_request(rid):
        return None
    for sid in sids:
        store.write_request({'kind': 'archive', 'session_id': sid, 'name': rec.get('name'),
                             'harness': rec.get('harness'), 'machine': rec.get('machine')})
        store.drop_preagent_marker(sid)
    return {'id': rid, 'archived_session': sids[0] if sids else None}


def delete_agent(store, name, archive=True) -> dict:
    """删掉一个 agent 的全部身份文件（spec §5.3 的删除面），返回 {'name', 'session_id',
    'leftovers'}。未注册（含名字不合法——合法的名字才注册得进来）抛 NotFound。
    archive（默认 True）：删完给它的会话留注销通知、写 kind=archive 的请求交值守归档
    ZCode 会话；False（删 harness 用，整部门一起没了）两样都不做——归档的收尾由
    harness-delete 请求的贴话统一安排。

    删除面，按序：agents/<名>.json（持 agents 锁）→ 两方向的全部边（edges 锁）→
    caps/<名>.json（caps 锁）→ wakestate/<名>.json（wakestate 锁）→ wake/<名>.json
    （不锁，认领互斥靠改名）→ queue/regs 里 name 相同的请求、queue/msgs 里 from 是它的
    消息（逐个读内容比对，都不锁）→ inbox/<名>/、archive/<名>/、outbox/<名>/、files/<名>/
    四个目录整删（files/ 是落盘给它的附件）→ 中心的暂存记录里划掉它这个目标。删前从记录取 session_id 与部门的两个字段（dept_of_record＋dept_split：harness 没写
    按 DEFAULT_HARNESS、machine 没写按本机，与认领判据同一条规则）。asks/ 不动：按编号归属、
    router 是唯一写者、24 小时 TTL 自己清。
    agent 的机器不是本机（对面部门的成员）时另做两件事：整删名单排给那台机器的同步
    （queue_purge——archive=False 连 archive/ 一起删；archive=True 归档留对面，与本机
    删除的语义一致）；wakestate 那份文件走的是 _unlink_retry、不经 clear_wake_state，
    补一句 note_deleted 把对面的同名正本记进待删（清单里没有就没人理它，无害）。
    删完（archive=True）先给它的会话留一条注销通知（spool——哪天会话被恢复，钩子一收
    就知道发生了什么；记录缺合法会话 ID 时跳过这步，通知无处投），再写一条 kind=archive
    的请求（带会话 ID 与部门的两个字段）交给值守去归档 ZCode 会话。
    Windows 上被占着的文件按 set_caps 的重试删，仍删不掉的收进 leftovers：其余照删、
    照通知，残留等下次删除或下轮刷新再清。"""
    if not isinstance(name, str) or not valid_key(name):
        raise NotFound('没有这个 agent：%s' % (name,))
    rec = store.agent(name)
    if rec is None:
        raise NotFound('没有这个 agent：%s' % (name,))
    session_id = rec.get('session_id')
    machine, harness = dept_split(dept_of_record(rec))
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
    # 带附件那期：落盘给它的附件整删；中心的暂存记录里划掉它这个目标（文件没到齐的那部分等不到人了）
    _rmtree_deep(store.root / 'files' / name, leftovers)
    from link import transfer   # 函数内 import：ops 在钩子热路径上被 cli 顶层 import
    transfer.drop_target(store, name)
    if machine != LOCAL_MACHINE:
        from link import machines   # 函数内 import：不加重 ops 的顶层依赖（与 request_harness 同纪律）
        prefixes = (['archive/%s/' % name] if not archive else []) \
            + ['outbox/%s/' % name, 'wakestate/%s/' % name]
        machines.queue_purge(store, machine, prefixes)
        machines.note_deleted(store, 'wakestate/%s.json' % name)
    # 注销通知只投得给有合法会话 ID 的记录：手工改坏的记录缺 session_id（或它不是合法键）时
    # 跳过 spool 这一步——通知本来无处投，硬写会把整面删除掀翻（身份已删、通知与归档请求
    # 都没写）；归档请求照写、其余流程照走
    if archive:
        if isinstance(session_id, str) and valid_key(session_id):
            store.spool(session_id, store.notice_msg(
                '你已注销：agent %s 已被操作者删除，你不再是 link 的 agent' % name))
        store.write_request({'kind': 'archive', 'name': name, 'session_id': session_id,
                             'harness': harness, 'machine': machine})
    return {'name': name, 'session_id': session_id, 'leftovers': leftovers}


# ---- 删 harness（跨机器那期：界面对话框确认后调；贴出去的收尾话由 flows.leave_text 出）----

def _delete_target_problem(store, machine, harness):
    """删 harness 的目标（界面对话框来的，或请求记录里的 machine／harness）过不过得了
    校验：有问题给中文原因，没有给 None。machine 是 'local'，或「machine_slug 幂等、
    slug_problem 不报」的机器名——slug 幂等挡住 '..' 与分隔符（'a__b' 规范化成 'a-b'），
    slug_problem 挡保留字（local／link／new）与撞名；harness 必须在 HARNESS_TYPES 里。
    不先过这道，machine=5 会被 dept_id 归一成本机、'../..' 类值能拼出数据根之外的路径。
    两个入口各挡各的：harness_delete 抛 Invalid，harness_delete_force（从请求记录取值）
    按「不是删 harness 请求」处理。"""
    if harness not in HARNESS_TYPES:
        return '暂不支持这种 harness：只支持 zcode'
    if machine == 'local':
        return None
    from link import machines   # 函数内 import：不加重 ops 的顶层依赖（与 request_harness 同纪律）
    if not isinstance(machine, str) or machines.machine_slug(machine) != machine:
        return '机器名不合法'
    mrec = machines.get_machine(store, machine)
    host = mrec.get('host') if isinstance(mrec, dict) else None
    return machines.slug_problem(machine, host, this_machine(), store)


def harness_delete(store, machine, harness) -> dict:
    """确认删除一个 harness（界面对话框）：当场删掉这个部门里每个 agent 的身份
    （delete_agent 的 archive=False 整面直删），再写一条 kind=harness-delete 的请求进
    pending，返回写下的完整记录。machine／harness 过不了目标校验（_delete_target_problem）
    抛 Invalid；部门没有值守登记抛 NotFound；这个 harness 已有一条在途的 harness-delete
    请求（pending 与 claimed 两处都查——守护会话还没注销、兜底也没点）抛 Invalid、
    什么都不删什么都不写：第二条请求会在第一条销账后永远留在 pending，谁也不消费它。
    登记本身不动：留给守护会话自己照贴话跑 doorkeeper-leave 注销；守护会话不在了由
    harness_delete_force 兜底。
    请求里：sessions 是部门里每个 agent 的会话 ID（只留过了 valid_key 的，排序——贴话
    第 1 步归档它们用）；doorkeeper_sid 是登记里的会话 ID（守护会话第 4 步归档自己用，
    不合法给 None，贴话里换成「对你自己这个会话」的说法）。"""
    problem = _delete_target_problem(store, machine, harness)
    if problem is not None:
        raise Invalid(problem)
    dept_str = dept_id(machine, harness)
    reg = store.doorkeeper_of(dept_str)
    if reg is None:
        raise NotFound('这个 harness 没有守护会话登记')
    for rec in store.pending_requests() + store.claimed_requests():
        if (rec.get('kind') == 'harness-delete'
                and norm_machine(rec.get('machine')) == norm_machine(machine)
                and rec.get('harness') == harness):
            raise Invalid('这个 harness 的删除已经在进行中')
    members = [rec for rec in store.list_agents() if dept_of_record(rec) == dept_str]
    sessions = sorted(rec.get('session_id') for rec in members
                      if valid_key(rec.get('session_id')))
    for rec in members:
        delete_agent(store, rec['name'], archive=False)
    sid = reg.get('session_id')
    return store.write_request({'kind': 'harness-delete', 'machine': norm_machine(machine),
                                'harness': harness, 'token': new_token(),
                                'sessions': sessions,
                                'doorkeeper_sid': sid if isinstance(sid, str) and valid_key(sid) else None})


def harness_delete_force(store, rid) -> bool:
    """兜底：守护会话不在了，直接删记录（界面「直接删记录」按钮的后端）。rid 是在途的
    harness-delete 请求才算：清掉该部门的值守登记、取消请求，返回 True；请求不在、
    类型不对、或登记这次没删掉（clear 给 False——文件被并发读句柄占着）返回 False、
    登记与请求都不动，留给下一次兜底（或贴话）。贴话那步没做成就没有会话可归档，身份
    在 harness_delete 时已删完，这里只剩登记与请求两样。"""
    rec = store.request_any(rid)
    if not isinstance(rec, dict) or rec.get('kind') != 'harness-delete':
        return False
    if _delete_target_problem(store, rec.get('machine'), rec.get('harness')) is not None:
        return False   # 手改坏的记录（机器名越界、harness 不在枚举）：按「不是删 harness 请求」
    dept_str = dept_id(norm_machine(rec.get('machine')), rec.get('harness'))
    if not store.clear_harness_doorkeeper(dept_str):
        return False  # 登记还在：请求也不销，不然两条恢复路径同时失效
    store.cancel_request(rid)
    return True
