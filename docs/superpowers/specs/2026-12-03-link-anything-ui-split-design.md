# 拆分页面文件（link_anything 界面）

日期：2026-12-03；状态：**方案已批准**（用户 2026-12-03）；分支：`ui-split`（基点 `main@60eb26b`）。

## 1. 意图与为什么

用户委托把 `link/static/index.html` 按功能拆分成多个文件——原记在第五期 spec §8 的 TODO，这次转给我做。硬约束：**每个文件的代码量小于 800 行**。这是一次行为必须一字不差的纯重构：页面的可见行为、文案、样式，以及所有既有测试的语义，都不能变。

## 2. 目标 / 非目标

**目标**：按 §4 的清单拆分；界面服务加一条取静态文件的路；CSP 从 `'unsafe-inline'` 收紧到 `'self'`；重钉钉住"单文件"的测试；新增"每个静态文件 < 800 行"的守门测试。

**非目标**：不改任何页面行为；不引构建步骤（无打包器、无压缩）；不做缓存（资产也一律 no-store）；不做 ES module；不动 `router.py`／`store.py`／`wake.py`／`bridge.py`／`cli.py`／`tests/test_bridgegw.py`（照旧禁改清单）。

## 3. 方案选择（用户 2026-12-03 批）

- **做法一（选）**：经典 `<script src>` 按原顺序加载。JS 只按顶层语句边界切、不搬一行代码；每个 JS 文件头补一行 `'use strict'`（指令是按脚本生效的，不补就掉了严格模式）；除此之外 JS 与 CSS 一字不改，拼接回去等于原文（机械可验）。跨文件的函数引用全在调用时解析——只有 `boot.js` 在自己的执行时刻调 `render()`／`poll()`，把它放最后即可。
- 做法二（否）：ES module——几十处跨文件引用都要补 import/export，diff 大；模块一律严格模式、加载改 defer，语义面变的多。纯重构不值。
- 做法三（否）：按页签拆三个自包含文件——公共代码要么复制三份、要么仍要公共文件，等价于做法一的粗版。

## 4. 文件清单与切割线（原 index.html 行号，总 2067 行；行数为仓库外副本实跑所得）

| 新文件 | 原行号 | 内容 | 行数 |
|---|---|---|---|
| `index.html` | 1–6 壳＋387–475 标记 | 标记＋`<link>`＋6 行 `<script src>` | 105 |
| `ui.css` | 8–384（CSS 块） | 全部样式（分节注释已在） | 377 |
| `app.js` | 477–799 | `'use strict'`、常量与状态、元素、小工具、readToken／request／post／poll、顶栏、render 分派 | 323 |
| `contacts.js` | 800–1193 | 部门与折叠、改名、通讯录列表、agent 行与详情、项目桶、幽灵行与操作横带、部门头 | 396 |
| `workflow.js` | 1194–1498 | 工作流列表、会话记录、排布图全套 | 307 |
| `bridge.js` | 1499–1634 | 桥接页全套 | 138 |
| `forms.js` | 1635–2014 | 删除与提示行、弹层机制、buildForm／sendForm、三张表单 | 382 |
| `boot.js` | 2015–2064 | switchView、事件接线、启动 | 52 |

切割线全部取 JS 的节横幅行（`// ================= … =================`：800 部门、1194 工作流、1499 桥接、1635 弹层、2015 启动）；标记按原样 387–475 整块进壳。顺序约束：加载顺序＝原顺序，`boot.js` 最后（唯一在自己执行时刻调 `render()`／`poll()` 的文件）。拆分用一段一次性脚本做（在计划里，不入库），脚本自带重建校验：切开的各块拼回去等于原文，一字不差。

## 5. 服务端

- **`GET /static/<名字>`**，照 `/logo/` 的先例：Host 先验（不对连资产也不给）；文件名只在白名单里精确匹配（`ui.css`＋6 个 js → Content-Type 的映射表），不做百分号解码，其余一律 404——`/static/index.html` 不在名单里，既有 404 测试不用动。文件在名单里但读不出（被占、被删）＝ 404（拿不准一律拒绝）。响应带 `Cache-Control: no-store`，不带 CSP 头（CSP 是随 HTML 文档发的）。
- **`GET /` 照旧**发 `index.html` 壳（字节相等那条测试不动）。
- **CSP 收紧**：`script-src 'self'; style-src 'self'`（去掉两处 `'unsafe-inline'`）。已核实收得了：标记里没有任何 `style=`／`on*=` 属性、JS 没有 `setAttribute('style', …)`，脚本与样式全走外部文件。这是安全性提升，不是等价替换。
- `link/ui.py`：模块 docstring 的防线段、CSP 常量的注释、`_Handler` 的"只处理十三个请求"枚举——都同步（`GET /static/<文件>` 入列）。

## 6. 测试

- `TestPage.setUp` 改读壳＋`ui.css`＋6 个 js 拼接成 `self.html`——既有钉子（文案、函数名、字面量）的语义不变。
- "无外部资源"那条改钉（改名为 `test_page_refs_only_local_static_files`）：`src`／`href` 恰好等于 `/static/ui.css`＋6 个 js、文件都真实存在，且**服务端的 `STATIC_TYPES` 名单与壳的引用对得上**（壳里多写一个、名单里少一个都是坏引用）；外部 URL／`@import`／`cdn.` 照旧禁止。
- **新增**：每个静态文件 < 800 行（把用户的约束永久自动化）；`GET /` 的 CSP 钉住 `script-src 'self'`、`style-src 'self'` 且无 `'unsafe-inline'`。
- 接口侧新增 `test_static_route`：白名单各 200＋Content-Type＋no-store＋字节与盘上相等；越界名（`index.html`、`nope.js`、子路径、空名、`..%2F`、`%20`、超长名、`.js`、大小写不同的 `Ui.CSS`／`App.js`）404；Host 不对 403。新增 `test_static_unreadable_is_404`：名单里的文件读不出 404（mock `Path.read_bytes`）。
- **`tests/test_ui_page.py` 的 12 条无头 Chrome 行为测试一行不改、必须原样全过**——它们整页加载（连带拉取全部静态文件、受 CSP 管着），是行为不变的证明。
- **夹具 `tests/uichrome.py` 的 `READY` 必须改一行**（仓库外副本实跑时发现，2026-12-03）：原条件 `!#list.hidden` 在单文件时代碰巧成立——脚本内联，文档解析完＝脚本执行完，而 `#list` 标记本来不带 `hidden`、是首渲染才藏起来。拆分后壳先解析、脚本走网络异步加载，导航一返回 `READY` 就瞬间为真，测试在脚本执行前点页签——点击丢失，12 条里 15 处失败。改成 `typeof poll === 'function' && state !== null`（脚本执行完且第一份快照到手）后 12 条全过。页面本身的行为不变；这是拆分引出的"页面初始化不再与文档加载同步"的真实差异，只对紧贴导航的自动化可见，人眼看不到（样式表在 `<head>` 里阻塞渲染、本机回环毫秒级）。

## 7. 实施纪律

- 按用户的重构规则：先备份 `index.html` 到仓库外，重写、验证通过后删备份。
- 验收（我来）：`TestPage`＋接口＋Chrome 12 条＋全量 `python -m unittest discover -s tests -t .`——基线是 `main@60eb26b` 的 683 全绿（17 个既有错已由另一会话修掉）。
- 留给用户：真界面三个页签各点一遍（确认无感变化）。

## 8. 裁定清单（我的决定，可推翻）

1. 经典 `<script src>`，不做 ES module（§3）；2. CSS 一个文件（377 行已达标、分节注释在）；3. 文件名 `app`／`contacts`／`workflow`／`bridge`／`forms`／`boot`；4. 资产路径 `/static/<名字>`；5. 资产也 no-store 不缓存；6. 排布图并入 `workflow.js` 不单拆；7. 每个 JS 文件头补 `'use strict';` 加一个空行是唯一新增的 JS 行（指令按脚本生效，不补就掉了严格模式）；8. Content-Type：css＝`text/css; charset=utf-8`、js＝`text/javascript; charset=utf-8`；9. 夹具 `READY` 改为 `typeof poll === 'function' && state !== null`（§6，实跑发现）；10. 拆分靠一次性脚本（带重建校验）而不是手工切，脚本不入库。

## 9. 验收记录（2026-12-03，分支 ui-split）

照实记录（Task 1 提交 `8f22c57`；Task 2＝全量＋删备份＋本文档与计划入库）：

- **三个数字**：红——Task 1 Step 3 `Ran 120 tests … FAILED (failures=1, errors=17)`：16 条 `TestPage` 与 `test_static_route` ERROR（`STATIC_DIR`／`STATIC_TYPES` 尚未定义），`test_page_served_locally_only_with_headers` FAIL（CSP 未收紧）；`test_static_unreadable_is_404` 照过（没路由时 `/static/` 本来就 404，防回归钉子不算红）。绿——Task 1 Step 9 `tests.test_ui` 120 OK、`tests.test_ui_page` 12 OK（12 条行为测试一行未改、原样全过）。全量——Task 2 Step 1 `Ran 686 tests … OK`（683＋3）。
- **重建校验通过**：拆分脚本自带校验（切开的各块拼回原文，一字不差）；任务评审另做独立字节核对——原 CSS 块＝`ui.css`，原 JS 块＝六个 js 拼接去掉五处新加的 `'use strict';` 文件头，标记原样进壳，加载顺序 app→contacts→workflow→bridge→forms→boot（`boot.js` 最后），全部一致。
- **`READY` 发现**（来龙去脉 §6 已记）：实跑复现：15 处失败 → 改 READY 后全过。
- **800 行硬约束**：实跑行数 index.html 105、ui.css 377、app.js 323、contacts.js 396、workflow.js 307、bridge.js 138、forms.js 382、boot.js 52，全部小于 800（与 §4 表一致；`test_page_files_stay_under_800_lines` 长期钉住）。
- **偶发失败**：全量一次通过，无偶发、无需复跑。
- **备份**：全量过后按用户重构规则删掉（`%TEMP%` 下的 `ui-split-backup-index.html`）。
- **留给用户**：真界面三个页签各点一遍（§7）。
