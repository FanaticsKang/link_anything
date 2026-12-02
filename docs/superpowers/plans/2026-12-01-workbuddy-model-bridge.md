# WorkBuddy 模型桥实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 WorkBuddy 桥装成 ZCode 里可选的模型 `workbuddy:chat`——对话消息经本地 anthropic-messages 端点转成 link ask，桥线程驱动 WorkBuddy CDP UI 作答，答案作为模型输出原生显示；一 ZCode 对话同步一 WorkBuddy 话题。

**Architecture:** B 形态（用户定）：`link serve` 宿两个线程——模型网关（本地 HTTP/SSE，以 agent `workbuddy-gw` 身份发 ask、挂等 answer）＋ WorkBuddy 桥（agent `workbuddy`，认领 ask、CDP 驱动、answer 回信）。CDP 驱动与桥框架从分支 `workbuddy-bridge-w2@fdeab9b` 摘回改造；网关按请求头 `x-zcode-query-source` 允许清单分流（只转发 `main_turn`，起标题/记忆提取等后台调用本地应答）。

**Tech Stack:** Python 3.12 标准库（http.server、json、subprocess、threading）；无新依赖。

**Spec:** `docs/superpowers/specs/2026-12-01-workbuddy-model-bridge-design.md`（f74700c）。计划从 spec 取值；执行者两份都读。

## Global Constraints

- 测试跑法：`python -m unittest discover -s tests -q`（**本机无 pytest**）。基线＝main@de861bb 的 388 测试全绿，每任务结束全绿。
- 实现全部在 worktree 14ee（分支 `workbuddy-model-bridge`）；主检出 `C:\Users\kang\Documents\project\link_anything` 是活系统，**不直接改**。
- 摘回源＝分支 `workbuddy-bridge-w2@fdeab9b`（`git show workbuddy-bridge-w2:link/<file>`）。摘回是**重新对接**：ui-3 之后 store/wake/cli/router 分叉数百行、桥挂载点在 main 上不存在——照当前 main 的代码结构落，不照旧 diff。
- 子进程调 cli 一律 PYTHONUTF8=1（分支 run_cli 已带，摘回时保留）。
- 回环 HTTP 探测/测试客户端一律绕代理：`urllib.request.build_opener(urllib.request.ProxyHandler({}))`（本机常驻 Clash）。
- 会话内拉起 serve 前先 `os.environ.pop('ZCODE_SESSION_ID', None)`（操作者防线，测试同理）。
- 注释中文、密度与现有文件一致；每任务至少一提交，提交信息格式照 git log（`feat(wbcdp): …` 这类）。
- 只读 WorkBuddy 问答界面；不碰 127.0.0.1:57842 私有 API。
- 常量值以 spec §6/§11 为准，本计划已逐字抄录，不得改值不改文档。

## Review Focus

1. **纯 `<system-reminder>` 的用户消息**（剥完为空）——网关应回错误文本「（空问题）…」，不崩不空转。测试：Task 7（构造 content 只有 reminder 块的 turn 请求）。
2. **ask body 是 JSON 但缺字段/类型错**（半坏结构）——桥按旧语义（普通提问，每问新开）处理并记日志，不崩。测试：Task 5（`parse_ask_body` 对 `{"conv":1}`、`"{}"` 等的返回）。
3. **bridge-conv.json 读不出/手改坏**——按无映射处理（全部新建话题），不崩。测试：Task 5（写坏文件后 `load_conv_map` 返回 `{}`）。
4. **SSE 写到一半客户端断开**（用户中断回合）——ping/答案写入的 BrokenPipe 被吞、记一行日志、请求线程正常收尸，网关线程不崩。测试：Task 7（handler 对 wfile 写异常的兜底分支）。
5. **安装命令撞上应用并发重写 provider_config.json**（回读不一致）——拒绝写入并打印手动步骤，不半写。测试：Task 9（回读校验失败路径）。

---

### Task 1: answer 通道上限 32000

**Files:**
- Modify: `link/store.py:32`（MAX_BODY 旁）与 `enqueue_answer`（store.py:542）
- Test: `tests/test_ask.py:462-464`（更新钉死的用例）

**Interfaces:**
- Consumes: 现有 `Store.enqueue_answer(sender, reply_to, body, mid)`。
- Produces: `MAX_ANSWER_BODY = 32000`（模块级常量，后续任务不依赖它，但 spec §6.13 钉死）。

- [ ] **Step 1: 改钉死用例（先红）**

`tests/test_ask.py` 的 `test_long_bodies_are_cut_to_max_body` 改为：

```python
def test_long_bodies_are_cut_to_max_body(self):
    self.assertEqual(len(self.store.enqueue_answer('B', 's1', '长' * 9000, 'a1')['body']), 9000)
    self.assertEqual(len(self.store.enqueue_answer('B', 's1', '长' * 33000, 'a2')['body']), store.MAX_ANSWER_BODY)
    self.assertEqual(len(self.store.enqueue_ask('A', 'q1', '查合同', '题' * 9000, 's2')['body']), store.MAX_BODY)
```

另加一条：`self.assertEqual(store.MAX_ANSWER_BODY, 32000)`。

- [ ] **Step 2: 跑测试确认红**

Run: `python -m unittest discover -s tests -q`
Expected: FAIL（MAX_ANSWER_BODY 不存在）

- [ ] **Step 3: 实现**

store.py:32 旁加 `MAX_ANSWER_BODY = 32000`；`enqueue_answer` 的 `[:MAX_BODY]` 改 `[:MAX_ANSWER_BODY]`（`enqueue_ask` 与 `enqueue_message` 不动——只放宽 answer，spec §6.13）。参考分支 d27b1af 的 store 半（显示截断那半不要）。

- [ ] **Step 4: 全绿**

Run: `python -m unittest discover -s tests -q` → OK

- [ ] **Step 5: Commit**

```bash
git add link/store.py tests/test_ask.py
git commit -m "feat(ask): answer 通道上限单独放宽到 32000（d27b1af 摘回半）"
```

### Task 2: 摘回 wbws＋wbmark（纯库）

**Files:**
- Create: `link/wbws.py`、`link/wbmark.py`（从 `workbuddy-bridge-w2:link/` 原样摘回，含零宽水印清洗的 fdeab9b 版）
- Test: `tests/test_wbmark.py`（原样摘回）

**Interfaces:**
- Produces: `wbws.WSClient`、`wbws.WSError`；`wbmark.html_to_markdown(html: str) -> str`。Task 3 的驱动 import 这两个。

- [ ] **Step 1: 摘文件**

`git show workbuddy-bridge-w2:link/wbws.py > link/wbws.py`（wbmark.py、tests/test_wbmark.py 同法）。逐行核对无 import 依赖 main 上不存在的模块（两者都是纯标准库）。

- [ ] **Step 2: 跑测试**

Run: `python -m unittest discover -s tests -q` → OK（test_wbmark 全过；wbws 由 Task 3 的假 ws 服务器测）

- [ ] **Step 3: Commit**

```bash
git add link/wbws.py link/wbmark.py tests/test_wbmark.py
git commit -m "feat(wb): 摘回 wbws 极简 ws 客户端与 wbmark 还原器（workbuddy-bridge-w2 原样）"
```

### Task 3: 摘回 wbcdp＋模拟聊天页＋冒烟

**Files:**
- Create: `link/wbcdp.py`、`tests/test_wbcdp.py`、`tests/wbhelpers.py`、`tests/html/mock_chat.html`（四件全部原样摘回，含六轮 W2 修复）

**Interfaces:**
- Consumes: `wbws.WSClient`、`wbmark.html_to_markdown`。
- Produces: `wbcdp.CDPPage(ws_url, timeout=10.0)`（`.send/.evaluate/.close`）、`wbcdp.CDPError`/`ConnectError`、`wbcdp.WorkBuddyDriver(port=9222, url_pattern='app.asar/renderer', step_timeout=10.0, …)`（`.ask(question) -> str`）、`wbcdp.SELECTORS`。Task 5 在此文件加方法、Task 10 回填侧栏选择器。

- [ ] **Step 1: 摘四件文件**（同 Task 2 手法；`tests/html/` 目录随 mock_chat.html 一起建）

- [ ] **Step 2: 跑测试**

Run: `python -m unittest discover -s tests -q` → OK（含无头 Chrome 冒烟；找不到 Chrome 的机器自动 skip）

- [ ] **Step 3: Commit**

```bash
git add link/wbcdp.py tests/test_wbcdp.py tests/wbhelpers.py tests/html/
git commit -m "feat(wbcdp): 摘回 WorkBuddy 驱动＋模拟聊天页＋冒烟（含六轮 W2 实锤）"
```

### Task 4: register 加 --harness 参数

**Files:**
- Modify: `link/cli.py`（register 子命令 argparse 与 `_cmd_register` 的 enqueue 路径，约 695-700 行区）
- Test: `tests/test_router.py`（register 流已有用例处附近加）

**Interfaces:**
- Consumes: `store.enqueue_reg(name, sid, 'local', desc, harness)`（cli.py:192 的 --request 路径已经在传 harness——本任务把 --name 路径接通同款）。
- Produces: `register --name X --desc Y --harness Z`；Task 5/7 的服务 agent 注册子进程都用它落 workbuddy 部门（spec §7）。

- [ ] **Step 1: 写失败测试**

register 一条 `--harness workbuddy` 的请求经 `run_once` 处理后，`store.agent(name)['harness'] == 'workbuddy'`；不传 --harness 时记录无 harness 字段（照旧落 zcode 部门）；`--harness` 与 `--request` 互斥报错与现有 --name/--desc 同款文案。

- [ ] **Step 2: 跑红** → FAIL

- [ ] **Step 3: 实现**

argparse 加 `r.add_argument('--harness', default=None)`；`_cmd_register` 的 --name 分支把 `args.harness or ''` 传进 `store.enqueue_reg`（与 192 行 --request 路径同一接法）。harness 值过 `valid_key`。

- [ ] **Step 4: 全绿** → `python -m unittest discover -s tests -q` OK

- [ ] **Step 5: Commit** `git commit -m "feat(register): --harness 参数接通（store.enqueue_reg 已支持）"`

### Task 5: 摘回桥框架＋改造（对话同步三层）

**Files:**
- Create: `link/bridge.py`（分支摘回后改造）、`tests/test_bridge.py`（摘回后按新行为改）
- Modify: `link/wbcdp.py`（驱动加续问/回切方法）、`link/store.py`（置 `SERVICE_SID_PREFIX` 常量，一行）、`tests/html/mock_chat.html`（加侧栏任务列表）

**Interfaces:**
- Consumes: `wbcdp.WorkBuddyDriver`（Task 3）、`run_cli` 子进程模式（分支 bridge.py 原样）、Task 4 的 `register --harness`。
- Produces（后续任务依赖的精确形状）:
  - 常量：`link/store.py` 置 `SERVICE_SID_PREFIX = 'link-bridge-'`（Task 8 的 wake 排除 import 它）；`link/bridge.py` 里 `BRIDGE_HARNESS = 'workbuddy'`、`BRIDGE_SID = SERVICE_SID_PREFIX + 'workbuddy'`、`GW_HARNESS = 'workbuddy-gw'`、`GW_SID = SERVICE_SID_PREFIX + 'workbuddy-gw'`、`CAP_NAME = 'workbuddy问答'`、`ERR_CONNECT = '桥未连上 WorkBuddy（需带调试端口启动）'`、`ERR_SELECTORS = '桥选择器失效，需维护'`、`POLL_INTERVAL = 2.0`、`BRIDGE_JOIN_TIMEOUT = 190.0`。
  - `parse_ask_body(body) -> dict | None`：body 是 JSON 对象且 `conv`/`q` 都是 str 时返回 `{'conv':…, 'q':…, 'ctx': body.get('ctx') if str else ''}`；其余（非 JSON、非对象、字段缺/类型错）一律 `None`＝旧语义普通提问（记日志）。
  - `load_conv_map(store) -> dict`／`save_conv_map(store, map)`：数据根 `bridge-conv.json`，形如 `{"<conv>": {"title": str, "ts": float}}`；读不出/坏 JSON 返回 `{}`。
  - `Bridge(store, driver_factory, sleep=time.sleep)`：`.start()/.stop()/.join(timeout)`；注册时序照分支 startup（register→等 agents/<名>.json→caps），注册命令加 `--harness workbuddy`。
  - 驱动新增：`WorkBuddyDriver.ask(question, new_topic=True) -> str`（`new_topic=False` 跳过 `_click_new_chat`，直接走清空/打字/发送/等完/读答案）；`WorkBuddyDriver.switch_topic(title) -> bool`（点侧栏文本匹配条目；`SELECTORS` 新增 `'sidebar_item'` 键，值先空串——找不到条目返回 False）；`WorkBuddyDriver.current_topic_title() -> str`（读侧栏当前条目文本，读不到返回 `''`）。

- [ ] **Step 1: 写失败测试（改造行为）**

test_bridge.py 在摘回的基础上新增：
- `parse_ask_body`：`'{"conv":"c1","q":"问"}'` → dict；`'{"conv":1,"q":"x"}'`、`'{}'`、`'普通问题'`、`'{"conv":"c","q":"x","ctx":5}'`（ctx 非串按 `''` 收）→ None 或降级值，逐字面量钉。
- 对话同步三层（假驱动记录动作序列）：
  - 同 conv 第二问 → 假驱动收到 `ask(q, new_topic=False)`，不点新建；
  - 换 conv 且映射里有 → 调 `switch_topic(title)`；返回 False → 新建＋打进去的是 `先前对话：\n<ctx>\n\n<q>`；
  - 新 conv 首问（ctx 空）→ `ask(q, new_topic=True)`；
  - 答完新 conv 后 `current_topic_title()` 读到标题 → 写进 conv 映射；读不到（返回 `''`）→ 用 q 前 30 字兜底；
  - 非 JSON body → 旧语义（每问新开、原文照打）。
- `load_conv_map`：坏文件/无文件 → `{}`。

- [ ] **Step 2: 跑红** → FAIL

- [ ] **Step 3: 实现**

bridge.py 摘回后：`poll_once`/`_answer_one` 里 body 先过 `parse_ask_body`；None 走分支旧路径。是 dict 则按 `self._current_conv`（实例属性，进程内存）＋conv 映射走三层（找不到＝新建＋ctx 前缀）。答完把 `current_topic_title()` 兜底 q[:30] 存进映射、更新 `_current_conv`。mock_chat.html 加侧栏 `<ul>`＋条目（切换脚本：点条目清空消息区模拟换话题）——test_wbcdp 的假驱动冒烟同步加 `new_topic=False` 与 `switch_topic` 用例。`ctx` 前缀逐字：`'先前对话：\n%s\n\n%s' % (ctx, q)`。

- [ ] **Step 4: 全绿** → OK

- [ ] **Step 5: Commit** `git commit -m "feat(bridge): 摘回桥框架＋对话同步三层（续问/回切/降级）＋ask body JSON 协议"`

### Task 6: 网关协议纯函数

**Files:**
- Create: `link/bridgegw.py`（本任务只写纯函数区）
- Test: `tests/test_bridgegw.py`（新建）

**Interfaces:**
- Produces（全部纯函数、无 IO）:
  - `classify(query_source) -> str`：`'main_turn'→'turn'`、`'session_title'→'title'`、其余（含 `None`）→`'local'`。
  - `latest_user_text(payload: dict) -> str`：messages 里最后一条 `role=='user'` 的 content text 块拼接；没有 → `''`。
  - `strip_reminders(text: str) -> str`：删 `<system-reminder>…</system-reminder>` 块（`re.S` 非贪婪）。
  - `local_title(question) -> str`：`json.dumps({'title': question[:30]}, ensure_ascii=False)`。
  - `LOCAL_MINIMAL = '（桥接会话的后台调用，本地跳过）'`。
  - `build_body(conv, q, ctx) -> str`：`json.dumps({'conv':…, 'q':…, 'ctx':…}, ensure_ascii=False)`。
  - `compact_ctx(messages, max_turns=6, per_turn=1000, total=6000) -> str`：除最后一条 user 消息外的历史轮，格式 `'用户：…\n助手：…'` 逐轮截 per_turn、总截 total。
  - `sse_chunk(event, data) -> bytes`：`('event: %s\ndata: %s\n\n' % (event, json.dumps(data, ensure_ascii=False))).encode('utf-8')`。
  - `answer_events(answer, model) -> list[tuple[str, dict]]`：六事件（message_start/content_block_start/content_block_delta〔单个 text_delta 全文〕/content_block_stop/message_delta/message_stop），形状照 spike 实测（spec §6.11）。
  - `json_response(answer, model) -> dict`：`{id:'msg_wbgw', type:'message', role:'assistant', content:[{type:'text',text:answer}], model, stop_reason:'end_turn', stop_sequence:None, usage:{input_tokens:1, output_tokens:5}}`。

- [ ] **Step 1: 写失败测试**

用 spike 的真实形状做夹具：session_title 的 system 首词、main_turn 带 23k reminder 的 user 消息、`project_memory_extract` 来源、content 块数组。断言逐字面量（title 的 30 字截断、reminder 剥净、compact_ctx 的轮数与字数上限、六事件名序列与 delta 全文、LOCAL_MINIMAL 常量）。

- [ ] **Step 2: 跑红** → FAIL

- [ ] **Step 3: 实现**（纯函数，签名即文档；正则一处：`re.compile(r'<system-reminder>.*?</system-reminder>', re.S)`）

- [ ] **Step 4: 全绿** → OK

- [ ] **Step 5: Commit** `git commit -m "feat(bridgegw): 网关协议纯函数——允许清单/剥离/标题/SSE 编码/ctx 压缩"`

### Task 7: 网关 HTTP 线程与 ask 回路

**Files:**
- Modify: `link/bridgegw.py`（加 Gateway 类与 handler）、`link/bridge.py`（把 Bridge.startup 的注册时序抽成模块级 `startup_service`，两处共用）
- Test: `tests/test_bridgegw.py`（加 e2e 与并发用例）

**Interfaces:**
- Consumes: `ask.start_ask(store, name, caps, body) -> dict`（rec['ask']）、`ask.wait_answers(store, name, ask_id, timeout, sleep=, clock=) -> dict`（result['items'][i]['answer'] 是消息 dict 或 None）；Task 5 的常量（`GW_HARNESS`/`GW_SID`/`CAP_NAME`）与 Bridge 的注册时序；Task 6 纯函数。
- Produces:
  - `bridge.startup_service(store, name, sid, desc, harness, caps_spec, cli, stop_event, sleep, log) -> bool`（True＝注册确认且 caps 已发〔caps_spec 为 None 时只注册〕；False＝停止事件置位）；
  - `bridgegw.GW_WAIT_TIMEOUT = 200.0`、`bridgegw.GW_PING_INTERVAL = 10.0`；
  - `Gateway(store, port=8765, stop_event=None, sleep=time.sleep, log=None)`：`.start() -> Thread`、`.stop()`、`.join(timeout)`。Task 8 的 serve 挂载用。

- [ ] **Step 1: 写失败测试（先协议再 e2e）**

- handler 分流：POST `/api/v1/messages`（用 `build_opener(ProxyHandler({}))` 直连本地端口）：
  - `x-zcode-query-source: session_title` → JSON 响应含 `{"title":…}` 文本；
  - `project_memory_extract` → 响应正文＝`LOCAL_MINIMAL`，且 store 队列里没有 ask 入队；
  - `main_turn`＋`stream: true` → SSE（Content-Type `text/event-stream`），正文含六事件与答案文本；等待期 ping 帧出现（假时钟把 PING_INTERVAL 缩短验证）；
  - 非 stream 的 main_turn → 整段 JSON 响应。
- e2e（spec T4/T5/T6/T7）：临时数据根挂 `Bridge`（假驱动 echo：记录 `ask(question, new_topic)` 动作、回固定答案）＋ `Gateway`；请求前后各跑 `run_once(store)` 若干次驱动路由；断言：
  - SSE 正文含假驱动答案；
  - 同 conv 两连发 → 假驱动第二问 `new_topic=False`；
  - 并发两请求（两线程）→ 假驱动按序答两条、两响应各自正确不串；
  - 假驱动抛 `ConnectError` → 响应正文含 `ERR_CONNECT`；桥不挂 → 响应正文含「没有人声明这项能力」代答（ask 机制既有）；
  - 挂等超时（timeout 参数调小＋假时钟）→ 响应正文含超时错误文本 `'桥 %d 秒内未归答案'`；
  - 纯 reminder 的 user 消息 → 响应正文含「（空问题）」（Review Focus 1）；
  - wfile 写抛 BrokenPipeError → 线程不崩、log 记一行（Review Focus 4）。
- 网关身份时序：Gateway run() 先注册 `workbuddy-gw`（register --harness workbuddy、desc `桥接用法：WorkBuddy 模型网关（serve 宿）`、无 caps）再开 HTTP——测试形状照 test_bridge 的时序用例。

- [ ] **Step 2: 跑红** → FAIL

- [ ] **Step 3: 实现**

`Gateway`：ThreadingHTTPServer 绑 `('127.0.0.1', port)`；run() 里注册（复用 bridge.py 的子进程 run_cli＋等待 agents/<名>.json 的时序——从 Bridge.startup 抽出模块级 `startup_service(store, name, sid, desc, harness, caps_spec, cli, stop_event, sleep, log) -> bool`，Bridge 与 Gateway 共用）；`serve_forever` 换成「stop_event 轮询＋serve_forever(poll_interval=0.3)」。handler 主回合流程：

```
source = headers.get('x-zcode-query-source')
kind = classify(source)
kind=='title'  → json 响应 local_title(strip_reminders(latest_user_text))
kind=='local'  → json 响应 LOCAL_MINIMAL，log 记一行来源
kind=='turn'   → q = strip_reminders(latest_user_text(req))
                 q 为空 → 答案置 '（空问题）本次请求没有可转发的正文'
                 body = build_body(headers['x-session-id'], q, compact_ctx(req['messages']))
                 rec = ask.start_ask(store, GW_HARNESS, [CAP_NAME], body)
                 stream → 先发 200＋text/event-stream 头
                 result = ask.wait_answers(store, GW_HARNESS, rec['ask'],
                                           timeout=GW_WAIT_TIMEOUT(200.0),
                                           sleep=ping_sleep, clock=…)
                 答案文本 = items[0]['answer']['body']（None→超时文本；
                   夹在 answer 消息里的 ERR_* 原样透传＝响亮失败）
                 stream → 逐帧写 answer_events(...)；非流式 → json_response
```

`ping_sleep`：包装函数，距上次 ping ≥10 秒（`GW_PING_INTERVAL`）就先写一帧 `('ping', {'type':'ping'})` 再睡——wait_answers 的 sleep 参数注入点就是它（ASK_POLL=0.3 与 ping 10s 在此解耦）。所有 `wfile.write` 包 try/except（BrokenPipeError/ConnectionResetError/OSError → log 一行、结束本请求线程）。

- [ ] **Step 4: 全绿** → OK

- [ ] **Step 5: Commit** `git commit -m "feat(bridgegw): 网关 HTTP 线程——允许清单分流、ask 回路、SSE ping 保活、e2e"`

### Task 8: serve 挂载＋bridge.json＋bridge 命令＋唤醒排除

**Files:**
- Modify: `link/router.py`（serve() 挂两线程＋收尾）、`link/cli.py`（`bridge` 子命令）、`link/wake.py`（sweep 一行排除，import store 的 SERVICE_SID_PREFIX）
- Test: `tests/test_router.py`、`tests/test_wake.py`、`tests/test_cli.py`（各就近加）

**Interfaces:**
- Consumes: Task 5 `Bridge` 与 `store.SERVICE_SID_PREFIX`、Task 7 `Gateway`、分支 0a75ee0 的挂载与命令形状。
- Produces: 数据根 `bridge.json` 形如 `{"workbuddy": true, "port": 8765}`（`_bridge_on(store)` 宽容读：读不出/不是对象/workbuddy 不真 → 关；`_bridge_port(store)` 默认 8765）；`link bridge [on|off|model]`、`link bridge model [--remove]`（model 本体在 Task 9，本任务先把子命令骨架与「未实现」占位文案装好）。

- [ ] **Step 1: 写失败测试**

- sweep 排除：agents 里放 `session_id='link-bridge-workbuddy'`、`'link-bridge-workbuddy-gw'` 且收件箱有信 → `sweep` 不写唤醒请求；普通会话照旧（照分支 T8 形状）。
- 挂载：临时数据根写 `bridge.json` `{"workbuddy": true, "port": 9999}` → serve 启动路径挂出 Bridge＋Gateway（假驱动工厂注入；断言 Gateway 端口 9999）；`workbuddy` 假/缺/坏 → 不挂、serve 循环照旧。
- 停止收尾（照分支 T11 形状）：停止标记 → 两个线程 stop＋join；桥的当条照答完；网关在途请求尽力回 `'桥正在停止'` 文本；join 有上限、守护属性保证退出。
- `bridge on/off`：写 bridge.json（保留已有 port 字段）；无参显示状态；命令过 `require_operator_terminal`（会话内拒、退出 2）。

- [ ] **Step 2: 跑红** → FAIL

- [ ] **Step 3: 实现**

router.py 照分支 serve() 形状：`_mount(store)` 读配置返回 `(bridge, gateway)` 或 `None`；`finally` 里先 `gateway.stop(); gateway.join(10)`（HTTP 收尾快）再 `bridge.stop(); bridge.join(BRIDGE_JOIN_TIMEOUT)`，join 超时记 `_log_router_error`。cli.py 的 `bridge` 子命令照 `_cmd_bridge` 分支形状改（写 bridge.json 不经队列）。wake.py sweep 循环里加一行：`if str(rec.get('session_id', '')).startswith(SERVICE_SID_PREFIX): continue`（放 idle 判断之前——服务 sid 永远不叫醒）。

- [ ] **Step 4: 全绿** → OK

- [ ] **Step 5: Commit** `git commit -m "feat(serve): 桥＋网关挂载、bridge.json、bridge 命令、唤醒排除（0a75ee0 重对接）"`

### Task 9: `link bridge model` 供应商安装命令

**Files:**
- Modify: `link/cli.py`（`bridge model` 实现；复用 `_patch_config`（cli.py:460）的备份＋临时替换＋回读校验）
- Test: `tests/test_cli.py`（加安装组）

**Interfaces:**
- Consumes: `_patch_config(path, cfg, backup_raw)`、`_bridge_port(store)`。
- Produces: `bridge_model_install(store, config_path, remove=False) -> tuple[bool, str]`（成功/失败＋给用户看的一句话；drift 时 False＋手动三步文案）。安装的配置结构（spec §11 逐字）：

```python
PROVIDER_ID = 'workbuddy-bridge'
MODEL_ID = 'workbuddy:chat'
provider_rule = {'providerId': PROVIDER_ID, 'providerName': 'WorkBuddy 桥', 'templateId': None,
                 'config': {'group': 'standard-personal',
                            'access': {'type': 'api-key', 'apiKey': secrets.token_hex(8)},
                            'api': {'type': 'anthropic-messages',
                                    'baseUrl': 'http://127.0.0.1:%d/api' % port},
                            'personalModelIds': [MODEL_ID], 'modelOrder': [MODEL_ID]}}
model_rule = {'modelId': MODEL_ID, 'providerId': PROVIDER_ID, 'config': {'enabled': True}}
```

- [ ] **Step 1: 写失败测试**

临时目录造一份带三个原供应商的 provider_config.json（结构照真实文件脱敏简化）：
- install → 三个列表各多一项、providerOrder 尾部追加 `workbuddy-bridge`、幂等（二装不重复）；
- `--remove` → 精确摘净、与原文件等价；
- drift：`schemaVersion: 2` 或缺 `config.modelConfigRules` → 拒改、返回文案含「手动」三步（设置里加 anthropic-messages 供应商）；
- 回读校验失败（monkeypatch 写入后回读不等）→ 拒改不半写（Review Focus 5）；
- baseUrl 端口取 bridge.json 的 port（9999 时 url 含 9999）。

- [ ] **Step 2: 跑红** → FAIL

- [ ] **Step 3: 实现**

路径 `Path.home() / '.zcode' / 'v2' / 'provider_config.json'`。drift 守卫：顶层必须 `schemaVersion == 1` 且 `config` 下三键齐（providerOrder/providerConfigRules.providerRules/modelConfigRules.providerModelRules 均为期望类型），否则拒。安装幂等：已有同 providerId 的规则整块替换（保 providerOrder 不重复追加）。操作者命令（require_operator_terminal）。真实文件改动照 hooks on 的纪律：不回显内容（内含密钥）。

- [ ] **Step 4: 全绿** → OK

- [ ] **Step 5: Commit** `git commit -m "feat(cli): bridge model 命令——供应商幂等安装/摘除/漂移守卫"`

### Task 10: W1' 侧栏勘察回填＋收尾

**Files:**
- Modify: `link/wbcdp.py`（`SELECTORS['sidebar_item']` 等真实值）、`tests/html/mock_chat.html`＋`tests/test_wbcdp.py`（侧栏行为同步）
- 交付检查：全库测试、spec §10 留给实现者清单逐项销账

**Interfaces:**
- Consumes: 真实 WorkBuddy 带 `--remote-debugging-port=9222` 运行（用户启动；勘察只读 `Runtime.evaluate`）。
- Produces: `SELECTORS['sidebar_item']`（＋勘察发现的配套键，如容器/激活态类名）真实值。

- [ ] **Step 1: 勘察**（我执行；WorkBuddy 需在跑）

只读 evaluate：找侧栏任务列表容器与条目的选择器、条目文本（标题）形态、当前激活条目的标识、新建话题后条目标题何时生成。产出回填 `SELECTORS`（`sidebar_item` 及配套键），`current_topic_title()` 与 `switch_topic()` 按真实 DOM 定稿。**找不到稳定选择器**＝可接受的产出：保持空串、回切永远 False、走降级（spec 的 W1' 兜底路线），记进验收记录。

- [ ] **Step 2: mock 与测试同步**（mock_chat.html 侧栏按真实结构仿真；test_wbcdp 回切用例按真实选择器钉）

- [ ] **Step 3: 全库全绿**

Run: `python -m unittest discover -s tests -q` → OK

- [ ] **Step 4: 收尾核对**

spec §10 逐项核对（侧栏选择器、ctx 策略、conv 状态、SSE 细节、摘回清单、文档同步——总设计文档不在仓库，模型面叙述以本 spec 为准，不另立）。真机验收 W2'–W6' 交回用户（spec §8 表）。

- [ ] **Step 5: Commit** `git commit -m "feat(wbcdp): W1' 侧栏选择器回填＋收尾销账"`

---

## 验收（真机，计划外、spec §8 的 W2'–W6'）

前置（操作者终端，一次）：WorkBuddy 带 9222 启动 → `link bridge on` → 重启 router（界面按钮）→ `link connect workbuddy-gw workbuddy` → `link bridge model` → ZCode 新建对话选 `workbuddy:chat`。
之后：W2' 首问 e2e（用户旁观）→ W3' 多轮续聊 → W4' 交错回切 → W5' 长流式 → W6' 日常数日。每步用数据为证（会话回读＋WorkBuddy 界面对照＋log/bridge.log）。
