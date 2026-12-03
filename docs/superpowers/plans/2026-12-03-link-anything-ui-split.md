# 拆分页面文件 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 `link/static/index.html`（2067 行）按功能拆成壳＋样式＋六个脚本，每个文件不到 800 行，页面行为一字不差。

**Architecture:** 页面文件只按顶层边界切、代码不搬——一段一次性脚本带重建校验（切开的各块拼回去等于原文）；界面服务加一条白名单静态路由 `GET /static/<名字>`，CSP 的脚本与样式从 `'unsafe-inline'` 收紧为 `'self'`；`TestPage` 从"读单文件"改成"读全部文件拼接"（钉子语义不变），无头 Chrome 夹具的 `READY` 改成真等初始化。

**Tech Stack:** Python 3.12 标准库（`http.server`）；原生 HTML／CSS／JS（经典 `<script src>`，无构建步骤）；unittest；无头 Chrome（`tests/uichrome.py`）。

**Spec:** `docs/superpowers/specs/2026-12-03-link-anything-ui-split-design.md`

## Global Constraints

- 每个静态文件（`index.html`、`ui.css`、六个 js）**小于 800 行**（spec §1）
- JS 与 CSS 除"每个 js 文件头加 `'use strict';` 加一个空行"外**一字不改**；拆分靠脚本、脚本自带重建校验，脚本不入库（spec §3、§4、§8-10）
- 加载顺序＝原顺序，`boot.js` 最后（spec §4）
- 经典 `<script src>`，不做 ES module；不引构建步骤；资产一律 `Cache-Control: no-store`（spec §2、§8）
- CSP 整串：`default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'`（spec §5）
- `/static/<名字>`：Host 先验；名字只在 `STATIC_TYPES` 里精确匹配（**大小写敏感**）；不做百分号解码；读不出 404（spec §5）
- 禁改：`link/router.py`、`link/store.py`、`link/wake.py`、`link/bridge.py`、`link/cli.py`、`tests/test_bridgegw.py`、**`tests/test_ui_page.py`（12 条行为测试一行不改）**
- 不调 `ui.run()`（会开浏览器）；只用 `ui.make_server`
- Python：`C:/Users/kang/AppData/Local/Programs/Python/Python312/python.exe`（下文命令里的 `python`），在仓库根目录跑；没有 pytest
- 基线（`main@60eb26b`）：`tests.test_ui` 117 个、`tests.test_ui_page` 12 个、全量 683 个，全过
- 提交前缀 `refactor(ui-split):`／`docs(ui-split):`；只提交任务里列出的文件；不推送
- 用户重构规则（AGENTS.md §1.3）：改过半即重写——先备份、验证通过后删备份（Task 1 备份、Task 2 删）

## Review Focus

1. **紧贴导航的客户端**（拆分引出的异步窗口：壳先解析、脚本走网络后到）：导航一返回就点页签的自动化不能丢点击——夹具 `READY` 真等初始化，由 12 条 Chrome 测试原样全过钉住（Task 1 Step 7–9）。
2. **大小写不同的文件名**（Windows 文件系统不分大小写，路由名单必须分）：`/static/Ui.CSS`、`/static/App.js` 要 404——Task 1 `test_static_route`。
3. **名单里有、盘上没有**（文件被删、被占用、还没部署到）：要 404 不是 500——Task 1 `test_static_unreadable_is_404`。
4. **壳与服务端名单对不上**（壳里多写一个、名单里少一个＝只在浏览器里才看得出的坏引用）——Task 1 `test_page_refs_only_local_static_files` 钉 `set(ui.STATIC_TYPES)` 与壳的引用相等。
5. **某个文件将来长过 800 行**——Task 1 `test_page_files_stay_under_800_lines`。

---

### Task 1: 拆分页面文件＋静态路由＋CSP＋测试重钉

路由的 200 路径要文件在盘上才过得去，拆分的壳要路由才不 404——两者是同一次绿，合为一个任务。

**Files:**
- Create: `link/static/ui.css`、`link/static/app.js`、`link/static/contacts.js`、`link/static/workflow.js`、`link/static/bridge.js`、`link/static/forms.js`、`link/static/boot.js`（Step 4 的脚本生成）
- Modify: `link/static/index.html`（Step 4 的脚本改写成壳）、`link/ui.py`（Step 5 七处）、`tests/test_ui.py`（Step 2 三处）、`tests/uichrome.py`（Step 8 一处）
- Test: `tests/test_ui.py`（`_ServerTest` 加两条、一条加三句；`TestPage` 改 setUp、改一条、加一条）

**Interfaces:**
- Produces: `ui.STATIC_DIR: Path`（＝`link/static`）；`ui.STATIC_TYPES: dict[str, str]`（7 个文件名 → Content-Type）；`_Handler._static(name: str) -> None`；`GET /static/<名字>`；`TestPage.JS_FILES: tuple[str, …]`（六个 js 的文件名，加载顺序）

- [ ] **Step 1: 备份原页面（用户的重构规则）**

Run（仓库根目录）:
```bash
python -c "import shutil, tempfile, pathlib; p = pathlib.Path(tempfile.gettempdir()) / 'ui-split-backup-index.html'; shutil.copy('link/static/index.html', p); print(p)"
```
Expected: 打印备份路径（`…\Temp\ui-split-backup-index.html`）。Task 2 全量过了才删。

- [ ] **Step 2: 写失败的测试**

`tests/test_ui.py` 的 `_ServerTest`——`test_page_served_locally_only_with_headers` 末尾（`img-src 'self'` 那句之后）加三句：
```python
        # 拆分后脚本与样式走本服务的 /static/ 外部文件：CSP 相应收紧，不再有 'unsafe-inline'
        self.assertIn("script-src 'self'", headers['Content-Security-Policy'])
        self.assertIn("style-src 'self'", headers['Content-Security-Policy'])
        self.assertNotIn('unsafe-inline', headers['Content-Security-Policy'])
```
`test_logo_unreadable_is_404` 之后加两条：
```python
    def test_static_route(self):
        # 拆分后壳引用的样式与脚本：名字只在 STATIC_TYPES 名单里精确匹配（大小写也算错）才 200，
        # 正文与盘上字节相等；越界名一律 404；Host 照旧先验
        for name, ctype in ui.STATIC_TYPES.items():
            status, headers, body = self._get('/static/' + name)
            self.assertEqual((status, headers['Content-Type'], headers['Cache-Control']),
                             (200, ctype, 'no-store'), msg=name)
            self.assertEqual(body, (ui.STATIC_DIR / name).read_bytes())
        for bad in ('/static/index.html', '/static/nope.js', '/static/ui.css/x', '/static/',
                    '/static/..%2Fui.py', '/static/a%20b.js', '/static/' + 'a' * 65 + '.js',
                    '/static/.js', '/static/Ui.CSS', '/static/App.js'):
            self.assertEqual(self._get(bad)[0], 404, msg=bad)
        self.assertEqual(self._get('/static/ui.css', {'Host': 'evil.example'})[0], 403)   # Host 照旧先验

    def test_static_unreadable_is_404(self):
        # 判过"在名单里"之后、读之前文件刚好被删了，或者被占用读不出：拿不准一律拒绝，回 404
        with mock.patch.object(Path, 'read_bytes', side_effect=OSError('读不出')):
            self.assertEqual(self._get('/static/app.js')[0], 404)
```
`TestPage` 的类头、`setUp` 与"无外部资源"那条（改名为 `test_page_refs_only_local_static_files`）改成：
```python
class TestPage(unittest.TestCase):
    # 页面拆分后（2026-12-03）：壳＋样式＋六个脚本拼起来当"页面全文"钉字符串——钉子语义与单文件时代一致
    JS_FILES = ('app.js', 'contacts.js', 'workflow.js', 'bridge.js', 'forms.js', 'boot.js')

    def setUp(self):
        parts = [ui.INDEX.read_text(encoding='utf-8'),
                 (ui.STATIC_DIR / 'ui.css').read_text(encoding='utf-8')]
        parts += [(ui.STATIC_DIR / name).read_text(encoding='utf-8') for name in self.JS_FILES]
        self.html = '\n'.join(parts)

    def test_page_refs_only_local_static_files(self):
        # 拆分后页面引用自己的样式与脚本：src/href 恰好是 /static/ 名单里的文件、文件真实存在、服务端名单
        # 与壳对得上（壳里多写一个、名单里少一个都是坏引用）；外部 URL、@import、cdn 照旧一律禁止
        refs = re.findall(r'(?:src|href)\s*=\s*["\']([^"\']+)["\']', self.html)
        allowed = {'/static/ui.css'} | {'/static/' + n for n in self.JS_FILES}
        self.assertEqual(set(refs), allowed)   # 引用的恰好是名单里的文件：不多一个、不少一个
        self.assertEqual(set(ui.STATIC_TYPES), {'ui.css'} | set(self.JS_FILES))   # 服务端名单与壳对得上
        for ref in refs:
            self.assertTrue((ui.STATIC_DIR / ref[len('/static/'):]).is_file(), msg=ref)
        for needle in ('@import', 'url(http', 'cdn.'):
            self.assertNotIn(needle, self.html.lower())

    def test_page_files_stay_under_800_lines(self):
        # 用户给拆分定的硬约束（2026-12-03）：每个静态文件不超过 799 行
        for path in [ui.INDEX, ui.STATIC_DIR / 'ui.css'] + [ui.STATIC_DIR / n for n in self.JS_FILES]:
            self.assertLess(len(path.read_text(encoding='utf-8').splitlines()), 800, msg=str(path))
```

- [ ] **Step 3: 跑测试确认失败**

Run: `python -m unittest tests.test_ui`
Expected: `Ran 120 tests … FAILED (failures=1, errors=17)`——16 条 `TestPage` 与 `test_static_route` 都是 ERROR（`AttributeError: module 'link.ui' has no attribute 'STATIC_DIR'`／`'STATIC_TYPES'`）；`test_page_served_locally_only_with_headers` FAIL（`"script-src 'self'" not found`）。`test_static_unreadable_is_404` 通过：没路由时 `/static/` 本来就 404，它是防回归的，不是红态。若多出一个与本任务无关的失败，重跑一遍确认是不是偶发，是就记进执行记录、不修。

- [ ] **Step 4: 跑拆分脚本**

把下面脚本存到仓库外（`%TEMP%/ui-split.py`），在仓库根目录运行 `python %TEMP%/ui-split.py`。脚本只认当前 2067 行的原文件（行号与内容逐项自检），自带重建校验，然后写 7 个文件、把 `index.html` 改写成壳。脚本不入库。
```python
# -*- coding: utf-8 -*-
"""一次性拆分脚本：把 link/static/index.html 切成壳＋ui.css＋六个 js。
切割线全部取节横幅行；写完做重建校验（拼回原文一字不差）。"""
from pathlib import Path

ST = Path('link/static')
src = (ST / 'index.html').read_text(encoding='utf-8')
lines = src.splitlines(keepends=True)
assert len(lines) == 2067, len(lines)

def seg(a, b):
    return ''.join(lines[a - 1:b])                      # 1 起始、含端点

# ---- 块定位自检：行号与内容对得上 ----
assert lines[6] == '<style>\n'
assert lines[383] == '}\n' and lines[384] == '</style>\n'
assert lines[385] == '</head>\n' and lines[386] == '<body>\n'
assert lines[475] == '<script>\n' and lines[476] == "'use strict';\n"
assert lines[2064] == '</script>\n' and lines[2066] == '</html>\n'
for n in (479, 524, 589, 633, 648, 678, 701, 759):      # app.js 里的节横幅
    assert lines[n - 1].startswith('// ================='), (n, lines[n - 1])

CHUNKS = [('app.js', 477, 799), ('contacts.js', 800, 1193),
          ('workflow.js', 1194, 1498), ('bridge.js', 1499, 1634),
          ('forms.js', 1635, 2014), ('boot.js', 2015, 2064)]

# ---- 切割线自检：块间连续、每块从横幅起（app 除外）、前一块以空行收 ----
for i, (name, s, e) in enumerate(CHUNKS):
    if i:
        assert lines[s - 1].startswith('// ================='), (name, lines[s - 1])
        assert lines[s - 2].strip() == '', (name, lines[s - 2])
        assert CHUNKS[i - 1][2] + 1 == s, name

# ---- 重建校验：切开的东西拼回去等于原文（不丢不重）----
rebuilt = (seg(1, 6) + '<style>\n' + seg(8, 384) + '</style>\n' + seg(386, 475)
           + '<script>\n' + seg(477, 2064) + '</script>\n' + seg(2066, 2067))
assert rebuilt == src, '重建不一致'

# ---- 写文件 ----
head, body, css = seg(1, 6), seg(387, 475), seg(8, 384)
shell = (head + '<link rel="stylesheet" href="/static/ui.css">\n</head>\n' + body
         + ''.join('<script src="/static/%s"></script>\n' % n for n, _, _ in CHUNKS)
         + '</body>\n</html>\n')
(ST / 'ui.css').write_text(css, encoding='utf-8', newline='')
(ST / 'index.html').write_text(shell, encoding='utf-8', newline='')
for i, (name, s, e) in enumerate(CHUNKS):
    text = seg(s, e) if i == 0 else "'use strict';\n\n" + seg(s, e)
    (ST / name).write_text(text, encoding='utf-8', newline='')

for p in [ST / 'index.html', ST / 'ui.css'] + [ST / n for n, _, _ in CHUNKS]:
    n = len(p.read_text(encoding='utf-8').splitlines())
    assert n < 800, (p, n)
    print('%-14s %4d 行' % (p.name, n))
print('重建校验通过：切开各块拼回原文，一字不差')
```
Expected:
```
index.html      105 行
ui.css          377 行
app.js          323 行
contacts.js     396 行
workflow.js     307 行
bridge.js       138 行
forms.js        382 行
boot.js          52 行
重建校验通过：切开各块拼回原文，一字不差
```
`git status` 应显示 7 个新文件与 `index.html` 已改。

- [ ] **Step 5: `link/ui.py` 七处改动（路由与 CSP，照 `/logo/` 的先例 `_logo`）**

(a) 模块 docstring 里"GET 只有三条路"那三行（`http://127.0.0.1:<端口>/#token=<令牌>。GET 只有三条路：…` 起，到 `图标，不需要令牌（图里没有任何数据）。POST 有十条：…`）改为：
```
http://127.0.0.1:<端口>/#token=<令牌>。GET 只有四条路：/ 返回页面壳（标记＋对样式与脚本的引用，不含任何数据）；
/api/state 验过令牌后返回 snapshot 的 JSON，读数据出错回 500（原因在终端留一行，连续相同的只打一次）；
/logo/<harness>.png 返回部门的图标，不需要令牌（图里没有任何数据）；/static/<名字> 返回壳引用的样式或脚本
文件（静态资产，同样不带任何数据）。POST 有十条：/api/department/name、六个写接口（建 agent、建部门、建群、
```
(b) 模块 docstring 防线段的 `/logo/<harness>.png：…` 与 `响应带 Cache-Control…` 两行改为：
```
/logo/<harness>.png：路径只认 LOGO_PATH_RE（不做百分号解码），且文件存在才 200，否则 404；
/static/<名字>：名字只认 STATIC_TYPES 名单（不做百分号解码），读得出才 200，否则 404；
响应带 Cache-Control: no-store，页面响应另带 CSP（脚本与样式都收紧为 'self'：壳引用的文件与图标也是本服务给的）。
```
(c) `LOGO_DIR = …` 之后加：
```python
# 页面拆分后（2026-12-03）：壳 index.html 引用的样式与脚本也在 static/ 下；GET /static/<名字> 只认这张表里
# 的名字（页面按功能拆成多个文件，每个不超过 800 行——这条约束有测试钉着）
STATIC_DIR = Path(__file__).resolve().parent / 'static'
STATIC_TYPES = {
    'ui.css': 'text/css; charset=utf-8',
    'app.js': 'text/javascript; charset=utf-8',
    'contacts.js': 'text/javascript; charset=utf-8',
    'workflow.js': 'text/javascript; charset=utf-8',
    'bridge.js': 'text/javascript; charset=utf-8',
    'forms.js': 'text/javascript; charset=utf-8',
    'boot.js': 'text/javascript; charset=utf-8',
}
```
(d) `CSP` 常量及其上两行注释（"页面是单个文件，脚本与样式都内联…"）改为：
```python
# 页面响应的内容安全策略：壳引用的脚本与样式文件、数据请求与图标（/logo/）都只来自本服务——脚本与样式从
# 拆分起走外部文件，收紧掉 'unsafe-inline'；其余来源一概不许
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
       "connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'")
```
(e) `_Handler` 类 docstring 的前两行（`只处理十三个请求：…` 起，到 `…十条 POST——/api/department/name（验过令牌后给`）改为：
```
    """只处理十四个请求：GET /（页面壳，不含任何数据）、GET /api/state（验过令牌后的快照 JSON）、
    GET /logo/<harness>.png（部门的图标，不需要令牌）、GET /static/<名字>（壳引用的样式与脚本文件，
    不需要令牌）；十条 POST——/api/department/name（验过令牌后给
```
(f) `do_GET` 里 `elif logo:` 之后、`else:` 之前加两行：
```python
        elif path.startswith('/static/'):
            self._static(path[len('/static/'):])
```
(g) `_logo` 方法之后、`_declared` 之前加：
```python
    def _static(self, name: str) -> None:
        """GET /static/<名字>（名字已按字面取自路径，不做百分号解码）：发壳引用的样式或脚本文件，不需要令牌——
        静态资产，不带任何数据。名字不在 STATIC_TYPES 里（多写一个字母、大小写不同、想越界拿别的文件）一律 404；
        在名单里但读不出（刚好被删了、被占用）也 404：拿不准一律拒绝。"""
        ctype = STATIC_TYPES.get(name)
        if ctype is None:
            self._reply(404, _NOT_FOUND)
            return
        try:
            body = (STATIC_DIR / name).read_bytes()
        except OSError:
            self._reply(404, _NOT_FOUND)
            return
        self._reply(200, body, ctype)
```

- [ ] **Step 6: 跑模块测试确认通过**

Run: `python -m unittest tests.test_ui`
Expected: `Ran 120 tests … OK`

- [ ] **Step 7: 跑页面行为测试——预期失败，看清楚为什么**

Run: `python -m unittest tests.test_ui_page`
Expected: `Ran 12 tests … FAILED (failures=2, errors=13)`（无头 Chrome 里的页面此刻其实已经能跑；失败的是夹具——下一步修）。原因：`open_ui` 的 `READY` 是 `!#list.hidden`，而 `#list` 标记本来不带 `hidden`、是脚本首渲染才藏起来；单文件时代脚本内联、文档解析完＝脚本执行完，这个条件碰巧总在脚本之后才查；拆分后壳先解析、六个脚本走网络后到，导航一返回 `READY` 就瞬间为真，测试在脚本执行前点页签——点击丢失。若碰巧过了也不要跳过 Step 8：旧 `READY` 是靠运气。

- [ ] **Step 8: 夹具 `READY` 真等初始化**

`tests/uichrome.py` 的 `READY = "!document.getElementById('list').hidden"   # 取到第一份快照后左栏才显示` 一行改为：
```python
# 页面拆分（2026-12-03）后脚本走 /static/ 外部文件异步加载：导航返回时脚本可能还没执行，原来的
# "!#list.hidden" 会在脚本执行前瞬间为真（标记本来不带 hidden，首渲染才藏）。真等两件事：脚本执行完
# （poll 已定义）、第一份快照到手（state 非空——取到后左栏才显示）
READY = "typeof poll === 'function' && state !== null"
```

- [ ] **Step 9: 跑两个模块确认全过**

Run: `python -m unittest tests.test_ui tests.test_ui_page`
Expected: `Ran 120 tests … OK`、`Ran 12 tests … OK`

- [ ] **Step 10: Commit**
```bash
git add link/static link/ui.py tests/test_ui.py tests/uichrome.py
git commit -m "refactor(ui-split): 页面按功能拆成壳＋样式＋六个脚本，每文件不到 800 行；服务加 /static/ 白名单路由、CSP 收紧为 'self'；TestPage 改读全部文件，夹具 READY 真等初始化"
```

---

### Task 2: 全量、删备份、文档入库

**Files:**
- Modify: `docs/superpowers/specs/2026-12-03-link-anything-ui-split-design.md`（加验收记录）
- Modify: `docs/superpowers/specs/2026-12-02-link-anything-ui-5-design.md`（§8 的 TODO 销账一句）
- Create: `docs/superpowers/plans/2026-12-03-link-anything-ui-split.md`（本计划入库）

**Interfaces:**
- Consumes: Task 1 的全部产出

- [ ] **Step 1: 全量**

Run: `python -m unittest discover -s tests -t .`
Expected: `Ran 686 tests … OK`（683＋3；约 4 分钟）

- [ ] **Step 2: 删备份**（Step 1 过了才删）

Run: `python -c "import tempfile, pathlib; pathlib.Path(tempfile.gettempdir(), 'ui-split-backup-index.html').unlink(); print('已删')"`
Expected: `已删`

- [ ] **Step 3: spec 加验收记录**

在 `docs/superpowers/specs/2026-12-03-link-anything-ui-split-design.md` 末尾加 `## 9. 验收记录（2026-12-03，分支 ui-split）`，**照实**写：三个数字（Task 1 Step 3 的红态、Step 9 的 120／12、Step 1 的 686）、重建校验通过、`READY` 那个发现的来龙去脉（§6 已有，记录里只写"实跑复现：15 处失败 → 改 READY 后全过"）、Step 3 若遇到偶发失败也记在这里。

- [ ] **Step 4: 第五期 spec §8 的 TODO 销账**

`docs/superpowers/specs/2026-12-02-link-anything-ui-5-design.md` 里 `**TODO（用户 2026-12-02 记）**：…重钉"单文件／一处 fetch／不拼 HTML"的测试）。` 这一段末尾加一句：`**已于 2026-12-03 拆完**（用户转给我做，见《2026-12-03-link-anything-ui-split-design.md》）。`

- [ ] **Step 5: Commit**
```bash
git add docs/superpowers/specs/2026-12-03-link-anything-ui-split-design.md docs/superpowers/specs/2026-12-02-link-anything-ui-5-design.md docs/superpowers/plans/2026-12-03-link-anything-ui-split.md
git commit -m "docs(ui-split): 拆分的设计与计划入库，补验收记录；第五期 spec §8 的拆分 TODO 销账"
```

---

## 执行记录

（执行时填：提交、与计划的出入、裁定。）

- 勘误（执行时记）：Task 1 Step 7 的失败计数拆分是不确定的——同为 READY 竞态 12 条全挂，FAIL/ERROR 的拆分随哪次 evaluate 先撞上竞态浮动（控制器副本实测 2／13，实施者两次实测 3／10）；该步只看“全部因竞态挂”与根因，不看计次。
- Task 1（2026-12-03，提交 `8f22c57`）：红态 1／17 → 120＋12 全绿；评审干净，含拆分字节一致性的独立复核。
- Task 2（2026-12-03，提交 `cdfa406`）：全量 `Ran 686 tests … OK`（683＋3）；备份已删。
