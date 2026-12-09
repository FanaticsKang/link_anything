# 移除 WorkBuddy 桥 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 WorkBuddy 桥从 main 连根移除——代码、界面页签、测试、文档全不留；生产数据与机器侧注册随之清干净。

**Architecture:** 分支 `rm-workbuddy-bridge` 上按"先摘消费者、后删被消费者"的顺序净删除（界面 → cli/ops → router → 模块全家 → 服务过滤），每个任务结束全量测试保持绿。通用 CDP 客户端层是唯一例外：它被页面测试夹具共用，搬进 `tests/cdp.py` 而不是陪葬。机器侧清理在代码全部落地后按 spec §5 顺序执行。

**Tech Stack:** Python 3.12.9 标准库；测试一律 `python -m unittest`（本仓库无 pytest）。

**Spec:** `docs/superpowers/specs/2026-12-09-remove-workbuddy-bridge-design.md`（计划随它走；执行者两份都读。spec §7 之外补了一条裁定 8——CDP 通用件的去处，见下）。

## Global Constraints

- Python 全路径：`C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe`；**没有 pytest**，一律 `python -m unittest …`，在仓库（worktree）根目录跑。
- 全量：`python -m unittest discover -s tests -t .`（基线 main＝1103 全绿，约 5 分钟）。**每个任务末尾跑一次全量**，通过口径＝零失败零错误；删后总数下降属预期。
- 在 worktree（分支 `rm-workbuddy-bridge`）里改，不碰主检出——主检出的 `link/` 是活代码（生产 router 可能正从旁运行）。
- 50% 重构线已预检不会触发（ui.py≈4%、router.py≈12%、cli.py≈2%）：全部就地删改，不整文件重写、不备份原文件。
- 提交信息沿用仓库惯例：`refactor(bridge): …`／`docs(bridge): …` 等带 scope 的中文单行。
- 历史文档原样保留：`docs/superpowers/specs/2026-12-01-workbuddy-model-bridge-design.md`、对应 plan、其他 spec/plan 里提到桥的段落——它们记录当时的事实，一律不动。
- 终验 grep 口径：仓库内 `grep -ri workbuddy` 在**排除 `docs/superpowers/` 与 `.git/` 后零命中**（Task 7 逐字执行）。

## Review Focus

1. **删后残留引用**（ImportError/AttributeError，或注释里指向已删符号）——每任务全量绿兜底运行时，Task 7 的两条 grep 兜底字面残留。测试：Task 7 步 2-3。
2. **serve 收尾的非桥行为回归**（syncer 最先收、停止标记两条退出路径、心跳节流）——test_router 里留存的 serve 用例（`test_serve_starts_and_stops_sync_supervisor`、`test_serve_sweeps_after_routing_every_round`、`test_serve_clears_stale_stop_flag_on_start`、`test_serve_exits_when_stop_requested`、`test_serve_stop_flag_oserror_propagates_unlogged`）必须原样绿、只许删不许改断言。测试：Task 3 步 5。
3. **uichrome 搬家后页面测试语义变化**（找不到 Chrome 时整类 skip、READY 真等初始化）——`from tests.wbchrome import CHROME, free_port, http_get` 搬入后 `python -m unittest tests.test_ui_page` 全量必须与搬家前同数同果。测试：Task 4 步 7。
4. **页面契约遗留 needle**（`tab-bridge`、`pane-bridge`、`bridge.js`、JS_FILES、POST 白名单）——index.html 删什么，test_ui.py 的页面契约断言同步删什么，两边的名单逐字对齐。测试：Task 1 步 8。
5. **生产清理越界**（误删 `sync/` 状态、provider_config 漂移时硬改）——Task 8 只删清单上的文件、备份先行、`--remove` 报漂移就走它给的手动三步。

---

### Task 1: 界面摘除——三页签变两页签

**Files:**
- Modify: `link/static/index.html`、`link/ui.py`、`link/static/contacts.js`、`tests/test_ui.py`、`tests/test_ui_page.py`
- Delete: `link/static/bridge.js`
- Create（拷入）: `docs/superpowers/specs/2026-12-09-remove-workbuddy-bridge-design.md`、`docs/superpowers/plans/2026-12-09-remove-workbuddy-bridge.md`

**Interfaces:**
- Produces: `ui.snapshot()` 返回里不再有 `'bridge'` 键（Task 1 之后所有消费者按此为准）；页面契约＝两页签（`tab-contacts`、`tab-workflow`）。
- 保留不动：`ui.py` 的 `_is_service`（371-375）与 99 行 import 里的 `SERVICE_SID_PREFIX`——Task 5 才拆。

- [ ] **Step 1: 把两份文档拷入 worktree 并提交**

主检出的 spec 与本计划是未跟踪文件，worktree 里没有。按原路径拷入后：

```bash
git add docs/superpowers/specs/2026-12-09-remove-workbuddy-bridge-design.md docs/superpowers/plans/2026-12-09-remove-workbuddy-bridge.md
git commit -m "docs(bridge): WorkBuddy 桥移除的设计与计划"
```

- [ ] **Step 2: 删 index.html 的桥接页签**

删三处：`tab-bridge` 按钮（14 行）、`pane-bridge` 整块（71 行起到 pane 收尾）、`bridge.js` 的 script 引用（101 行）。

- [ ] **Step 3: 删 `link/static/bridge.js`**

```bash
git rm link/static/bridge.js
```

- [ ] **Step 4: 摘 ui.py 的桥段**

删除以下符号与引用（行号为当前 main 的位置，删前面会让后面漂移，按符号定位）：
- 97 行 import 里的 `bridge`（`from link import bridge, dept, …` → 去掉 `bridge, `）；
- `STATIC_TYPES` 里 `'bridge.js'` 项（117 行）；
- `BRIDGE_QA_FILES`/`BRIDGE_QA_MAX`/`BRIDGE_Q_MAX`/`BRIDGE_A_MAX`/`BRIDGE_EVENTS`/`BRIDGE_LOG_BYTES`/`BRIDGE_PROBE_TIMEOUT`/`BRIDGE_LEGACY_ID` 八个常量（123-130 行）；
- `_read_mapping` 与 `_MISSING` 哨兵（约 381-390 行；先确认除 403/408 两处桥调用外无他人用，有则留帮手只删两个调用方）；
- `_bridge_config`、`_bridge_conv_map`、`_bridge_registered`、`_bridge_probe`（约 400-430 行）、`_bridge_qa`（约 478-560 行）、`_bridge_section`（约 562-570 行）；
- 快照装配里 `'bridge': _bridge_section(store, errors)` 一项（731 行）；
- POST 白名单里的 `'/api/bridge/toggle'`（763 行）与其 docstring 提及（776 行）、handler 表里 `'/api/bridge/toggle': self._bridge_toggle` 一项（835 行）、`_bridge_toggle` 方法整支（约 1033-1055 行）；
- 模块头 docstring 提桥的行（5、16-17、54-57、63 行）——改写成不带桥的等义句，别整段删；
- 1146 行注释「为什么见 _bridge_toggle」：锁纪律评语本身保留，指针改写到仍存在的对应测试（`test_request_resend…` 一族里同款锁纪律的用例名），没有对应就删指针留评语；
- 删完自检：`grep -n -i "bridge" link/ui.py` 应只剩 `_is_service` 与 99 行的 `SERVICE_SID_PREFIX`（Task 5 拆）——多出来的就是漏网符号，就地补删。

- [ ] **Step 5: contacts.js 184 行注释去 workbuddy 字样**

`// workbuddy 等别的类型不给删` → `// 非 zcode 部门不给删`。逻辑一行不动。

- [ ] **Step 6: test_ui.py 与页面契约对齐**

- 删 `TestBridgeSection` 类（465 行起，到类尾）；
- 删 toggle 端点用例：1164-1172 所在的 subTest 用例、`test_bridge_toggle_route_saves_config_without_a_running_router`（1239）、`test_bridge_toggle_restarts_a_running_router`（1245）、`test_bridge_toggle_outcomes_and_failures`（1254）、`test_bridge_toggle_without_a_heartbeat_leaves_a_line`（1275）、`test_bridge_toggle_refuses_bad_bodies_and_a_second_caller`（1284）；
- 979 行 POST 白名单断言、1781 行 POST 路由集合：去掉 `'/api/bridge/toggle'`；
- 1724 行 `JS_FILES` 去掉 `'bridge.js'`；
- 1830 行页面 needle 去掉 `'id="tab-bridge"'` 与 `'>桥接</button>'`；
- 删 `test_page_has_a_bridge_view_with_a_toggle`（1850）。

- [ ] **Step 7: test_ui_page.py 删桥页用例**

删 `TestBridgeView` 类整支（163 行起到类尾，含类内 `_ask`/`_answer` 帮手）。7 行 import `from link import bridge, ops`：`bridge` 必去；`ops` 若类删后无其余使用则同去。

- [ ] **Step 8: 跑定向测试**

Run: `python -m unittest tests.test_ui tests.test_ui_page -v`
Expected: 全绿，无用例因缺符号报错。

- [ ] **Step 9: 全量**

Run: `python -m unittest discover -s tests -t .`
Expected: 零失败零错误；记下总数。

- [ ] **Step 10: Commit**

```bash
git add -A
git commit -m "refactor(ui): 摘除桥接页签与桥段——三页签变两页签"
```

### Task 2: 操作者命令与 ops 摘除

**Files:**
- Modify: `link/cli.py`、`link/ops.py`、`tests/test_cli.py`、`tests/test_ops.py`

**Interfaces:**
- Produces: `link` 命令面不再有 `bridge` 子命令；`ops` 不再有 `set_bridge`/`BridgeControlFailed`（Task 1 已让界面不再调它们）。

- [ ] **Step 1: cli.py 摘桥**

- 27 行 `from link.router import (BRIDGE_CONF_NAME, BRIDGE_DEFAULT_PORT, CHANNEL_CN, _bridge_conf, _bridge_on, _bridge_port)` → 只留 `CHANNEL_CN`；
- 删桥模型安装块（770 行注释起到 `bridge_model_install` 函数尾，含 `PROVIDER_ID`/`MODEL_ID`/`_provider_config_path`/`bridge_model_install` 及其私有帮手）；
- 删 `_cmd_bridge` 整支（1035-1060 前后）；
- 删 parser 里 `bri = sub.add_parser('bridge', …)` 及其两个 add_argument（1237-1241 行）；
- `operator_cmds` 元组去掉 `'bridge'`（1254 行）；
- dispatch 去掉 `if args.cmd == 'bridge':` 分支（1312-1313 行）；
- 模块 docstring 第 2 行命令清单里去掉 `bridge`。

- [ ] **Step 2: ops.py 摘桥**

- 删 41 行整行 `from link.router import BRIDGE_CONF_NAME, BRIDGE_DEFAULT_PORT, _bridge_conf`；
- 删 `BridgeControlFailed` 异常类与 `set_bridge`（约 266-330 行，含"桥的开关"分节注释）；
- 模块 docstring 提桥处改写。

- [ ] **Step 3: test_cli.py 删桥用例**

- 19 行 import 去掉 `bridge_model_install`（`from link.cli import hook, main`）；
- 按方法名删（498 行分节注释起）：`_bridge_cfg` 帮手、`test_bridge_refused_in_session`、`test_bridge_on_writes_true_with_default_port`、`test_bridge_on_preserves_existing_port`、`test_bridge_off_writes_false`、`test_bridge_off_preserves_port`、`test_bridge_status_off_on_fresh_root`、`test_bridge_status_on_and_off_by_config`、`test_bridge_on_hints_restart_when_router_online`、`test_bridge_model_install_appends_three_lists`、`test_bridge_model_install_idempotent`、`test_bridge_model_install_uses_port_from_bridge_json`、`test_bridge_model_remove_extracts_and_restores_equivalent`、`test_bridge_model_remove_without_install_is_equivalent`、`test_bridge_model_drift_schema_version`、`test_bridge_model_drift_missing_model_config_rules`、`test_bridge_model_readback_mismatch_not_half_written`、`test_bridge_model_cmd_refused_in_session`、`test_bridge_model_cmd_success_and_remove`、`test_bridge_model_cmd_drift_returns_1_with_manual_steps`、`test_bridge_model_cmd_missing_file`。**按方法名删，不按行区间**——区间里若混有别的用例原样保留。

- [ ] **Step 4: test_ops.py 删 TestSetBridge**

删 `class TestSetBridge` 整支（270 行起到类尾）。

- [ ] **Step 5: 定向＋全量**

Run: `python -m unittest tests.test_cli tests.test_ops -v` → 全绿
Run: `python -m unittest discover -s tests -t .` → 零失败零错误

- [ ] **Step 6: Commit**

```bash
git add -A
git commit -m "refactor(cli): 摘除 link bridge 子命令、模型安装与 ops.set_bridge"
```

### Task 3: router 摘挂载

**Files:**
- Modify: `link/router.py`、`tests/test_router.py`

**Interfaces:**
- Produces: `router.serve()` 不再挂任何服务线程（同步总管照旧）；`router` 不再有 `BRIDGE_CONF_NAME`/`BRIDGE_DEFAULT_PORT`/`GW_JOIN_TIMEOUT`/`_bridge_conf`/`_bridge_on`/`_bridge_port`/`_mount`。

- [ ] **Step 1: router.py 摘桥**

- 模块头 docstring（6-14 行）重写成不带桥的版本：保留"钩子热路径不付重链、懒加载"的说明（它现在只描述 sync 一族），删 bridge/bridgegw/wbcdp 与 patch 拦截的叙述；
- 删 34-37 行（`BRIDGE_CONF_NAME`/`BRIDGE_DEFAULT_PORT` 及注释）、39 行 `GW_JOIN_TIMEOUT`；
- 删 `_bridge_conf`/`_bridge_on`/`_bridge_port`（234-255 行）与 `_mount`（258-269 行）；
- `serve()`：docstring（273-280 行）重写为不带桥的收尾叙述；删 `mounted = _mount(store)`（285 行）、`threads = (None, None)` 与 start 两行（289-291 行）；finally 里保留 `syncer.stop()`（312 行），删其后的整个 `if mounted is not None:` 块（313-327 行）；
- 286 行注释「（同 bridge 一族）」改掉。

- [ ] **Step 2: test_router.py 摘桥**

- import 收敛：13-14 行去掉 `bridge, bridgegw` 与 `BRIDGE_JOIN_TIMEOUT, BRIDGE_SID, GW_SID`（`cli, machines, router, sync, wake` 保留）；25 行 `from link.wbcdp import WorkBuddyDriver` 整行删；
- 删 `_FakeService` 类（44-64 行）；
- 按方法名删：`test_bridge_on_tolerant_read`（490）、`test_bridge_port_default_and_tolerant`（502）、`test_mount_off_missing_or_bad_constructs_nothing`（509）、`test_mount_on_constructs_bridge_and_gateway`（523）、`_run_serve_until_stop` 帮手（540）、`test_serve_mounts_and_stops_bridge_and_gateway_on_exit`（568）、`test_serve_logs_when_join_times_out`（585）、`test_serve_without_bridge_config_stays_untouched`（594）、`test_serve_e2e_mounts_real_threads_and_stops_clean`（608，含只为它服务的 `_Echo` 类——先确认 `_Echo` 无其余使用）；
- `test_serve_starts_and_stops_sync_supervisor`（460）：保留全部断言；479 行注释「serve 开局读 root/bridge.json 决定挂不挂桥」改为不再提桥的等义句（`store.root` 赋值本身保留）。

- [ ] **Step 3: 定向**

Run: `python -m unittest tests.test_router -v`
Expected: 全绿；上面点名的留存 serve 用例一个不少。

- [ ] **Step 4: 全量**

Run: `python -m unittest discover -s tests -t .` → 零失败零错误

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "refactor(router): 摘除桥与网关的挂载和收尾——serve 不再挂服务线程"
```

### Task 4: 删桥模块全家；CDP 通用层搬 tests/cdp.py

**Files:**
- Delete: `link/bridge.py`、`link/bridgegw.py`、`link/wbcdp.py`、`link/wbmark.py`、`link/wbws.py`、`tests/test_bridge.py`、`tests/test_bridgegw.py`、`tests/test_wb_acceptance.py`、`tests/test_wbcdp.py`、`tests/test_wbchat.py`、`tests/test_wbmark.py`、`tests/wbchrome.py`、`tests/wbhelpers.py`、`tests/html/mock_chat.html`、`tests/test_wbws.py`（改名不删，见下）
- Create: `tests/cdp.py`、`tests/test_cdp.py`
- Modify: `tests/uichrome.py`、`tests/test_ui_page.py`

**Interfaces:**
- Produces: `tests.cdp` 提供 `WSError`、`WSClient`、`CDPError`、`ConnectError`、`find_page(port, url_pattern, timeout=10.0)`、`CDPPage`（签名一律原样）；`tests.uichrome` 自带 `CHROME`、`free_port()`、`http_get(url, timeout=2.0)`。Task 4 之后的页面测试靠这两处。

**裁定 8（spec §7 之外新补）:** wbcdp 的前半（`CDPError`/`ConnectError`/`find_page`/`CDPPage`，37-148 行）与 wbws.py 全文是通用 CDP 客户端，生产侧唯一消费者就是桥自己；桥删后生产不再驱动 Chrome，唯一用户是页面测试夹具 uichrome。所以**搬进 `tests/cdp.py`** 而不是留 `link/cdp.py`——生产不留无消费者的代码。wbcdp 后半（`SELECTORS`/`_js`/`_q_head`/`WorkBuddyDriver`）是桥专用，随文件删。

- [ ] **Step 1: 建 tests/cdp.py**

新文件 = `link/wbws.py` 全文（GUID、OP_* 常量、`WSError`、`WSClient`）＋ wbcdp.py 的 `CDPError`/`ConnectError`/`find_page`/`CDPPage` 四件（37 行起到 `SELECTORS` 之前）＋ wbhelpers.py 的 `FakeWSServer` 原样搬入（wbhelpers 的其余消费者——test_wbchat/test_wb_acceptance/test_wbcdp——全随桥删，FakeWSServer 是它唯一要活下来的住客），**代码原样搬运**，只调 import：wbws 部分并入同文件后 `CDPPage` 对 `WSClient` 的引用不再需要跨模块；文件头 docstring 写明出处（"原 link/wbws.py＋link/wbcdp.py 的 CDP 客户端层＋wbhelpers 的 FakeWSServer，桥移除后由页面测试夹具使用"）。

- [ ] **Step 2: test_wbws.py 改名 tests/test_cdp.py**

```bash
git mv tests/test_wbws.py tests/test_cdp.py
```

正文零改动，只调 import：`from link import wbws` → `from tests import cdp as wbws`、`from tests.wbhelpers import FakeWSServer` → `from tests.cdp import FakeWSServer`；文件头 docstring 首行 "wbws.py 测试" 改为 "tests/cdp.py 测试"。用例名单、断言一个不动。

- [ ] **Step 3: uichrome.py 改进货渠道**

- 15 行 `from link import ui, wbcdp` → `from link import ui` ＋ `from tests import cdp`；正文里 `wbcdp.CDPPage`/`wbcdp.find_page`/`wbcdp.CDPError`（74、97 行等）改 `cdp.` 前缀；
- 把 wbchrome.py 的 `find_chrome()`、`CHROME = find_chrome()`、`free_port()`、`http_get()` 四段**原样搬入** uichrome.py，删 17 行 `from tests.wbchrome import …`；
- docstring 第 4 行"只依赖标准库与 link.wbcdp…复用 tests.wbchrome…"改写成新事实（依赖 tests.cdp 与自带帮手）。

- [ ] **Step 4: test_ui_page.py 换 import**

`from tests.wbchrome import free_port` → `from tests.uichrome import free_port`。

- [ ] **Step 5: 删桥模块与其测试**

```bash
git rm link/bridge.py link/bridgegw.py link/wbcdp.py link/wbmark.py link/wbws.py
git rm tests/test_bridge.py tests/test_bridgegw.py tests/test_wb_acceptance.py tests/test_wbcdp.py tests/test_wbchat.py tests/test_wbmark.py tests/wbchrome.py tests/wbhelpers.py
git rm tests/html/mock_chat.html
```

- [ ] **Step 6: 定向**

Run: `python -m unittest tests.test_cdp tests.test_ui_page tests.test_ui -v`
Expected: 全绿；test_cdp 用例数与原 test_wbws 相同；test_ui_page 若环境无 Chrome 走整类 skip 也算过（与搬家前同形）。

- [ ] **Step 7: 全量**

Run: `python -m unittest discover -s tests -t .` → 零失败零错误；此时总数应较 Task 3 再降一大截。

- [ ] **Step 8: Commit**

```bash
git add -A
git commit -m "refactor(bridge): 删桥模块四件与全部桥测试；CDP 通用层搬 tests/cdp.py"
```

### Task 5: 服务侧适配器过滤全链拆除

**Files:**
- Modify: `link/store.py`、`link/wake.py`、`link/ui.py`、`tests/test_wake.py`、`tests/test_ui.py`

**Interfaces:**
- Produces: `link.store` 不再有 `SERVICE_SID_PREFIX`；wake 巡检与界面快照不再做服务 sid 过滤（生产根的桥记录在 Task 8 删净，过滤不再有对象）。

- [ ] **Step 1: store.py**

删 49-50 行（`SERVICE_SID_PREFIX = 'link-bridge-'` 与其上注释"桥从 link/bridge.py import 它拼自己的 sid"）。

- [ ] **Step 2: wake.py**

- 14 行 import 去掉 `SERVICE_SID_PREFIX`（`DEFAULT_HARNESS` 保留）；
- `sweep` docstring 里"服务侧适配器…不叫"一段删；
- 删过滤子句：`if str(rec.get('session_id', '')).startswith(SERVICE_SID_PREFIX): continue` 及其行尾注释。

- [ ] **Step 3: ui.py**

- 99 行 import 去掉 `SERVICE_SID_PREFIX`（`Store` 保留）；
- 删 `_is_service`（371-375 行）；
- 628-629 行恢复为不过滤：`records = _agent_records(store, errors)`（原行是列表推导套过滤，摊平即可）；
- 模块 docstring 43 行"桥的两个服务身份…不进 departments 与 groups"一句删。

- [ ] **Step 4: 测试对齐**

- test_wake.py：删 183 行注释起至 `test_service_sid_agents_are_not_swept` 方法尾；
- test_ui.py：删 `test_bridge_service_identities_stay_out_of_departments_and_groups`（192-200 前后，到方法尾）。

- [ ] **Step 5: 定向**

Run: `python -m unittest tests.test_wake tests.test_ui tests.test_store -v`
Expected: 全绿。

- [ ] **Step 6: 全量**

Run: `python -m unittest discover -s tests -t .` → 零失败零错误

- [ ] **Step 7: Commit**

```bash
git add -A
git commit -m "refactor(store): 摘除服务侧适配器过滤——sid 前缀、wake 巡检与界面快照"
```

### Task 6: 架构图去桥

**Files:**
- Modify: `docs/architecture.html`、`docs/architecture.png`（重新生成）

- [ ] **Step 1: 删第三张图与桥数据流**

- 删 337 行 `<h2>三、桥接：WorkBuddy 接入（单独一张）</h2>` 起至该节结束（含那张 svg、"界面「桥接」页点开关"一句〔405 行〕、①-⑦ 桥问答数据流〔422-428 行〕；节尾以文件的收尾结构为准，删完不留空壳标签）；
- 128 行 svg 文本 `通讯录｜工作流｜桥接——经 ops 读写 router` → `通讯录｜工作流——经 ops 读写 router`；
- 全文件复查：`grep -n "桥\|workbuddy\|wbmark\|wbcdp" docs/architecture.html` 应零命中（命令速查节若列了 `link bridge` 一并删）。

- [ ] **Step 2: 重新生成 docs/architecture.png**

无头 Chrome 对 `docs/architecture.html` 整页截图，视口高度按页面实际内容给足（视口矮了会静默截断，此前踩过）；生成后确认 png 较旧版变矮且不含第三张图。

- [ ] **Step 3: Commit**

```bash
git add docs/architecture.html docs/architecture.png
git commit -m "docs(ui): 架构图去桥——两页签、两张图"
```

### Task 7: 终验

- [ ] **Step 1: 全量**

Run: `python -m unittest discover -s tests -t .`
Expected: 零失败零错误；记录删后总数（基线 1103）。

- [ ] **Step 2: 仓库字面 grep**

```bash
grep -ri "workbuddy" . --exclude-dir=.git -l | grep -v "docs/superpowers/"
grep -rn "bridgegw\|wbcdp\|wbmark\|wbws\|bridge_model_install\|SERVICE_SID_PREFIX" link/ tests/
grep -rn -i "bridge" link/ tests/
```
Expected: 第一条零输出；后两条零命中（若蹦出纯注释级残留，就地清掉并补一笔 `refactor(bridge): 清理字面残留` 提交）。

- [ ] **Step 3: 向用户汇报**

删后测试总数、七个提交的清单、Task 8 待执行。

### Task 8: 机器侧清理（生产根；主检出侧执行，不在 worktree）

前置已勘察：生产 `bridge.json` 为 `{"workbuddy": false, "port": 8765}`（桥未挂载，`bridge.log` 无活句柄，router 在跑但不持有任何待删文件）。全程不碰 `sync/`、不碰 `log/` 下其他文件。

- [ ] **Step 1: 备份**

```bash
mkdir -p ~/.link_anything/backup-2026-12-09-bridge
cp ~/.link_anything/data/bridge.json ~/.link_anything/data/bridge-conv.json \
   ~/.link_anything/data/agents/workbuddy.json ~/.link_anything/data/agents/workbuddy-gw.json \
   ~/.link_anything/data/caps/workbuddy.json \
   ~/.link_anything/data/edges/workbuddy__workbuddy-gw.json ~/.link_anything/data/edges/workbuddy-gw__workbuddy.json \
   ~/.link_anything/data/log/bridge.log \
   ~/.link_anything/backup-2026-12-09-bridge/
cp -r ~/.link_anything/data/archive/workbuddy ~/.link_anything/data/archive/workbuddy-gw \
      ~/.link_anything/data/inbox/workbuddy-gw ~/.link_anything/backup-2026-12-09-bridge/
cp ~/.zcode/v2/provider_config.json ~/.link_anything/backup-2026-12-09-bridge/
```

- [ ] **Step 2: 摘模型注册（必须在删代码构建之前）**

用装好的那份跑：`link bridge model --remove`（PATH 里没有 `link` 就用 Python312 全路径指到装好那份的 cli.py；数据根以 `install.json`/现状为准，先 `link bridge` 无参看一眼状态）。
核对：`grep -c workbuddy ~/.zcode/v2/provider_config.json` → 0。若命令报漂移拒改，按它打印的手动三步做，不硬改；若用户已抢先换成删净版构建（命令不存在了），就按备份里旧 provider_config 的结构手动摘除 `workbuddy-bridge` 供应商与 `workbuddy:chat` 模型两项，改前再备份一次。

- [ ] **Step 3: 删生产数据**

```bash
rm ~/.link_anything/data/bridge.json ~/.link_anything/data/bridge-conv.json \
   ~/.link_anything/data/agents/workbuddy.json ~/.link_anything/data/agents/workbuddy-gw.json \
   ~/.link_anything/data/caps/workbuddy.json \
   ~/.link_anything/data/edges/workbuddy__workbuddy-gw.json ~/.link_anything/data/edges/workbuddy-gw__workbuddy.json \
   ~/.link_anything/data/log/bridge.log
rm -r ~/.link_anything/data/archive/workbuddy ~/.link_anything/data/archive/workbuddy-gw \
      ~/.link_anything/data/inbox/workbuddy-gw
```

- [ ] **Step 4: 兜底搜索**

```bash
find ~/.link_anything/data -type f -not -path "*/log/*" -not -path "*/sync/*" \
     -exec grep -l -i -e workbuddy -e link-bridge- {} +
```
Expected: 零输出。（终审 I-2：不能用 `grep -r | grep -v "/log/"` 管道——Git Bash 的 grep -r 输出走反斜杠分隔，`-v "/…/"` 拦不住；find 的 -path 归一化成斜杠，靠它排除目录才可靠。）

- [ ] **Step 5: 汇报与移交**

向用户报：备份路径、删除清单（逐文件）、provider_config 核对结果；提示两件留给他们——①ZCode 模型列表里 `workbuddy:chat` 消失、②通讯录不再出现 workbuddy 组，属目检；③装好的那份生产副本按既有流程重新部署＋重启 router 后，桥线程不再挂载（部署前旧副本读不到 bridge.json，桥同样不会挂）。
