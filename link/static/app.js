'use strict';

// ================= 常量与状态 =================

const POLL_MS = 2000;               // 轮询间隔：每 2 秒要一次快照
const TOKEN_KEY = 'link_token';     // 令牌在 sessionStorage 里的键名
const COLLAPSED_KEY = 'link_collapsed';   // 折叠着的部门在 localStorage 里的键名（值是键的数组）
const CHANNEL = new Map([['send', '只能发'], ['recv', '只能收'], ['both', '双向'], ['none', '未接线']]);
// 在途请求的 kind 文案与两态芯片：创建 agent / 建 harness / 归档会话 / 删 harness；待值守 / 已交值守
const REQ_KIND = new Map([['agent', '创建 agent'], ['harness', '建 harness'], ['archive', '归档会话'],
                         ['harness-delete', '删 harness']]);
const REQ_STATE = new Map([['pending', '待值守'], ['claimed', '已交值守']]);
// 建／删 harness 流程的步骤名（flows.CREATE_STEPS／DELETE_STEPS 的界面文案）：进度对话框与横带行用
const FLOW_STEP = new Map([['key', '连接'], ['deploy', '部署'], ['sync', '同步'], ['paste', '贴话'], ['join', '就位'],
                          ['leave', '贴话'], ['uninstall', '卸钩子'], ['stop', '停同步']]);
const HIDDEN_KINDS = new Set(['welcome', 'notice']);   // link 的欢迎信、通道与能力通知：会话记录里不显示
const LIT_MS = 3000;         // 排布图上一根箭头亮多久
const FRESH_S = 10;          // 发出不到这么多秒的新消息才让箭头亮（标签页在后台时积下的不闪）
const DG = { W: 400, H: 260, BW: 110, BH: 54, GAP: 9, RADIUS: 100 };   // 排布图：画布、框、两根并行箭头的间距、三个以上成员围成的圈的半径

let token = '';         // 令牌：每次请求放进 Authorization 头
let state = null;       // 最近一次取到的快照；还没取到过是 null
let failure = '';       // ''：上一轮正常；否则是顶栏要显示的那句（连接断开 / 读取失败）
let lastOkAt = 0;       // 最近一次取到快照的时刻（浏览器时钟，毫秒）
let inFlight = false;   // 上一轮的请求还没回来：不叠着发
let routerBusy = '';    // '' | 'starting' | 'stopping'：一条启停请求在途；期间按钮 disabled，文案不被轮询冲掉
let routerNote = '';    // 启动或停止失败时的半句（'启动失败' / '停止失败' / '另一个窗口正在启动'）；下一次点击清掉
let view = 'contacts';                                        // 当前页签：通讯录 / 工作流
const picked = { contacts: null, workflow: null };  // 两个页签各自选中的项：agent 名 / 工作流编号
let collapsed = new Set();   // 折叠着的部门的键（deptKey 的文本）
let editingKey = null;      // 正在改名的部门的键；没在改时是 null
let submitting = false;     // 改名的请求在途：输入框随后的失焦不再当取消
let saveFailedKey = null;   // 最近一次改名没保存成功的部门；再保存成功前留着那句提示
let modalBusy = false;      // 弹层表单的一次提交在途：Esc 与取消不当关——响应回来之前表单不能凭空消失
let deleteBusy = false;     // 删除的请求在途：按钮灰着，连点不出第二条
let noticeTimer = 0;        // 底部提示行的自动收起计时

const $ = (id) => document.getElementById(id);
const listEl = $('list'), noteEl = $('list-note'), contactsEl = $('contacts'), flowsEl = $('flows');
const emptyEl = $('pane-empty'), agentPaneEl = $('pane-agent'), workflowPaneEl = $('pane-workflow');
const flowTitleEl = $('flow-title'), flowAreaEl = $('flow-area'), truncatedEl = $('flow-truncated'), flowMsgsEl = $('flow-messages');
const flowCanvasEl = $('flow-canvas'), diagramHintEl = $('diagram-hint');
const failureEl = $('failure'), routerEl = $('router'), routerTextEl = $('router-text'), refreshEl = $('refresh');
const errorsEl = $('errors');
const newDeptEl = $('new-dept'), newFlowEl = $('new-flow'), opsEl = $('ops'), opsRowsEl = $('ops-rows');
const modalEl = $('modal'), noticeEl = $('notice'), deleteEl = $('agent-delete');
const wireEl = $('agent-wire'), unwireEl = $('agent-unwire');

// ================= 小工具 =================

// 建一个元素，可以带 class 和文字。文字只经 textContent 进页面：快照里的任何内容都不当 HTML 解析
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// 改一个元素的文字：变了才动它。没变的节点原样留着，操作者选中的文字不会每 2 秒被刷掉一次
function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

// 快照里可为空的字段（最近活动、注册时间、巡检时间）：是数字才当时间用
const isTime = (value) => typeof value === 'number' && Number.isFinite(value);

const pad = (n) => String(n).padStart(2, '0');

// 相对时间：N 秒前 / N 分钟前 / N 小时前 / N 天前（差值按服务端的时钟算）
function ago(seconds) {
  seconds = Math.max(0, seconds);
  if (seconds < 60) return Math.floor(seconds) + ' 秒前';
  if (seconds < 3600) return Math.floor(seconds / 60) + ' 分钟前';
  if (seconds < 86400) return Math.floor(seconds / 3600) + ' 小时前';
  return Math.floor(seconds / 86400) + ' 天前';
}

// 绝对时间，按浏览器本地时区：消息是 MM-DD HH:MM，注册时间前面再加年份
function clock(ts, withYear) {
  const d = new Date(ts * 1000);
  return (withYear ? d.getFullYear() + '-' : '') + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) +
         ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
}

// 一个相对时间的元素：data-ago 记下时间戳，文字等每次取到快照后由 updateAgo 填
function agoLabel(ts, className) {
  const node = el('span', className);
  node.dataset.ago = ts;
  return node;
}

// 右栏里固定位置的一个相对时间：是时间就登记下来等重算，不是就显示 fallback
function setAgo(node, ts, fallback) {
  if (isTime(ts)) node.dataset.ago = ts;
  else { delete node.dataset.ago; node.textContent = fallback; }
}

// 页面上所有登记过的相对时间重算一遍（基准是快照里的 now）
function updateAgo() {
  for (const node of document.querySelectorAll('[data-ago]')) {
    setText(node, ago(state.now - Number(node.dataset.ago)));
  }
}

// 留下没重画的行（syncList 的 refresh）：行里登记的时间戳换成新快照里的，文字由 updateAgo 统一重算。
// 只动了心跳的行不重画，焦点和悬停都留着；行里没有登记过时间的（显示的是“未知”之类的固定文字）不动
function retime(node, ts) {
  const label = node.querySelector('[data-ago]');
  if (label) label.dataset.ago = ts;
}

const chip = (kind, text) => el('span', 'chip ' + kind, text);

// ================= 名单的复用 =================

// 每个名单容器记住自己的行：key → { node, sig }
const lists = new WeakMap();

// 按给定的顺序摆一份名单。rows 是 [[key, sig, build, refresh]，…]：build 建出这一行的元素，sig 是这一行要显示内容的摘要，
// refresh 可以省，行留下没重画时被调用，把随时间走的字段按新快照刷新（见 retime）。
// 页面每 2 秒重画一次，所以 key 还在、sig 没变的行一个字都不碰——鼠标悬停、键盘焦点、选中的文字都留在原处；
// sig 变了或 key 是新的才重画；不在 rows 里的删掉；顺序变了的挪到位。
function syncList(container, rows) {
  let entries = lists.get(container);
  if (!entries) lists.set(container, entries = new Map());
  const alive = new Set(rows.map(([key]) => key));
  // 不在 rows 里的行先删掉：留到最后再删，摆第一行时它还占着最前面，后面的行会被挨个挪到它前面——每一行都被移走再放回，
  // 浏览器自己的滚动锚定就失效了（翻上去看的位置会挪一条），选中的文字也被清掉
  for (const [key, entry] of entries) {
    if (!alive.has(key)) { entry.node.remove(); entries.delete(key); }
  }
  let anchor = null;   // 已经摆好的上一行
  for (const [key, sig, build, refresh] of rows) {
    let entry = entries.get(key);
    if (entry && entry.sig !== sig) { entry.node.remove(); entry = null; }   // 内容变了：重画
    if (!entry) {
      entry = { node: build(), sig };
      entries.set(key, entry);
    } else if (refresh) {
      refresh(entry.node);   // 留下的行：随时间走的字段按新快照刷新
    }
    const slot = anchor ? anchor.nextSibling : container.firstChild;   // 这一行该在的位置
    if (slot !== entry.node) container.insertBefore(entry.node, slot);
    anchor = entry.node;
  }
}

function clearList(container) {
  container.textContent = '';
  lists.delete(container);
}

// 名单里标出选中的一行（行的 data-pick 是 agent 名、工作流编号或话题编号）
function markPicked(container, key) {
  for (const row of container.querySelectorAll('.row')) row.classList.toggle('selected', row.dataset.pick === key);
}

// ================= harness 流程（跨机器那期） =================

// 快照里在途的 harness 流程与连过的机器（还没取到快照时是空数组）：页面其余部分都从这两个取用器拿，
// 不直接摸 state.harness_flows／state.machines
const harnessFlows = () => (state && state.harness_flows) || [];
const knownMachines = () => (state && state.machines) || [];

// 本机自己的机器名（页面上任一本机部门的 machine）：一个部门都没有的新装机器上是 null
function localMachineName() {
  const d = state && state.departments.find((d) => d.machine_id === 'local');
  return d ? d.machine : null;
}

// 一条在途流程正在走的那一步：state 是 now 或 failed 的那步；没有（理论到不了）按最后一步
function currentStep(f) {
  return f.steps.find((s) => s.state === 'now' || s.state === 'failed') || f.steps[f.steps.length - 1];
}

// 一条在途流程的名字：本机给本机机器名、对面给机器名；新电脑还没探到名字（machine 是 null，
// R37）显示 ssh 目标加「连接中」
function flowName(f) {
  if (f.machine === 'local') return localMachineName() || '本机';
  if (f.machine) return f.machine;
  return (f.host || '另一台电脑') + ' · 连接中';
}

// 横带行与对话框标题共用的两段：kind 文案，与「名字 － 当前步」（新建）或
// 「名字 · harness － 等守护会话收尾」（删除）
function flowParts(f) {
  if (f.kind === 'harness-delete') {
    return { kind: REQ_KIND.get(f.kind) || f.kind, name: flowName(f) + ' · ' + f.harness + ' － 等守护会话收尾' };
  }
  const step = currentStep(f);
  return { kind: REQ_KIND.get(f.kind) || f.kind, name: flowName(f) + ' － ' + (FLOW_STEP.get(step.key) || step.key) };
}

// ================= 令牌 =================

// 令牌的两个来处：地址栏 #token=…（刚从终端里打开；服务可能换了新令牌，所以它优先），其次 sessionStorage。
// 从地址栏读到后存进 sessionStorage，并把 #… 从地址栏去掉——之后的请求都从 sessionStorage 取。
function readToken() {
  const m = /(?:^|[#&])token=([^&]*)/.exec(location.hash);
  if (m && m[1]) {
    token = m[1];
    sessionStorage.setItem(TOKEN_KEY, token);
    history.replaceState(null, '', location.pathname + location.search);
  } else {
    token = sessionStorage.getItem(TOKEN_KEY) || '';
  }
}

// ================= 请求 =================

// 整个页面唯一的 fetch 调用：headers 里自动带 Authorization: Bearer <令牌>。
// 轮询与各条 POST（改名、router 启停、建 agent／部门／工作流、删除、取消与重发请求）都走它
async function request(path, options = {}) {
  const headers = Object.assign({}, options.headers);
  headers.Authorization = 'Bearer ' + token;
  return fetch(path, Object.assign({}, options, { headers }));
}

// POST 一个 JSON 对象。网络错误不抛：返回 {ok: false, status: 0, data: null}；
// 回应的正文按 JSON 解析（不是 JSON 时 data 为 null）
async function post(path, body) {
  let res;
  try {
    res = await request(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  } catch (e) {
    return { ok: false, status: 0, data: null };   // 网络错误：服务停了、连接被拒
  }
  let data = null;
  try {
    data = await res.json();
  } catch (e) { /* 回应不是 JSON：按没有正文算 */ }
  return { ok: res.ok, status: res.status, data };
}

// ================= 轮询 =================

// 每轮要一次快照（GET /api/state）。没有令牌（页面只提示、不轮询）、标签页不在前台、
// 上一轮还没回来：都不发。
async function poll() {
  if (!token || document.hidden || inFlight) return;
  inFlight = true;
  let got = null;
  let problem = '';
  try {
    const res = await request('/api/state');
    if (res.ok) got = await res.json();
    else problem = res.status === 500 ? '读取失败' : '连接断开';   // 403 与别的状态码都算连接断开
  } catch (e) {
    problem = '连接断开';   // 网络错误：服务停了、连接被拒
  } finally {
    inFlight = false;
  }
  if (got) { state = got; failure = ''; lastOkAt = Date.now(); forgetGoneDepartments(); }   // 成功一次，顶栏的提示就自动消失
  else failure = problem;
  render();   // 画页面放在 try 的外面：画错了是页面的 bug，要原样报在控制台里，不能混成“连接断开”
}

// ================= 顶栏与错误行 =================

function renderStatus() {
  failureEl.hidden = failure === '';
  setText(failureEl, failure);
  renderRouter();
  renderRefresh();
}

// 顶栏的 router：圆点的颜色、状态文字、可点与否。文字按 spec 5.4 的八行来：没取到快照（router 未知）与
// 启停请求在途（正在启动 / 正在停止 router…）不可点；在线、不在线都可点，上一次的失败提示接在文字后面。
// 提示与快照状态相反时清掉（比如提示“另一个窗口正在启动”之后 router 上线了）；下一次点击也清掉（见 routerClick）
function renderRouter() {
  const on = state ? state.router_alive : null;
  if (routerNote && on !== null && on !== (routerNote === '停止失败')) routerNote = '';   // '停止失败'说的是在线，其余说的是不在线
  let text;
  if (on === null) text = 'router 未知';
  else if (routerBusy === 'starting') text = '正在启动 router…';
  else if (routerBusy === 'stopping') text = '正在停止 router…';
  else if (!routerNote) text = on ? 'router 在线' : 'router 不在线 · 点击启动';
  else text = on ? 'router 在线 · ' + routerNote : 'router 不在线 · ' + routerNote;
  routerEl.className = 'router ' + (on === null ? '' : on ? 'on' : 'off');
  setText(routerTextEl, text);
  routerEl.disabled = on === null || routerBusy !== '';
}

// 点顶栏的 router：不在线就拉起来；在线先 confirm，确认了才停。请求在途时按钮 disabled，连点不出第二条；
// 结束后按结果留一句失败提示（409 是别的窗口正在启动，网络错误不设——连接断开由 #failure 说），再取一次快照
async function routerClick() {
  routerNote = '';   // 下一次点击：上一次的提示先清掉
  if (routerBusy || !state) return;
  const on = state.router_alive;
  if (on && !confirm('停止 router？')) return;
  routerBusy = on ? 'stopping' : 'starting';
  renderRouter();
  const res = await post(on ? '/api/router/stop' : '/api/router/start');
  routerBusy = '';
  if (!res.ok) {
    if (res.status === 409) routerNote = '另一个窗口正在启动';
    else if (res.status !== 0) routerNote = on ? '停止失败' : '启动失败';
  }
  renderRouter();   // 先把“正在…”撤下来：标签页在后台时 poll 不发，按钮也不能一直灰着
  poll();           // 取一次快照：router 的新状态随这份快照上屏
}

// “刷新：N 秒前”：离最近一次取到快照多久了。它每秒走一次，不用等下一轮请求
function renderRefresh() {
  if (document.hidden) return;
  setText(refreshEl, lastOkAt ? '刷新：' + ago((Date.now() - lastOkAt) / 1000) : '刷新：—');
}

// 页面底部：读不出的记录，每个文件一行
function renderErrors() {
  const files = state ? state.errors : [];
  errorsEl.hidden = files.length === 0;
  syncList(errorsEl, files.map((f) => [f, f, () => el('div', '', '读不出的记录：' + f)]));
}

// ================= 总览：一次重画 =================

// 右栏三种内容只显示一种：一句提示、agent 详情、工作流
function showPane(which) {
  emptyEl.hidden = which !== 'empty';
  agentPaneEl.hidden = which !== 'agent';
  workflowPaneEl.hidden = which !== 'workflow';
}

function showEmpty(text) {
  showPane('empty');
  setText(emptyEl, text);
}

function render() {
  renderStatus();
  renderErrors();
  if (!token) {   // 没有令牌：不轮询，左栏空着，右栏只有一句提示
    listEl.hidden = true;
    showPane('empty');
    emptyEl.textContent = '';
    emptyEl.append('缺少令牌：请从终端里 ', el('code', '', 'link ui'), ' 打印的地址进入');
    return;
  }
  listEl.hidden = !state;
  if (!state) { showEmpty('还没取到数据'); return; }
  if (view === 'contacts') renderContacts();
  else renderFlows();
  watchFlows();   // 在途删除的对话框自动开关与进度对话框的重画：跟着每一份快照走
  updateAgo();
}

// 左栏的名单：有行就摆名单，一行都没有就只留一句说明
function showList(container, rows, emptyText) {
  container.hidden = rows.length === 0;
  noteEl.hidden = rows.length > 0;
  setText(noteEl, emptyText);
  syncList(container, rows);
}

// ================= 接线（连线／拆线两处入口共用） =================

// 一个 agent 所在工作流的接线：快照的 groups[].wires 是带方向的 {from, to} 数组；
// 不在任何工作流里（单飞、或一条线都没有）给空数组
function wiresOf(name) {
  const group = state ? state.groups.find((g) => g.members.includes(name)) : null;
  return group ? group.wires : [];
}

// 两个 agent 之间有接线吗：两个方向任一条在就算（终端留下的单向边也算有）
function hasAnyWire(a, b) {
  return wiresOf(a).some((w) => (w.from === a && w.to === b) || (w.from === b && w.to === a));
}

// 两个 agent 是「已直连」吗：两个方向都在才算——只有一个方向的边在界面上是“一件事没做完”
function isDirect(a, b) {
  const wires = wiresOf(a);
  return wires.some((w) => w.from === a && w.to === b)
      && wires.some((w) => w.from === b && w.to === a);
}

// 把 a、b 之间的两条边去掉之后，members 被剩下的边分成的块（块内成员排序，块间按各自最小的
// 成员排序）。算法照 ui.py 的 _groups：把 agent 当点、接线当无向线，从每个没走过的成员起
// 连成一堆。不在块里的边（对端不是 members 里的）不算——调用方给的 wires 本来就在块内
function blocksAfterDrop(members, wires, a, b) {
  const left = wires.filter((w) => !((w.from === a && w.to === b) || (w.from === b && w.to === a)));
  const neighbors = new Map(members.map((m) => [m, new Set()]));
  for (const w of left) {
    if (!neighbors.has(w.from) || !neighbors.has(w.to)) continue;
    neighbors.get(w.from).add(w.to);
    neighbors.get(w.to).add(w.from);
  }
  const seen = new Set();
  const blocks = [];
  for (const start of [...members].sort()) {
    if (seen.has(start)) continue;
    const block = [];
    const stack = [start];
    seen.add(start);
    while (stack.length) {
      const member = stack.pop();
      block.push(member);
      for (const other of neighbors.get(member)) {
        if (!seen.has(other)) { seen.add(other); stack.push(other); }
      }
    }
    blocks.push(block.sort());
  }
  blocks.sort((x, y) => (x[0] < y[0] ? -1 : x[0] > y[0] ? 1 : 0));
  return blocks;
}

