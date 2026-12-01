# link_anything 可视化界面第三期（创建与删除）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> Task 1（spike）与 Task 13 的真机全链路必须由**主会话**亲自执行（要 CreateSession/SetSessionArchived/SendToSession 这些会话级工具，子智能体没有）；派发执行时跳过这两个任务，留给主会话跑。其余任务可派发。
> 用户全局规则：往一个文件里**新增**函数不触发"修改超 50% 重写"规则——本计划对 store.py/wake.py/cli.py/ops.py/ui.py 全是增量改动，不要整体重写这些文件。

**Goal:** 界面从"看＋小改"升级为创建与删除：建 agent（值守代建、能力可自动总结仓库）、建 harness（同步建巡检）、删 agent（删身份＋归档 ZCode 会话）、建群聊（全员双向）。

**Architecture:** 分工＝"界面发起与直接落盘，值守执行应用侧动作"。请求文件 `data/requests/{pending,claimed}/` 由界面写、巡检闸门认领注入、值守照固定模板 CreateSession/SetSessionArchived、新会话用 `register --request`／`doorkeeper-join` 自行完成注册。值守记录从单份 `doorkeeper.json` 改为 `doorkeepers/<harness>.json`；唤醒认领、闸门、状态显示按部门过滤。

**Tech Stack:** Python 3.13 标准库（http.server、json、secrets、argparse），单文件 HTML/CSS/JS 页面，unittest＋pytest 跑测试。无新依赖。

**Spec:** `docs/superpowers/specs/2026-11-30-link-anything-ui-3-design.md`（已批准，2026-11-30）。计划按它立论；执行者同时读 spec 与本计划。

## Global Constraints

- 纯标准库，不新增任何依赖；页面单文件、无外部资源（CSP 不放开新来源）。
- 界面 http 只监听 127.0.0.1；令牌只存内存；POST 防线照抄现有 `_rename` 模式：Host → 路径白名单 → 令牌 → `_read_body` → 固定错误正文；**验令牌之前不读请求体**；排空机制（`DRAIN_SECONDS`/`DRAIN_MAX`/read1）不动。
- 名字校验：`valid_key`（字母数字下划线连字符，长度 ≤80）、不叫 `link`、不含 `__`；harness 名同规矩且 ≤64；说明 ≤500 字；能力 ≤20 条、能力名 ≤40 字（`ask.CAP_NAME_MAX`）、能力说明 ≤200 字且不换行（`ask.CAP_DESC_MAX`）。
- **MAX_BODY 从 4096 升到 8192**（计划裁定，见"对 spec 的执行期裁定"）：合法满额表单（说明 500＋20×(40+200)）超过 4096，会被 413 误伤。
- 注入给值守/新会话的模板**只含受控值**（请求编号、harness 名、令牌、会话 ID、PY/CLI 路径）；表单原始值（名字、说明、能力）只存请求文件、由命令读文件，一个字都不进 prompt。
- 既有 287 个测试全绿不回归；每个任务结束时全量 `python -m pytest tests/ -q` 通过再提交。
- 提交信息中文、`feat(ui3):`/`test(ui3):`/`docs(ui3):` 前缀；一个任务一个提交。
- 页面中文排版：列举换行左对齐，中文语境用全角逗号"，"。
- 每个新 POST 的错误正文是固定一句 JSON，不带请求里的内容；原因经 `report_state_error` 留终端一行。
- 执行环境：Windows＋Git Bash；在 worktree a38e（当前 HEAD＝main@727991e）切分支 `ui-3` 执行。
- 生产数据 `data/`（主检出 `C:/Users/kang/Documents/project/link_anything/data`）只读不写；测试一律用 `tempfile` 临时目录。

## Review Focus

（spec 隐含、但各任务测试最容易漏的五类输入；每行已钉到所属任务的测试。）

1. **别的部门的值守收到巡检** → 拦下（它不该认领别部门的唤醒/请求）——Task 6 `test_gate_blocks_other_harness_doorkeeper`。
2. **同一条请求被注入两次** → 不可能（闸门只认领 pending，一条请求至多注入一次）——Task 6 `test_gate_claims_each_request_once`。
3. **删除后投递不落孤儿**：已删名字的退回/回答/通知一个文件都不写——Task 4 `test_deliver_rejects_unregistered`＋Task 13 集成删除后 `run_once`。
4. **手填能力混入不合法项**（名字超 40、说明换行/超 200）→ 整条拒绝，什么都不写——Task 9 `test_request_agent_rejects_bad_caps`＋Task 7 `test_register_request_rejects_bad_caps`。
5. **请求文件读不出/不成形**（手改过、写一半）→ 闸门跳过该条不崩、快照报 `requests/` 进 errors——Task 6 `test_gate_skips_unreadable_request`＋Task 10 `test_snapshot_reports_unreadable_requests`。

---

### Task 1: Spike——会话机制三查（主会话执行，先于一切代码）

**Files:**
- Modify（收尾时）: `docs/superpowers/specs/2026-11-30-link-anything-ui-3-design.md`（§5.7 批准次数、§9 结果，各补几行）
- 产出：spike 记录直接写进 spec，不单独留文件

**Interfaces:**
- Consumes: 无（不写代码）
- Produces: 四个事实（值守工具面、新会话环境、批准次数、结论"可行/不可行"），决定后续任务是否开工

- [ ] **Step 1: 查值守会话的工具面（CreateSession 与 SetSessionArchived）**

用 SendToSession 给生产值守会话（`doorkeeper.json` 里登记的那个）发：

```
【link spike】请只做两件事：①调用 CreateSession 新建一个会话，prompt 原样用这一句："这是 spike 会话，只回复 OK 然后结束本轮。"，创建后把结果（成功与否、新会话的 sessionId）回复我；②等①的结果到手后，对那个新 sessionId 调用 SetSessionArchived（archived=true），完成后回复"已归档"。
```

记下：两个调用各成不成、值守界面上各要批几次权限、小模型是否照指令执行。

- [ ] **Step 2: 查 CreateSession 出的新会话（环境变量、会话列表、项目）**

主会话自己 CreateSession 一个一次性会话，prompt 原样用：

```
这是一次性 spike。用 Bash 运行 "python" "C:/Users/kang/.zcode/worktrees/a38e/link_anything/link/cli.py" whoami，把输出原样回复给我，然后结束。
```

记下：whoami 输出的会话 ID 是否等于 CreateSession 返回的 sessionId（证明 ZCODE_SESSION_ID 环境变量随 Bash 传给子进程）；ListSessions 能否看到该会话；它落在哪个项目。

- [ ] **Step 3: 清理与结论**

把 spike 建的会话归档（SetSessionArchived）；生产数据一个字节没动（whoami 只打印）。把四项结果写进 spec §9（一节"spike 结果"，几行）与 §5.7（批准次数的实测值）。
**闸门**：若值守手里没有 CreateSession 或 SetSessionArchived，或新会话的 Bash 里没有 ZCODE_SESSION_ID——**停下**，把结果报给用户，设计要走的应用侧执行器不成立，后续任务不开工。其余结果（批准次数等）只修订文档不阻塞。

- [ ] **Step 4: 提交**

```bash
git checkout -b ui-3 && git add docs/superpowers/specs/2026-11-30-link-anything-ui-3-design.md && git commit -m "docs(ui3): spike 结果——值守工具面、新会话环境与批准次数实测"
```

### Task 2: store——请求目录与生命周期

**Files:**
- Modify: `link/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `link.ported`（locked、new_id、now、read_json、read_text_retry、replace_retry、valid_key、write_json）
- Produces（后续任务按这些签名用）:
  - `Store.__init__` 新建 `self.requests_dir = root/'requests'`，及其 `pending/`、`claimed/` 子目录
  - `write_request(rec: dict) -> dict`：补 `id`（new_id）、`ts`（now）后写 `requests/pending/<id>.json`，返回完整记录
  - `pending_requests() -> list[dict]` / `claimed_requests() -> list[dict]`：宽容读（读不出/不是对象的跳过），按文件名排序
  - `claim_requests(harness: str) -> list[dict]`：持 requests 目录锁，把 pending 里 `kind=='harness'` 或 `rec['harness']==harness` 的逐个改名进 `claimed/` 并返回
  - `request(rid: str) -> dict | None`：读 `claimed/<rid>.json`（宽容）
  - `consume_request(rid: str) -> None`：删 `claimed/<rid>.json`，不存在静默
  - `cancel_request(rid: str) -> bool`：删 pending 或 claimed 里的该文件；都没有返回 False
  - `resend_request(rid: str) -> bool`：`claimed/<rid>.json` 改名回 `pending/`；不在 claimed 返回 False

- [ ] **Step 1: 写失败的测试**（`tests/test_store.py` 新增 `TestRequests(unittest.TestCase)`，setUp 建临时 Store）

钉住：写→在 pending；`claim_requests('zcode')` 只搬 `kind=='harness'` 或 `harness=='zcode'` 的、别部门的原地不动；搬过的进 claimed、`claim_requests` 再跑一遍返回空；`request()` 读得到；`consume_request` 删掉且再删静默；`cancel_request` 两种状态都能删、不存在返回 False；`resend_request` 把 claimed 挑回 pending、不在 claimed 返回 False；pending 里放一个内容不是 JSON 的文件，`pending_requests()` 跳过它不抛。

- [ ] **Step 2: 跑测试确认失败**（`python -m pytest tests/test_store.py -q` → 新类全红）

- [ ] **Step 3: 实现**——`Store.__init__` 的目录清单加三个；八个方法照 Interfaces 写，认领/改名复用 `claim` 的"先读后 `replace_retry`、抢不到算没认领"路数；目录锁统一 `locked(self.requests_dir)`。

- [ ] **Step 4: 跑测试通过并全量回归**（`python -m pytest tests/ -q` 全绿）

- [ ] **Step 5: 提交** `feat(ui3): store 增请求目录与 pending/claimed 生命周期`

### Task 3: store——doorkeepers 多值守与迁移

**Files:**
- Modify: `link/store.py`、`link/ops.py`（DEFAULT_HARNESS 搬家）
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: 现有 `locked`/`read_json`/`write_json`
- Produces:
  - `link/store.py` 顶部 `DEFAULT_HARNESS = 'zcode'`（从 ops 搬来；ops 改为 `from link.store import DEFAULT_HARNESS` 再导出，`ui.py` 对 `ops.DEFAULT_HARNESS` 的引用不动）
  - `Store.__init__` 建 `self.doorkeepers_dir = root/'doorkeepers'`；**迁移**：持 wakestate 目录锁，`doorkeeper.json` 存在且 `doorkeepers/zcode.json` 不存在就改名过去（两边都在就不动）
  - `doorkeeper_of(harness: str) -> dict | None`
  - `set_harness_doorkeeper(harness: str, session_id: str) -> None`（新建记录，字段同现在）
  - `update_harness_doorkeeper(harness: str, **fields) -> None`（持锁读改写，没有记录静默）
  - `doorkeeper_by_session(sid: str) -> str | None`：反查它是谁那部门的值守（按 harness 名排序取第一个）
  - `list_doorkeepers() -> list[dict]`（宽容读，按文件名排序）
  - **旧三个方法保留**（`doorkeeper()`/`set_doorkeeper(sid)`/`update_doorkeeper(**f)`），全部委托 zcode 部门——现有调用点行为不变，树保持绿；Task 10 迁完最后一个调用者后删除

- [ ] **Step 1: 写失败的测试**——迁移：先在根下手写 `doorkeeper.json`（造一份带 `last_patrol` 的记录），`Store(root)` 构造后 `doorkeepers/zcode.json` 内容逐字段相等、旧文件没了；再构造一次（幂等）不抛；两边都在时旧的留在原地。多部门：`set_harness_doorkeeper('a', …)`、`('b', …)` 互不影响；`doorkeeper_by_session` 正反查；`update_harness_doorkeeper` 对没有的部门是空操作；旧三件委托 zcode（`set_doorkeeper('s1')` 后 `doorkeeper_of('zcode')['session_id'] == 's1'`）。

- [ ] **Step 2: 确认失败 → Step 3: 实现**（迁移放 `__init__` 尾部、目录建完之后；反查遍历 `list_doorkeepers`）
- [ ] **Step 4: 全量测试通过**
- [ ] **Step 5: 提交** `feat(ui3): 值守记录按 harness 存（doorkeepers/）并迁移旧 doorkeeper.json`

### Task 4: store+router——register 带 harness、deliver 拒投未注册

**Files:**
- Modify: `link/store.py`、`link/router.py`
- Test: `tests/test_store.py`、`tests/test_router.py`

**Interfaces:**
- Produces:
  - `Store.register(name, session_id, machine='', desc='', harness='')`：harness 非空时写进记录（空＝不写字段，推导照旧 zcode）
  - `Store.enqueue_reg(name, session_id, machine='', desc='', harness='')`：请求带上 harness（空就不写字段）
  - `Store.deliver(name, msg) -> bool`：投之前看 `agents/<name>.json` 在不在——不在，跳过写入、往 `log/deliver-drops.log` 追加一行（`<本地时间> <名字> <消息id> <kind>（未注册，已丢弃）`，OSError 静默）、返回 False；投了或幂等跳过返回 True
  - `router.process_reg`：把 `req.get('harness', '')` 传给 `store.register`

- [ ] **Step 1: 失败测试**——`test_deliver_rejects_unregistered`：不注册直接 deliver → 返回 False、`inbox/<名>/` 不存在、drop 日志有一行含名字；注册后 deliver → True、文件在；重复投同一 id → True 且只有一份。`test_register_stores_harness`：harness 写进记录、空则无该字段。router：`process_reg` 处理带 harness 的请求后 `store.agent('X')['harness'] == 'wb'`；不带 harness 的老请求落名后无该字段。

- [ ] **Step 2 → Step 3: 实现**（deliver 的存在检查放最前、幂等检查之前；drop 日志用 `open(..., 'a')`，写不进就算了）
- [ ] **Step 4: 全量测试通过**（`ask.py`/`wake.py`/`cli.py` 对 deliver 返回值全部无视，不受影响）
- [ ] **Step 5: 提交** `feat(ui3): 注册带 harness；deliver 拒投未注册并记 drop 日志`

### Task 5: store+wake——唤醒认领、挂等与状态按部门

**Files:**
- Modify: `link/store.py`、`link/wake.py`、`link/cli.py`（status 两行）、`link/ui.py`（`_doorkeeper` 一处）
- Test: `tests/test_wake.py`、`tests/test_cli.py`（status 断言更新）

**Interfaces:**
- Produces:
  - `Store.claim_wake(harness=None) -> list[dict]`：harness 为 None 时保持现在的"整箱搬走"；给了 harness 时持 wake 目录锁**逐个读**——`name` 的注册记录在且其 harness（记录里非空字符串，否则 `DEFAULT_HARNESS`）等于给定值才改名进 archive，其余原地不动；读不出的跳过
  - `wake.is_doorkeeper(store, sid)`：改为"sid 是哪个部门的值守"——`store.doorkeeper_by_session(sid)` 非空即真
  - `wake.claim(store, ts=None, harness=None)`、`wake.wait(store, timeout, sleep, clock, sid)`：内部经 `doorkeeper_by_session(sid)` 解出 harness 再认领；`update_doorkeeper` 改走 `update_harness_doorkeeper(harness, …)`
  - `wake.patrol_stale(store, harness, ts=None)`：签名加 harness，读本部门的记录
  - `cli._cmd_status`：值守段改为遍历 `store.list_doorkeepers()`，每个部门一行（`值守 zcode：已登记（会话 s…）；最近巡检 …`），没有记录时整体一行"值守：未登记"
  - `ui._doorkeeper(store, key, ts, errors)`：读本部门 `doorkeeper_of(key[0])`（原来写死 zcode@本机的分支删除）

- [ ] **Step 1: 失败测试**——`test_claim_wake_filters_by_harness`：A（harness=zcode）与 W（harness='wb'）都有信且空闲，`claim_wake('wb')` 只搬 W 的、A 的请求原地不动；`wake.claim(store, ts, harness='wb')` 返回名单只含 W。`test_wait_claims_only_own_harness`（假时钟）。`test_patrol_stale_per_harness`。is_doorkeeper 反查两支。status 输出含 `值守 zcode：`（更新 test_cli 既有断言）。`test__doorkeeper_reads_own_harness`（test_ui）：wb 部门的标题栏不把 zcode 值守算成自己的。

- [ ] **Step 2 → Step 3: 实现**（`_WakeTest.setUp` 补一个 `register(..., harness='wb')` 的助手）
- [ ] **Step 4: 全量测试通过**
- [ ] **Step 5: 提交** `feat(ui3): 唤醒认领、挂等与状态显示按部门过滤`

### Task 6: wake——闸门认领请求与注入模板

**Files:**
- Modify: `link/wake.py`
- Test: `tests/test_wake.py`

**Interfaces:**
- Consumes: Task 2 的 `claim_requests`、Task 5 的 harness 解析
- Produces:
  - `render_jobs(jobs: list[dict], py: str, cli: str) -> str`——注入给值守的待办段（逐字模板见 Step 3，测试按字面断言）
  - `opening_prompt_harness(harness: str, token: str, py: str, cli: str) -> str`——harness 版开场白（逐字模板）
  - `gate(store, sid, prompt, py, cli, ts=None)`：巡检提示下——`doorkeeper_by_session(sid)` 为空照旧 Blocked；认领本部门唤醒名单＋`claim_requests(harness)`；`update_harness_doorkeeper(harness, last_patrol=ts)`；**名单与请求都空**才 Blocked（新文案：`[link] 值守巡检：没有待唤醒的 agent，也没有待执行的操作，本轮拦下。`）；有名单时照旧起 `wait_started`；返回 `render_jobs(...) + '\n\n' + render_wake(...)`（无名单时只有 jobs 段，结尾句见模板）

- [ ] **Step 1: 失败测试**——①只有请求无名单：注入文本含 `【link 值守】有 1 项操作待执行`、含 `register --request <编号>`、**不含**表单值（名字"张三"只出现在请求文件、不出现在注入文本里）；②`test_gate_claims_each_request_once`：第二轮 gate 同一巡检→Blocked（请求已进 claimed）；③`test_gate_blocks_other_harness_doorkeeper`：wb 值守的巡检注入里没有 zcode 部门的请求；④名单与请求并存时注入先待办后名单、`wait_started` 已起；⑤`test_gate_skips_unreadable_request`：pending 里塞一个坏文件，gate 照常注入其余、不抛；⑥模板字面：`render_jobs` 与 `opening_prompt_harness` 的输出与 Step 3 的模板逐字相同（PY/CLI/编号/harness/令牌替换后）。

- [ ] **Step 2: 确认失败**

- [ ] **Step 3: 实现，模板逐字如下**（`%s` 依次替换；`PATROL_PROMPT` 引用本模块常量）

`render_jobs`（每项一块，按请求编号排序）：

```
【link 值守】有 {N} 项操作待执行：
- 请求编号 {id}（创建 agent）：调用 CreateSession，project 参数传你所在的项目（可用 ListProjects 查到），prompt 必须原样使用下面这一段（别的参数都不要传）：
{agent_prompt}
- 请求编号 {id}（建立部门 {harness} 的值守）：调用 CreateSession，project 参数传你所在的项目（可用 ListProjects 查到），prompt 必须原样使用下面这一段（别的参数都不要传）：
{opening_prompt_harness}
- 请求编号 {id}（归档会话 {sid}）：对会话 {sid} 调用 SetSessionArchived（archived 填 true），完成后用 Bash 运行 "{py}" "{cli}" request-done {id}。
全部处理完后：下面有唤醒名单就按名单下方的说明执行；没有名单就结束本轮。
```

`agent_prompt`（manual 档）：

```
你是 link_anything 的 agent。用 Bash 运行 "{py}" "{cli}" register --request {id}，注册完成后结束本轮，不要做别的。
```

`agent_prompt`（auto 档）：

```
你是 link_anything 的 agent。先用 Bash 运行 "{py}" "{cli}" register --request {id}。
注册完成后：探索当前工作目录的仓库（README、设计文档、目录结构），总结你能回答什么，再用 Bash 运行 "{py}" "{cli}" caps --add "名字=说明"（一条一项、可重复）自我声明 3～8 条能力项——说明里不要写路径、会话 ID——然后结束本轮。
```

`opening_prompt_harness`（照现有 `opening_prompt` 改第 1 步）：

```
你是 link_anything {harness} 部门的值守会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。
现在只做下面三步，不做任何别的事。

第 1 步：用 Bash 运行下面这条命令：
"{py}" "{cli}" doorkeeper-join --harness {harness} --token {token}

第 2 步：调用 CronCreate 新建定时任务，只用下面四个参数，必须原样使用：
title="link 值守巡检 每分钟"
cron="* * * * *"
recurring=true
prompt="{PATROL_PROMPT}"

第 3 步：只回复「已就绪」，然后结束本轮。

之后的规则：每分钟会收到一条以「【link 值守巡检】」开头的提示。上下文里没有「【link 值守】」的名单时，只回复 OK，不要调用任何工具；有名单时，严格按名单下方的说明执行。
```

- [ ] **Step 4: 全量测试通过**
- [ ] **Step 5: 提交** `feat(ui3): 闸门认领创建请求并注入固定模板；harness 版开场白`

### Task 7: cli——register --request

**Files:**
- Modify: `link/cli.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 2 `request/consume_request`、Task 4 `enqueue_reg/enqueue_caps`、`ask._cap_problem`
- Produces: `register --request <编号>`（会话侧）：读 `claimed/<编号>.json`——不是 kind=agent、或编号对不上，报错退出 1（`错误：没有这个待创建请求`）；校验请求里手填的每条能力（`ask._cap_problem`），不合法**整条拒绝**、不消费、退出 1；通过则 `enqueue_reg(name, sid, 'local', desc, harness)`，手填能力再 `enqueue_caps(name, sid, add, [])`，然后 `consume_request`；打印 `注册请求已入队（名字 X）。`＋router 不在线提示。`--name/--desc` 与 `--request` 互斥（同给报错）。

- [ ] **Step 1: 失败测试**——先 `store.write_request` 造一条 agent 请求（含 harness='wb'、手填 caps），`_run(['register', '--request', rid], sid='sid-new')`：退出 0、regs 队列有该请求（name/harness/session_id 对上）、caps 队列有一条、`claimed/` 里文件没了、输出含名字。auto 档：caps 队列空。`test_register_request_rejects_bad_caps`：caps 里塞说明换行的一条→退出 1、两个队列都空、请求文件还在 claimed。编号不存在→退出 1。缺 ZCODE_SESSION_ID→退出 1。
- [ ] **Step 2 → Step 3: 实现**（校验在入队之前；`main` 的 argparse 给 register 加 `--request`）
- [ ] **Step 4: 全量测试通过**
- [ ] **Step 5: 提交** `feat(ui3): register --request 从请求文件注册（会话 ID 取环境变量）`

### Task 8: cli——doorkeeper-join、request-done、doorkeeper --harness、howto

**Files:**
- Modify: `link/cli.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Produces:
  - `doorkeeper-join --harness <名> --token <令牌>`（会话侧）：扫 `claimed_requests()` 找 `kind=='harness'` 且 harness/令牌都对的那条；找到→`set_harness_doorkeeper(harness, 环境会话ID)`＋`consume_request`＋打印 `已登记值守会话（部门 X）。`；找不到→`错误：部门或令牌对不上（没有待认领的建部门请求）` 退出 1
  - `request-done <编号>`（会话侧）：`consume_request`（不存在也成功，打印 `没有这个请求（可能已销账）。`）——幂等，给手动归档兜底用
  - `doorkeeper --session <ID> [--harness <名>]`（操作者侧，harness 默认 zcode）：`set_harness_doorkeeper`；howto 文案加 `--harness` 一句
  - argparse：两个新子命令；`operator_cmds` **不含** doorkeeper-join/request-done（会话侧命令）

- [ ] **Step 1: 失败测试**——join 快乐路：写 harness 请求（令牌 tok1）→ `_run(['doorkeeper-join', '--harness', 'wb', '--token', 'tok1'], sid='sid-dk')` → 退出 0、`doorkeeper_of('wb')['session_id']=='sid-dk'`、请求销账；令牌错→退出 1、登记没写；`request-done` 销账＋不存在也退出 0；`doorkeeper --session s2 --harness wb` 登记到 wb；旧用法 `doorkeeper --session s2` 仍登记 zcode。
- [ ] **Step 2 → Step 3: 实现**
- [ ] **Step 4: 全量测试通过**
- [ ] **Step 5: 提交** `feat(ui3): doorkeeper-join 自登记（令牌）；request-done 销账；doorkeeper --harness`

### Task 9: ops——表单校验、写请求、建群与删除例程

**Files:**
- Modify: `link/ops.py`
- Test: `tests/test_ops.py`

**Interfaces:**
- Consumes: Task 2/3 的 store API、`ask._cap_problem`、`ask.MAX_CAPS`、`ported.valid_key`
- Produces（ui.py 的 POST 处理器按这些签名调）:
  - `request_agent(store, harness, name, desc, caps_mode, caps) -> dict`：校验（见下）全过→`store.write_request` 返回记录；任何不过抛 `ops.Invalid`（消息中文）
  - `request_harness(store, harness) -> dict`：校验过→生成 `token = secrets.token_urlsafe(24)` 写请求
  - `create_group(store, members) -> dict`：返回 `{'members': [...去重排序...], 'pairs': N}`；成员未注册抛 `ops.NotFound`
  - `delete_agent(store, name) -> dict`：返回 `{'name', 'session_id', 'leftovers': [...]}`；未注册抛 `ops.NotFound`
  - 校验规则（`request_agent`）：harness 是字符串且 `doorkeeper_of(harness)` 非空（否则 `Invalid('该部门没有值守，先建立部门')`）；name 过 valid_key/不叫 link/不含 `__`/`store.agent(name)` 为空/pending+claimed 里没有同名 agent 请求；desc 是字符串且 ≤500；caps_mode ∈ {'manual','auto'}；manual 时 caps 是 ≤20 条的 `[{name, desc}]` 且每条过 `ask._cap_problem`；auto 时 caps 忽略。`request_harness`：harness 过 valid_key 且 ≤64、不叫 link、不含 `__`，且不与"现有部门"（agents 记录的 harness ∪ `list_doorkeepers()` 的 harness ∪ pending/claimed 里 harness 类请求的 harness）重名
  - `delete_agent` 的删除面（spec §5.3 逐字）：`agents/<名>.json`、两方向全部边、`caps/<名>.json`、`wakestate/<名>.json`、`wake/<名>.json`、queue/regs 里 `name` 相同的请求（逐个读内容比对）、queue/msgs 里 `from` 是它的消息、`inbox/<名>/`、`archive/<名>/`、`outbox/<名>/` 三个目录整删；删前从记录取 `session_id` 与 harness；Windows 占用按 `set_caps` 的重试（50×0.002 秒）删，仍删不掉的收集进 `leftovers`；删完：`store.spool(session_id, store.notice_msg('你已注销：agent %s 已被操作者删除，你不再是 link 的 agent' % name))`，再 `store.write_request({'kind': 'archive', 'name': name, 'session_id': …, 'harness': …})`；`asks/` 不动（24h TTL）

- [ ] **Step 1: 失败测试**——`request_agent` 快乐路（写进 pending、字段齐）；名字占/叫 link/含 `__`/部门无值守/说明 501 字各抛 Invalid；`test_request_agent_rejects_bad_caps`：一条说明 201 字→Invalid、pending 为空；auto 档忽略 caps。`request_harness`：快乐路（token 24 字符以上、请求含 token）；与现有部门重名/与挂着的 harness 请求重名各抛 Invalid。`create_group`：两人建 4 个方向文件＋topo 队列一条；去重后不足两人抛 Invalid；成员不存在抛 NotFound。`delete_agent`：注册 A、接边、给信、写 caps/wakestate/outbox、队列入一条它发的消息——删除后这些全没了、`leftovers == []`、spool 有注销通知（from=='link'、正文逐字）、pending 有一条 kind=archive 的请求（带 A 的会话 ID 与 harness）；未注册抛 NotFound；模拟占用（mock `Path.unlink` 抛 PermissionError 一次）→该文件进 leftovers、其余照删。
- [ ] **Step 2 → Step 3: 实现**（目录删除用 `shutil.rmtree(..., ignore_errors=False)`＋逐文件重试的折法：先把目录里的文件按重试删，空了再 rmdir；锁：agents/edges/caps/wakestate 各自的既有目录锁，queue 两目录不加锁——与 router 的认领互斥靠改名原子性，残留由 deliver 拒投兜住）
- [ ] **Step 4: 全量测试通过**
- [ ] **Step 5: 提交** `feat(ui3): ops 写请求/建群/删除例程（校验＋注销通知＋归档请求）`

### Task 10: ui——快照扩展

**Files:**
- Modify: `link/ui.py`、`link/store.py`（删旧三件）
- Test: `tests/test_ui.py`

**Interfaces:**
- Produces:
  - `snapshot()['requests']`：`[{id, kind, harness, name?, state: 'pending'|'claimed', ts}]`（pending＋claimed 合并、宽容读、按 id 排序；坏文件报 `'requests/<文件名>'` 进 errors）
  - 部门推导＝agent 记录 ∪ `list_doorkeepers()`：只有值守、没有 agent 的 harness 也出一块（machine 取 `ops.this_machine()`、agents 空数组）；每块标题栏值守栏读本部门记录（Task 5 已接线）
  - `doorkeepers/` 读不出报 `'doorkeepers/<文件名>'` 进 errors
  - 删除 `store.doorkeeper()/set_doorkeeper()/update_doorkeeper()` 旧三件（最后一个调用者已在本任务迁完：snapshot 不再用、Task 5/8 已迁 wake/cli）

- [ ] **Step 1: 失败测试**——写一条 agent 请求（pending）与一条 archive 请求（claimed）→ 快照 `requests` 两项、state 各对、agent 请求带 name；`set_harness_doorkeeper('wb', …)` 不注册任何 wb agent → 快照部门里有 `(wb, ZHUANZ)` 一块、agents 空、值守栏 registered=True；坏请求文件→errors 含 `requests/`、其余照常；快照仍不改盘（既有 `test_snapshot_changes_nothing_on_disk` 继续绿）。
- [ ] **Step 2 → Step 3: 实现**（requests 的宽容读法照 `_agent_records` 的样式；删旧三件后全量测试必须仍绿——有残余调用者就是没迁干净）
- [ ] **Step 4: 全量测试通过**
- [ ] **Step 5: 提交** `feat(ui3): 快照下发 requests 与门部门∪值守的部门推导；删除旧值守三件`

### Task 11: ui——六条 POST 端点

**Files:**
- Modify: `link/ui.py`
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: Task 9 的四个 ops 函数、Task 2 的 cancel/resend、现有 `_rename` 的全套防线
- Produces: `POST_ROUTES` 增至九条；`MAX_BODY = 8192`；`_Handler` 增 `_read_json_body() -> tuple[dict|None, int|None]`（把 `_rename` 里的体解析抽成共用：返回 (解析好的对象, 出错时该回的状态码；正常时第二项 None)——`_rename` 改用它，行为不变，旧测试护住）：

| 路由 | 请求体 | 200 响应 | 出错 |
|---|---|---|---|
| `/api/agent/create` | `{harness, name, desc, caps_mode, caps}` | `{'ok': True, 'id': …}` | Invalid 400 `参数不合法` |
| `/api/harness/create` | `{harness}` | `{'ok': True, 'id': …}` | Invalid 400 `参数不合法` |
| `/api/group/create` | `{members: [..]}` | `{'ok': True, 'members': [...], 'pairs': N}` | Invalid 400 `参数不合法`；NotFound 404 `没有这个 agent` |
| `/api/agent/delete` | `{name}` | `{'ok': True, 'name', 'session_id', 'leftovers': [...]}` | NotFound 404 `没有这个 agent` |
| `/api/request/cancel` | `{id}` | `{'ok': True}` | 没这个请求 404 `没有这个请求` |
| `/api/request/resend` | `{id}` | `{'ok': True}` | 不在 claimed 404 `没有这个请求` |

体不是 JSON 对象/字段缺→400 `请求体不是 JSON 对象`（沿用 `_rename` 的固定句）；其余异常→500 固定句＋终端一行（照 `_router_start` 的兜底）。

- [ ] **Step 1: 失败测试**——每条路由正误两路（`_ServerTest` 现有样式：起 make_server、真 http 请求、令牌放 Authorization）：agent/create 成功写进 pending；名字占→400；group/create 成功落边＋topo；成员缺→404；delete 成功（盘上文件没了、响应带 leftovers: []）；cancel/resend 各自状态转移；错令牌→403、错 Host→403、超大体（>8192）→413、非 JSON→415、体不是对象→400；不在白名单的 POST 路径→404；`test_only_listed_get_paths_exist` 更新（九条都在表里）。
- [ ] **Step 2 → Step 3: 实现**（六个处理函数一个样式；`_rename` 换用 `_read_json_body` 是纯重构）
- [ ] **Step 4: 全量测试通过**
- [ ] **Step 5: 提交** `feat(ui3): 六条写接口——建 agent/harness/群、删 agent、取消与重发请求`

### Task 12: index.html——表单、按钮与"进行中的操作"

**Files:**
- Modify: `link/static/index.html`
- Test: `tests/test_ui.py`（页面源码断言，样式照旧）

**Interfaces:**
- Consumes: 快照的 `requests` 与部门数据、Task 11 的六条 POST
- Produces: 页面交互（全部原生 JS，无框架）：
  - 部门块标题栏右侧 `＋ 添加成员` → 弹层表单：名字（单行，即时校验：字符集/不叫 link/不含 `__`/不与现有 agent 重名——名单来自快照）、说明（多行，≤500）、能力二选一（radio：手填/自动；手填是一个多行 textarea，一行一条 `名字=说明`，≤20 行；自动时说明框预填 `<部门名> 仓库代言人`）；提交 POST `/api/agent/create`（harness 用该部门的）
  - 通讯录底部常驻 `＋ 新建部门` → 单字段表单 → POST `/api/harness/create`
  - agent 详情视图加 `删除` 按钮（危险动作放详情不放行上）：二次确认（原生 confirm）→ POST `/api/agent/delete` → 行消失；响应 leftovers 非空时提示"N 个文件没删掉（被占用），稍后再删一次"
  - 通讯录底部横带 `进行中的操作`：列出快照 `requests`（每项：kind 图标/文字、名字或部门、状态芯片"待值守"/"已交值守"、取消与重发按钮）；部门块内 pending 的 agent 请求显示为**幽灵行**（半透明、带状态芯片）
  - 群聊页 `＋ 新建群聊`：全部 agent 复选多选（≥2 才可提交）；提交前本地算**并群预告**（选中成员＋它们已所在群的全部成员的并集，显示"这会把这些成员并成一个 N 人群"）；POST `/api/group/create`
  - 所有表单输入的回车提交带 IME 守卫（`isComposing` 不提交——照改名输入框的现成做法）
  - fetch：GET `/api/state` 之外新增的 POST 全部带 Authorization 头、`Content-Type: application/json`；成功后立刻刷一轮快照
- [ ] **Step 1: 失败测试**（源码断言）——页面含 `添加成员`、`新建部门`、`新建群聊`、`进行中的操作`、`删除` 与二次确认字样；`fetch(` 的每一处目标都在 `/api/` 白名单内（更新既有 `test_page_polls_only_the_state_api_with_token` → 改名 `test_page_fetches_only_known_api_paths`：正则数 fetch 调用、逐个对表白名单 `/api/state|/api/agent/create|/api/harness/create|/api/group/create|/api/agent/delete|/api/request/cancel|/api/request/resend`）；含 `isComposing`；中文文案抽查不含半角逗号（抽"进行中的操作"一带）。
- [ ] **Step 2 → Step 3: 实现**（弹层与横带的 DOM/CSS 照第二期的折叠/改名样式；并群预告＝在快照 groups 上做并查集）
- [ ] **Step 4: 全量测试通过**
- [ ] **Step 5: 提交** `feat(ui3): 页面表单与操作横带——添加成员、新建部门、删除、建群与并群预告`

### Task 13: 集成、真机全链路与收尾（主会话执行）

**Files:**
- Test: `tests/test_e2e.py`（新增用例）
- Modify（文档对齐）: spec §5.7/§10 补验收记录；`2026-11-29-link-anything-ui-design.md` 开头的增补指引加一行指向第三期 spec

**Interfaces:**
- Consumes: 前面全部
- Produces: 端到端证据＋收尾文档

- [ ] **Step 1: 集成测试（自动化全链路的文件部分）**——临时根上：`write_request`（agent，manual caps）→ `wake.gate`（以值守会话身份喂巡检提示）→ 注入文本含模板；模拟新会话 `_run(['register', '--request', rid], sid='sid-new')` → `router.run_once(store)` → `store.agent(name)` 存在且 `harness` 对、欢迎信在它收件箱、caps 已裁决且回执在；再删：`ops.delete_agent` → 文件全清、spool 有注销通知、archive 请求在 pending；**复活窗口钉住**：重新 `enqueue_reg` 同名＋`run_once` → agent 又在了（再删即净，断言与 spec §7 一致）。
- [ ] **Step 2: 真机全链路（主会话，临时 LINK_DATA，不碰生产数据）**——临时根起一个 `cli.py serve`（router）；写一条 agent 请求并人工触发 `wake.gate` 得到注入文本；主会话照模板 CreateSession 一个真会话，prompt 用模板原文、但命令前缀 `LINK_DATA=<临时根>`（冒烟变体，记录在案）；等它跑完，验：临时根 `agents/<名>.json` 存在、欢迎信在它收件箱、请求已销账；再照 `opening_prompt_harness`（同样加 LINK_DATA 前缀）建一个真会话验 `doorkeeper-join` 写出 `doorkeepers/<harness>.json`。跑完：归档两个会话、停 router、删临时根。
- [ ] **Step 3: 全量回归＋文档**——`python -m pytest tests/ -q` 全绿；spec 补 spike/验收记录；第一期文档加指向行。
- [ ] **Step 4: 提交** `test(ui3): 端到端链路集成与复活窗口；docs 对齐`

---

## 对 spec 的执行期裁定（交付时向用户报备）

1. **MAX_BODY 4096→8192**：合法满额表单超过 4096，会被 413 误伤（spec §5.6 的数字与字段上限对撞）。
2. **deliver 拒投日志**由 store 自记 `log/deliver-drops.log`（一行：谁、什么消息、已丢弃），不逐个调用点记——内容同 spec §5.3 的意图，落点从 router-errors.log 换成专文件。
3. **删除残留上报**走 POST 响应的 `leftovers` 字段＋界面提示，不进快照 errors——快照每 2 秒扫全目录对注册表太贵（spec §5.3"进快照 errors"按此修读）。
4. **spike 第 4 项（全链路）**移到 Task 13 收尾执行——它需要本期代码（register --request），无法真正"先于一切代码"；§9 的 1–3 项照旧先行。
5. 请求文件里 pending 的坏文件由快照报 `requests/<文件名>`（比 spec §5.6 的笼统 `requests/` 更可定位）。

## 验收对照（spec §10）

- 自动（我来做）：Task 2–11 的全部单测＋Task 13 集成＝请求生命周期、闸门放行与只认领一次、模板逐字、register --request、doorkeeper-join 令牌两支、claim_wake 过滤、deliver 拒投、删除全清与残留上报、六条端点正误两路、页面结构；287＋新增全绿。
- 留给操作者（真机五步，spec §10 原文）：建 agent 全流程（含批准点击与约 1 分钟延迟）、自动档总结、建 harness"已就绪"、删 agent（会话进归档、恢复后见注销通知）、建群聊并群预告——回报后补进 spec。
