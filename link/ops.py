"""界面替操作者做的事（不碰 http）：部门的推导、部门名的读取与改名、router 的启动与停止。

部门 = 某台机器上的一个 harness，键是 (harness, machine)。每个 agent 归哪个部门按它的记录推导（department_of）：
记录里没有 harness 字段算 DEFAULT_HARNESS；machine 没有或是 LOCAL_MACHINE，算这台机器的名字（this_machine）。
部门名存在 <数据根>/departments.json 里，形状是 {harness: {machine: 名字}}，只有改过名的部门才有；没改过名的
部门显示 machine（display_name）。
读名字（load_departments）只读、不持目录锁：文件不存在就是没有部门改过名；读不出或形状不对时整份当作没有、
报 'departments.json' 这一项，其余照常——不让一个坏文件拖垮整页。
本模块的写入有三处。改名（save_department_name）：持数据根的目录锁，读—改—写 departments.json 这一个文件；文件
已存在但读不出或形状不对时拒绝写（Corrupt）、原样留着——改一个部门的名字，不能把别的部门的名字冲掉。
停止 router（stop_router）：往数据根下写停止标记 router.stop，router 每一轮的开头看到它就删掉并退出。
拉起 router（spawn_router）：把 cli.py serve 交给系统单独跑——命令 [sys.executable, <link>/cli.py, 'serve']，工作目录
是项目根，环境原样继承本进程、LINK_DATA 设成数据根的绝对路径；拉起时以追加方式打开 <数据根>/log/router-stderr.log
接它的 stderr，之后由那个进程自己写。启动与停止都要等（start_router、stop_router）：等 router 写出心跳、等心跳变旧，
各最多 START_WAIT、STOP_WAIT 秒，每 WAIT_STEP 秒看一次。
"""
import copy
import json
import os
import platform
import subprocess
import sys
import time
import warnings
from collections.abc import Iterable
from pathlib import Path

from link.ported import locked, read_text_retry, write_json
# agent 记录里没有 harness 字段（或它不是非空字符串）时算 DEFAULT_HARNESS。它原定义在本模块，
# 值守记录按部门存之后 store 也要用（迁移与旧三件委托），定义搬到 store.py、这里经 import 转发
# 导出——ops.DEFAULT_HARNESS 的老引用（ui.py）不动
from link.store import DEFAULT_HARNESS, STOP_FILE

# 注册时写死的 machine：它表示"就在这台机器上"，推导部门时要换成这台机器的名字
LOCAL_MACHINE = 'local'
# 各部门的显示名（改过名的才有）存在数据根下的这个文件里
NAMES_FILE = 'departments.json'
# 部门名（去掉首尾空白之后）最多这么多字符，按 Unicode 码点计
NAME_MAX = 40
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
