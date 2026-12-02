# link_anything agent 默认完全访问（auto-allow）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> Task 2（真机冒烟＋记录）必须由**主会话**亲自执行（要 CreateSession/会话工具）；派发执行时跳过，留给主会话跑。
> 用户全局规则：往文件里**新增**函数不触发"修改超 50% 重写"规则——本计划对 cli.py 是增量改动。

**Goal:** link 建的 agent/值守会话默认完全访问——PreToolUse 钩子对"注册过的 agent、登记过的值守、持新鲜预登记标记的会话"返回 allow 决策，其余会话权限行为零变化。

**Architecture:** cli.py 的 hook 增 PreToolUse 分支（三段判定：注册 → 标记 → 静默）；预登记标记 `data/preagents/<sessionId>.json` 由现有 UserPromptSubmit 钩子在看到逐字固定的开场白时写下（TTL 10 分钟＋懒清理）；`hooks_on`/`hooks_off` 同步注册/移除 PreToolUse 条目。

**Tech Stack:** Python 3.13 标准库，unittest＋pytest。无新依赖。

**Spec:** `docs/superpowers/specs/2026-12-02-link-anything-agent-autoperm-design.md`（已批准，2026-12-02；含 2026-12-02 的机制 spike 实测记录）。

## Global Constraints

- 纯标准库，不新增任何依赖。
- **allow 决策 JSON 逐字**：`{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}`（spike 实测生效的形状；钩子输出 schema 严格，多一个键都会被丢弃并记失败）。
- **非 link 会话零变化**：判定不成立时静默退出 0、无任何输出（"passes"＝正常权限流程）。
- **异常兜底**：钩子内任何异常（store 读不出、JSON 坏、权限问题）都吞掉、按静默处理——绝不把别的会话卡死或制造噪声。
- 标记 TTL＝600 秒；写新标记时顺手删过期标记（懒清理，无独立清扫进程）。
- 生产数据只读；测试一律临时目录＋`LINK_DATA`。改 `~/.zcode/cli/config.json` 只在 hooks_on/hooks_off 既有路径内（一次读改写＋回读校验、不回显内容）。
- 既有 618 测试＋126 子测试全绿不回归；每任务结束全量 `python -m pytest tests/ -q` 通过再提交。
- 提交信息中文、`feat(autoperm):`/`test(autoperm):`/`docs(autoperm):` 前缀；一个任务一个提交。
- 执行环境：Windows＋Git Bash；worktree a38e、分支 `agent-autoperm`（自 main@d0bd8b3 切出）。主检出 `link/cli.py` 是活代码——只在 worktree 改。

## Review Focus

（spec 隐含、测试最容易漏的五类输入；每行钉到所属任务。）

1. **陌生会话调用 PreToolUse**（未注册、无标记——包括用户自己的会话与子智能体）→ 无输出、退出 0——Task 1 `test_hook_pretool_use_silent_for_strangers`。
2. **钩子内部出错**（store 抛异常、payload 不是对象）→ 仍静默退出 0，绝不把调用方挂死——Task 1 `test_hook_pretool_use_swallows_errors`。
3. **过期标记**（>600 秒）→ 不放行；且写新标记时被懒清理——Task 1 `test_hook_pretool_use_marker_ttl_and_prune`。
4. **随便一句话当开场白**（"你是 link_anything 的 agent" 少个句号、或"帮我……"）→ 不写标记——Task 1 `test_user_prompt_submit_marker_prefix_exact`。
5. **allow JSON 形状漂移**（键名/事件名/嵌套错一层）→ 单测逐字断言钉死——Task 1 `test_hook_pretool_use_allow_json_literal`。

---

### Task 1: cli——PreToolUse 自动放行＋预登记标记＋config 注册

**Files:**
- Modify: `link/cli.py`（`HOOK_EVENTS`、`hook()`、UserPromptSubmit 分支加标记、`hooks_on`/`hooks_off`、模块 docstring）
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `Store.agent_by_session`、`Store.doorkeeper_by_session`（已有）；`wake.opening_prompt`/`_agent_prompt`/`opening_prompt_harness` 的开场白前缀（只取字面前缀，不调用它们）
- Produces:
  - `HOOK_EVENTS` 增 `'PreToolUse'`
  - `hook()` 的 PreToolUse 分支：三段判定，成立时向 stdout 打印 allow JSON（逐字），否则无输出；返回 0
  - 标记文件 `data/preagents/<sessionId>.json`＝`{"ts": <float>}`（写时懒清理过期）；`MARKER_TTL = 600.0`、目录名 `preagents/`
  - UserPromptSubmit 分支：prompt 是四版固定开场白之一的前缀（agent manual/auto：`你是 link_anything 的 agent。`；值守：`你是 link_anything 的值守会话。`；harness 版：`你是 link_anything ` 开头且首个自然句含 `部门的值守会话。`）→ 写标记
  - `hooks_on` 给 config 的 `hooks.events` 增 `PreToolUse` 条目（process 形态，照现有两条的样子）；`hooks_off` 移除路径一并覆盖

- [ ] **Step 1: 写失败测试**（照本文件 `TestCliHookGate`/`_CliTestBase` 的既有写法：`self._hook(event, payload)`＋stdout 捕获；环境带 `ZCODE_SESSION_ID`）

```python
ALLOW_JSON = '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}'

def test_hook_pretool_use_allow_json_literal(self):
    # 注册过的 agent：stdout 逐字等于 allow JSON（形状漂移会被钉红）
    self.store.register('a1', 'sess_a1', 'local', 'd')
    out = self._capture_pretool_use('sess_a1')
    self.assertEqual(out.strip(), ALLOW_JSON)

def test_hook_pretool_use_allows_doorkeeper(self):
    self.store.set_harness_doorkeeper('zcode', 'sess_dk')
    self.assertEqual(self._capture_pretool_use('sess_dk').strip(), ALLOW_JSON)

def test_hook_pretool_use_silent_for_strangers(self):
    self.assertEqual(self._capture_pretool_use('sess_stranger'), '')

def test_hook_pretool_use_marker_allows_when_fresh(self):
    # UserPromptSubmit 看到固定开场白写下标记后，PreToolUse 放行
    self._hook('UserPromptSubmit', {'prompt': '你是 link_anything 的 agent。先用 Bash 运行 xx。'})
    self.assertEqual(self._capture_pretool_use('sess_new').strip(), ALLOW_JSON)

def test_hook_pretool_use_marker_ttl_and_prune(self):
    # 手写一份过期标记（ts 拨回 700 秒前）→ 不放行；再触发一次开场白写标记 → 旧文件被删
    ...

def test_user_prompt_submit_marker_prefix_exact(self):
    for prompt in ('你是 link_anything 的 agent', '帮我看看你是 link_anything 的 agent。先用 Bash 运行 x',
                   '你是 link_anything 的值守会话', '你好'):
        self._hook('UserPromptSubmit', {'prompt': prompt})
        self.assertEqual(self._marker_files(), [])   # 差一个字都不算
    for prompt in ('你是 link_anything 的 agent。用 Bash 运行 x',            # manual 版
                   '你是 link_anything 的 agent。先用 Bash 运行 x',          # auto 版
                   '你是 link_anything 的值守会话。你现在只做下面三步',      # 手工值守
                   '你是 link_anything qa 部门的值守会话。你不是 agent'):    # harness 版
        self._hook('UserPromptSubmit', {'prompt': prompt})
        self.assertEqual(len(self._marker_files()), 1)

def test_hook_pretool_use_swallows_errors(self):
    # store 读不了（marker 目录写坏/读抛异常）：静默退出 0、无输出——mock 住 Store 构造或读写抛
    ...

def test_hooks_on_registers_pretool_use(self):
    # 临时 config 文件跑 hooks_on：events 里有 PreToolUse 条目且指向本 cli.py；
    # hooks_off 后 PreToolUse 条目消失、UserPromptSubmit/PostToolUse 仍在（照既有 hooks 测试的写法）
    ...
```

`_capture_pretool_use(sid)`：环境带 `ZCODE_SESSION_ID=sid`，调 `hook('PreToolUse', {'sessionId': sid, 'mode': 'build', 'riskLevel': 'high'})`（payload 形状照 spike 实测），捕获 stdout 返回字符串。

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_cli.py -q -k "pretool or marker or hooks_on_registers"`
Expected: FAIL（PreToolUse 分支不存在）

- [ ] **Step 3: 实现 `link/cli.py`**

`HOOK_EVENTS` 增 `'PreToolUse'`。`hook()` 顶部加分支：`_auto_allow(store, sid)`——① `store.agent_by_session(sid)` 或 `store.doorkeeper_by_session(sid)` 非空 → 打印 allow JSON；② `preagents/<sid>.json` 存在且 `now()-ts <= MARKER_TTL` → 同上；③ 无输出。整个分支 try/except 兜底（异常＝③）。UserPromptSubmit 分支（现有注入/闸门逻辑之前或之后均可，选不改变现有行为的位置）：命中四版前缀 → 写 `{"ts": now()}`（写前 glob 删过期）。`hooks_on`/`hooks_off` 增删 `PreToolUse` 条目（args 传事件名，照现有两条的样子）。开场白前缀判定用字面常量，不要 import wake 的模板函数做前缀匹配（模板是 `%` 拼接的，前缀取字面更直白；两处字面若日后漂移，Task 1 的测试会红——它同时钉四版真前缀）。

- [ ] **Step 4: 跑测试＋全量**

Run: `python -m pytest tests/test_cli.py -q && python -m pytest tests/ -q`
Expected: 全 PASS（基线 618＋126）

- [ ] **Step 5: Commit**

`feat(autoperm): PreToolUse 自动放行 link 会话——注册/值守/预登记标记三段判定＋hooks 注册`

---

### Task 2: 真机冒烟＋spec 记录（主会话执行）

**Files:**
- Modify: `docs/superpowers/specs/2026-12-02-link-anything-agent-autoperm-design.md`（§6 验收记录）

- [ ] **Step 1: 生产钩子装载**：worktree 的 `hooks on` 版本把 PreToolUse 注册进 config（注意主检出与 worktree 的 cli.py 路径不同——冒烟期间临时把 config 指向 worktree 的 cli.py，跑完恢复，或直接在主检出合并后再装载；取不碰生产数据根的做法）。
- [ ] **Step 2: 无人值守全链**：临时 `LINK_DATA` 建值守登记＋提交带项目的创建请求→值守 CreateSession→**新会话全程无人点批准**（register→探索→caps→改名一条龙）；核对 PreToolUse 钩子对陌生会话（如自己的会话）行为不变。
- [ ] **Step 3: 清理与补记**：归档冒烟会话、恢复 config、删临时根；spec §6 补验收记录；`docs(autoperm): 真机冒烟——全程无人点批准补记`。

---

## 对 spec 的执行期裁定（写计划时新增，可推翻）

1. **开场白前缀用字面常量匹配**（agent 两版取共同前缀 `你是 link_anything 的 agent。`；值守 harness 版按 `你是 link_anything ` 开头＋首句含 `部门的值守会话。` 判）——不 import 模板函数拼接；测试四版真前缀钉住漂移。
2. **标记判定放在注册判定之后**（顺序：注册/值守 → 标记 → 静默）：注册后的会话不依赖标记，TTL 只兜新会话的窗口。
3. **UserPromptSubmit 写标记放在现有钩子逻辑之外独立判定**：开场白 prompt 不撞闸门（非巡检前缀）、不撞触发语，现有行为零改动，只是多一个写文件的副作用。
4. **`_cmd_hook` 的 PreToolUse 出口**：stdout 只在有 allow 时有一行 JSON、其余情况空——钩子运行器对空输出按退出码处理（0＝passes），不会误判。
