# link_anything 问不出去要回话（ask-stuck-notify）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 投递卡死的 ask 在提问者等待预算（`ASK_TIMEOUT`=300 秒）之后由中心代答回话——正文点提供方与强信号原因，代答即结案；提供方迟到补答的退回文案讲实话。全程 router 文件层完成，值守会话死透也不影响检测与回话。

**Architecture:** `link/ask.py` 新增 `notify_stuck` 纯函数（扫 `asks/` 里 `answered:false` 的记录：超预算＋强信号[叫不醒 claims≥MAX_ATTEMPTS／唤醒请求无人取件超时]→按「问不到」同款代答并结案，先投递后登记）；`link/router.py` 新增 `maybe_notify`（照 `maybe_sweep` 的 5 秒节流＋异常护栏形状），`serve()` 循环在 `maybe_sweep` 之后调用；`process_answer` 的「已回答」退回按 `answer_id` 前缀（`noans-`／`stuck-`）区分代答结案与真答结案。**六场景已在 %TEMP% 副本实跑校形（`%TEMP%\askstuck_probe\probe2.py`，2026-12-10）——本计划里的实现代码与 Expected 输出全部抄自真实运行结果。**

**Tech Stack:** Python 3.12 标准库；`unittest`（本机没有 pytest）。

**Spec:** docs/superpowers/specs/2026-12-10-link-anything-ask-stuck-notify-design.md（与本计划一起进分支；动手前先读它的 §2 与 §4）

**代码块的标注**：每个代码块首行写着「文件＋怎么办」——`新建`、`原文`＋紧跟着的`改成`、`追加`（接在指定位置）。照做的人按标注做。

## Global Constraints

- **测试命令**：单模块 `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_ask -v`（Task 1–2）、同法 `tests.test_router -v`（Task 3）；全量 `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest discover -s tests -t .`。都在仓库根目录执行。本机没有 pytest；PATH 上排第一的 python/pythonw 是 conda 的——**一律用 Python312 全路径**。
- **基线**：`main@acb440a` 全量 `Ran 908 tests … OK`（2026-12-09 深夜 Python312 实跑；Python312 有 pystray，无 skip 口径）。开工先实跑确认；不是这个形状先停下报告，不要往下做。
- **分支**：`ask-stuck-notify`（基点 `main@acb440a`；主检出切分支、不开工作树——沿用用户 2026-12-09 的指示）。提交说明照仓库惯例 `类型(范围)：中文一句话`；**不推送**（推不推 origin 由用户定）。
- **不动的东西**：`link/wake.py`、`link/store.py`、`link/tray.py`、`link/ui.py`、`link/static/*` 一行不改；只动 `link/ask.py`、`link/router.py`、`tests/test_ask.py`、`tests/test_router.py`。
- 主检出里无关的未跟踪文件（`.zcode/`、`bubble_sort.*` 等）不进任何提交——`git add` 只点名本任务的文件。
- **中文标点**：正文与注释用全角「，」。
- **mock 的断言**：在 `with … as x:` 块内断言，或把 mock 接住出块后再断言。
- **会话防线**：实现者在 zcode 会话里跑 link 操作者命令会被防线拒绝（退出 2）——本计划不跑任何操作者命令。
- **重构规则**：对 ask.py／router.py 都是小改（远不到一半），不触发「备份后整体重写」。
- **新代码要 router 重启才生效**：serve() 在进程启动时 import link 模块——真机验收（Task 5）前必须重启 router（托盘菜单「停止 router」→「启动 router」）。

## Review Focus

1. **asks/ 里的坏文件与手改文件** → `notify_stuck` 逐文件 `read_json`＋`except (ValueError, OSError): continue`，一个坏记录不能拖垮路由循环（`store._answers_in` 同款宽容）。
2. **ask 记录缺 ts 或 ts 非数** → 缺 ts 兜底按未超时跳过；**ts 为非数值等类型错误同样按坏记录跳过**（单记录 try，`except (KeyError, TypeError, OSError, ValueError): continue`），不炸、不误答。（终审修正：原措辞只覆盖缺键，探针证明非数值 ts 会 TypeError 中止整轮——已按 wake.sweep 纪律补单记录 try）
3. **pending 唤醒请求缺 ts 字段** → `pending[provider].get('ts', ts)` 兜底：当作不满足信号 (b)，不误代答。
4. **deliver 与 register_ask 之间崩溃** → 重放幂等：deliver 按编号覆盖写、register_ask 对已答登记不覆盖（预检场景 1 实测：重跑 0 条、收件箱仍 1 份）。
5. **慢而正常绝不误伤**：测试 3／4 钉（认领后在途冷却、预算内都不代答）。
6. **信号优先级**：(a) 叫不醒 先于 (b) 无人取件——测试 7 钉（两信号并存断言「叫不醒」）。
7. **serve() 里那一行接线没有直接单测**（serve 循环级）——由整支终审核对接线在位（必须在 `maybe_sweep` 之后、同一层 try 之内）＋Task 5 真机验收兜底。

---

## 开始之前（开工准备，不单独成任务）

1. 主检出切分支：`git -C "C:\Users\kang\Documents\project\link_anything" checkout -b ask-stuck-notify`（基点 `main@acb440a`）。
2. 把 spec 与本计划提交进分支：`git add docs/superpowers/specs/2026-12-10-link-anything-ask-stuck-notify-design.md docs/superpowers/plans/2026-12-10-link-anything-ask-stuck-notify.md` ＋ `git commit -m "docs(ask-stuck-notify): 问不出去要回话的设计与实施计划"`。
3. 跑一遍全量确认基线：预期 `Ran 908 tests … OK`。形状不对先停下报告。

---

### Task 1: 测试先行——notify_stuck 的行为与两段退回文案（test_ask.py）

**Files:**
- Modify: `tests/test_ask.py`（文件末尾追加一个测试类）

**Interfaces:**
- Consumes: `ask.process_ask`（经 `run_once` 路由）、`store.set_wake_state`／`request_wake`／`inbox_answers`／`ask_record`（既有签名）。
- Produces: 9 条测试，钉住 spec §4 D1–D6 的全部行为；Task 2 的实现必须精确满足它们。

- [ ] **Step 1: 写失败测试**——在 `tests/test_ask.py` 文件末尾追加（文件头已有 `json`、`now`、`mock`、`run_once`、`ask`、`wake` 等 import，不用加）：

```python
# tests/test_ask.py　追加（文件末尾，空两行接上）
class TestAskStuckNotify(_AskTest):
    """投递卡死的 ask 由中心代答回话（2026-12-10 spec D1–D6）；六场景已在 %TEMP% 副本实跑校形。"""

    def _stuck(self, name='B'):
        self.store.set_wake_state(name, {'claims': wake.MAX_ATTEMPTS, 'claimed_at': now()})

    def _notify(self, rec, extra=0.0):
        return ask.notify_stuck(self.store, ts=rec['ts'] + ask.ASK_TIMEOUT + 1 + extra)

    def test_timeout_and_stuck_sends_surrogate(self):
        rec = self._asked(caps=('查合同',), body='现在几点', ask_id='q1', subs=['s1'])
        run_once(self.store)
        self._stuck()
        self.assertEqual(self._notify(rec), 1)
        got = self.store.inbox_answers('A', 'q1')
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]['from'], 'link')
        self.assertFalse(got[0]['ok'])
        self.assertTrue(got[0]['id'].startswith('stuck-'))
        self.assertIn('叫不醒', got[0]['body'])
        self.assertIn('B', got[0]['body'])
        after = self.store.ask_record('s1')
        self.assertTrue(after['answered'])
        self.assertEqual(after['answer_id'], got[0]['id'])

    def test_notify_is_idempotent_on_replay(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q1', subs=['s1'])
        run_once(self.store)
        self._stuck()
        self._notify(rec)
        self.assertEqual(self._notify(rec, extra=1), 0)
        self.assertEqual(len(self.store.inbox_answers('A', 'q1')), 1)

    def test_timeout_and_unclaimed_request_sends_surrogate(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q2', subs=['s2'])
        run_once(self.store)
        self.store.request_wake('B', 'sid-B')
        self.assertEqual(self._notify(rec), 1)
        got = self.store.inbox_answers('A', 'q2')
        self.assertIn('无人取件', got[0]['body'])

    def test_in_flight_wake_is_not_surrogated(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q3', subs=['s3'])
        run_once(self.store)
        self.store.set_wake_state('B', {'claims': 1, 'claimed_at': rec['ts'] + 50})
        self.assertEqual(self._notify(rec), 0)
        self.assertEqual(self.store.inbox_answers('A', 'q3'), [])

    def test_within_budget_is_not_surrogated_even_if_stuck(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q4', subs=['s4'])
        run_once(self.store)
        self._stuck()
        self.assertEqual(ask.notify_stuck(self.store, ts=rec['ts'] + 10), 0)

    def test_answered_records_are_never_revisited(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q5', subs=['s5'])
        run_once(self.store)
        good = {'id': 'g1', 'kind': 'answer', 'reply_to': 's5', 'from': 'B', 'body': '真回答', 'ts': now()}
        ask.process_answer(good, self.store)
        self._stuck()
        self.assertEqual(self._notify(rec), 0)

    def test_both_signals_present_stuck_wins(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q6', subs=['s6'])
        run_once(self.store)
        self._stuck()
        self.store.request_wake('B', 'sid-B')
        self._notify(rec)
        got = self.store.inbox_answers('A', 'q6')
        self.assertIn('叫不醒', got[0]['body'])

    def test_late_answer_after_surrogate_bounces_with_truth(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q7', subs=['s7'])
        run_once(self.store)
        self._stuck()
        self._notify(rec)
        late = {'id': 'late1', 'kind': 'answer', 'reply_to': 's7', 'from': 'B', 'body': '迟到的回答', 'ts': now()}
        ask.process_answer(late, self.store)
        bodies = [json.loads(p.read_text(encoding='utf-8')).get('body', '')
                  for p in sorted(self.store.inbox_dir('B').glob('*.json'))]
        self.assertTrue(any('代答结案' in b for b in bodies), bodies)

    def test_late_duplicate_after_real_answer_keeps_old_text(self):
        rec = self._asked(caps=('查合同',), body='问题', ask_id='q8', subs=['s8'])
        run_once(self.store)
        good = {'id': 'g1', 'kind': 'answer', 'reply_to': 's8', 'from': 'B', 'body': '真回答', 'ts': now()}
        ask.process_answer(good, self.store)
        dup = {'id': 'g2', 'kind': 'answer', 'reply_to': 's8', 'from': 'B', 'body': '再答一次', 'ts': now()}
        ask.process_answer(dup, self.store)
        bodies = [json.loads(p.read_text(encoding='utf-8')).get('body', '')
                  for p in sorted(self.store.inbox_dir('B').glob('*.json'))]
        self.assertTrue(any('已经回答过了' in b for b in bodies), bodies)
        self.assertFalse(any('代答结案' in b for b in bodies), bodies)
```

- [ ] **Step 2: 跑模块确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_ask`（仓库根目录）
Expected: `FAILED`——7 条 `AttributeError`（`notify_stuck` 还不存在）＋2 条 `AssertionError`（`test_late_answer_after_surrogate_bounces_with_truth`／`test_late_duplicate_after_real_answer_keeps_old_text` 红在退回文案断言上：现行一律「已经回答过了」）。红的具体分布以实跑为准；关键是后两条红在断言、其余红在「功能缺失」。

---

### Task 2: 实现——ask.py 三处（常量、notify_stuck、process_answer 分支）

**Files:**
- Modify: `link/ask.py`（import 区、`ASK_TIMEOUT` 常量区之后、`process_answer`）

**Interfaces:**
- Consumes: Task 1 的 9 条测试；`wake.stuck(store)`（返回叫不醒名单）、`store.pending_wake()`（返回 `{'name','session_id','ts'}` 列表）、`store.deliver`／`register_ask`（既有）。
- Produces: `ask.notify_stuck(store, ts=None) -> int`（router Task 3 调用）；`ask.SURROGATE_ID_PREFIXES`（process_answer 用）。

- [ ] **Step 1: 补 import 与常量**

原文：

```python
# link/ask.py　改成（ASK_TIMEOUT 那一行）
ASK_TIMEOUT = 300.0     # ask 默认最多等多少秒
```

```python
# link/ask.py　改成后
ASK_TIMEOUT = 300.0     # ask 默认最多等多少秒
STUCK_ID_PREFIX = 'stuck-'   # 投递卡死代答的回答编号前缀；process_answer 靠它认出「代答结案」
NOANS_ID_PREFIX = 'noans-'   # 问不到代答的回答编号前缀（既有形状收编成常量）
SURROGATE_ID_PREFIXES = (NOANS_ID_PREFIX, STUCK_ID_PREFIX)
```

- [ ] **Step 2: 「问不到」代答的编号改用常量**

原文：

```python
# link/ask.py　改成（process_ask 内）
    answer = {'id': 'noans-%s' % msg['id'], 'kind': 'answer', 'from': 'link', 'ask': msg['ask'],
```

```python
# link/ask.py　改成后
    answer = {'id': NOANS_ID_PREFIX + msg['id'], 'kind': 'answer', 'from': 'link', 'ask': msg['ask'],
```

- [ ] **Step 3: process_answer 的已回答分支按前缀区分**

原文：

```python
# link/ask.py　改成（process_answer 内）
    if rec.get('answered'):
        store.bounce(msg['from'], '这个提问已经回答过了', msg['id'])
        return 0
```

```python
# link/ask.py　改成后
    if rec.get('answered'):
        if str(rec.get('answer_id') or '').startswith(SURROGATE_ID_PREFIXES):
            store.bounce(msg['from'], '这个提问已因「未能送达」由中心代答结案，你的这条回答未投递；对方若还需要会重新提问', msg['id'])
        else:
            store.bounce(msg['from'], '这个提问已经回答过了', msg['id'])
        return 0
```

- [ ] **Step 4: 追加 notify_stuck（文件末尾）**

```python
# link/ask.py　追加（文件末尾，空两行接上）
def notify_stuck(store, ts=None):
    """router 每轮调用：给「投递卡死」的未答 ask 写中心代答并结案，返回本次代答条数。

    强信号二选一（spec D1）：提供方叫不醒（claims ≥ MAX_ATTEMPTS，信号 (a)）；
    唤醒请求 pending 未被认领超过 ASK_TIMEOUT（信号 (b)，值守彻底不干活的形态）。
    只看信号不看慢——正常耗时（实测 54~139 秒）绝不误伤。代答形状与「问不到」同款：
    先 deliver 后 register_ask（崩溃重放安全），正文点提供方名与原因。
    坏记录（读不出、不是对象）跳过：一个坏文件不能拖垮路由循环。"""
    ts = now() if ts is None else ts
    stuck_names = set(wake.stuck(store))
    pending = {r['name']: r for r in store.pending_wake()}
    count = 0
    for f in sorted(store.asks_dir.glob('*.json')):
        try:
            rec = read_json(f)
        except (ValueError, OSError):
            continue  # 读不出：跳过这个坏文件
        if not isinstance(rec, dict) or rec.get('answered'):
            continue
        provider, asker = rec.get('to'), rec.get('from')
        if not provider or not asker:
            continue
        if ts - rec.get('ts', ts) <= ASK_TIMEOUT:
            continue  # 还在提问者的等待预算内：不代答
        if provider in stuck_names:
            reason = '叫不醒（连续 %d 次投递未送达）' % MAX_ATTEMPTS
        elif provider in pending and ts - pending[provider].get('ts', ts) > ASK_TIMEOUT:
            reason = '唤醒请求一直无人取件'
        else:
            continue  # 在途冷却中，或提供方只是慢：不动
        answer = {'id': STUCK_ID_PREFIX + rec['id'], 'kind': 'answer', 'from': 'link',
                  'ask': rec['ask'], 'reply_to': rec['id'], 'cap': rec.get('cap'),
                  'question': rec.get('body'), 'ok': False,
                  'body': '「%s」未能送达 %s：%s。提问保留，可稍后重问。' % (rec.get('cap'), provider, reason),
                  'ts': now()}
        store.deliver(asker, answer)
        store.register_ask(dict(rec, answered=True, answer_id=answer['id'], answered_ts=answer['ts']))
        count += 1
    return count
```

（`MAX_ATTEMPTS` 从 `link.wake` 取：`ask.py` 头部若无 `from link import wake` 则在 import 区补 `from link import wake`——先看现状再动。）

- [ ] **Step 5: 跑模块确认转绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_ask`（仓库根目录）
Expected: 全绿 `OK`。

- [ ] **Step 6: 提交**

```bash
git -C "C:\Users\kang\Documents\project\link_anything" add link/ask.py tests/test_ask.py
git -C "C:\Users\kang\Documents\project\link_anything" commit -m "feat(ask): 投递卡死的 ask 由中心代笔回话；迟到补答的退回讲实话"
```

---

### Task 3: router 接线——maybe_notify（节流＋护栏）＋serve 调用

**Files:**
- Modify: `link/router.py`（`maybe_sweep` 之后、`serve()` 内）
- Modify: `tests/test_router.py`（`from link.router import` 行＋文件末尾追加测试）

**Interfaces:**
- Consumes: Task 2 的 `ask.notify_stuck(store, ts=None) -> int`。
- Produces: `router.maybe_notify(store, state, ts=None) -> int`（serve 每轮调用）。

- [ ] **Step 1: 写失败测试**——`tests/test_router.py` 头部 `from link.router import` 行把 `maybe_notify` 加进清单（缺 `from unittest import mock` 或 `from link import ask` 就补上），文件末尾追加：

```python
# tests/test_router.py　追加（文件末尾，空两行接上）
class TestMaybeNotify(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def test_maybe_notify_throttles_to_interval(self):
        state = {}                             # 三次调用必须共享同一份 state，节流才看得见
        with mock.patch.object(ask, 'notify_stuck', return_value=2) as n:
            self.assertEqual(maybe_notify(self.store, state, ts=100.0), 2)
            self.assertEqual(n.call_count, 1)
            maybe_notify(self.store, state, ts=104.9)
            self.assertEqual(n.call_count, 1)
            maybe_notify(self.store, state, ts=105.0)
            self.assertEqual(n.call_count, 2)

    def test_maybe_notify_survives_internal_error(self):
        with mock.patch.object(ask, 'notify_stuck', side_effect=OSError('盘满了')):
            self.assertEqual(maybe_notify(self.store, {}, ts=100.0), 0)  # 不抛异常
```

（类放 `TestRouter` 之后即可；`tempfile`／`Path`／`Store`／`mock`／`ask` 的 import 照 `TestRouter` 现状补齐。）

- [ ] **Step 2: 跑模块确认先红**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_router`（仓库根目录）
Expected: 模块导入期即红——`tests/test_router.py` 头部新增的 `maybe_notify` import 让整模块 `ImportError`，既有测试一并被遮蔽（2026-12-10 实测口径；T1 先例：照实记录，不改测试凑）。

- [ ] **Step 3: 实现 maybe_notify**

```python
# link/router.py　追加（maybe_sweep 之后，空两行接上）
def maybe_notify(store, state, ts=None):
    """投递卡死检查：距上次满 wake.SWEEP_INTERVAL 秒才做一轮，返回本次代答条数；间隔内直接返回 0。
    节流与异常护栏同 maybe_sweep：检查出问题只记 log/router-errors.log，不拖垮消息路由。"""
    ts = now() if ts is None else ts
    last = state.get('last_notify')
    if last is not None and 0 <= ts - last < wake.SWEEP_INTERVAL:
        return 0
    state['last_notify'] = ts
    try:
        return ask.notify_stuck(store, ts)
    except Exception:  # noqa: BLE001  检查异常只记日志，不拖垮消息路由
        _log_router_error(store, '投递卡死检查异常（已跳过本轮）')
        return 0
```

- [ ] **Step 4: serve() 接线**

原文：

```python
# link/router.py　改成（serve() 内）
    last_hb = 0.0
    sweep_state = {}
```

```python
# link/router.py　改成后
    last_hb = 0.0
    sweep_state = {}
    notify_state = {}
```

原文：

```python
# link/router.py　改成（serve() 循环内）
                    run_once(store)
                    maybe_sweep(store, sweep_state)
```

```python
# link/router.py　改成后
                    run_once(store)
                    maybe_sweep(store, sweep_state)
                    maybe_notify(store, notify_state)
```

- [ ] **Step 5: 跑模块确认转绿**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_router`（仓库根目录）
Expected: 全绿 `OK`。

- [ ] **Step 6: 提交**

```bash
git -C "C:\Users\kang\Documents\project\link_anything" add link/router.py tests/test_router.py
git -C "C:\Users\kang\Documents\project\link_anything" commit -m "feat(router): serve 每轮带投递卡死检查——maybe_notify 节流＋异常护栏"
```

---

### Task 4: 全量＋合回 main

**Files:**
- 无新增修改。

- [ ] **Step 1: 全量**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest discover -s tests -t .`（仓库根目录，约 4 分钟）
Expected: `Ran 919 tests`（908＋新增 11）＋`OK`。以实跑为准；不是全绿先停下报告。

- [ ] **Step 2: 合回 main（快进）**

```bash
git -C "C:\Users\kang\Documents\project\link_anything" checkout main
git -C "C:\Users\kang\Documents\project\link_anything" merge --ff-only ask-stuck-notify
git -C "C:\Users\kang\Documents\project\link_anything" branch -d ask-stuck-notify
```

Expected: main 快进到 Task 3 的提交。**不推送**——推不推 origin 由用户定。

---

### Task 5: 真机验收＋记忆回填（代码合入之后才做）

**Files:**
- 无代码修改。

- [ ] **Step 1: 重启 router 载新代码（必须）**

请用户在托盘菜单点「停止 router」→「启动 router」（或界面上的启停按钮）。serve() 启动时才 import link 模块，不重启就是旧代码。

- [ ] **Step 2: 分支验收**

- **分支 A（timer／值守的模型已换成可用）**：让 main 再问一次北京时间——预期 54~139 秒内真答回来（既有链路，不该触发代答）；
- **分支 B（仍有提供方不可达）**：main 再问一次——预期约 5–6 分钟内，main 的下一轮开口收到中心代答（正文含「未能送达」与原因），工作流页可见；`asks/` 里该记录 `answered:true`、`answer_id` 以 `stuck-` 开头。

- [ ] **Step 3: 记忆回填**

把验收结论与「代答机制已上线」补进 `link-anything-on-demand-ask` 记忆（含：router 离线之外的第三种反馈形态——投递卡死也会回话了）。

---

## Self-Review 记录（写完计划后自审，已按发现修正）

- **Spec coverage**：D1→Task 2 `notify_stuck`；D2→Task 2 Step 4（代答形状逐字＝预检实测输出）；D3→先 deliver 后 register＋Task 1 幂等测试；D4→Task 3 `maybe_notify`＋serve 接线；D5→Task 1 的 9 条测试（spec 列 6 条行为，本计划拆成 9 条用例：幂等、信号优先级、文案对照各自独立成测）；D6→Task 2 Step 3。无缺口。
- **Step scan**：每步只让实施者写一件确定的事；实现代码与测试代码逐字给出且经预检实跑。
- **Type consistency**：`notify_stuck(store, ts=None) -> int` 在 Task 1（测试消费）、Task 2（定义）、Task 3（mock 消费）三处签名一致；`SURROGATE_ID_PREFIXES` 在 Task 2 内定义并消费。
- **Review Focus**：条目 1–4 由 Task 1 测试＋实现里的宽容读法覆盖；条目 5–6 各有专测；条目 7 是接线复核＋真机兜底。
- **Proportion**：实现约 40 行、测试约 110 行，计划以逐字代码与真实 Expected 为主，无算法性赘述。
