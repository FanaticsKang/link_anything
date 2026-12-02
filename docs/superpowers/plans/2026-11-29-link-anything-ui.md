# link_anything 可视化界面（第一期：只看）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给操作者一个像通讯软件的本地网页：一页通讯录（按 harness 分组，标题栏带值守健康），一页群聊（成员与权限、成员之间的聊天记录）——满足《2026-11-29-link-anything-ui-design.md》第 8 节验收 1–9。

**Architecture:** 新增 `link/ui.py`：`snapshot` 把 `data/` 组装成一份 JSON 快照（纯读），`make_server` 起一个只监听 127.0.0.1 的 http 服务，只提供页面本身和带令牌的 `/api/state`。新增单文件页面 `link/static/index.html`，每 2 秒轮询一次。`cli.py` 加操作者命令 `ui`。router、store、wake 不改。

**Tech Stack:** Python 3.12.9 纯标准库（`http.server`、`secrets`、`webbrowser`；unittest）。页面是手写的单个 HTML 文件，无框架、无构建、无 node。

**Spec:** `C:\Users\kang\Documents\project\link_anything\docs\superpowers\specs\2026-11-29-link-anything-ui-design.md`（已批准，2026-11-29）。背景约束见 `docs/superpowers/specs/2026-11-28-link-anything-design.md` 第 3、7 节与《2026-11-28-link-anything-auto-wake-design.md》第 5.1、5.6 节（值守健康与防线的既有做法）。执行者必须同时读 spec 与本计划。

**项目根：** `C:\Users\kang\Documents\project\link_anything`（下文相对路径都基于它）。
**分支：** 执行开始时从 `main` 建 `ui` 分支（用 superpowers:using-git-worktrees）。

## Global Constraints

- 纯 Python 标准库，不引入第三方包；解释器绝对路径 `C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe`（下文写作 `<PY>`）。语法保持 Python 3.10 可用（远端容器是 3.10）：不用 3.11 以后才有的语法与标准库模块。
- 页面不引用 CDN、没有构建步骤、不用 node；断网可用。
- 新代码不写死绝对路径：页面位置由 `ui.py` 自己的位置推出；数据根沿用 `LINK_DATA` 覆盖规则。
- **只读**：界面进程不改名、不删除、不持目录锁；绝不调用 `poll_inbox`、`poll_spool`、`claim`、`claim_wake`、`reclaim_processing`。待收消息必须留在收件箱里等 agent 自己收取。
- router、store、wake 的行为一行不变；`agents`、`graph`、`status` 的输出不变。
- **防线**：只监听 `127.0.0.1`；令牌用 `secrets.token_urlsafe(32)`，只存在服务进程内存里；地址形如 `http://127.0.0.1:<端口>/#token=<令牌>`；`/api/state` 必须带 `Authorization: Bearer <令牌>`，否则 403；`Host` 头不是 `127.0.0.1:<端口>` 或 `localhost:<端口>` 的 403；GET 以外的方法一律拒绝（`POST`、`PUT`、`DELETE`、`PATCH`、`HEAD` 回 405，其余方法回 501）；只有 `/` 与 `/api/state` 两个路径，其余 404；不返回任何 CORS 头；响应带 `Cache-Control: no-store`，页面响应另带 CSP 头。**防线自己拿不准时一律拒绝。**
- `link ui` 是操作者命令：检测到环境变量 `ZCODE_SESSION_ID` 即拒绝退出 2。
- 轮询间隔 `2s`，标签页不在前台时暂停；每群只返回最近 `200` 条；失联判定沿用 `wake.patrol_stale`（阈值 `600s`）；记录里没有 `harness` 字段的 agent 算 `zcode`，现有的那一份值守记录算 `zcode` 的。验收"5 秒内出现"的下界是 2 秒轮询加一次请求，可达。
- 页面：动态文本一律用 `textContent` 或 DOM 创建，不用 `innerHTML`、`outerHTML`、`insertAdjacentHTML`、`document.write`、`eval`；中文用全角标点；列举项分行、左对齐。
- 测试框架用 unittest，不用 pytest。全量回归：`<PY> -m unittest discover -s tests`（执行前 115 个全绿）。
- 中文与 UTF-8 全链路不得乱码。

## 预检结论（接口与格式，写任务前已对撞）

- **名字进文件名**：边文件用 `__` 分隔，`register` 已拒绝含 `__` 的名字；群号用逗号连接成员名，`valid_key` 只允许 `[A-Za-z0-9_-]`，名字里不会有逗号。界面上，记录里的 `name` 必须合法且与文件名一致，否则只报错、不拿它去拼目录。
- **令牌字符集**：`token_urlsafe` 只产生 `[A-Za-z0-9_-]`，放在 `#` 后和 `Authorization` 头里都不需要转义。
- **时间比较**：`snapshot` 与 `patrol_stale` 都接收 `ts` 参数，测试用固定时钟；`store.router_alive()` 内部取真实时钟，测试里写完心跳立刻断言。
- **Windows 端口**：`http.server` 默认设 `SO_REUSEADDR`，Windows 上它允许两个进程绑同一端口、请求被抢。`UiServer` 关掉它，端口被占就报错。

## 纪律条目落点（spec 里每条纪律在哪个测试里被钉住）

| spec 条目 | 落点 |
|---|---|
| 5.4 只读：不改名、不删除、不持锁、不调收取类函数 | Task 1 `test_snapshot_changes_nothing_on_disk`（前后逐字节比较） |
| 5.6 会话内执行 `link ui` 被拒 | Task 3 `test_ui_refused_in_session`、`test_ui_script_invocation_by_absolute_path` |
| 5.6 令牌只在内存、不落盘；无令牌 403 | Task 2 `test_state_requires_token`、`test_token_is_random_and_not_on_disk` |
| 5.6 Host 校验；畸形请求头一律拒绝 | Task 2 `test_malformed_auth_and_host_headers_rejected` |
| 5.6 GET 以外 405；只有两个路径；无目录列表 | Task 2 `test_only_two_get_paths_exist` |
| 5.6 无 CORS 头；`no-store`；CSP | Task 2 `test_page_served_locally_only_with_headers` |
| 5.6 只监听 127.0.0.1 | Task 2 `test_page_served_locally_only_with_headers`（看套接字绑定地址） |
| 5.3 最近 200 条、去重、待收、系统消息 | Task 1 四个消息用例 |
| 5.5 只轮询 `/api/state`、带令牌、后台暂停 | Task 4 `test_page_polls_only_the_state_api_with_token` |
| 5.3、5.7 内容不当 HTML；不引用外部资源 | Task 4 两个静态用例 + 冒烟第 3 项 |
| 5.7 不写死绝对路径；3.10 语法 | Task 3 冒烟按真实调用形状跑；评审时 grep `C:/Users` 与 3.11+ 语法 |
| §6 `agents`、`graph`、`status` 输出不变 | 全量回归里既有的 `test_graph_output`、`test_status_*` |

## Review Focus

1. **防线自己拿不准时的失败方向**：`Authorization` 或 `Host` 缺失、为空、不带 `Bearer`、是外部域名——必须一律 403，绝不能因为"解析不了"而放行 → Task 2 `test_malformed_auth_and_host_headers_rejected`。
2. **`--port` 指定的端口已被占用**（Windows 上 `SO_REUSEADDR` 会让两个进程绑同一端口、请求被抢）→ 明确报错、退出码 1、不开浏览器 → Task 2 `test_explicit_port_in_use_fails_loudly`。
3. **消息正文带 `<script>`、长达 8000 字符、多行**→ 页面原样显示成文字，不被执行、不撑坏布局 → Task 4 `test_page_never_renders_data_as_html` + 冒烟第 3 项。
4. **读文件撞上别的进程在写、在挪**（`.tmp` 临时文件、空文件、半截 JSON）→ 当它不存在，不抛错，不把临时文件当消息 → Task 1 `test_unreadable_or_temp_files_are_ignored`。
5. **记录读得出但字段残缺或类型不对**（名字不合法或与文件名不符、缺 `last_seen`、值守的 `last_patrol` 不是数字、重试状态文件损坏）→ 这一条报错或显示空值，其余照常，接口不返回 500 → Task 1 `test_bad_records_are_reported_not_fatal`、`test_wrong_shaped_wake_state_and_heartbeat_are_reported_not_fatal`。

---

### Task 1: snapshot——快照导出（只读）

**Files:**
- Create: `link/ui.py`（本任务只写常量与 `snapshot` 及其私有辅助函数；http 部分留给 Task 2）
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: `Store`（`agents_dir`、`edges_dir`、`inbox_dir(name)`、`archive_dir(name)`、`channel(name)`、`router_alive()`、`doorkeeper()`）；`wake._readable_agents(store, on_bad=None)`（同包内复用它对坏记录的容错读法：返回 `[(文件名, 记录)]`，读不出的把文件名交给 `on_bad`）；`wake.stuck(store)`；`wake.patrol_stale(store, ts=None)`；`ported.now`、`ported.read_text_retry`、`ported.valid_key`。
- Produces（Task 2、4 依赖）:
  - 常量 `HOST = '127.0.0.1'`、`MAX_MESSAGES = 200`、`DEFAULT_HARNESS = 'zcode'`、`INDEX = Path(__file__).resolve().parent / 'static' / 'index.html'`
  - `snapshot(store, ts=None) -> dict`，结构如下（字段名固定，页面按它取值）：

```jsonc
{
  "now": 1795940000.0,
  "router_alive": true,
  "errors": ["agents/C.json"],          // 读不出或不可用的记录，每项一个文件
  "harnesses": [{
    "name": "zcode",
    "doorkeeper": {"registered": true, "last_patrol": 1795939498.86, "stale": false},
    "agents": [{
      "name": "A", "harness": "zcode", "desc": "验收提问方", "session_id": "sess_…",
      "enrolled_at": 1795916299.7, "last_seen": 1795936568.5,
      "channel": "both",                // send / recv / both / none，同 store.channel
      "pending": 0, "stuck": false, "groups": ["A,C"]
    }]
  }],
  "groups": [{
    "id": "A,C",                        // 成员名按逗号连接
    "members": ["A", "C"],              // 排序
    "wires": [{"from": "A", "to": "C"}, {"from": "C", "to": "A"}],   // 按 (from, to) 排序
    "truncated": false,
    "messages": [{"id": "…", "ts": 1795935251.2, "from": "A", "kind": "msg",
                  "body": "现在几点？", "to": ["C"], "unread": []}]
  }]
}
```

- [ ] **Step 1: 提交 spec 与本计划**

```bash
git add docs/superpowers/specs/2026-11-29-link-anything-ui-design.md docs/superpowers/plans/2026-11-29-link-anything-ui.md
git commit -m "docs: 可视化界面设计与实施计划入库"
```

不要 `git add -A`：`.zcode/` 是客户端生成的，不入库。

- [ ] **Step 2: 写失败测试（新建 `tests/test_ui.py`）**

```python
"""ui 测试：快照导出（只读）、http 服务与防线、页面静态约束。"""
import contextlib
import io
import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from link import ui, wake
from link.ported import now, write_json
from link.store import Store


def msg(mid, sender, body, ts, **extra):
    m = {'id': mid, 'from': sender, 'body': body, 'ts': ts}
    m.update(extra)
    return m


class _SnapshotTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sid-A', 'local', '验收提问方')
        self.store.register('C', 'sid-C', 'local', '验收回答方')
        self.store.add_edge('A', 'C')                  # 双向：A ⇄ C

    def _tree(self):
        root = Path(self._tmp.name)
        return {str(p.relative_to(root)): p.read_bytes()
                for p in sorted(root.rglob('*')) if p.is_file()}

    def test_contacts_grouped_by_harness_with_doorkeeper(self):
        t0 = now()
        self.store.set_doorkeeper('sess_dk')
        self.store.update_doorkeeper(last_patrol=t0 - 3)
        snap = ui.snapshot(self.store, ts=t0)
        self.assertEqual(snap['now'], t0)
        self.assertEqual(snap['router_alive'], False)
        self.store.write_heartbeat()
        self.assertTrue(ui.snapshot(self.store, ts=t0)['router_alive'])
        self.assertEqual([h['name'] for h in snap['harnesses']], ['zcode'])
        dk = snap['harnesses'][0]['doorkeeper']
        self.assertEqual((dk['registered'], dk['last_patrol'], dk['stale']),
                         (True, t0 - 3, False))
        agents = snap['harnesses'][0]['agents']
        self.assertEqual([a['name'] for a in agents], ['A', 'C'])
        a = agents[0]
        self.assertEqual((a['harness'], a['desc'], a['session_id']), ('zcode', '验收提问方', 'sid-A'))
        self.assertEqual((a['channel'], a['pending'], a['stuck'], a['groups']),
                         ('both', 0, False, ['A,C']))
        self.assertEqual(a['enrolled_at'], self.store.agent('A')['enrolled_at'])

    def test_agent_flags_pending_and_stuck(self):
        self.store.deliver('A', msg('m1', 'C', '在吗', 1))
        self.store.set_wake_state('A', {'claims': wake.MAX_ATTEMPTS, 'claimed_at': 1.0})
        a, c = ui.snapshot(self.store, ts=1000.0)['harnesses'][0]['agents']
        self.assertEqual((a['pending'], a['stuck']), (1, True))
        self.assertEqual((c['pending'], c['stuck']), (0, False))

    def test_doorkeeper_absent_stale_and_never_patrolled(self):
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(snap['harnesses'][0]['doorkeeper'],
                         {'registered': False, 'last_patrol': None, 'stale': False})
        self.store.set_doorkeeper('sess_dk')
        self.store.update_doorkeeper(ts=1000.0)          # 登记后从没巡检过
        dk = ui.snapshot(self.store, ts=1000.0 + wake.PATROL_STALE_SECONDS + 1)['harnesses'][0]['doorkeeper']
        self.assertEqual((dk['registered'], dk['last_patrol'], dk['stale']), (True, None, True))
        self.store.update_doorkeeper(last_patrol=2000.0)  # 巡检过：从那次算起
        fresh = ui.snapshot(self.store, ts=2000.0 + wake.PATROL_STALE_SECONDS)
        self.assertEqual(fresh['harnesses'][0]['doorkeeper']['stale'], False)

    def test_group_is_the_connected_set_with_wires(self):
        self.store.register('B', 'sid-B', 'local', '')
        (self.store.edges_dir / 'C__A.json').unlink()    # 拆掉 C → A，只剩 A → C
        self.store.add_edge('A', 'B', one_way=True)
        self.assertEqual(len(ui.snapshot(self.store, ts=1000.0)['groups']), 1)   # A、B、C 连在一起
        g = ui.snapshot(self.store, ts=1000.0)['groups'][0]
        self.assertEqual((g['id'], g['members']), ('A,B,C', ['A', 'B', 'C']))
        self.assertEqual(g['wires'], [{'from': 'A', 'to': 'B'}, {'from': 'A', 'to': 'C'}])

    def test_unwired_agent_is_in_no_group_and_dangling_wires_ignored(self):
        self.store.register('L', 'sid-L', 'local', '')   # 没接线
        write_json(self.store.edges_dir / 'L__Ghost.json', {'from': 'L', 'to': 'Ghost'})  # 对端不在注册表
        write_json(self.store.edges_dir / 'L__L.json', {'from': 'L', 'to': 'L'})          # 自己接自己
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([g['id'] for g in snap['groups']], ['A,C'])
        lone = snap['harnesses'][0]['agents'][2]
        # 通道方向和 link me 看到的一致：同 store.channel。这个夹具里手写的悬空边、自环会让它不是 none，
        # 所以不断言具体值，只断言"同 store.channel"
        self.assertEqual((lone['name'], lone['channel'], lone['groups']),
                         ('L', self.store.channel('L'), []))

    def test_messages_merged_from_both_sides_deduped_and_sorted(self):
        self.store.deliver('C', msg('m1', 'A', '现在几点？', 100.0))
        self.store.poll_inbox('C')                        # C 收走了 → 归档
        self.store.deliver('C', msg('notice-1-C', 'link', '你的通道现在是：双向', 90.0, kind='notice'))
        self.store.deliver('A', msg('m2', 'C', '10 点 02 分', 110.0))   # A 还没收：待收
        g = ui.snapshot(self.store, ts=1000.0)['groups'][0]
        self.assertEqual([(m['id'], m['ts'], m['from'], m['kind']) for m in g['messages']],
                         [('notice-1-C', 90.0, 'link', 'notice'),
                          ('m1', 100.0, 'A', 'msg'),
                          ('m2', 110.0, 'C', 'msg')])
        by_id = {m['id']: m for m in g['messages']}
        self.assertEqual(by_id['m1']['body'], '现在几点？')
        self.assertEqual((by_id['m1']['to'], by_id['m1']['unread']), (['C'], []))
        self.assertEqual((by_id['m2']['to'], by_id['m2']['unread']), (['A'], ['A']))
        self.assertEqual(by_id['notice-1-C']['to'], ['C'])
        self.assertEqual(g['truncated'], False)

    def test_fanout_copies_are_one_message(self):
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('A', 'B', one_way=True)
        m = msg('m9', 'A', '广播', 100.0)
        self.store.deliver('C', m)
        self.store.deliver('B', m)
        self.store.poll_inbox('B')                        # B 收走了，C 还没有
        hits = [m for m in ui.snapshot(self.store, ts=1000.0)['groups'][0]['messages'] if m['id'] == 'm9']
        self.assertEqual([(m['to'], m['unread']) for m in hits], [(['B', 'C'], ['C'])])

    def test_only_latest_200_messages_per_group(self):
        for i in range(ui.MAX_MESSAGES + 50):
            self.store.deliver('C', msg('m%04d' % i, 'A', '第 %d 条' % i, float(i)))
        g = ui.snapshot(self.store, ts=1000.0)['groups'][0]
        self.assertEqual(len(g['messages']), ui.MAX_MESSAGES)
        self.assertEqual((g['truncated'], g['messages'][0]['id'], g['messages'][-1]['id']),
                         (True, 'm0050', 'm0249'))

    def test_snapshot_changes_nothing_on_disk(self):
        self.store.set_doorkeeper('sess_dk')
        self.store.deliver('C', msg('m1', 'A', '待收', 100.0))
        self.store.request_wake('C', 'sid-C')
        before = self._tree()
        ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(self._tree(), before)
        self.assertEqual(len(list(self.store.inbox_dir('C').glob('*.json'))), 1)   # 信还在收件箱

    def test_unreadable_or_temp_files_are_ignored(self):
        self.store.deliver('C', msg('m1', 'A', '正文', 100.0))
        inbox = self.store.inbox_dir('C')
        (inbox / 'm1.json.abc12345.tmp').write_text('写了一半', encoding='utf-8')
        (inbox / 'm2.json').write_text('{', encoding='utf-8')
        (inbox / 'm3.json').write_text('"不是字典"', encoding='utf-8')
        g = ui.snapshot(self.store, ts=1000.0)['groups'][0]
        self.assertEqual([m['id'] for m in g['messages']], ['m1'])

    def test_snapshot_normalizes_message_fields(self):
        # 手写或损坏的消息文件：字段类型不对也要给出合法的 JSON——文字转成字符串，时间不是有限数字按 0
        inbox = self.store.inbox_dir('C')
        write_json(inbox / 'm1.json', {'id': 'm1', 'from': 123, 'body': 456, 'ts': 7})
        write_json(inbox / 'm2.json', {'id': 'm2', 'from': None, 'body': None, 'ts': float('nan')})
        write_json(inbox / 'm3.json', {'id': 'm3', 'from': 'C', 'body': 'x', 'ts': float('inf'), 'kind': 9})
        msgs = ui.snapshot(self.store, ts=1000.0)['groups'][0]['messages']
        self.assertEqual([(m['id'], m['from'], m['body'], m['kind'], m['ts']) for m in msgs],
                         [('m2', '', '', 'msg', 0.0), ('m3', 'C', 'x', '9', 0.0),
                          ('m1', '123', '456', 'msg', 7.0)])
        json.dumps(msgs, allow_nan=False)               # 整份快照是合法 JSON

    def test_bad_records_are_reported_not_fatal(self):
        (self.store.agents_dir / 'C.json').write_text('根本不是 JSON', encoding='utf-8')
        write_json(self.store.agents_dir / 'D.json', {'name': '../evil', 'session_id': 'sid-D'})
        write_json(self.store.agents_dir / 'E.json', {'name': 'E'})
        write_json(self.store.agents_dir / 'F.json', {'name': 'A', 'session_id': 'sid-A'})
        write_json(Path(self._tmp.name) / 'doorkeeper.json',
                   {'session_id': 'sess_dk', 'last_patrol': 'abc'})
        (self.store.wake_state_dir / 'A.json').write_text('重试状态坏了', encoding='utf-8')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([a['name'] for a in snap['harnesses'][0]['agents']], ['A', 'E'])
        self.assertEqual(snap['groups'], [])               # C 的记录坏了：A、C 不再成群
        e = snap['harnesses'][0]['agents'][1]
        self.assertEqual((e['session_id'], e['last_seen'], e['desc'], e['channel']), (None, None, '', 'none'))
        self.assertEqual(snap['harnesses'][0]['doorkeeper'],
                         {'registered': False, 'last_patrol': None, 'stale': False})
        self.assertEqual(sorted(snap['errors']),
                         ['agents/C.json', 'agents/D.json', 'agents/F.json', 'doorkeeper.json', 'wakestate'])
        self.assertEqual(snap['harnesses'][0]['agents'][0]['stuck'], False)

    def test_corrupt_heartbeat_reports_router_down(self):
        (Path(self._tmp.name) / 'router.heartbeat').write_text('坏', encoding='utf-8')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual((snap['router_alive'], snap['errors']), (False, ['router.heartbeat']))

    def test_wrong_shaped_wake_state_and_heartbeat_are_reported_not_fatal(self):
        # 读得出但形状不对、或名字含文件名非法字符：同样只报错，不往外抛
        write_json(self.store.wake_state_dir / 'A.json', {'claims': '3'})
        write_json(Path(self._tmp.name) / 'router.heartbeat', [1])
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual((snap['router_alive'], sorted(snap['errors'])),
                         (False, ['router.heartbeat', 'wakestate']))
        (self.store.wake_state_dir / 'A.json').unlink()
        write_json(self.store.agents_dir / 'G.json', {'name': 'a<b', 'session_id': 'sid-G'})
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual(sorted(snap['errors']),
                         ['agents/G.json', 'router.heartbeat', 'wakestate'])
        self.assertEqual([a['name'] for a in snap['harnesses'][0]['agents']], ['A', 'C'])

    def test_harness_field_wins_and_groups_cross_harnesses(self):
        rec = self.store.agent('C')
        rec['harness'] = 'chatgpt'
        write_json(self.store.agents_dir / 'C.json', rec)
        self.store.set_doorkeeper('sess_dk')
        snap = ui.snapshot(self.store, ts=1000.0)
        self.assertEqual([(h['name'], [a['name'] for a in h['agents']]) for h in snap['harnesses']],
                         [('chatgpt', ['C']), ('zcode', ['A'])])
        self.assertEqual([h['doorkeeper']['registered'] for h in snap['harnesses']], [False, True])
        self.assertEqual(snap['groups'][0]['members'], ['A', 'C'])


if __name__ == '__main__':
    unittest.main()
```

文件末尾的 `unittest.main()` 页脚是本仓库测试文件的惯例；Task 2、Task 4 追加测试类时插在页脚之前。

- [ ] **Step 3: 跑测试确认失败**

Run: `cd C:/Users/kang/Documents/project/link_anything && <PY> -m unittest tests.test_ui -v`
Expected: 整个测试模块导入失败，1 个 ERROR（`ImportError: cannot import name 'ui'`）

- [ ] **Step 4: 在 `link/ui.py` 实现 `snapshot`**

模块 docstring 写清三件事：只读（不改名、不删除、不持锁，不调收取类函数）；快照的字段；http 部分见 Task 2。常量按 Interfaces。`snapshot(store, ts=None) -> dict`，内部用五个私有辅助函数，签名如下，函数体由实现者写：

```python
def _agent_records(store, errors) -> list[tuple[str, dict]]   # 合法的 (名字, 记录)，按名字排序；坏记录交 errors
def _doorkeeper(store, harness, ts, errors) -> dict           # harness 标题栏那三个字段
def _wires(store) -> list[tuple[str, str]]                    # 全部接线，从边文件名解析（名字须 valid_key）
def _groups(names, wires) -> list[list[str]]                  # 连通块，成员排序；少于两个成员的不算群
def _messages(store, members) -> tuple[list[dict], bool]      # (消息, truncated)
```

`snapshot` 的组装顺序：`_agent_records` → `_wires` → `_groups` → 每个 agent 的条目（名字所在的群从 `_groups` 的结果查）→ 每个群的 `_messages`。

必须钉住的取值（测试逐项对照）：

- `_agent_records` 经 `wake._readable_agents(store, on_bad)` 读记录：`on_bad` 收到文件名时往 `errors` 加 `'agents/<文件名>'`；记录的 `name` 不是字符串、不过 `valid_key`、或与文件名（去掉 `.json`）不一致，同样报 `'agents/<文件名>'` 并跳过。`harness` 是非空字符串才算它的值，否则 `DEFAULT_HARNESS`。`desc` 缺失为 `''`；`session_id`、`enrolled_at`、`last_seen` 缺失为 `None`。
- `channel` = `store.channel(name)`——和 agent 自己执行 `link me` 看到的一致，不从过滤后的线推导（悬空边、自环让两者不同的场合，以 `store.channel` 为准）。
- `pending` = `inbox/<名>/*.json` 的个数；`stuck` = 名字在 `wake.stuck(store)` 的结果里；`wake.stuck` 抛错时（`OSError`、`ValueError`、`TypeError`、`AttributeError`：读不出或形状不对；Linux 上名字含 `/` 抛的 `NotADirectoryError` 属于 `OSError`）按"没有叫不醒的"处理并往 `errors` 加 `'wakestate'`。
- 接线：`edges_dir` 里文件名形如 `<a>__<b>.json` 且两个名字都 `valid_key`；两端都在注册表里的线才进群。群号 `','.join(members)`；`wires` 是这个群里的全部线，按 `(from, to)` 排序。
- 消息：逐个成员读它的收件箱目录和归档目录里的 `*.json`；读不出、不是字典、`id` 不是字符串的跳过。按 `id` 去重；`to` 是持有这条消息的成员（排序），`unread` 是它还在收件箱里的成员（排序）；`kind` 缺失或为 `None` 为 `'msg'`；`body`、`from`、`kind` 是别的类型时转成字符串（`str()`；`body`、`from` 缺失或为 `None` 为 `''`）；`ts` 不是有限数字（含 NaN、Infinity、字符串）按 `0.0`——快照对外承诺每个字段类型固定，页面不必再防。按 `(ts, id)` 升序，只留最后 `MAX_MESSAGES` 条，`truncated` = 原总数大于 `MAX_MESSAGES`。
- 值守：harness 不是 `DEFAULT_HARNESS` 的一律 `{'registered': False, 'last_patrol': None, 'stale': False}`；是的话读 `store.doorkeeper()`，不是字典按未登记处理，`stale` 用 `wake.patrol_stale(store, ts)`；这一段抛 `ValueError` 或 `TypeError` 时往 `errors` 加 `'doorkeeper.json'` 并按未登记处理。
- `router_alive`：`store.router_alive()` 抛错时（`OSError`、`ValueError`、`TypeError`、`AttributeError`）为 `False`，并往 `errors` 加 `'router.heartbeat'`。
- `errors` 的顺序不作要求（测试排序后比较）。

- [ ] **Step 5: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_ui -v` → 15 个 PASS；再 `<PY> -m unittest discover -s tests` → 全绿。

- [ ] **Step 6: 评审时顺手核对**

Run: `<PY> -c "import ast,sys; ast.parse(open('link/ui.py',encoding='utf-8').read(), feature_version=(3,10)); print('3.10 ok')"` → 打印 `3.10 ok`。
Run: `grep -n "C:/Users\|C:\\\\Users" link/ui.py` → 无输出。

- [ ] **Step 7: Commit**

```bash
git add link/ui.py tests/test_ui.py
git commit -m "feat(ui): snapshot 把 data/ 组装成只读快照"
```

---

### Task 2: http 服务与防线

**Files:**
- Modify: `link/ui.py`（追加 http 部分）
- Create: `link/static/index.html`（本任务只放一个占位页面，Task 4 重写）
- Test: `tests/test_ui.py`（追加 `_ServerTest`）

**Interfaces:**
- Consumes: Task 1 的 `snapshot`、`HOST`、`INDEX`。
- Produces（Task 3、4 依赖）:
  - `CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'"`
  - `class UiServer(ThreadingHTTPServer)`：`__init__(self, data_root, token, port=0)`；属性 `token: str`、`store: Store`；`url`（property，`str`，形如 `http://127.0.0.1:<端口>/#token=<令牌>`）；`allow_reuse_address = False`。
  - `make_server(data_root, token=None, port=0) -> UiServer`——只起服务不开始服务循环；`token` 省略时用 `secrets.token_urlsafe(32)`。
  - `run(data_root, port=0) -> int`——`link ui` 的入口：起服务，打印一行 `link 界面：<url>（Ctrl+C 停止）`，`webbrowser.open(url)`，`serve_forever()` 到 Ctrl+C，`finally` 里 `server_close()`，返回 0；起服务抛 `OSError` 时往 stderr 打印一句含"占用"的错误、不开浏览器、返回 1。

- [ ] **Step 1: 写失败测试（追加到 `tests/test_ui.py`）**

```python
class _ServerTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sid-A', 'local', '')
        self.server = ui.make_server(self._tmp.name, token='tok123', port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = 'http://127.0.0.1:%d' % self.server.server_address[1]
        self.port = self.server.server_address[1]

    def _get(self, path, headers=None, method='GET'):
        req = urllib.request.Request(self.base + path, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_page_served_locally_only_with_headers(self):
        self.assertEqual(self.server.socket.getsockname()[0], '127.0.0.1')
        self.assertEqual(self.server.url, self.base + '/#token=tok123')
        status, headers, body = self._get('/')
        self.assertEqual(status, 200)
        self.assertEqual(body, ui.INDEX.read_bytes())
        self.assertTrue(headers['Content-Type'].startswith('text/html'))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertIn("default-src 'none'", headers['Content-Security-Policy'])
        self.assertNotIn('Access-Control-Allow-Origin', headers)

    def test_state_requires_token(self):
        self.assertEqual(self._get('/api/state')[0], 403)
        self.assertEqual(self._get('/api/state', {'Authorization': 'Bearer wrong'})[0], 403)
        with mock.patch('link.ui.now', return_value=1000.0):
            status, headers, body = self._get('/api/state', {'Authorization': 'Bearer tok123'})
            expected = ui.snapshot(self.server.store)
        self.assertEqual((status, json.loads(body.decode('utf-8'))), (200, expected))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertTrue(headers['Content-Type'].startswith('application/json'))
        self.assertEqual(self._get('/api/state', {'Authorization': 'Bearer tok123',
                                                  'Host': 'localhost:%d' % self.port})[0], 200)

    def test_state_500_logs_one_line_and_hides_exception(self):
        # 快照出错：页面只看到固定文案；终端上要留下原因，连续相同的消息只打一次
        auth = {'Authorization': 'Bearer tok123'}
        err = io.StringIO()
        with mock.patch('link.ui.snapshot', side_effect=RuntimeError('数据目录读不了')), \
                contextlib.redirect_stderr(err):
            status, _h, body = self._get('/api/state', auth)
            self._get('/api/state', auth)
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(body.decode('utf-8')), {'error': '读取数据失败，稍后重试'})
        self.assertNotIn('数据目录读不了', body.decode('utf-8'))
        self.assertEqual(err.getvalue().count('\n'), 1)        # 两轮只打一行
        self.assertIn('RuntimeError', err.getvalue())
        self.assertIn('数据目录读不了', err.getvalue())

    def test_state_non_finite_number_is_a_500_not_invalid_json(self):
        # 快照里混进 NaN/Infinity 时不能回"200 + 非法 JSON"（浏览器整份解析失败），要走 500
        auth = {'Authorization': 'Bearer tok123'}
        with mock.patch('link.ui.snapshot', return_value={'x': float('nan')}), \
                contextlib.redirect_stderr(io.StringIO()):
            status, _h, body = self._get('/api/state', auth)
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(body.decode('utf-8')), {'error': '读取数据失败，稍后重试'})

    def test_malformed_auth_and_host_headers_rejected(self):
        auth = 'Bearer tok123'
        for bad in ({'Authorization': 'tok123'}, {'Authorization': 'bearer tok123'},   # 不带 Bearer；小写不容错
                    {'Authorization': ''}, {'Authorization': auth, 'Host': 'evil.example'},
                    {'Authorization': auth, 'Host': 'evil.example:%d' % self.port}):
            self.assertEqual(self._get('/api/state', bad)[0], 403, msg=repr(bad))
        self.assertEqual(self._get('/', {'Host': 'evil.example'})[0], 403)   # Host 不对时连页面也不给

    def test_only_two_get_paths_exist(self):
        auth = {'Authorization': 'Bearer tok123'}
        self.assertEqual(self._get('/api/state', auth, method='POST')[0], 405)
        self.assertEqual(self._get('/', auth, method='PUT')[0], 405)
        for path in ('/index.html', '/static/index.html', '/data/agents/A.json',
                     '/api/', '/api/state/x', '//'):
            self.assertEqual(self._get(path, auth)[0], 404, msg=path)

    def test_no_access_log_noise(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self._get('/api/state', {'Authorization': 'Bearer tok123'})
            self._get('/nope')
        self.assertEqual(err.getvalue(), '')        # 每 2 秒一条访问日志会刷屏

    def test_handle_error_quiet_on_disconnect_one_line_otherwise(self):
        # 操作者关掉标签页时客户端会中途断开：终端不能冒出整段 traceback
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                raise ConnectionResetError
            except ConnectionResetError:
                self.server.handle_error(None, None)
        self.assertEqual(err.getvalue(), '')
        with contextlib.redirect_stderr(err):
            try:
                raise RuntimeError('处理出错了')
            except RuntimeError:
                self.server.handle_error(None, None)
        self.assertEqual(err.getvalue().count('\n'), 1)        # 只打一行
        self.assertIn('RuntimeError', err.getvalue())
        self.assertNotIn('Traceback', err.getvalue())

    def test_explicit_port_in_use_fails_loudly(self):
        with self.assertRaises(OSError):
            ui.make_server(self._tmp.name, port=self.port)        # self.server 正占着它
        with mock.patch('link.ui.webbrowser.open') as opened, \
                contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(ui.run(self._tmp.name, port=self.port), 1)
        opened.assert_not_called()
        self.assertEqual(out.getvalue(), '')
        self.assertIn('占用', err.getvalue())

    def test_run_prints_url_opens_browser_and_stops_cleanly(self):
        out = io.StringIO()
        with mock.patch('link.ui.webbrowser.open') as opened, \
                mock.patch.object(ui.UiServer, 'serve_forever', side_effect=KeyboardInterrupt), \
                contextlib.redirect_stdout(out):
            self.assertEqual(ui.run(self._tmp.name), 0)
        line = out.getvalue()
        self.assertTrue(re.fullmatch(r'link 界面：http://127\.0\.0\.1:\d+/#token=[A-Za-z0-9_-]{43}（Ctrl\+C 停止）\n',
                                     line), repr(line))
        opened.assert_called_once_with(line[len('link 界面：'):-len('（Ctrl+C 停止）\n')])

    def test_token_is_random_and_not_on_disk(self):
        a = ui.make_server(self._tmp.name, port=0)
        b = ui.make_server(self._tmp.name, port=0)
        for s in (a, b):
            s.server_close()
        self.assertNotEqual(a.token, b.token)
        self.assertTrue(re.fullmatch(r'[A-Za-z0-9_-]{43}', a.token))
        hits = [p for p in Path(self._tmp.name).rglob('*')
                if p.is_file() and b'tok123' in p.read_bytes()]
        self.assertEqual(hits, [])                 # 令牌不写进任何文件
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_ui -v`
Expected: 新增 11 个 ERROR（`_ServerTest.setUp` 里 `AttributeError: module 'link.ui' has no attribute 'make_server'`）；原 14 个仍 PASS。

- [ ] **Step 3: 建占位页面 `link/static/index.html`**

内容一行即可，Task 4 会重写：`<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8"><title>link</title></html>`

- [ ] **Step 4: 在 `link/ui.py` 追加 http 部分**

按 Interfaces 写 `CSP`、`UiServer`、`make_server`、`run`。请求处理类继承 `BaseHTTPRequestHandler`，行为逐条如下（测试逐条对照）：

- 先验 `Host`：不是 `127.0.0.1:<端口>` 或 `localhost:<端口>` → 403，所有路径一视同仁。
- 路径取**原始请求行** `self.requestline` 里的那一段——不用 `self.path`：标准库会先把开头的 `//` 折成 `/`，那样 `//` 会得到 200。去掉 `#` 与 `?` 之后的部分再比较，只认两个：`/` 返回 `INDEX` 的字节（`text/html; charset=utf-8`，带 `Cache-Control: no-store` 与 `Content-Security-Policy: CSP`）；`/api/state` 验过令牌后返回 `snapshot(self.server.store)` 的 JSON（`application/json; charset=utf-8`，带 `no-store`）。序列化用 `allow_nan=False`：快照里混进 NaN 或 Infinity 时抛 `ValueError`，走下面那条 500 的路，不能回一份浏览器解析不了的 JSON。
- 令牌：`self.headers.get('Authorization')` 与 `'Bearer ' + token` 做**整串相等**比较，不相等 403。不做任何解析、容错或大小写处理。
- `snapshot` 抛任何异常 → 500，正文是 `{"error": "读取数据失败，稍后重试"}` 的 JSON，不带异常内容。同时往 stderr 打一行异常类型与消息（格式同 `handle_error`；连续相同的消息只打一次，快照成功一次后重新计数）——否则数据目录指错这类系统性故障在终端上不留任何痕迹。
- 其余路径 404。`POST`、`PUT`、`DELETE`、`PATCH`、`HEAD` 一律 405；这五个以外的方法交给标准库（回 501），同样是拒绝。
- 覆盖 `log_message` 为空操作：不往终端打访问日志。
- 覆盖 `handle_error`：客户端中途断开（`ConnectionResetError`、`ConnectionAbortedError`、`BrokenPipeError`）时静默；其它异常只往 stderr 打一行（异常类型与消息），不打印整段 traceback——否则操作者一关标签页，终端就会冒出一段堆栈。
- `UiServer.__init__` 里先设 `self.token`、`self.store = Store(data_root)`，再调父类构造绑定 `(HOST, port)`；绑定失败让 `OSError` 原样抛出。

- [ ] **Step 5: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_ui -v` → 26 个 PASS；再 `<PY> -m unittest discover -s tests` → 全绿。

- [ ] **Step 6: Commit**

```bash
git add link/ui.py link/static/index.html tests/test_ui.py
git commit -m "feat(ui): 只听 127.0.0.1、带令牌的 http 服务"
```

---

### Task 3: `link ui` 命令与文档同步

**Files:**
- Modify: `link/cli.py:1-5`（模块 docstring 的命令清单）、`link/cli.py` 的 `main`（子命令定义、`operator_cmds`、分发）
- Modify: `2026-11-28-link-anything-design.md` 第 2、5、7 节（spec 首页"需同步"一行要求）
- Test: `tests/test_cli.py`（追加 `TestCliUi`）

**Interfaces:**
- Consumes: Task 2 的 `ui.run(data_root, port=0) -> int`。
- Produces: 操作者命令 `ui [--port <端口>]`；`_cmd_ui(args) -> int`（`from link import ui`，`return ui.run(data_root=_data_root(), port=args.port)`——两个参数都按关键字传，下面的测试按关键字断言）。

- [ ] **Step 1: 写失败测试（追加到 `tests/test_cli.py` 末尾的 `unittest.main()` 之前）**

```python
class TestCliUi(_CliTestBase):

    def test_ui_refused_in_session(self):
        with mock.patch('link.ui.run') as run, mock.patch('link.ui.webbrowser.open') as opened:
            rc, out, err = self._run(['ui'], sid='sid-A')
        self.assertEqual(rc, 2)
        self.assertIn('操作者命令', err)
        run.assert_not_called()
        opened.assert_not_called()

    def test_ui_passes_data_root_and_port(self):
        with mock.patch('link.ui.run', return_value=0) as run:
            rc, out, _ = self._run(['ui'], sid=None)
            self.assertEqual((rc, run.call_args.kwargs), (0, {'data_root': self.tmp, 'port': 0}))
            rc, out, _ = self._run(['ui', '--port', '8765'], sid=None)
            self.assertEqual((rc, run.call_args.kwargs), (0, {'data_root': self.tmp, 'port': 8765}))

    def test_ui_exit_code_follows_run(self):
        # run 起不来服务时返回 1：命令的退出码必须跟着走，不能一律 0
        with mock.patch('link.ui.run', return_value=1):
            rc, out, _ = self._run(['ui'], sid=None)
        self.assertEqual(rc, 1)

    def test_ui_script_invocation_by_absolute_path(self):
        # 真实调用形状：绝对路径直调 cli.py（终端里就是这样用）；会话内必须被拒绝，而不是 import 崩溃
        cli = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        env['ZCODE_SESSION_ID'] = 'sid-A'
        try:
            r = subprocess.run([sys.executable, str(cli), 'ui'], capture_output=True, env=env,
                               encoding='utf-8', timeout=30)
        except subprocess.TimeoutExpired:
            # 防线一旦回归，子进程会真的起服务、永不退出：要让它失败，而不是让整套测试挂死
            self.fail('会话内的 ui 没被拒绝：子进程没有退出')
        self.assertEqual(r.returncode, 2)
        self.assertIn('操作者命令', r.stderr)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_cli -v`
Expected: 4 个失败（3 个 failure、1 个 error）。第一个在 `assertIn('操作者命令', err)` 处失败（argparse 不认识 `ui`：退出码是 2，stderr 是用法提示）；第二个是 ERROR（`run` 没被调用，`run.call_args` 为 `None`，取 `.kwargs` 抛 `AttributeError`）；`test_ui_exit_code_follows_run` 失败（argparse 退出 2，不等于 1）；最后一个的 stderr 同样不含"操作者命令"。

- [ ] **Step 3: 改 `link/cli.py`**

- `main` 里加子命令：`sub.add_parser('ui', help='（操作者）打开可视化界面（只看）')`，带 `--port`（`type=int`，`default=0`，help 写"省略时自动挑一个空闲端口"）。
- `operator_cmds` 末尾加 `'ui'`。
- 分发链里加 `if args.cmd == 'ui': return _cmd_ui(args)`；`_cmd_ui` 按 Interfaces，放在操作者侧一节的末尾。
- 模块 docstring 第 2 行的操作者命令清单里加上 `ui`。

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_cli -v` → 既有用例加 4 个新用例全部 PASS；再 `<PY> -m unittest discover -s tests` → 全绿。

- [ ] **Step 5: 同步主设计文档 `2026-11-28-link-anything-design.md`**

逐处替换，不改动其它内容：

- 第 32 行 `- 网页界面、MCP 封装；` → `- MCP 封装；网页界面里的发送与接线（只看的界面见《2026-11-29-link-anything-ui-design.md》）；`
- 第 5 节组件表，`cli.py` 那一行的操作者命令清单里，把 `` `status` / `serve`（第二步加 `deploy`） `` 改成 `` `status` / `ui` / `serve`（第二步加 `deploy`） ``。
- 第 5 节组件表末尾追加两行：`| \`ui.py\` | 可视化界面的快照与 http 服务（只看），见《2026-11-29-link-anything-ui-design.md》 |` 与 `| \`static/index.html\` | 可视化界面的页面 |`
- 第 7 节命令表，在 `| 操作者 | \`serve\` | …` 这一行之后插入：`| 操作者 | \`ui [--port <端口>]\` | 打开可视化界面（只看；前台，Ctrl+C 停止），见《2026-11-29-link-anything-ui-design.md》 |`

- [ ] **Step 6: 核对主设计文档的三处改动都在**

Run: `grep -n "2026-11-29-link-anything-ui-design.md" docs/superpowers/specs/2026-11-28-link-anything-design.md` → 恰好 3 行（非目标 1 行、组件表 `ui.py` 1 行、命令表 1 行）。

- [ ] **Step 7: Commit**

```bash
git add link/cli.py tests/test_cli.py docs/superpowers/specs/2026-11-28-link-anything-design.md
git commit -m "feat(ui): 操作者命令 link ui；主设计文档同步"
```

---

### Task 4: 页面、静态约束测试与浏览器冒烟

**Files:**
- Rewrite: `link/static/index.html`
- Modify: `link/ui.py`（仅"评审后追加"的两处：`_messages` 的字段规范化、`/api/state` 序列化的 `allow_nan=False`）
- Test: `tests/test_ui.py`（追加 `TestPage`；"评审后追加"的两条测试分别进 `_SnapshotTest` 与 `_ServerTest`）
- Modify: `2026-11-29-link-anything-ui-design.md`（末尾追加"验收记录"一节）

**Interfaces:**
- Consumes: Task 1 的快照结构；Task 2 的 `GET /` 与 `GET /api/state`（`Authorization: Bearer <令牌>`）。
- Produces: 用户看到的两页界面。

- [ ] **Step 1: 写失败测试（追加到 `tests/test_ui.py`）**

```python
class TestPage(unittest.TestCase):

    def setUp(self):
        self.html = ui.INDEX.read_text(encoding='utf-8')

    def test_page_uses_no_external_resources(self):
        self.assertEqual(re.findall(r'\b(?:src|href)\s*=\s*["\'](?:https?:)?//', self.html), [])
        for needle in ('@import', 'url(http', 'cdn.'):
            self.assertNotIn(needle, self.html.lower())

    def test_page_never_renders_data_as_html(self):
        for needle in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval('):
            self.assertNotIn(needle, self.html)

    def test_page_polls_only_the_state_api_with_token(self):
        self.assertEqual(self.html.count('fetch('), 1)
        self.assertIn('/api/state', self.html)
        self.assertIn('POLL_MS = 2000', self.html)        # 2 秒一轮；验收"5 秒内出现"靠它
        for needle in ('sessionStorage', 'Authorization', 'document.hidden', 'token='):
            self.assertIn(needle, self.html)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `<PY> -m unittest tests.test_ui -v`
Expected: 新增 3 个中至少 `test_page_polls_only_the_state_api_with_token` FAIL（占位页面里没有 `fetch(`）。

- [ ] **Step 3: 重写 `link/static/index.html`**

单个文件：HTML、CSS、JS 都在里面，系统字体，浅色，"类似微信"的两栏——左栏放两个页签和名单，右栏放选中项的内容。下面每一条都是必须做到的行为，布局细节由实现者定：

1. **令牌**：从 `location.hash` 里读 `token=`，存进 `sessionStorage`（键 `link_token`），用 `history.replaceState` 把 `#…` 从地址栏去掉；之后的请求从 `sessionStorage` 取。两处都没有令牌时，页面显示"缺少令牌：请从终端里 `link ui` 打印的地址进入"，不轮询。
2. **轮询**：唯一一次 `fetch('/api/state', …)`，带 `Authorization: Bearer <令牌>`；间隔 `POLL_MS = 2000`；`document.hidden` 时跳过本轮。HTTP 403 或网络错误 → 顶栏显示"连接断开"；500 → 显示"读取失败"；下一次成功后自动消失。顶栏另显示 router 在线/不在线，以及"刷新：N 秒前"。
3. **通讯录（默认页）**：每个 harness 一个块，标题栏是 harness 名、`（agent 数）`、值守健康——未登记显示"值守：未登记"；登记了显示"值守：最近巡检 N 前"，`last_patrol` 为空显示"值守：还没巡检过"；`stale` 为真另加"失联"。块内每个 agent 一行：名字、通道方向（`send` 只能发、`recv` 只能收、`both` 双向、`none` 未接线）、有待收时显示待收数、`stuck` 为真显示"叫不醒"。点开一行，右栏显示详情：能力描述、通道、待收数、最近活动（N 前；`last_seen` 为空显示"未知"）、是否叫不醒、会话 ID、注册时间、所在的群。行里的"最近活动"和标题栏里的"最近巡检"要跟着每一份快照走：行的重画判据里带上 `last_seen`、`last_patrol` 本身，或在重画之后用新快照刷新没重画的行的时间戳（只动了心跳的行不要丢焦点和悬停）。
4. **群聊**：左栏每个群一行（成员名用"、"连接；最后一条消息的前 20 个字和它的天数；`truncated` 时右栏消息区顶部显示"只显示最近 200 条"）。点开后右栏上方是成员与权限：列出成员；`wires` 里两个方向都有的显示成 `A ⇄ C`，只有单向的显示 `A → C`。下方是消息：每条显示发送者、时间（`MM-DD HH:MM`）、正文；`from` 是 `link` 的显示为灰色系统消息"系统消息（发给 C）：正文"；`unread` 非空显示"待收"。
5. **安全**：所有来自快照的文字（名字、描述、消息正文、文件名）只经 `textContent` 或 `document.createElement` 进页面；正文保留换行（`white-space: pre-wrap`），长串可折行。`body`、`from`、`kind` 先 `String(...)` 再用：一条类型不对的消息不能让任何视图失效。
6. **错误行**：`errors` 非空时，页面底部每行一条"读不出的记录：agents/C.json"。
7. **空状态**：没有任何 agent 时显示"还没有 agent 注册"；没有任何群时显示"还没有群（接着线的 agent 才成群）"。
8. **文案**：中文用全角标点；列举项分行、左对齐。

评审后追加（Task 4 评审的重要问题 2，控制者裁定：根因在快照对外承诺的字段类型，并入本任务一起修；规则同 Task 1 Step 4 的消息一条与 Task 2 Step 4 的 `/api/state` 一条）：

- `link/ui.py` 的 `_messages`：`body`、`from`、`kind` 是别的类型时转成字符串（缺失或为 `None`：`body`、`from` 为 `''`，`kind` 为 `'msg'`）；`ts` 不是有限数字（含 NaN、Infinity、字符串）按 `0.0`。
- `/api/state` 的序列化加 `allow_nan=False`：快照里混进 NaN 或 Infinity 时抛 `ValueError`，走 500 的路。
- 两条测试：第一条放进 `tests/test_ui.py` 的 `_SnapshotTest`（`test_unreadable_or_temp_files_are_ignored` 之后），第二条放进 `_ServerTest`（`test_malformed_auth_and_host_headers_rejected` 之前）。

```python
    def test_snapshot_normalizes_message_fields(self):
        # 手写或损坏的消息文件：字段类型不对也要给出合法的 JSON——文字转成字符串，时间不是有限数字按 0
        inbox = self.store.inbox_dir('C')
        write_json(inbox / 'm1.json', {'id': 'm1', 'from': 123, 'body': 456, 'ts': 7})
        write_json(inbox / 'm2.json', {'id': 'm2', 'from': None, 'body': None, 'ts': float('nan')})
        write_json(inbox / 'm3.json', {'id': 'm3', 'from': 'C', 'body': 'x', 'ts': float('inf'), 'kind': 9})
        msgs = ui.snapshot(self.store, ts=1000.0)['groups'][0]['messages']
        self.assertEqual([(m['id'], m['from'], m['body'], m['kind'], m['ts']) for m in msgs],
                         [('m2', '', '', 'msg', 0.0), ('m3', 'C', 'x', '9', 0.0),
                          ('m1', '123', '456', 'msg', 7.0)])
        json.dumps(msgs, allow_nan=False)               # 整份快照是合法 JSON
```

```python
    def test_state_non_finite_number_is_a_500_not_invalid_json(self):
        # 快照里混进 NaN/Infinity 时不能回"200 + 非法 JSON"（浏览器整份解析失败），要走 500
        auth = {'Authorization': 'Bearer tok123'}
        with mock.patch('link.ui.snapshot', return_value={'x': float('nan')}), \
                contextlib.redirect_stderr(io.StringIO()):
            status, _h, body = self._get('/api/state', auth)
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(body.decode('utf-8')), {'error': '读取数据失败，稍后重试'})
```

- [ ] **Step 4: 跑测试确认通过**

Run: `<PY> -m unittest tests.test_ui -v` → 29 个 PASS；再 `<PY> -m unittest discover -s tests` → 全绿。

- [ ] **Step 5: 浏览器冒烟（用测试数据，由执行者用自动化完成）**

1. 在**仓库外**（会话的草稿目录，没有就用系统临时目录）写一个一次性脚本并后台运行，它：建一个临时数据目录和 `Store`；注册 A、C 并 `add_edge('A', 'C')`；往 C 的归档放 A 发的 `m1`（"现在几点？"）、C 的收件箱放一条 `kind='notice'` 的通道通知；往 A 的收件箱放 C 发的 `m2`（"10 点 02 分"）、正文为 `<script>window.__x=1</script>` 的 `m3`、正文 8000 个字的 `m4`、正文三行的 `m5`；写一个损坏的 `agents/X.json`；`set_doorkeeper` 后把 `last_patrol` 设为当前时间；起一个线程每秒 `write_heartbeat()` 一次；`ui.make_server(数据目录, token='smoketoken')` 后 `serve_forever()`，端口由参数给出，把带令牌的地址和数据目录的路径各打印一行到 stdout。
2. 用 browser-use 技能（control-browser）打开带令牌的地址，逐项核对，每项留一张截图：
   - 地址栏不再带 `#token`；顶栏"在线"；通讯录里 `zcode` 块的标题有"最近巡检"，A、C 各一行显示"双向"，底部有"读不出的记录：agents/X.json"；
   - 点 A，右栏详情里的会话 ID 与夹具一致；
   - 切到群聊，点 A、C：权限显示 `A ⇄ C`；五条消息按时间排列，`m1`、`m2` 文字原样，`m3` 显示成文字且页面里执行 `window.__x` 得到 `undefined`，`m4` 折行、不撑出横向滚动条，`m5` 保留三行；`m2` 带"待收"；通道通知是灰色的系统消息；
   - **实时**：页面开着，用一条一次性 `<PY> -c` 命令经 `Store.deliver` 往 A 的收件箱投一条 `m6`，从投递起 5 秒内页面上出现它（用自动化脚本每 0.5 秒读一次页面文字来量）；
   - **相对时间跟得住**：页面开着，用 `Store.heartbeat('A')` 和 `update_doorkeeper(last_patrol=now())` 推进两个时间，两轮轮询后 A 行的"最近活动"和标题栏的"最近巡检"显示新的相对时间；再往收件箱放一条 `body` 不是字符串（如 `123`）的消息，群聊照常显示、没有报错；
   - 另开一个无痕上下文打开不带令牌的地址：显示"缺少令牌"；`curl -s -o /dev/null -w "%{http_code}" <地址去掉 #…>/api/state` 得到 403。
3. 执行者没有浏览器自动化工具时，如实报告"浏览器冒烟未做"，由主会话补做；不得写成已通过。
4. 结束后停掉脚本，删除脚本与临时数据目录。

- [ ] **Step 6: 在 spec 末尾追加"## 12. 验收记录"**

逐条列第 8 节验收 1–9 的结论与证据（自动化项写截图文件名或断言名；第 1 项里"操作者在自己的终端用真实数据启动一次"写"待操作者执行"，并写明操作：在 PowerShell 里执行 `& <PY> link/cli.py ui`）。写明哪些没有自动化验证："标签页不在前台时暂停"只有静态断言和读代码（内嵌浏览器改不了 `document.hidden`），待操作者在独立的 Chrome/Edge 里切走标签页确认；所有浏览器证据都来自内嵌浏览器。

同时在 spec 第 9 节"后续迭代"第 3 条之后加一条（设计文档的评审提出、控制者裁定延后）：`4. **未接线 agent 的控制消息**：欢迎、退回、通道通知这类消息现在只在群里显示；没接线的 agent 收到的它们在页面上看不到，要在通讯录的详情栏加一块消息区。`

- [ ] **Step 7: Commit**

```bash
git add link/static/index.html link/ui.py tests/test_ui.py docs/superpowers/specs/2026-11-29-link-anything-ui-design.md
git commit -m "feat(ui): 通讯录与群聊两页（只看）"
```

---

## 收尾（整分支）

- [ ] `<PY> -m unittest discover -s tests` → 全绿，记录用例数。
- [ ] `git status --short` → 只剩 `?? .zcode/`（客户端生成，不入库）。
- [ ] 按 spec 第 8 节留给操作者的那一步请操作者执行；操作者看过两页后，把结果补进 spec 的"验收记录"。

---

## 终审修复波（2026-11-30）

整分支终审之后的一轮修复（任务书 `final-fix-brief.md`，起点 `4489d06`）。这一节只是记录，不改写上面的任务；条目与实际做法如下。与任务书原文字不同的四处（A9、B1、E1、E3）都是执行中发现后经控制器裁定改的，写明了原因。

- A1 `link/ui.py` 模块 docstring："GET 以外的方法 405"改成 `POST`、`PUT`、`DELETE`、`PATCH`、`HEAD` 回 405，其余方法由标准库回 501，同样是拒绝。
- A2 模块 docstring 补一句：`Store(data_root)` 在新的或空的数据根下会建出标准骨架目录，除此之外不写、不改名、不删除任何文件。
- A3 `MAX_MESSAGES` 旁的注释改成实情：只限制响应的条数，`_messages` 每轮仍读取并解析归档里的每一个文件（约 0.14 毫秒一个文件），读取的优化留待后续迭代。
- A4 新增 `_time_or_none`（放在 `_finite_number` 旁边）：agent 的 `enrolled_at`、`last_seen` 与值守的 `last_patrol` 过它，消息的 `ts` 以同样的界（有限的数字且绝对值小于 `1e15`）判断、超出按 `0.0`，agent 的 `desc` 过 `_text(…, '')`。
- A5 `_doorkeeper` 先算出 `stale` 再组装返回值；异常清单改成 `(OSError, ValueError, TypeError, AttributeError)`。
- A6 重复的 `Host`、`Authorization` 头一律 403（`get_all` 之后要求恰好一行且内容正确）。
- A7 `UiServer.__init__` 开头拒绝空令牌（`ValueError`）。
- A8 `run` 校验端口：必须是 `int`（`bool` 不算）且在 0 到 65535 之间，不能是 80；不满足时往 stderr 打一行原因、返回 1，不打印地址、不开浏览器。
- A9 `webbrowser.open` 返回 `False` 或抛异常时各往 stderr 打一行、带着地址，照常服务。与任务书原文字不同：异常那一行用它自己的措辞（形如 `没能自动打开浏览器（<异常类型>: <消息>），请手动访问：<地址>`），不借用 `_error_line` 的"处理请求出错"前缀（控制器裁定）；压空白的部分抽成 `_exc_brief`，与 `_error_line` 共用。
- B1 超过 200 条的群里翻上去看旧消息时阅读位置挪一条，两处一起改：重画之后只在 `stick` 为真时给 `scrollTop` 赋值；`syncList` 先把不在名单里的行删掉、再摆留下的行。与任务书原文字不同：只做第一处在真实浏览器里不够（无界面的 Chrome 158 实测照样挪一条）。根因是 `syncList` 把被移走的最旧一行留到最后才删，摆第一行时它还占着最前面，后面每一行都被挪到它前面——来一条新消息是 400 次 DOM 变更，浏览器选中的滚动锚点也在被挪的行里，锚定无从补偿，选中的文字同时被清掉。两处都改之后来一条新消息只有 2 次 DOM 变更，位置不动（控制器裁定）。
- B2 `aria-live="polite"` 从状态区容器移走，只放在 `#failure` 与 `#router-text` 上。
- C1 spec 第 10 节风险表"归档很大，轮询变慢"一行如实写：200 条只限制响应的条数，读取随归档线性增长。
- C2 spec 第 5.6 节补两句：重复的 `Host` 或 `Authorization` 头一律 403；不能用空令牌构造服务。
- C3 spec 第 7 节补一句：`--port` 必须在 0 到 65535 之间（0 表示自动）；80 会被拒绝并说明原因。
- C4 spec 第 10 节"令牌泄露给 agent"一行补一句：默认浏览器带着完整地址被启动，令牌在该浏览器进程存活期间可以从它的命令行里读到，属同一类已接受的缺口。
- C5 spec 第 9 节："后续迭代"补 7 条（大归档的读取优化；读不出的 agent 保留为带标记的成员；页面的请求超时；服务端给空闲连接设 `timeout`；`sessionStorage` 被禁用时的说明；名单行截断过长的能力描述；逐个报出损坏的重试状态文件）；"移植到别的平台之前要先处理的"补 2 条（一条测试的期望只在 Windows 上成立；`allow_reuse_address = False` 在 Linux/macOS 上可能撞上 TIME_WAIT）。
- C6 spec 第 12 节：测试计数改成整分支口径（原有 115 个不受影响，新增 40 个：`tests/test_ui.py` 36 个、`tests/test_cli.py` 4 个；全量 155 个），并加一段记录这一轮修复及其证据。
- D 本节。
- E1 `test_snapshot_normalizes_agent_and_doorkeeper_fields`。与任务书原文字不同：`desc` 是字典时断言它是字符串 `"{'a': 1}"`，不是 `''`（原文的 `''` 与 A4 的 `_text` 冲突，控制器裁定按 A4）。
- E2 `test_snapshot_survives_unreadable_doorkeeper_file`。
- E3 `test_duplicate_host_and_authorization_headers_rejected`。与任务书原文字不同：同名头要调两次 `putheader` 才发得成两行（原文的 `putheader(名字, 值1, 值2)` 发出的是一行折叠的头，修复前本来也是 403，那样写是假绿）；另加一个对照，两个头各一行且都对时仍是 200。
- E4 `test_empty_token_is_refused`。
- E5 `test_run_rejects_out_of_range_and_port_80`。
- E6 `test_run_warns_when_browser_does_not_open`：按 A9 的措辞断言整行内容，异常消息里有换行也只占一行。
- E7 `test_snapshot_huge_message_ts_is_zero`（另写的一条小测试）。
- 验证：`tests.test_ui` 36 个、全量 155 个全绿，七条新测试都是先在未修改的代码上失败、再实现到通过；B1 的浏览器核对在单独起的无界面 Chrome 158 里做（后台会话里的内嵌浏览器不出帧，看不到滚动锚定），脚本与截图都放在仓库外。
- 提交：`fix(ui): 终审修复波——重复头与空令牌拒绝、端口校验、时间字段规范化、滚动位置、文档对齐`。
