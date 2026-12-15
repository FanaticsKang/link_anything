# 取消创建 agent 后，已建出来的会话自动归档

2026-12-14。小改动（5 个文件 + 测试）。

## 为什么（intent）

操作者在界面上取消一条「创建 agent」，结果留下一个孤立的 ZCode 会话：它顶着开场白标题、没有身份、也没人会再动它。真机现场（2026-12-14）：

| 痕迹 | 值 |
|---|---|
| 请求 | `1797230280396-4b7e6b83`（14:38 写下，后来被删） |
| 预登记标记 | `preagents/sess_8d1f3550-e24f-4b10-992e-b1ee4e4a8326.json`（14:39:14，比请求晚 74 秒） |
| 会话 | `sess_8d1f3550…`，开场白投了两次、两轮 assistant 都是空的、从没注册 |
| agent 记录 | 不存在 |

根子不是"少删一个文件"：**取消打不断值守那一轮已经在飞的 CreateSession**。请求先被删、会话后建出来，新会话拿到开场白时已经没人认领它，`register --request` 也过不去（"没有这个待创建请求"），于是永远挂着。本次现场已手工收尾（会话归档、过期标记删除）。

## 目标 / 非目标

**目标**
- 取消一条 `kind='agent'` 的请求后，若它已经（或稍后）催生出一个新会话，那个会话**一定会被归档**。
- 不依赖新会话的模型跑得动：模型限流、空转、没产出也要收尾（本次现场正是模型两轮都没产出）。
- 绝不误伤：已注册成功的 agent 会话、以及有人手敲错编号的 `register`，都不能被归档。

**非目标**
- 不删除会话。ZCode 只提供归档（`SetSessionArchived`），没有删会话的工具；"删 agent"的既有语义也是归档（会话从列表消失、可恢复）。
- 不打断值守在飞的那一轮（做不到），改为事后收尾。
- 不动 harness（建部门）流程的取消——那条有自己的 `flows.cancel`。
- 不动已注册 agent 的删除语义。

## 约束（读代码得来的事实）

① 只有 ZCode 会话能归档会话；link 侧只能写一条 `kind='archive'` 请求交给值守执行——这正是 `ops.delete_agent` 用的现成通道（`ops.py:630`、值守侧 `wake.py:427-431`、销账 `cli.py:_cmd_request_done`）。
② 归档请求按部门认领（`store._request_claimable_by` → `dept_of_record`）：`harness`/`machine` 决定哪个值守去做。新会话一定和建它的值守同机，故自归档写 `{'kind':'archive','session_id':sid}` 即可（`write_request` 补 `machine='local'`，`harness` 缺省 `zcode`）。
③ 预登记标记 `preagents/<sid>.json` 由新会话的 UserPromptSubmit 钩子在"看到固定开场白"时写下（`cli._pre_register` → `_write_marker`），`MARKER_TTL=600` 秒内算新鲜，过期靠下次写标记时懒清理，**注册成功后不删**。
④ 开场白里带请求编号：manual/auto 两版都有 `register --request <编号>`（`wake._agent_prompt`）。
⑤ 两个「取消」不是一回事：创建表单里的「取消」只是 `closeModal()`（提交在途时还被 `modalBusy` 挡住），不撤销任何东西；横带上那行的「取消」才是真取消（`contacts.js:317` → `/api/request/cancel` → `store.cancel_request`，只删请求文件）。操作者说"我取消了"，很可能点的是前者。

## 考虑过的做法

**做法一（选定）：两个时刻都兜。** 标记里补记请求编号，取消那一刻按编号扫标记并写归档请求；后半段由新会话自己认死（钩子 + `register`）。无论取消发生在会话创建之前还是之后都兜得住，且不依赖模型跑得动。

**做法二：只做"取消那一刻扫标记"。** 改动最小，但治不好本次现场——标记比请求晚 74 秒才出现，取消时扫不到，会话照样残留。

**做法三：只让新会话自己认死（钩子 + `register`）。** 治不好"标记已经在、但模型压根没跑起来"的情形（本次两轮 assistant 都是空的），没人执行就没人收尾。

淘汰理由：②③ 各漏一个时间窗口，本次现场同时踩到两个方向。

## 改动（5 处）

### A. 标记带上请求编号（`link/cli.py`）

`_pre_register` 从开场白里正则取 `register --request (\S+)`；取到就写 `{"ts":…, "request": rid}`，取不到（值守版 / harness 版开场白照旧，不走进程）只写 `{"ts":…}`。老标记没有 `request` 字段＝"不知道属于哪条请求"，只影响取消时的扫描，不影响放行判定。

### B. 取消那一刻扫标记（`link/store.py` + `link/ops.py` + `link/ui.py`）

- `store.preagent_sessions(rid) -> list[str]`：扫 `preagents/*.json`，返回 `request == rid` 且新鲜的会话 ID 列表（按 ID 排序、去重）；没有返回空表。读不出、手改坏的标记跳过（同 `pending_requests` 的读法）。
- `ops.cancel_request(store, rid)`（新包装）：`store.request_any(rid)` 是 `kind='agent'` → 只读地算出该归档的会话（`store.preagent_sessions(rid)` 里**跳过** `store.session_alive(sid)` 的：注册过的 agent、登记过的值守、regs 里排着注册的——标记只说明它收过开场白，不说明它没身份）→ `store.cancel_request(rid)` 删请求 → 逐条 `write_request({'kind':'archive','session_id':sid,'name':…,'harness':…,'machine':…})`（名字只给界面看，抄请求里的 `name`）→ 删掉那份标记。返回 `{'id', 'archived_session': sid|None}`。
  顺序是先删请求、后写归档：反过来的话，写归档失败/被占时会留下一条"假归档"（请求还活着，值守照样会建出 agent）——先删请求，`store.cancel_request` 没成（返回 False）时归档请求一个字都不写。
- `ui.py:_request_cancel` 改成调 `ops.cancel_request`（今天直接调 `store.cancel_request`），200 回 `{'ok': True, 'archived': sid|None}`。别的 kind（`archive`/`harness`）行为不变：包一层直接转发。
- `contacts.js:requestAction` 在成功回执带 `archived` 时提示一句「已取消：它的会话已交给值守归档」。

### C. 新会话自己认死（`link/cli.py` 钩子）

`_pre_register` 扩展成"开场白 + 取到 rid"时先判：`store.request_any(rid)` 为空（pending/claimed 都没有＝被取消，或同编号已有别的会话注册完）→ **不写标记**，改为写自归档请求 + 返回 `wake.Blocked`（本轮拦下，模型不再跑）。`hook()` 把它的返回值当成早退（挪到 `sid` 校验之后、闸门之前；开场白不是巡检 prompt，与闸门互不相干）。

自归档的两个入口各拿各的证据，其余两条前提相同（缺一不可）：

1. **证据**：钩子路＝"本会话收到的就是固定开场白"（同 autoperm 第二段取的信物；这一刻标记还没写，写标记正是它要做的事）；`register` 路＝"本会话身上有新鲜的预登记标记"（＝它是被 `CreateSession` 建出来的，不是谁手敲命令的会话）。
2. 本会话**还没注册**（`store.agent_by_session(sid) is None`）。
3. 那个编号的请求已经不在 pending/claimed。

### D. `register` 兜底（`link/cli.py:_register_from_request`）

`store.request(rid)` 为空时（今天只打印"没有这个待创建请求"、退出 1）：若 C 的三个前提成立 → 写自归档请求 + 删掉自己的标记 + 打印「这条创建已被取消，本会话已交给值守归档」、退出 0。前提不成立（没有标记，或本会话已注册）→ 维持今天的行为（退出 1），谁手敲错编号也不会被归档。

**注册成功后标记照旧留着**（不改今天的做法）：它是 autoperm 第二段判据的信物，要盖住「开场白 → router 把记录落库」这个窗口——删早了，新 agent 的下一步调用（开场白里那一步 RenameSession）就没人放行。只在"死胡同"那条路上删标记（会话已经判死，不必再被放行）。

### E. 创建表单里的「取消」变成真取消（`link/static/forms.js`）

今天它只是 `closeModal()`，提交在途时还被 `modalBusy` 挡成"点了没反应"，人却以为已经取消了。改成：

- 提交**在途**时点「取消」＝记下"建好就收回"的意图，按钮就地变成 `正在收回…` 并禁用（这就是反馈，不新增样式）。
- 那条 `POST /api/agent/create` 回来且成功时，若带着这个意图：立刻 `POST /api/request/cancel {id}`（＝B 那条路，会话照新逻辑归档），并给一句提示「已取消：它的会话会由值守归档」；请求被 400 拒了则照旧把错误留在表单里，意图作废（每次提交都重置）。
- 提交**不在途**时点「取消」＝照旧只关表单（那一刻还没有请求可撤）。
- 只接在"添加成员"这张表单上：`buildForm` 的返回值多带一个 `cancel` 按钮，`openAgentForm` 自己加一个监听；`sendForm` 多收一个可选的 `cancelPath`。建 harness / 建群那两张表单的行为一个字不动（建 harness 的取消有它自己的流程对话框与 `/api/harness/cancel`）。

## 测试

- `test_cli`：标记带请求编号；开场白 + 请求已取消 → 不写标记、写了一条 `archive` 请求、`hook` 返回 `Blocked`；`register` 请求没了 + 有标记 + 未注册 → 写归档请求 + 删标记 + 退出 0；`register` 请求没了 + 没标记 → 退出 1、什么都没写；`register` 请求没了 + **已注册** → 退出 1、什么都没写（不误伤）；注册成功后标记照旧留着（它是 autoperm 第二段的信物，要盖住「开场白 → router 落库」这个窗口，见 §D）；值守版/harness 版开场白的标记没有 `request` 字段。
- `test_ops`：`cancel_request` 对 `kind='agent'` + 有标记 → 归档请求的部门/会话对得上 + 标记删了 + 请求删了；没有标记 → 只删请求；kind 是 `archive` → 只删请求。
- `test_ui`：`/api/request/cancel` 走 ops、回执带 `archived`；没有标记时行为与今天逐字相同。
- `test_ui_page`（页面）：取消后横带上出现一条「归档会话」行；添加成员表单在提交在途时点「取消」→ `/api/request/cancel` 发了一次、请求从盘上消失、弹层关掉并出提示；不在途时点「取消」照旧只关表单、不发任何 POST。
- `test_e2e`：完整链——写请求 → 值守认领（`wake.gate`）→ 模拟新会话（写标记）→ 取消 → 下一轮值守注入里出现 archive 待办。

## 副作用（要知道的）

- 取消后横带上会短暂出现一条「归档会话」请求行，值守执行完消失——这正是我们要的痕迹。
- 归档由值守执行，通常下一轮巡检（≤ 约 1 分钟）完成。
- 自归档写的 archive 请求没有 `name`（请求已删，名字无从取），横带那行的名字位是空——只影响观感。
- 建 harness / 建群表单的「取消」行为不变；建 harness 提交在途时点「取消」仍然无效（那是另一条流程自己的对话框在管）。

## 实施记录（2026-12-14）

- 分支：`cancel-archive`。提交范围：`1b41580..HEAD`（`1b41580` 是与 `main` 的 merge-base；本记录所在的那次提交即终审修复波，`HEAD` 就是它）。前 8 个提交是设计与实现，最后一次是终审修复（C1／I1／I2／I3／M1／M3）。
- 测试结果：`python -m unittest discover -s tests -t .` → `Ran 1119 tests ... OK`（295 秒；输出里只有 `main` 上同样存在的线程退出噪音 `link-tray-ui ... OSError: [WinError 10038]`）。
- 终审修复的要点（已并入上文）：`store.session_alive` 是"会话还活着"的唯一判据（①注册过的 agent ②登记过的值守 ③regs 里排着注册），`cli._archive_self`、`ops.cancel_request`、`cli._pre_register` 三处共用；`register --request` 的死胡同判据改用 `request_any`（`request` 仍是"只有已认领的请求才谈得上注册"的门）。
- 真机验收（人来做）：
  ① 在界面建一个 agent；在横带上点它的「取消」，看那个会话进归档、横带上短暂出现一条「归档会话」行、随后消失。
  ② 再在「添加成员」表单里提交之后立刻点「取消」，确认那条请求被收回（横带上不留请求行）。
