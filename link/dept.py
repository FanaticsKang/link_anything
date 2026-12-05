"""部门 ID 的纯函数：本机一个部门，跨机器的部门在 harness 前面拼上机器名。

部门 ID 是值守登记等「按部门一份」的文件的文件名：本机就是 harness 名（zcode／wb，与从前
一致、零迁移），对面机器上是 <机器>__<harness>（如 OFFICE-PC__zcode）。这里不 import store
——store 要 import 它，反向会成环；DEFAULT_HARNESS（'zcode'）因此在这里内联一份，与
store.DEFAULT_HARNESS 保持同一个值。
"""
# 记录／文件名里没有机器（或缺空）时的值：表示就在本机
LOCAL = 'local'


def norm_machine(value: object) -> str:
    """机器名的取值规矩：非空字符串原样，其余（缺失、空、怪类型）按本机（'local'）。"""
    return value if isinstance(value, str) and value else LOCAL


def dept_id(machine: object, harness: str) -> str:
    """一个部门（machine 上的 harness）的部门 ID：本机给 harness 名，对面给 '<机器>__<harness>'。"""
    machine = norm_machine(machine)
    if machine == LOCAL:
        return harness
    return '%s__%s' % (machine, harness)


def dept_split(dept: str) -> tuple[str, str]:
    """部门 ID 拆回 (机器, harness)：没有 '__' 就是本机（机器按 'local'）。"""
    parts = dept.split('__', 1)
    if len(parts) == 1:
        return (LOCAL, dept)
    return (parts[0], parts[1])


def dept_of_record(rec: dict) -> str:
    """一条 agent 记录的部门 ID：harness 缺失或不是非空字符串按 'zcode'（内联，不 import store）。"""
    harness = rec.get('harness')
    if not isinstance(harness, str) or not harness:
        harness = 'zcode'
    return dept_id(rec.get('machine'), harness)
