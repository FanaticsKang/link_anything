# link_anything 可视化界面第五期（重新设计：工作流页、桥接页）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> **Task 8（真实数据冒烟）必须由主会话亲自执行**（读生产数据的只读拷贝、无头浏览器截图、往 spec 补验收记录）；派发执行时跳过它，留给主会话跑。其余任务可派发。
> 用户全局规则：往一个文件里**新增**函数不触发"修改超 50% 重写"规则——本计划对 `ops.py`、`ui.py` 全是增量；`index.html` 既有代码只做定点替换（约一成半）＋新增两节，同样不整体重写。
> **本计划里的每一段测试代码都在仓库外的副本上实跑过**（2026-12-03）：按本计划做完后的全量是 `Ran 683 tests … FAILED (errors=17)`，17 个全是 `tests/test_bridgegw.py` 的既有错（见下）。各任务"Expected"行写的就是实跑看到的数字。

**Goal:** 界面从两页签（通讯录｜群聊）改成三页签（通讯录｜工作流｜桥接）：工作流页＝左列表、中会话记录（不再显示 link 的欢迎信与通知）、右排布图（成员是框、接线是箭头，新消息点亮箭头、3 秒后暗成留痕）；桥接页＝状态条与开关、左话题、右问答记录、最近事件；桥的两个服务身份不再出现在通讯录与工作流里。

**Architecture:** 后端三处增量：`ops.set_bridge`（改 `bridge.json`，router 在线就停了再拉起）、界面快照多一段只读的 `bridge`（配置、端口探测、两个服务身份收发的问答、日志尾）、一条新 POST `/api/bridge/toggle`。前端在单文件页面上接着长：群聊那一节改成工作流三栏（排布图是页面里现画的内联 SVG，不引外部库），新增桥接一节；仍是 2 秒轮询。router、store、wake、bridge 的代码一行不动。

**Tech Stack:** Python 3.12 标准库（`unittest`、`http.server`、`socket`）；单文件 HTML/CSS/JS（内联 SVG、`requestAnimationFrame`）；页面行为测试用无头 Chrome 经 CDP（复用 `link.wbcdp`、`tests/wbchrome.py`）。无新依赖。

**Spec:** `docs/superpowers/specs/2026-12-02-link-anything-ui-5-design.md`（已批准，2026-12-03；排计划时更正了三处，见其题头）。计划按它立论；执行者同时读 spec 与本计划。

## Global Constraints

- Python：`C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe`（3.12.9）；**没有 pytest**，测试一律 `python -m unittest …`，在仓库根目录跑。
- **基线**：`main@d1e4730` 共 648 个测试；其中 `tests/test_bridgegw.py` 有 **17 个既有 ERROR**（`_RouterThread.__init__` 把 `self._stop` 设成 `threading.Event()`，盖掉了 `Thread._stop()`，Python 3.12.9 上一跑就炸）。**本期不修、不动那个文件**；每个任务的通过口径是"除这 17 个外没有别的失败或错误"。全量：`python -m unittest discover -s tests -t .`（约 3.5 分钟）。
- **测试与冒烟一律用 `ui.make_server(数据根, token=…, port=0)`，绝不调 `ui.run()`**——它会打开操作者的默认浏览器。
- 生产数据 `C:/Users/kang/Documents/project/link_anything/data` **只读**：测试一律 `tempfile`；Task 8 的冒烟也只读它的一份拷贝。
- mock 断言必须 `as` 接住或写在 `with` 块里（出了 `with` 再断言会被 `unittest.mock` 当成泄漏、变成错误）。
- 纯标准库，不新增依赖；页面单文件、无外部资源；页面里不得出现 `innerHTML`／`outerHTML`／`insertAdjacentHTML`／`document.write`／`eval(`；`fetch(` 全页只有一处（`request()`）；`POLL_MS = 2000` 不动。
- 界面 http 只监听 127.0.0.1；POST 防线照抄现有写接口：Host → 路径白名单 → 令牌 → `_read_json_body` → 固定错误正文；**验令牌之前不读请求体**；`MAX_BODY` 与回完排空的机制不动。
- 页面中文排版（用户全局规则）：①②③ 这类列举每项换行、左对齐；中文语境用全角逗号"，"。
- 提交信息中文，前缀 `feat(ui5):`／`test(ui5):`／`docs(ui5):`；一个任务一个提交；分支 `ui-5`（已从 `main@d1e4730` 建好）；**不推送**，除非用户要求。
- 不改 `router.py`、`store.py`、`wake.py`、`bridge.py`、`cli.py`，也不改 `tests/test_bridgegw.py`。
- 页面契约里的 id、class、函数名以本计划为准（测试对着它们断言）；页面文案逐字取 spec §5.2–5.6（本计划在用到处原文抄录）。
- **页面文件不拆**：把 `link/static/index.html` 按功能拆成多个文件是用户要单独做的一次（spec §8 记着），本期不做、也不为它预做结构。

## Review Focus

（spec 隐含、但最容易漏的五类输入；每行已钉到所属任务的测试。）

1. **桥从没用过（`bridge.json`、`bridge-conv.json` 都不存在）** → 快照 `bridge` 段给默认值，`errors` 里不能多出这两个文件名——`link.ported.read_json` 对不存在的文件**不抛异常、返回 default**，照"读不出"处理会让每台没装桥的机器顶栏常年挂着"读不出的记录"。Task 3 `test_defaults_when_the_bridge_was_never_used`。
2. **配置写出去之后才失败**（router 停不下来、停了没拉起来）→ 接口回不同的 `error` 正文、页面说不同的话；配置都没写出去时 router 一个手指都不碰。Task 1 `test_failures_name_the_step`（`alive.assert_not_called()`）＋Task 4 `test_bridge_toggle_outcomes_and_failures`。
3. **正看着的工作流并进了新成员（编号变了）** → 右栏回到提示，不替人选别的、不崩；再点一下新的那一行就回来。Task 6 `test_a_one_way_wire_draws_one_arrow`。
4. **两个窗口同时动开关／启停 router** → 第二个 409、不重复动 router，失败之后锁一定放开。Task 4 `test_bridge_toggle_refuses_bad_bodies_and_a_second_caller`。
5. **标签页在后台时开关的请求回来了**（`poll` 不发、`render` 不跑）→ 请求回来后必须自己重画一次，两个按钮不能一直灰着。Task 7 `test_toggle_releases_the_button_without_waiting_for_a_snapshot`。

---

## 文件结构

| 文件 | 本期做什么 |
|---|---|
| `link/ops.py` | ＋`BridgeControlFailed`、＋`set_bridge`（Task 1） |
| `link/ui.py` | ＋`_is_service`（Task 2）；＋桥的一段 `_read_mapping` … `_bridge_section` 与常量（Task 3）；＋`POST /api/bridge/toggle`（Task 4） |
| `link/static/index.html` | 三页签＋工作流页（Task 5）；排布图（Task 6）；桥接页＋开关（Task 7） |
| `tests/test_ops.py` | ＋`TestSetBridge`（Task 1） |
| `tests/test_ui.py` | 快照与接口的用例（Task 2–4）、`TestPage` 的钉字（Task 5–7） |
| `tests/uichrome.py` | 新文件：无头 Chrome 夹具（Task 5） |
| `tests/test_ui_page.py` | 新文件：页面行为测试，三个任务各加一个类（Task 5–7） |
| `docs/superpowers/specs/2026-12-02-link-anything-ui-5-design.md` | §9 验收记录（Task 8） |

---

### Task 1: `ops.set_bridge`——改桥的开关，router 在线就停了再拉起

**Files:**
- Modify: `link/ops.py`（导入一行；`class Corrupt` 之后加异常类；`stop_router` 之后加函数）
- Test: `tests/test_ops.py`

**Interfaces:**
- Consumes: `link.router._bridge_conf(store) -> dict`（`bridge.json` 的宽容读法）、`link.router.BRIDGE_CONF_NAME`（`'bridge.json'`）、`link.router.BRIDGE_DEFAULT_PORT`（`8765`）；本模块既有的 `stop_router(store) -> 'stopped' | 'not_running' | 'still_running'`、`start_router(store) -> 'started' | 'already_running' | 'no_heartbeat'`、`write_json`。
- Produces: `ops.BridgeControlFailed(outcome: str, exc: OSError)`（属性 `.outcome`、`.exc`）；`ops.set_bridge(store, on: bool) -> dict`，返回 `{'outcome': 'saved' | 'still_running' | 'no_heartbeat' | 'restarted'}`。Task 4 的接口照这个签名调。

- [ ] **Step 1: Write the failing test**——在 `tests/test_ops.py` 的 `# ---- ui3：界面的写请求、建群与删除 ----` 这行之前插入（`_NamesFileTest` 的 `setUp` 已给出 `self.store`；`mock`、`read_json`、`write_json` 模块顶部已导入）：

```python
class TestSetBridge(_NamesFileTest):

    def _conf(self):
        return read_json(self.store.root / 'bridge.json')

    def test_on_adds_default_port_and_keeps_existing_keys(self):
        self.assertEqual(ops.set_bridge(self.store, True), {'outcome': 'saved'})
        self.assertEqual(self._conf(), {'workbuddy': True, 'port': 8765})
        write_json(self.store.root / 'bridge.json', {'workbuddy': False, 'port': 9000, 'extra': 1})
        ops.set_bridge(self.store, True)
        self.assertEqual(self._conf(), {'workbuddy': True, 'port': 9000, 'extra': 1})   # 已有的端口、别的键都不动

    def test_off_keeps_port(self):
        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': 9000})
        self.assertEqual(ops.set_bridge(self.store, False), {'outcome': 'saved'})
        self.assertEqual(self._conf(), {'workbuddy': False, 'port': 9000})

    def test_router_down_writes_config_and_does_not_restart(self):
        with mock.patch.object(self.store, 'router_alive', return_value=False), \
                mock.patch('link.ops.stop_router') as stop, mock.patch('link.ops.start_router') as start:
            self.assertEqual(ops.set_bridge(self.store, True), {'outcome': 'saved'})
        stop.assert_not_called()
        start.assert_not_called()
        self.assertEqual(self._conf()['workbuddy'], True)

    def test_router_up_stops_then_starts_with_config_already_written(self):
        seen = {}

        def fake_start(store):
            seen['conf'] = self._conf()        # 拉起那一刻盘上的配置
            return 'started'
        with mock.patch.object(self.store, 'router_alive', return_value=True), \
                mock.patch('link.ops.stop_router', return_value='stopped') as stop, \
                mock.patch('link.ops.start_router', side_effect=fake_start) as start:
            self.assertEqual(ops.set_bridge(self.store, False), {'outcome': 'restarted'})
        stop.assert_called_once_with(self.store)
        start.assert_called_once_with(self.store)
        self.assertEqual(seen['conf']['workbuddy'], False)   # 先写配置再拉起：新 router 读到的是新开关

    def test_outcomes_without_a_full_restart(self):
        cases = (('still_running', None, 'still_running'),
                 ('not_running', None, 'saved'),
                 ('stopped', 'no_heartbeat', 'no_heartbeat'),
                 ('stopped', 'already_running', 'restarted'))
        for stopped, started, expected in cases:
            with self.subTest(stopped=stopped, started=started), \
                    mock.patch.object(self.store, 'router_alive', return_value=True), \
                    mock.patch('link.ops.stop_router', return_value=stopped), \
                    mock.patch('link.ops.start_router', return_value=started) as start:
                self.assertEqual(ops.set_bridge(self.store, True), {'outcome': expected})
            if started is None:
                start.assert_not_called()      # 停不下来、或恰好退了：都不重新拉起

    def test_failures_name_the_step(self):
        with mock.patch('link.ops.write_json', side_effect=OSError('写不了')), \
                mock.patch.object(self.store, 'router_alive') as alive:
            with self.assertRaises(ops.BridgeControlFailed) as raised:
                ops.set_bridge(self.store, False)
        self.assertEqual(raised.exception.outcome, 'write_failed')
        alive.assert_not_called()              # 配置都没写出去：不去动 router
        with mock.patch.object(self.store, 'router_alive', return_value=True), \
                mock.patch('link.ops.stop_router', side_effect=OSError('写不了标记')):
            with self.assertRaises(ops.BridgeControlFailed) as raised:
                ops.set_bridge(self.store, True)
        self.assertEqual(raised.exception.outcome, 'stop_failed')
        self.assertEqual(self._conf(), {'workbuddy': True, 'port': 8765})   # 配置已经写了
        with mock.patch.object(self.store, 'router_alive', return_value=True), \
                mock.patch('link.ops.stop_router', return_value='stopped'), \
                mock.patch('link.ops.start_router', side_effect=OSError('起不来')):
            with self.assertRaises(ops.BridgeControlFailed) as raised:
                ops.set_bridge(self.store, False)
        self.assertEqual(raised.exception.outcome, 'spawn_failed')
        self.assertEqual(self._conf()['workbuddy'], False)   # 停下来了、没拉起来：配置也已写
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_ops.TestSetBridge`
Expected: `Ran 6 tests … FAILED (errors=9)`，都是 `AttributeError: module 'link.ops' has no attribute …`（`set_bridge` 或 `BridgeControlFailed`；带 subTest 的那条每个 subTest 各算一个错）。

- [ ] **Step 3: Implement**

`link/ops.py`：

1. 导入：在 `from link import ask` 之后加 `from link.router import BRIDGE_CONF_NAME, BRIDGE_DEFAULT_PORT, _bridge_conf`（`router` 不导入 `ops`，不成环）。
2. `class Corrupt` 之后加异常类，`stop_router` 之后、`# ---- 界面的写请求、建群与删除（ui3：…` 之前加函数。函数体照 spec §5.6 的五步，每一步的分支已被测试钉死，直接给出：

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest tests.test_ops`
Expected: `Ran 56 tests … OK`

- [ ] **Step 5: Commit**

```bash
git add link/ops.py tests/test_ops.py
git commit -m "feat(ui5): ops.set_bridge——改桥的开关，router 在线就停了再拉起；中途失败包成 BridgeControlFailed"
```

---

### Task 2: 桥的服务身份不进通讯录与工作流

**Files:**
- Modify: `link/ui.py`（导入；`snapshot` 之前加 `_is_service`；`snapshot` 里过滤一行）
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: `link.store.SERVICE_SID_PREFIX`（`'link-bridge-'`）；`_agent_records(store, errors) -> list[tuple[str, dict]]`。
- Produces: `ui._is_service(rec) -> bool`；`snapshot()` 的 `departments`、`groups` 不再含 `workbuddy`、`workbuddy-gw`，它们之间那条边也不再成一个群。

- [ ] **Step 1: Write the failing test**——在 `tests/test_ui.py` 的 `_SnapshotTest` 里、`def test_messages_merged_from_both_sides_deduped_and_sorted` 之前插入：

```python
    def test_bridge_service_identities_stay_out_of_departments_and_groups(self):
        self.store.register('workbuddy', 'link-bridge-workbuddy', 'local', '桥', harness='workbuddy')
        self.store.register('workbuddy-gw', 'link-bridge-workbuddy-gw', 'local', '网关', harness='workbuddy')
        self.store.add_edge('workbuddy-gw', 'workbuddy')
        snap = ui.snapshot(self.store, ts=1000.0)
        # workbuddy 部门整个不出现；它们之间那条边也不再成一个群；A、C 照旧
        self.assertEqual([(d['harness'], [a['name'] for a in d['agents']]) for d in snap['departments']],
                         [('zcode', ['A', 'C'])])
        self.assertEqual([(g['members'], g['wires']) for g in snap['groups']],
                         [(['A', 'C'], [{'from': 'A', 'to': 'C'}, {'from': 'C', 'to': 'A'}])])
        self.assertEqual(snap['errors'], [])
        # 页面上看不到它们，名字却还占着：建 agent 的查重对着的是整份注册表
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        with self.assertRaises(ops.Invalid):
            ops.request_agent(self.store, 'zcode', 'workbuddy', '说明', 'manual', None)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_ui._SnapshotTest`
Expected: `Ran 35 tests … FAILED (failures=1)`——`departments` 里多出一个 `('workbuddy', [...])`，`groups` 里多出桥的那一对。

- [ ] **Step 3: Implement**

`link/ui.py`：导入行 `from link.store import Store` 改成 `from link.store import SERVICE_SID_PREFIX, Store`；`def snapshot(` 之前加：

```python
def _is_service(rec) -> bool:
    """桥的服务身份（workbuddy、workbuddy-gw）：session_id 以 SERVICE_SID_PREFIX 开头。
    它们不进通讯录和工作流；桥接页另读它们的问答（见 _bridge_section）。"""
    sid = rec.get('session_id')
    return isinstance(sid, str) and sid.startswith(SERVICE_SID_PREFIX)
```

`snapshot()` 里 `records = _agent_records(store, errors)` 这一行改成：

```python
    # 桥的服务身份不进通讯录与工作流（第五期）：滤掉之后再推导部门与群
    records = [pair for pair in _agent_records(store, errors) if not _is_service(pair[1])]
```

后面的 `names`、接线过滤、连通块都从 `records` 推导，不用再动——服务身份之间的边因为两端不在 `names` 里自然被滤掉。名字仍占着注册表（`ops.request_agent` 的查重对着整份注册表，测试末尾钉着）。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest tests.test_ui._SnapshotTest`
Expected: `Ran 35 tests … OK`

- [ ] **Step 5: Commit**

```bash
git add link/ui.py tests/test_ui.py
git commit -m "feat(ui5): 桥的服务身份不进通讯录与工作流"
```

---

### Task 3: 快照的 `bridge` 段

**Files:**
- Modify: `link/ui.py`（导入 `os`、`socket`、`read_json`、`bridge`、`router`；常量；`snapshot` 之前加桥的一节；`snapshot()` 返回值多一键）
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: `link.router.BRIDGE_CONF_NAME`、`router._bridge_port(store) -> int`（缺了、不合法按 8765）；`link.bridge.BRIDGE_HARNESS`（`'workbuddy'`）、`bridge.GW_HARNESS`（`'workbuddy-gw'`）、`bridge.CONV_MAP_NAME`（`'bridge-conv.json'`）、`bridge.ERR_CONNECT`、`bridge.ERR_SELECTORS`、`bridge.parse_ask_body(body) -> dict | None`（协议问给出 `{'conv', 'q', 'ctx'}`，旧语义的普通提问给 `None`）；本模块既有的 `_text(value, default)`、`_time_or_none(value)`；`store.inbox_dir(name)`、`store.archive_dir(name)`、`store.log_dir`、`store.agent(name)`（记录读不出时抛 `OSError`／`ValueError`）。
- Produces: 常量 `BRIDGE_QA_FILES = 200`、`BRIDGE_QA_MAX = 200`、`BRIDGE_Q_MAX = 2000`、`BRIDGE_A_MAX = 4000`、`BRIDGE_EVENTS = 10`、`BRIDGE_LOG_BYTES = 4096`、`BRIDGE_PROBE_TIMEOUT = 0.3`、`BRIDGE_LEGACY_ID = '(旧式提问)'`；`_bridge_section(store, errors) -> dict`；快照顶层 `'bridge'` 键，形状即 spec §6——Task 7 的页面照它读。

- [ ] **Step 1: Write the failing tests**

`tests/test_ui.py`：导入里按字母序插 `import os`、`import socket`；在 `class _ServerTest(unittest.TestCase):` 之前插入一个新类（**不要继承 `_SnapshotTest`**——那是个带 35 个测试方法的基类，继承会把它们原样再跑一遍）：

```python
class TestBridgeSection(unittest.TestCase):
    """快照的 bridge 段：读桥的配置、两个服务身份的问答与日志（第五期）。
    不继承 _SnapshotTest：那是个带测试方法的基类，继承会把它的用例原样再跑一遍。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        patcher = mock.patch('link.ops.this_machine', return_value='ZHUANZ')   # 快照里的机器名不随机器变
        patcher.start()
        self.addCleanup(patcher.stop)

    def _identities(self, names=('workbuddy', 'workbuddy-gw')):
        for name in names:
            self.store.register(name, 'link-bridge-' + name, 'local', '桥', harness='workbuddy')

    def _bridge(self):
        return ui.snapshot(self.store, ts=1000.0)['bridge']

    def _ask(self, mid, conv, q, ts):
        """往 workbuddy 的归档里放一条提问。conv 是 None 表示旧语义的普通提问（正文不是 JSON）。"""
        body = q if conv is None else json.dumps({'conv': conv, 'q': q, 'ctx': ''})
        self.store.deliver('workbuddy', msg(mid, 'workbuddy-gw', body, ts, kind='ask', ask='ask-' + mid))
        self.store.poll_inbox('workbuddy')

    def _answer(self, mid, reply_to, body, ts, sender='workbuddy'):
        self.store.deliver('workbuddy-gw', msg(mid, sender, body, ts, kind='answer', ask='ask-' + reply_to,
                                               reply_to=reply_to))
        self.store.poll_inbox('workbuddy-gw')

    def test_defaults_when_the_bridge_was_never_used(self):
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(snap['errors'], [])            # bridge.json、bridge-conv.json 都还没有：不算读不出
        b = dict(snap['bridge'])
        del b['listening']                              # 默认端口上有没有人听看机器（开发机上可能真有网关在听）：不钉
        self.assertEqual(b, {'configured': False, 'port': 8765, 'registered': False, 'topics': [], 'qa': [], 'events': []})

    def test_listening_follows_the_port_and_registered_needs_both_identities(self):
        self._identities(('workbuddy',))                 # 只注册了一个：不算
        closed = socket.socket()
        closed.bind(('127.0.0.1', 0))
        closed_port = closed.getsockname()[1]
        closed.close()                                   # 拿了号就关：此刻没人听的端口
        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': closed_port})
        b = self._bridge()
        self.assertEqual((b['configured'], b['port'], b['listening'], b['registered']),
                         (True, closed_port, False, False))
        self._identities(('workbuddy-gw',))              # 另一个也来了：两个都在了
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': port})
        b = self._bridge()
        self.assertEqual((b['port'], b['listening'], b['registered']), (port, True, True))
        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': 'abc'})   # 端口不合法：按默认
        self.assertEqual(self._bridge()['port'], 8765)

    def test_topics_group_by_conversation_with_titles_counts_and_failures(self):
        self._identities()
        write_json(self.store.root / 'bridge-conv.json', {'c1': {'title': 'Python 冒泡排序', 'ts': 1.0}})
        self._ask('q1', 'c1', '你好，请简单介绍一下你自己', 1000.0)
        self._answer('a1', 'q1', '你好！我是 WorkBuddy', 1005.0)
        self._ask('q2', 'c1', '再来一次', 2000.0)
        self._answer('a2', 'q2', '桥选择器失效，需维护', 2001.0)        # ERR_SELECTORS：答失败
        self._ask('q3', 'c2', '甲' * 35 + '乙', 3000.0)                  # c2 没有标题：用第一句问话的前 30 个字
        self._answer('a3', 'q3', '「workbuddy问答」现在问不到', 3001.0, sender='link')   # 没人能答的代答：答失败
        self._ask('q4', 'c2', '还在等', 4000.0)                         # 没人回答
        self._ask('q5', None, '旧式的普通提问', 5000.0)                 # conv 为空：并进旧式提问
        self._answer('a5', 'q5', '答好了', 5001.0)
        b = self._bridge()
        self.assertEqual(b['topics'], [
            {'id': '(旧式提问)', 'title': '旧式提问', 'titled': True, 'ts': 5000.0,
             'asks': 1, 'answered': 1, 'failed': 0, 'waiting': 0, 'legacy': True},
            {'id': 'c2', 'title': '甲' * 30, 'titled': False, 'ts': 4000.0,
             'asks': 2, 'answered': 0, 'failed': 1, 'waiting': 1},
            {'id': 'c1', 'title': 'Python 冒泡排序', 'titled': True, 'ts': 2000.0,
             'asks': 2, 'answered': 1, 'failed': 1, 'waiting': 0}])
        self.assertEqual(b['qa'], [
            {'id': 'q1', 'conv': 'c1', 'q': '你好，请简单介绍一下你自己', 'qts': 1000.0,
             'a': '你好！我是 WorkBuddy', 'ats': 1005.0, 'failed': False, 'qcut': False, 'acut': False},
            {'id': 'q2', 'conv': 'c1', 'q': '再来一次', 'qts': 2000.0,
             'a': '桥选择器失效，需维护', 'ats': 2001.0, 'failed': True, 'qcut': False, 'acut': False},
            {'id': 'q3', 'conv': 'c2', 'q': '甲' * 35 + '乙', 'qts': 3000.0,
             'a': '「workbuddy问答」现在问不到', 'ats': 3001.0, 'failed': True, 'qcut': False, 'acut': False},
            {'id': 'q4', 'conv': 'c2', 'q': '还在等', 'qts': 4000.0,
             'a': None, 'ats': None, 'failed': False, 'qcut': False, 'acut': False},
            {'id': 'q5', 'conv': '', 'q': '旧式的普通提问', 'qts': 5000.0,
             'a': '答好了', 'ats': 5001.0, 'failed': False, 'qcut': False, 'acut': False}])

    def test_bodies_are_cut_and_flagged(self):
        self._identities()
        self._ask('q1', 'c1', '问' * (ui.BRIDGE_Q_MAX + 5), 1000.0)
        self._answer('a1', 'q1', '答' * (ui.BRIDGE_A_MAX + 5), 1005.0)
        q = self._bridge()['qa'][0]
        self.assertEqual((len(q['q']), q['qcut'], len(q['a']), q['acut']), (2000, True, 4000, True))

    def test_only_the_newest_files_in_each_folder_are_read(self):
        self._identities()
        for i in range(ui.BRIDGE_QA_FILES + 5):
            mid = 'q%03d' % i
            self._ask(mid, 'c1', '第 %d 问' % i, 1000.0 + i)
            self._answer('a%03d' % i, mid, '第 %d 答' % i, 1000.5 + i)
            for f in (self.store.archive_dir('workbuddy') / (mid + '.json'),             # 修改时间由测试定：
                      self.store.archive_dir('workbuddy-gw') / ('a%03d.json' % i)):      # 写得太快时分不出先后
                os.utime(f, (2000.0 + i, 2000.0 + i))
        b = self._bridge()
        self.assertEqual(len(b['qa']), ui.BRIDGE_QA_MAX)
        self.assertEqual([item['id'] for item in b['qa']][:2], ['q005', 'q006'])         # 最旧的 5 条不在了
        self.assertEqual(b['topics'], [{'id': 'c1', 'title': '第 5 问', 'titled': False, 'ts': 1204.0,
                                        'asks': ui.BRIDGE_QA_MAX, 'answered': ui.BRIDGE_QA_MAX,
                                        'failed': 0, 'waiting': 0}])

    def test_unreadable_config_and_map_are_reported_not_fatal(self):
        (self.store.root / 'bridge.json').write_text('坏', encoding='utf-8')
        (self.store.root / 'bridge-conv.json').write_text('[1]', encoding='utf-8')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertIn('bridge.json', snap['errors'])
        self.assertIn('bridge-conv.json', snap['errors'])
        self.assertEqual((snap['bridge']['configured'], snap['bridge']['port']), (False, 8765))

    def test_events_are_the_last_lines_with_a_cut_first_line_dropped(self):
        # 每行 420 字节上下、共 15 行：最后 4KB 里只装得下 9 行整的，开头是第 6 行的半截——
        # 不丢它，它会挤进"最后 10 行"
        lines = ['2026-12-02 10:%02d:00 %s' % (i, 'x' * 400) for i in range(15)]
        (self.store.log_dir / 'bridge.log').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        self.assertEqual(self._bridge()['events'], lines[6:])

    def test_odd_message_files_are_skipped_or_normalised(self):
        self._identities()
        self._ask('q1', 'c1', '正常的一问', 1000.0)
        (self.store.archive_dir('workbuddy') / 'junk.json').write_text('[1, 2]', encoding='utf-8')   # 不是对象：跳过
        write_json(self.store.archive_dir('workbuddy') / 'q2.json',                     # 时间缺、正文不是字符串
                   {'id': 'q2', 'kind': 'ask', 'from': 'workbuddy-gw', 'body': 12345})
        write_json(self.store.archive_dir('workbuddy-gw') / 'a2.json',                  # 正文缺、时间不是数字
                   {'id': 'a2', 'kind': 'answer', 'reply_to': 'q2', 'body': None, 'ts': 'bad'})
        self.assertEqual([(item['id'], item['conv'], item['q'], item['qts'], item['a'], item['ats'], item['failed'])
                          for item in self._bridge()['qa']],
                         [('q2', '', '12345', 0.0, '', 0.0, False),      # 缺时间的排最前
                          ('q1', 'c1', '正常的一问', 1000.0, None, None, False)])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_ui.TestBridgeSection`
Expected: `Ran 8 tests … FAILED (failures=1, errors=7)`，七条是 `AttributeError: module 'link.ui' has no attribute 'BRIDGE_QA_FILES'` 或 `KeyError: 'bridge'`；`test_unreadable_config_and_map_are_reported_not_fatal` 对着 `snap['errors']` 断言，实现前是一条 FAIL。

- [ ] **Step 3: Implement**

`link/ui.py`：

1. 导入：`import os`、`import socket` 按字母序插入；`from link import ops, wake` 改成 `from link import bridge, ops, router, wake`；`from link.ported import now, read_text_retry, valid_key` 加 `read_json`。`bridge`、`router` 都不导入 `ui`，不成环。
2. 常量（放在 `LOGO_DIR` 之后，每个带一行注释说明用途，数值如 Interfaces 所列）。
3. `def snapshot(` 之前加桥的一节，函数依次是：

| 函数 | 决定 |
|---|---|
| `_MISSING = object()`、`_read_mapping(path, name, errors) -> dict` | `read_json(path, default=_MISSING)`：返回 `_MISSING`（文件不存在）→ `{}`，**不报**；抛 `(ValueError, OSError)` 或读出来不是 dict → `{}` 并 `errors.append(name)` |
| `_bridge_config(store, errors)`、`_bridge_conv_map(store, errors)` | 分别对 `store.root / router.BRIDGE_CONF_NAME`、`store.root / bridge.CONV_MAP_NAME` 调 `_read_mapping` |
| `_bridge_registered(store) -> bool` | 对 `(bridge.BRIDGE_HARNESS, bridge.GW_HARNESS)` 各 `store.agent(name)` 一次：抛 `(OSError, ValueError)`、或不是非空 dict → `False` |
| `_port_open(port) -> bool` | `socket.create_connection(('127.0.0.1', port), timeout=BRIDGE_PROBE_TIMEOUT)` 连上就关、不发数据；任何 `OSError` → `False` |
| `_latest_files(folder, limit) -> list` | `folder.glob('*.json')` 按 `(st_mtime, 文件名)` 倒序取前 `limit` 个；`stat` 抛 `OSError` 的跳过；目录不存在自然为空 |
| `_read_msg(f) -> dict \| None` | `json.loads(read_text_retry(f))`；抛 `(OSError, ValueError)`、或不是 dict → `None` |
| `_tail_lines(path, nbytes, limit) -> list` | 二进制读文件尾 `nbytes` 字节，`decode('utf-8', errors='replace').splitlines()`；**文件比 `nbytes` 大时丢掉第一行**（落在截断处的不完整行）；去掉空行；取最后 `limit` 行；`OSError` → `[]` |
| `_cut(text, limit) -> tuple[str, bool]` | 截到 `limit` 个字，第二项记是否截过 |
| `_bridge_qa(store, errors) -> tuple[list, list]` | 见下 |
| `_bridge_section(store, errors) -> dict` | `{'configured': bool(conf.get('workbuddy')), 'port': router._bridge_port(store), 'listening': _port_open(port), 'registered': _bridge_registered(store), 'topics': …, 'qa': …, 'events': _tail_lines(store.log_dir / 'bridge.log', BRIDGE_LOG_BYTES, BRIDGE_EVENTS)}`；`conf` 来自 `_bridge_config` |

`_bridge_qa` 的算法（每一步都有测试钉着）：

1. **问**：遍历 `workbuddy` 的收件箱与归档，每个目录只看 `_latest_files(folder, BRIDGE_QA_FILES)`；`kind == 'ask'` 且 `id` 是非空字符串的才算。`parsed = bridge.parse_ask_body(body)`：解析得出 → `conv`、`q` 取自它；否则（旧语义的普通提问）`conv = ''`、`q = _text(body, '')`。`ts` 不是有限数字按 `0.0`。
2. **答**：遍历 `workbuddy-gw` 的收件箱与归档，`kind == 'answer'` 且 `reply_to` 是非空字符串的才算；同一个 `reply_to` 对多条时留 `ts` 最晚的那条（并列取后读到的）；记下 `from` 是否 `'link'`。
3. 每条问出一项 qa：没对上答 → `a`、`ats` 为 `None`；对上了 → 正文过 `_cut(·, BRIDGE_A_MAX)`，`failed = 回答是 link 发的 or 正文 in (ERR_CONNECT, ERR_SELECTORS)`。问话正文过 `_cut(·, BRIDGE_Q_MAX)`。
4. qa 按 `(qts, id)` 升序，只留最后 `BRIDGE_QA_MAX` 条。
5. 话题按 `conv` 归并：`conv` 为空的并进 `BRIDGE_LEGACY_ID`（标题固定"旧式提问"、`titled: True`、另带 `legacy: True`）；别的标题取 `bridge-conv.json` 里这个 conv 的非空字符串 `title`（`titled: True`），否则用这个话题按 `(qts, id)` 最先的那句问话的前 30 个字（`titled: False`）；`ts` 是该话题最后一句问话的 `qts`；按 `(-ts, id)` 排。
6. 只读盘不写盘（`_SnapshotTest` 里的 `_tree` 类用例守着"快照不改盘"）。

4. `snapshot()` 返回值的最后一项之后加 `'bridge': _bridge_section(store, errors)`。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest tests.test_ui.TestBridgeSection tests.test_ui._SnapshotTest`
Expected: `Ran 43 tests … OK`（`_SnapshotTest` 是 35 条，不是 36）

- [ ] **Step 5: Commit**

```bash
git add link/ui.py tests/test_ui.py
git commit -m "feat(ui5): 快照多一段 bridge——配置、端口探测、两个服务身份的问答与日志尾"
```

---

### Task 4: `POST /api/bridge/toggle`

**Files:**
- Modify: `link/ui.py`（`POST_ROUTES`；`do_POST` 的分派表；新处理函数）
- Test: `tests/test_ui.py`（`test_post_routes_and_methods` 的期望；`_ServerTest` 里加四条）

**Interfaces:**
- Consumes: Task 1 的 `ops.set_bridge`、`ops.BridgeControlFailed`；本模块既有的 `_read_json_body() -> tuple[dict | None, int | None]`（请求体不是对象时自己回 400 `'请求体不是 JSON 对象'`）、`self._json(status, body)`、`self.server.start_lock`、`self.server.report_state_error(exc)`、`self.server.last_state_error`。
- Produces: `POST /api/bridge/toggle`——200 `{'outcome': …}`；400 `{'error': '参数不合法'}`（`on` 不是布尔）或 `'请求体不是 JSON 对象'`；409 `{'error': 'starting'}`；500 `{'error': 'write_failed' | 'stop_failed' | 'spawn_failed'}` 或 `{'error': '处理失败，稍后重试'}`。Task 7 的页面调它。

- [ ] **Step 1: Write the failing tests**

`tests/test_ui.py` 的 `test_post_routes_and_methods`：期望的元组从九条改成十条（注释同步），并注明 `/api/bridge/toggle` 是新增的写接口：

```python
        # POST 只认列出的十条，一条不多、一条不少（写接口加进来以后白名单照旧收紧）
        self.assertEqual(ui.POST_ROUTES,
                         ('/api/department/name', '/api/router/start', '/api/router/stop',
                          '/api/agent/create', '/api/harness/create', '/api/group/create',
                          '/api/agent/delete', '/api/request/cancel', '/api/request/resend',
                          '/api/bridge/toggle'))
```

`_ServerTest` 里、`def test_agent_create_writes_a_pending_request` 之前插入四条（`contextlib`、`io`、`mock`、`now`、`write_json`、`read_json` 模块顶部都已导入；`_write`／`_post`／`_json_headers` 是该类既有的辅助方法）：

```python
    def test_bridge_toggle_route_saves_config_without_a_running_router(self):
        self.assertEqual(self._write('/api/bridge/toggle', {'on': True}), (200, {'outcome': 'saved'}))
        self.assertEqual(read_json(self.server.store.root / 'bridge.json'), {'workbuddy': True, 'port': 8765})
        self.assertEqual(self._write('/api/bridge/toggle', {'on': False}), (200, {'outcome': 'saved'}))
        self.assertEqual(read_json(self.server.store.root / 'bridge.json'), {'workbuddy': False, 'port': 8765})

    def test_bridge_toggle_restarts_a_running_router(self):
        write_json(self.server.store.root / 'router.heartbeat', {'pid': 1, 'ts': now()})
        with mock.patch('link.ops.stop_router', return_value='stopped') as stop, \
                mock.patch('link.ops.start_router', return_value='started') as start:
            self.assertEqual(self._write('/api/bridge/toggle', {'on': True}), (200, {'outcome': 'restarted'}))
        stop.assert_called_once_with(self.server.store)
        start.assert_called_once_with(self.server.store)
        self.assertEqual(read_json(self.server.store.root / 'bridge.json')['workbuddy'], True)

    def test_bridge_toggle_outcomes_and_failures(self):
        for outcome in ('still_running', 'saved'):    # no_heartbeat 会往终端留一行，有它自己的测试
            with self.subTest(outcome=outcome), \
                    mock.patch('link.ops.set_bridge', return_value={'outcome': outcome}):
                self.assertEqual(self._write('/api/bridge/toggle', {'on': True}),
                                 (200, {'outcome': outcome}))
        for outcome in ('write_failed', 'stop_failed', 'spawn_failed'):
            why = '原因-' + outcome                      # 每轮换一句：同一个错终端只打一次
            with self.subTest(outcome=outcome), \
                    mock.patch('link.ops.set_bridge',
                               side_effect=ops.BridgeControlFailed(outcome, OSError(why))) as set_bridge, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(self._write('/api/bridge/toggle', {'on': True}), (500, {'error': outcome}))
            set_bridge.assert_called_once_with(self.server.store, True)
            self.assertIn(why, err.getvalue())            # 原始的错因在终端留了一行
        with mock.patch('link.ops.set_bridge', side_effect=ValueError('心跳坏了')), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self._write('/api/bridge/toggle', {'on': True}),
                             (500, {'error': '处理失败，稍后重试'}))
        self.assertIn('心跳坏了', err.getvalue())

    def test_bridge_toggle_refuses_bad_bodies_and_a_second_caller(self):
        raw = json.dumps({'on': True}).encode('utf-8')
        self.assertEqual(self._post('/api/bridge/toggle', raw)[0], 403)                          # 没有令牌
        self.assertEqual(self._post('/api/bridge/toggle', raw,
                                    {**self._json_headers(), 'Host': 'evil.example'})[0], 403)   # Host 不对
        for body, error in (({}, '参数不合法'), ({'on': 1}, '参数不合法'), ({'on': 'true'}, '参数不合法'),
                            ([True], '请求体不是 JSON 对象')):
            with self.subTest(body=body):
                self.assertEqual(self._write('/api/bridge/toggle', body), (400, {'error': error}))
        self.assertFalse((self.server.store.root / 'bridge.json').exists())     # 一次都没写
        self.assertTrue(self.server.start_lock.acquire(blocking=False))        # 别的窗口正占着启停锁
        try:
            with mock.patch('link.ops.set_bridge') as set_bridge:
                self.assertEqual(self._write('/api/bridge/toggle', {'on': True}), (409, {'error': 'starting'}))
            set_bridge.assert_not_called()
        finally:
            self.server.start_lock.release()
        with mock.patch('link.ops.set_bridge',
                        side_effect=ops.BridgeControlFailed('write_failed', OSError('x'))), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self._write('/api/bridge/toggle', {'on': True}), (500, {'error': 'write_failed'}))
        self.assertTrue(self.server.start_lock.acquire(blocking=False))        # 失败之后锁是放开的
        self.server.start_lock.release()

    def test_bridge_toggle_without_a_heartbeat_leaves_a_line(self):
        # 停下来了、没重新起来：回应照旧是 200 no_heartbeat，终端留一行、指到 log/router-stderr.log（照 /api/router/start 的先例）
        err = io.StringIO()
        with mock.patch('link.ops.set_bridge', return_value={'outcome': 'no_heartbeat'}), \
                contextlib.redirect_stderr(err):
            self.assertEqual(self._write('/api/bridge/toggle', {'on': True}), (200, {'outcome': 'no_heartbeat'}))
        self.assertEqual(err.getvalue().count('\n'), 1)
        self.assertIn('router-stderr.log', err.getvalue())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_ui._ServerTest -k bridge_toggle`
Expected: `Ran 4 tests … FAILED (failures=2, errors=6)`——分派表里没有这条路径，回的是 404：纯文本正文让 `_write` 的 `json.loads` 抛（subTest 各算一个），另一条的头一个断言是 404 ≠ 403。

- [ ] **Step 3: Implement**

`link/ui.py`：

1. `POST_ROUTES` 元组末尾加 `'/api/bridge/toggle'`。
2. `do_POST` 里那张 `{路径: 处理函数}` 分派表的末尾加 `'/api/bridge/toggle': self._bridge_toggle`。
3. 处理函数放在 `_read_json_body` 之后、`# ---- 六条写接口（第三期：页面的写操作，请求体都经 _read_json_body 读与解析）----` 这行注释之前。控制流（锁、两个 `except`、`finally`）是测试钉不全的部分，直接给出：

```python
    def _bridge_toggle(self) -> None:
        """POST /api/bridge/toggle：改 workbuddy 桥的开关，router 在线就停了再拉起（ops.set_bridge）。
        请求体恰好 {"on": true} 或 {"on": false}。回应是固定的一句（JSON）：请求体不是对象 400；on 不是布尔
        400 '参数不合法'；已有一次启停在途（start_lock 被占着）409，不再动 router；200 {'outcome': …}；
        中途失败 500 {'error': 'write_failed' | 'stop_failed' | 'spawn_failed'}（ops.BridgeControlFailed 说出
        在哪一步，原始的 OSError 经 report_state_error 在终端留一行）；其余任何异常 500 固定句，同其它写接口。
        no_heartbeat 也回应 200，但照 _router_start 的先例经 report_state_error 在终端留一行。
        start_lock 在 try/finally 里释放：失败也不留着。"""
        req, problem = self._read_json_body()
        if problem is not None:
            return
        on = req.get('on')
        if not isinstance(on, bool):
            self._json(400, {'error': '参数不合法'})
            return
        if not self.server.start_lock.acquire(blocking=False):
            self._json(409, {'error': 'starting'})
            return
        try:
            result = ops.set_bridge(self.server.store, on)
        except ops.BridgeControlFailed as e:
            self.server.report_state_error(e.exc)
            self._json(500, {'error': e.outcome})
            return
        except Exception as e:  # noqa: BLE001  接任何异常，同其它写接口（心跳文件坏了时 router_alive() 抛的不是 OSError）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        finally:
            self.server.start_lock.release()
        if result['outcome'] == 'no_heartbeat':
            # 照 _router_start 的先例：router 没重新起来也得让人在终端看见原因，且不重置 last_state_error
            self.server.report_state_error(
                RuntimeError('router 拉起后 %s 秒内没有写出心跳，原因看 log/router-stderr.log' % ops.START_WAIT))
            self._json(200, {'outcome': result['outcome']})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'outcome': result['outcome']})
```

4. `link/ui.py` 里逐条数路由、列快照字段的说明跟着同步（执行时补，排计划时漏了）：模块说明的五处（题头括号里的"九条 POST"改十条；写动作那段补一句桥的开关；快照字段表补 `bridge` 一项与一句"桥的两个服务身份不进 departments 与 groups"；http 那段"POST 有九条""九条都回 200""启动接口另有一把锁"三句）、`_Handler` 类说明（十三个请求、十条 POST、七个收 JSON 请求体的写接口）、`POST_ROUTES` 上方的注释、`_read_json_body` 与 `report_state_error` 的文档串。这些说明是逐条数出来的，加了第十条路由与 `bridge` 段之后原文就不对了。

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest tests.test_ui._ServerTest`
Expected: `Ran 53 tests … OK`

- [ ] **Step 5: Commit**

```bash
git add link/ui.py tests/test_ui.py
git commit -m "feat(ui5): POST /api/bridge/toggle——改桥的开关，防线照既有写接口"
```

---

### Task 5: 三页签＋工作流页

**Files:**
- Create: `tests/uichrome.py`（无头 Chrome 夹具）
- Create: `tests/test_ui_page.py`（页面行为测试；本任务只放第一个类）
- Modify: `link/static/index.html`
- Test: `tests/test_ui.py`（`TestPage` 两处）

**Interfaces:**
- Consumes: 快照既有的 `groups[]`（`id`、`members`、`wires[{from, to}]`、`messages[]`、`truncated`）、`departments[].agents[]` 的 `groups`（这个 agent 所在群的编号列表，没接线是 `[]`）、`now`；页面既有的 `el`、`setText`、`showList`、`markPicked`、`syncList`、`clearList`、`showEmpty`、`buildForm`、`allAgents`、`previewOf`、`daysAgo`、`buildMessage`、`clock`。
- Produces（页面契约，Task 6、7 接着用）：页签 `#tab-contacts`／`#tab-workflow`／`#tab-bridge`；左栏列表 `#contacts`／`#flows`、底部按钮 `#new-flow`；右栏 `#pane-workflow`（`#flow-title`、`#flow-area`、`#flow-truncated`、`#flow-messages`、`#flow-canvas`）；`view` 的三个取值 `'contacts'`／`'workflow'`／`'bridge'`；`picked.workflow`（选中的工作流编号）；函数 `visibleMessages(messages)`、`flowEntries()`、`renderFlows()`、`renderFlowDetail()`；状态变量 `HIDDEN_KINDS`；`switchView(name)`。

- [ ] **Step 1: Write the failing tests**

新建 `tests/uichrome.py`：

```python
"""界面页面行为测试共用的无头 Chrome 夹具：类级起一个带调试端口的无头 Chrome（一个临时
profile），每条用例自己起一个界面服务（临时数据根＋随机端口），把 Chrome 里那个标签导航到
带令牌的地址，再经 CDP 在页面里执行 JS 读 DOM、点按钮。找不到 Chrome 的机器上整个用例类
skip。只依赖标准库与 link.wbcdp（find_page／CDPPage）；复用 tests.wbchrome 的找 Chrome、
拿空闲端口两样。不起 ui.run——它会打开操作者的默认浏览器。"""
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from link import ui, wbcdp
from link.store import Store
from tests.wbchrome import CHROME, free_port, http_get

TOKEN = 'tok-page'
READY = "!document.getElementById('list').hidden"   # 取到第一份快照后左栏才显示


@unittest.skipUnless(CHROME, '本机找不到 Chrome，跳过页面行为测试')
class UiChromeCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.user_data_dir = tempfile.mkdtemp(prefix='link-ui-chrome-')
        cls.chrome = subprocess.Popen([
            CHROME, '--headless=new',
            '--remote-debugging-port=%d' % cls.port,
            '--user-data-dir=%s' % cls.user_data_dir,
            '--remote-allow-origins=*',
            '--no-first-run', '--no-default-browser-check',
            'about:blank',
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(cls._stop_chrome)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                http_get('http://127.0.0.1:%d/json/version' % cls.port)
                return
            except OSError:
                time.sleep(0.2)
        raise unittest.SkipTest('无头 Chrome 调试端口 10 秒内没起来')

    @classmethod
    def _stop_chrome(cls):
        if cls.chrome.poll() is None:
            cls.chrome.terminate()
        try:
            cls.chrome.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.chrome.kill()
            cls.chrome.wait(timeout=10)
        shutil.rmtree(cls.user_data_dir, ignore_errors=True)

    def start_ui(self):
        """起界面服务：临时数据根、随机端口。self.store 是它的 Store，测试往里造数据。"""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.server = ui.make_server(self._tmp.name, token=TOKEN, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def open_ui(self):
        """把 Chrome 的标签导航到界面地址，等第一份快照上屏。之后用 self.js 取 DOM、self.click 点。"""
        self.page = wbcdp.CDPPage(wbcdp.find_page(self.port, '', timeout=10.0), timeout=10.0)
        self.addCleanup(self.page.close)
        self.page.send('Page.navigate', {'url': self.server.url})
        self.wait(READY)

    def js(self, expr):
        return self.page.evaluate(expr)

    def texts(self, selector):
        """页面里一组元素的文字。"""
        return self.js('[...document.querySelectorAll(%s)].map((n) => n.textContent)' % json.dumps(selector))

    def click(self, selector):
        """点页面里的一个元素（按 id 或选择器）。"""
        self.page.evaluate('document.querySelector(%s).click()' % json.dumps(selector))

    def wait(self, cond, timeout=10.0):
        """等页面里的 JS 表达式为真；导航换执行上下文的窗口期会抛 CDPError，稍后重试。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.page.evaluate(cond):
                    return
            except wbcdp.CDPError:
                pass
            time.sleep(0.1)
        raise AssertionError('页面没在 %s 秒内满足：%s' % (timeout, cond))
```

新建 `tests/test_ui_page.py`（本任务只到 `TestWorkflowView` 为止；Task 6、7 往后追加类）：

```python
"""页面行为测试（第五期）：起真的界面服务，在无头 Chrome 里点页签、读 DOM、往收件箱里放消息——
单文件页面里的逻辑没有别的办法验。一条用例验一处行为；断言只对着页面契约里的 id 与 class。"""
import json
import time

from link import bridge
from link.ported import now, read_json, write_json
from tests.uichrome import UiChromeCase
from tests.wbchrome import free_port


def msg(mid, sender, body, ts, **extra):
    m = {'id': mid, 'from': sender, 'body': body, 'ts': ts}
    m.update(extra)
    return m


class TestWorkflowView(UiChromeCase):
    """工作流页：左列表、中会话记录；link 的欢迎信与通知不显示。"""

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '验收提问方', project='aspice')
        self.store.register('C', 'sid-C', 'local', '验收回答方')
        self.store.register('L', 'sid-L', 'local', '还没接线')
        self.store.add_edge('A', 'C')

    def open_workflow(self):
        self.open_ui()
        self.click('#tab-workflow')
        self.wait("document.querySelectorAll('#flows .row').length === 2")
        self.js("document.querySelector('#flows .row').click()")
        self.wait("!document.getElementById('pane-workflow').hidden")

    def test_rows_are_wired_groups_then_lone_agents(self):
        self.open_ui()
        self.assertEqual(self.js("document.getElementById('tab-workflow').textContent"), '工作流')
        self.assertEqual(self.js("document.getElementById('tab-bridge').textContent"), '桥接')
        self.click('#tab-workflow')
        self.wait("document.querySelectorAll('#flows .row').length === 2")
        self.assertEqual(self.js("document.getElementById('tab-workflow').getAttribute('aria-pressed')"), 'true')
        self.assertEqual(self.texts('#flows .row .row-name'), ['A、C', 'L'])          # 接着线的在前，没接线的跟在后面
        self.assertEqual(self.texts('#flows .row .row-line:last-child .row-sub'), ['还没有消息', '未接线'])
        self.assertIn('新建工作流', self.js("document.getElementById('new-flow').textContent"))
        self.js("document.querySelectorAll('#flows .row')[1].click()")                  # 一个人的工作流
        self.wait("!document.getElementById('pane-workflow').hidden")
        self.assertEqual(self.js("document.getElementById('flow-title').textContent"), 'L 未接线')
        self.assertEqual(self.texts('#flow-messages .msg'), [])                         # 没接线就没有会话记录

    def test_link_notices_are_hidden_and_the_rest_stays(self):
        self.store.deliver('C', msg('w1', 'link', '', 90.0, kind='welcome'))
        self.store.deliver('C', msg('m1', 'A', '现在几点？', 100.0))
        self.store.deliver('A', msg('b1', 'link', '退回：没接线', 101.0, kind='bounce'))
        self.store.deliver('C', msg('n1', 'link', '你的通道现在是：双向', 102.0, kind='notice'))   # 最新的一条，但不显示
        self.open_workflow()
        shown = self.texts('#flow-messages .msg')
        self.assertEqual(len(shown), 2)                      # 欢迎信、通道通知不显示；话和退回显示
        self.assertIn('现在几点？', shown[0])
        self.assertTrue(shown[1].startswith('系统消息（发给 A）：退回：没接线'))   # 消息没送到的线索，留着
        self.assertEqual(self.js("document.getElementById('flow-title').textContent"), 'A、C')
        # 列表的预览取最后一条会显示的消息——比退回还新的通道通知不算数
        self.assertEqual(self.js("document.querySelector('#flows .row .row-line:last-child .row-sub').textContent"), '退回：没接线')
        self.click('#tab-contacts')
        self.wait("document.getElementById('flows').hidden && document.getElementById('new-flow').hidden")   # 回通讯录：列表与按钮收起
        # “话题”小标题是桥接页专属的：回到通讯录要跟着收起
        self.assertTrue(self.js("document.getElementById('topics-title').hidden"))
```

`tests/test_ui.py` 的 `TestPage`：`test_page_has_the_write_forms_and_double_confirm` 开头两行换成

```python
        # 三张表单的入口文案：部门块上的"添加成员"、通讯录底部的"新建部门"、工作流页的"新建工作流"
        for needle in ('添加成员', '新建部门', '新建工作流', '手填', '自动', '仓库代言人',
                       '名字=说明', '这会把这些成员并成一个', '删除'):
```

并在 `def test_page_modal_enter_leaves_buttons_alone` 之前插入：

```python
    def test_page_has_three_tabs_and_a_workflow_view(self):
        # 第五期：页签三个（通讯录｜工作流｜桥接）；群聊那一节改名工作流——列表 #flows、右栏 #pane-workflow；
        # 会话记录只滤掉 link 的欢迎信与通知（bounce／rejection／代答照旧显示）
        for needle in ('id="tab-contacts"', 'id="tab-workflow"', 'id="tab-bridge"', '>工作流</button>', '>桥接</button>',
                       'id="flows"', 'id="pane-workflow"', 'id="flow-messages"', 'id="flow-canvas"',
                       "HIDDEN_KINDS = new Set(['welcome', 'notice'])", 'function visibleMessages(',
                       'function flowEntries(', 'function renderFlows(', 'function renderFlowDetail(',
                       '两两互接成一个工作流；已在工作流里的成员会一起并进来', '建工作流至少要两名成员',
                       ' 人工作流：', '所在的工作流：', '更早的消息没有显示'):
            self.assertIn(needle, self.html, msg=needle)
        for gone in ('群聊', 'tab-groups', 'pane-group', 'new-group', 'group-messages'):
            self.assertNotIn(gone, self.html, msg=gone)       # 改名要改干净：页面上不再有"群聊"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m unittest tests.test_ui_page.TestWorkflowView tests.test_ui.TestPage`
Expected: 页面两条 ERROR（`#tab-workflow` 还不存在，`querySelector` 取到 null、`.click()` 抛 TypeError）；`TestPage` 新增的一条与改钉的那条 FAIL（`'新建工作流' not found`）。

- [ ] **Step 3: Implement——页面骨架（每处锚点在文件里恰好出现一次）**

`link/static/index.html`：

1. 页签：`<button type="button" id="tab-groups" class="tab" aria-pressed="false">群聊</button>` 换成两枚：

```html
    <button type="button" id="tab-workflow" class="tab" aria-pressed="false">工作流</button>
    <button type="button" id="tab-bridge" class="tab" aria-pressed="false">桥接</button>
```

2. 左栏：`<div id="groups"></div>` 换成 `<div id="flows" hidden></div>`；`<button type="button" id="new-group" class="foot-add" hidden>＋ 新建群聊</button>` 换成 `<button type="button" id="new-flow" class="foot-add" hidden>＋ 新建工作流</button>`。
3. agent 详情：`<dt>所在的群：</dt>` 改 `<dt>所在的工作流：</dt>`（`dd` 仍是 `agent-groups`）。
4. `<div id="pane-group" class="group" hidden>` 整块（到它的 `</div>` 收尾，共 13 行）换成：

```html
    <div id="pane-workflow" class="flow" hidden>
      <div class="flow-main">
        <h2 id="flow-title"></h2>
        <div id="flow-area" class="msgs">
          <div id="flow-truncated" class="truncated" hidden>更早的消息没有显示</div>
          <div id="flow-messages"></div>
        </div>
      </div>
      <aside class="flow-side">
        <div class="side-title">排布</div>
        <div id="flow-canvas"></div>
      </aside>
    </div>
```

5. 样式：`/* ---- 右栏：群聊 ---- */` 起、`.perm li { min-width: 0; overflow-wrap: anywhere; }` 止的 10 行换成下面的 9 行（`.msgs`、`.truncated`、`.msg…` 各行原样留着，会话记录还用它们）：

```css
/* ---- 右栏：工作流（左会话记录、右排布） ---- */
.flow { flex: 1; display: flex; min-height: 0; }
.flow-main { flex: 1; min-width: 0; display: flex; flex-direction: column; min-height: 0; }
.flow-main h2 { flex: none; margin: 0; padding: 14px 24px 12px; border-bottom: 1px solid var(--line); font-size: 18px; overflow-wrap: anywhere; }
.flow-side { flex: none; width: 400px; display: flex; flex-direction: column; min-height: 0; border-left: 1px solid var(--line); }
.side-title { padding: 14px 24px 0; font-size: 12px; color: var(--muted); }
#flow-canvas { flex: 1; min-height: 0; }
#flow-canvas svg { display: block; width: 100%; height: 100%; }
.muted-tag { margin-left: 6px; padding: 0 6px; border-radius: 3px; background: #ececec; color: var(--muted); font-size: 11px; font-weight: normal; }
```

- [ ] **Step 4: Implement——脚本（定点替换与一节重写）**

6. 常量与状态：`const REQ_STATE = …` 之后加 `const HIDDEN_KINDS = new Set(['welcome', 'notice']);`（带注释：link 的欢迎信、通道与能力通知，会话记录里不显示）；`let view = 'contacts';` 与 `const picked = { contacts: null, groups: null };` 两行换成：

```js
let view = 'contacts';                                        // 当前页签：通讯录 / 工作流 / 桥接
const picked = { contacts: null, workflow: null, bridge: null };  // 三个页签各自选中的项：agent 名 / 工作流编号 / 话题编号
```

7. 元素引用：`const listEl = $('list'), noteEl = $('list-note'), contactsEl = $('contacts'), groupsEl = $('groups');` 起、`const groupAreaEl = $('group-area'), truncatedEl = $('group-truncated'), groupMsgsEl = $('group-messages');` 止的四行换成：

```js
const listEl = $('list'), noteEl = $('list-note'), contactsEl = $('contacts'), flowsEl = $('flows');
const emptyEl = $('pane-empty'), agentPaneEl = $('pane-agent'), workflowPaneEl = $('pane-workflow');
const flowTitleEl = $('flow-title'), flowAreaEl = $('flow-area'), truncatedEl = $('flow-truncated'), flowMsgsEl = $('flow-messages');
const flowCanvasEl = $('flow-canvas');
```

`const newDeptEl = $('new-dept'), newGroupEl = $('new-group'), opsEl = $('ops'), opsRowsEl = $('ops-rows');` 里的 `newGroupEl = $('new-group')` 改 `newFlowEl = $('new-flow')`。
8. `showPane(which)`：加一行 `workflowPaneEl.hidden = which !== 'workflow';`，注释改"右栏四种内容只显示一种：一句提示、agent 详情、工作流、桥接"。
9. `render()`：`if (view === 'contacts') renderContacts(); else renderGroups();` 换成 `if (view === 'contacts') renderContacts(); else if (view === 'workflow') renderFlows();`（Task 7 再补桥接的分支）。
10. `renderContacts()` 开头的 `groupsEl.hidden = true; newGroupEl.hidden = true;` 换成 `flowsEl.hidden = true; newFlowEl.hidden = true;`。
11. `renderAgentDetail()` 末尾：`const groups = agent.groups…` 两行换成 `const flows = agent.groups.map((id) => id.split(',').join('、')); setText($('agent-groups'), flows.length ? flows.join('、') : '未接线');`。
12. 一节重写：从 `// ================= 群聊 =================` 这行起、到 `// ================= 弹层表单与写操作 =================` 之前整节换成"工作流"一节。`previewOf`、`daysAgo`、`buildMessage` 三个函数原样搬过去（注释里的"群聊"改"工作流"）；`buildGroupRow`、`wiresOf`、`renderGroups`、`renderGroupDetail` 删掉；换成：

| 函数 | 决定 |
|---|---|
| `visibleMessages(messages)` | `messages.filter((m) => !(m.from === 'link' && HIDDEN_KINDS.has(m.kind)))`——只滤欢迎信与 `notice`；`bounce`、`rejection`、link 的代答照旧显示 |
| `flowEntries()` | 先 `state.groups` 逐个映射成 `{id, members, wires, messages, truncated, lone: false}`；再 `allAgents()` 里 `groups.length === 0` 的按名字升序（`a.name < b.name ? -1 : 1`）追加 `{id: a.name, members: [a.name], wires: [], messages: [], truncated: false, lone: true}` |
| `buildFlowRow(entry, preview, when)` | 与原 `buildGroupRow` 同形：`row.dataset.pick = entry.id`，第一行 `row-name` 成员用"、"连接＋右端 `row-sub` 时间，第二行 `row-sub` 预览 |
| `renderFlows()` | 隐藏 `#contacts`、`#new-dept`、`#ops`，显示 `#new-flow`（各一行，注释沿用"进行中的操作横带挂在通讯录底部"）；每行先 `visibleMessages` 再取最后一条：有 → `previewOf(last.body)`、`daysAgo(state.now - last.ts)`；没有 → 接着线的写 `'还没有消息'`、没接线的写 `'未接线'`、`when` 为 `''`；行的键与重画判据是 `[entry.id, JSON.stringify([entry.members, preview, when])]`；`showList(flowsEl, rows, '还没有工作流')`；`markPicked(flowsEl, picked.workflow)`；末尾 `renderFlowDetail()` |
| `renderFlowDetail()` | `flowEntries().find((e) => e.id === picked.workflow)` 找不到 → `showEmpty('点左边的一个工作流，看会话记录和排布')`；找到 → `showPane('workflow')`；标题：`textContent = ''` 后 `append(entry.members.join('、'))`，`lone` 时再 `append(' ', el('span', 'muted-tag', '未接线'))`；换了一个工作流（`workflowPaneEl.dataset.flow !== entry.id`）时 `clearList(flowMsgsEl)` 并记下编号；`truncatedEl.hidden = !entry.truncated`；消息区沿用原来 `renderGroupDetail` 的贴底规则（`stick = switched \|\| 距底不到 16 像素`），`syncList` 的行是 `visibleMessages(entry.messages)` 各一条 `buildMessage(m)`；Task 6 在末尾加一行 `renderDiagram(entry, shown)` |

13. 建工作流表单（原 `openGroupForm`，函数名改 `openFlowForm`，`POST /api/group/create` 与逻辑一字不改）的文案：标题 `'新建工作流'`、副题 `'两两互接成一个工作流；已在工作流里的成员会一起并进来'`、提交键 `'建工作流'`、不足两人的报错 `'建工作流至少要两名成员'`、合并预告 `'这会把这些成员并成一个 ' + merged.size + ' 人工作流：' + …`。该节与小标题里的"群聊""并群"字样一并改掉（`TestPage` 断言全文不再有"群聊"）。
14. `switchView(name)`：三枚页签的 `aria-pressed` 各一行（`tab-bridge` 那行现在恒为 `false`，Task 7 接上监听器）。监听器：`$('tab-groups')…` 换成 `$('tab-workflow').addEventListener('click', () => switchView('workflow'));`，`newGroupEl` → `newFlowEl`、`openGroupForm` → `openFlowForm`。列表点击映射 `[[contactsEl, 'contacts'], [groupsEl, 'groups']]` 换成 `[[contactsEl, 'contacts'], [flowsEl, 'workflow']]`。`markPicked`、`request()` 两处的注释里"群号""群"改"工作流编号""工作流"。

- [ ] **Step 5: Run tests to verify they pass**

Run: `python -m unittest tests.test_ui_page.TestWorkflowView tests.test_ui.TestPage`
Expected: `Ran 15 tests … OK`（Chrome 类级启动后两条用例约 3 秒）。

- [ ] **Step 6: Commit**

```bash
git add link/static/index.html tests/uichrome.py tests/test_ui_page.py tests/test_ui.py
git commit -m "feat(ui5): 页签变三个，群聊页改成工作流页——会话记录不再显示 link 的欢迎信与通知；无头 Chrome 页面行为测试夹具"
```

---

### Task 6: 排布图与箭头亮灭

**Files:**
- Modify: `link/static/index.html`（样式；常量；工作流一节之后加排布图一小节；`renderFlowDetail` 末尾加一行）
- Test: `tests/test_ui_page.py`（追加 `TestDiagram`）、`tests/test_ui.py`（`TestPage` 一条）

**Interfaces:**
- Consumes: Task 5 的 `flowEntries()`／`renderFlowDetail()` 的 `entry`、`shown`；`el` 之外的页面工具这里都用不上（SVG 要 `createElementNS`）。
- Produces（页面契约）：`#flow-canvas` 里的 `<svg viewBox="0 0 400 260">`；箭头 `<g class="dg-arrow" data-from data-to data-x1 data-y1 data-x2 data-y2 data-sx data-sy>`（内有 `path.dg-line`、`path.dg-head`），状态靠 class `lit`／`trail`（都没有＝没用过）；框 `<g class="dg-box" data-name>`（内有 `rect`、`title`、`text.dg-name`、可选 `text.dg-sub`），收件方亮起时加 class `on`；圆点 `circle.dg-packet`；常量 `LIT_MS = 3000`、`FRESH_S = 10`、`DG = { W: 400, H: 260, BW: 110, BH: 54, GAP: 9, RADIUS: 100 }`；函数 `diagramLayout`、`arrowKey`、`arrowEnds`、`wireShift`、`buildDiagram`、`renderDiagram`、`trailKeys`、`applyArrowStates`、`lightArrow`、`forgetDiagram`。

- [ ] **Step 1: Write the failing tests**

`tests/test_ui_page.py` 末尾追加：

```python
class TestDiagram(UiChromeCase):
    """排布图：框与箭头，新消息点亮它经过的箭头，3 秒后暗成留痕。"""

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '', project='aspice')
        self.store.register('C', 'sid-C', 'local', '')
        self.store.add_edge('A', 'C')
        self.open_ui()
        self.click('#tab-workflow')
        self.js("document.querySelector('#flows .row').click()")
        self.wait("document.querySelectorAll('#flow-canvas .dg-arrow').length === 2")

    def arrow(self, a, b):
        return self.js('document.querySelector(\'#flow-canvas .dg-arrow[data-from="%s"][data-to="%s"]\').getAttribute(\'class\')'
                       % (a, b))

    def end(self, a, b, key):
        """一根箭头记在自己身上的端点坐标（dataset 里的 x1／y1／x2／y2）。"""
        return self.js('document.querySelector(\'#flow-canvas .dg-arrow[data-from="%s"][data-to="%s"]\').dataset.%s'
                       % (a, b, key))

    def box_corner(self, name):
        """一个框左上角的坐标（取整）：摆法对着它验。"""
        return (self.js('Math.round(+document.querySelector(\'#flow-canvas .dg-box[data-name="%s"] rect\').getAttribute(\'x\'))' % name),
                self.js('Math.round(+document.querySelector(\'#flow-canvas .dg-box[data-name="%s"] rect\').getAttribute(\'y\'))' % name))

    def test_boxes_carry_name_and_project_and_each_direction_is_an_arrow(self):
        self.assertEqual(self.texts('#flow-canvas .dg-box .dg-name'), ['A', 'C'])
        self.assertEqual(self.js("document.querySelector('#flow-canvas .dg-box[data-name=\"A\"] .dg-sub').textContent"), 'aspice')
        self.assertEqual(self.js("document.querySelector('#flow-canvas .dg-box[data-name=\"C\"] .dg-sub')"), None)   # 没有项目就不写
        self.assertEqual(self.js("document.querySelector('#flow-canvas .dg-box[data-name=\"A\"] title').textContent"), 'A')
        self.assertEqual((self.arrow('A', 'C'), self.arrow('C', 'A')), ('dg-arrow', 'dg-arrow'))   # 还没有消息：都没用过

    def test_two_members_stand_left_and_right_with_two_parallel_arrows(self):
        # 两个框左右各一（名字小的在左，框心相距 200）；两个方向并行的两根让开 9 像素，名字小的那根在上；
        # 箭头从框边出发、到对面框边前停（给箭头尖留地方）
        self.assertEqual((self.box_corner('A'), self.box_corner('C')), ((45, 103), (245, 103)))
        self.assertEqual((self.end('A', 'C', 'y1'), self.end('C', 'A', 'y1')), ('125.5', '134.5'))
        self.assertEqual((self.end('A', 'C', 'sx'), self.end('A', 'C', 'sy'), self.end('C', 'A', 'sy')), ('0', '-4.5', '4.5'))
        self.assertEqual((self.end('A', 'C', 'x1'), self.end('A', 'C', 'x2')), ('161', '231'))

    def test_a_lone_agent_is_one_box_in_the_middle(self):
        self.store.register('L', 'sid-L', 'local', '')
        self.wait("document.querySelectorAll('#flows .row').length === 2")
        self.js("document.querySelectorAll('#flows .row')[1].click()")
        self.wait("document.querySelectorAll('#flow-canvas .dg-box').length === 1")
        self.assertEqual(self.box_corner('L'), (145, 103))                  # 画布 400×260 的正中
        self.assertEqual(self.js("document.querySelectorAll('#flow-canvas .dg-arrow').length"), 0)

    def test_three_members_stand_on_a_circle_from_the_top(self):
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('A', 'B')
        self.store.add_edge('B', 'C')                                      # A、B、C 两两互接：一个三人工作流
        self.wait("document.querySelector('#flows .row .row-name').textContent === 'A、B、C'")
        self.js("document.querySelector('#flows .row').click()")
        self.wait("document.querySelectorAll('#flow-canvas .dg-arrow').length === 6")
        # 按名字排序，从正上方起顺时针围一圈（半径 100）：A 在顶上，B 在右下，C 在左下
        self.assertEqual({n: self.box_corner(n) for n in 'ABC'}, {'A': (145, 3), 'B': (232, 153), 'C': (58, 153)})
        # A、C 这一对竖着排（名字小的在上）：名字小的那根让到左边，另一根让到右边
        self.assertEqual((self.end('A', 'C', 'sx'), self.end('C', 'A', 'sx'), self.end('A', 'C', 'sy')), ('-4.5', '4.5', '0'))

    def test_a_new_message_lights_its_arrow_then_leaves_a_trail(self):
        self.store.deliver('C', msg('m1', 'A', '现在几点？', now()))
        self.wait("document.querySelector('#flow-canvas .dg-arrow[data-from=\"A\"][data-to=\"C\"]').getAttribute('class').includes('lit')")
        self.assertEqual(self.arrow('C', 'A'), 'dg-arrow')                  # 反方向没亮、也没留痕
        self.wait("document.querySelector('#flow-canvas .dg-arrow[data-from=\"A\"][data-to=\"C\"]').getAttribute('class') === 'dg-arrow trail'",
                  timeout=8)
        self.store.deliver('A', msg('a1', 'C', '10 点', now()))
        self.wait("document.querySelector('#flow-canvas .dg-arrow[data-from=\"C\"][data-to=\"A\"]').getAttribute('class').includes('lit')")
        self.assertEqual(self.arrow('A', 'C'), 'dg-arrow trail')           # 第一根已经暗成留痕，不受第二根影响

    def test_stale_and_link_messages_light_nothing(self):
        self.store.deliver('C', msg('old', 'A', '很久以前的话', now() - 60))        # 10 秒前的：只留痕，不闪
        self.wait("document.getElementById('flow-messages').textContent.includes('很久以前')")
        self.assertEqual(self.arrow('A', 'C'), 'dg-arrow trail')
        self.store.deliver('A', msg('n2', 'link', '能力已更新', now(), kind='notice'))   # link 的通知：不点亮任何箭头
        self.store.deliver('A', msg('b2', 'link', '退回：没接线', now(), kind='bounce'))
        self.wait("document.getElementById('flow-messages').textContent.includes('退回')")
        self.assertEqual((self.arrow('A', 'C'), self.arrow('C', 'A')), ('dg-arrow trail', 'dg-arrow'))

    def test_a_one_way_wire_draws_one_arrow(self):
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('A', 'B', one_way=True)                        # A → B，单向；B 并进了 A、C 的工作流
        self.wait("document.querySelector('#flows .row .row-name').textContent === 'A、B、C'")
        self.wait("document.getElementById('pane-workflow').hidden")       # 原来选中的编号没了：右栏回到提示，不替人选别的
        self.js("document.querySelector('#flows .row').click()")           # 重新选中并出来的这个
        self.wait("document.querySelectorAll('#flow-canvas .dg-arrow').length === 3")
        self.assertEqual(self.js("document.querySelector('#flow-canvas .dg-arrow[data-from=\"B\"][data-to=\"A\"]')"), None)
        self.assertEqual(self.js("document.querySelectorAll('#flow-canvas .dg-box').length"), 3)
```

`tests/test_ui.py` 的 `TestPage`、`def test_page_modal_enter_leaves_buttons_alone` 之前插入：

```python
    def test_page_draws_the_diagram_with_three_arrow_states(self):
        # 第五期：排布图是页面里现画的 SVG（createElementNS，不拼 HTML）；箭头三种样子由 class 切换；
        # 亮 3 秒、只给 10 秒内的新消息——两个常数钉在这里，验收的"3 秒后暗成留痕"对着它
        for needle in ('createElementNS(SVG_NS, tag)', 'dg-arrow', 'dg-box', 'dg-packet', '.dg-arrow.lit', '.dg-arrow.trail',
                       'LIT_MS = 3000', 'FRESH_S = 10', 'function diagramLayout(', 'function arrowEnds(',
                       'function buildDiagram(', 'function wireShift(', 'function trailKeys(', 'function lightArrow(',
                       'function applyArrowStates(',
                       "m.from === 'link' || state.now - m.ts >= FRESH_S"):
            self.assertIn(needle, self.html, msg=needle)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m unittest tests.test_ui_page.TestDiagram tests.test_ui.TestPage`
Expected: `Ran 21 tests … FAILED (failures=8)`——页面七条全 FAIL（`setUp` 等两根箭头 10 秒等不到，每条约 10 秒；`wait` 超时抛的是 AssertionError，unittest 记成 FAIL 不是 ERROR）；`TestPage` 新增的一条 FAIL。

- [ ] **Step 3: Implement**

`link/static/index.html`：

1. 常量（`HIDDEN_KINDS` 之后）：

```js
const LIT_MS = 3000;         // 排布图上一根箭头亮多久
const FRESH_S = 10;          // 发出不到这么多秒的新消息才让箭头亮（标签页在后台时积下的不闪）
const DG = { W: 400, H: 260, BW: 110, BH: 54, GAP: 9, RADIUS: 100 };   // 排布图：画布、框、两根并行箭头的间距、三个以上成员围成的圈的半径
```

2. 样式（`.muted-tag` 那行之后）：

```css
/* 排布图：一个成员一个框，一根接线一根箭头。箭头三种样子——没用过（浅灰）、留痕（中灰）、亮起（绿、加粗、带辉光） */
.dg-box rect { fill: #fafafa; stroke: #bdbdbd; stroke-width: 1.5; }
.dg-box.on rect { stroke: var(--green); stroke-width: 2.5; }
.dg-name { fill: var(--text); font-size: 13px; font-weight: 600; text-anchor: middle; }
.dg-sub { fill: var(--muted); font-size: 11px; text-anchor: middle; }
.dg-line { fill: none; stroke: #d9d9d9; stroke-width: 2; stroke-linecap: round; }
.dg-head { fill: #d9d9d9; }
.dg-arrow.trail .dg-line { stroke: #909090; }
.dg-arrow.trail .dg-head { fill: #909090; }
.dg-arrow.lit .dg-line { stroke: var(--green); stroke-width: 3.5; filter: drop-shadow(0 0 3px rgba(7, 193, 96, 0.9)); }
.dg-arrow.lit .dg-head { fill: var(--green); filter: drop-shadow(0 0 3px rgba(7, 193, 96, 0.9)); }
.dg-packet { fill: var(--green); }
```

3. 工作流一节之后加"排布图"一小节。**几何**——两头停在框边上、并行的两根各让开 9 像素，这部分签名与测试定不下来，直接给出：

```js
// 框心：一个居中；两个左右各一（名字小的在左）；三个及以上按名字排序、从正上方起顺时针围一圈
function diagramLayout(members) {
  const cx = DG.W / 2, cy = DG.H / 2;
  if (members.length === 1) return [{ name: members[0], x: cx, y: cy }];
  if (members.length === 2) return [{ name: members[0], x: cx - 100, y: cy }, { name: members[1], x: cx + 100, y: cy }];
  return members.map((name, i) => {
    const angle = -Math.PI / 2 + i * 2 * Math.PI / members.length;
    return { name: name, x: cx + DG.RADIUS * Math.cos(angle), y: cy + DG.RADIUS * Math.sin(angle) };
  });
}

const arrowKey = (from, to) => from + '>' + to;

// 一根箭头的两个端点：从 from 的框边出发，到 to 的框边前停（给箭头尖留地方）；shift 是并行时让开的位移
function arrowEnds(boxes, from, to, shift) {
  const a = boxes.get(from), b = boxes.get(to);
  let dx = b.x - a.x, dy = b.y - a.y;
  const len = Math.hypot(dx, dy) || 1;
  dx /= len;
  dy /= len;
  const edge = () => Math.min(DG.BW / 2 / Math.abs(dx || 1e-9), DG.BH / 2 / Math.abs(dy || 1e-9));   // 框心到框边
  const start = edge() + 6, stop = edge() + 14;
  return { x1: a.x + dx * start + shift.x, y1: a.y + dy * start + shift.y,
           x2: b.x - dx * stop + shift.x, y2: b.y - dy * stop + shift.y };
}

// 这根箭头要让开多少：对面没有反向的接线就不让。有的话两根各让开半个间距（合起来正好 DG.GAP）——
// 这一对横着排（名字小的在左）时名字小的那根在上，竖着排（名字小的在上）时名字小的那根在左。
// 位移按这一对的摆法定、不按每根箭头自己的方向定：反向那根的法线也是反的，照法线让会把两根推到同一条线上
function wireShift(entry, boxes, from, to) {
  if (!entry.wires.some((w) => w.from === to && w.to === from)) return { x: 0, y: 0 };
  const a = boxes.get(from), b = boxes.get(to);
  const half = from < to ? -DG.GAP / 2 : DG.GAP / 2;
  return Math.abs(b.x - a.x) >= Math.abs(b.y - a.y) ? { x: 0, y: half } : { x: half, y: 0 };
}
```

**画图与亮灭**——各函数的约定：

| 函数 | 决定 |
|---|---|
| `svgEl(tag, className)` | `document.createElementNS('http://www.w3.org/2000/svg', tag)`，有 class 就 `setAttribute('class', …)`——SVG 元素的 `className` 不是字符串，别用 `.className =` |
| `shortName(name)` | `Array.from(name)` 超过 12 个字 → 前 11 个＋`'…'`；否则原文 |
| `buildDiagram(entry) -> { arrows: Map<key, g>, boxes: Map<name, g>, svg }` | 先 `flowCanvasEl.textContent = ''`；建 `<svg viewBox="0 0 400 260">`；`positions = diagramLayout(entry.members)`，`boxes = new Map(positions.map((p) => [p.name, p]))`；每条 `wires` 一根箭头：`shift = wireShift(...)`、`e = arrowEnds(...)`，`dataset` 记 `from`／`to`／`x1`／`y1`／`x2`／`y2`／`sx`／`sy`；`path.dg-line` 的 `d` 是 `'M x1 y1 L x2 y2'`；`path.dg-head` 是尖在 `(x2, y2)`、长 10、半宽 5 的三角（沿单位向量 `u` 与法向 `(−uy, ux)` 算三个顶点、`Z` 收口）；每个成员一个框：`rect` 的 `x`／`y` 是框心减半个宽高，`width`／`height` 取 `DG.BW`／`DG.BH`、`rx` 8；`<title>` 是全名；`text.dg-name` 在框心（有项目时 `y − 3`，没有时 `y + 5`）；项目（`allAgents().find((a) => a.name === p.name).project`）有值时再一个 `text.dg-sub`（`y + 15`），文字都过 `shortName`；**箭头先 `append`、框后 `append`**（框压在箭头上）；最后把 `svg` 放进 `#flow-canvas` |
| 状态 | `let diagram = null`（画着的图，另挂 `sig`、`entry`、`shown`）、`let seenIds = null`、`const litUntil = new Map()`（箭头编号 → 亮到什么时候，浏览器时钟毫秒） |
| `renderDiagram(entry, shown)` | `sig = JSON.stringify([entry.id, entry.members, entry.wires])`；图不在或 `sig` 变了 → `diagram = Object.assign({ sig }, buildDiagram(entry))` 且 `seenIds = null`（刚换到这个工作流：只摆留痕、不闪）；记下 `diagram.entry`／`diagram.shown`；`seenIds` 不是 `null` 时，对 `shown` 里每条新编号、`m.from !== 'link'`、`state.now - m.ts < FRESH_S` 的消息，对 `m.to` 里每个成员调一次 `lightArrow(m.from, to)`；然后 `seenIds = new Set(shown.map((m) => m.id))`；末尾 `applyArrowStates()`。**同一张图每轮只换 class、不重画**——亮着的箭头、跑着的圆点才不会被 2 秒一次的重画打断 |
| `trailKeys(entry, shown) -> Set` | `shown` 里 `from !== 'link'` 的消息，`from → to`（`to !== from` 且 `entry.wires` 里有这个方向） |
| `applyArrowStates()` | 先删 `litUntil` 里已到点的；每根箭头 `classList.toggle('lit', litUntil.has(key))`、`classList.toggle('trail', !亮 && trail.has(key))` |
| `lightArrow(from, to)` | 没有这根箭头直接返回；`litUntil.set(key, Date.now() + LIT_MS)`；收件方的框加 `on`、700 毫秒后去掉；圆点 `circle.dg-packet`（`r` 4）用 `requestAnimationFrame` 从 `(x1, y1)` 匀速滑到 `(x2, y2)`、600 毫秒走完即 `remove()`，**起点时刻取第一帧的时间戳**（别和 `performance.now()` 对表，无头 Chrome 里两者不同源），另设 1200 毫秒的兜底 `remove()`（标签页在后台时动画不走）；`LIT_MS + 50` 毫秒后若 `diagram` 还是同一张图（`sig` 相同）调 `applyArrowStates()` |
| `forgetDiagram()` | `flowCanvasEl.textContent = ''`、`diagram = null`、`seenIds = null`、`litUntil.clear()`；`renderFlowDetail` 找不到选中项时**先调它**再 `showEmpty` |

4. `renderFlowDetail()` 末尾加 `renderDiagram(entry, shown);`（`shown` 就是传给 `syncList` 的那份）。

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m unittest tests.test_ui_page.TestDiagram tests.test_ui.TestPage`
Expected: `Ran 21 tests … OK`（亮灭那条要等 3 秒暗下去，整类约 25 秒）。

- [ ] **Step 5: Commit**

```bash
git add link/static/index.html tests/test_ui_page.py tests/test_ui.py
git commit -m "feat(ui5): 排布图——成员是框、接线是箭头，新消息点亮它经过的箭头、3 秒后暗成留痕"
```

---

### Task 7: 桥接页与开关

**Files:**
- Modify: `link/static/index.html`（骨架、样式、脚本）
- Test: `tests/test_ui_page.py`（追加 `TestBridgeView`）、`tests/test_ui.py`（`TestPage` 白名单与一条）

**Interfaces:**
- Consumes: Task 3 快照的 `bridge` 段；Task 4 的 `POST /api/bridge/toggle`；页面既有的 `post(path, body) -> {ok, status, data}`（网络错误回 `{ok: false, status: 0, data: null}`）、`buildForm`、`openModal`、`closeModal`、`setNotice`、`render`、`poll`。
- Produces: 右栏 `#pane-bridge`（`#bridge-pill`、`#bridge-net`、`#bridge-last`、`#bridge-reg`、`#bridge-toggle`、`#bridge-hint`、`#bridge-title`、`#bridge-sub`、`#bridge-area`、`#bridge-qa`、`#bridge-event-lines`）；左栏 `#topics`；`picked.bridge`；状态 `bridgeBusy`；函数 `lastActivity`、`convLabel`、`renderBridge`、`buildTopicRow`、`renderBridgeDetail`、`buildQa`、`toggleNotice`、`bridgeToggleClick`。

- [ ] **Step 1: Write the failing tests**

`tests/test_ui_page.py` 末尾追加：

```python
class TestBridgeView(UiChromeCase):
    """桥接页：状态条、话题、问答记录、最近事件；开关先弹确认框再 POST。"""

    def setUp(self):
        self.start_ui()
        for name in ('workbuddy', 'workbuddy-gw'):
            self.store.register(name, 'link-bridge-' + name, 'local', '桥', harness='workbuddy')
        self.gw_port = free_port()                 # 拿了号不用：此刻没人听的端口
        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': self.gw_port})
        write_json(self.store.root / 'bridge-conv.json', {'c1': {'title': 'Python 冒泡排序', 'ts': 1.0}})
        (self.store.log_dir / 'bridge.log').write_text(
            '2026-12-02 09:48:46 回答失败：q9（CDPError）\n2026-12-02 17:16:41 桥线程启动\n', encoding='utf-8')
        self._ask('q1', 'c1', '你好，请简单介绍一下你自己', 1000.0)
        self._answer('a1', 'q1', '你好！我是 WorkBuddy', 1005.0)
        self._ask('q2', 'c2', '你好', 2000.0)
        self._answer('a2', 'q2', bridge.ERR_SELECTORS, 2001.0)              # 答失败
        self._ask('q3', 'c2', '再来一次', 3000.0)                           # 还在等回答

    def _ask(self, mid, conv, q, ts):
        self.store.deliver('workbuddy', msg(mid, 'workbuddy-gw', json.dumps({'conv': conv, 'q': q, 'ctx': ''}), ts, kind='ask'))
        self.store.poll_inbox('workbuddy')

    def _answer(self, mid, reply_to, body, ts):
        self.store.deliver('workbuddy-gw', msg(mid, 'workbuddy', body, ts, kind='answer', reply_to=reply_to))
        self.store.poll_inbox('workbuddy-gw')

    def open_bridge(self):
        self.open_ui()
        self.click('#tab-bridge')
        self.wait("!document.getElementById('pane-bridge').hidden && document.querySelectorAll('#topics .row').length === 2")

    def test_topics_qa_and_the_status_strip(self):
        self.open_bridge()
        self.assertNotIn('workbuddy', self.js("document.getElementById('contacts').textContent"))   # 桥身份不进通讯录
        self.assertEqual(self.texts('#topics .row .row-name'), ['你好（没起标题）', 'Python 冒泡排序'])   # 最近有问话的在前
        self.assertEqual(self.js("document.getElementById('topics-title').textContent"), '话题')
        self.assertFalse(self.js("document.getElementById('topics-title').hidden"))
        self.js("document.querySelectorAll('#topics .row')[0].click()")
        self.wait("document.getElementById('bridge-title').textContent === '你好'")
        self.assertEqual(self.js("document.getElementById('bridge-sub').textContent"), 'ZCode 会话 c2　⇄　WorkBuddy 话题')
        self.assertEqual(self.js("document.querySelectorAll('#bridge-qa .turn.q').length"), 2)
        failed = self.js("[...document.querySelectorAll('#bridge-qa .turn.a')].map((n) => n.getAttribute('class') + '|' + n.querySelector('.turn-body').textContent)")
        self.assertEqual(failed, ['turn a failed|' + bridge.ERR_SELECTORS])          # 答失败：红字
        self.assertIn('等回答…', self.js("document.querySelector('#bridge-qa .waiting').textContent"))
        self.assertEqual(self.js("document.getElementById('bridge-pill').textContent"), '开')
        self.assertEqual(self.js("document.getElementById('bridge-net').textContent"),
                         '网关 127.0.0.1:%d 没在听' % self.gw_port)
        self.assertEqual(self.js("document.getElementById('bridge-last').textContent"), '最近活动 12-02 17:16')
        self.assertEqual(self.texts('#bridge-event-lines .line'),
                         ['2026-12-02 09:48:46 回答失败：q9（CDPError）', '2026-12-02 17:16:41 桥线程启动'])
        self.assertFalse(self.js("document.getElementById('bridge-hint').hidden"))     # 配置开着、网关没在听：对不上，有提示
        self.assertEqual(self.js("document.getElementById('bridge-toggle').textContent"), '停用')

    def test_toggle_asks_first_then_posts_and_reports_the_outcome(self):
        self.open_bridge()
        self.click('#bridge-toggle')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.js("document.querySelector('#modal h2').textContent"), '停用 workbuddy 桥？')
        self.assertEqual(self.texts('#modal .form-sub'),
                         ['① 开关改了配置，要重启 router 才生效；',
                          '② 重启的那几秒里，正在用 workbuddy 模型的会话会断一下；',
                          '③ 消息投递暂停几秒，重启后接着投。'])
        self.js("document.querySelector('#modal .btn').click()")                 # 取消：什么都不发
        self.wait("document.getElementById('modal').hidden")
        self.assertEqual(read_json(self.store.root / 'bridge.json')['workbuddy'], True)
        self.click('#bridge-toggle')
        self.wait("!document.getElementById('modal').hidden")
        self.js("document.querySelector('#modal .btn.primary').click()")          # 确认
        self.wait("!document.getElementById('notice').hidden")
        self.assertEqual(self.js("document.getElementById('notice').textContent"),
                         '已停用 workbuddy 桥，下次启动 router 时生效。')        # 这里 router 不在线：只写配置
        self.assertEqual(read_json(self.store.root / 'bridge.json'), {'workbuddy': False, 'port': self.gw_port})
        self.wait("document.getElementById('bridge-pill').textContent === '关'")   # 下一轮快照上屏
        self.assertEqual(self.js("document.getElementById('bridge-toggle').textContent"), '开启')

    def test_toggle_releases_the_button_without_waiting_for_a_snapshot(self):
        # 标签页在后台时 poll 不发：请求回来后必须自己重画一次，两个按钮不能一直灰着。
        # 让 GET /api/state 永不返回来模拟"没有下一轮快照"：页面用 setInterval(poll) 抓住了原函数，换 window.poll 没用，
        # 换 window.request 才管用——在途的那一轮挂住，之后的轮询见 inFlight 直接返回；POST 照常走原函数。
        # 先等 2.6 秒，让上一轮快照落地之后的下一轮真的挂上去，免得它替页面把按钮放开
        self.open_bridge()
        self.js("(() => { const real = window.request; window.request = (path, options) => "
                "path === '/api/state' ? new Promise(() => {}) : real(path, options); return 0; })()")
        time.sleep(2.6)
        self.click('#bridge-toggle')
        self.wait("!document.getElementById('modal').hidden")
        self.js("document.querySelector('#modal .btn.primary').click()")
        self.wait("!document.getElementById('notice').hidden")
        self.assertFalse(self.js("document.getElementById('bridge-toggle').disabled"))
        self.assertFalse(self.js("document.getElementById('router').disabled"))
```

`tests/test_ui.py` 的 `TestPage`：`test_page_fetches_only_known_api_paths` 的 `allowed` 集合（四行）换成

```python
        allowed = {'/api/state', '/api/department/name', '/api/router/start', '/api/router/stop',
                   '/api/agent/create', '/api/harness/create', '/api/group/create',
                   '/api/agent/delete', '/api/request/cancel', '/api/request/resend',
                   '/api/bridge/toggle'}
```

并在 `def test_page_modal_enter_leaves_buttons_alone` 之前插入：

```python
    def test_page_has_a_bridge_view_with_a_toggle(self):
        # 第五期：桥接页——状态条、开关（先弹页面自己的确认框，三句话各占一行）、话题、问答、最近事件；
        # 开关是一条新增的写接口，白名单在 test_page_fetches_only_known_api_paths 里钉着
        for needle in ('id="pane-bridge"', 'id="topics"', 'id="topics-title"', 'id="bridge-pill"', 'id="bridge-net"', 'id="bridge-reg"',
                       'id="bridge-toggle"', 'id="bridge-qa"', 'id="bridge-event-lines"', 'function renderBridge(',
                       'function toggleNotice(', 'function bridgeToggleClick(', "post('/api/bridge/toggle'", 'bridgeBusy',
                       "(q.conv || '(旧式提问)')",
                       '① 开关改了配置，要重启 router 才生效；', '② 重启的那几秒里，正在用 workbuddy 模型的会话会断一下；',
                       '③ 消息投递暂停几秒，重启后接着投。', '并重启 router',
                       '开关改过，router 还没重启，现在的状态不算数。'):
            self.assertIn(needle, self.html, msg=needle)
        self.assertNotIn("confirm('停用", self.html)     # 开关的确认框是页面自己的：原生 confirm 的按钮写不了"并重启 router"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m unittest tests.test_ui_page.TestBridgeView tests.test_ui.TestPage`
Expected: `Ran 18 tests … FAILED (failures=4)`——页面三条 FAIL（点了 `#tab-bridge` 没有反应，`#pane-bridge` 等不到）；`TestPage` 新增的一条 FAIL（白名单那条断言的是子集，这时已经是绿的）。

- [ ] **Step 3: Implement**

`link/static/index.html`：

1. 骨架：`<div id="flows" hidden></div>` 之后加 `<div id="topics-title" class="list-title" hidden>话题</div>`、`<div id="topics" hidden></div>`（小标题在列表上方，照 spec §5.1 与草图）；`#pane-workflow` 那块之后加：

```html
    <div id="pane-bridge" class="bridge" hidden>
      <div class="strip">
        <span class="strip-name">workbuddy 桥</span>
        <span id="bridge-pill" class="pill"></span>
        <span id="bridge-net" class="strip-note"></span>
        <span id="bridge-last" class="strip-note"></span>
        <span id="bridge-reg" class="strip-note"></span>
        <button type="button" id="bridge-toggle" class="toggle"></button>
      </div>
      <div id="bridge-hint" class="hint" hidden></div>
      <div class="bridge-head">
        <h2 id="bridge-title"></h2>
        <div id="bridge-sub" class="head-sub"></div>
      </div>
      <div id="bridge-area" class="msgs">
        <div id="bridge-qa"></div>
      </div>
      <div class="events">
        <div class="events-title">最近事件</div>
        <div id="bridge-event-lines"></div>
      </div>
    </div>
```

2. 样式（`.msg.system .msg-time { … }` 那行之后）：

```css

/* ---- 右栏：桥接 ---- */
.bridge { flex: 1; display: flex; flex-direction: column; min-height: 0; }
.strip { flex: none; display: flex; align-items: center; gap: 22px; padding: 10px 24px; border-bottom: 1px solid var(--line); background: #fafafa; }
.strip-name { font-weight: 600; }
.strip-note { color: var(--muted); font-size: 13px; }
.pill { padding: 1px 9px; border-radius: 10px; background: #ececec; color: var(--muted); font-size: 12px; }
.pill.on { background: #e1f4e6; color: var(--green); }
.toggle { margin-left: auto; padding: 4px 14px; border: 1px solid var(--bad); border-radius: 4px; background: #fff; color: var(--bad); font: inherit; font-size: 13px; cursor: pointer; }
.toggle:disabled { border-color: #ccc; color: #ccc; cursor: default; }
.hint { flex: none; padding: 6px 24px; border-bottom: 1px solid var(--line); color: var(--warn); font-size: 13px; }
.bridge-head { flex: none; padding: 12px 24px 10px; border-bottom: 1px solid var(--line); }
.bridge-head h2 { margin: 0; font-size: 18px; overflow-wrap: anywhere; }
.head-sub { font-size: 12px; color: var(--muted); }
.turn { margin-bottom: 14px; overflow-wrap: anywhere; }
.turn-head { font-size: 12px; color: var(--muted); }
.turn-who { margin-right: 10px; font-size: 13px; font-weight: 600; }
.turn.a .turn-who { color: var(--green); }
.turn-body { white-space: pre-wrap; overflow-wrap: anywhere; }
.turn.a.failed .turn-body { color: var(--bad); }
.waiting { color: var(--warn); font-size: 12px; }
.bad { color: var(--bad); }
.events { flex: none; max-height: 30%; overflow-y: auto; padding: 8px 24px 12px; border-top: 1px solid var(--line); background: #fafafa; font-size: 12px; color: var(--muted); }
.events-title { margin-bottom: 2px; color: var(--text); font-weight: 600; }
.events .line { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.list-title { padding: 12px 14px 6px; font-size: 12px; color: var(--muted); }
```

3. 状态与引用：`let deleteBusy = false; …` 之后加 `let bridgeBusy = false;`（桥的开关请求在途：开关与顶栏的 router 按钮都灰着）；元素引用加 `topicsEl = $('topics')`、`topicsTitleEl = $('topics-title')`（"话题"小标题）、`bridgePaneEl = $('pane-bridge')`、`bridgePillEl`／`bridgeNetEl`／`bridgeLastEl`／`bridgeRegEl`／`bridgeHintEl`／`bridgeTitleEl`／`bridgeSubEl`／`bridgeQaEl`／`bridgeAreaEl`／`bridgeEventLinesEl`（各对应同名 id）、`bridgeToggleEl = $('bridge-toggle')`。
4. 顶栏 router：`renderRouter()` 里 `routerEl.disabled = on === null || routerBusy !== '' || bridgeBusy;`；`routerClick()` 开头 `if (routerBusy || bridgeBusy || !state) return;`。
5. `showPane` 加 `bridgePaneEl.hidden = which !== 'bridge';`；`render()` 补 `else renderBridge();`；`renderContacts()`、`renderFlows()` 各加一行 `topicsEl.hidden = true;` 与一行 `topicsTitleEl.hidden = true;`，`renderBridge()` 加一行 `topicsTitleEl.hidden = false;`（"话题"小标题只在桥接页显示）；`switchView` 里 `tab-bridge` 的 `aria-pressed` 已有，加监听器 `$('tab-bridge').addEventListener('click', () => switchView('bridge'));` 与 `bridgeToggleEl.addEventListener('click', bridgeToggleClick);`；列表点击映射加 `[topicsEl, 'bridge']`。
6. 工作流一节之后加"桥接"一节：

| 函数 | 决定 |
|---|---|
| `lastActivity(events)` | 最后一行开头 `/^(\d{4})-(\d{2}-\d{2} \d{2}:\d{2})/` 取第二组；对不上返回 `''` |
| `convLabel(conv)` | `length > 14` → `slice(0, 8) + '…' + slice(-4)`；否则原文 |
| `renderBridge()` | 隐藏 `#contacts`、`#flows`、`#new-dept`、`#new-flow`、`#ops`；`state.bridge.topics` 每项一行，键与重画判据 `[t.id, JSON.stringify(t)]`；`showList(topicsEl, rows, '还没有问答')`；`markPicked(topicsEl, picked.bridge)`；末尾 `renderBridgeDetail()` |
| `buildTopicRow(topic)` | 第一行 `span.row-name` 是标题，`titled` 为假时里面再跟一个 `span.muted-tag`，文字 `'（没起标题）'`；第二行 `span.row-sub`：`clock(topic.ts) + ' · ' + topic.asks + ' 问'`，`failed` 真再 `append(el('span', 'bad', '　答失败'))`，`waiting` 真再 `append(el('span', 'waiting', '　等回答'))`（两个前导字符都是全角空格 U+3000） |
| `renderBridgeDetail()` | `b = state.bridge`；`showPane('bridge')`；丸：`textContent` 为 `'开'`／`'关'`，`classList.toggle('on', b.configured)`；`#bridge-net`：`'网关 127.0.0.1:' + b.port + (b.listening ? ' 在听' : ' 没在听')`；`#bridge-last`：`'最近活动 ' + (lastActivity(b.events) \|\| '—')`；`#bridge-reg`：`b.registered ? '' : '还没注册'`；`#bridge-hint`：`hidden = b.configured === b.listening`，文字固定 `'开关改过，router 还没重启，现在的状态不算数。'`；`#bridge-toggle`：文字 `'停用'`／`'开启'`，`disabled = bridgeBusy \|\| routerBusy !== ''`；最近事件 `syncList(bridgeEventLinesEl, b.events.map((line) => [line, line, () => el('div', 'line', line)]))`；选中 `b.topics.find((t) => t.id === picked.bridge)`：没有 → 标题、副题清空，`#bridge-qa` 里只放一行 `el('div', 'truncated', '点左边的一个话题，看问答记录')`；有 → 标题是 `topic.title`，副题 `topic.legacy ? 'agent 直接经 link ask 提问　⇄　WorkBuddy 话题' : 'ZCode 会话 ' + convLabel(topic.id) + '　⇄　WorkBuddy 话题'`（⇄ 两边各一个全角空格 U+3000），`#bridge-qa` 里 `b.qa.filter((q) => (q.conv \|\| '(旧式提问)') === topic.id)` 逐条 `append(buildQa(item))`（每次整块重画：`clearList` 后重建）；贴底规则同会话记录（`bridgeAreaEl.dataset.topic` 记着上次的话题，换了话题或距底不到 16 像素就 `scrollTop = scrollHeight`） |
| `buildQa(item)` | 外层 `div.qa`；`div.turn.q`：`div.turn-head`（`span.turn-who` 文字 `'问'`＋`span` 里 `clock(item.qts)`）、`div.turn-body` 是 `item.q`（`qcut` 真加 `'（过长，已截）'`）；`item.a === null` 时再 `append(el('div', 'waiting', '等回答…'))`；有回答再一个 `div`，class 是 `item.failed ? 'turn a failed' : 'turn a'`，头是 `'答'`＋`clock(item.ats)`，正文 `item.a`（`acut` 真加同样的话） |
| `toggleNotice(verb, res) -> str` | 逐字取 spec §5.6"页面按结果说的话"：`res.ok && res.data` 时按 `outcome`——`restarted`→`'已' + verb + ' workbuddy 桥，router 已重启。'`、`saved`→`'…，下次启动 router 时生效。'`、`still_running`→`'开关已改，但 router 没停下来；等它停下或手动重启后生效。'`、`no_heartbeat`→`'开关已改，router 停了但没重新起来；点顶栏的 router 按钮启动，原因看 log/router-stderr.log。'`；不成功时 `res.data.error` 是 `'stop_failed'`→同 `still_running` 那句、`'spawn_failed'`→同 `no_heartbeat` 那句；`res.status === 409`→`'另一个窗口正在启停 router，稍后再试。'`；其余→`'没改成，稍后再试。'` |
| `bridgeToggleClick()` | `bridgeBusy \|\| routerBusy \|\| !state` 时返回；`on = !state.bridge.configured`、`verb = on ? '开启' : '停用'`；弹层 `buildForm(verb + ' workbuddy 桥？', '', lines, verb + '并重启 router', doSubmit)`，`lines` 是三行各一个 `el('div', 'form-sub', …)`：`'① 开关改了配置，要重启 router 才生效；'`、`'② 重启的那几秒里，正在用 workbuddy 模型的会话会断一下；'`、`'③ 消息投递暂停几秒，重启后接着投。'`；`openModal(parts.form)`；`doSubmit`（函数声明提升，`buildForm` 先引用后定义没关系）：`modalBusy` 时返回 → `closeModal()` → `bridgeBusy = true` → `render()` → `await post('/api/bridge/toggle', { on })` → `bridgeBusy = false` → `setNotice(toggleNotice(verb, res))` → **`render()`**（标签页在后台时 `poll` 不发，按钮要靠这一下放开）→ `poll()` |

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m unittest tests.test_ui_page.TestBridgeView tests.test_ui.TestPage`
Expected: `Ran 18 tests … OK`

- [ ] **Step 5: 全量**

Run: `python -m unittest discover -s tests -t .`
Expected: `Ran 682 tests in ~210s … FAILED (errors=17)`，17 个全在 `tests.test_bridgegw`（基线）；此外没有失败。

- [ ] **Step 6: Commit**

```bash
git add link/static/index.html tests/test_ui_page.py tests/test_ui.py
git commit -m "feat(ui5): 桥接页——状态条与开关、话题、问答记录、最近事件"
```

---

### Task 8: 真实数据的冒烟与验收记录（主会话执行）

**Files:**
- Modify: `docs/superpowers/specs/2026-12-02-link-anything-ui-5-design.md`（§9 末尾加"验收记录"）
- 不新增仓库文件：冒烟脚本放仓库外（`%TEMP%`），截图也放那里

**Interfaces:**
- Consumes: Task 5 的 `tests/uichrome.py`（`UiChromeCase` 的起 Chrome、`make_server` 的做法照抄，不继承——这是一次性脚本，不是测试）；生产数据的**只读拷贝**。
- Produces: spec §9 的验收记录；留给用户的两步（见 spec §9"留给用户"）。

- [ ] **Step 1: 拷一份生产数据（只读源）**

```bash
rm -rf "$TEMP/link-ui5-smoke" && mkdir -p "$TEMP/link-ui5-smoke" \
  && cp -r "C:/Users/kang/Documents/project/link_anything/data" "$TEMP/link-ui5-smoke/data"
```

之后所有操作只对着 `$TEMP/link-ui5-smoke/data`。

- [ ] **Step 2: 起界面、无头浏览器点三页、查 DOM、截图**

一次性脚本（仓库外）：`ui.make_server(拷贝目录, token='tok-smoke', port=0)` 起服务；类级起一个无头 Chrome（参数照 `tests/uichrome.py`，`--window-size=1440,900`）；断言全部是**结构性的、不钉当天的计数**（生产数据天天在变）：

1. 通讯录：`#contacts` 的 `textContent` 不含 `'workbuddy'`。
2. 工作流页：`#flow-messages .msg` 的文字里没有 `'欢迎加入'`、`'你的通道现在是'`、`'能力已更新'`；此刻没有任何 `.dg-arrow.lit`（刚打开只摆留痕）；对每个 `.dg-arrow`，若已载入的会话记录里有沿它送过的消息则 class 含 `trail`。
3. 往拷贝里放一条新消息（`Store(拷贝目录).deliver(<某个接了线的 agent>, {...,'ts': now()})`），等下一轮快照：对应箭头带 `lit`；约 3 秒后变回 `trail`。
4. 桥接页：`#topics .row` 至少一行；答失败的是 `.turn.a.failed`；`#bridge-net`、`#bridge-last`、`#bridge-event-lines .line` 都有内容。**只点到开关的确认框、然后点取消**——确认会去停 router（拷贝里的心跳文件是生产 router 的 pid，等它退出是白等），往返一次留给用户在真界面上做。
5. 三页各截一张图（`Page.captureScreenshot`），截图放进 `$TEMP/link-ui5-smoke/`。

- [ ] **Step 3: 对照已确认的草图看截图**

工作流页三栏的形状、桥接页四处（状态条、话题、问答、最近事件）与 `.superpowers/brainstorm/287072-1796222935/content/` 里用户回"对""ok"的两张草图一致；文字没有挤在一起、箭头两根分得开。有出入先修再记。

- [ ] **Step 4: 写验收记录**

spec §9 末尾加"**验收记录（2026-12-03）**"：冒烟看到的（哪几个工作流、哪根箭头亮了、桥接页列了什么——只写类别不写条数）、截图放在哪、与草图的对照结论、留给用户的两步原样列出。

- [ ] **Step 5: Commit**

```bash
git add docs/superpowers/specs/2026-12-02-link-anything-ui-5-design.md
git commit -m "docs(ui5): spec §9 补真实数据冒烟的验收记录"
```

- [ ] **Step 6: 交还给用户**

告诉用户：全部八个任务完成、全量 `682` 个测试除 `tests/test_bridgegw.py` 既有的 17 个错之外全绿；请用户在真界面上做 spec §9 留下的两步（三页签各点一遍；开关往返一次——会重启生产 router 两次），回报后把结果补进 §9。**不合并、不推送**，等用户发话。

---

## 执行记录（2026-12-03）

用 subagent-driven-development 执行：每个任务一个实现子智能体＋一个评审子智能体，七个任务评审全部合规、通过，零 Critical／Important。提交（分支 `ui-5`，自 `d1e4730` 起）：

| 任务 | 提交 | 测试 |
|---|---|---|
| 1 | `0213965` | `tests.test_ops` 56 OK |
| 2 | `e3f7760` | `_SnapshotTest` 35 OK |
| 3 | `f243242` | `TestBridgeSection`＋`_SnapshotTest` 43 OK |
| 4 | `2b8a15a` | `_ServerTest` 53 OK |
| 5 | `719d973` | 页面 2＋`TestPage` 13 ＝ 15 OK |
| 6 | `6e2604f` | 页面 7＋`TestPage` 14 ＝ 21 OK |
| 7 | `6650837` | 页面 3＋`TestPage` 15 ＝ 18 OK；全量 683、17 个既有错 |
| 8 | 本记录所在的提交 | 冒烟 20 项全过 |

- 与计划不同的两处（执行中发现，已记进 spec 题头）：Task 4 多同步了 `link/ui.py` 里逐条数路由、列快照字段的说明（见其 Step 3 第 4 条）；Task 6 排布图的 CSS 放在 `.muted-tag` 之后——计划本来就这么写，是排计划时副本上的参考实现放错了位置，执行以计划为准。
- "Expected"行勘正（计数的出入，都是 unittest 的记法：subTest 各算一个、`setUp` 里 `wait` 超时是 FAIL 不是 ERROR、404 的纯文本正文让 `json.loads` 抛）：Task 1 的 RED 是 errors=9；Task 2 是 35 不是 36；Task 3 的 RED 是 failures=1、errors=7，GREEN 是 43 不是 44；Task 4 的 RED 是 failures=2、errors=6；Task 6 的 RED 是 failures=8；Task 7 的 RED 是 failures=4。
- Task 8：冒烟脚本在仓库外（`%TEMP%`），20 项结构性断言全过，截图与草图形状一致；记录在 spec §9。项目名 13 个字被截成 `link_anythi…` 一事留给用户定。
- 终审（2026-12-03）判 "With fixes"，修复波三个提交 `bb7610f`／`c2bcd49`／文档同步提交：① 开关后 router 没重新起来时（200 `no_heartbeat`）终端留一行原因（spec §5.6 第 4 步有、计划的参考代码漏了）；② "后台标签页"那条页面测试的桩改成换 `window.request`（`setInterval(poll)` 抓住了原函数，换 `window.poll` 不起作用）；③ 桥接页列表上方的"话题"小标题（spec §5.1 与用户确认的草图都有、计划的 Task 7 骨架漏了）；④ `TestPage` 钉住旧式提问的归并字面量。修完全量 683 个测试、17 个既有错。
