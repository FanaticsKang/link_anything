# 托盘图标 L 三态 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 托盘图标从圆点改成大写 L，颜色从两态扩成三态——灰＝router 不在线、绿＝在线且跨机全通、红＝在线但有跨机机器断（悬停文字写出断的是哪几台）。

**Architecture:** 只动 link/tray.py 一条线：`_broken`／`_connection` 从机器记录推导三态（判据与界面同一数据源同一口径）；`make_icons` 用 Pillow 圆角矩形画三张同几何不同色的 L；`Tray` 的注入函数从 `alive` 换成 `connection`，refresh 按（状态，断的名单）二元组决定换不换图标与文字。

**Tech Stack:** 纯标准库 + Pillow（仅在 `_load_tray_libs` 处 import）；测试 pytest 跑 unittest 风格用例，pystray/Pillow 用现有替身。

**Spec:** docs/superpowers/specs/2026-12-09-link-anything-tray-l-icon-design.md

## Global Constraints

- link 纯标准库纪律：pystray、Pillow 只许在 `_load_tray_libs` 里 import；`from link import machines` 加在 tray.py 顶层（machines 只依赖 stdlib 与 link.dept/ported，`test_the_remote_module_list_still_imports_without_pystray` 守着这条）。
- 颜色值定死：灰 `(125, 125, 125)`、绿 `(46, 160, 67)`、红 `(229, 83, 75)`（#e5534b）。
- 悬停文字定死：`link：router 不在线`／`link：router 在线`／`link：router 在线；跨机断：`＋机器名按 machines 文件名序用 `、` 连接。
- 「断」的判据定死：`machines.list_machines` 里 `rec.get('phase') == 'ready'` 且 `rec.get('hooks_installed')` 为真、`rec.get('sync') != 'online'`（offline、none、不认识的值都算断）；`rec.get('machine')` 不是非空字符串的记录跳过；清单读不出（OSError/ValueError/TypeError/AttributeError）按没有机器算。
- 图标几何定死：64×64 透明底，竖笔 `(12, 6, 26, 58)`、横笔 `(12, 44, 54, 58)`，`radius=4`，白描边＝同样的两只圆角矩形外扩 2、radius 6、白色，垫在色块之下（先画白后画色）。
- 桥不上图标；界面顶栏不动；不加动画（spec 非目标）。
- 注释与文案全中文，风格、密度同 tray.py 现有注释。
- 提交信息用项目惯例：`feat(tray): …`／`docs(tray): …` 中文摘要。

## Review Focus

- 手改坏或缺名的机器记录（没有 `machine` 键）→ 跳过不崩，图标照常（Task 1 `test_broken_skips_handbroken_records_and_weird_sync_values`）。
- `sync` 是不认识的字符串 → 按断算，宁可误报不可漏报（同上测试）。
- 仍是 warn 但断的名单变了（又一台断／一台恢复）→ 图标不动、悬停文字要跟上（Task 3 `test_warn_state_shows_red_and_names_the_broken_machines`）。
- 断了的机器恢复在线 → 回绿、名字从悬停里消失（Task 1 `test_connection_states` 末段断言）。
- 16px 实际尺寸下 L 可辨认、白描边在深浅底上都清楚（Task 2 的 PNG 渲染目检，测试替代不了）。

---

### Task 1: 分支与状态推导（`_broken`／`_connection`）

**Files:**
- Modify: `link/tray.py`（顶层 import 加 machines；`_alive` 之后新增 `_broken`、`_connection`）
- Test: `tests/test_tray.py`（`TestHelpers` 加四条用例）
- Commit: `docs/superpowers/specs/2026-12-09-link-anything-tray-l-icon-design.md`、`docs/superpowers/plans/2026-12-09-link-anything-tray-l-icon.md`（先行入库）

**Interfaces:**
- Consumes: `machines.list_machines(store) -> list[dict]`（读不出/不成形的文件已替我们跳过）、现有 `tray._alive(store) -> bool`。
- Produces: `tray._broken(store) -> list[str]`（断的机器名，machines 文件名序）；`tray._connection(store) -> tuple[str, list[str]]`，状态串只有 `'off'`／`'on'`／`'warn'` 三种，`'off'`／`'on'` 时名单恒为空、`'warn'` 时名单非空。Task 3 的 `Tray.connection` 注入与 `_serve` 接线都消费它。

- [ ] **Step 1: 建分支并把两份文档入库**

```bash
git checkout -b tray-l-icon
git add docs/superpowers/specs/2026-12-09-link-anything-tray-l-icon-design.md docs/superpowers/plans/2026-12-09-link-anything-tray-l-icon.md
git commit -m "docs(tray): 图标改 L 三态的设计稿与实施计划"
```

- [ ] **Step 2: 写失败测试（tests/test_tray.py 的 `TestHelpers` 里加；文件顶部已 import `Store`、`mock`）**

```python
    def test_broken_reads_machine_records_with_the_page_judgment(self):
        from link import machines
        store = Store(self.tmp)
        self.assertEqual(tray._broken(store), [])              # 没有机器：空
        def ready(name, sync):
            machines.new_machine_record(store, name, 'host')
            machines.update_machine(store, name, phase='ready', hooks_installed=True)
            machines.update_sync(store, name, sync=sync, reason=None)
        ready('changan', 'online')
        ready('nurec', 'offline')
        self.assertEqual(tray._broken(store), ['nurec'])       # offline 算断；按 machines 文件名序
        machines.update_sync(store, 'changan', sync='none', reason=None)
        self.assertEqual(tray._broken(store), ['changan', 'nurec'])   # 建好了没通过第一轮也算断

    def test_broken_counts_only_ready_hooked_machines(self):
        from link import machines
        store = Store(self.tmp)
        machines.new_machine_record(store, 'building', 'host')         # 建到一半
        machines.update_machine(store, 'building', phase='deploying')
        machines.update_sync(store, 'building', sync='offline', reason=None)
        machines.new_machine_record(store, 'nohook', 'host')           # 就绪但钩子没装
        machines.update_machine(store, 'nohook', phase='ready')
        machines.update_sync(store, 'nohook', sync='offline', reason=None)
        machines.new_machine_record(store, 'gone', 'host')             # 删光回 idle：记录留着
        machines.update_machine(store, 'gone', phase='idle', hooks_installed=True)
        machines.update_sync(store, 'gone', sync='offline', reason=None)
        self.assertEqual(tray._broken(store), [])

    def test_broken_skips_handbroken_records_and_weird_sync_values(self):
        from link import machines
        store = Store(self.tmp)
        (self.tmp / 'machines').mkdir()
        (self.tmp / 'machines' / 'bad.json').write_text(
            '{"phase": "ready", "sync": "online"}', encoding='utf-8')   # 缺 machine 名：跳过
        self.assertEqual(tray._broken(store), [])
        machines.new_machine_record(store, 'weird', 'host')
        machines.update_machine(store, 'weird', phase='ready', hooks_installed=True)
        machines.update_sync(store, 'weird', sync='unknown', reason=None)
        self.assertEqual(tray._broken(store), ['weird'])               # 不认识的 sync 值按断算

    def test_broken_tolerates_a_failing_machine_listing(self):
        store = Store(self.tmp)
        with mock.patch('link.tray.machines.list_machines', side_effect=OSError('盘没了')):
            self.assertEqual(tray._broken(store), [])                  # 清单读不出：按没有机器算

    def test_connection_states(self):
        from link import machines
        store = Store(self.tmp)
        self.assertEqual(tray._connection(store), ('off', []))         # 心跳不在：灰
        store.write_heartbeat()
        self.assertEqual(tray._connection(store), ('on', []))          # 在线、没断的机器：绿
        machines.new_machine_record(store, 'changan', 'host')
        machines.update_machine(store, 'changan', phase='ready', hooks_installed=True)
        machines.update_sync(store, 'changan', sync='offline', reason=None)
        self.assertEqual(tray._connection(store), ('warn', ['changan']))
        machines.update_sync(store, 'changan', sync='online', reason=None)
        self.assertEqual(tray._connection(store), ('on', []))          # 恢复了：回绿，名字消失
```

- [ ] **Step 3: 跑测试验证失败**

Run: `python -m pytest tests/test_tray.py -q -k "broken or connection"`
Expected: FAIL，`AttributeError: module 'link.tray' has no attribute '_broken'`

- [ ] **Step 4: 实现（link/tray.py）**

顶层 `from link import ops, ui` 改成 `from link import machines, ops, ui`。`_alive` 之后加：

```python
def _broken(store):
    """跨机里「断」了的机器名（machines 文件名序）：只看建完（phase=ready）且钩子已装的
    机器——sync 不是 online（offline，或建好了还没通过第一轮的 none、乃至不认识的值）都算
    断，宁可误报不可漏报；建到一半与删光回 idle 的不算。记录里 machine 不是非空字符串的
    跳过（悬停里写不出名字）。清单读不出按没有机器算，不让一个坏文件拖垮图标（同 _alive
    的口径）。"""
    try:
        recs = machines.list_machines(store)
    except (OSError, ValueError, TypeError, AttributeError):
        return []
    return [rec.get('machine') for rec in recs
            if rec.get('phase') == 'ready' and rec.get('hooks_installed')
            and rec.get('sync') != 'online'
            and isinstance(rec.get('machine'), str) and rec.get('machine')]


def _connection(store):
    """托盘图标的状态与断的机器名单：('off', [])＝router 不在线（心跳口径同 _alive）；
    ('on', [])＝在线且跨机全通（包括没有跨机机器）；('warn', 名单)＝在线但有断的。"""
    if not _alive(store):
        return 'off', []
    broken = _broken(store)
    return ('warn', broken) if broken else ('on', [])
```

- [ ] **Step 5: 跑测试验证通过**

Run: `python -m pytest tests/test_tray.py -q`
Expected: PASS（全部既有用例不受影响）

- [ ] **Step 6: Commit**

```bash
git add link/tray.py tests/test_tray.py
git commit -m "feat(tray): _broken/_connection——跨机「断」的判据与三态推导"
```

### Task 2: 三张圆角 L 图标（`make_icons`）

**Files:**
- Modify: `link/tray.py`（`COLORS` 三态、`make_icons` 重画）
- Test: `tests/test_tray.py`（`_FakeImageDraw` 加 `rounded_rectangle`；模块头加 `RED`；`TestTrayIcon` 加一条用例；真库用例的图标数 2→3）

**Interfaces:**
- Consumes: `Image.new`／`ImageDraw.Draw`（现有）。
- Produces: `tray.make_icons(Image, ImageDraw) -> dict`，键恰好 `{'off', 'on', 'warn'}` 三张 64×64 RGBA；`tray.COLORS` 三态色值。Task 3 的 `Tray` 按 `'off'`／`'on'`／`'warn'` 三键取图。

- [ ] **Step 1: 写失败测试**

`tests/test_tray.py` 模块头 `GRAY = …` 一行后加：

```python
RED = (229, 83, 75, 255)
```

`_FakeImageDraw` 加方法（替身只记最后一笔的 fill——色块画在白描边之后，`image.fill` 落在状态色上）：

```python
    def rounded_rectangle(self, bbox, radius=0, fill=None, outline=None, width=1):
        self.image.fill = fill
```

`TestTrayIcon` 加：

```python
    def test_make_icons_draws_three_rounded_l_shapes(self):
        icons = tray.make_icons(self.pil.Image, self.pil.ImageDraw)
        self.assertEqual(set(icons), {'off', 'on', 'warn'})
        self.assertEqual([icons[s].fill for s in ('off', 'on', 'warn')], [GRAY, GREEN, RED])
```

真库用例 `test_real_pystray_and_pillow_accept_our_calls` 里 `[('RGBA', (64, 64))] * 2` 改 `* 3`。

- [ ] **Step 2: 跑测试验证失败**

Run: `python -m pytest tests/test_tray.py -q -k "make_icons or real_pystray"`
Expected: FAIL（`KeyError: 'warn'` 或 fill 断言不等）

- [ ] **Step 3: 实现（link/tray.py）**

```python
COLORS = {'off': (125, 125, 125), 'on': (46, 160, 67), 'warn': (229, 83, 75)}   # 灰＝不在线；绿＝在线且跨机全通；红＝在线但有跨机断
```

`make_icons` 整体换成（几何见 Global Constraints）：

```python
def make_icons(Image, ImageDraw):
    """三种状态的图标：64×64 的圆角 L 加白色描边（大写 L＝link；白描边画法同参照工程
    changan_chennel 的圆点——色块之下垫一圈放大两像素的白色同形）。"""
    icons = {}
    for state, (r, g, b) in COLORS.items():
        image = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        for grow, color in ((2, (255, 255, 255, 255)), (0, (r, g, b, 255))):
            draw.rounded_rectangle((12 - grow, 6 - grow, 26 + grow, 58 + grow), radius=4 + grow, fill=color)
            draw.rounded_rectangle((12 - grow, 44 - grow, 54 + grow, 58 + grow), radius=4 + grow, fill=color)
        icons[state] = image
    return icons
```

- [ ] **Step 4: 跑测试验证通过**

Run: `python -m pytest tests/test_tray.py -q`
Expected: PASS

- [ ] **Step 5: 真库渲染目检（测试替代不了 16px 的观感）**

在临时目录写 `render_tray_icons.py`（不在仓库里），内容：真 Pillow 调 `tray.make_icons`，把三张 64×64 各存 PNG，并把三张缩到 16×16 再等比放大 8 倍（最近邻）拼成一条对比 PNG，存同一个目录。在仓库根目录跑：

```bash
python <临时目录>/render_tray_icons.py
```

主会话 Read 三张 PNG 与对比条：三态颜色对、L 形状对、白描边深浅底都清楚。不对就改几何重跑。

- [ ] **Step 6: Commit**

```bash
git add link/tray.py tests/test_tray.py
git commit -m "feat(tray): 图标画法——圆角 L 加白描边，灰绿红三张"
```

### Task 3: Tray 三态接线（`connection` 换掉 `alive`）

**Files:**
- Modify: `link/tray.py`（模块 docstring、`TOOLTIP`/`WARN_TOOLTIP`、`Tray.__init__`、`refresh`、`_serve` 接线、`Tray` 类 docstring）
- Test: `tests/test_tray.py`（`make_tray` 助手与五处调用点改造；`TestTrayIcon` 加 warn 用例）

**Interfaces:**
- Consumes: Task 1 的 `tray._connection`、Task 2 的三键 `make_icons`。
- Produces: `Tray(libs, *, connection, url, start, stop, clock=time.monotonic, poll=POLL)`，`connection: () -> tuple[str, list[str]]`（语义同 `_connection`）。`_serve` 用 `connection=lambda: _connection(server.store)` 装配。

- [ ] **Step 1: 写失败测试**

`make_tray` 助手改成：

```python
    def make_tray(self, connection=lambda: ('off', []), **overrides):
        """不经 run、直接搭一个托盘：图标与菜单这一层的单测用。start／stop 默认是 Mock，可以换掉。"""
        kwargs = dict(connection=connection, url=URL, start=mock.Mock(), stop=mock.Mock())
        kwargs.update(overrides)
        return tray.Tray((self.fake, self.pil.Image, self.pil.ImageDraw), **kwargs)
```

`TestTrayIcon` 加：

```python
    def test_warn_state_shows_red_and_names_the_broken_machines(self):
        conn = {'state': 'warn', 'broken': ['changan', 'nurec']}
        t = self.make_tray(connection=lambda: (conn['state'], conn['broken']))
        icon = t._icon
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets), (GRAY, 'link：router 不在线', 0))
        t.refresh()
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets),
                         (RED, 'link：router 在线；跨机断：changan、nurec', 1))
        conn['broken'] = ['changan']                 # 还是 warn 但名单变了：换文字、不换图标
        t.refresh()
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets),
                         (RED, 'link：router 在线；跨机断：changan', 1))
        conn['state'], conn['broken'] = 'on', []
        t.refresh()
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets), (GREEN, 'link：router 在线', 2))
```

五处既有调用点改造（断言全不动，只换注入形状）：
1. `test_icon_follows_router_and_only_changes_when_it_changes`：`state = {'on': False}` 改 `state = {'conn': ('off', [])}`；`alive=lambda: state['on']` 改 `connection=lambda: state['conn']`；两处翻转改 `state['conn'] = ('on', [])`／`('off', [])`。
2. `test_broken_heartbeat_counts_as_offline`：`alive=lambda: tray._alive(store)` 改 `connection=lambda: tray._connection(store)`。
3. `test_the_refresh_loop_follows_the_router_by_itself`：同 1 的改法（`poll=0.02` 保留；`_wait` 的断言照旧）。
4. `test_menu_actions_run_in_background_and_refresh_the_icon`：同 1 的改法，`start`／`stop` 里 `state['on'] = …` 改 `state['conn'] = …`。
5. `test_real_pystray_and_pillow_accept_our_calls`：`alive=lambda: False` 改 `connection=lambda: ('off', [])`；`t._alive = lambda: True` 改 `t._connection = lambda: ('on', [])`。

- [ ] **Step 2: 跑测试验证失败**

Run: `python -m pytest tests/test_tray.py -q`
Expected: FAIL（`TypeError: __init__() got an unexpected keyword argument 'connection'`）

- [ ] **Step 3: 实现（link/tray.py）**

常量区（`TOOLTIP` 之后加一行；`COLORS` 已在 Task 2 改过）：

```python
TOOLTIP = {'off': 'link：router 不在线', 'on': 'link：router 在线'}
WARN_TOOLTIP = 'link：router 在线；跨机断：'    # 悬停里接顿号隔开的机器名（_connection 只在非空名单时给 warn）
```

`Tray` 改三处——`__init__` 签名与前四行赋值（`alive`→`connection`）、`self._state = 'off'` 那行及注释换成：

```python
        self._shown = ('off', ())       # 上一次刷出来的（状态，断的机器名单）：全都没变就不动托盘
```

（`self._icon = pystray.Icon(APP_TITLE, icon=self._icons['off'], title=TOOLTIP['off'], …)` 不动）；`refresh` 整体换成：

```python
    def refresh(self) -> None:
        """按 connection() 的最新结果换图标与悬停文字：状态变了换图标，状态或断的名单变了
        都更新文字（warn 之下又断一台、或断的那台恢复了，"断的是哪几台"要跟着变）；
        全都没变就不碰托盘。"""
        with self._refresh_lock:
            state, broken = self._connection()
            shown = (state, tuple(broken))
            if shown == self._shown:
                return
            changed = state != self._shown[0]
            self._shown = shown
            if changed:
                self._icon.icon = self._icons[state]
            self._icon.title = TOOLTIP[state] if state != 'warn' else WARN_TOOLTIP + '、'.join(broken)
```

`_serve` 里 `alive=lambda: _alive(server.store)` 改 `connection=lambda: _connection(server.store)`。模块 docstring 第 2 行与 `Tray` 类 docstring 第一句同步改（"图标按 router 在不在线变色"→"图标三态：灰＝router 不在线、绿＝在线且跨机全通、红＝在线但有跨机机器断，断的名单进悬停文字"）；模块 docstring 第 4 行的设计指引补上新 spec 路径。

- [ ] **Step 4: 跑测试验证通过**

Run: `python -m pytest tests/test_tray.py -q`
Expected: PASS（含 `TestRun` 的整链用例——初始灰、悬停 `link：router 不在线` 的断言不动）

- [ ] **Step 5: Commit**

```bash
git add link/tray.py tests/test_tray.py
git commit -m "feat(tray): 托盘接线三态——connection 换掉 alive，warn 悬停写断的机器"
```

### Task 4: 全量回归与收尾

**Files:**
- 无新改动（回归＋汇报；除非回归抓到修复）

**Interfaces:**
- Consumes: 前三个任务的全部产物。
- Produces: 可验收的分支。

- [ ] **Step 1: 全量测试**

Run: `python -m pytest tests -q`
Expected: 全绿。基线 1103 全绿（main@0315e8b），本计划净增 7 条用例（Task 1 五条、Task 2 一条、Task 3 一条）；任何失败先查本分支改动。

- [ ] **Step 2: 真库路径确认**

确认 `test_real_pystray_and_pillow_accept_our_calls` 在这次全量里是跑过而不是 skip（这台机器装了 pystray 与 Pillow；输出里不应出现 `skipped`）。

- [ ] **Step 3: 汇报与验收指引**

把分支、提交清单、渲染 PNG 的目检结论报给用户；真托盘的验收留给用户（只有这一步要人）：`link tray` 起来后看图标是 L、router 拉起变绿；把某台跨机机器的对端停掉或断网，等同步轮报 offline（分钟级，退避间隔决定快慢），图标变红、悬停写出那台的名字；恢复后回绿。验收结论回来后把记录补进 spec。

- [ ] **Step 4: 有修复就修＋提交，没有就到此为止**
