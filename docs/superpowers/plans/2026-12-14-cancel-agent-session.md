# 「取消创建 agent 后，已建出来的会话自动归档」实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 取消一条「创建 agent」的请求后，这次创建已经（或稍后）建出来的那个 ZCode 会话一定被归档——不依赖新会话的模型跑得动，也不误伤已注册的会话与手敲错编号的人。

**Architecture:** 三处协作，全部复用既有通道（`kind='archive'` 请求 → 值守调 `SetSessionArchived` → `request-done` 销账，与删 agent 同一条）：① 新会话的预登记标记 `preagents/<会话>.json` 补记请求编号；② 取消那一刻按编号扫标记，命中就写归档请求；③ 新会话自己认死（开场白钩子看到请求已不在就自归档并拦下这一轮；`register --request` 发现请求没了也同样收尾）。界面侧把「添加成员」表单的「取消」改成真取消（提交在途时点它＝建好就收回）。

**Tech Stack:** Python 3.12 标准库 + `unittest`（本机没有 pytest）；页面是手写 HTML／JS，无框架、无构建、无 node。

**Spec:** docs/superpowers/specs/2026-12-14-cancel-agent-session-design.md（与本计划一起进分支；动手前先读它的「约束」与「改动」两节）

**代码块的标注**：每个代码块首行写着「文件＋怎么办」——`新建`、`原文`＋紧跟着的`改成`、`追加`（接在指定位置）。

## Global Constraints

- **测试命令**（都在工作树根目录执行；PATH 上排第一的 python 是 conda 的，一律用 Python312 全路径）：单模块 `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli -v`（照各任务换模块名）；全量 `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest discover -s tests -t .`。
- **基线**：`main@1b41580`（＝当前工作树 HEAD）全量 `Ran 1084 tests`，其中 1 条**既有 flake**：`tests.test_transfer_channel.TestFileServerStreaming.test_add_file_streams_from_disk_and_counts_progress`（满负载下偶发短读 `progress.done 262000 != 262144`；单独重跑 3/3 全过，实跑记录见下）。它不是本计划引入的——看到它红先单独重跑确认，别去改它。除此之外全绿。（2026-12-14 实跑：`-m unittest discover -s tests -t .` → `Ran 1084 tests in 308.412s` ＋ 这一条 FAILED。）
- **分支与工作树**：工作树 `C:\Users\kang\.zcode\worktrees\a841\link_anything`（当前是 detached HEAD，已在本计划的基点上），本计划开工第一件事是 `git switch -c cancel-archive`。**主检出 `C:\Users\kang\Documents\project\link_anything` 是 router／托盘／界面的活代码——不要在主检出改任何文件。**
- **提交说明**照仓库惯例 `类型(范围)：中文一句话`；每个任务一两个提交；**不推送**（推不推 origin 由用户定）。
- **不动的东西**：`link/wake.py`（归档待办的注入文案早就有，`_job_blocks` 的 archive 分支一行不改）、`link/flows.py`、`link/sync.py`、`link/router.py`、`link/dept.py`、协议版本。建 harness／建群两张表单的「取消」行为一个字不改（建 harness 的取消归它自己的流程对话框管）。
- **新函数不算改既有行**：本计划往既有模块里加的是函数与一个常量搬家和一处 import，不触发「改过半就整体重写」。
- **mock 的断言**：在 `with … as x:` 块内断言，或把 mock 接住出块后再断言。
- **中文标点**：正文与注释用全角「，」；代码里的字符串文案照本计划逐字抄。
- **计划代码逐字照抄**：跑不过先停下报裁定，不要自己改测试（与历期同规矩）。
- **会话防线**：实现者在 zcode 会话里跑 link 操作者命令会被防线拒绝（退出 2）——本计划只跑 `unittest`，不跑任何操作者命令。

## Review Focus

1. **开场白里编号后面紧跟中文逗号**（manual 版是 `register --request <编号>，注册完成后…`）：编号不能被截成「编号＋，注册完成后…」——正则的字符类只能是编号自己的字母表（`test_marker_records_the_request_id_from_the_manual_opening_prompt` 钉着）。
2. **已注册的会话与手敲错编号的人绝不被自归档**：`register --request` 找不到请求时要同时看住「本会话还没注册」与「身上有新鲜标记」两条（`test_register_with_a_dead_rid_in_a_registered_session_writes_nothing`／`test_register_with_a_dead_rid_and_no_marker_writes_nothing` 钉着）。
3. **注册成功后标记必须留着**：autoperm 的第二段判据要盖住「开场白 → router 把记录落库」这个窗口，删早了新 agent 的下一步调用（RenameSession）就没人放行（`test_register_keeps_its_marker` 钉着）。
4. **归档请求的部门要跟原请求一致**：对面部门的成员被取消时，归档不能落到本机的 zcode 值守手里（`test_cancel_with_a_created_session_writes_the_archive_request` 钉着）；自归档那两条路无从知道部门，只能靠 `write_request` 的缺省 `zcode`——那是本机的部门（生产里 `HARNESS_TYPES` 只有 `zcode`），这条假设写在 Task 3 的接口里。
5. **表单「取消」不在途时什么都不发**：不能把「关对话框」升级成「删掉别人还没提交的东西」（`test_agent_form_cancel_outside_submit_only_closes_the_dialog` 钉着）。

---

## 开始之前（开工准备，不单独成任务）

1. 把工作树切到分支：`git -C "C:\Users\kang\.zcode\worktrees\a841\link_anything" switch -c cancel-archive`（当前 detached HEAD 在 `1b41580`＝`main` 尖上）。
2. 把 spec 与本计划提交进分支：`git add docs/superpowers/specs/2026-12-14-cancel-agent-session-design.md docs/superpowers/plans/2026-12-14-cancel-agent-session.md` ＋ `git commit -m "docs(cancel)：取消创建 agent 后已建会话自动归档的设计与实施计划"`。
3. 跑一遍全量确认基线：预期 `Ran 1084 tests`，形状同上一条（1084 条里唯一那条 `test_transfer_channel` 的 flake 可能红——单独重跑它确认是偶发即可）。数字对不上先停下报告。

---

### Task 1: 预登记标记带上请求编号

**Files:**
- Modify: `link/cli.py:41`（常量区）、`link/cli.py:152-179`（`_write_marker`／`_pre_register`，并在其上加 `_request_in_prompt`）
- Test: `tests/test_cli.py`（`TestCliHookPreToolUse`，在第 694 行的用例之后追加）

**Interfaces:**
- Consumes: 既有的 `valid_key`、`write_json`、`read_text_retry`、`_preagents_dir()`、`MARKER_TTL`（本任务不动它）。
- Produces（Task 2、Task 3 依赖）：
  - `_REQUEST_IN_PROMPT`：`re.compile(r'register\s+--request\s+([A-Za-z0-9_-]+)')`——**字符类只能是编号自己的字母表**，不然 manual 版开场白里跟着的「，注册完成后…」会被一起吞进来。
  - `_request_in_prompt(prompt) -> str | None`：prompt 不是字符串、没命中、或命中的编号过不了 `valid_key` 都给 `None`。
  - `_write_marker(sid, request=None)`：签名变了（多一个可选参数），旧调用（`doorkeeper-leave`）不传它，行为不变。

- [ ] **Step 1: 写失败测试**——`tests/test_cli.py`：在 `TestCliHookPreToolUse` 的 `test_user_prompt_submit_marker_prefix_exact` 之后追加：

```python
# tests/test_cli.py　追加（TestCliHookPreToolUse 类内）
    def test_marker_records_the_request_id_from_the_manual_opening_prompt(self):
        # manual 版开场白整句：编号后面紧跟「，注册完成后…」——编号要恰好是那一串
        rid = '1797230280396-4b7e6b83'
        self._hook('UserPromptSubmit', {'session_id': 'sess_new',
                   'prompt': '你是 link_anything 的 agent。用 Bash 运行 "py" "cli" register --request %s，'
                             '注册完成后按 register 输出里「建议：」开头的那一行调用 RenameSession 工具'
                             '改本会话标题，然后结束本轮，不要做别的。' % rid})
        rec = read_json(self.tmp / 'preagents' / 'sess_new.json')
        self.assertEqual(rec['request'], rid)

    def test_marker_records_the_request_id_from_the_auto_opening_prompt(self):
        # auto 版：编号后面是「。」，同样只取编号
        rid = '1797230280396-4b7e6b83'
        self._hook('UserPromptSubmit', {'session_id': 'sess_auto',
                   'prompt': '你是 link_anything 的 agent。先用 Bash 运行 "py" "cli" register --request %s。' % rid})
        self.assertEqual(read_json(self.tmp / 'preagents' / 'sess_auto.json')['request'], rid)

    def test_marker_without_a_request_id_has_no_request_field(self):
        # 值守版开场白（没有 register --request）：标记照写，但不带 request 字段
        self._hook('UserPromptSubmit', {'session_id': 'sess_dk',
                   'prompt': '你是 link_anything 的值守会话。照注入里的待办执行。'})
        self.assertNotIn('request', read_json(self.tmp / 'preagents' / 'sess_dk.json'))
```

（`read_json` 本模块没导入——文件头第 21 行是 `from link.ported import now, replace_retry, write_json`，先把它改成 `from link.ported import now, read_json, replace_retry, write_json`。）

- [ ] **Step 2: 跑测试确认失败**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli.TestCliHookPreToolUse -v`
Expected: 三个新用例 FAIL（`KeyError: 'request'`）

- [ ] **Step 3: 实现**——`link/cli.py`：

```python
# link/cli.py　原文（第 41 行那颗常量下面就是开场白前缀区）
MARKER_TTL = 600.0          # 预登记标记有效期（秒）：兜新会话从开场白到注册落库的窗口
OPENING_AGENT_PREFIX = '你是 link_anything 的 agent。'            # manual/auto 两版共用
```
```python
# link/cli.py　改成（在 OPENING_HARNESS_MARK 那一行之后追加这颗正则）
OPENING_HARNESS_MARK = '部门的守护会话。'                        # harness 版首句必含（旧版「值守会话」不再算）
# 开场白里的请求编号（manual/auto 两版都有 `register --request <编号>`）：字符类只能是编号自己的
# 字母表——manual 版编号后面紧跟「，注册完成后…」，\S+ 会把后半句一起吞进来
_REQUEST_IN_PROMPT = re.compile(r'register\s+--request\s+([A-Za-z0-9_-]+)')
```

```python
# link/cli.py　在 _preagents_dir 之后追加（读开场白里的编号）
def _request_in_prompt(prompt):
    """开场白里的创建请求编号（manual/auto 两版都带 `register --request <编号>`，长度与
    字母表同 new_id 的编号）：prompt 不是字符串、没命中、编号过不了 valid_key 都给 None。"""
    if not isinstance(prompt, str):
        return None
    m = _REQUEST_IN_PROMPT.search(prompt)
    rid = m.group(1) if m else None
    return rid if isinstance(rid, str) and valid_key(rid) else None
```

```python
# link/cli.py　原文（_write_marker 这四行的头与尾）
def _write_marker(sid):
    """写预登记标记 preagents/<sid>.json＝{"ts": now()}；写前 glob 懒清理过期的标记。
    读不出的标记先留着（读不出≠过期）；删除撞上占用则留给下次写时再清。"""
    d = _preagents_dir()
    d.mkdir(parents=True, exist_ok=True)
    ts = now()
    for f in list(d.glob('*.json')):
        try:
            rec = json.loads(read_text_retry(f))
            old = rec.get('ts') if isinstance(rec, dict) else None
        except (OSError, ValueError):
            continue
        if not isinstance(old, (int, float)) or ts - old > MARKER_TTL:
            try:
                f.unlink()
            except OSError:
                pass
    write_json(d / (sid + '.json'), {'ts': ts})
```
```python
# link/cli.py　改成（只在末尾多一个字段，其余逐字不动）
    ...
    rec = {'ts': ts}
    if isinstance(request, str) and valid_key(request):
        rec['request'] = request     # 这次创建对应的请求编号：取消那条请求时按它找回本会话
    write_json(d / (sid + '.json'), rec)
```
签名同时改成 `def _write_marker(sid, request=None):`，文档字符串补一句：
`request（可选）＝这次创建对应的请求编号（ops.cancel_request 按它扫回本会话）；取不到或不合法的只写 ts——值守版/harness 版开场白没有它。`

```python
# link/cli.py　原文（_pre_register 的最后两行）
    sid = _hook_sid(payload)
    if valid_key(sid):          # 文件名拼自会话 ID：不合法的不写
        _write_marker(sid)
```
```python
# link/cli.py　改成
    sid = _hook_sid(payload)
    if valid_key(sid):          # 文件名拼自会话 ID：不合法的不写
        _write_marker(sid, _request_in_prompt(payload.get('prompt')))
```

- [ ] **Step 4: 跑测试确认通过**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli -v` → 全绿（含 `doorkeeper-leave` 那几条写标记的用例：不传 request 仍是 `{'ts': …}`）。

- [ ] **Step 5: 提交**

```bash
git add link/cli.py tests/test_cli.py
git commit -m "feat(cancel)：预登记标记补记创建请求编号"
```

---

### Task 2: 取消那一刻扫标记，把会话交给值守归档

**Files:**
- Modify: `link/store.py`（`MARKER_TTL` 搬家到常量区、`Store` 的请求目录那一节加两个方法）
- Modify: `link/cli.py:41`（改成从 store import）、`link/ops.py`（`cancel_request` 加在 `delete_agent` 之前）、`link/ui.py:1235-1255`（`_request_cancel`）
- Modify: `link/static/contacts.js:339-352`（`requestAction` 的回执提示）
- Test: `tests/test_store.py`（`TestRequests` 追加）、`tests/test_ops.py`（新类 `TestCancelRequest`）、`tests/test_ui.py`（`_ServerTest.test_request_cancel_route` 扩写）

**Interfaces:**
- Produces（Task 3、4、5 依赖）：
  - `link.store.MARKER_TTL = 600.0`（同一颗常量换住处；`cli.py` 里 `from link.store import …` 一并导入它，`cli.MARKER_TTL` 这个名字继续可用）
  - `Store.preagent_sessions(self, rid: str) -> list[str]`（按会话 ID 排序、去重；只认新鲜的标记）
  - `Store.drop_preagent_marker(self, sid: str) -> None`（删不掉不抛）
  - `ops.cancel_request(store, rid) -> dict | None`：`None`＝没有这条请求（调用方回 404）；否则 `{'id': rid, 'archived_session': sid | None}`
- Consumes: 既有 `store.request_any`、`store.cancel_request`、`store.write_request`、`ops.delete_agent` 里那条 archive 请求的字段形状（`{'kind','session_id','name','harness','machine'}`）。

- [ ] **Step 1: 写失败测试——`tests/test_store.py`（`TestRequests` 类内追加）**

```python
# tests/test_store.py　追加（TestRequests 类内）
    def test_preagent_sessions_finds_fresh_markers_by_request(self):
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / 'sess-a.json', {'ts': now(), 'request': 'r1'})
        write_json(d / 'sess-b.json', {'ts': now(), 'request': 'r2'})       # 别的请求
        write_json(d / 'sess-c.json', {'ts': now()})                        # 没编号（值守版）
        write_json(d / 'sess-d.json', {'ts': now() - 700, 'request': 'r1'})  # 过期
        (d / 'sess-bad.json').write_text('不是 JSON', encoding='utf-8')      # 手改坏
        self.assertEqual(self.store.preagent_sessions('r1'), ['sess-a'])
        self.assertEqual(self.store.preagent_sessions('r2'), ['sess-b'])
        self.assertEqual(self.store.preagent_sessions('nope'), [])

    def test_preagent_sessions_is_sorted_and_deduped(self):
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / 'sess-b.json', {'ts': now(), 'request': 'r1'})
        write_json(d / 'sess-a.json', {'ts': now(), 'request': 'r1'})
        write_json(d / 'sess-c.json', {'ts': now(), 'request': 'r1'})
        self.assertEqual(self.store.preagent_sessions('r1'), ['sess-a', 'sess-b', 'sess-c'])

    def test_drop_preagent_marker_is_silent_when_missing(self):
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / 'sess-a.json', {'ts': now(), 'request': 'r1'})
        self.store.drop_preagent_marker('sess-a')
        self.assertFalse((d / 'sess-a.json').exists())
        self.store.drop_preagent_marker('sess-a')        # 再删一次不抛
        self.store.drop_preagent_marker('../../etc/passwd')   # 非法会话 ID：不拼路径、不抛
```

- [ ] **Step 2: 跑测试确认失败**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_store.TestRequests -v`
Expected: 三个用例 FAIL（`AttributeError: 'Store' object has no attribute 'preagent_sessions'`）

- [ ] **Step 3: 实现 `link/store.py`**——`MARKER_TTL` 挪到 `DEFAULT_HARNESS` 那一带的常量区（值仍是 `600.0`，注释原样搬过去并补一句它给谁用），`Store` 的请求目录小节（`request_any` 之前）加两个方法：

```python
# link/store.py　原文（DEFAULT_HARNESS 那一段）
DEFAULT_HARNESS = 'zcode'
```
```python
# link/store.py　改成（把 cli.py 那颗常量搬过来，注释补一句它的读者）
DEFAULT_HARNESS = 'zcode'
# 预登记标记（preagents/<会话>.json）的有效期（秒）：兜新会话从开场白到注册落库的窗口，
# 也是"这份标记还算不算数"的判据（原在 cli.py；preagent_sessions 要用，搬到这里一份）
MARKER_TTL = 600.0
```

```python
# link/cli.py　原文（第 23 行的 import 与第 41 行的常量）
from link.store import DEFAULT_HARNESS, Store
...
MARKER_TTL = 600.0          # 预登记标记有效期（秒）：兜新会话从开场白到注册落库的窗口
```
```python
# link/cli.py　改成（常量搬去 store，这里只留 import——cli.MARKER_TTL 这个名字继续可用）
from link.store import DEFAULT_HARNESS, MARKER_TTL, Store
...
（第 41 行那颗 MARKER_TTL 整行删掉）
```

```python
# link/store.py　追加（放在 request 小节里，request_any 之前）
    def preagent_sessions(self, rid: str) -> list[str]:
        """预登记标记里指着这条请求的会话 ID（按会话 ID 排序、去重）：扫 preagents/*.json，
        取 request == rid 且新鲜的（MARKER_TTL 内）那些。读不出、手改坏、过期的跳过；rid 不合法
        给空表（不拿去拼路径）。过期的不认是有意的：既有的标记随时会被 _write_marker 懒清理删掉，
        而"会话建出来十几分钟才被取消"的窗口极窄——宁可不动作，也不据一份陈迹去归档别人的会话。"""
        if not isinstance(rid, str) or not valid_key(rid):
            return []
        d = self.root / 'preagents'
        if not d.is_dir():
            return []
        ts = now()
        sids = set()
        for f in d.glob('*.json'):
            try:
                rec = json.loads(read_text_retry(f))
            except (OSError, ValueError):
                continue                      # 读不出、手改坏
            if not isinstance(rec, dict) or rec.get('request') != rid:
                continue
            seen = rec.get('ts')
            if not isinstance(seen, (int, float)) or ts - seen > MARKER_TTL:
                continue                      # 过期（或没有可用的时间戳）
            sid = f.stem
            if valid_key(sid):
                sids.add(sid)
        return sorted(sids)

    def drop_preagent_marker(self, sid: str) -> None:
        """删掉某个会话的预登记标记（会话已被判定为死胡同、或已在取消那一刻交给值守归档）：
        没有这个文件、被别的进程占着都静默——与 _write_marker 的懒清理同一个纪律。"""
        if not isinstance(sid, str) or not valid_key(sid):
            return
        try:
            (self.root / 'preagents' / (sid + '.json')).unlink()
        except (FileNotFoundError, PermissionError):
            pass
```

- [ ] **Step 4: 跑测试确认通过**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_store -v` → 全绿。

- [ ] **Step 5: 写失败测试——`tests/test_ops.py`（新类，插在 `TestDeleteAgent` 之前）**

```python
# tests/test_ops.py　追加（新类，放在 TestDeleteAgent 之前）
class TestCancelRequest(_NamesFileTest):
    """ops.cancel_request：删请求，并把这次创建已经建出来的会话交给值守归档。"""

    def _marker(self, sid, rid, ts=None):
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / (sid + '.json'), {'ts': now() if ts is None else ts, 'request': rid})

    def test_cancel_with_a_created_session_writes_the_archive_request(self):
        rec = self.store.write_request({'kind': 'agent', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                        'name': 'newkid', 'desc': '', 'caps_mode': 'manual', 'caps': []})
        self._marker('sess-new', rec['id'])
        out = ops.cancel_request(self.store, rec['id'])
        self.assertEqual(out, {'id': rec['id'], 'archived_session': 'sess-new'})
        self.assertIsNone(self.store.request_any(rec['id']))          # 原请求删了
        [areq] = self.store.pending_requests()                        # 归档请求刚写进 pending
        self.assertEqual((areq['kind'], areq['session_id'], areq['machine'], areq['harness']),
                         ('archive', 'sess-new', 'OFFICE-PC', 'zcode'))   # 部门跟原请求一致
        self.assertFalse((self.store.root / 'preagents' / 'sess-new.json').exists())   # 标记也收了

    def test_cancel_without_a_session_only_deletes_the_request(self):
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'newkid'})
        self.assertEqual(ops.cancel_request(self.store, rec['id']),
                         {'id': rec['id'], 'archived_session': None})
        self.assertEqual(self.store.pending_requests(), [])

    def test_cancel_a_stale_marker_only_deletes_the_request(self):
        # 过期的标记不据以动别人的会话（宁可不动作）
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'newkid'})
        self._marker('sess-old', rec['id'], ts=now() - 700)
        self.assertEqual(ops.cancel_request(self.store, rec['id'])['archived_session'], None)
        self.assertTrue((self.store.root / 'preagents' / 'sess-old.json').exists())

    def test_cancel_an_archive_request_just_deletes_it(self):
        # 别的 kind（归档请求、建 harness 的请求）行为与 store.cancel_request 逐字相同
        rec = self.store.write_request({'kind': 'archive', 'session_id': 'sess-x', 'harness': 'zcode'})
        self.assertEqual(ops.cancel_request(self.store, rec['id'])['archived_session'], None)
        self.assertEqual(self.store.pending_requests(), [])

    def test_cancel_a_missing_request_is_none(self):
        self.assertIsNone(ops.cancel_request(self.store, 'nope'))
        self.assertIsNone(ops.cancel_request(self.store, 5))
```

（这一批用例全都用 `self.store`：本类沿用 `_NamesFileTest` 的临时数据根；归档请求是新写进 **pending** 的——本任务不认领、不搬目录。）

- [ ] **Step 6: 跑测试确认失败**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_ops.TestCancelRequest -v`
Expected: FAIL（`AttributeError: module 'link.ops' has no attribute 'cancel_request'`）

- [ ] **Step 7: 实现 `link/ops.py`**（放在 `delete_agent` 之前，紧挨着「界面的写请求、建群与删除」这一节）：

```python
# link/ops.py　追加
def cancel_request(store, rid) -> dict | None:
    """取消一条请求（界面横带那行的「取消」）：删请求，并把这次创建已经建出来的 ZCode 会话
    交给值守归档。返回 {'id': rid, 'archived_session': sid|None}；没有这条请求（编号不合法、
    pending/claimed 里都没有、被别的进程占着删不掉）返回 None，调用方按 404 处理。

    kind='agent' 且本地有新鲜的预登记标记指着本编号时：先只读地找出那些会话，删请求，再逐条写
    kind=archive 的请求（带原请求的 name/harness/machine——归档要交给同一个部门的值守）并删标记。
    顺序是先删请求、后写归档：反过来会在"写归档请求失败/被占"时留下一条假归档（请求还活着，
    值守照样会建出 agent）。真被占着导致 cancel 没成时，归档请求一个字都不写。
    别的 kind（archive／建 harness 的请求）与没有标记的：只删请求，行为与 store.cancel_request 相同。"""
    rid_ok = isinstance(rid, str)
    rec = store.request_any(rid) if rid_ok else None
    sids = []
    if isinstance(rec, dict) and rec.get('kind') == 'agent':
        sids = store.preagent_sessions(rid)
    if not store.cancel_request(rid):
        return None
    for sid in sids:
        store.write_request({'kind': 'archive', 'session_id': sid, 'name': rec.get('name'),
                             'harness': rec.get('harness'), 'machine': rec.get('machine')})
        store.drop_preagent_marker(sid)
    return {'id': rid, 'archived_session': sids[0] if sids else None}
```

- [ ] **Step 8: 跑测试确认通过**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_ops -v` → 全绿。

- [ ] **Step 9: 写失败测试——`tests/test_ui.py`**：把 `_ServerTest.test_request_cancel_route` 扩写成（既有三小段照旧，末尾追加三小段）：

```python
# tests/test_ui.py　追加（_ServerTest.test_request_cancel_route 末尾；前面三段原文不动）
        # 已经建出来的会话：取消时顺手写一条归档请求，回执里带会话 ID
        third = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': '王五'})
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / 'sess-new.json', {'ts': now(), 'request': third['id']})
        self.assertEqual(self._write('/api/request/cancel', {'id': third['id']}),
                         (200, {'ok': True, 'archived': 'sess-new'}))
        [areq] = self.store.pending_requests()
        self.assertEqual((areq['kind'], areq['session_id']), ('archive', 'sess-new'))
        # 没有建出来的会话：回执里 archived 是 None
        fourth = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': '赵六'})
        self.assertEqual(self._write('/api/request/cancel', {'id': fourth['id']}),
                         (200, {'ok': True, 'archived': None}))
```

（`now`／`write_json` 若该模块没导入，照文件头既有的 import 补上。）

- [ ] **Step 10: 实现 `link/ui.py`**——`_request_cancel` 换成走 ops：

```python
# link/ui.py　原文（_request_cancel 的文档字符串与两处调用）
    def _request_cancel(self) -> None:
        """POST /api/request/cancel：取消一条进行中的请求（store.cancel_request：pending、claimed 里各找
        一遍，删到哪个都算取消成功），200 回 {'ok': True}。请求体 {id}；编号不是字符串的按没有这条请求回
        404（不拿去拼路径），两处都没有也回 404 '没有这个请求'。没有 ops 包装，处理函数直接调 store。"""
        ...
        try:
            done = isinstance(req['id'], str) and self.server.store.cancel_request(req['id'])
        except Exception as e:  # noqa: BLE001  接任何异常，同六条写接口的其余五条（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        if not done:
            self._json(404, {'error': '没有这个请求'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True})
```
```python
# link/ui.py　改成
    def _request_cancel(self) -> None:
        """POST /api/request/cancel：取消一条进行中的请求（ops.cancel_request：删请求，并把这次创建
        已经建出来的 ZCode 会话写成一条归档请求交给值守），200 回 {'ok': True, 'archived': 会话 ID 或
        None}。请求体 {id}；编号不是字符串的按没有这条请求回 404（不拿去拼路径），pending/claimed 里都
        没有也回 404 '没有这个请求'。"""
        ...
        try:
            res = ops.cancel_request(self.server.store, req['id']) if isinstance(req['id'], str) else None
        except Exception as e:  # noqa: BLE001  接任何异常，同六条写接口的其余五条（不枚举异常类型）
            self.server.report_state_error(e)
            self._json(500, {'error': '处理失败，稍后重试'})
            return
        if res is None:
            self._json(404, {'error': '没有这个请求'})
            return
        self.server.last_state_error = None   # 成功：同一个错下次再出现要重新打
        self._json(200, {'ok': True, 'archived': res['archived_session']})
```

- [ ] **Step 11: 实现界面的回执提示**——`link/static/contacts.js`：

```javascript
// link/static/contacts.js　原文（requestAction 的回执那一行）
    const res = await post(path, { id: id });
    if (!res.ok) setNotice(res.data && res.data.error ? res.data.error : '没成功，稍后再试');
    poll();
```
```javascript
// link/static/contacts.js　改成（取消时若顺手归档了会话，多提示一句）
    const res = await post(path, { id: id });
    if (!res.ok) setNotice(res.data && res.data.error ? res.data.error : '没成功，稍后再试');
    else if (res.data && res.data.archived) setNotice('已取消：它的会话已交给值守归档');
    poll();
```

- [ ] **Step 12: 跑测试确认通过**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_ui tests.test_store tests.test_ops -v` → 全绿。

- [ ] **Step 13: 提交**

```bash
git add link/store.py link/cli.py link/ops.py link/ui.py link/static/contacts.js tests/test_store.py tests/test_ops.py tests/test_ui.py
git commit -m "feat(cancel)：取消创建请求时把已建出来的会话交给值守归档"
```

---

### Task 3: 新会话自己认死（钩子路 + register 路）

**Files:**
- Modify: `link/cli.py`（`_auto_allow` 抽 `_fresh_marker`、加 `_drop_marker`／`_archive_self`、`_pre_register` 加死胡同分支、`hook()` 接住它的返回值、`_register_from_request` 的查无请求分支）
- Test: `tests/test_cli.py`（`TestCliHookPreToolUse` 追加；`TestCliAgent` 追加）

**Interfaces:**
- Produces：
  - `_fresh_marker(sid) -> bool`（本会话身上的标记在且新鲜；读不出/过期/没有都 False）——`_auto_allow` 第二段改调它，行为逐字不变。
  - `_drop_marker(sid) -> None`
  - `_archive_self(store, sid, require_marker=True) -> bool`：写一条自归档请求（`{'kind': 'archive', 'session_id': sid}`，`write_request` 补 `machine='local'`、`harness` 缺省 `zcode`——**假设**：新会话一定和建它的值守同机，而同机的本地部门就是 `zcode`（生产里 `HARNESS_TYPES` 只有 `zcode`；测试若用别的部门名，自归档会落到 zcode 部门的值守手里）。三种情况返回 False：本会话已注册、`require_marker` 时没有新鲜标记、`sid` 不合法。
  - `_pre_register(payload) -> None | wake.Blocked`（签名不变，返回值多了 Blocked 一种）
- Consumes: Task 1 的 `_request_in_prompt`；Task 2 的 `store.preagent_sessions`／`drop_preagent_marker`／`MARKER_TTL`。

- [ ] **Step 1: 写失败测试——`tests/test_cli.py`（`TestCliHookPreToolUse` 追加）**

```python
# tests/test_cli.py　追加（TestCliHookPreToolUse 类内）
    _OPENING = '你是 link_anything 的 agent。用 Bash 运行 "py" "cli" register --request %s，' \
               '注册完成后结束本轮，不要做别的。'

    def test_opening_prompt_of_a_dead_creation_archives_the_session_and_blocks(self):
        # 请求已被取消（pending/claimed 都没有）→ 不写标记、写一条归档请求、拦下这一轮
        verdict = self._hook('UserPromptSubmit', {'session_id': 'sess_dead',
                                                 'prompt': self._OPENING % 'r-gone'})
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertEqual(self._marker_files(), [])                      # 不写标记
        [areq] = self.store.pending_requests()
        self.assertEqual((areq['kind'], areq['session_id'], areq['machine']), ('archive', 'sess_dead', 'local'))

    def test_opening_prompt_of_a_live_creation_writes_the_marker(self):
        # 请求还在（pending）→ 照旧写标记、放行（闸门不认、注入照走）
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'newkid'})
        verdict = self._hook('UserPromptSubmit', {'session_id': 'sess_live', 'prompt': self._OPENING % rec['id']})
        self.assertIsNone(verdict)
        self.assertEqual(self._marker_files(), ['sess_live.json'])
        self.assertEqual(self.store.pending_requests(), [rec])          # 请求没动

    def test_opening_prompt_of_a_creation_claimed_by_the_doorkeeper_writes_the_marker(self):
        # 值守已认领（claimed）也算还在：这是正常创建的主路径
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'newkid'})
        self.store.claim_requests('zcode')
        self.assertIsNone(self._hook('UserPromptSubmit', {'session_id': 'sess_live', 'prompt': self._OPENING % rec['id']}))
        self.assertEqual(self._marker_files(), ['sess_live.json'])

    def test_opening_prompt_of_a_dead_creation_never_archives_a_registered_session(self):
        # 已注册的会话绝不被归档（保险：同编号已有别的会话注册完，或有人手改过标记）
        d = self.tmp / 'preagents'
        write_json(d / 'sess_reg.json', {'ts': now(), 'request': 'r-gone'})
        self.store.register('a1', 'sess_reg', 'local', 'd')
        self.assertIsNone(self._hook('UserPromptSubmit', {'session_id': 'sess_reg', 'prompt': self._OPENING % 'r-gone'}))
        self.assertEqual(self.store.pending_requests(), [])

    def test_doorkeeper_opening_prompt_is_untouched(self):
        # 值守版开场白没有编号：永远不判死、照旧写标记
        self.assertIsNone(self._hook('UserPromptSubmit', {'session_id': 'sess_dk',
                                                          'prompt': '你是 link_anything 的值守会话。照注入执行。'}))
        self.assertEqual(self._marker_files(), ['sess_dk.json'])
```

- [ ] **Step 2: 跑测试确认失败**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli.TestCliHookPreToolUse -v`
Expected: 新用例里"死胡同"那两条 FAIL（返回 None、没写归档请求）；其余 PASS。

- [ ] **Step 3: 实现 `link/cli.py`**——抽 `_fresh_marker` 并接上死胡同分支：

```python
# link/cli.py　原文（_auto_allow 的第三段）
    try:
        rec = json.loads(read_text_retry(_preagents_dir() / (sid + '.json')))
    except (OSError, ValueError):
        return False
    ts = rec.get('ts') if isinstance(rec, dict) else None
    return isinstance(ts, (int, float)) and now() - ts <= MARKER_TTL
```
```python
# link/cli.py　改成
    return _fresh_marker(sid)


def _fresh_marker(sid):
    """本会话身上那份预登记标记在且新鲜（MARKER_TTL 内）：没有、读不出/手改坏、过期都 False。"""
    try:
        rec = json.loads(read_text_retry(_preagents_dir() / (sid + '.json')))
    except (OSError, ValueError):
        return False
    ts = rec.get('ts') if isinstance(rec, dict) else None
    return isinstance(ts, (int, float)) and now() - ts <= MARKER_TTL


def _drop_marker(sid):
    """删掉本会话的预登记标记（本会话已被判定为死胡同）：删不掉不抛，与 _write_marker 的懒清理同纪律。"""
    try:
        (_preagents_dir() / (sid + '.json')).unlink()
    except OSError:
        pass


def _archive_self(store, sid, require_marker=True):
    """把本会话交给值守归档：写一条 kind=archive 的请求。归档请求不带 harness——新会话无从知道
    自己该算哪个部门（请求已经不在了），靠 write_request 的缺省：machine='local'、harness 缺省
    zcode。新会话一定和建它的值守同机，而同机的本地部门就是 zcode（HARNESS_TYPES 只有它）。
    返回 True＝写了；三种情况返回 False、一个字都不写：本会话已经注册（绝不动有身份的会话）、
    require_marker 时身上没有新鲜标记（不是 CreateSession 建出来的会话，别误伤手敲命令的人）、
    session_id 不合法。"""
    if not valid_key(sid) or store.agent_by_session(sid) is not None:
        return False
    if require_marker and not _fresh_marker(sid):
        return False
    store.write_request({'kind': 'archive', 'session_id': sid})
    return True
```

```python
# link/cli.py　原文（_pre_register 全身）
def _pre_register(payload):
    """UserPromptSubmit 的独立副作用：prompt 命中四版固定开场白 → 写预登记标记。
    开场白不撞巡检前缀也不撞触发语，与闸门/注入互不相干；出错由调用方吞掉。"""
    if not _is_opening_prompt(payload.get('prompt')):
        return
    sid = _hook_sid(payload)
    if valid_key(sid):          # 文件名拼自会话 ID：不合法的不写
        _write_marker(sid, _request_in_prompt(payload.get('prompt')))
```
```python
# link/cli.py　改成
def _pre_register(payload):
    """UserPromptSubmit 的独立副作用：prompt 命中四版固定开场白 → 写预登记标记。
    开场白不撞巡检前缀也不撞触发语，与闸门/注入互不相干；出错由调用方吞掉。
    agent 版开场白还多一步"这次创建还算数吗"：请求编号在 pending/claimed 里都找不到（被取消，
    或同编号已有别的会话注册完）＝本会话是死胡同——不写标记，写一条自归档请求，返回 wake.Blocked
    由调用方拦下这一轮（模型不白跑）。开场白本身是"本会话刚被 CreateSession 建出来"的证据，
    同 autoperm 第二段取的是同一个信物。"""
    prompt = payload.get('prompt')
    if not _is_opening_prompt(prompt):
        return None
    sid = _hook_sid(payload)
    if not valid_key(sid):      # 文件名拼自会话 ID：不合法的不写、不判
        return None
    rid = _request_in_prompt(prompt)
    if rid is not None:
        store = _store()
        if store.request_any(rid) is None:          # 请求不在了：本会话是死胡同
            if _archive_self(store, sid, require_marker=False):
                _drop_marker(sid)                   # 上一次投递留下的标记一起收掉
                return wake.Blocked('[link] 这次创建已被取消：本会话已交给值守归档，本轮拦下。')
            return None                             # 已注册的会话不归档：放行判定走它已注册那一支
    _write_marker(sid, rid)
    return None
```

```python
# link/cli.py　原文（hook 里 UserPromptSubmit 的副作用前两行）
    if event == 'UserPromptSubmit':
        # autoperm：固定开场白 → 预登记标记。独立副作用，放在闸门与会话早退之前：
        # 开场白不撞闸门/触发语，现有行为零改动，只是多一个写文件的副作用
        try:
            _pre_register(payload)
        except Exception:  # noqa: BLE001  写不了标记不影响下面的闸门与注入
            _log_error(event)
```
```python
# link/cli.py　改成
    if event == 'UserPromptSubmit':
        # autoperm：固定开场白 → 预登记标记。独立副作用，放在闸门与会话早退之前：
        # 开场白不撞闸门/触发语；唯一例外是"死胡同会话"（创建请求已被取消）——那时返回 Blocked，
        # 拦下这一轮，下面的闸门与注入都不必再走
        try:
            verdict = _pre_register(payload)
        except Exception:  # noqa: BLE001  写不了标记不影响下面的闸门与注入
            _log_error(event)
        else:
            if isinstance(verdict, wake.Blocked):
                return verdict
```

- [ ] **Step 4: 跑测试确认通过**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli.TestCliHookPreToolUse tests.test_cli.TestCliHookGate -v` → 全绿（`TestCliHookGate` 钉的是闸门与注入，不该被这一改动到）。

- [ ] **Step 5: 写失败测试——`tests/test_cli.py`（`TestCliAgent` 追加）**

```python
# tests/test_cli.py　追加（TestCliAgent 类内）
    def _marker(self, sid, rid='r-gone', ts=None):
        d = self.tmp / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / (sid + '.json'), {'ts': now() if ts is None else ts, 'request': rid})

    def test_register_with_a_dead_rid_archives_the_session(self):
        # 请求被取消（查无此请求）＋本会话是 CreateSession 建出来的（有新鲜标记）＋还没注册
        # → 自己写归档请求、删掉标记、退出 0
        self._marker('sess-new')
        rc, out, _err = self._run(['register', '--request', 'r-gone'], sid='sess-new')
        self.assertEqual(rc, 0)
        self.assertIn('这条创建已被取消', out)
        [areq] = self.store.pending_requests()
        self.assertEqual((areq['kind'], areq['session_id']), ('archive', 'sess-new'))
        self.assertFalse((self.tmp / 'preagents' / 'sess-new.json').exists())   # 标记也收了

    def test_register_with_a_dead_rid_and_no_marker_writes_nothing(self):
        # 没有标记（手敲错编号）：维持今天的行为——报错、退出 1、什么都不写
        rc, _out, err = self._run(['register', '--request', 'r-gone'], sid='sess-manual')
        self.assertEqual(rc, 1)
        self.assertIn('没有这个待创建请求', err)
        self.assertEqual(self.store.pending_requests(), [])

    def test_register_with_a_dead_rid_in_a_registered_session_writes_nothing(self):
        # 已注册的会话绝不被归档
        self._marker('sess-reg')
        self.store.register('a1', 'sess-reg', 'local', 'd')
        rc, _out, err = self._run(['register', '--request', 'r-gone'], sid='sess-reg')
        self.assertEqual(rc, 1)
        self.assertIn('没有这个待创建请求', err)
        self.assertEqual(self.store.pending_requests(), [])

    def test_register_keeps_its_marker(self):
        # 注册成功后标记要留着：autoperm 第二段判据得盖住"开场白 → router 落库"这个窗口
        self._marker('sess-live', rid='r1')
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'newkid'})
        self.store.claim_requests('zcode')
        rc, _out, _err = self._run(['register', '--request', rec['id']], sid='sess-live')
        self.assertEqual(rc, 0)
        self.assertTrue((self.tmp / 'preagents' / 'sess-live.json').exists())

    def test_register_a_stale_marker_does_not_archive(self):
        # 过期的标记不算"本会话是建出来的"：报错、退出 1（宁可不动作）
        self._marker('sess-old', ts=now() - 700)
        rc, _out, err = self._run(['register', '--request', 'r-gone'], sid='sess-old')
        self.assertEqual(rc, 1)
        self.assertIn('没有这个待创建请求', err)
        self.assertEqual(self.store.pending_requests(), [])
```

- [ ] **Step 6: 实现 `_register_from_request`**——`link/cli.py`：

```python
# link/cli.py　原文（_register_from_request 的前三行）
    rec = store.request(rid)
    if rec is None or rec.get('kind') != 'agent':
        print('错误：没有这个待创建请求', file=sys.stderr)
        return 1
```
```python
# link/cli.py　改成
    rec = store.request(rid)
    if rec is None or rec.get('kind') != 'agent':
        # 请求不在了：被取消（或同编号已由别的会话注册完）。本会话若是被 CreateSession 建出来的
        # （身上有新鲜标记）、且还没注册，就自己写归档请求收尾；手敲错编号的人一个字都不写，
        # 维持今天的报错退出。标记在这里删掉：本会话已经是死胡同，不必再被 autoperm 放行。
        if _archive_self(store, sid):
            _drop_marker(sid)
            print('这条创建已被取消：本会话已交给值守归档（归档由值守下一轮巡检执行）。')
            return 0
        print('错误：没有这个待创建请求', file=sys.stderr)
        return 1
```

- [ ] **Step 7: 跑测试确认通过**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_cli -v` → 全绿。

- [ ] **Step 8: 提交**

```bash
git add link/cli.py tests/test_cli.py
git commit -m "feat(cancel)：死胡同的新会话自己交给值守归档"
```

---

### Task 4: 添加成员表单的「取消」变成真取消

**Files:**
- Modify: `link/static/forms.js`（`buildForm`／`sendForm`／`openAgentForm`）
- Test: `tests/test_ui_page.py`（`TestHarnessView` 追加三条）

**Interfaces:**
- Produces：`buildForm(...)` 的返回值多一个 `cancel`（取消按钮元素）；`sendForm(path, body, parts, cancelPath)` 多一个可选参数（给了它才有"在途取消＝建好就收回"）。
- Consumes：Task 2 的 `/api/request/cancel` 回执（`{'ok', 'archived'}`）。

- [ ] **Step 1: 写失败测试**——`tests/test_ui_page.py`：在 `test_agent_form_uses_department_projects_and_machine` 之后追加：

```python
# tests/test_ui_page.py　追加（TestHarnessView 类内）
    def test_agent_form_cancel_while_submit_is_in_flight_recalls_the_request(self):
        # 提交在途时点「取消」＝建好就收回：请求从盘上消失、弹层关掉、提示一句
        self.seed_local()
        self.open_ui()
        self.watch_fetches()
        self.js("document.querySelectorAll('.harness-head .dept-add')[0].click()")
        self.wait("!document.getElementById('modal').hidden")
        self.js("(() => { const real = window.post; window.post = (p, b) => "
                "new Promise((ok) => setTimeout(() => ok(real(p, b)), 400)); return 0; })()")
        self.type_text(0, 'newkid')
        self.click('#modal .btn.primary')
        self.click_modal_button('取消')                 # 这一下落在 POST 在途里
        self.wait("document.getElementById('modal').hidden")
        self.wait("window.__fetches.filter((p) => p === '/api/request/cancel').length === 1")
        self.assertEqual(self.store.pending_requests(), [])            # 收回去了
        self.assertTrue(self.js("document.getElementById('notice').textContent"
                                ".includes('已取消')"))

    def test_agent_form_cancel_outside_submit_only_closes_the_dialog(self):
        # 不在途时点「取消」：只关弹层，既不发建请求也不取消任何东西
        self.seed_local()
        self.open_ui()
        self.watch_fetches()
        self.js("document.querySelectorAll('.harness-head .dept-add')[0].click()")
        self.wait("!document.getElementById('modal').hidden")
        self.click_modal_button('取消')
        self.wait("document.getElementById('modal').hidden")
        self.assertEqual(self.fetch_hits('/api/agent/create'), 0)
        self.assertEqual(self.fetch_hits('/api/request/cancel'), 0)

    def test_strip_cancel_archives_the_session_it_already_created(self):
        # 横带的取消：会话已经建出来（请求编号写在预登记标记里）→ 通的是一条「归档会话」
        self.seed_local()
        rec = self.store.write_request({'kind': 'agent', 'machine': 'local', 'harness': 'zcode',
                                        'name': 'newkid', 'desc': '', 'caps_mode': 'manual', 'caps': []})
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / 'sess-new.json', {'ts': now(), 'request': rec['id']})
        self.open_ui()
        self.watch_fetches()
        self.wait("document.querySelectorAll('#ops-rows .op-req').length === 1")
        self.js("[...document.querySelectorAll('#ops-rows .op-btn')]"
                ".find((b) => b.textContent === '取消').click()")
        self.wait("document.querySelectorAll('#ops-rows .op-kind').length === 1"
                  " && document.querySelector('#ops-rows .op-kind').textContent === '归档会话'")
        self.assertEqual(self.fetch_hits('/api/request/cancel'), 1)
        [areq] = self.store.pending_requests()
        self.assertEqual((areq['kind'], areq['session_id']), ('archive', 'sess-new'))
```

- [ ] **Step 2: 跑测试确认失败**（`test_ui_page` 需要无头 Chrome；类在 Chrome 缺席时整类跳过，跳过时**必须报告**，不许当成通过）

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_ui_page.TestHarnessView -v`
Expected: 前两条里"在途取消"FAIL（`/api/request/cancel` 一次都没发）、第三条 FAIL（横带上没有「归档会话」行）。

- [ ] **Step 3: 实现 `link/static/forms.js`**：

```javascript
// link/static/forms.js　追加（closeModal 定义之前：模块级意图标记）
// 提交在途时点「取消」＝建好就收回：sendForm 收到这个意图后，POST 回来就把刚建出来的请求取消掉
let cancelAfterSend = false;
```

```javascript
// link/static/forms.js　原文（closeModal 的最后一行）
  document.removeEventListener('keydown', onModalKey);
}
```
```javascript
// link/static/forms.js　改成（关弹层时把收回的意图一起作废）
  document.removeEventListener('keydown', onModalKey);
  cancelAfterSend = false;      // 弹层一关，收回的意图跟着作废
}
```

```javascript
// link/static/forms.js　原文（buildForm 的最后一行）
  return { form, error, submit };
}
```
```javascript
// link/static/forms.js　改成（把取消按钮也交出去：只有「添加成员」那张表单要用它做在途收回）
  return { form, error, submit, cancel };
}
```

```javascript
// link/static/forms.js　原文（sendForm 全身）
function sendForm(path, body, parts) {
  if (modalBusy) return;
  modalBusy = true;
  parts.submit.disabled = true;
  parts.error.hidden = true;
  post(path, body).then((res) => {
    modalBusy = false;
    parts.submit.disabled = false;
    if (res.ok) {
      closeModal();
      poll();
    } else {
      formError(parts, res.data && res.data.error ? res.data.error : '提交失败，稍后再试');
    }
  });
}
```
```javascript
// link/static/forms.js　改成
// cancelPath（可选）＝"提交在途时点取消"要打的那个接口：给了它，那条请求建出来之后立刻取消掉
function sendForm(path, body, parts, cancelPath) {
  if (modalBusy) return;
  modalBusy = true;
  cancelAfterSend = false;                 // 每次提交都从"没打算收回"开始
  parts.submit.disabled = true;
  parts.error.hidden = true;
  post(path, body).then((res) => {
    modalBusy = false;
    parts.submit.disabled = false;
    if (res.ok) {
      const rid = res.data && res.data.id;
      const recalled = cancelAfterSend && cancelPath && rid;
      closeModal();
      poll();
      if (recalled) recallCreated(cancelPath, rid);     // 建好了才谈得上收回
    } else {
      // 提交没成，收回也无从谈起：意图与按钮都还原
      cancelAfterSend = false;
      parts.cancel.disabled = false;
      parts.cancel.textContent = '取消';
      formError(parts, res.data && res.data.error ? res.data.error : '提交失败，稍后再试');
    }
  });
}

// 收回刚建出来的请求：成败都提示一句、都刷一轮快照（同横带的 requestAction：请求的去向以快照为准）
function recallCreated(path, id) {
  post(path, { id: id }).then((res) => {
    if (res.ok) setNotice('已取消：它的会话已交给值守归档');
    else setNotice(res.data && res.data.error ? res.data.error : '没收回成，稍后在横带上取消');
    poll();
  });
}
```

```javascript
// link/static/forms.js　原文（openAgentForm 的提交那一段）
    sendForm('/api/agent/create',
             { harness: d.harness, machine: d.machine_id, name: name, desc: descInput.value,
               project: projectInput.value, caps_mode: capsMode, caps: caps },
             parts);
  }
```
```javascript
// link/static/forms.js　改成
    sendForm('/api/agent/create',
             { harness: d.harness, machine: d.machine_id, name: name, desc: descInput.value,
               project: projectInput.value, caps_mode: capsMode, caps: caps },
             parts, '/api/request/cancel');
  }
  // 提交在途时「取消」关不掉弹层（closeModal 被 modalBusy 挡着），改成"建好就收回"：
  // 点一下就地变成「正在收回…」，POST 回来 sendForm 自己按这个意图取消那条请求
  parts.cancel.addEventListener('click', () => {
    if (!modalBusy) return;        // 不在途：那一刻还没有请求可撤，走原来的监听（closeModal）
    cancelAfterSend = true;
    parts.cancel.disabled = true;
    parts.cancel.textContent = '正在收回…';
  });
```

- [ ] **Step 4: 跑测试确认通过**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_ui_page -v` → 全绿（`TestHarnessView` 里既有的表单、进度对话框、取消流程用例一条都不能变红）。

- [ ] **Step 5: 提交**

```bash
git add link/static/forms.js tests/test_ui_page.py
git commit -m "feat(cancel)：添加成员表单在途取消＝把刚建的请求收回"
```

---

### Task 5: 端到端验收链

**Files:**
- Test: `tests/test_e2e.py`（新类，放在 `TestUi3AcceptanceFlow` 之后）

**Interfaces:**
- Consumes: Task 1 的标记字段、Task 2 的 `ops.cancel_request`、Task 3 的钩子死胡同分支；`TestUi3AcceptanceFlow` 的 `PY, CLI` 与 `_CliTestBase` 的 `_run`／`_hook`。

- [ ] **Step 1: 写测试**（本任务就是验收，测试即交付物）：

```python
# tests/test_e2e.py　追加（新类，放在 TestUi3AcceptanceFlow 之后）
class TestCancelCreationFlow(_CliTestBase):
    """取消创建 agent 的两条时间线（设计文档的场景）：取消在先、会话后到；取消在后、会话已在。
    全程走真件：ops.request_agent 写请求、wake.gate 以值守身份认领并注入、cli.hook 模拟新会话的
    UserPromptSubmit、request-done 模拟值守归档后销账。"""

    PY, CLI = 'py', 'cli'

    def setUp(self):
        super().setUp()
        self.store.set_harness_doorkeeper('zcode', 'sid-dk')

    def _opening_prompt(self, rid):
        """值守贴给新会话的开场白（真件：wake._agent_prompt），参数走类上的 dummy 路径。"""
        return wake._agent_prompt(rid, self.PY, self.CLI, 'manual')

    def test_cancel_first_then_the_session_arrives(self):
        rec = ops.request_agent(self.store, 'zcode', 'newkid', '', 'manual', [])
        text = wake.gate(self.store, 'sid-dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIn('register --request %s' % rec['id'], text)      # 值守被交代去建
        # 取消（会话还没建出来）：只删请求，不留归档请求
        self.assertEqual(ops.cancel_request(self.store, rec['id']),
                         {'id': rec['id'], 'archived_session': None})
        self.assertEqual(self.store.pending_requests() + self.store.claimed_requests(), [])
        # 值守那一轮已经在飞：会话这才被 CreateSession 建出来，开场白到了
        verdict = self._hook('UserPromptSubmit', {'session_id': 'sess-new',
                                                  'prompt': self._opening_prompt(rec['id'])})
        self.assertIsInstance(verdict, wake.Blocked)                  # 拦下这一轮：模型不白跑
        [areq] = self.store.pending_requests()
        self.assertEqual((areq['kind'], areq['session_id']), ('archive', 'sess-new'))
        # 下一轮巡检：值守被交代去归档它，销账后请求清空
        text2 = wake.gate(self.store, 'sid-dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIn('SetSessionArchived', text2)
        self.assertIn('sess-new', text2)
        rc, _out, _err = self._run(['request-done', areq['id']], sid='sid-dk')
        self.assertEqual(rc, 0)
        self.assertEqual(self.store.claimed_requests(), [])

    def test_cancel_after_the_session_arrived(self):
        rec = ops.request_agent(self.store, 'zcode', 'newkid', '', 'manual', [])
        self.store.claim_requests('zcode')
        self.assertIsNone(self._hook('UserPromptSubmit', {'session_id': 'sess-new',
                                                          'prompt': self._opening_prompt(rec['id'])}))
        self.assertTrue((self.store.root / 'preagents' / 'sess-new.json').is_file())   # 标记写了
        # 取消：标记指着本编号 → 顺手写归档请求、删标记
        self.assertEqual(ops.cancel_request(self.store, rec['id'])['archived_session'], 'sess-new')
        [areq] = self.store.pending_requests()
        self.assertEqual((areq['kind'], areq['session_id'], areq['harness']),
                         ('archive', 'sess-new', 'zcode'))
        self.assertFalse((self.store.root / 'preagents' / 'sess-new.json').exists())
        text = wake.gate(self.store, 'sid-dk', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIn('sess-new', text)
```

- [ ] **Step 2: 跑测试**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest tests.test_e2e.TestCancelCreationFlow -v`
Expected: PASS（两条；若红，先看是 Task 1–3 的哪一处与设计不符，不要改测试）。

- [ ] **Step 3: 跑全量回归**

Run: `"C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe" -m unittest discover -s tests -t .`
Expected: `Ran 1110 tests`（1084 基线 ＋ 本计划新增 26 条：Task 1 三条、Task 2 八条、Task 3 十条、Task 4 三条、Task 5 两条），唯一可能红的是那条既有 flake（`test_transfer_channel` 的流式进度短读——单独重跑确认即可）。无 Chrome 时 `test_ui_page` 整类跳过（跳过仍计进 Ran 的数里）——报告中要写清跳过的条数。

- [ ] **Step 4: 提交**

```bash
git add tests/test_e2e.py
git commit -m "test(cancel)：取消创建 agent 的两条时间线端到端"
```

---

## 收尾（不单独成任务）

1. 全量回归绿、`git log --oneline` 每个任务一两个提交、工作区内没有临时脚本残留。
2. 把结果与「剩余事项」写进 spec 的末尾（真机验收怎么做：在界面建一个 agent、在横带上取消它，看那个会话进归档、横带上短暂出现「归档会话」行），与历期惯例相同。
3. **不推送**；`link install`（把钩子与 agent 命令换成本分支这份）由用户定——本计划只动仓库这份，装好的那份要等 install 才生效。
