# link_anything 可视化界面第四期（项目归属与会话标识）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> Task 1（spike 收口）与 Task 10（真机冒烟）必须由**主会话**亲自执行（要点批准/收结果/归档会话、CreateSession 等；子智能体没有）；派发执行时跳过这两个任务，留给主会话跑。其余任务可派发。
> 用户全局规则：往一个文件里**新增**函数不触发"修改超 50% 重写"规则——本计划对 store.py/wake.py/cli.py/ops.py/ui.py/router.py 全是增量改动，不要整体重写这些文件。

**Goal:** agent 增加所属项目（部门→项目→agent，真工作在选定项目里）＋新 agent 会话标题自动改成 `<name>@link`；项目清单由值守从 ListProjects 同步进 `data/projects.json`。

**Architecture:** 数据面新增 `data/projects.json`（值守经 `projects-add`/`projects-commit` 两条 CLI 写，失败安全）；创建链路加一维（表单下拉 → 请求 `project` 字段 → 注入带注册表换出的 project 对象 → 会话建在选定项目 → `register --request` 落进 agent 记录 → 通讯录按项目分组）；注册链路加一步（新 agent 按 register 输出的建议行自调 RenameSession）。router 的路由行为零改动。

**Tech Stack:** Python 3.13 标准库，单文件 HTML/CSS/JS 页面，unittest＋pytest。无新依赖。

**Spec:** `docs/superpowers/specs/2026-12-01-link-anything-ui-4-design.md`（已批准，2026-12-01）。计划按它立论；执行者同时读 spec 与本计划。

## Global Constraints

- 纯标准库，不新增任何依赖；页面单文件、无外部资源（CSP 不放开新来源）。
- 界面 http 只监听 127.0.0.1；令牌只存内存；POST 防线照抄现状：Host → 路径白名单 → 令牌 → `_read_body` → 固定错误正文；**验令牌之前不读请求体**；排空机制不动。
- **MAX_BODY 维持 8192**：project 至多约 100 字节，余量足够（spec §7）。
- 名字/部门/说明/能力校验照第三期原样（valid_key、≤80、不含 `__`、不叫 link、说明 ≤500、能力 ≤20 条等）。
- **注入模板只含受控值**：请求编号、部门名、令牌、会话 ID、PY/CLI 路径，本期新增**注册表换出的 project_id/source_server_id/kind**；项目标题、名字、说明、能力这些表单值一个字不进 prompt（spec §5.9）。
- 既有 388 测试＋121 子测试全绿不回归；每个任务结束时全量 `python -m pytest tests/ -q` 通过再提交。
- 提交信息中文、`feat(ui4):`/`test(ui4):`/`docs(ui4):` 前缀；一个任务一个提交。
- 页面中文排版：列举换行左对齐，中文语境用全角逗号"，"。
- 新 POST 的错误正文仍是固定一句 JSON，不带请求里的内容；原因经 `report_state_error` 留终端一行。
- 执行环境：Windows＋Git Bash；worktree a38e 当前 HEAD＝main@de861bb，执行前 `git switch -c ui-4`。
- 生产数据 `data/`（主检出 `C:/Users/kang/Documents/project/link_anything/data`）只读不写；测试一律 `tempfile`＋`LINK_DATA`。

## Review Focus

（spec 隐含、但各任务测试最容易漏的五类输入；每行已钉到所属任务。）

1. **项目名不在注册表**（手填绕过、或项目此后被删）→ 请求直接拒、已认领的块整段跳过，绝不建错项目——Task 5 `test_request_agent_rejects_unknown_project`＋Task 6 `test_render_jobs_skips_agent_when_project_missing_from_registry`。
2. **值守同步没跑成**（抄错被校验拒、commit 没执行）→ 正本保持旧值、暂存作废，退避窗内不再重复注入（失败不空烧值守），过窗重试——Task 2 `test_projects_commit_empty_rejects`＋`test_projects_staging_stale_resets`＋Task 4 `test_gate_sync_backoff_blocks_second_round`。
3. **注册表文件读不出/写一半**（手改、磁盘半写）→ `projects()` 当空集：快照不崩、请求照常被拒、gate 视为过期去同步——Task 2 `test_projects_tolerant_read`。
4. **旧请求/旧记录没有 project 字段**（非字符串、缺字段的手改文件）→ 走默认档渲染、通讯录归"默认"组，不崩——Task 6 `test_render_jobs_agent_without_project_keeps_default_line`＋Task 5 `test_snapshot_agent_project_none_when_absent`。
5. **表单值借改名通道进 prompt** → 模板只引用「建议：」开头的那一行，名字永远只从 CLI 输出走——Task 7 `test_agent_prompt_rename_step_without_form_values`。

---

### Task 1: Spike 收口——新会话自改名定谳（主会话执行）

**Files:**
- Modify（只补记录）: `docs/superpowers/specs/2026-12-01-link-anything-ui-4-design.md`（§5.6 主/备、§9 结果各补几行）

**Interfaces:**
- Consumes: 已建好的 spike 会话（changan 项目，停在 build 模式隐形批准上）
- Produces: 一个事实（新会话能否自调 RenameSession 改自己），决定 Task 7 模板照主路径还是改备选

- [ ] **Step 1: 提醒操作者批准 spike 会话**

spike 会话标题以「这是一次 link 的功能验证」开头，第一次 Bash 挂在隐形批准上：请操作者打开该会话点一次允许。

- [ ] **Step 2: 收结果并记录**

`ReadSession` 读它最后一条回复：RenameSession 成功 → spec §9 记「自改名可行（2026-12-01 实测）」，§5.6 定主路径；报错 → 记报错原文，按 §5.6 备选 A（值守代改）写裁定，并在下面"执行期裁定"里补一条。同时把 §9 观察项（侧边栏归"任务"还是 changan）问操作者并记录。

- [ ] **Step 3: 归档 spike 会话并提交 spec 记录**

`SetSessionArchived(archived=true)`；`docs(ui4): spike 收口——自改名结果补记`。

---

### Task 2: store——项目注册表数据面

**Files:**
- Modify: `link/store.py`（`__init__` 三个路径属性：projects.json／projects.staging.json／projects.attempt.json；注册表一节新函数）
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `write_json`/`read_json`/`replace_retry`/`locked`（store.py 已有）
- Produces（后续任务按这些名字用）:
  - 常量 `PROJECTS_STALE = 3600.0`、`PROJECTS_SYNC_RETRY = 600.0`、`PROJECTS_STAGING_FRESH = 600.0`、`PROJECTS_TITLE_MAX = 80`
  - `Store.projects() -> list[dict]`（宽容读：文件缺/读不出/不是对象 → `[]`；条目不是字典的跳过）
  - `Store.project_by_title(title) -> dict | None`
  - `Store.projects_stale(ts=None) -> bool`（正本缺失或 mtime 距 ts 超过 `PROJECTS_STALE`）
  - `Store.should_sync_projects(ts=None) -> bool`（过期**且**距上次尝试超过 `PROJECTS_SYNC_RETRY` 才 True；True 的同时把尝试时间写进 `projects.attempt.json`〔root 锁＋原子换〕——全局标记＝退避＋同一时刻只有一个部门在同步）
  - `Store.projects_add(entry: str) -> str`（成功/跳过都返回中文消息；格式或校验不过抛 `ValueError`）
  - `Store.projects_commit() -> str`（暂存空或含非法条目抛 `ValueError`；成功返回消息并删暂存）

- [ ] **Step 1: 写失败测试**

新类 `class TestProjects(unittest.TestCase)`（setUp 照 `TestStore`：临时目录建 `self.store`）。条目格式＝`"标题=projectId=sourceServerId"`，**从右侧按 `=` 切两刀**（rsplit('=', 2)，标题可含 `=`）。校验：标题非空、≤`PROJECTS_TITLE_MAX`、无 `\n`/`\r`；projectId 严格 UUID（36 位且 8-4-4-4-12 布局）；source_server_id 必须恰为 `"local"`，否则**跳过**（返回「已跳过远端项目 X」）不算错误。暂存 `projects.staging.json`：同标题后写覆盖先写；暂存 mtime 距今超过 `PROJECTS_STAGING_FRESH` 视为上轮残留、作废重建。commit：暂存全部合法且非空 → 组 `{"synced_at": now(), "projects": [...]}` 写临时文件后 `replace_retry` 换 `projects.json`，删暂存。

```python
UUID1 = '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2'
UUID2 = 'dcba5422-c725-477f-a536-d5c489df5b84'

def test_projects_add_and_commit_roundtrip(self):
    self.assertNotEqual(self.store.projects_add('link_anything=%s=local' % UUID1), '')
    self.assertNotEqual(self.store.projects_add('changan=%s=local' % UUID2), '')
    self.store.projects_commit()
    self.assertEqual(self.store.projects(), [
        {'title': 'link_anything', 'project_id': UUID1, 'source_server_id': 'local'},
        {'title': 'changan', 'project_id': UUID2, 'source_server_id': 'local'}])
    self.assertEqual(self.store.project_by_title('changan')['project_id'], UUID2)
    self.assertFalse(self.store.projects_stale())

def test_projects_add_rsplit_keeps_equals_in_title(self):
    self.store.projects_add('a=b=%s=local' % UUID1)
    self.store.projects_commit()
    self.assertEqual(self.store.projects()[0]['title'], 'a=b')

def test_projects_add_skips_remote(self):
    msg = self.store.projects_add('171开发机=%s=remote:server:x' % UUID1)
    self.assertIn('已跳过远端项目', msg)
    with self.assertRaises(ValueError):
        self.store.projects_commit()   # 暂存空：不换正本

def test_projects_add_rejects_bad_entries(self):
    for bad in ('', 'x', 'x=not-a-uuid=local', 'x' * 81 + '=%s=local' % UUID1,
                'x\ny=%s=local' % UUID1):
        with self.assertRaises(ValueError):
            self.store.projects_add(bad)

def test_projects_add_dedupe_last_wins(self):
    self.store.projects_add('a=%s=local' % UUID1)
    self.store.projects_add('a=%s=local' % UUID2)
    self.store.projects_commit()
    self.assertEqual(self.store.projects(),
                     [{'title': 'a', 'project_id': UUID2, 'source_server_id': 'local'}])

def test_projects_staging_stale_resets(self):
    self.store.projects_add('a=%s=local' % UUID1)
    st = self.store.root / 'projects.staging.json'
    old = time.time() - 700
    os.utime(st, (old, old))          # 暂存拨回 700 秒前：上轮残留
    self.store.projects_add('b=%s=local' % UUID2)
    self.store.projects_commit()
    self.assertEqual([p['title'] for p in self.store.projects()], ['b'])

def test_projects_commit_empty_rejects(self):
    with self.assertRaises(ValueError):
        self.store.projects_commit()
    self.assertEqual(self.store.projects(), [])

def test_projects_tolerant_read(self):
    (self.store.root / 'projects.json').write_text('{bad', encoding='utf-8')
    self.assertEqual(self.store.projects(), [])
    self.assertTrue(self.store.projects_stale())
    self.assertIsNone(self.store.project_by_title('x'))

def test_should_sync_projects_backoff(self):
    self.assertTrue(self.store.should_sync_projects())    # 无正本、无标记：要同步，并写下标记
    self.assertFalse(self.store.should_sync_projects())   # 退避窗内：不再注入（值守失败也不空烧）
    old = time.time() - 700
    os.utime(self.store.root / 'projects.attempt.json', (old, old))
    self.assertTrue(self.store.should_sync_projects())    # 过了退避窗：再试

def test_should_sync_false_when_fresh(self):
    self.store.projects_add('a=%s=local' % UUID1)
    self.store.projects_commit()
    self.assertFalse(self.store.should_sync_projects())   # 正本新鲜：不同步
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_store.py -q -k projects`
Expected: FAIL（`projects_add` 不存在）

- [ ] **Step 3: 实现 `link/store.py` 注册表一节**

`__init__` 加 `self.projects_path = self.root / 'projects.json'`、`self.projects_staging_path = self.root / 'projects.staging.json'`、`self.projects_attempt_path = self.root / 'projects.attempt.json'`（都不建目录）。写与换正本、写尝试标记持 `locked(self.root)`；正本换用「写 `projects.json.tmp` → `replace_retry`」。宽容读照 `doorkeeper_of` 一族的样子。UUID 判定用一个模块级 `_UUID_RE = re.compile(r'\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z')`。`should_sync_projects`＝`projects_stale` 且（标记缺失或 mtime 距 ts 超过 `PROJECTS_SYNC_RETRY`）；返回 True 前把 `{"ts": ts}` 原子写进标记。

- [ ] **Step 4: 跑测试确认通过＋全量**

Run: `python -m pytest tests/test_store.py -q -k projects && python -m pytest tests/ -q`
Expected: 全 PASS

- [ ] **Step 5: Commit**

`feat(ui4): 项目注册表数据面——projects/staging、add/commit、过期与宽容读`

---

### Task 3: cli——projects-add / projects-commit 命令

**Files:**
- Modify: `link/cli.py`（parser 加两子命令；两个 `_cmd_`）
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 2 的 `Store.projects_add/commit`（消息字符串；`ValueError`＝拒绝）
- Produces: 子命令 `projects-add <entry>`、`projects-commit`（任何会话可跑，不 `require_session`——不涉身份）

- [ ] **Step 1: 写失败测试**

新类 `class TestCliProjects(_CliTestBase)`（`self._run(argv, sid=None)` 返回 `(rc, out, err)`）：

```python
UUID1 = '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2'

def test_projects_add_and_commit(self):
    rc, out, _err = self._run(['projects-add', 't=%s=local' % UUID1])
    self.assertEqual(rc, 0)
    self.assertNotIn('已跳过', out)
    rc, out, _err = self._run(['projects-commit'])
    self.assertEqual(rc, 0)
    self.assertEqual([p['title'] for p in self.store.projects()], ['t'])

def test_projects_add_rejects_and_commit_empty(self):
    rc, _out, err = self._run(['projects-add', 'bad-entry'])
    self.assertEqual(rc, 1)                       # ValueError → stderr「错误：…」、退出 1
    self.assertIn('错误', err)
    rc, _out, err = self._run(['projects-commit'])
    self.assertEqual(rc, 1)                       # 暂存空：同样退出 1，正本不换
    self.assertIn('错误', err)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_cli.py -q -k projects`
Expected: FAIL（argparse 不认识子命令）

- [ ] **Step 3: 实现**

parser（`main` 里，`request-done` 附近）：`pa = sub.add_parser('projects-add', help='（值守巡检注入用）登记一个项目，参数形如 "标题=projectId=sourceServerId"')`，`pa.add_argument('entry')`；`pc = sub.add_parser('projects-commit', help='（值守巡检注入用）把暂存的项目清单换成正本')`。两个 `_cmd_`：调 `_store()`、try/except `ValueError` 打「错误：%s」进 stderr 返回 1，成功打印消息返回 0（照 `_register_from_request` 的报错风格）。

- [ ] **Step 4: 跑测试＋全量**

Run: `python -m pytest tests/test_cli.py -q -k projects && python -m pytest tests/ -q`
Expected: 全 PASS

- [ ] **Step 5: Commit**

`feat(ui4): projects-add/projects-commit 命令`

---

### Task 4: wake——闸门条件注入同步块

**Files:**
- Modify: `link/wake.py`（新模板函数；`gate` 插一段）
- Test: `tests/test_wake.py`

**Interfaces:**
- Consumes: Task 2 的 `Store.should_sync_projects`（过期＋退避＋全局尝试标记，判定与写标记一体）
- Produces: `projects_sync_block(py, cli) -> str`（固定文案，逐字如下）；`gate` 行为：`should_sync_projects(ts)` 为 True → 注入 `parts[0]` 为同步块（先同步后待办/名单）；三段全空才拦——安静系统也能建起注册表

- [ ] **Step 1: 写失败测试**

文案测试进 `TestTemplates`（纯函数），行为测试进 `TestGate`（现成 `self.gate(prompt)` 助手＋已登记值守）：

```python
# TestTemplates 里：
def test_projects_sync_block_text(self):
    self.assertEqual(wake.projects_sync_block(self.PY, self.CLI), (
        '先做项目清单同步，三步：\n'
        '第 1 步：调用 ListProjects。\n'
        '第 2 步：对返回的每一个项目，用 Bash 运行一条命令（一项一条，参数整体带引号）：\n'
        '"%s" "%s" projects-add "标题=projectId=sourceServerId"\n'
        '第 3 步：全部运行完后，用 Bash 运行 "%s" "%s" projects-commit'
    ) % (self.PY, self.CLI, self.PY, self.CLI))

# TestGate 里：
def test_gate_injects_projects_sync_when_stale(self):
    out = self.gate(wake.PATROL_PROMPT)          # 没待办没名单、注册表缺失：不拦
    self.assertIsInstance(out, str)
    self.assertIn('先做项目清单同步', out)
    self.assertIn('projects-commit', out)

def test_gate_sync_backoff_blocks_second_round(self):
    self.assertIsInstance(self.gate(wake.PATROL_PROMPT), str)   # 第一次：注入并记尝试
    self.assertIsInstance(self.gate(wake.PATROL_PROMPT), wake.Blocked)  # 退避窗内：安静轮照旧拦（值守失败不空烧）

def test_gate_no_sync_when_fresh(self):
    self.store.projects_add('a=%s=local' % UUID1)
    self.store.projects_commit()
    self.assertIsInstance(self.gate(wake.PATROL_PROMPT), wake.Blocked)

def test_gate_sync_block_precedes_jobs(self):
    self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A',
                              'desc': '', 'caps_mode': 'manual'})
    out = self.gate(wake.PATROL_PROMPT)
    self.assertLess(out.index('先做项目清单同步'), out.index('【link 值守】有'))
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_wake.py -q -k "sync or stale"`
Expected: FAIL（`projects_sync_block` 不存在）

- [ ] **Step 3: 实现**

`gate` 里 `update_harness_doorkeeper(...)` 之后、`parts = []` 处：`if store.should_sync_projects(ts): parts.append(projects_sync_block(py, cli))`。其余不动——`if not parts: return Blocked(...)` 自然覆盖"只有同步块也不拦"。`projects_sync_block` 文案逐字用 Step 1 的字符串。

- [ ] **Step 4: 跑测试＋全量**

Run: `python -m pytest tests/test_wake.py -q -k "sync or stale" && python -m pytest tests/ -q`
Expected: 全 PASS

- [ ] **Step 5: Commit**

`feat(ui4): 巡检闸门条件注入项目清单同步块`

---

### Task 5: ops+ui——请求带 project＋快照增项

**Files:**
- Modify: `link/ops.py`（`request_agent` 尾部），`link/ui.py`（`snapshot`、`_agent_create`）
- Test: `tests/test_ops.py`、`tests/test_ui.py`

**Interfaces:**
- Consumes: Task 2 的 `Store.projects`
- Produces:
  - `ops.request_agent(store, harness, name, desc, caps_mode, caps, project=None) -> dict`：project 为非空字符串时必须与注册表某 title 精确相等，否则 `Invalid('项目不在清单里：%s' % project)`；通过则 `rec['project'] = project`；None/空串不落字段
  - 快照顶层新增 `'projects': [标题数组]`（注册表顺序）；`departments[].agents[]` 每项新增 `'project'`（字符串或 None：无字段/非字符串 → None）
  - `_agent_create` 读可选字段 `project`（缺席或空串 → None），照旧五个必填字段校验不动

- [ ] **Step 1: 写失败测试**

ops 侧（进 `request_agent` 的既有测试类，setUp 样式照抄；`self.store`）：

```python
UUID1 = '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2'

def test_request_agent_with_project(self):
    self.store.projects_add('link_anything=%s=local' % UUID1)
    self.store.projects_commit()
    self.store.set_harness_doorkeeper('zcode', 'sess_dk')
    rec = request_agent(self.store, 'zcode', 'a1', 'd', 'manual', [], project='link_anything')
    self.assertEqual(rec['project'], 'link_anything')

def test_request_agent_rejects_unknown_project(self):
    self.store.set_harness_doorkeeper('zcode', 'sess_dk')
    with self.assertRaises(Invalid):
        request_agent(self.store, 'zcode', 'a1', 'd', 'manual', [], project='不存在')
    self.assertEqual(self.store.pending_requests(), [])   # 一条都不写

def test_request_agent_without_project_omits_field(self):
    self.store.set_harness_doorkeeper('zcode', 'sess_dk')
    for empty in (None, ''):
        rec = request_agent(self.store, 'zcode', 'a1', 'd', 'manual', [], project=empty)
        self.assertNotIn('project', rec)
```

ui 侧（快照进 `_SnapshotTest`；POST 进 `_ServerTest`，助手与既有 agent/create 测试一致）：

```python
def test_snapshot_includes_projects_and_agent_project(self):
    self.store.projects_add('link_anything=%s=local' % UUID1)
    self.store.projects_commit()
    self.store.register('x', 'sess_x', 'local', 'd', project='link_anything')
    snap = snapshot(self.store)
    self.assertEqual(snap['projects'], ['link_anything'])
    agent = [a for d in snap['departments'] for a in d['agents'] if a['name'] == 'x'][0]
    self.assertEqual(agent['project'], 'link_anything')

def test_snapshot_agent_project_none_when_absent(self):
    self.store.register('old', 'sess_old', 'local', 'd')   # 老记录：无 project 字段
    snap = snapshot(self.store)
    agent = [a for d in snap['departments'] for a in d['agents'] if a['name'] == 'old'][0]
    self.assertIsNone(agent['project'])
    self.assertEqual(snap['projects'], [])                  # 注册表未建：空数组，不报 errors

def test_agent_create_post_with_project(self):
    # 照本类既有 agent/create 用例：注册表先建好、值守已登记
    # ① 体里带 project:'link_anything' → 200，写下的请求记录 rec['project'] == 'link_anything'
    # ② 体里 project:'不存在' → (400, {'error': '参数不合法'})，pending 为空
    # ③ 体里不带 project 键或给空串 → 200，记录无 'project' 键
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_ops.py tests/test_ui.py -q -k project`
Expected: FAIL

- [ ] **Step 3: 实现**

`request_agent` 末尾、组 `rec` 前加校验（`project` 不是 None/str 或非空 str 却不在 `[p['title'] for p in store.projects()]` → Invalid）。`_agent_create` 的调用处加第 7 个实参 `_body_project(req)`（`req.get('project')` 是非空 str 就传，否则 None；照 `_text` 的写法新加一个小helper 或内联）。快照：`'projects': [p.get('title') for p in store.projects() if isinstance(p.get('title'), str)]`；agent 项里 `'project': rec.get('project') if isinstance(rec.get('project'), str) and rec.get('project') else None`。

- [ ] **Step 4: 跑测试＋全量**

Run: `python -m pytest tests/test_ops.py tests/test_ui.py -q -k project && python -m pytest tests/ -q`
Expected: 全 PASS

- [ ] **Step 5: Commit**

`feat(ui4): 创建请求带 project（注册表精确匹配）＋快照 projects/agent.project`

---

### Task 6: wake——render_jobs 按项目渲染

**Files:**
- Modify: `link/wake.py`（`render_jobs`）
- Test: `tests/test_wake.py`

**Interfaces:**
- Consumes: Task 2 的 `Store.project_by_title`；Task 5 的请求 `project` 字段
- Produces: `render_jobs(jobs, py, cli, store=None)`——None＝当没有注册表（一切按默认档）；gate 恒传 `store`

- [ ] **Step 1: 写失败测试**

新类 `class TestRenderJobsProjects(unittest.TestCase)`（临时目录建 `self.store`；`PY, CLI = 'C:/py.exe', 'C:/cli.py'`）：

```python
UUID2 = 'dcba5422-c725-477f-a536-d5c489df5b84'

def test_render_jobs_agent_with_project_object(self):
    self.store.projects_add('changan=%s=local' % UUID2)
    self.store.projects_commit()
    jobs = [{'id': 'r1', 'kind': 'agent', 'caps_mode': 'manual', 'project': 'changan'}]
    out = render_jobs(jobs, self.PY, self.CLI, self.store)
    self.assertIn('project 参数原样传 {"kind": "app", "projectId": "%s", '
                  '"sourceServerId": "local"}，' % UUID2, out)

def test_render_jobs_agent_without_project_keeps_default_line(self):
    jobs = [{'id': 'r1', 'kind': 'agent', 'caps_mode': 'manual'}]
    out = render_jobs(jobs, self.PY, self.CLI, self.store)
    self.assertIn('project 参数传你所在的项目（可用 ListProjects 查到），', out)

def test_render_jobs_skips_agent_when_project_missing_from_registry(self):
    self.store.projects_add('a=%s=local' % UUID1)
    self.store.projects_commit()
    jobs = [{'id': 'r1', 'kind': 'agent', 'caps_mode': 'manual', 'project': '已删项目'},
            {'id': 'r2', 'kind': 'agent', 'caps_mode': 'manual'}]
    out = render_jobs(jobs, self.PY, self.CLI, self.store)
    self.assertNotIn('r1', out)
    self.assertIn('有 1 项操作', out)   # 跳过的不进条数

def test_render_jobs_store_none_renders_default(self):
    jobs = [{'id': 'r1', 'kind': 'agent', 'caps_mode': 'manual', 'project': 'changan'}]
    out = render_jobs(jobs, self.PY, self.CLI, None)
    self.assertIn('project 参数传你所在的项目', out)
```

（`store` 缺省 None＝默认档：既有 render_jobs 测试的三参调用**不必改**，原断言原样通过。）

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_wake.py -q -k render_jobs`
Expected: FAIL（agent 块没有项目对象行）

- [ ] **Step 3: 实现**

agent 分支里：`proj = rec.get('project')`；是字符串且非空 → `entry = store.project_by_title(proj) if store is not None else None`；`entry` 为 None → `continue`（整块跳过、不进条数，与"认不出的 kind"同一待遇）；否则项目行＝`'project 参数原样传 {"kind": "app", "projectId": "%s", "sourceServerId": "%s"}，' % (entry['project_id'], entry['source_server_id'])`。否则（无 project/非字符串/store 为 None）项目行＝现行那句「project 参数传你所在的项目（可用 ListProjects 查到），」。块内拼接次序：`- 请求编号 %s（创建 agent）：调用 CreateSession，`＋项目行＋`'prompt 必须原样使用下面这一段（别的参数都不要传）：'`。`gate` 里调用改 `render_jobs(jobs, py, cli, store)`。

- [ ] **Step 4: 跑测试＋全量**

Run: `python -m pytest tests/test_wake.py -q && python -m pytest tests/ -q`
Expected: 全 PASS

- [ ] **Step 5: Commit**

`feat(ui4): 建会话指令按注册表渲染 project 对象，失踪项目整块跳过`

---

### Task 7: 注册落 project＋改名建议＋模板加步

**Files:**
- Modify: `link/store.py`（`register`/`enqueue_reg` 加参），`link/router.py`（`process_reg` 透传），`link/cli.py`（`_register_from_request`/`_cmd_register`），`link/wake.py`（`_agent_prompt` 两版）
- Test: `tests/test_store.py`、`tests/test_cli.py`、`tests/test_wake.py`、`tests/test_router.py`

**Interfaces:**
- Consumes: Task 5 的请求 `project` 字段；Task 1 的 spike 结论（主路径＝自改名；若备选，本任务的模板句与建议行按裁定改）
- Produces:
  - `Store.register(..., harness='', project='')`、`Store.enqueue_reg(..., harness='', project='')`（非空才落字段，照 harness 的写法）
  - register 输出末行：`建议：调用 RenameSession 工具把本会话（<sid>）标题改为 <name>@link。`（sid 取 `require_session()` 拿到的那个）

- [ ] **Step 1: 写失败测试**

store 侧（进 `TestStore` 既有写法）：

```python
def test_register_records_project(self):
    self.store.register('a1', 'sess_a1', 'local', 'd', 'zcode', project='link_anything')
    self.assertEqual(self.store.agent('a1')['project'], 'link_anything')
    self.store.register('a2', 'sess_a2', 'local', 'd')   # 不带：记录无 'project' 键
    self.assertNotIn('project', self.store.agent('a2'))

def test_enqueue_reg_project_field(self):
    self.assertIn('project', self.store.enqueue_reg('a1', 'sess_a1', project='changan'))
    self.assertNotIn('project', self.store.enqueue_reg('a2', 'sess_a2'))
```

cli 侧（`_CliTestBase._run(argv, sid=...)`；造请求/认领照现有 `--request` 测试的写法）：

```python
def test_register_request_writes_project_and_prints_suggestion(self):
    # 写一条带 project 的请求并挪进 claimed → _run(['register', '--request', rid], sid='sess_x')
    # 断言：rc==0；stdout 含 '建议：调用 RenameSession 工具把本会话（sess_x）标题改为 a1@link。'；
    # 入队的 regs 文件带 project；请求已销账（store.request(rid) is None）

def test_register_manual_prints_suggestion(self):
    rc, out, _err = self._run(['register', '--name', 'a1', '--desc', 'd'], sid='sess_y')
    self.assertEqual(rc, 0)
    self.assertIn('建议：调用 RenameSession 工具把本会话（sess_y）标题改为 a1@link。', out)
```

wake 侧（进 `TestTemplates`；manual 全文字面断言＝防表单值进模板的关卡）：

```python
def test_agent_prompt_manual_rename_step(self):
    self.assertEqual(wake._agent_prompt('r1', self.PY, self.CLI, 'manual'),
        '你是 link_anything 的 agent。用 Bash 运行 "%s" "%s" register --request r1，'
        '注册完成后按输出里「建议：」开头的那一行调用 RenameSession 工具改本会话标题，'
        '然后结束本轮，不要做别的。' % (self.PY, self.CLI))

def test_agent_prompt_auto_rename_step(self):
    p = wake._agent_prompt('r1', self.PY, self.CLI, 'auto')
    self.assertIn('然后按 register 输出里「建议：」开头的那一行调用 RenameSession 工具'
                  '改本会话标题，最后结束本轮。', p)
    self.assertTrue(p.startswith('你是 link_anything 的 agent。先用 Bash 运行 '))
```

router 侧：`process_reg` 处理带 project 的 regs 文件后 `store.agent(name)['project']` 正确（照本文件既有 process_reg 测试的写法补一个）。

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_store.py tests/test_cli.py tests/test_wake.py tests/test_router.py -q -k "project or rename or suggestion"`
Expected: FAIL

- [ ] **Step 3: 实现**

`register`/`enqueue_reg` 尾部照 harness 模式：`if project: rec['project'] = project`。`router.process_reg` 的 `store.register(...)` 加第 6 参 `req.get('project', '')`。`_register_from_request`：`project = rec.get('project') if isinstance(rec.get('project'), str) else ''`，`enqueue_reg(..., rec.get('harness') or '', project)`；`consume_request` 后打印建议行（`print('建议：调用 RenameSession 工具把本会话（%s）标题改为 %s@link。' % (sid, name))`）。`_cmd_register` 手工路径同样打印。`_agent_prompt` 两版逐字：

manual 全文：`你是 link_anything 的 agent。用 Bash 运行 "%s" "%s" register --request %s，注册完成后按输出里「建议：」开头的那一行调用 RenameSession 工具改本会话标题，然后结束本轮，不要做别的。`

auto 第 2 行改为：`注册完成后：探索当前工作目录的仓库（README、设计文档、目录结构），总结你能回答什么，再用 Bash 运行 "%s" "%s" caps --add "名字=说明"（一条一项、可重复）自我声明 3～8 条能力项——说明里不要写路径、会话 ID——然后按 register 输出里「建议：」开头的那一行调用 RenameSession 工具改本会话标题，最后结束本轮。`（第 1 行不动。）

- [ ] **Step 4: 跑测试＋全量**

Run: `python -m pytest tests/ -q`
Expected: 全 PASS（含既有 render/注册类测试不回归）

- [ ] **Step 5: Commit**

`feat(ui4): 注册链路落 project＋register 建议行＋注入模板自改名一步`

---

### Task 8: 页面——项目下拉＋通讯录分组

**Files:**
- Modify: `link/static/index.html`（`openAgentForm`、`renderContacts`、新 `buildProjectRow`）

**Interfaces:**
- Consumes: 快照 `projects`（标题数组）与 `agents[].project`（Task 5）
- Produces: 表单多一个「项目」下拉；部门块内按项目分子组

- [ ] **Step 1: 加项目下拉**

`openAgentForm`（约 1292 行起）：在 `modeBox` 前加一个 `select`（样式沿用现有表单控件类）：第一项「默认（不选）」（value 为空串），其后 `state.projects` 每个标题一项。提交体（约 1411 行）加 `project: projectSelect.value`（空串＝默认档，后端把空串归 None）。表单标题副行不变。

- [ ] **Step 2: 通讯录按项目分组**

`renderContacts` 里 `d.agents` 的循环前先分桶：桶顺序＝`state.projects` 里出现的先后，project 为 None/空串/不在 `state.projects` 里的一律归「默认」桶且**殿后**；每桶先推一行子标题（新 `buildProjectRow(title)`：`div`，复用现有分组条样式类，「默认」桶标题文案「默认」），再推该桶的 agent 行（行的 key/sig 机制不变）。值守行仍在部门标题栏，不进桶。幽灵行（在途请求）照旧排在全部桶之后。

- [ ] **Step 3: 起本地核对**

Run: 临时 `LINK_DATA` 下 `python link/cli.py ui`，另开 `curl -s http://127.0.0.1:<端口>/api/state -H "Authorization: Bearer <令牌>"`（令牌见终端输出）。
Expected: JSON 里有 `projects` 数组、agents 项有 `project`；页面渲染效果（分组、下拉）人工核对留给 Task 10 冒烟与操作者验收。

- [ ] **Step 4: 全量测试**

Run: `python -m pytest tests/ -q`
Expected: 全 PASS（页面无自动化测试，数据形状由 Task 5 的 ui 测试兜住）

- [ ] **Step 5: Commit**

`feat(ui4): 添加成员表单项目下拉＋通讯录按项目分组（默认殿后）`

---

### Task 9: e2e——带项目的全链

**Files:**
- Test: `tests/test_e2e.py`

**Interfaces:**
- Consumes: Task 2–7 全部
- Produces: 一条从注册表到 agent 记录的端到端证明

- [ ] **Step 1: 写失败测试**

照本文件第三期 e2e 的夹具（临时 `LINK_DATA`、登记值守、`gate` 注入、`register --request`、`run_once`）：

```python
def test_agent_with_project_end_to_end(...):
    # ① store 建注册表（add+commit，title 'changan'）
    # ② request_agent(..., project='changan') → pending 有一条带 project
    # ③ gate 巡检 → 注入里含 project 对象字面量（projectId 原文）与 register --request 编号
    # ④ 环境注入 ZCODE_SESSION_ID，跑 cli register --request → 输出含建议行「…标题改为 a1@link。」
    # ⑤ run_once → store.agent('a1') 的 project=='changan'，欢迎信已投
    # ⑥ 再删掉注册表里的条目（手改 projects.json 成空）→ 再来一条带 project 的请求：
    #    认领后 gate 的待办段不含该编号（整块跳过），请求留在 claimed
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_e2e.py -q -k project`
Expected: FAIL

- [ ] **Step 3: 夹具补齐直至通过（本任务不改产品代码）**

若 Step 1 的断言暴露产品缺口，回到对应任务修（记进提交说明），不绕测试。

- [ ] **Step 4: 全量测试**

Run: `python -m pytest tests/ -q`
Expected: 全 PASS

- [ ] **Step 5: Commit**

`test(ui4): 带项目的端到端链路（对象渲染→注册落库→失踪跳过）`

---

### Task 10: 真机冒烟＋spec §10 补记（主会话执行）

**Files:**
- Modify: `docs/superpowers/specs/2026-12-01-link-anything-ui-4-design.md`（§10 验收记录）

**Interfaces:**
- Consumes: 全部任务完成、全量测试绿
- Produces: 真机证据＋spec 记录

- [ ] **Step 1: 临时数据根起全套**：`LINK_DATA` 指向临时目录，起 `serve`、起 `ui`，生产数据不动。
- [ ] **Step 2: 同步链**：让临时根的值守巡检一轮（注册表缺失）→ 注入同步块 → 值守真跑 `projects-add`/`projects-commit`（真实 ListProjects）→ 临时根出现 `projects.json` 且只含本地项目（对照 `ListProjects` 输出核对）。
- [ ] **Step 3: 建链**：界面（或 curl）提交一条带项目的「添加成员」（选真项目，如 changan）→ 值守 CreateSession（新会话真落在 changan 项目、工作目录＝changan 工作区）→ 新会话自注册（记录带 project）→ 建议行照做改名 `a1@link` → 通讯录出现「changan」子组。
- [ ] **Step 4: 观察项问操作者**：新会话在侧边栏归「任务」还是 changan（spec §9）；连同 ui-3 欠的五步一起报。
- [ ] **Step 5: 清理与补记**：归档冒烟会话、停 router、删临时根；spec §10 补记；`docs(ui4): 真机冒烟全链补记`。

---

## 对 spec 的执行期裁定（写计划时新增，可推翻）

1. **projectId 校验＝严格 UUID**（36 位 8-4-4-4-12）：spec 只说"UUID 字符集"，这里定死正则；将来平台换 id 格式会显式失败并重试，不静默放行。
2. **`render_jobs` 增可选参 `store=None`**：None＝按无注册表渲染（默认档），兼容既有测试与调用；gate 恒传 store。
3. **`project` 是请求体的可选字段**：缺席或空串＝默认档，不列入 `_agent_create` 的必填键集合（页面恒发，curl 旧脚本不炸）。
4. **同步块进 `parts[0]`**（先同步后待办/名单）；gate 拦截条件不动——**只有同步块也放行**（builder check 问题 1 的裁定）：不这样，安静系统（无待办无名单）注册表永远建不起来，表单只剩"默认"，先有鸡先有蛋；代价由裁定 8 封顶。
5. **快照 `agents[].project`＝字符串或 None**（无字段/非字符串/空串 → None）；页面把 None 与不在 `projects` 列表里的都归「默认」桶（builder check 问题 3：注册表里没有该项目的 agent 也有地方放）。
6. **建议行的引用方式＝「建议：」开头的那一行**，不依赖行位（router 离线时 `_warn_router` 会在其后多打一行，不能拿"最后一行"当锚）。
7. **CLI 两条命令不 `require_session`**：不涉身份，值守的 Bash 里直接可跑，与 operator 命令同级开放（spec §5.2 已裁定投毒后果有限）。
8. **全局尝试标记 `projects.attempt.json`（builder check 问题 2 补的裁定）**：`should_sync_projects` 判定"过期＋距上次尝试超过 `PROJECTS_SYNC_RETRY`（600 秒）"，返回 True 的同时写下标记——一石二鸟：值守反复失败时退避（安静轮不再每分钟空烧一轮模型）；标记全局共享＝同一时刻只有一个部门在同步。多部门并发同步由"每小时同一分钟撞车"收敛为亚秒级残余窗口（两个 gate 同秒都判到新鲜标记才撞，内容相同 last-wins 无害；最坏部分注册表，1 小时内自愈）——取代 spec §11 裁定 8"纯无害竞态"的说法。
