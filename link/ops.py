"""通讯数据的分组、接线和清理。"""
import copy
import json
import os
import platform
import time
from collections.abc import Iterable
from pathlib import Path

from link.dept import dept_of_record, dept_split
from link.ported import locked, read_json, read_text_retry, valid_key, write_json
from link.store import DEFAULT_HARNESS, _edge_file

# 注册时写死的 machine：它表示"就在这台机器上"，推导部门时要换成这台机器的名字
LOCAL_MACHINE = 'local'
# 各部门的显示名（改过名的才有）存在数据根下的这个文件里
NAMES_FILE = 'departments.json'
# 部门名（去掉首尾空白之后）最多这么多字符，按 Unicode 码点计
NAME_MAX = 40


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


# ---- 分组和接线 ----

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


def delete_agent(store, name, archive=True) -> dict:
    """清理通信记录。保留旧参数控制对端历史目录清理，不对原生会话发出归档请求。"""
    if not isinstance(name, str) or not valid_key(name):
        raise NotFound('没有这个 agent：%s' % (name,))
    rec = store.agent(name)
    if rec is None:
        raise NotFound('没有这个 agent：%s' % (name,))
    session_id = rec.get('session_id')
    machine, _ = dept_split(dept_of_record(rec))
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
    from link import transfer
    transfer.drop_target(store, name)
    if machine != LOCAL_MACHINE:
        from link import machines
        prefixes = (['archive/%s/' % name] if not archive else []) \
            + ['outbox/%s/' % name, 'wakestate/%s/' % name]
        machines.queue_purge(store, machine, prefixes)
        machines.note_deleted(store, 'wakestate/%s.json' % name)
    return {'name': name, 'session_id': session_id, 'leftovers': leftovers}
