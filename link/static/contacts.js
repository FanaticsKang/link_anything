'use strict';

// ================= 部门：折叠与改名 =================

// 一个部门的键：[harness, machine] 序列化成文本——同一个 harness 在两台机器上是两个部门
function deptKey(d) {
  return JSON.stringify([d.harness, d.machine]);
}

// 当前快照里的这个部门（监听器闭包里的 d 可能已过时，以最新的快照为准）
function deptOf(key) {
  return state ? state.departments.find((d) => deptKey(d) === key) : null;
}

// 折叠状态存 localStorage（值是键的数组）。不可用（抛异常）时退到只在内存里记，页面照常
function loadCollapsed() {
  try {
    const arr = JSON.parse(localStorage.getItem(COLLAPSED_KEY) || '[]');
    if (Array.isArray(arr)) collapsed = new Set(arr.filter((k) => typeof k === 'string'));
  } catch (e) { /* 读不了：就用内存里的空集合 */ }
}

function saveCollapsed() {
  try {
    localStorage.setItem(COLLAPSED_KEY, JSON.stringify(Array.from(collapsed)));
  } catch (e) { /* 写不进：折叠状态只留在内存里 */ }
}

// 每次取到快照后：部门从快照里消失了，浏览器里的折叠记录顺手清掉
function forgetGoneDepartments() {
  const alive = new Set(state.departments.map(deptKey));
  let pruned = false;
  for (const key of Array.from(collapsed)) {
    if (!alive.has(key)) { collapsed.delete(key); pruned = true; }
  }
  if (pruned) saveCollapsed();
  if (saveFailedKey != null && !alive.has(saveFailedKey)) saveFailedKey = null;
}

// ---- 改名 ----

// 按键找部门的标题栏：data-dept 的值里有引号，属性选择器拼不了，挨个比对
function headOf(key) {
  for (const head of contactsEl.querySelectorAll('.harness-head')) {
    if (head.dataset.dept === key) return head;
  }
  return null;
}

// 名单里这一行上一轮的 sig（行还没建过是 null）：正在改名的标题栏沿用上一轮的 sig，轮询不把输入框重画掉
function lastSigOf(container, key) {
  const entries = lists.get(container);
  const entry = entries && entries.get(key);
  return entry ? entry.sig : null;
}

// 把一行从名单里删掉（连同 syncList 的记账）：下一次 render 会按新状态重建它
function dropRow(container, key) {
  const entries = lists.get(container);
  const entry = entries && entries.get(key);
  if (entry) { entry.node.remove(); entries.delete(key); }
}

// 页面上开着的改名输入框（至多一个）
function editInput() {
  return contactsEl.querySelector('input.dept-edit');
}

// 开始改名：名字换成输入框（值是当前的显示名），全选、聚焦
function startEdit(key) {
  const d = deptOf(key);
  const head = d && headOf(key);
  const name = head && head.querySelector('.dept-name');
  if (!name) return;
  editingKey = key;
  const input = el('input', 'dept-edit');
  input.type = 'text';
  input.value = d.name;
  input.addEventListener('keydown', onEditKey);
  input.addEventListener('blur', onEditBlur);
  name.replaceWith(input);
  input.focus();
  input.select();
}

function onEditKey(event) {
  if (event.isComposing) return;   // 组合中的回车是确认输入法候选，不是提交——没上屏的中间值不能存
  if (event.key === 'Enter') {
    event.preventDefault();
    submitEdit();
  } else if (event.key === 'Escape') {
    event.preventDefault();
    endEdit();
  }
}

// 输入框失焦（点到别处）：取消。提交中随后的失焦不当取消
function onEditBlur() {
  if (!submitting) endEdit();
}

// 回车：提交改名。先立“提交中”的标记
function submitEdit() {
  const input = editInput();
  const key = editingKey;
  const d = deptOf(key);
  if (!input || key == null || !d || submitting) return;
  submitting = true;
  clearEditError(input);
  post('/api/department/name', { harness: d.harness, machine: d.machine, name: input.value }).then((res) => {
    submitting = false;
    if (editingKey !== key) return;   // 期间已经取消：这次的结果不再动页面，下一轮轮询见分晓
    if (res.ok) {
      if (saveFailedKey === key) saveFailedKey = null;   // 只清本部门的失败提示；别的部门挂着的提示不跟着清
      endEdit();
      poll();   // 取一次快照：新名字随下一份快照上屏
    } else if (res.status === 400) {
      showEditError(input);   // 名字不合法：输入框不关，改了再回车
    } else {
      saveFailedKey = key;    // 404、500、网络错误：结束编辑，标题栏下留一句
      endEdit();
      poll();
    }
  });
}

// 名字不合法：输入框后面加一段固定文案（上一次的先拿掉）
function showEditError(input) {
  clearEditError(input);
  input.after(el('span', 'dept-error', '名字不合法：最长 40 个字，不能有换行'));
}

function clearEditError(input) {
  const err = input.parentElement && input.parentElement.querySelector('.dept-error');
  if (err) err.remove();
}

// 结束编辑（保存、取消、失败都一样）：把这一行从名单里删掉再 render，让它按新状态重建
function endEdit() {
  const key = editingKey;
  editingKey = null;
  if (key == null) return;
  dropRow(contactsEl, 'd:' + key);
  render();
}

// ---- 部门的 ⋯ 菜单：状态…／删除 harness（Task 13）。zcode 类型的部门才给删除；
// 一次只开一个，点外面（⋯ 按钮自己除外——那是开关）或按 Esc 关 ----

let deptMenuEl = null;   // 开着的 ⋯ 菜单（弹在 body 上，钉在按钮下面）；关着是 null

function closeDeptMenu() {
  if (!deptMenuEl) return;
  deptMenuEl.remove();
  deptMenuEl = null;
  document.removeEventListener('mousedown', onDeptMenuDoc, true);
  document.removeEventListener('keydown', onDeptMenuKey, true);
}

function onDeptMenuDoc(event) {
  // 点在别的 ⋯ 按钮上不在这里关：那是开关，click 里换了菜单再关
  if (deptMenuEl && !deptMenuEl.contains(event.target)
      && !(event.target.closest && event.target.closest('.dept-menu'))) closeDeptMenu();
}

function onDeptMenuKey(event) {
  if (event.key === 'Escape') closeDeptMenu();
}

function openDeptMenu(key, anchor) {
  if (deptMenuEl && deptMenuEl.dataset.dept === key) { closeDeptMenu(); return; }   // 再点同一个 ⋯：收起
  closeDeptMenu();
  const d = deptOf(key);
  if (!d) return;
  const pop = el('div', 'menu-pop');
  pop.dataset.dept = key;
  const item = (label, fn) => {
    const b = el('button', 'menu-item', label);
    b.type = 'button';
    b.addEventListener('click', () => { closeDeptMenu(); fn(); });
    pop.append(b);
  };
  item('状态…', () => openStatusDialog(key));
  if (d.harness === 'zcode') item('删除 harness', () => menuDelete(d));   // 非 zcode 部门不给删
  document.body.append(pop);
  const r = anchor.getBoundingClientRect();
  pop.style.top = (r.bottom + 4) + 'px';
  pop.style.left = Math.max(8, r.right - pop.offsetWidth) + 'px';   // 右缘对齐 ⋯：菜单不伸出左栏
  deptMenuEl = pop;
  document.addEventListener('mousedown', onDeptMenuDoc, true);
  document.addEventListener('keydown', onDeptMenuKey, true);
}

// ================= 通讯录 =================

// 最近活动：有时间的显示相对时间（每轮重算），没有的显示“未知”
function seenLabel(ts) {
  return isTime(ts) ? agoLabel(ts, 'row-sub') : el('span', 'row-sub', '未知');
}

// 一行 agent：第一行是名字、通道方向、有待收时的待收数、叫不醒／异常；第二行是能力描述，右端是
// 最近活动；第三行（只在跑不动时才有）是那笔账的原因
function buildAgentRow(agent) {
  const row = el('button', 'row');
  row.type = 'button';
  row.dataset.pick = agent.name;
  const top = el('span', 'row-line');
  top.append(el('span', 'row-name', agent.name), chip('channel', CHANNEL.get(agent.channel) || agent.channel));
  if (agent.pending > 0) top.append(chip('pending', '待收 ' + agent.pending));
  if (agent.stuck) top.append(chip('stuck', '叫不醒'));
  if (agent.anomaly) top.append(chip('stuck', '异常'));
  const bottom = el('span', 'row-line split');
  bottom.append(el('span', 'row-sub', agent.desc), seenLabel(agent.last_seen));
  row.append(top, bottom);
  // 原因单独占一行、铺满整行：它比芯片长得多（「套餐／额度用尽：…」这类推翻不了的一句话），
  // 塞进第一行会把名字和通道挤走——描述行下面这一行既不遮住别的字段，也让原因是完整可读的
  if (agent.anomaly) row.append(el('span', 'row-line row-anomaly', agent.anomaly.text));
  return row;
}

// ---- 项目分组（第四期）：部门块里的成员按所属项目分桶，每桶前一条小标题 ----

// 注册表里的项目标题（快照 projects 的宽容读）：只留非空字符串，按注册表顺序去重——
// 部门成员分桶的桶序按这一份来（添加成员的下拉已改按部门的 projects，不再用这份）
function projectTitles() {
  const titles = state && Array.isArray(state.projects) ? state.projects : [];
  return Array.from(new Set(titles.filter((t) => typeof t === 'string' && t)));
}

// 项目分组条：一桶成员的小标题。div、不是按钮、不可点；观感与左栏底部「进行中的操作」的
// 标题条一致（.row-group 与 .ops-title 共用一条样式规则）。默认桶的标题传 null，文案「默认」
function buildProjectRow(title) {
  return el('div', 'row-group', title || '默认');
}

// 一个部门的成员按项目分桶：桶序＝注册表里标题出现的先后；project 是 null、空串或不在注册
// 表里的一律归默认桶（桶的标题用 null 表示——注册表里真有个叫「默认」的项目也撞不上键）且殿后。
// 只返回有成员的桶：注册表里有、这个部门没人挂的项目不出标题。返回 [[标题, 该桶成员]…]
function projectBuckets(agents) {
  const titles = projectTitles();
  const known = new Set(titles);
  const byTitle = new Map();
  const fallback = [];
  for (const a of agents) {
    const title = a.project;
    if (typeof title === 'string' && known.has(title)) {
      if (!byTitle.has(title)) byTitle.set(title, []);
      byTitle.get(title).push(a);
    } else {
      fallback.push(a);
    }
  }
  const buckets = [];
  for (const title of titles) {
    if (byTitle.has(title)) buckets.push([title, byTitle.get(title)]);
  }
  if (fallback.length) buckets.push([null, fallback]);
  return buckets;
}

// ---- 在途请求：部门块里的幽灵行与左栏底部的横带（都只从快照派生，页面自己不记状态） ----

// 这一部门在途的成员创建请求：harness 对得上、kind 是 agent 的每条一条（名字还没落进注册表）
function agentRequestsOf(harness) {
  return ((state && state.requests) || []).filter((r) => r.kind === 'agent' && r.harness === harness);
}

// 幽灵行：创建请求在途的“成员”占位——半透明、带状态芯片，不可点。值守记过这笔失败的那一行，
// 底下那行不写“创建请求在途”（早就不是途中的事了）而写失败的原因：还是同一行，不新加结构
function buildGhostRow(req) {
  const row = el('div', 'row ghost');
  const top = el('span', 'row-line');
  top.append(el('span', 'row-name', String(req.name || '')),
             chip(req.state === 'pending' ? 'pending' : '', REQ_STATE.get(req.state) || String(req.state)));
  const bottom = el('span', 'row-line');
  bottom.append(el('span', 'row-sub', req.failed || '创建请求在途'));
  row.append(top, bottom);
  return row;
}

// 虚框部门行：建 harness 还在途的「部门」占位（Task 13）——机器名没探到（新电脑还在连接）
// 显示「<host> · 连接中」（R37）。点它回到那条流程的进度对话框
function buildDeptGhostRow(f) {
  const row = el('div', 'dept-ghost');
  row.append(buildDeptLogo({ harness: f.harness, logo: null }), el('span', 'dept-name', flowName(f)));
  row.title = '点这里看这条新建的进度';
  row.addEventListener('click', () => openFlowDialog(f));
  return row;
}

// 左栏底部的“进行中的操作”横带：快照里每条在途请求一行（kind、名字或部门、两态芯片、取消与
// 重发），加上 harness 流程（建／删）各一行——流程行整行可点，回到那条流程的对话框
function renderOps() {
  const reqs = (state && state.requests) || [];
  const flows = harnessFlows();
  opsEl.hidden = reqs.length === 0 && flows.length === 0;
  syncList(opsRowsEl,
           reqs.map((req) => {
             const label = req.kind === 'harness' ? req.harness : req.name;
             // 判据带 failed：账一记上来（或重发后清掉）这一行要跟着重画——红芯片与原因都从它来
             return ['op:' + req.id, JSON.stringify([req.kind, label, req.state, req.failed || null]),
                     () => buildOpRow(req)];
           }).concat(flows.map((f) => {
             return ['flow:' + f.id, JSON.stringify([f.kind, f.machine, f.host, f.harness,
                                                     currentStep(f).key, currentStep(f).state]),
                     () => buildFlowOpRow(f)];
           })));
}

// 横带里的一行（请求）：两排摆——上排种类与名字，下排状态芯片与动作。名字自己占满一排：
// 挤在同排里 280 像素的左栏只剩三十几个像素，「QRcode_sender」被断成一列三四个字。
// 取消对两态都可用；重发只对已交值守的（pending 的本来就在等值守，挑不动）
// ——有账（failed）也**不**解禁：resend_request 只把 claimed/ 挪回 pending/，对 pending 的请求点下去
// 只会 404；有账只说明上一次失败还没被重做过，等值守干完活或人点取消
function buildOpRow(req) {
  const row = el('div', 'op-row op-req');
  const top = el('div', 'op-top');
  top.append(el('span', 'op-kind', REQ_KIND.get(req.kind) || String(req.kind)),
             el('span', 'op-name',
                String(req.kind === 'harness' ? (req.harness || '') : (req.name || req.harness || ''))));
  row.append(top);
  const acts = el('div', 'op-acts');
  acts.append(chip(req.state === 'pending' ? 'pending' : '', REQ_STATE.get(req.state) || String(req.state)));
  if (req.failed) acts.append(chip('stuck', '创建失败'));
  const cancel = el('button', 'op-btn', '取消');
  cancel.type = 'button';
  cancel.title = '删掉这条请求';
  cancel.addEventListener('click', () => requestAction('/api/request/cancel', req.id, row));
  acts.append(cancel);
  const resend = el('button', 'op-btn', '重发');
  resend.type = 'button';
  resend.title = '挑回 pending，等值守重做';
  resend.disabled = req.state !== 'claimed';
  resend.addEventListener('click', () => requestAction('/api/request/resend', req.id, row));
  acts.append(resend);
  row.append(acts);
  // 原因整行铺开（换行、不把横带撑宽）。排在重发之前，为的是重发照旧是这一行
  // 的最后一个孩子——按钮的位置（最后一个 op-btn）不能因为多了一句话就变
  if (req.failed) row.append(el('span', 'op-anomaly', req.failed));
  return row;
}

// 横带里 harness 流程的一行：没有按钮——取消与重试在对话框里；点整行回到那条流程
function buildFlowOpRow(f) {
  const row = el('div', 'op-row linked');
  const parts = flowParts(f);
  row.append(el('span', 'op-kind', parts.kind), el('span', 'op-name', parts.name));
  row.title = '点这里回到这条流程';
  row.addEventListener('click', () => openFlowDialog(f));
  return row;
}

// 横带上的一条动作（取消／重发）：成败都刷一轮快照——请求的去向以快照为准；失败的那句进底部提示行。
// 该行已有动作在途时忽略再点（双击取消不出第二条 404 提示）：在途标记落在行元素上，快照
// 重画把这行换掉之后标记自然没了
async function requestAction(path, id, row) {
  if (row && row.dataset.busy) return;
  if (row) row.dataset.busy = '1';
  try {
    const res = await post(path, { id: id });
    if (!res.ok) setNotice(res.data && res.data.error ? res.data.error : '没成功，稍后再试');
    else if (res.data && res.data.archived) setNotice('已取消：它的会话已交给值守归档');
    poll();
  } finally {
    if (row) delete row.dataset.busy;
  }
}

// 部门的图标：有 logo 用图（20 像素见方，alt 空——harness 名在 title 里），没有用通用图标：
// 灰底圆角方块，里面是 harness 名的第一个字符（ASCII 字母转大写）
function buildDeptLogo(d) {
  if (d.logo) {
    const img = el('img', 'dept-logo');
    img.src = d.logo;
    img.alt = '';
    img.title = 'harness：' + d.harness;
    return img;
  }
  const first = Array.from(d.harness)[0] || '';
  const box = el('span', 'dept-logo fallback', /[a-z]/.test(first) ? first.toUpperCase() : first);
  box.title = 'harness：' + d.harness;
  return box;
}

// 值守那一行（折叠时整个不渲染）：登记与最近巡检；失联时文字变红，标记在标题栏里。
// 值守自己的模型连续失败（熔断）时多出两行：原因原句、「已暂停派活 …，下次试探 …」，本机部门带「刷新」
function buildDoorkeeperLine(d) {
  const dk = d.doorkeeper;
  const health = el('div', 'harness-health');
  if (!dk.registered) health.textContent = '值守：未登记';
  else if (!isTime(dk.last_patrol)) health.textContent = '值守：还没巡检过';
  else health.append('值守：最近巡检 ', agoLabel(dk.last_patrol));
  if (dk.stale) health.classList.add('stale');
  if (!dk.breaker) return health;
  const box = el('div', 'harness-breaker');
  box.append(health);
  // 原因是 ZCode 应用日志里那句原话：可能很长，自成一行、可折行
  box.append(el('div', 'harness-health stale', '模型故障：' + dk.breaker.reason));
  const line = el('div', 'harness-health stale breaker-line');
  // ago() 给的是「N 分钟前」，这里要的是时长：去掉那个「前」
  line.append('已暂停派活 ' + ago(state.now - dk.breaker.since).replace('前', '') + '，' + breakerWhen(dk.breaker));
  if (dk.probe) {
    const probe = el('button', 'op-btn', '刷新');
    probe.type = 'button';
    probe.title = '让值守下一轮巡检（1 分钟内）就放一条试探，不等排定的时间';
    probe.addEventListener('click', () => probeDoorkeeper(d, probe));
    line.append(probe);
  }
  box.append(line);
  return box;
}

// 下次试探什么时候：点了刷新等下一轮；放出去了还没结果；否则是排定的时刻（按浏览器本地时区）
function breakerWhen(b) {
  if (b.probe_now) return '下一轮巡检就试探';
  if (isTime(b.probe_sent)) return '试探在途';
  return '下次试探 ' + clock(b.next_probe);
}

// 熔断那几行的重画判据：原因、失败轮数、下一轮就试探、试探在途与否、排定的时刻，以及「已暂停派活」的
// 分钟数（它跟着快照走，每过一分钟要换一次字）。没有熔断是 null
function breakerSig(b) {
  return b ? [b.reason, b.fails, b.probe_now, isTime(b.probe_sent), b.next_probe,
              Math.floor((state.now - b.since) / 60)] : null;
}

// 「刷新」：成败都刷一轮快照——熔断那行以快照为准；失败的那句进底部提示行。在途时忽略再点（双击不出
// 第二条提示）：在途标记落在按钮上，快照重画把它换掉之后标记自然没了
async function probeDoorkeeper(d, btn) {
  if (btn.dataset.busy) return;
  btn.dataset.busy = '1';
  try {
    const res = await post('/api/doorkeeper/probe', { harness: d.harness, machine: d.machine });
    if (!res.ok) setNotice(res.data && res.data.error ? res.data.error : '没成功，稍后再试');
    else setNotice('已安排：下一轮巡检（1 分钟内）放一条试探');
    poll();
  } finally {
    delete btn.dataset.busy;
  }
}

// 部门的标题栏：折叠箭头、图标、部门名（只有这三样，没有 harness 名、没有人数）；失联的标记也放在
// 标题里——折叠时它仍要看得见。✎、⋯ 与 ＋ 添加成员 是独立的按钮，不嵌在标题按钮里（按钮里不套按钮）
function buildDepartmentHead(d, isFolded) {
  const dk = d.doorkeeper;
  const key = deptKey(d);
  const head = el('div', 'harness-head');
  head.dataset.dept = key;
  const toggle = el('button', 'dept-toggle');
  toggle.type = 'button';
  toggle.setAttribute('aria-expanded', String(!isFolded));
  toggle.append(el('span', 'caret', isFolded ? '▸' : '▾'), buildDeptLogo(d), el('span', 'dept-name', d.name));
  if (dk.stale) toggle.append(chip('stuck', '失联'));
  if (dk.breaker) toggle.append(chip('stuck', '模型故障'));
  // 折叠时也看得见有几口跑不动了：不改折叠状态，只是把数报在标题上（谁跑不动在展开的行里）
  const n = (d.agents || []).filter((a) => a.anomaly).length;
  if (n > 0) toggle.append(chip('stuck', '异常 ' + n));
  toggle.addEventListener('click', (event) => {
    if (event.target.closest('.dept-edit')) return;   // 点的是改名输入框：算编辑，不算折叠
    if (editingKey === key) return;                   // 正在改名：不当折叠用，免得这一行被冻结着重画不了
    if (collapsed.has(key)) collapsed.delete(key); else collapsed.add(key);
    saveCollapsed();
    render();
  });
  head.append(toggle);
  const rename = el('button', 'dept-rename', '✎');
  rename.type = 'button';
  rename.title = '改名';
  rename.addEventListener('click', () => startEdit(key));
  head.append(rename);
  // ⋯ 菜单：状态…／删除 harness。与改名铅笔同一规矩：鼠标不在标题栏上时不显示
  const menu = el('button', 'dept-menu', '⋯');
  menu.type = 'button';
  menu.title = '部门菜单';
  menu.addEventListener('click', () => openDeptMenu(key, menu));
  head.append(menu);
  const addMember = el('button', 'dept-add', '＋ 添加成员');
  addMember.type = 'button';
  addMember.title = '在这个部门里建一个 agent';
  addMember.addEventListener('click', () => openAgentForm(key));
  head.append(addMember);
  if (saveFailedKey === key) head.append(el('div', 'dept-failed', '没保存成功'));
  if (!isFolded) head.append(buildDoorkeeperLine(d));
  return head;
}

// 左栏：每个部门一个块（标题栏，展开时下面是它的 agent 按项目分桶——每桶一条分组条加成员行；
// 在途的创建请求排成幽灵行垫在全部桶后面），再垫上在途的建 harness 的虚框部门行（删除在途不出
// 虚框行：部门块还挂着）。标题栏的“最近巡检”和行的“最近活动”跟着每一份快照走：重画判据里只放
// “有没有这个时间”，时间戳本身由 retime 每轮换新
function renderContacts() {
  flowsEl.hidden = true;
  newFlowEl.hidden = true;
  newDeptEl.hidden = false;   // 常驻：还没有部门也建得出
  renderOps();
  const rows = [];
  for (const d of state.departments) {
    const dk = d.doorkeeper;
    const key = deptKey(d);
    const folded = collapsed.has(key);
    // 标题栏的重画判据：改名前后、图标、折叠与否、人数、值守三态，以及跑不动的有几口（标题上
    // 那个「异常 N」）。正在改名的这一行沿用上一轮的 sig（输入框和焦点都留着），refresh 也不调
    const sig = JSON.stringify([d.name, d.renamed, d.logo, folded, d.agents.length,
                                dk.registered, isTime(dk.last_patrol), dk.stale,
                                (d.agents || []).filter((a) => a.anomaly).length, breakerSig(dk.breaker)]);
    if (editingKey === key) {
      rows.push(['d:' + key, lastSigOf(contactsEl, 'd:' + key) || sig, () => buildDepartmentHead(d, folded)]);
    } else {
      rows.push(['d:' + key, sig, () => buildDepartmentHead(d, folded), (head) => retime(head, dk.last_patrol)]);
    }
    if (!folded) {
      // 成员按项目分桶（第四期）：每桶先一条分组条、再是它的成员行。成员行的 key/sig 照旧（'a:'+名字），
      // 挪桶只是挪位置不重画；分组条的 key 由 deptKey 与桶标题拼成：部门、桶一对一
      for (const [title, bucket] of projectBuckets(d.agents)) {
        rows.push(['p:' + JSON.stringify([key, title]), title, () => buildProjectRow(title)]);
        for (const a of bucket) {
          // 判据里放的是那笔账的原文（不是「有没有」）：原因换了也要重画，页面每 2 秒轮询一次，
          // 账是新记上来的——不放进来，红芯片与原因行就只在刷新页面时才露面
          rows.push(['a:' + a.name,
                     JSON.stringify([a.desc, a.channel, a.pending, a.stuck, isTime(a.last_seen),
                                     a.anomaly ? a.anomaly.text : null]),
                     () => buildAgentRow(a), (row) => retime(row, a.last_seen)]);
        }
      }
      // 幽灵行照旧垫在全部桶之后：在途的创建请求还没落项目，不进任何桶。判据里带上失败原因：
      // 底下那行写的就是它，账一记上来这一行就得重画
      for (const req of agentRequestsOf(d.harness)) {
        rows.push(['g:' + req.id, JSON.stringify([req.name, req.state, req.failed || null]),
                   () => buildGhostRow(req)]);
      }
    }
  }
  // 在途的建 harness：每条一个虚框部门行，垫在全部部门块后面——部门建好（值守登记或成员
  // 注册回来）之前，它就是通讯录里那个部门的替身
  for (const f of harnessFlows()) {
    if (f.kind !== 'harness') continue;
    rows.push(['f:' + f.id,
               JSON.stringify([f.machine, f.host, f.harness, currentStep(f).key, currentStep(f).state]),
               () => buildDeptGhostRow(f)]);
  }
  showList(contactsEl, rows, '还没有 agent 注册');
  markPicked(contactsEl, picked.contacts);
  renderAgentDetail();
}

// 右栏的 agent 详情；选中的 agent 不在了（记录被删）就回到提示
function renderAgentDetail() {
  const agent = state.departments.flatMap((d) => d.agents).find((a) => a.name === picked.contacts);
  if (!agent) { showEmpty('点左边的一个 agent，看它的详情'); return; }
  showPane('agent');
  setText($('agent-name'), agent.name);
  setText($('agent-desc'), agent.desc);
  setText($('agent-channel'), CHANNEL.get(agent.channel) || agent.channel);
  setText($('agent-pending'), String(agent.pending));
  setAgo($('agent-seen'), agent.last_seen, '未知');
  setText($('agent-stuck'), agent.stuck ? '是' : '否');
  // 运行异常那一行（spec §5.6 的第四处，与联系人行的红芯片是同一笔账）：有账写原因、有时刻的
  // 括号里跟上相对时间；没有账写「无」。相对时间这里要的是字符串，用 ago() 现算——agoLabel()
  // 给的是带 data-ago 的元素，拼进字符串会得到 "[object HTMLSpanElement]"。这一整块每次渲染
  // 都重跑（renderAgentDetail 跟着每份快照走），所以现算的文字每轮都新，不登记 data-ago 也不旧
  setText($('agent-anomaly'),
          agent.anomaly ? agent.anomaly.text + (isTime(agent.anomaly.ts)
                                                ? '（' + ago(state.now - agent.anomaly.ts) + '）' : '')
                        : '无');
  setText($('agent-session'), agent.session_id == null ? '未知' : String(agent.session_id));
  setText($('agent-enrolled'), isTime(agent.enrolled_at) ? clock(agent.enrolled_at, true) : '未知');
  const flows = agent.groups.map((id) => id.split(',').join('、'));
  setText($('agent-groups'), flows.length ? flows.join('、') : '未接线');
  // 连线／拆线两个按钮的可用与否：除自己之外一个 agent 都没有（没什么可接的）时「连线到…」灰着；
  // 没有双向直连的相手时「拆线…」灰着——单向的边在界面上拆不掉（那是终端 disconnect 的活）
  const others = allAgents().filter((a) => a.name !== agent.name);
  wireEl.disabled = others.length === 0;
  unwireEl.disabled = !others.some((a) => isDirect(agent.name, a.name));
}
