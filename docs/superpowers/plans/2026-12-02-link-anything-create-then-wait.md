# 值守代建 agent 后进入挂等 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 值守建完 agent 之后同样进入 9 分钟挂等；挂等期间本部门来了新待办就立刻结束挂等，让它下一轮巡检被处理。

**Architecture:** 只动唤醒域。`store` 多一个只读判据（闸门现在会认领哪些待办）；`wake.wait` 每轮多看它一眼；`wake.gate` 在「只有创建待办」时也起算预算并追加一段自包含的挂等说明；
名单段的输出一个字不改。生产值守的钩子只跑主检出的代码，真机验收在合并之后做。

**Tech Stack:** Python 3.12 标准库，`unittest`（没有 pytest）。

**Spec:** `docs/superpowers/specs/2026-12-02-link-anything-create-then-wait-design.md`

## Global Constraints

- 测试命令（都在 worktree 根目录执行）：全量 `python -m unittest discover -s tests -q`（约 160 秒）；四个模块 `python -m unittest tests.test_wake tests.test_store tests.test_e2e tests.test_cli -q`；
  单个类 `python -m unittest tests.test_wake.TestGate -v`。基线：**629 tests OK**（main@f0ed69f，2026-12-02 实跑）。
  全量测试数应逐任务递增：Task 1 后 630、Task 2 后 633、Task 3 后 638、Task 4 后 647、Task 5 后 **648**。
- 主检出的 `link/cli.py`、`link/wake.py` 是所有会话的钩子在跑的活代码：只在本 worktree（分支 `create-then-wait`）里改，合并后生效。
- 注入文本是给值守的小模型**逐字照做**的模板：本计划给出的每个字面量逐字落进代码与测试。`render_wake`（名单段）的输出一个字不改，由金样钉死。
- 表单值（名字／说明／能力）不进任何注入文本（ui-3 设计 §5.7）。
- 对现有文件的修改都远小于 50%，不触发 AGENTS.md §1.3 的重写规矩；新增函数不受该规矩约束。
- 注释与文档串用中文，风格随文件现状。不推送；提交只在本分支。
- 每个任务收尾跑上面四个模块并要求 `OK`（Task 1～4）；Task 5 必须跑全量。

## Review Focus

1. 创建待办的项目已不在注册表（整块被跳过，没有 agent 会被建出来）→ 不起预算、没有挂等段——`test_gate_create_with_unregistered_project_does_not_wait`（Task 4）。
2. 一批里两条创建、只有一条建得出来 → 仍然挂等——`test_gate_waits_when_at_least_one_create_renders`（Task 4）。
3. 归档与创建同在一批 → 挂等；只有归档 → 不挂等——`test_gate_archive_with_create_still_waits`、`test_gate_archive_only_and_harness_only_do_not_wait`（Task 4）。
4. `requests/pending/` 里的坏文件（不是 JSON、解不成 UTF-8）与认不出的 kind → 不打断挂等，只读判据与真认领结论一致——
   `test_wait_ignores_unreadable_pending_file`（Task 3）、`test_claimable_requests_mirrors_claim_requests`（Task 1）。
5. 注册表过期（同步块在场）→ 注入顺序是同步块、待办段（尾句指向挂等）、挂等段——`test_gate_sync_block_then_jobs_then_wait`（Task 4）。

---

### Task 0: 文档基线

**Files:**
- Add: `docs/superpowers/specs/2026-12-02-link-anything-create-then-wait-design.md`（已写好，未提交）
- Add: `docs/superpowers/plans/2026-12-02-link-anything-create-then-wait.md`（本文件）

- [ ] **Step 1: 提交两份文档**

```bash
git add docs/superpowers/specs/2026-12-02-link-anything-create-then-wait-design.md docs/superpowers/plans/2026-12-02-link-anything-create-then-wait.md
git commit -m "docs(create-then-wait): 短设计与实施计划——值守代建 agent 后进入挂等"
```

---

### Task 1: store——「闸门现在会认领的待办」只读判据

**Files:**
- Modify: `link/store.py`（`claim_requests` 里那条判断；`class Store` 之前加模块级函数；`claim_requests` 之后加方法）
- Test: `tests/test_store.py`（`TestRequests` 类末尾）

**Interfaces:**
- Produces: 模块级 `_request_claimable_by(rec: dict, harness: str) -> bool`；`Store.claimable_requests(self, harness: str) -> list[dict]`（只读，不搬文件）。Task 3 的 `wait` 用后者。

- [ ] **Step 1: 写失败的测试**（加在 `TestRequests` 类末尾、`test_claim_requests_skips_undecodable_file_in_place` 之后）

```python
    def test_claimable_requests_mirrors_claim_requests(self):
        # create-then-wait：「闸门现在会认领的请求」是只读判据，必须与 claim_requests 同一条——
        # 同一批 pending，两种读法结论相同；读不改名、不搬走
        def seed():
            for folder in ('pending', 'claimed'):      # 上一轮真认领搬进 claimed 的也要清
                for f in (self.store.requests_dir / folder).glob('*.json'):
                    f.unlink()
            self.store.write_request({'kind': 'harness', 'harness': 'wb', 'token': 't1'})
            self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A'})
            self.store.write_request({'kind': 'agent', 'harness': 'wb', 'name': 'B'})
            self.store.write_request({'kind': 'weird', 'harness': 'zcode'})
            (self.store.requests_dir / 'pending' / 'bad.json').write_text('不是 JSON', encoding='utf-8')
            (self.store.requests_dir / 'pending' / 'zz-bad.json').write_bytes(b'\xff\xfe\xfa garbage')

        def label(rec):
            return rec['name'] if 'name' in rec else rec['kind']    # 建部门、认不出的 kind 没有 name：用 kind 当标签
        for harness, expected in (('zcode', ['A', 'harness', 'weird']), ('wb', ['B', 'harness']),
                                  ('chatgpt', ['harness'])):
            seed()
            self.assertEqual(sorted(map(label, self.store.claimable_requests(harness))), expected, harness)
            self.assertEqual(len(list((self.store.requests_dir / 'pending').glob('*.json'))), 6, harness)   # 只读：一个都没搬走
            self.assertEqual(self.store.claimed_requests(), [], harness)
            self.assertEqual(sorted(map(label, self.store.claim_requests(harness))), expected, harness)   # 与真认领结论相同
        self.store.claim_requests('zcode')
        self.store.claim_requests('wb')                         # 四条都搬走之后：空（坏文件不算）
        self.assertEqual(self.store.claimable_requests('zcode'), [])
```

- [ ] **Step 2: 跑它，确认失败**

Run: `python -m unittest tests.test_store.TestRequests.test_claimable_requests_mirrors_claim_requests -v`
Expected: FAIL，`AttributeError: 'Store' object has no attribute 'claimable_requests'`

- [ ] **Step 3: 实现**

在 `link/store.py` 的 `class Store` 之前加模块级函数：

```python
def _request_claimable_by(rec: dict, harness: str) -> bool:
    """这条待办归哪个部门的值守认领：kind=='harness'（建部门请求——还没有部门值守在，哪个部门的
    值守先巡到哪个认领），或 harness 字段等于给定部门。claim_requests（真认领）与 claimable_requests
    （只读判断）共用这一条判据，两种读法不会走样。"""
    return rec.get('kind') == 'harness' or rec.get('harness') == harness
```

`claim_requests` 里把 `if rec.get('kind') != 'harness' and rec.get('harness') != harness:` 换成 `if not _request_claimable_by(rec, harness):`（行为不变）。
在 `claim_requests` 之后加方法：

```python
    def claimable_requests(self, harness: str) -> list[dict]:
        """pending 里本部门的闸门现在就会认领的请求（只读、不搬）：判据与 claim_requests 同一条
        （_request_claimable_by）。挂等用它发现「值守忙着的时候来了新待办」（create-then-wait）。
        读法同 pending_requests：读不出的坏文件跳过。"""
        return [rec for rec in self.pending_requests() if _request_claimable_by(rec, harness)]
```

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m unittest tests.test_store tests.test_wake tests.test_e2e tests.test_cli -q`
Expected: `OK`（全量此时应为 630 tests）

- [ ] **Step 5: 提交**

```bash
git add link/store.py tests/test_store.py
git commit -m "feat(store): claimable_requests——闸门现在会认领的待办的只读判据（与 claim_requests 同一条）"
```

---

### Task 2: 模板——名单段金样、挂等段、待办段尾句

纯函数，先不接闸门。

**Files:**
- Modify: `link/wake.py`（`render_wake` 一带：把现有函数拆成 `DELIVER_CHECKS`、`render_wake`、`render_wait`；`render_jobs` 一带：抽出 `_job_blocks`、加 `wait_follows`）
- Test: `tests/test_wake.py`（`TestTemplates` 类末尾）

**Interfaces:**
- Produces:
  - 模块常量 `DELIVER_CHECKS: list[str]`（投递检查四行，名单段与挂等段共用）
  - `render_wait(py, cli) -> str`
  - `_job_blocks(jobs, py, cli, store=None) -> list[tuple[str, str]]`（`[(kind, 块文本)]`，跳过的块不在返回值里）
  - `render_jobs(jobs, py, cli, store=None, wait_follows=False) -> str`（新增关键字参数，默认行为逐字不变）

- [ ] **Step 1: 先写名单段金样，并确认它在当前代码上通过**

加在 `TestTemplates` 类末尾：

```python
    def test_render_wake_golden(self):
        # create-then-wait：名单段整段金样——真机上值守的小模型逐字照做过，抽取公共行（DELIVER_CHECKS）前后必须一字不差
        expected = '\n'.join([
            '【link 值守】有 1 个 agent 待唤醒：',
            '- A（会话 ID：sid-A）',
            '',
            '请先对上面每个会话各调用一次 SendToSession，prompt 必须原样使用下面这一句（不要改写、不要附加内容）：',
            '【link 值守唤醒】请处理收件箱中的新消息；若没有新消息，无需任何操作。',
            '',
            '然后，逐个检查 SendToSession 的返回值：只有 admission 是 accepted 才算送达。',
            '如果某个会话的 admission 是 rejected（原因多为 sessionNotFound：该会话空闲太久，已被应用卸载），就对该会话调用一次 OpenSession。',
            '必须等 OpenSession 的结果返回后，再单独对该会话重发一次同样的 SendToSession，不要把这两步放在同一批调用里。',
            '重发仍被拒就跳过它，继续处理下一个。其它返回值也算未送达：不要重试，直接处理下一个。',
            '',
            '全部处理完后，用 Bash 运行下面这条命令，并把 Bash 的 timeout 设为 600000 毫秒：',
            'C:/py.exe "C:/cli.py" wake-wait --timeout 540',
            '它最多等 540 秒，本轮的总挂等预算也是 540 秒。输出非空名单：同样处理后再运行一次这条命令；',
            '输出 []：本轮预算用完，直接结束本轮。',
        ])
        self.assertEqual(wake.render_wake([{'name': 'A', 'session_id': 'sid-A'}], self.PY, self.CLI), expected)
```

Run: `python -m unittest tests.test_wake.TestTemplates.test_render_wake_golden -v`
Expected: **PASS**（这是把现状钉住的特征测试；重构之后它必须还是 PASS）

- [ ] **Step 2: 写两个失败的测试**（同一类末尾）

```python
    def test_render_wait_template(self):
        # create-then-wait：挂等段逐字模板——自包含（wake-wait → 非空名单怎么投递 → 再来一次；[] 结束本轮）
        expected = '\n'.join([
            '【link 值守】上面的操作全部完成后，进入挂等：',
            '用 Bash 运行下面这条命令，并把 Bash 的 timeout 设为 600000 毫秒：',
            'C:/py.exe "C:/cli.py" wake-wait --timeout 540',
            '它最多等 540 秒，本轮的总挂等预算也是 540 秒。输出是非空名单（JSON 数组，每项的 name 是 agent 名、'
            'session_id 是它的会话 ID）：对名单里的每个会话各调用一次 SendToSession，'
            'prompt 必须原样使用下面这一句（不要改写、不要附加内容）：',
            '【link 值守唤醒】请处理收件箱中的新消息；若没有新消息，无需任何操作。',
            '',
            '然后，逐个检查 SendToSession 的返回值：只有 admission 是 accepted 才算送达。',
            '如果某个会话的 admission 是 rejected（原因多为 sessionNotFound：该会话空闲太久，已被应用卸载），就对该会话调用一次 OpenSession。',
            '必须等 OpenSession 的结果返回后，再单独对该会话重发一次同样的 SendToSession，不要把这两步放在同一批调用里。',
            '重发仍被拒就跳过它，继续处理下一个。其它返回值也算未送达：不要重试，直接处理下一个。',
            '',
            '全部处理完后，再运行一次上面这条 wake-wait 命令。',
            '输出 []：本轮挂等结束，直接结束本轮。',
        ])
        self.assertEqual(wake.render_wait(self.PY, self.CLI), expected)

    def test_render_jobs_wait_follows_changes_only_closing_line(self):
        jobs = [{'id': 'r4', 'kind': 'archive', 'name': 'A', 'session_id': 'sid-A',
                 'harness': 'zcode'}]
        before = wake.render_jobs(jobs, self.PY, self.CLI)
        after = wake.render_jobs(jobs, self.PY, self.CLI, wait_follows=True)
        self.assertEqual(after.split('\n')[:-1], before.split('\n')[:-1])     # 只有最后一句不同
        self.assertTrue(after.endswith('全部处理完后：下面有唤醒名单就按名单下方的说明执行；'
                                       '没有名单就按下面的挂等说明执行。'))
```

- [ ] **Step 3: 跑它们，确认失败**

Run: `python -m unittest tests.test_wake.TestTemplates -v`
Expected: 两个 FAIL——`AttributeError: module 'link.wake' has no attribute 'render_wait'`、`TypeError: render_jobs() got an unexpected keyword argument 'wait_follows'`；金样与其余用例 PASS

- [ ] **Step 4: 实现**

`link/wake.py`：

1. 把 `render_wake` 里投递检查的四行抽成模块常量 `DELIVER_CHECKS`（四行文字见金样第 7～10 行，逐字），`render_wake` 改用它拼，输出不变。
2. 新增 `render_wait(py, cli) -> str`，输出逐字等于 `test_render_wait_template` 的金样：TRIGGER 那行用常量 `TRIGGER`，投递检查四行用 `DELIVER_CHECKS`，命令行是 `'%s "%s" wake-wait --timeout 540' % (py, cli)`。
3. 把 `render_jobs` 里「逐条渲染成块」的循环抽成 `_job_blocks(jobs, py, cli, store=None) -> list[tuple[str, str]]`：排序、三种 kind 的块文本、跳过规则（认不出的 kind；带 project 且注册表里查不到）、字段兜底全部原样搬过去，只是把每块连同它的 kind 一起返回。
   `render_jobs` 改为取 `_job_blocks` 的块文本渲染，原 docstring 保留并补一句：`wait_follows 为 True（后面跟着挂等段）时尾句改成指向挂等说明；默认 False，输出与从前逐字相同。` 尾句两句逐字：

```python
    lines.append(
        '全部处理完后：下面有唤醒名单就按名单下方的说明执行；没有名单就按下面的挂等说明执行。'
        if wait_follows else
        '全部处理完后：下面有唤醒名单就按名单下方的说明执行；没有名单就结束本轮。')
```

- [ ] **Step 5: 跑测试，确认通过**

Run: `python -m unittest tests.test_wake tests.test_store tests.test_e2e tests.test_cli -q`
Expected: `OK`（全量此时应为 633 tests），其中金样与 `TestRenderJobsProjects`、四段 `render_jobs` 逐字模板全过

- [ ] **Step 6: 提交**

```bash
git add link/wake.py tests/test_wake.py
git commit -m "refactor(wake): 名单段金样＋抽公共行 DELIVER_CHECKS；新增挂等段 render_wait；待办段尾句按 wait_follows 切换"
```

---

### Task 3: 挂等——见新待办立刻结束

**Files:**
- Modify: `link/wake.py`（`wait` 的循环与 docstring）、`link/cli.py`（`_cmd_wake_wait` 的 docstring，补一句）
- Test: `tests/test_wake.py`（`TestWait` 类末尾）

**Interfaces:**
- Consumes: `Store.claimable_requests(harness)`（Task 1）
- Produces: `wait` 的返回约定多一种——本部门的闸门现在就会认领的待办出现时返回 `[]`（盖巡检章）。`wake-wait` 命令的参数与输出形状不变。

- [ ] **Step 1: 写失败的测试**（加在 `TestWait` 类末尾、`test_wait_ignores_other_harness_pending_requests` 之后）

```python
    def test_wait_ends_when_own_job_arrives(self):
        # create-then-wait：挂等期间本部门的闸门现在就会认领的待办来了——立刻结束（返回 []），
        # 不等到超时；盖巡检章；请求原样留在 pending（挂等不认领待办）
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        box, clock, sleep = self._clock()

        def sleep_then_job(s):
            sleep(s)
            if box[0] >= 2 * wake.WAIT_POLL:
                self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'C'})
        self.assertEqual(wake.wait(self.store, timeout=30.0, sleep=sleep_then_job, clock=clock, sid='sess_dk'), [])
        self.assertAlmostEqual(box[0], 2 * wake.WAIT_POLL)       # 第 3 次轮询看到待办就返回，没有等满 30 秒
        self.assertEqual(self.store.doorkeeper_of('zcode')['last_patrol'], box[0])
        self.assertEqual([r['name'] for r in self.store.pending_requests()], ['C'])
        self.assertEqual(self.store.claimed_requests(), [])

    def test_wait_returns_at_once_when_own_job_already_pending(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'C'})
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock, sid='sess_dk'), [])
        self.assertEqual(box[0], 0.0)
        # 老用法（不传 sid，按 zcode 部门算）：同样立刻返回
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock), [])
        self.assertEqual(box[0], 0.0)

    def test_wait_ignores_other_harness_jobs(self):
        # 只有别部门的待办：不算，继续等到超时（不空手短路，同 test_wait_ignores_other_harness_pending_requests）
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.write_request({'kind': 'agent', 'harness': 'wb', 'name': 'W'})
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=1.0, sleep=sleep, clock=clock, sid='sess_dk'), [])
        self.assertTrue(1.0 <= box[0] <= 1.0 + wake.WAIT_POLL)
        self.assertEqual([r['name'] for r in self.store.pending_requests()], ['W'])

    def test_wait_ends_when_harness_job_arrives(self):
        # kind=harness 的建部门请求没有自己的值守，哪个部门的值守先巡到谁认领——挂等里的值守也要让路
        self.store.set_harness_doorkeeper('wb', 'sess_wb')
        self.store.write_request({'kind': 'harness', 'harness': 'chatgpt', 'token': 't'})
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=5.0, sleep=sleep, clock=clock, sid='sess_wb'), [])
        self.assertEqual(box[0], 0.0)

    def test_wait_ignores_unreadable_pending_file(self):
        # pending 里的坏文件（不是 JSON、解不成 UTF-8）读不出：不算待办，不打断挂等——与闸门认领时原地跳过同一待遇
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        (self.store.requests_dir / 'pending' / 'bad.json').write_text('不是 JSON', encoding='utf-8')
        (self.store.requests_dir / 'pending' / 'zz-bad.json').write_bytes(b'\xff\xfe\xfa garbage')
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=1.0, sleep=sleep, clock=clock, sid='sess_dk'), [])
        self.assertTrue(1.0 <= box[0] <= 1.0 + wake.WAIT_POLL)
```

- [ ] **Step 2: 跑它们，确认失败**

Run: `python -m unittest tests.test_wake.TestWait -v`
Expected: 三条 FAIL——`test_wait_ends_when_own_job_arrives`（`30.3 != 0.6`：挂等等满了 30 秒）、
`test_wait_returns_at_once_when_own_job_already_pending`、`test_wait_ends_when_harness_job_arrives`（后两条都是没立刻返回）；
两条 PASS——`test_wait_ignores_other_harness_jobs`、`test_wait_ignores_unreadable_pending_file`（现状就是不空手短路，它们钉的是「别改过头」）

- [ ] **Step 3: 实现**

`link/wake.py` 的 `wait` 循环里，认领唤醒名单的那段之后、`if clock() >= deadline:` 之前加：

```python
        if store.claimable_requests(harness):
            # 本部门的闸门现在就会认领的待办来了：结束挂等让值守收工，下一轮巡检去处理它
            stamp(harness)
            return []
```

`wait` 的 docstring 里把「空名单只属于超时、预算用完、换了值守会话三种情形，多一种的话，反复调用 wait 的循环（wake-wait 的用法）就会不睡地空转。」换成：

```
空名单只属于超时、预算用完、换了值守会话、本部门来了新的待办四种情形。前三种之外若把
「别部门的请求挂着」也算进去，反复调用 wait 的循环（wake-wait 的用法）就会不睡地空转；
第四种不会：值守一见 [] 就结束本轮，待办留给下一轮巡检的闸门认领（create-then-wait）。
待办只看不动（store.claimable_requests，判据同 claim_requests）：挂等不认领待办。
```

`link/cli.py` 的 `_cmd_wake_wait` docstring 末尾补一句：
`本部门的闸门现在就会认领的待办来了，也打印 []（create-then-wait：挂等让路，值守收工，待办留给下一轮巡检的闸门认领）。`

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m unittest tests.test_wake tests.test_store tests.test_e2e tests.test_cli -q`
Expected: `OK`（全量此时应为 638 tests）

- [ ] **Step 5: 提交**

```bash
git add link/wake.py link/cli.py tests/test_wake.py
git commit -m "feat(wake): 挂等期间本部门来了新待办立刻结束——wait 多看一眼 claimable_requests"
```

---

### Task 4: 闸门——建完 agent 就挂等

**Files:**
- Modify: `link/wake.py`（`gate` 的拼装与 docstring）
- Test: `tests/test_wake.py`（`TestGate` 类；`TestWait` 类末尾一条预算用例）

**Interfaces:**
- Consumes: `_job_blocks`、`render_jobs(..., wait_follows=)`、`render_wait`（Task 2）；`Store.update_harness_doorkeeper(harness, wait_started=ts)`（现有）
- Produces: `gate` 的新行为（见下）。Task 5 的全链路依赖它。

- [ ] **Step 1: 改一条钉着现状的断言**

`TestGate.test_gate_injects_jobs_without_form_values` 的最后一行

```python
        self.assertIsNone(self.store.doorkeeper_of('zcode')['wait_started'])    # 只有待办没有名单：不起预算
```

改成

```python
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])    # 创建 agent：与有名单同样起算预算（create-then-wait）
```

- [ ] **Step 2: 写失败的测试**（前八条加在 `TestGate` 类末尾；最后一条加在 `TestWait` 类末尾）

```python
    def test_gate_create_only_appends_wait_block(self):
        # create-then-wait：只有创建待办——起算预算；注入＝待办段（尾句指向挂等说明）＋空行＋挂等段
        rec = self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])
        self.assertEqual([r['id'] for r in self.store.claimed_requests()], [rec['id']])
        self.assertEqual(
            text,
            wake.render_jobs(self.store.claimed_requests(), self.PY, self.CLI, self.store,
                             wait_follows=True) + '\n\n' + wake.render_wait(self.PY, self.CLI))
        self.assertNotIn('没有名单就结束本轮', text)
        for form_value in ('张三', '表单里的说明', '表单能力', '表单能力的说明'):
            self.assertNotIn(form_value, text)

    def test_gate_create_with_unregistered_project_does_not_wait(self):
        # 创建待办的项目不在注册表里：整块跳过，没有 agent 会被建出来——不起预算、没有挂等段
        self.agent_request(project='没有这个项目')
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('有 0 项操作待执行', text)
        self.assertIsNone(self.store.doorkeeper_of('zcode')['wait_started'])
        self.assertNotIn('进入挂等', text)
        self.assertTrue(text.endswith('没有名单就结束本轮。'))

    def test_gate_waits_when_at_least_one_create_renders(self):
        # 一批里两条创建待办、只有一条建得出来：建出来的那条就有要叫醒的人——照旧挂等
        self.agent_request(project='没有这个项目')
        ok = self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('有 1 项操作待执行', text)
        self.assertIn('register --request %s' % ok['id'], text)
        self.assertIn('进入挂等', text)
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])

    def test_gate_archive_only_and_harness_only_do_not_wait(self):
        rec = self.store.write_request({'kind': 'archive', 'name': 'A', 'session_id': 'sid-A', 'harness': 'zcode'})
        text = self.gate(wake.PATROL_PROMPT)
        self.assertEqual(text, wake.render_jobs([rec], self.PY, self.CLI, self.store))   # 与改前逐字相同
        self.assertIsNone(self.store.doorkeeper_of('zcode')['wait_started'])
        self.store.write_request({'kind': 'harness', 'harness': 'wb', 'token': 'tok'})
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('建立部门 wb 的值守', text)
        self.assertTrue(text.endswith('没有名单就结束本轮。'))
        self.assertNotIn('进入挂等', text)
        self.assertIsNone(self.store.doorkeeper_of('zcode')['wait_started'])

    def test_gate_archive_with_create_still_waits(self):
        # 归档与创建同在一批：归档不挂等、创建挂等——有创建就挂等
        self.store.write_request({'kind': 'archive', 'name': 'B', 'session_id': 'sid-B', 'harness': 'zcode'})
        self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('（归档会话 sid-B）', text)
        self.assertIn('进入挂等', text)
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])

    def test_gate_roster_and_create_injection_unchanged(self):
        # 名单与创建待办并存：注入与改前逐字相同——先待办（原尾句）后名单，没有挂等段
        self.request_for_a()
        rec = self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertEqual(text, wake.render_jobs([rec], self.PY, self.CLI, self.store) + '\n\n'
                         + wake.render_wake([{'name': 'A', 'session_id': 'sid-A'}], self.PY, self.CLI))
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])

    def test_gate_roster_only_injection_unchanged(self):
        self.request_for_a()
        self.assertEqual(self.gate(wake.PATROL_PROMPT),
                         wake.render_wake([{'name': 'A', 'session_id': 'sid-A'}], self.PY, self.CLI))

    def test_gate_sync_block_then_jobs_then_wait(self):
        # 注册表过期：同步块在最前，待办段（尾句指向挂等）居中，挂等段最后
        self._drop_registry()
        rec = self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertEqual(text, wake.projects_sync_block(self.PY, self.CLI) + '\n\n'
                         + wake.render_jobs([rec], self.PY, self.CLI, self.store, wait_follows=True)
                         + '\n\n' + wake.render_wait(self.PY, self.CLI))
```

`TestWait` 类末尾：

```python
    def test_budget_counts_from_patrol_when_only_jobs(self):
        # create-then-wait：只有创建待办时预算也从闸门放行那一刻起算——建 agent 花了 400 秒，
        # 挂等只剩 140 秒；预算用完后再挂等，立刻返回
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'C'})
        self.assertIsInstance(wake.gate(self.store, 'sess_dk', wake.PATROL_PROMPT, 'py', 'cli', ts=1000.0), str)
        self.assertEqual(self.store.doorkeeper_of('zcode')['wait_started'], 1000.0)
        box, clock, sleep = self._clock()
        box[0] = 1400.0
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock, sid='sess_dk'), [])
        self.assertTrue(1540.0 <= box[0] <= 1540.0 + wake.WAIT_POLL)
        box[0] = 1541.0
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock, sid='sess_dk'), [])
        self.assertEqual(box[0], 1541.0)
```

- [ ] **Step 3: 跑它们，确认失败**

Run: `python -m unittest tests.test_wake.TestGate tests.test_wake.TestWait -v`
Expected: 六条 FAIL，各自第一处失败的断言是——
`test_gate_injects_jobs_without_form_values`、`test_gate_create_only_appends_wait_block`、`test_budget_counts_from_patrol_when_only_jobs`：`wait_started` 还是 `None`（`None is not None`）；
`test_gate_waits_when_at_least_one_create_renders`、`test_gate_archive_with_create_still_waits`：`'进入挂等' not found`；
`test_gate_sync_block_then_jobs_then_wait`：整段不相等（末尾少了挂等段）。
其余 PASS（`test_gate_create_with_unregistered_project_does_not_wait`、两条「逐字不变」、`test_gate_archive_only_and_harness_only_do_not_wait` 钉的是「别改过头」）

- [ ] **Step 4: 实现**

`link/wake.py` 的 `gate`，把拼装那一段换成下面的规则（`jobs`、`roster`、`ts` 都是现有变量）：

```python
    creates_agent = any(kind == 'agent' for kind, _block in _job_blocks(jobs, py, cli, store))
    guard = bool(roster) or creates_agent          # 本轮放行后值守要挂等
```

1. `parts` 的顺序不变：同步块（到期时）→ 待办段 → 名单段；待办段用 `render_jobs(jobs, py, cli, store, wait_follows=guard and not roster)`。
2. `guard` 为真就 `store.update_harness_doorkeeper(harness, wait_started=ts)`（放行即起算本轮预算，建 agent 花的时间算在内）；
   `guard` 为真且 `roster` 为空时，在 `parts` 末尾追加 `render_wait(py, cli)`。
3. `parts` 仍为空才 `Blocked`（原文案不变）。

`gate` 的 docstring 里把「名单与请求都空才拦；有名单照旧起算本轮预算（wait_started）。放行时注入先待办段（render_jobs）后名单（render_wake），两段之间空一行；只有其一就只注入那一段。」换成：

```
名单与请求都空才拦。放行后值守要挂等的两种情形都起算本轮预算（wait_started）：有名单；
或待办里有一条会被真正建出来的「创建 agent」（create-then-wait——跳过的块不算，归档与
建部门不挂等）。注入先待办段（render_jobs）后名单（render_wake），两段之间空一行；只有
其一就只注入那一段。只有创建待办、没有名单时，待办段之后再接一段挂等段（render_wait）。
```

注意：上面 docstring 第一行的原文是「名单与请求都空才拦下；」——按原文匹配，别抄漏「下」字。

- [ ] **Step 5: 跑测试，确认通过**

Run: `python -m unittest tests.test_wake tests.test_store tests.test_e2e tests.test_cli -q`
Expected: `OK`（全量此时应为 647 tests）

- [ ] **Step 6: 提交**

```bash
git add link/wake.py tests/test_wake.py
git commit -m "feat(wake): 值守代建 agent 后进入挂等——闸门起算预算并追加挂等段；归档、建部门不挂等"
```

---

### Task 5: 全链路＋文档同步

**Files:**
- Test: `tests/test_e2e.py`（文件头 `import time`、模块 docstring 补一行、新增一个类）
- Modify: `link/wake.py` 模块 docstring 首行（补「挂等见新待办让路」「建完 agent 就挂等」两个短语）

**Interfaces:**
- Consumes: Task 1～4 的全部产出；现有 `ops.request_agent(store, harness, name, desc, caps_mode, caps)`、`maybe_sweep(store, state)`、`run_once(store)`、`_CliTestBase._run(argv, sid=)`。

- [ ] **Step 1: 写全链路用例**

`tests/test_e2e.py`：`import json` 之后加 `import time`；文件头 docstring 末尾补一行
`再覆盖代建后挂等的全链（TestCreateThenWaitFlow）：创建 → 挂等内认领新 agent → 挂等期间新待办让路。`；
`if __name__ == '__main__':` 之前加：

```python
class TestCreateThenWaitFlow(_CliTestBase):
    """值守代建 agent 后进入挂等的全链（《2026-12-02-link-anything-create-then-wait-design.md》§7 的 8）：
    ① 界面写创建请求 → 闸门放行（起算预算、注入挂等段）→ 新会话自注册落库；
    ② 新 agent 空闲且有信 → router 巡检写唤醒请求 → 值守的 wake-wait 认领到它；
    ③ 挂等期间界面又提一条创建请求 → wake-wait 立刻结束（不等超时），请求原样留在 pending，
    下一轮巡检的闸门认领它。"""

    PY, CLI = 'py', 'cli'

    def test_create_then_wait_flow(self):
        store = self.store
        store.set_harness_doorkeeper('zcode', 'sess_dk')

        # ---- ① 创建链：闸门起算预算，注入带挂等段 ----
        rec = ops.request_agent(store, 'zcode', 'N', '冒烟代言人', 'auto', [])
        text = wake.gate(store, 'sess_dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIsInstance(text, str)
        self.assertIsNotNone(store.doorkeeper_of('zcode')['wait_started'])
        self.assertIn('进入挂等', text)
        rc, _, _ = self._run(['register', '--request', rec['id']], sid='sid-new')
        self.assertEqual(rc, 0)
        run_once(store)
        self.assertEqual(store.agent('N')['session_id'], 'sid-new')

        # ---- ② 新 agent 空闲且有信：巡检写唤醒请求，值守的 wake-wait 认领到它 ----
        agent = store.agent('N')
        agent['last_seen'] = now() - wake.IDLE_SECONDS - 1
        write_json(store.agents_dir / 'N.json', agent)
        store.deliver('N', {'id': 'm1', 'from': 'A', 'body': '你好', 'ts': 1.0})
        self.assertEqual(maybe_sweep(store, {'last_sweep': 0.0}), 1)
        rc, out, _ = self._run(['wake-wait', '--timeout', '3'], sid='sess_dk')
        self.assertEqual((rc, json.loads(out)), (0, [{'name': 'N', 'session_id': 'sid-new'}]))

        # ---- ③ 挂等期间又来一条创建请求：立刻结束，请求留在 pending，下一轮巡检认领 ----
        rec2 = ops.request_agent(store, 'zcode', 'M', '第二个', 'auto', [])
        started = time.monotonic()
        rc, out, _ = self._run(['wake-wait', '--timeout', '3'], sid='sess_dk')
        self.assertEqual((rc, out.strip()), (0, '[]'))
        self.assertLess(time.monotonic() - started, 1.5)         # 没有等满 3 秒
        self.assertEqual([r['id'] for r in store.pending_requests()], [rec2['id']])
        text = wake.gate(store, 'sess_dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIn('register --request %s' % rec2['id'], text)
```

- [ ] **Step 2: 跑它**

Run: `python -m unittest tests.test_e2e.TestCreateThenWaitFlow -v`
Expected: PASS（Task 1～4 已做完；它若 FAIL，说明前面某个任务没落实，回到那个任务）

- [ ] **Step 3: 文档同步**

`link/wake.py` 模块 docstring 首行现为：
`"""唤醒域的纯逻辑：巡检（sweep）、认领（claim）、挂等（wait）、闸门（gate），以及给 status 用的查询。`
把其中的「闸门（gate），以及给 status 用的查询。」换成「闸门（gate）、建完 agent 就挂等与挂等见新待办让路（create-then-wait），以及给 status 用的查询。」。只改这一处。

- [ ] **Step 4: 跑全量**

Run: `python -m unittest discover -s tests -q`
Expected: `Ran 648 tests`，`OK`

- [ ] **Step 5: 提交**

```bash
git add link/wake.py tests/test_e2e.py
git commit -m "test(e2e): 代建后挂等全链——创建→挂等内认领新 agent→新待办让路；wake 模块说明同步"
```

---

### Task 6: 真机验收（合并到 main 之后，主会话执行）

生产值守的钩子只跑主检出的代码，所以 Task 5 之后先走 `superpowers:finishing-a-development-branch`（合并方式由用户选），合并后再做这一任务。
会真的建两个一次性 agent，做完删掉。凡能自动做的由主会话做；**留给用户的只有第 6 步**（应用界面里看值守会话）。
下面的命令都在**主检出根目录**执行，数据根就是生产的 `data/`（环境变量 `LINK_DATA` 未设置）。`link` 的操作者命令（`status`、`connect` 等）
在会话里会被防线拒，所以这一任务只用 Python 调函数和读文件。

**Files:**
- Modify: `docs/superpowers/specs/2026-12-02-link-anything-create-then-wait-design.md`（「验收记录」一节）

- [ ] **Step 1: 前置核对**：`git log -1 --format=%h%d` 确认 main 已含合并提交；`ls data/requests/pending` 为空；
  `python -c "import time; from pathlib import Path; from link.store import Store; s = Store(Path('data')); d = s.doorkeeper_of('zcode'); print(s.router_alive(), d and time.time() - (d.get('last_patrol') or 0))"`
  应打印 `True` 和一个不超过 600 的秒数（router 在线、zcode 值守未失联）。任何一条不满足就停，报告用户。

- [ ] **Step 2: 验收 9 前半——建完 agent 就挂等**：写一条创建请求（名字 `guard-smoke`，manual 档、一条能力项，不带项目）：
  `python -c "from pathlib import Path; from link import ops; from link.store import Store; print(ops.request_agent(Store(Path('data')), 'zcode', 'guard-smoke', '挂等冒烟', 'manual', [{'name': '报时', 'desc': '能报时'}])['id'])"`
  然后采样 4 分钟（每 10 秒一行：时刻、`wait_started`、`last_patrol`）：

```bash
python -c "import json, time
from pathlib import Path
end = time.time() + 240
while time.time() < end:
    r = json.loads(Path('data/doorkeepers/zcode.json').read_text(encoding='utf-8'))
    print(round(time.time()), r.get('wait_started'), r.get('last_patrol')); time.sleep(10)"
```

  通过标准（两条都要）：
  1. `wait_started` 在请求写出后 70 秒内被写成新值；
  2. 用 ReadSession 读值守会话（ID 在 `data/doorkeepers/zcode.json` 的 `session_id`）最近的记录：它做完 CreateSession 之后调用了一次 `wake-wait --timeout 540` 的 Bash，
     且采样结束时这条调用还没有返回。
  另记一项观察：`last_patrol` 是否连续 2 分钟以上不再前进。不再前进说明应用把忙碌期间的巡检提示排到了这一轮之后；
  仍在前进说明应用照常投递、闸门把它们零成本拦下——两种都不影响结论，但要把看到的是哪种写进验收记录。

- [ ] **Step 3: 验收 9 后半——挂等内叫醒新 agent**：等 `guard-smoke` 空闲下来（`last_seen` 距今满 65 秒、收件箱为空）：

```bash
python -c "import json, time
from pathlib import Path
f = Path('data/agents/guard-smoke.json')
while True:
    if f.exists():
        r = json.loads(f.read_text(encoding='utf-8'))
        idle = time.time() - r['last_seen']
        if idle >= 65 and not list(Path('data/inbox/guard-smoke').glob('*.json')):
            break
    time.sleep(5)
print('guard-smoke 已空闲 %.0f 秒，收件箱为空' % idle)"
```

  往它收件箱投一条消息：
  `python -c "import time; from pathlib import Path; from link.store import Store; s = Store(Path('data')); s.deliver('guard-smoke', {'id': 'guard-smoke-m1', 'from': 'main', 'kind': 'msg', 'body': '挂等冒烟：收到请不用回复', 'ts': time.time()})"`
  然后等它的唤醒请求被认领，立刻算「请求写出 → 被认领」的秒数（要等得勤：值守把新 agent 叫醒后，它的重试状态文件会被巡检清掉）：

```bash
python -c "import json, time
from pathlib import Path
rd = lambda p: json.loads(Path(p).read_text(encoding='utf-8'))
arch = Path('data/archive/wake/guard-smoke.json')
while not arch.exists():
    time.sleep(0.5)
a = rd(arch)
st = rd('data/wakestate/guard-smoke.json')
print('请求写出 → 被认领：%.1f 秒' % (st['claimed_at'] - a['ts']))"
```

  通过标准：**不超过 5 秒**（spec §7 第 9 条）。这一步必须在前一轮挂等结束之前做完（首轮巡检后 9 分钟内）；超了就回 Step 2 重来一遍。

- [ ] **Step 4: 验收 10——挂等期间来了新待办就让路**：趁值守还挂着（上一轮挂等结束前），再写一条创建请求 `guard-smoke-3`（同 Step 2 的命令，名字换掉），
  然后等它被下一轮巡检认领：

```bash
python -c "import json, time
from pathlib import Path
start = time.time()
while True:
    for f in Path('data/requests/claimed').glob('*.json'):
        if json.loads(f.read_text(encoding='utf-8')).get('name') == 'guard-smoke-3':
            print('写出 → 被认领：%.0f 秒' % (time.time() - start)); raise SystemExit
    time.sleep(2)"
```

  通过标准：不超过 70 秒（一轮巡检以内），且随后 `data/doorkeepers/zcode.json` 的 `wait_started` 被更新成新的巡检时刻（新一轮又进入了挂等）。
  若 Step 3 结束时值守已经不在挂等，先再建一个 `guard-smoke-2` 等它进入挂等，再做这一步。

- [ ] **Step 5: 清理并记档**：对每个冒烟 agent（`guard-smoke`、`guard-smoke-3`，如有 `guard-smoke-2`）逐个执行
  `python -c "from pathlib import Path; from link import ops; from link.store import Store; print(ops.delete_agent(Store(Path('data')), 'guard-smoke'))"`（名字逐个替换）。
  等 2 分钟后确认 `data/agents/` 里没有 `guard-smoke*`、`data/requests/pending/` 为空。把 Step 2 的采样序列与那项观察、Step 3 与 Step 4 测得的秒数、
  ReadSession 看到的 `wake-wait` 调用，写进 spec 的「验收记录」。

- [ ] **Step 6: 留给用户（界面才能看）**：在应用里打开值守会话，看它建完 agent 之后确实运行了 `wake-wait --timeout 540` 那条命令并停在那里等；
  用户回报后把结论补进「验收记录」。

---

## 对 spec 的执行期裁定（写计划时新增，可推翻）

1. **跳过规则只写一处**：`render_jobs` 的逐条渲染抽成 `_job_blocks`，闸门用它的返回值判断「有没有会被真正建出来的创建 agent」——spec §3.1 那条「整块被跳过的不算」靠同一份代码成立，不另抄一遍规则。
2. **待办段尾句**用关键字参数 `wait_follows` 切换；名单与待办并存、只有待归档或建部门时，输出与从前逐字相同。
3. **只读判据的读法**：`claimable_requests` 走 `pending_requests()` 的宽容读（坏文件跳过）；`claim_requests` 为了改名多一层严格读。两者只在「读得出、却认领不走」的文件上有差别，即 spec §5 已记的那条残留。
4. **挂等段的 `[]` 文案**写成「本轮挂等结束」，因为 `[]` 现在也可能是因为来了新待办；名单段那句「本轮预算用完」一个字没动（真机验证过的文本不碰）。
5. **`kind = harness` 的建部门请求也会结束挂等**：闸门对它本来就是「谁先巡到谁认领」，判据相同才不会出现「挂着的时候建部门要等 9 分钟」。
6. 计划里的全部用例与改动已在仓库外的一次性副本上实跑过一遍（629 → 648 全绿）；副本已删，不进任何分支。
