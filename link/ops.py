"""界面替操作者做的事（不碰 http）。部门的推导与部门名的读取。

部门 = 某台机器上的一个 harness，键是 (harness, machine)。每个 agent 归哪个部门按它的记录推导（department_of）：
记录里没有 harness 字段算 DEFAULT_HARNESS；machine 没有或是 LOCAL_MACHINE，算这台机器的名字（this_machine）。
部门名存在 <数据根>/departments.json 里，形状是 {harness: {machine: 名字}}，只有改过名的部门才有；没改过名的
部门显示 machine（display_name）。
只读：本模块只读文件——不写、不删除、不持目录锁。读名字（load_departments）时文件不存在就是没有部门改过名；
读不出或形状不对时整份当作没有、报 'departments.json' 这一项，其余照常——不让一个坏文件拖垮整页。
"""
import json
import os
import platform

from link.ported import read_text_retry

# agent 记录里没有 harness 字段（或它不是非空字符串）时算这个 harness
DEFAULT_HARNESS = 'zcode'
# 注册时写死的 machine：它表示"就在这台机器上"，推导部门时要换成这台机器的名字
LOCAL_MACHINE = 'local'
# 各部门的显示名（改过名的才有）存在数据根下的这个文件里
NAMES_FILE = 'departments.json'


def this_machine():
    """这台机器的名字：环境变量 COMPUTERNAME；没有就用 platform.node()；再没有就用 LOCAL_MACHINE。"""
    return os.environ.get('COMPUTERNAME') or platform.node() or LOCAL_MACHINE


def department_of(rec):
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


def display_name(names, harness, machine):
    """部门的显示名与是否改过名，返回 (name, renamed)：改过名就是 names 里的名字，否则是 machine（默认名）。"""
    name = names.get(harness, {}).get(machine)
    if name is None:
        return machine, False
    return name, True


def _parse_names(text):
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


def load_departments(store, errors=None):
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
