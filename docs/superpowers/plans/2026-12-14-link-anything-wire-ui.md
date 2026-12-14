# 界面上给两个 agent 连线／拆线 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 link 的界面上把任意两个 agent 接成双向、也能拆掉——agent 详情里两个按钮，工作流页排布图点两个框。

**Architecture:** 后端照 `create_group`（`link/ops.py:476`）那条路加两个纯例程 `ops.wire` / `ops.unwire` 与两条写接口 `/api/wire/create`、`/api/wire/delete`；前端两处入口都打这两条接口，写成功后 `sendForm` 自己 `poll()`，页面照现有的 2 秒轮询重画。"已直连"只认两个方向都在；终端留下的单向边点一下就补成双向，界面永远不删它们。

**Tech Stack:** Python 3.13（只用标准库的 HTTP 服务）＋无框架原生 JS 单页；测试 pytest，页面测试是真无头 Chrome（`tests/test_ui_page.py`，夹具 `tests/uichrome.py` 的 `UiChromeCase`）。

**Spec:** `docs/superpowers/specs/2026-12-14-link-anything-wire-ui-design.md`

## Global Constraints

- 界面上只做**双向**：没有接单向的入口（`--one-way` 仍是终端的活）。`ops.wire` 走 `store.add_edge(a, b)`，它默认两个方向都写（只有一边时把缺的那条补上，已有的原地重写）。
- **"已直连"＝两个方向都在**（`store._edge_file` 写出的 `A__B.json` 与 `B__A.json` 都在）。只有一个方向＝没连全：图上点两个框走"补成双向"，已直连标记与拆线名单都不收它。
- 接口逐字固定：成功 200 `{'ok': True, 'from': a, 'to': b}`；`Invalid` 400 `{'error': '参数不合法'}`；`NotFound` 404 `{'error': '没有这个 agent'}`；其余异常 500 `{'error': '处理失败，稍后重试'}`（与 `_group_create`，`link/ui.py:1185` 同款）。拆线时边本就不在也回 200（幂等）。
- 校验口径照 `ops.create_group`：两个名字都要是非空字符串、`a != b`，再逐个 `valid_key(name)` 且 `store.agent(name) is not None`——不先拦 `'../x'` 这类名字，`add_edge` 会写到 `edges/` 之外。
- 拓扑通知照 CLI `connect`：`store.enqueue_topo([a, b])`（`link/cli.py:875`）。线上写一条、拆一条都发。
- 加两条 POST 必须同步改这些钉住的字面量（漏一处就红）：`tests/test_ui.py` 的 `POST_ROUTES` 整表（`test_post_routes_and_methods`）；`tests/test_ui.py` 的 `/api/` 白名单与"每条写接口都要在页面上出现"（`test_page_fetches_only_known_api_paths`）；`link/ui.py` 顶部模块 docstring 与 `_Handler` 类 docstring 里的"十三条 POST／十七个请求"；`link/ui.py:631` 的 `POST_ROUTES` 注释。
- `link/static/*.js` 每个文件不许到 800 行（`tests/test_ui.py:1515` 钉着；`forms.js` 现在 689 行）。
- 页面里 `fetch(` 只能出现一次（全走 `request()`）——新接口照现有写法用 `post()`。
- 文案（弹层标题／说明／按钮／名单行）与测试字面量**逐字互对**；名单行的文字照 `openFlowForm`（`forms.js:646`）的写法 `label.append(box, ' ' + 文字)`，所以 `textContent` 带前导空格。
- 注释与 docstring 用中文，笔法照邻近代码（`create_group`、`_cmd_connect`、`openFlowForm`）。

## Review Focus

spec 没写、但实现出来最容易被这几类输入咬到的地方；每一条都在所属任务的测试里钉住。

1. **只有单向的边**（终端 `link connect --one-way` 留下的）：点两个框必须走"补成双向"，绝不能删掉它；已直连标记与拆线名单也不收它。
2. **同名／自己接自己**（`{'a': 'A', 'b': 'A'}`）：400，`edges/` 里不能出现 `A__A.json`。
3. **同一个动作连点两下**（详情弹层的提交、图上的确认）：只落一条边、只发一条 topo——两家都走 `sendForm` 里那道 `modalBusy` 闸门，Task 3 的 `test_submitting_twice_posts_once` 钉住它。
4. **名字过不了 `valid_key`**（`{'a': 'A', 'b': '../x'}`）：404，`edges/` 之外（含数据根）不许出现文件。
5. **拆线把工作流拆散**：写成功后页面不崩，选中留在第一个框所在的新工作流上，左栏条数对。

---

### Task 1: `ops.wire` / `ops.unwire`

**Files:**
- Modify: `link/ops.py`（`create_group` 之后，约 502 行）
- Test: `tests/test_ops.py`（`TestCreateGroup` 之后，约 555 行；基类 `_NamesFileTest` 在 94 行，`read_json`/`write_json` 本文件已 import）

**Interfaces:**
- Consumes: `link.store.Store.add_edge(a, b)`、`remove_edge(a, b)`、`enqueue_topo(names)`；`link.ported.valid_key`（`ops.py` 已 import）。
- Produces: `ops.wire(store, a, b) -> {'from': a, 'to': b}`、`ops.unwire(store, a, b) -> {'from': a, 'to': b}`；两者都抛 `ops.Invalid`（类型不对、空串、`a == b`）与 `ops.NotFound`（没注册或名字过不了 `valid_key`）。

- [ ] **Step 1: 写失败的测试**

在 `tests/test_ops.py` 的 `TestCreateGroup` 类之后追加：

```python
class TestWire(_NamesFileTest):
    """wire／unwire：双向落边＋一条 topo 事件；拆线两条边都删；校验照 create_group。"""

    def setUp(self):
        super().setUp()
        for name, sid in (('A', 'sid-A'), ('B', 'sid-B')):
            self.store.register(name, sid, 'local', '')

    def _edge_files(self):
        return sorted(p.name for p in self.store.edges_dir.glob('*.json'))

    def test_wire_writes_both_directions_and_one_topo(self):
        self.assertEqual(ops.wire(self.store, 'A', 'B'), {'from': 'A', 'to': 'B'})
        self.assertEqual(self._edge_files(), ['A__B.json', 'B__A.json'])
        self.assertEqual([read_json(p)['names'] for p in self.store.pending('topo')], [['A', 'B']])

    def test_wire_completes_a_one_way_edge_and_leaves_it_in_place(self):
        # 终端留下的单向（A → B）：wire 把缺的那条补上，变成双向
        self.store.add_edge('A', 'B', one_way=True)
        self.assertEqual(ops.wire(self.store, 'A', 'B'), {'from': 'A', 'to': 'B'})
        self.assertEqual(self._edge_files(), ['A__B.json', 'B__A.json'])

    def test_unwire_removes_both_directions_and_emits_topo(self):
        self.store.add_edge('A', 'B')
        self.assertEqual(ops.unwire(self.store, 'A', 'B'), {'from': 'A', 'to': 'B'})
        self.assertEqual(self._edge_files(), [])
        self.assertEqual([read_json(p)['names'] for p in self.store.pending('topo')], [['A', 'B']])

    def test_unwire_without_an_edge_is_not_an_error(self):
        self.assertEqual(ops.unwire(self.store, 'A', 'B'), {'from': 'A', 'to': 'B'})
        self.assertEqual(self._edge_files(), [])
        self.assertEqual(len(self.store.pending('topo')), 1)          # 拆了个不在的：照样发一条 topo

    def test_bad_names_are_invalid_or_not_found(self):
        for a, b in (('A', 'A'), ('A', ''), (5, 'B'), ('A', None), (['A'], 'B')):
            with self.subTest(a=a, b=b, call='wire'), self.assertRaises(ops.Invalid):
                ops.wire(self.store, a, b)
            with self.subTest(a=a, b=b, call='unwire'), self.assertRaises(ops.Invalid):
                ops.unwire(self.store, a, b)                          # 拆线走同一段校验
        write_json(self.store.root / 'x.json', {'name': 'x'})         # 界外有同名文件：注册检查不能形同虚设
        for a, b in (('A', 'ghost'), ('ghost', 'A'), ('A', '../x')):
            with self.subTest(a=a, b=b), self.assertRaises(ops.NotFound):
                ops.wire(self.store, a, b)
        with self.assertRaises(ops.NotFound):
            ops.unwire(self.store, 'A', 'ghost')
        self.assertEqual(self._edge_files(), [])
        self.assertEqual(self.store.pending('topo'), [])
```

- [ ] **Step 2: 跑一遍确认它是红的**

Run: `python -m pytest tests/test_ops.py::TestWire -q`
Expected: FAIL —— `AttributeError: module 'link.ops' has no attribute 'wire'`

- [ ] **Step 3: 实现**

在 `link/ops.py` 的 `create_group` 之后加三个函数（`_check_pair` 是连线与拆线共用的那段校验，不抄两份）：

- `_check_pair(store, a, b) -> None`：`isinstance(a, str) and isinstance(b, str)` 且都非空，否则 `Invalid('两个名字都要是非空字符串')`；`a == b` → `Invalid('不能把自己接到自己')`；再逐个 `not valid_key(name) or store.agent(name) is None` → `NotFound('没有这个 agent：%s' % name)`。
- `wire(store, a, b) -> dict`：`_check_pair` → `store.add_edge(a, b)` → `store.enqueue_topo([a, b])` → `return {'from': a, 'to': b}`。
- `unwire(store, a, b) -> dict`：`_check_pair` → `store.remove_edge(a, b)` → `store.enqueue_topo([a, b])` → `return {'from': a, 'to': b}`。

docstring 各写清：`wire` 是界面的「连线」（两个方向都写，只有一边时补上缺的那条），`unwire` 是「拆线」（两个方向的文件都删，本来没有也静默成功）。

- [ ] **Step 4: 跑一遍确认是绿的**

Run: `python -m pytest tests/test_ops.py -q`
Expected: PASS（含新类 5 条）

- [ ] **Step 5: 提交**

```bash
git add link/ops.py tests/test_ops.py
git commit -m "feat(ops): wire／unwire —— 给两个 agent 接双向线、拆线（界面的连线用）"
```

---

### Task 2: 两条写接口 `/api/wire/create`、`/api/wire/delete`

**Files:**
- Modify: `link/ui.py`（`POST_ROUTES` 631-636、`do_POST` 的路由表 695-706、`_group_create` 之后约 1212 行加两个处理函数、模块 docstring 2-5 与 56 行、类 docstring 645 行、631 行注释）
- Modify: `tests/test_ui.py`（`test_post_routes_and_methods` 821-829 的整表与注释）
- Test: `tests/test_ui.py`（`_ServerTest` 的 `test_group_create_route` 之后，1226 行）

**Interfaces:**
- Consumes: Task 1 的 `ops.wire` / `ops.unwire`；`self._read_json_body()`、`self._json()`、`self.server.report_state_error()`（`_group_create` 同款）。
- Produces: `POST /api/wire/create` 与 `POST /api/wire/delete`，请求体 `{a, b}`（缺 `a` 或 `b` → 400 `'请求体不是 JSON 对象'`）。

- [ ] **Step 1: 写失败的测试**

在 `tests/test_ui.py` 的 `_ServerTest.test_group_create_route`（1211 行）之后追加；同时把 `test_post_routes_and_methods`（821 行）里的整表与注释改成十五条：

```python
    def test_wire_routes(self):
        self.store.register('B', 'sid-B', 'local', '')
        # 请求体缺 a／b：400（与建群缺 members 同一句）
        self.assertEqual(self._write('/api/wire/create', {'a': 'A'}),
                         (400, {'error': '请求体不是 JSON 对象'}))
        # 同一个名字、不是字符串、空串：400 参数不合法，什么都不落
        for body in ({'a': 'A', 'b': 'A'}, {'a': 5, 'b': 'B'}, {'a': 'A', 'b': ''}):
            with self.subTest(body=body):
                self.assertEqual(self._write('/api/wire/create', body), (400, {'error': '参数不合法'}))
        # 没注册：404，一条边、一条 topo 都不落
        for path in ('/api/wire/create', '/api/wire/delete'):
            with self.subTest(path=path):
                self.assertEqual(self._write(path, {'a': 'A', 'b': 'ghost'}),
                                 (404, {'error': '没有这个 agent'}))
        self.assertEqual(list(self.server.store.edges_dir.glob('*.json')), [])
        self.assertEqual(self.server.store.pending('topo'), [])
        # 连线：两个方向都落边
        self.assertEqual(self._write('/api/wire/create', {'a': 'A', 'b': 'B'}),
                         (200, {'ok': True, 'from': 'A', 'to': 'B'}))
        self.assertEqual(sorted(p.name for p in self.server.store.edges_dir.glob('*.json')),
                         ['A__B.json', 'B__A.json'])
        # 拆线：两条边都删；边不在也照回 200（幂等）
        self.assertEqual(self._write('/api/wire/delete', {'a': 'A', 'b': 'B'}),
                         (200, {'ok': True, 'from': 'A', 'to': 'B'}))
        self.assertEqual(list(self.server.store.edges_dir.glob('*.json')), [])
        self.assertEqual(self._write('/api/wire/delete', {'a': 'A', 'b': 'B'}),
                         (200, {'ok': True, 'from': 'A', 'to': 'B'}))
```

- [ ] **Step 2: 跑一遍确认它是红的**

Run: `python -m pytest tests/test_ui.py -q -k "wire_routes or post_routes_and_methods"`
Expected: FAIL —— `/api/wire/create` 回 404，且整表断言不等

- [ ] **Step 3: 实现**

- `POST_ROUTES` 末尾（`'/api/harness/retry'` 之后）加 `'/api/wire/create', '/api/wire/delete'`；`do_POST` 的路由表照样加两条映射到 `self._wire_create` / `self._wire_delete`；631 行注释与模块 docstring 2-5／56 行、类 docstring 645 行的"十三条 POST／十七个请求"改成"十五条 POST／十九个请求"。
- 处理函数放在 `_group_create` 之后，共用一个 `_wire(action)`（`action` 是 `ops.wire` 或 `ops.unwire`）：`_read_json_body()` → 缺 `a` 或 `b` 回 400 `'请求体不是 JSON 对象'` → `action(self.server.store, req['a'], req['b'])` 按 `Invalid`/`NotFound`/其它异常回 400/404/500（逐字见 Global Constraints）→ 成功清 `self.server.last_state_error = None` 并回 `{'ok': True, 'from': ..., 'to': ...}`。两个薄壳：

```python
    def _wire_create(self) -> None:
        self._wire(ops.wire)

    def _wire_delete(self) -> None:
        self._wire(ops.unwire)
```

- 顺带按现有笔法写两个 docstring（参数、四种回应的文案）。

- [ ] **Step 4: 跑一遍确认是绿的**

Run: `python -m pytest tests/test_ui.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add link/ui.py tests/test_ui.py
git commit -m "feat(ui): /api/wire/create 与 /api/wire/delete 两条写接口"
```

---

### Task 3: agent 详情里的「连线到…」「拆线…」（做法 A）

**Files:**
- Modify: `link/static/index.html`（`#pane-agent` 的 `.actions`，51-53 行）
- Modify: `link/static/app.js`（45-46 行的 `$` 常量旁边；文件末尾加四个共用纯函数）
- Modify: `link/static/boot.js`（两个 `addEventListener`，与 `deleteEl` 那行并排）
- Modify: `link/static/contacts.js`（`renderAgentDetail`，468-482 行：两处置灰）
- Modify: `link/static/forms.js`（`openFlowForm` 之后加两个弹层）
- Modify: `link/static/ui.css`（`.actions` 里并排按钮的间距；有 `.btn` 就够，视觉微调留给你）
- Test: `tests/test_ui_page.py`（新类 `TestWireDetail`、`TestWireDetailAlone`）
- Test: `tests/test_ui.py`（`test_page_fetches_only_known_api_paths` 的白名单与"页面上要出现"那段）

**Interfaces:**
- Consumes: Task 2 的两条接口；快照的 `state.groups[].members` / `.wires`（`wires` 是带方向的 `{from, to}` 数组）。
- Produces（放 `app.js`，Task 4 也用；纯函数、不碰 DOM）：
  - `wiresOf(name) -> Array<{from, to}>`：`name` 所在工作流的接线；不在任何工作流里给 `[]`。
  - `hasAnyWire(a, b) -> bool`：两个方向**任一条**在。
  - `isDirect(a, b) -> bool`：两个方向**都在**。
  - `blocksAfterDrop(members, wires, a, b) -> Array<Array<name>>`：把 `a`、`b` 之间的两条边去掉后，`members` 按剩下的边分成的块（块内成员排序，块间按各自最小的成员排序）；算法照 `ui.py:158` 的 `_groups`（把 agent 当点、接线当无向线，BFS）。

- [ ] **Step 1: 写失败的测试**

在 `tests/test_ui_page.py` 末尾追加（`json` 本文件已 import）：

```python
class TestWireDetail(UiChromeCase):
    """agent 详情里的「连线到…」「拆线…」：弹层、提交、置灰。"""

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '甲')
        self.store.register('B', 'sid-B', 'local', '乙')
        self.store.register('C', 'sid-C', 'local', '丙')
        self.store.add_edge('A', 'B')                      # A 与 B 已双向直连
        self.open_ui()

    def open_detail(self, name):
        self.js("[...document.querySelectorAll('#contacts .row')].find("
                "(r) => r.dataset.pick === %s).click()" % json.dumps(name))
        self.wait("!document.getElementById('pane-agent').hidden")

    def pick(self, value):
        """把弹层里 value 那个单选项选上。"""
        self.js("(() => { const i = [...document.querySelectorAll('#modal input')]"
                ".find((x) => x.value === %s); i.checked = true;"
                " i.dispatchEvent(new Event('change', {bubbles: true})); return 0; })()"
                % json.dumps(value))

    def edges(self):
        return sorted(p.name for p in self.store.edges_dir.glob('*.json'))

    def test_wire_dialog_marks_direct_partners_and_wires_the_chosen_one(self):
        self.open_detail('A')
        self.click('#agent-wire')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.texts('#modal .check'), [' B 已直连', ' C'])
        self.pick('C')
        self.click_modal_button('连线')
        self.wait("document.getElementById('modal').hidden")
        self.assertEqual(self.edges(), ['A__B.json', 'A__C.json', 'B__A.json', 'C__A.json'])

    def test_unwire_dialog_lists_direct_partners_only_and_says_how_it_splits(self):
        self.store.register('D', 'sid-D', 'local', '丁')
        self.store.add_edge('B', 'D')                      # A–B–D 一个工作流；A 只和 B 双向直连
        self.wait("document.querySelectorAll('#contacts .row').length === 4")   # 等页面拿到新边：分成几块要按新名单算
        self.open_detail('A')
        self.click('#agent-unwire')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.texts('#modal .check'), [' B'])
        self.assertIn('拆完这个工作流会分成两块：A ／ B、D',
                      self.js("document.querySelector('#modal .form-sub').textContent"))
        self.pick('B')
        self.click_modal_button('拆线')
        self.wait("document.getElementById('modal').hidden")
        self.assertEqual(self.edges(), ['B__D.json', 'D__B.json'])

    def test_a_one_way_edge_is_not_offered_as_a_direct_partner(self):
        self.store.add_edge('C', 'A', one_way=True)         # 终端留下的单向：C → A
        self.open_detail('A')
        self.click('#agent-unwire')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.texts('#modal .check'), [' B'])   # 单向的不算已直连，列不出来
        self.click_modal_button('取消')

    def test_unwire_is_greyed_when_nothing_is_direct(self):
        self.open_detail('C')                               # C 谁也不直连
        self.assertEqual(self.js("document.getElementById('agent-unwire').disabled"), True)
        self.assertEqual(self.js("document.getElementById('agent-wire').disabled"), False)

    def test_submitting_twice_posts_once(self):
        self.open_detail('A')
        self.click('#agent-wire')
        self.wait("!document.getElementById('modal').hidden")
        self.pick('C')
        self.click_modal_button('连线')
        self.click_modal_button('连线')                     # 连点第二下：modalBusy 挡住
        self.wait("document.getElementById('modal').hidden")
        self.assertEqual(self.edges(), ['A__B.json', 'A__C.json', 'B__A.json', 'C__A.json'])
        self.assertEqual(len(self.store.pending('topo')), 1)


class TestWireDetailAlone(UiChromeCase):
    """router 上只有一个 agent：「连线到…」置灰（没有别人可接）。"""

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '甲')
        self.open_ui()

    def test_wire_button_is_greyed_with_nobody_to_connect_to(self):
        self.js("document.querySelector('#contacts .row').click()")
        self.wait("!document.getElementById('pane-agent').hidden")
        self.assertEqual(self.js("document.getElementById('agent-wire').disabled"), True)
        self.assertEqual(self.js("document.getElementById('agent-unwire').disabled"), True)
```

同时改 `tests/test_ui.py` 的 `test_page_fetches_only_known_api_paths`：`allowed` 集合里加 `'/api/wire/create'`、`'/api/wire/delete'`；下面那段"写接口页面上都有"的路径元组里也加这两条。

- [ ] **Step 2: 跑一遍确认它是红的**

Run: `python -m pytest tests/test_ui_page.py -q -k "WireDetail" tests/test_ui.py -k "known_api_paths"`
Expected: FAIL —— `document.getElementById('agent-wire')` 是 `null`

- [ ] **Step 3: 实现**

- `index.html`：`.actions` 里在「删除」左边加

```html
        <button type="button" id="agent-wire" class="btn">连线到…</button>
        <button type="button" id="agent-unwire" class="btn">拆线…</button>
```

- `app.js`：`const wireEl = $('agent-wire'), unwireEl = $('agent-unwire');`（放 `deleteEl` 那行旁边）；文件末尾加那四个纯函数。
- `boot.js`：`wireEl.addEventListener('click', openWireForm);` 与 `unwireEl.addEventListener('click', openUnwireForm);`。
- `contacts.js` 的 `renderAgentDetail`（末尾，`agent-groups` 那行之后）：

```js
  const others = allAgents().filter((a) => a.name !== agent.name);
  wireEl.disabled = others.length === 0;
  unwireEl.disabled = !others.some((a) => isDirect(agent.name, a.name));
```

- `forms.js`：照 `openFlowForm`（646 行）的写法加 `openWireForm` / `openUnwireForm`。钉死的部分：
  - 都是**单选**（`box.type = 'radio'; box.name = 'wire'; box.value = a.name;`），`label.check` 里 `label.append(box, ' ' + 文字)`，外层 `<div class="checks">` 与 `<div class="field">`（`field-label` 写「接到谁」／「拆掉哪一条」）。
  - `openWireForm`：名单＝`allAgents()` 去掉自己，文字＝`名字 + (isDirect(me, 名字) ? ' 已直连' : '')`；`buildForm('连线到…', '接一条双向线：两个方向都能发消息', [listBox], '连线', doSubmit)`；一个都没选 → `formError(parts, '先选一个 agent')`；提交 `sendForm('/api/wire/create', {a: me, b: chosen.value}, parts)`。
  - `openUnwireForm`：名单＝只收与 `me` **双向直连**的人（`isDirect(me, 名字)`），文字就是名字；说明按本地算的结果二选一——会分开写 `'拆完这个工作流会分成两块：' + blocks.map((b) => b.join('、')).join(' ／ ')`，不分开写 `'拆完这些人还在同一个工作流里（其余成员没动）'`；`buildForm('拆线…', 说明, [listBox], '拆线', doSubmit)`；提交 `sendForm('/api/wire/delete', {a: me, b: chosen.value}, parts)`。
  - 两个弹层都从 `picked.contacts` 取自己（照 `deleteAgentClick` 的取法），`modalBusy || !state || !picked.contacts` 时直接返回。
- `ui.css`：`.actions` 里并排几个按钮之间补一点间距（`.actions .btn { margin-right: 8px; }` 之类，看着顺眼为准）。

- [ ] **Step 4: 跑一遍确认是绿的**

Run: `python -m pytest tests/test_ui_page.py -q -k "WireDetail"`
Expected: PASS（含新类 6 条）

Run: `python -m pytest tests/test_ui.py -q`
Expected: PASS（含改了白名单的 `test_page_fetches_only_known_api_paths`）

- [ ] **Step 5: 提交**

```bash
git add link/static/index.html link/static/app.js link/static/boot.js link/static/contacts.js \
        link/static/forms.js link/static/ui.css tests/test_ui_page.py tests/test_ui.py
git commit -m "feat(ui): agent 详情的「连线到…」与「拆线…」"
```

---

### Task 4: 排布图上点两个框（做法 B）

**Files:**
- Modify: `link/static/index.html`（`<div id="flow-canvas"></div>` 之后加提示行）
- Modify: `link/static/app.js`（`const diagramHintEl = $('diagram-hint');`，放 `flowCanvasEl` 那行旁边）
- Modify: `link/static/workflow.js`（排布图那一节：选中态、点选、确认弹层、动作后选中）
- Modify: `link/static/forms.js`（`sendForm` 加一个可选的 `onOk`，见 Step 3——现有三个调用点原样不动）
- Modify: `link/static/ui.css`（`.dg-box.pick rect` 的高亮、`#diagram-hint` 的样式）
- Test: `tests/test_ui_page.py`（新类 `TestDiagramWire`、`TestDiagramOneWay`）

**Interfaces:**
- Consumes: Task 3 放进 `app.js` 的 `hasAnyWire` / `isDirect` / `blocksAfterDrop`；Task 2 的两条接口；`buildForm` / `sendForm` / `openModal` / `closeModal`（`forms.js`）。
- Produces: `#diagram-hint`（提示行元素，`hidden` 默认真）；`g.dg-box` 上的 `pick` 类（选中态）。

- [ ] **Step 1: 写失败的测试**

在 `tests/test_ui_page.py` 末尾追加：

```python
class TestDiagramWire(UiChromeCase):
    """排布图上点两个框：补一条直连、拆掉一条直连、选中与取消。"""

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')
        self.store.register('C', 'sid-C', 'local', '')
        self.store.add_edge('A', 'B')
        self.store.add_edge('B', 'C')                       # A–B–C 一个工作流；A 与 C 之间没有直连
        self.open_ui()
        self.click('#tab-workflow')
        self.wait("document.querySelectorAll('#flows .row').length === 1")
        self.js("document.querySelector('#flows .row').click()")
        self.wait("document.querySelectorAll('#flow-canvas .dg-box').length === 3")

    def click_box(self, name):
        self.js("document.querySelector('#flow-canvas .dg-box[data-name=%s] rect')"
                ".dispatchEvent(new MouseEvent('click', {bubbles: true}))" % json.dumps(name))

    def box_class(self, name):
        return self.js("document.querySelector('#flow-canvas .dg-box[data-name=%s]').getAttribute('class')"
                       % json.dumps(name))

    def test_two_boxes_without_a_wire_get_a_direct_one_and_the_selection_clears(self):
        self.click_box('A')
        self.assertEqual(self.box_class('A'), 'dg-box pick')
        self.assertEqual(self.js("document.getElementById('diagram-hint').hidden"), False)
        self.assertIn('再点一个框', self.js("document.getElementById('diagram-hint').textContent"))
        self.click_box('C')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.js("document.querySelector('#modal h2').textContent"), '给 A 和 C 补一条直连')
        self.click_modal_button('连线')
        self.wait("document.querySelectorAll('#flow-canvas .dg-arrow').length === 6")   # 3 对 × 两个方向
        self.assertEqual(sorted(self.store.out_edges('A')), ['B', 'C'])
        self.assertEqual(self.box_class('A'), 'dg-box')                                  # 成功之后选中清掉
        self.assertEqual(self.js("document.getElementById('diagram-hint').hidden"), True)

    def test_cancelling_keeps_the_first_box_picked(self):
        self.click_box('A')
        self.click_box('C')
        self.wait("!document.getElementById('modal').hidden")
        self.click_modal_button('取消')
        self.wait("document.getElementById('modal').hidden")
        self.assertEqual(self.box_class('A'), 'dg-box pick')                             # 取消：先点的那个还选着
        self.assertIn('再点一个框', self.js("document.getElementById('diagram-hint').textContent"))

    def test_clicking_the_same_box_or_the_blank_canvas_clears_the_pick(self):
        self.click_box('A')
        self.click_box('A')
        self.assertEqual(self.box_class('A'), 'dg-box')
        self.click_box('A')
        self.js("document.querySelector('#flow-canvas svg')"
                ".dispatchEvent(new MouseEvent('click', {bubbles: true}))")
        self.assertEqual(self.box_class('A'), 'dg-box')

    def test_two_directly_wired_boxes_get_unwired_and_the_flow_splits(self):
        self.click_box('A')
        self.click_box('B')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.js("document.querySelector('#modal h2').textContent"), '拆掉 A 与 B 的直连')
        self.assertIn('拆完这个工作流会分成两块：A ／ B、C',
                      self.js("document.querySelector('#modal .form-sub').textContent"))
        self.click_modal_button('拆线')
        self.wait("document.querySelectorAll('#flows .row').length === 2")               # B、C 一个工作流 ＋ 单飞的 A
        self.assertEqual(self.store.out_edges('A'), [])
        self.assertEqual(sorted(self.store.out_edges('B')), ['C'])
        # 选中留在第一个框那边（拆散之后 A 成了"一个人的工作流"）
        self.wait("document.getElementById('flow-title').textContent === 'A 未接线'")

    def test_a_lone_box_does_nothing(self):
        self.store.register('L', 'sid-L', 'local', '')
        self.wait("document.querySelectorAll('#flows .row').length === 2")
        self.js("[...document.querySelectorAll('#flows .row')].find((r) => r.dataset.pick === 'L').click()")
        self.wait("document.querySelectorAll('#flow-canvas .dg-box').length === 1")
        self.click_box('L')
        self.assertEqual(self.box_class('L'), 'dg-box')
        self.assertEqual(self.js("document.getElementById('diagram-hint').hidden"), True)
        self.assertEqual(self.js("document.getElementById('modal').hidden"), True)


class TestDiagramOneWay(UiChromeCase):
    """图上点两个框遇到终端留下的单向边：补成双向，不删它。"""

    def setUp(self):
        self.start_ui()
        self.store.register('C', 'sid-C', 'local', '')
        self.store.register('D', 'sid-D', 'local', '')
        self.store.add_edge('C', 'D', one_way=True)          # 终端留下的单向：C → D
        self.open_ui()
        self.click('#tab-workflow')
        self.wait("document.querySelectorAll('#flows .row').length === 1")
        self.js("document.querySelector('#flows .row').click()")
        self.wait("document.querySelectorAll('#flow-canvas .dg-box').length === 2")

    def click_box(self, name):
        self.js("document.querySelector('#flow-canvas .dg-box[data-name=%s] rect')"
                ".dispatchEvent(new MouseEvent('click', {bubbles: true}))" % json.dumps(name))

    def test_a_one_way_wire_is_completed_into_both_directions(self):
        self.click_box('C')
        self.click_box('D')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.js("document.querySelector('#modal h2').textContent"), '把 C 和 D 补成双向')
        self.assertIn('现在只有 C → D 这一条', self.js("document.querySelector('#modal .form-sub').textContent"))
        self.click_modal_button('补成双向')
        self.wait("document.getElementById('modal').hidden")
        self.assertEqual(sorted(self.store.out_edges('D')), ['C'])      # 反方向那条补上了
        self.assertEqual(sorted(self.store.out_edges('C')), ['D'])
```

- [ ] **Step 2: 跑一遍确认它是红的**

Run: `python -m pytest tests/test_ui_page.py -q -k "DiagramWire or DiagramOneWay"`
Expected: FAIL —— `document.getElementById('diagram-hint')` 是 `null`

- [ ] **Step 3: 实现**

- `index.html`：`#flow-canvas` 之后加 `<div id="diagram-hint" class="diagram-hint" hidden></div>`；`app.js` 里加 `const diagramHintEl = $('diagram-hint');`。
- `workflow.js` 的排布图那一节加一个选中态与点选：
  - 模块级 `let pickedBox = null;`（选中的框名）。`forgetDiagram()` 里一并清掉。
  - `buildDiagram` 里给每个 `g.dg-box` 挂 `click`：第一次（`pickedBox === null`）选中这一个（`pickedBox = name`、加 `pick` 类、提示行写成 `'再点一个框：和 ' + name + ' 连线／拆线'` 并显出来）；再点**同一个**框或点图上的空白（svg 上的 click，判断 `event.target.closest('.dg-box')` 为空）＝清空。成员不足两个的图点框不做任何事。
  - 点第二个框按三种情况（`isDirect(a, b)` / `hasAnyWire(a, b)`）开一个 `buildForm` 的确认弹层，说明里按单向边那节写清：
    - 都没有边 → 标题 `'给 A 和 B 补一条直连'`，说明 `'两个方向都能发消息（双向）'`，按钮 `'连线'` → `/api/wire/create`
    - 只有一个方向 → 标题 `'把 A 和 B 补成双向'`，说明 `'现在只有 A → B 这一条（终端接的单向线），补上反方向那条'`（方向按实际那一条写），按钮 `'补成双向'` → `/api/wire/create`
    - 两个方向都在 → 标题 `'拆掉 A 与 B 的直连'`，说明按 `blocksAfterDrop` 的结果二选一（会分开写 `'拆完这个工作流会分成两块：' + 各块.join('、') 用 ' ／ ' 相连`，不分开写 `'拆完这些人还在同一个工作流里（其余成员没动）'`），按钮 `'拆线'` → `/api/wire/delete`
  - 上面三处标题与说明里的 `A`／`B` 都是**点的那两个框的名字，按点击顺序拼进去**（先点的在前，测试钉的就是这个顺序）；单向那句里的箭头按实际存在的那一条写（`C → D` 还是 `D → C`）。
  - 弹层提交走 `sendForm` 那套（`modalBusy` 挡住连点）；**取消保留**选中（`buildForm` 的取消只 `closeModal`，所以选中态不动）。
  - `sendForm`（`forms.js:108`）加第四个可选参数 `onOk`：成功那条路上 `closeModal()` 之后、`poll()` 之前调它一次（现有三个调用点不传，行为不变）。图上的提交把"清选中 + 改 `picked.workflow`"放进 `onOk`：
    - 清选中：`pickedBox = null`、提示行收起来（`poll()` 之后的那次重画会照 `pickedBox` 把 `pick` 类补上，所以**`buildDiagram` 里要按 `pickedBox` 把选中态重新画出来**——不然每 2 秒一次的轮询重画会把选中弄丢）。
    - 拆线成功会把工作流拆散：`picked.workflow` 改成**第一个框所在的那个新工作流**的编号（本地用 `blocksAfterDrop` 算：块里只剩它自己就是那个 agent 名，否则 `','.join(块成员)`），别让右栏掉回"点左边的一个工作流"。放 `onOk` 里是因为它得赶在 `poll()` 的 `render()` 之前。
  - 连线成功不换工作流（同一个块，成员没变），只清选中。
- `ui.css`：`.dg-box.pick rect { stroke: var(--green); stroke-width: 2.5; }`（与 `.dg-box.on` 同款观感）；`.diagram-hint { padding: 8px 24px 0; color: var(--muted); font-size: 12px; }`。

- [ ] **Step 4: 跑一遍确认是绿的**

Run: `python -m pytest tests/test_ui_page.py -q`
Expected: PASS（含新类 6 条）

- [ ] **Step 5: 提交**

```bash
git add link/static/index.html link/static/app.js link/static/workflow.js link/static/ui.css tests/test_ui_page.py
git commit -m "feat(ui): 排布图上点两个框连线／拆线（单向补成双向）"
```

---

### Task 5: 全量回归与交给用户的两步

**Files:** 无（只跑）

**Interfaces:**
- Consumes: Task 1-4 的全部改动。

- [ ] **Step 1: 改动前先取基线（在 Task 1 之前做一次就够；若已经开工，用 `git stash` 或看一眼 `git log` 里 Task 1 之前那个提交上跑的数）**

Run: `python -m pytest -q 2>&1 | tail -3`
Expected: 全绿，记下 `N passed`（本机 2026-12-14 在 `9ed6f81` 上实测：**1083 passed, 1 skipped, 353 subtests passed**，耗时约 4 分钟；页面测试要本机有 Chrome，没有会 skip 而不是失败）。

- [ ] **Step 2: 改动之后全量测试**

Run: `python -m pytest -q 2>&1 | tail -3`
Expected: 全绿，条数＝基线 ＋ Task 1（5）＋ Task 2（1）＋ Task 3（6）＋ Task 4（6）＝ **+18**。有一条红就停下来修，别往下走。

- [ ] **Step 3: 钉住的字面量与 800 行**

Run: `python -m pytest tests/test_ui.py -q -k "800 or post_routes or known_api_paths"`
Expected: PASS（`forms.js`／`workflow.js` 都还在 800 行以内；`POST_ROUTES` 整表与页面 `/api/` 白名单都是十五条）

- [ ] **Step 4: 新链路连起来跑一遍（防"单跑绿、一起跑红"）**

Run: `python -m pytest tests/test_ops.py::TestWire -q`
Run: `python -m pytest tests/test_ui.py -q -k "wire_routes or post_routes_and_methods or known_api_paths"`
Run: `python -m pytest tests/test_ui_page.py -q -k "WireDetail or DiagramWire or DiagramOneWay"`
Expected: 三条都 PASS

- [ ] **Step 5: 留给用户的两步（写下来交给用户，不自己代劳）**

① 在托盘界面里点开一个 agent，用「连线到…」接上另一个，再看工作流页的排布图上多出来的那根箭头；② 在图上点这两个框，确认把它拆掉。这两步要人看着屏幕，由用户做。
