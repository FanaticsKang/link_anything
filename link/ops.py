"""界面替操作者做的事（不碰 http）。部门的推导、部门名的读取与改名。

部门 = 某台机器上的一个 harness，键是 (harness, machine)。每个 agent 归哪个部门按它的记录推导（department_of）：
记录里没有 harness 字段算 DEFAULT_HARNESS；machine 没有或是 LOCAL_MACHINE，算这台机器的名字（this_machine）。
部门名存在 <数据根>/departments.json 里，形状是 {harness: {machine: 名字}}，只有改过名的部门才有；没改过名的
部门显示 machine（display_name）。
读名字（load_departments）只读、不持目录锁：文件不存在就是没有部门改过名；读不出或形状不对时整份当作没有、
报 'departments.json' 这一项，其余照常——不让一个坏文件拖垮整页。
改名（save_department_name）是本模块唯一的写入：持数据根的目录锁，读—改—写这一个文件。文件已存在但读不出或
形状不对时拒绝写（Corrupt）、原样留着——改一个部门的名字，不能把别的部门的名字冲掉。
"""
import copy
import json
import os
import platform
from collections.abc import Iterable

from link.ported import locked, read_text_retry, write_json

# agent 记录里没有 harness 字段（或它不是非空字符串）时算这个 harness
DEFAULT_HARNESS = 'zcode'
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
    except ValueError:
        raise Corrupt('%s 读不出或形状不对' % NAMES_FILE) from None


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
