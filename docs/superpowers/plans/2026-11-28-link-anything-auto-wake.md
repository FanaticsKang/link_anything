# link_anything 自动唤醒（门卫巡检）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让空闲的 agent 收到消息后自动被唤醒处理：router 巡检写唤醒请求，值守会话的 hook 做闸门，值守会话用 `SendToSession` 叫醒目标，目标自己的 hook 把消息注入——满足《2026-11-28-link-anything-auto-wake-design.md》第 9 节验收 1–13。

**Architecture:** 新增 `link/wake.py` 承载唤醒域的全部纯逻辑（巡检、认领、挂等、闸门、值守文案），文件 IO 全部经 `store`。`store.py` 增加唤醒请求队列、每个 agent 的冷却与重试状态、值守登记（含挂等预算与巡检时间）。`router.py` 的 serve 循环每 5 秒巡检一次。`cli.py` 在既有 `UserPromptSubmit` hook 里加闸门，并新增 `whoami` / `wake-wait` / `doorkeeper` 命令与 `status` 增项。hooks 配置不变。

**Tech Stack:** Python 3.12.9 纯标准库（unittest）。无第三方依赖。

**Spec:** `C:\Users\kang\Documents\project\link_anything\docs\superpowers\specs\2026-11-28-link-anything-auto-wake-design.md`（已批准；第 8 节是实测事实；第 12 节是评审后的修订，本计划已按修订后的 spec 写）。背景约束见 `docs/superpowers/specs/2026-11-28-link-anything-design.md` 第 3、6、7 节。执行者必须同时读 spec 与本计划。

**项目根：** `C:\Users\kang\Documents\project\link_anything`（下文相对路径都基于它）。
**分支：** 执行开始时从 `main` 建 `auto-wake` 分支（用 superpowers:using-git-worktrees）。

## Global Constraints

- 纯 Python 标准库；解释器绝对路径 `C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe`（下文写作 `<PY>`）。
- 所有状态落文件，不引入数据库。Windows 文件语义：收取持目录锁、先读内容再改名认领、对 `PermissionError` 重试、轮询不进紧循环。
- 唤醒请求只含 agent 名、会话 ID、时间，**不含任何消息内容**；值守会话不得读到消息内容。
- 巡检间隔 `5s`；空闲阈值 `60s`；冷却 `90s`；连续认领 `3` 次后降为每 `1800s` 重试一次；每轮挂等预算与单次上限都是 `540s`、轮询间隔 `0.3s`；失联阈值 `600s`。
- 闸门只认**以巡检标记开头**的 prompt。退出码 2 的情况：登记的值守会话没有请求；巡检落在未登记的会话；目标收到触发语而收件箱为空；闸门自身出错时的巡检提示（终审后追加）。只有登记的值守会话会被注入名单。
- 操作者命令（含新增的 `doorkeeper`）检测到环境变量 `ZCODE_SESSION_ID` 即拒绝退出。`whoami` 任何会话可用；`wake-wait` 只对登记的值守会话开放。
- hook 永远放行：任何异常吞掉、写 `log/hook-errors.log`、退出码 0——只有闸门的拦截才退出 2。四类：登记的值守会话没有请求；巡检落在未登记的会话；目标收到触发语而收件箱为空；闸门自身出错时的巡检提示（终审后追加，原为出错即放行）。
- 除 router 外任何代码不写 `inbox/`；不改 hooks 配置结构。
- 中文与 UTF-8 全链路不得乱码。
- 测试框架用 unittest，不用 pytest。全量回归：`<PY> -m unittest discover -s tests`（执行前 61 个全绿）。

## Review Focus

1. **agent 用畸形会话 ID 注册**（含换行、空格）——会话 ID 会被注入值守会话的上下文，等于让 agent 向"操作者的手"注入指令 → Task 1 `test_register_rejects_invalid_session_id`。
2. **开场白引用了巡检文本**（spike 实测踩过）——不得被闸门拦掉 → Task 3 `test_opening_prompt_is_not_a_patrol`、`test_non_patrol_prompts_untouched`。
3. **巡检遇到损坏的 agent 文件或 IO 错误**——不得拖垮 router 的消息路由 → Task 5 `test_maybe_sweep_survives_corrupt_agent_file`。
4. **hook 与 wake-wait 同时认领、或新旧两个值守会话并存**——同一请求不得被认领两次 → Task 1 `test_claim_wake_concurrent_no_double_claim`。
5. **`--timeout` 传负数、超过 540、非数字**——不得挂死或越过 Bash 前台上限 → Task 2 `test_wait_clamps_timeout`、Task 4 `test_wake_wait_bad_timeout`。
6. **值守会话没登记或登记丢失**——巡检会变成每分钟一个模型轮次且无人叫醒 → Task 3 `test_unregistered_session_patrol_is_blocked`。
7. **目标在忙碌时被叫醒，轮到它时空收件箱已空**——不让目标空跑一轮 → Task 3 `test_trigger_with_empty_inbox_is_blocked`。

---

### Task 1: store 层——唤醒请求、重试状态、值守登记

**Files:**
- Modify: `link/store.py:33-50`（`__init__`）、`link/store.py:54-68`（`register`）、`link/store.py` 末尾追加一节
- Test: `tests/test_store.py`

**Interfaces:**
- Produces（后续所有任务依赖）：
  - `Store.wake_dir: Path`（`<root>/queue/wake/`）、`Store.wake_state_dir: Path`（`<root>/wakestate/`），构造时创建
  - `Store.request_wake(name: str, session_id: str) -> None`——写 `queue/wake/<name>.json`，内容 `{'name', 'session_id', 'ts'}`，同名覆盖
  - `Store.pending_wake() -> list[dict]`——按文件名排序；读不出的文件跳过
  - `Store.claim_wake() -> list[dict]`——持目录锁读走全部请求（改名进 `archive/wake/`）
  - `Store.wake_state(name: str) -> dict`（无记录返回 `{}`）、`Store.set_wake_state(name: str, state: dict) -> None`、`Store.clear_wake_state(name: str) -> None`（无文件时静默）
  - `Store.doorkeeper() -> dict | None`——`{'session_id', 'ts', 'wait_started', 'last_patrol'}`；`Store.set_doorkeeper(session_id: str) -> None`（新建记录，两个时间字段为 `None`）；`Store.update_doorkeeper(**fields) -> None`（持 `wake_state_dir` 的目录锁读改写，只改给定字段；没有记录时静默）
  - `register` 对 `session_id` 增加 `valid_key` 校验，不合法抛 `ValueError`

- [ ] **Step 1: 提交 spec 与本计划**

```bash
git add docs/superpowers/specs/2026-11-28-link-anything-auto-wake-design.md docs/superpowers/plans/2026-11-28-link-anything-auto-wake.md
git commit -m "docs: 自动唤醒设计与实施计划入库"
```

不要 `git add -A`：`.zcode/` 是客户端生成的，不入库。

- [ ] **Step 2: 写失败测试（追加到 `tests/test_store.py` 的 `TestStore`）**

```python
def test_register_rejects_invalid_session_id(self):
    # 会话 ID 会被注入值守会话的上下文：只允许 [A-Za-z0-9_-]，连尾随换行也拒
    for bad in ('sid A', 'sid\nX', 'sid\n', '', 'x' * 81):
        with self.assertRaises(ValueError, msg=repr(bad)):
            self.store.register('A', bad, 'local', '')
    self.assertEqual(self.store.list_agents(), [])

def test_wake_request_roundtrip(self):
    self.store.request_wake('A', 'sid-A')
    self.store.request_wake('A', 'sid-A')          # 同名覆盖：一个 agent 同时只有一条
    reqs = self.store.pending_wake()
    self.assertEqual([(r['name'], r['session_id']) for r in reqs], [('A', 'sid-A')])
    self.assertEqual(sorted(reqs[0]), ['name', 'session_id', 'ts'])    # 不含消息内容
    self.assertEqual(len(list(self.store.wake_dir.glob('*.json'))), 1)
    self.assertEqual(self.store.claim_wake(), reqs)
    self.assertEqual(self.store.pending_wake(), [])
    self.assertEqual(self.store.claim_wake(), [])
    self.assertEqual(len(list((self.store.archive_root / 'wake').glob('*.json'))), 1)

def test_claim_wake_concurrent_no_double_claim(self):
    for n in 'ABCD':
        self.store.request_wake(n, 'sid-' + n)
    results = []

    def worker():
        results.extend(self.store.claim_wake())

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    self.assertEqual(sorted(r['name'] for r in results), ['A', 'B', 'C', 'D'])

def test_wake_state_roundtrip(self):
    self.assertEqual(self.store.wake_state('A'), {})
    self.store.set_wake_state('A', {'claims': 2, 'claimed_at': 5.0})
    self.assertEqual(self.store.wake_state('A'), {'claims': 2, 'claimed_at': 5.0})
    self.store.clear_wake_state('A')
    self.assertEqual(self.store.wake_state('A'), {})
    self.store.clear_wake_state('A')               # 无文件时静默

def test_doorkeeper_registration(self):
    self.assertIsNone(self.store.doorkeeper())
    self.store.update_doorkeeper(last_patrol=5.0)  # 没有记录时静默
    self.store.set_doorkeeper('sess_dk1')
    rec = self.store.doorkeeper()
    self.assertEqual((rec['session_id'], rec['wait_started'], rec['last_patrol']),
                     ('sess_dk1', None, None))
    self.store.update_doorkeeper(wait_started=7.0, last_patrol=8.0)
    rec = self.store.doorkeeper()
    self.assertEqual((rec['session_id'], rec['wait_started'], rec['last_patrol']),
                     ('sess_dk1', 7.0, 8.0))        # 只改给定字段
    self.store.set_doorkeeper('sess_dk2')          # 重建值守会话：后来者替换
    self.assertEqual(self.store.doorkeeper()['session_id'], 'sess_dk2')
```

- [ ] **Step 3: 跑测试确认失败**

Run: `cd C:/Users/kang/Documents/project/link_anything && <PY> -m unittest tests.test_store -v`
Expected: 新增 5 个 FAIL（`AttributeError: 'Store' object has no attribute 'request_wake'`；会话 ID 用例 `ValueError not raised`）

- [ ] **Step 4: 实现**

`store.py`：
- `__init__`：加 `self.wake_dir = self.root / 'queue' / 'wake'`、`self.wake_state_dir = self.root / 'wakestate'`，两个目录加进 `mkdir` 列表。
- `register`：名字校验之后加 `if not valid_key(session_id): raise ValueError('invalid session id: %r' % (session_id,))`。
- 末尾加一节"唤醒"：

```python
def request_wake(self, name, session_id):
    write_json(self.wake_dir / (name + '.json'),
               {'name': name, 'session_id': session_id, 'ts': now()})

def claim_wake(self):
    return self._drain(self.wake_dir, self.archive_root / 'wake')

def set_doorkeeper(self, session_id):
    with locked(self.wake_state_dir):    # 与 update_doorkeeper 同锁：重新登记不得被旧记录的读改写覆盖
        write_json(self.root / 'doorkeeper.json',
                   {'session_id': session_id, 'ts': now(), 'wait_started': None, 'last_patrol': None})

def update_doorkeeper(self, **fields):
    with locked(self.wake_state_dir):
        rec = self.doorkeeper()
        if rec is None:
            return
        rec.update(fields)
        write_json(self.root / 'doorkeeper.json', rec)
```

其余五个按 Interfaces 写：`pending_wake` 对每个文件 `read_json`，捕 `ValueError` 跳过；`wake_state` 用 `read_json(path, default={}) or {}`；`set_wake_state` 直接 `write_json`；`clear_wake_state` `unlink`，捕 `FileNotFoundError` 与 `PermissionError`（后者留着文件不动，下一轮巡检自然重试）；`doorkeeper` 用 `read_json`。模块 docstring 的"三路队列"后补一句唤醒请求队列。

- [ ] **Step 5: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_store -v` → PASS（24 个）；再 `<PY> -m unittest discover -s tests` → 全绿（既有用例的会话 ID 都合法）。

**执行中追加（评审后，已落地）：**
- 回归用例 `test_set_doorkeeper_mutual_exclusion`：`set_doorkeeper` 与 `update_doorkeeper` 同锁互斥，重新登记不得被旧记录的读改写覆盖。
- `valid_key` 的正则改用 `\A…\Z` 并加非字符串守卫：原来的 `$` 也匹配尾随换行之前，`'sid\n'` 曾能通过校验；`tests/test_ported.py` 的 `test_valid_key` 相应补了断言。
- `clear_wake_state` 也容忍 `PermissionError`（留着文件，下一轮巡检重试）；新增用例 `test_pending_wake_sorted_and_skips_unreadable`。

- [ ] **Step 6: Commit**

```bash
git add link/store.py tests/test_store.py
git commit -m "feat(store): 唤醒请求队列、重试状态、值守登记；注册校验会话 ID"
```

---

### Task 2: wake.py——巡检、认领、挂等

**Files:**
- Create: `link/wake.py`、`tests/test_wake.py`

**Interfaces:**
- Consumes: Task 1 的全部 store 方法。
- Produces（Task 3–6 依赖）：
  - 常量：`SWEEP_INTERVAL = 5.0`、`IDLE_SECONDS = 60.0`、`COOLDOWN_SECONDS = 90.0`、`MAX_ATTEMPTS = 3`、`STUCK_RETRY_SECONDS = 1800.0`、`WAIT_MAX = 540.0`、`WAIT_POLL = 0.3`
  - `sweep(store, ts: float | None = None) -> int`——返回新写的请求数
  - `claim(store, ts: float | None = None) -> list[dict]`——`[{'name': str, 'session_id': str}]`，按名字排序
  - `wait(store, timeout: float = WAIT_MAX, sleep=time.sleep, clock=now) -> list[dict]`——超时或预算用完返回 `[]`
  - `stuck(store) -> list[str]`——"叫不醒"的 agent 名，按名字排序
  - `last_claim(store) -> float | None`——全部 agent 中最近的认领时间

**规则（实现只此一种）：**
- `sweep` 对每个 agent 依次判断：
  1. 不空闲（`ts - last_seen <= IDLE_SECONDS`）→ `clear_wake_state`，跳过——这就是"一有新的活动就重新计数"；
  2. 已有未认领的请求，或 `inbox/<name>/` 里没有 `*.json` → 跳过；
  3. 冷却中 → 跳过。冷却长度：`claims >= MAX_ATTEMPTS` 时是 `STUCK_RETRY_SECONDS`（降频重试），否则是 `COOLDOWN_SECONDS`；判据 `ts - claimed_at < 冷却长度`；
  4. 否则 `request_wake(name, session_id)`，计数加一。
- `claim`：`store.claim_wake()` 的每条请求 → `state['claims'] = state.get('claims', 0) + 1`、`state['claimed_at'] = ts` → `set_wake_state`；返回名单（只留 `name`、`session_id`）。
- `wait`：
  1. 先 `update_doorkeeper(last_patrol=clock())`（值守还活着；未登记时是空操作）；
  2. `effective = min(max(float(timeout), 0.0), WAIT_MAX)`；登记记录里有 `wait_started` 时再 `effective = min(effective, WAIT_MAX - (clock() - wait_started))`（本轮预算）；
  3. `effective <= 0` → 返回 `[]`；
  4. 循环：队列有请求 → 认领、再记一次 `last_patrol`、返回名单；`clock() >= 起点 + effective` → 记 `last_patrol`、返回 `[]`；否则 `sleep(WAIT_POLL)`。

- [ ] **Step 1: 写失败测试 `tests/test_wake.py`**

```python
"""wake.py 测试：巡检三个条件、去重、冷却、重试上限与降频、认领、挂等与每轮预算。"""
import tempfile
import unittest
from pathlib import Path

from link import wake
from link.ported import write_json
from link.store import Store


def make_idle(store, name, ts):
    """把 agent 的 last_seen 拨到 ts 之前 61 秒，模拟空闲。"""
    rec = store.agent(name)
    rec['last_seen'] = ts - wake.IDLE_SECONDS - 1
    write_json(store.agents_dir / (name + '.json'), rec)


def mail(store, name, body='秘密内容'):
    store.deliver(name, {'id': 'm-%s-%s' % (name, body), 'from': 'X', 'body': body, 'ts': 1})


class _WakeTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')


class TestSweep(_WakeTest):

    def test_mail_and_idle_writes_request(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)        # B 刚注册，是活跃的
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 1)
        self.assertEqual([(r['name'], r['session_id']) for r in self.store.pending_wake()],
                         [('A', 'sid-A')])

    def test_no_mail_or_active_writes_nothing(self):
        make_idle(self.store, 'A', 1000.0)        # 空闲但没信
        mail(self.store, 'B')                     # 有信但活跃
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 0)
        self.assertEqual(self.store.pending_wake(), [])

    def test_pending_request_not_duplicated(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 1)
        self.assertEqual(wake.sweep(self.store, ts=1006.0), 0)
        self.assertEqual(len(self.store.pending_wake()), 1)

    def test_cooldown_then_retry(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 1)
        self.assertEqual(wake.claim(self.store, ts=1001.0),
                         [{'name': 'A', 'session_id': 'sid-A'}])
        self.assertEqual(wake.sweep(self.store, ts=1001.0 + wake.COOLDOWN_SECONDS - 1), 0)
        self.assertEqual(wake.sweep(self.store, ts=1001.0 + wake.COOLDOWN_SECONDS + 1), 1)

    def test_retry_cap_slows_retries_and_activity_resets(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)
        ts = 1000.0
        for _ in range(wake.MAX_ATTEMPTS):
            self.assertEqual(wake.sweep(self.store, ts=ts), 1)
            last_claim_ts = ts + 1
            wake.claim(self.store, ts=last_claim_ts)
            ts += wake.COOLDOWN_SECONDS + 2
        self.assertEqual(wake.sweep(self.store, ts=ts), 0)        # 满 3 次：不再每 90 秒叫
        self.assertEqual(wake.stuck(self.store), ['A'])
        self.assertEqual(wake.last_claim(self.store), last_claim_ts)
        self.assertEqual(wake.sweep(self.store, ts=last_claim_ts + wake.STUCK_RETRY_SECONDS - 1), 0)
        self.assertEqual(wake.sweep(self.store, ts=last_claim_ts + wake.STUCK_RETRY_SECONDS + 1), 1)
        wake.claim(self.store)                       # 取走这次降频重试的请求
        rec = self.store.agent('A')                              # 它有了新的活动
        rec['last_seen'] = 5000.0
        write_json(self.store.agents_dir / 'A.json', rec)
        self.assertEqual(wake.sweep(self.store, ts=5000.0), 0)
        self.assertEqual(wake.stuck(self.store), [])
        make_idle(self.store, 'A', 6000.0)
        self.assertEqual(wake.sweep(self.store, ts=6000.0), 1)   # 重新计数

    def test_claim_counts_and_drains(self):
        for n in ('B', 'A'):
            self.store.request_wake(n, 'sid-' + n)
        self.assertEqual(wake.claim(self.store, ts=1000.0),
                         [{'name': 'A', 'session_id': 'sid-A'},
                          {'name': 'B', 'session_id': 'sid-B'}])
        self.assertEqual(self.store.wake_state('A'), {'claims': 1, 'claimed_at': 1000.0})
        self.assertEqual(wake.claim(self.store, ts=1000.0), [])


class TestWait(_WakeTest):

    def _clock(self):
        box = [0.0]
        return box, (lambda: box[0]), (lambda s: box.__setitem__(0, box[0] + s))

    def test_pending_request_returns_without_sleeping(self):
        self.store.request_wake('A', 'sid-A')
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock),
                         [{'name': 'A', 'session_id': 'sid-A'}])
        self.assertEqual(box[0], 0.0)

    def test_polls_until_request_appears(self):
        box, clock, sleep = self._clock()

        def sleep_then_request(s):
            sleep(s)
            if box[0] >= 2 * wake.WAIT_POLL:
                self.store.request_wake('B', 'sid-B')
        self.assertEqual(wake.wait(self.store, sleep=sleep_then_request, clock=clock),
                         [{'name': 'B', 'session_id': 'sid-B'}])
        self.assertAlmostEqual(box[0], 2 * wake.WAIT_POLL)

    def test_timeout_returns_empty(self):
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=2.0, sleep=sleep, clock=clock), [])
        self.assertTrue(2.0 <= box[0] <= 2.0 + wake.WAIT_POLL)

    def test_wait_clamps_timeout(self):
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=99999, sleep=sleep, clock=clock), [])
        self.assertTrue(wake.WAIT_MAX <= box[0] <= wake.WAIT_MAX + wake.WAIT_POLL)
        box[0] = 0.0
        self.assertEqual(wake.wait(self.store, timeout=-5, sleep=sleep, clock=clock), [])
        self.assertEqual(box[0], 0.0)

    def test_turn_budget_limits_total_waiting(self):
        self.store.set_doorkeeper('sess_dk')
        self.store.update_doorkeeper(wait_started=100.0)
        box, clock, sleep = self._clock()
        box[0] = 100.0 + 400.0                    # 本轮预算已用 400 秒，只剩 140 秒
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock), [])
        self.assertTrue(640.0 <= box[0] <= 640.0 + wake.WAIT_POLL)
        box[0] = 100.0 + 541.0                    # 预算已用完：立刻返回
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock), [])
        self.assertEqual(box[0], 641.0)

    def test_wait_stamps_patrol(self):
        self.store.set_doorkeeper('sess_dk')
        self.assertIsNone(self.store.doorkeeper()['last_patrol'])
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=0, sleep=sleep, clock=clock), [])
        self.assertEqual(self.store.doorkeeper()['last_patrol'], box[0])


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_wake -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'link.wake'`）

- [ ] **Step 3: 实现 `link/wake.py`**

模块 docstring 写明：唤醒域的纯逻辑，IO 全部经 store；常量含义逐个注释。函数按上面的"规则"写，签名见 Interfaces。`stuck` 遍历 `store.list_agents()` 取 `wake_state(name).get('claims', 0) >= MAX_ATTEMPTS` 的名字；`last_claim` 取各状态 `claimed_at` 的最大值，没有则 `None`。收件箱有无信件用 `inbox_dir(name).glob('*.json')` 判断（临时文件名以 `.tmp` 结尾，不会被误计）。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_wake -v` → PASS（12 个）

- [ ] **Step 5: Commit**

```bash
git add link/wake.py tests/test_wake.py
git commit -m "feat(wake): 巡检、认领、挂等与重试降频"
```

---

### Task 3: 闸门、值守文案、hook 集成

**Files:**
- Modify: `link/wake.py`（追加）、`link/cli.py:72-93`（`hook`）、`link/cli.py:342-350`（`_cmd_hook`）
- Test: `tests/test_wake.py`（追加 `TestGate`）、`tests/test_cli.py`（追加）

**Interfaces:**
- Consumes: Task 2 的 `claim`；Task 1 的 `update_doorkeeper`。
- Produces:
  - `PATROL_MARKER = '【link 值守巡检】'`、`PATROL_PROMPT = PATROL_MARKER + '检查有没有需要唤醒的 agent；上下文里没有「【link 值守】」的名单时，只回复 OK，不要调用任何工具。'`
  - `TRIGGER = '【link 值守唤醒】请处理收件箱中的新消息；若没有新消息，无需任何操作。'`（spec 固定文案）
  - `PATROL_STALE_SECONDS = 600.0`
  - `class Blocked`——闸门裁决：拦下这一轮；`__init__(self, reason: str)`，`reason` 供 IO 层写到 stderr
  - `is_patrol(prompt) -> bool`——`prompt` 是 str 且 `lstrip()` 后以 `PATROL_MARKER` 开头
  - `is_trigger(prompt) -> bool`——`prompt` 是 str 且 `strip()` 后等于 `TRIGGER`
  - `is_doorkeeper(store, sid: str) -> bool`
  - `gate(store, sid: str, prompt, py: str, cli: str, ts=None) -> str | Blocked | None`
  - `patrol_stale(store, ts=None) -> bool`——`ts - (登记记录的 last_patrol 或 ts) > PATROL_STALE_SECONDS`
  - `render_wake(names: list[dict], py: str, cli: str) -> str`
  - `opening_prompt(py: str, cli: str) -> str`、`doorkeeper_howto(py: str, cli: str) -> str`（Task 4 的 `doorkeeper` 命令打印）

**规则：**
- `gate`——不是巡检 → `None`；不是登记的值守会话 → `Blocked`（请求原地不动）；是 → 先 `claim` 并记 `last_patrol = ts`，名单为空 → `Blocked`，否则再记 `wait_started = ts`（起算本轮预算）并返回 `render_wake(名单, py, cli)`。
- `cli.hook()` 在拿到 `store` 之后、查注册之前先过闸门（`py`、`cli` 传 `PY`、`SELF`），返回值不是 `None` 就直接返回。注册 agent 的既有流程走完后：没有消息可注入、且 `is_trigger(prompt)` → 返回 `Blocked`。
- `_cmd_hook` 见到 `Blocked`：把 `reason` 以 UTF-8 写到 stderr，返回 2——必须在现有的 `except Exception` 之外返回，不能被"永远放行"吞掉。

- [ ] **Step 1: 写失败测试**

`tests/test_wake.py` 追加：

```python
class TestGate(_WakeTest):

    PY, CLI = 'C:/py.exe', 'C:/cli.py'

    def setUp(self):
        super().setUp()
        self.store.set_doorkeeper('sess_dk')

    def gate(self, prompt, sid='sess_dk'):
        return wake.gate(self.store, sid, prompt, self.PY, self.CLI)

    def request_for_a(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 1)

    def test_non_patrol_prompts_untouched(self):
        self.request_for_a()
        self.assertIsNone(self.gate('你好'))
        self.assertIsNone(self.gate(None))
        quoting = '请创建定时任务，prompt 是 ' + wake.PATROL_PROMPT    # 引用了巡检文本，但不是以标记开头
        self.assertIsNone(self.gate(quoting))
        self.assertEqual(len(self.store.pending_wake()), 1)           # 请求没被碰

    def test_no_request_blocks_and_stamps_patrol(self):
        verdict = self.gate(wake.PATROL_PROMPT)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertIsNone(self.store.doorkeeper()['wait_started'])    # 没放行：不起算预算
        self.assertIsNotNone(self.store.doorkeeper()['last_patrol'])  # 但记下了"值守还在"

    def test_request_is_claimed_and_rendered_without_content(self):
        self.request_for_a()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('有 1 个 agent 待唤醒', text)
        self.assertIn('A（会话 ID：sid-A）', text)
        self.assertIn(wake.TRIGGER, text)
        self.assertIn('%s "%s" wake-wait --timeout 540' % (self.PY, self.CLI), text)
        self.assertNotIn('秘密内容', text)
        self.assertEqual(self.store.pending_wake(), [])
        self.assertIsNotNone(self.store.doorkeeper()['wait_started'])  # 放行即起算本轮预算

    def test_unregistered_session_patrol_is_blocked(self):
        self.request_for_a()
        verdict = wake.gate(self.store, 'sess_other', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertIn('不是登记的值守会话', verdict.reason)
        self.assertEqual(len(self.store.pending_wake()), 1)           # 请求原地不动

    def test_patrol_stale(self):
        self.store.update_doorkeeper(ts=1000.0)                      # 登记后从没巡检过
        self.assertFalse(wake.patrol_stale(self.store, ts=1000.0 + wake.PATROL_STALE_SECONDS))
        self.assertTrue(wake.patrol_stale(self.store, ts=1000.0 + wake.PATROL_STALE_SECONDS + 1))
        self.store.update_doorkeeper(last_patrol=2000.0)              # 巡检过：从那次算起
        self.assertFalse(wake.patrol_stale(self.store, ts=2000.0 + wake.PATROL_STALE_SECONDS))
        self.assertTrue(wake.patrol_stale(self.store, ts=2000.0 + wake.PATROL_STALE_SECONDS + 1))

    def test_opening_prompt_is_not_a_patrol(self):
        text = wake.opening_prompt(self.PY, self.CLI)
        self.assertIsNone(self.gate(text))                           # 开场白不被拦
        for needle in ('CronCreate', 'cron="* * * * *"', 'recurring=true',
                       'whoami', wake.PATROL_PROMPT):
            self.assertIn(needle, text)
        howto = wake.doorkeeper_howto(self.PY, self.CLI)
        for needle in ('hooks on', 'doorkeeper --session', '删除旧会话的定时任务'):
            self.assertIn(needle, howto)
```

`tests/test_cli.py` 追加（导入处加 `from link import wake`）：

```python
class TestCliHookGate(_CliTestBase):

    def _run_hook_subprocess(self, sid, prompt):
        # 真实调用形状：hooks 按绝对路径直调 cli.py，stdin 是 JSON
        cli = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        payload = json.dumps({'session_id': sid, 'prompt': prompt}).encode('utf-8')
        return subprocess.run([sys.executable, str(cli), 'hook', 'UserPromptSubmit'],
                              input=payload, capture_output=True, env=env)

    def test_gate_exit_codes_and_injection(self):
        self.store.set_doorkeeper('sess_dk')
        r = self._run_hook_subprocess('sess_dk', wake.PATROL_PROMPT)
        self.assertEqual((r.returncode, r.stdout), (2, b''))         # 没有请求 → 拦下，不注入
        self.store.request_wake('A', 'sid-A')
        r = self._run_hook_subprocess('sess_dk', wake.PATROL_PROMPT)
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout.decode('utf-8'))
        self.assertEqual(out['hookSpecificOutput']['hookEventName'], 'UserPromptSubmit')
        self.assertIn('sid-A', out['hookSpecificOutput']['additionalContext'])

    def test_unregistered_patrol_is_blocked_with_reason(self):
        self.store.request_wake('A', 'sid-A')
        r = self._run_hook_subprocess('sess_other', wake.PATROL_PROMPT)
        self.assertEqual((r.returncode, r.stdout), (2, b''))         # 未登记：拦下并说明原因
        self.assertIn('不是登记的值守会话', r.stderr.decode('utf-8'))
        self.assertEqual(len(self.store.pending_wake()), 1)

    def test_trigger_with_empty_inbox_is_blocked(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.deliver('A', {'id': 'm1', 'from': 'B', 'body': '你好', 'ts': 1})
        r = self._run_hook_subprocess('sid-A', wake.TRIGGER)
        self.assertEqual(r.returncode, 0)                            # 有信：注入，放行
        text = json.loads(r.stdout.decode('utf-8'))['hookSpecificOutput']['additionalContext']
        self.assertIn('你好', text)
        r = self._run_hook_subprocess('sid-A', wake.TRIGGER)
        self.assertEqual((r.returncode, r.stdout), (2, b''))         # 收件箱已空：拦下，不空跑
        self.assertIn('收件箱为空', r.stderr.decode('utf-8'))
        r = self._run_hook_subprocess('sid-A', '随便说点什么')          # 普通提示不受影响
        self.assertEqual((r.returncode, r.stdout), (0, b''))

    def test_ordinary_prompt_in_doorkeeper_session_unchanged(self):
        self.store.set_doorkeeper('sess_dk')
        self.assertIsNone(self._hook('UserPromptSubmit', {'session_id': 'sess_dk', 'prompt': '你好'}))
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_wake tests.test_cli -v`
Expected: 新增 10 个 FAIL / ERROR（`AttributeError: module 'link.wake' has no attribute 'PATROL_PROMPT'`；子进程用例的退出码或输出不符）

- [ ] **Step 3: 实现**

`link/wake.py` 追加常量、`Blocked`、`is_patrol`、`is_trigger`、`is_doorkeeper`、`gate`、`patrol_stale`（按规则），以及三段固定文案。拦截原因也是固定文案：未登记时 reason 为 `'[link] 值守巡检：本会话不是登记的值守会话，本轮拦下。'`，没有请求时为 `'[link] 值守巡检：没有待唤醒的 agent，本轮拦下。'`。

```python
def render_wake(names, py, cli):
    lines = ['【link 值守】有 %d 个 agent 待唤醒：' % len(names)]
    lines += ['- %s（会话 ID：%s）' % (n['name'], n['session_id']) for n in names]
    lines += [
        '',
        '请对上面每个会话各调用一次 SendToSession，prompt 必须原样使用下面这一句（不要改写、不要附加内容）：',
        TRIGGER,
        '',
        '全部发完后，用 Bash 运行下面这条命令，并把 Bash 的 timeout 设为 600000 毫秒：',
        '%s "%s" wake-wait --timeout 540' % (py, cli),
        '它最多等 540 秒，本轮的总挂等预算也是 540 秒。输出非空名单：同样处理后再运行一次这条命令；',
        '输出 []：本轮预算用完，直接结束本轮。',
    ]
    return '\n'.join(lines)


def opening_prompt(py, cli):
    return '\n'.join([
        '你是 link_anything 的值守会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。',
        '现在只做下面三步，不做任何别的事。',
        '',
        '第 1 步：用 Bash 运行下面这条命令，把输出的会话 ID 原样告诉我：',
        '%s "%s" whoami' % (py, cli),
        '',
        '第 2 步：调用 CronCreate 新建定时任务，只用下面四个参数，必须原样使用：',
        'title="link 值守巡检 每分钟"',
        'cron="* * * * *"',
        'recurring=true',
        'prompt="%s"' % PATROL_PROMPT,
        '',
        '第 3 步：只回复「已就绪」，然后结束本轮。',
        '',
        '之后的规则：每分钟会收到一条以「%s」开头的提示。上下文里没有「【link 值守】」的名单时，'
        '只回复 OK，不要调用任何工具；有名单时，严格按名单下方的说明执行。' % PATROL_MARKER,
    ])


def doorkeeper_howto(py, cli):
    return '\n'.join([
        '建立值守会话（操作者步骤）：',
        '1. 先确认已经执行过 hooks on——会话必须在装钩子之后新建，旧会话不运行后来装的钩子；',
        '2. 新建一个 zcode 会话，把下面两条「====」之间的内容原样粘贴发送；',
        '3. 建定时任务那一步可能需要你批准一次；',
        '4. 会话报出会话 ID 后，在你自己的终端登记：',
        '   %s "%s" doorkeeper --session <会话ID>' % (py, cli),
        '   登记之前，巡检会被拦下，不会唤醒任何人。',
        '停止值守：在应用的「自动化」页面删除定时任务。',
        '重建值守会话：先删除旧会话的定时任务，再新建会话登记；值守会话不保存任何状态。',
        '====',
        opening_prompt(py, cli),
        '====',
    ])
```

`link/cli.py`：加 `from link import wake`。`hook()` 的开头（`store = _store()` 之后）插入闸门，结尾按规则加目标侧拦截：

```python
    if event == 'UserPromptSubmit':
        verdict = wake.gate(store, sid, payload.get('prompt'), PY, SELF)
        if verdict is not None:        # Blocked 或要注入的名单
            return verdict
```

既有流程里，"未注册会话"那一支原样保留（它没有收件箱，不经过拦截）；函数末尾那处 `return render(msgs) if msgs else None` 改成——有消息就 `return render(msgs)`，否则落到下面的拦截：

```python
    if event == 'UserPromptSubmit' and wake.is_trigger(payload.get('prompt')):
        return wake.Blocked('[link] 值守唤醒：收件箱为空，本轮拦下。')
    return None
```

未注册会话那一支不经过这条拦截。`_cmd_hook()` 在调用 `hook()` 之后、`emit` 之前处理 `Blocked`：`sys.stderr.buffer.write((text.reason + '\n').encode('utf-8'))` 然后 `return 2`。`hook()` 的 docstring 补一句闸门例外。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_wake tests.test_cli -v` → PASS；`<PY> -m unittest discover -s tests` → 全绿。

- [ ] **Step 5: Commit**

```bash
git add link/wake.py link/cli.py tests/test_wake.py tests/test_cli.py
git commit -m "feat(wake): hook 闸门（只认标记开头、未登记也拦、目标空触发语拦）与值守会话文案"
```

---

### Task 4: cli 命令——`whoami` / `wake-wait` / `doorkeeper` / `status` 增项

**Files:**
- Modify: `link/cli.py`（`_cmd_status`、`main`：子命令与 `operator_cmds`；行号以 Task 3 改完后的文件为准）
- Test: `tests/test_cli.py`（追加 `TestCliWake`）

**Interfaces:**
- Consumes: Task 2 的 `wait`、`stuck`、`last_claim`；Task 3 的 `is_doorkeeper`、`patrol_stale`、`doorkeeper_howto`；cli 现有的 `PY`、`SELF`、`_stamp`、`require_session`。
- Produces（手动验收依赖）：
  - `link whoami`——打印 `ZCODE_SESSION_ID`；不在会话内 stderr 报错、退出 1
  - `link wake-wait [--timeout 540]`——非登记值守会话：stderr 报错、退出 1、不认领；否则打印 `wait()` 结果的 JSON（空名单打印 `[]`）、退出 0
  - `link doorkeeper`——打印 `doorkeeper_howto(PY, SELF)`
  - `link doorkeeper --session <ID>`——`valid_key` 不通过退出 1；通过则 `set_doorkeeper` 并打印 `已登记值守会话：<ID>`
  - `status` 新增几行，格式固定：`唤醒队列=%d`；`值守：未登记` 或 `值守：已登记（会话 %s）；最近巡检 %s`（从未巡检写 `无`；`patrol_stale` 为真时句尾加 `；失联（超过 10 分钟没有巡检）`）；`最近认领：%s`（没有记录写 `无`）；有"叫不醒"的 agent 时 `叫不醒：A, B（每 30 分钟重试一次）`

- [ ] **Step 1: 写失败测试**

`tests/test_cli.py` 追加：

```python
class TestCliWake(_CliTestBase):

    def test_whoami(self):
        rc, out, err = self._run(['whoami'], sid=None)
        self.assertEqual(rc, 1)
        rc, out, _ = self._run(['whoami'], sid='sess_x')
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), 'sess_x')

    def test_wake_wait_refuses_non_doorkeeper(self):
        self.store.request_wake('A', 'sid-A')
        rc, out, err = self._run(['wake-wait'], sid='sess_other')
        self.assertEqual(rc, 1)
        self.assertIn('不是登记的值守会话', err)
        self.assertEqual(len(self.store.pending_wake()), 1)      # 没有被认领

    def test_wake_wait_claims_and_prints_json(self):
        self.store.set_doorkeeper('sess_dk')
        self.store.request_wake('B', 'sid-B')
        self.store.request_wake('A', 'sid-A')
        rc, out, _ = self._run(['wake-wait'], sid='sess_dk')
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [{'name': 'A', 'session_id': 'sid-A'},
                                           {'name': 'B', 'session_id': 'sid-B'}])
        rc, out, _ = self._run(['wake-wait', '--timeout', '0.2'], sid='sess_dk')
        self.assertEqual((rc, out.strip()), (0, '[]'))

    def test_wake_wait_bad_timeout(self):
        self.store.set_doorkeeper('sess_dk')
        rc, out, _ = self._run(['wake-wait', '--timeout', 'abc'], sid='sess_dk')
        self.assertEqual(rc, 2)                                  # argparse 用法错误
        rc, out, _ = self._run(['wake-wait', '--timeout', '-5'], sid='sess_dk')
        self.assertEqual((rc, out.strip()), (0, '[]'))           # 负数按 0 处理，立刻返回

    def test_doorkeeper_prints_howto_only_in_terminal(self):
        rc, out, _ = self._run(['doorkeeper'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn(wake.opening_prompt('x', 'y')[:20], out)   # 含开场白
        rc, out, err = self._run(['doorkeeper'], sid='sess_x')
        self.assertEqual(rc, 2)                                  # 操作者防线

    def test_doorkeeper_registers_session(self):
        rc, out, _ = self._run(['doorkeeper', '--session', 'sess_dk'], sid=None)
        self.assertEqual(rc, 0)
        self.assertEqual(self.store.doorkeeper()['session_id'], 'sess_dk')
        rc, out, err = self._run(['doorkeeper', '--session', 'bad id'], sid=None)
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.doorkeeper()['session_id'], 'sess_dk')

    def test_status_shows_wake_state(self):
        rc, out, _ = self._run(['status'], sid=None)
        self.assertIn('唤醒队列=0', out)
        self.assertIn('值守：未登记', out)
        self.assertNotIn('叫不醒', out)
        self.store.register('A', 'sid-A', 'local', '')
        self.store.set_doorkeeper('sess_dk')
        self.store.update_doorkeeper(last_patrol=now())
        self.store.request_wake('A', 'sid-A')
        self.store.set_wake_state('A', {'claims': wake.MAX_ATTEMPTS, 'claimed_at': now()})
        rc, out, _ = self._run(['status'], sid=None)
        self.assertIn('唤醒队列=1', out)
        self.assertIn('值守：已登记（会话 sess_dk）；最近巡检 ', out)
        self.assertNotIn('失联', out)
        self.assertNotIn('最近认领：无', out)
        self.assertIn('叫不醒：A（每 30 分钟重试一次）', out)
        self.store.update_doorkeeper(last_patrol=now() - wake.PATROL_STALE_SECONDS - 1)
        rc, out, _ = self._run(['status'], sid=None)
        self.assertIn('失联', out)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_cli -v`
Expected: 新增 7 个 FAIL / ERROR（`argparse` 报 `invalid choice: 'whoami'` → `SystemExit 2`）

- [ ] **Step 3: 实现**

`cli.py` 加三个处理函数 `_cmd_whoami`、`_cmd_wake_wait`、`_cmd_doorkeeper`（行为见 Interfaces）；`main()` 注册三个子命令（`wake-wait` 的 `--timeout` 用 `type=float`，默认 `wake.WAIT_MAX`），`doorkeeper` 加进 `operator_cmds`；`_cmd_status` 在现有两行之后按固定格式追加。`set_doorkeeper` 换人时不清除各 agent 的重试状态。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest discover -s tests` → 全绿

- [ ] **Step 5: Commit**

```bash
git add link/cli.py tests/test_cli.py
git commit -m "feat(cli): whoami / wake-wait / doorkeeper 命令与 status 唤醒信息"
```

---

### Task 5: router 接入巡检

**Files:**
- Modify: `link/router.py`（`serve`，其上新增 `maybe_sweep`）
- Test: `tests/test_router.py`

**Interfaces:**
- Consumes: Task 2 的 `sweep`、`SWEEP_INTERVAL`。
- Produces: `maybe_sweep(store, state: dict, ts: float | None = None) -> int`——`state['last_sweep']` 记上次巡检时间；距上次不足 `SWEEP_INTERVAL` 秒返回 0 且不巡检；巡检抛任何异常只写 `log/router-errors.log`（复用 `_log_router_error`）并返回 0。`serve()` 在每轮 `run_once` **之后**调用它，巡检出问题不影响消息路由。

- [ ] **Step 1: 写失败测试（追加到 `TestRouter`；导入处加 `from unittest import mock` 与 `from link import wake`）**

```python
def test_maybe_sweep_throttles_to_interval(self):
    calls = []
    with mock.patch.object(wake, 'sweep', side_effect=lambda s, ts: calls.append(ts) or 1):
        state = {}
        self.assertEqual(maybe_sweep(self.store, state, ts=100.0), 1)
        self.assertEqual(maybe_sweep(self.store, state, ts=104.9), 0)
        self.assertEqual(maybe_sweep(self.store, state, ts=105.0), 1)
    self.assertEqual(calls, [100.0, 105.0])

def test_maybe_sweep_survives_corrupt_agent_file(self):
    # setUp 已注册 A，这里直接把它的记录改成坏文件
    (self.store.agents_dir / 'A.json').write_text('坏文件', encoding='utf-8')
    self.assertEqual(maybe_sweep(self.store, {}, ts=100.0), 0)     # 不抛异常
    log = (self.store.log_dir / 'router-errors.log').read_text(encoding='utf-8')
    self.assertIn('巡检', log)
```

导入处把 `maybe_sweep` 加进 `from link.router import ...`。

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_router -v`
Expected: ERROR（测试模块导入失败：`ImportError: cannot import name 'maybe_sweep'`）

- [ ] **Step 3: 实现**

`router.py` 加 `from link import wake`；按 Interfaces 写 `maybe_sweep`（先判间隔、再记时间、再 `try: return wake.sweep(store, ts) except Exception: _log_router_error(store, '唤醒巡检异常（已跳过本轮）'); return 0`）；`serve()` 里循环前建 `sweep_state = {}`，每轮 `run_once(store)` 之后调用 `maybe_sweep(store, sweep_state)`。`serve()` 的 docstring 补一句巡检。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest discover -s tests` → 全绿

- [ ] **Step 5: Commit**

```bash
git add link/router.py tests/test_router.py
git commit -m "feat(router): serve 循环每 5 秒唤醒巡检"
```

---

### Task 6: 端到端流与全量回归

**Files:**
- Modify: `tests/test_e2e.py`（追加一个用例；导入处加 `from link import wake`、`from link.ported import now, write_json`，并把 `maybe_sweep` 加进 `from link.router import run_once`）

**Interfaces:**
- Consumes: Task 1–5 的全部产出。
- Produces: 一条对照 spec 验收 4、5、6 的自动化用例；手动验收清单（见下）。

- [ ] **Step 1: 写端到端用例**

```python
class TestWakeAcceptanceFlow(_CliTestBase):

    def test_wake_acceptance_flow(self):
        store = self.store

        def session(argv, sid):
            return self._run(argv, sid=sid)[0]

        def idle(name):
            rec = store.agent(name)
            rec['last_seen'] = now() - 61
            write_json(store.agents_dir / (name + '.json'), rec)

        # 值守会话登记（操作者终端）；A、B 注册并接线 A→B
        rc, _, _ = self._run(['doorkeeper', '--session', 'sess_dk'], sid=None)
        self.assertEqual(rc, 0)
        self.assertEqual(session(['register', '--name', 'A'], 'sid1'), 0)
        self.assertEqual(session(['register', '--name', 'B'], 'sid2'), 0)
        run_once(store)
        store.poll_inbox('A')
        store.poll_inbox('B')
        self.assertEqual(self._run(['connect', 'A', 'B', '--one-way'], sid=None)[0], 0)
        run_once(store)
        store.poll_inbox('A')
        store.poll_inbox('B')

        # A 连发三封，B 空闲：只产生一条唤醒请求（验收 5）
        bodies = ('现在几点？', '再问一次', '还有呢')
        for body in bodies:
            self.assertEqual(session(['send', '--body', body], 'sid1'), 0)
        run_once(store)
        idle('B')
        self.assertEqual(maybe_sweep(store, {}), 1)
        self.assertEqual([r['name'] for r in store.pending_wake()], ['B'])

        # 闸门放行：名单注入值守会话，不含任何消息内容；同时起算本轮预算（验收 4）
        patrol = {'session_id': 'sess_dk', 'prompt': wake.PATROL_PROMPT}
        text = self._hook('UserPromptSubmit', patrol)
        self.assertIn('B（会话 ID：sid2）', text)
        self.assertIn(wake.TRIGGER, text)
        for body in bodies:
            self.assertNotIn(body, text)
        self.assertIsNotNone(store.doorkeeper()['wait_started'])
        # 没有新请求：下一次巡检被拦
        self.assertIsInstance(self._hook('UserPromptSubmit', patrol), wake.Blocked)

        # 值守会话发出触发语 → B 的 hook 注入真正的消息（验收 6 的后半）
        poke = {'session_id': 'sid2', 'prompt': wake.TRIGGER}
        text = self._hook('UserPromptSubmit', poke)
        for body in bodies:
            self.assertIn(body, text)
        # B 已活动：不再被判空闲，不再产生请求；再来的触发语也不会让它空跑
        self.assertEqual(maybe_sweep(store, {'last_sweep': 0.0}), 0)
        self.assertIsInstance(self._hook('UserPromptSubmit', poke), wake.Blocked)
```

- [ ] **Step 2: 跑全量回归**

Run: `<PY> -m unittest discover -s tests`
Expected: `Ran 102 tests` 且 `OK`（61 + Task 1 的 7 + Task 2 的 13 + Task 3 的 10 + Task 4 的 8 + Task 5 的 2 + 本任务的 1）

- [ ] **Step 3: Commit**

```bash
git add tests/test_e2e.py
git commit -m "test: 自动唤醒端到端流"
```

- [ ] **Step 4: 手动验收（与操作者一起，对照 spec 第 9 节）**

前提：操作者终端里 router 在跑（`<PY> "C:\Users\kang\Documents\project\link_anything\link\cli.py" serve`）。下面所有"新会话"都必须在 `hooks on` 之后新建，且都要用全自动权限模式（spec 5.5、5.7）。

1. 操作者运行 `<PY> "<项目根>\link\cli.py" doorkeeper`，按打印的步骤建值守会话：新建会话、粘贴开场白、用报出的会话 ID 登记。验收 11：开场白没有被拦。登记之前，该会话的巡检被拦下并说明原因（验收 7 的一半）。
2. 新建两个会话 A、B，各自 `register`；操作者 `connect A B`（双向）。
3. A 执行 `send --body "现在几点？"`，然后都不再动。验收 1：90 秒内 B 自动开始处理并回信；验收 6：B 回信后 A 在 30 秒内被叫醒并展示回答。验收 9：值守会话调 `SendToSession` 没有要人批准。
4. 观察值守会话：发完触发语后它再次挂等，`[]` 返回后才结束。验收 10：回合结束后没有多出模型轮次（用 `ReadSession` 看值守会话记录）。
5. 连续 10 分钟不发消息。验收 3：值守会话记录里没有新的问答；`status` 里 `唤醒队列=0`、没有"失联"。
6. 验收 4：值守会话记录里不出现任何消息内容。验收 5：A 连发三条，B 只被叫醒一次。
7. 在 A 的会话里运行 `wake-wait` 和 `doorkeeper`：都被拒（验收 7 的另一半）。
8. 验收 12：关掉值守会话（或在"自动化"页面删掉定时任务），10 分钟后 `status` 出现"失联"。恢复后消失。
9. 验收 13（可选）：把 B 的会话关掉后让 A 再发一条，`status` 里 B 出现在"叫不醒"一行。
10. 验收 8：`<PY> -m unittest discover -s tests` 全绿。

### Task 7（验收后追加）：值守会话对已卸载的会话先 `OpenSession` 再重发（R9）

手动验收查明：ZCode 把空闲超过 10 分钟的会话卸载，卸载后 `SendToSession` 返回 `admission: rejected`、`reason: sessionNotFound`（工具调用本身不报错）。自动唤醒的主要场景恰好是这种会话，所以值守会话必须读返回值、被拒时加载后重发。详见 spec 5.8 与第 8 节 F8–F10。

**Files:**
- Modify: `link/wake.py`（只改 `render_wake` 返回的固定文案）
- Test: `tests/test_wake.py`（`TestGate.test_request_is_claimed_and_rendered_without_content`）

**Interfaces:**
- 不变：`render_wake(names, py, cli) -> str` 的签名、闸门规则、认领、挂等都不动，只换注入给值守会话的指令文本。

- [ ] **Step 1: 写失败测试**——在 `TestGate.test_request_is_claimed_and_rendered_without_content` 末尾追加（整段锚定，防止措辞被改弱）：

```python
        # R9：值守会话必须读投递的返回值，被拒时加载后重发——整段锚定，防止措辞被改弱
        self.assertIn('请先对上面每个会话各调用一次 SendToSession', text)
        self.assertIn(
            '然后，逐个检查 SendToSession 的返回值：只有 admission 是 accepted 才算送达。\n'
            '如果某个会话的 admission 是 rejected（原因多为 sessionNotFound：该会话空闲太久，已被应用卸载），'
            '就对该会话调用一次 OpenSession。\n'
            '必须等 OpenSession 的结果返回后，再单独对该会话重发一次同样的 SendToSession，不要把这两步放在同一批调用里。\n'
            '重发仍被拒就跳过它，继续处理下一个。其它返回值也算未送达：不要重试，直接处理下一个。', text)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_wake -v`
Expected: 1 个 FAIL（`AssertionError`）

- [ ] **Step 3: 改 `link/wake.py` 的 `render_wake`**——名单那两行不变，其后的 `lines += [...]` 整体换成：

```python
    lines += [
        '',
        '请先对上面每个会话各调用一次 SendToSession，prompt 必须原样使用下面这一句（不要改写、不要附加内容）：',
        TRIGGER,
        '',
        '然后，逐个检查 SendToSession 的返回值：只有 admission 是 accepted 才算送达。',
        '如果某个会话的 admission 是 rejected（原因多为 sessionNotFound：该会话空闲太久，已被应用卸载），就对该会话调用一次 OpenSession。',
        '必须等 OpenSession 的结果返回后，再单独对该会话重发一次同样的 SendToSession，不要把这两步放在同一批调用里。',
        '重发仍被拒就跳过它，继续处理下一个。其它返回值也算未送达：不要重试，直接处理下一个。',
        '',
        '全部处理完后，用 Bash 运行下面这条命令，并把 Bash 的 timeout 设为 600000 毫秒：',
        '%s "%s" wake-wait --timeout 540' % (py, cli),
        '它最多等 540 秒，本轮的总挂等预算也是 540 秒。输出非空名单：同样处理后再运行一次这条命令；',
        '输出 []：本轮预算用完，直接结束本轮。',
    ]
```

文案按评审意见加固过一轮：条件与动作写在同一句、主语统一用 `admission`、明确要求等 `OpenSession` 返回后再单独重发、补了其它返回值的兜底。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_wake tests.test_cli -v`，再 `<PY> -m unittest discover -s tests`（应为 115 个全绿）

- [ ] **Step 5: Commit**

```bash
git add link/wake.py tests/test_wake.py
git commit -m "feat(wake): 值守会话读投递返回值，被拒时 OpenSession 加载后重发（R9）"
```

- [x] **Step 6: 手动验收 14（控制者执行，2026-11-29 通过）**——目标已被应用卸载时仍能被自动叫醒：值守会话 `SendToSession` 被拒 → `OpenSession` → 重发被接受，目标回合同一秒开始。

---

## 收尾

- 全部任务完成后用 superpowers:finishing-a-development-branch 决定并入方式。
- 主 spec `2026-11-28-link-anything-design.md` 第 8 节仍写着唤醒在第二步、命令表也没有新命令——本计划不改它；要不要同步，由用户决定。
