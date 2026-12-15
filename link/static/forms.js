'use strict';

// ================= 弹层表单与写操作 =================

// 快照里的全部 agent（建群的候选名单、重名检查的口径）
function allAgents() {
  return state ? state.departments.flatMap((d) => d.agents) : [];
}

// ---- 底部的提示行：动作的结果（有残留、没成功）不挡路，点一下就收，15 秒后自己也收 ----

function setNotice(text) {
  clearTimeout(noticeTimer);
  if (!text) { noticeEl.hidden = true; return; }
  setText(noticeEl, text);
  noticeEl.hidden = false;
  noticeTimer = setTimeout(() => { noticeEl.hidden = true; }, 15000);
}

// ---- 删除（详情视图里的危险动作：先原生 confirm 二次确认） ----

async function deleteAgentClick() {
  const name = picked.contacts;
  if (deleteBusy || !state || !name) return;
  if (!allAgents().some((a) => a.name === name)) return;
  if (!confirm('删除 ' + name + '？它的记录、收件箱与接线都会删掉，不能恢复')) return;
  deleteBusy = true;
  deleteEl.disabled = true;
  const res = await post('/api/agent/delete', { name: name });
  deleteBusy = false;
  deleteEl.disabled = false;
  if (res.ok) {
    // 有删不掉的残留（文件被别的进程占着）：留一句提示，行照常消失
    const left = res.data && Array.isArray(res.data.leftovers) ? res.data.leftovers : [];
    if (left.length > 0) setNotice('有 ' + left.length + ' 个文件没删掉（被占用），稍后再删一次');
  } else {
    // 404：可能已被别的窗口删了；网络错误也留一句。成败都刷：行去没去以快照为准
    setNotice(res.data && res.data.error ? res.data.error : '没删掉，稍后再试');
  }
  poll();
}

// ---- 弹层的骨架：Esc 关、点表单外的遮罩关；提交在途时都不关 ----

// 提交在途时点「取消」＝建好就收回：sendForm 收到这个意图后，POST 回来就把刚建出来的请求取消掉
let cancelAfterSend = false;

function closeModal() {
  if (modalBusy) return;
  openFlowId = null;   // 流程对话框跟着关（开着的若是别的表单，这个置空没有影响）
  modalEl.textContent = '';
  modalEl.hidden = true;
  document.removeEventListener('keydown', onModalKey);
  cancelAfterSend = false;      // 弹层一关，收回的意图跟着作废
}

function onModalKey(event) {
  if (event.isComposing) return;   // 组合中的 Esc 是撤销输入法候选，不当关
  if (event.key === 'Escape') { event.preventDefault(); closeModal(); }
}

function openModal(form) {
  openFlowId = null;   // 开别的东西先把流程对话框的记账放掉：watchFlows 不再替它重画或自关
  modalEl.textContent = '';
  modalEl.append(form);
  modalEl.hidden = false;
  document.addEventListener('keydown', onModalKey);
  const first = form.querySelector('input');
  if (first) first.focus();
}

// 一张弹层表单的公共骨架：标题、副题、若干字段、错误行、按钮排。提交只走按钮与回车（原生 submit 一律
// 拦下）；回车在 textarea 里是换行、在 select 上是展开选项列表、组合中的回车是确认输入法候选——都不当提交
function buildForm(title, sub, fields, submitLabel, onSubmit) {
  const form = el('form', 'modal');
  form.addEventListener('submit', (event) => event.preventDefault());
  form.append(el('h2', '', title));
  // 副题节点先建出来、留个引用（返回对象里的 sub）：拆线弹层的说明要跟着换人就地改；没传 sub 的弹层不摆它
  const subEl = sub ? el('div', 'form-sub', sub) : null;
  if (subEl) form.append(subEl);
  for (const field of fields) form.append(field);
  const error = el('div', 'form-error');
  error.hidden = true;
  const actions = el('div', 'form-actions');
  const cancel = el('button', 'btn', '取消');
  cancel.type = 'button';
  cancel.addEventListener('click', closeModal);
  const submit = el('button', 'btn primary', submitLabel);
  submit.type = 'button';
  submit.addEventListener('click', onSubmit);
  actions.append(cancel, submit);
  form.append(error, actions);
  form.addEventListener('keydown', (event) => {
    if (event.isComposing) return;   // 组合中的回车是确认输入法候选，不是提交——没上屏的中间值不能发
    // 焦点在取消/提交按钮上时走按钮的原生行为（click 触发各自的监听），这里不再抢一次提交；
    // select（项目下拉）上的回车走原生行为：展开选项列表，不当提交
    if (event.key === 'Enter' && event.target.tagName !== 'TEXTAREA'
        && event.target.tagName !== 'BUTTON' && event.target.tagName !== 'SELECT') {
      event.preventDefault();
      onSubmit();
    }
  });
  return { form, error, submit, sub: subEl, cancel };
}

// 表单的错误行：写一句、亮出来（表单不关，改了再交）
function formError(parts, text) {
  setText(parts.error, text);
  parts.error.hidden = false;
}

// 提交一张表单：POST 成了关弹层、立刻刷一轮快照；败了把那句 error 正文留在错误行里。
// onOk（可选）在成功刷快照前调一次（排布图换选中的工作流编号）；cancelPath（可选）给了它，
// 提交在途时点取消＝建好就收回
function sendForm(path, body, parts, onOk, cancelPath) {
  if (modalBusy) return;
  modalBusy = true;
  cancelAfterSend = false;                 // 每次提交都从“没打算收回”开始
  parts.submit.disabled = true;
  parts.error.hidden = true;
  post(path, body).then((res) => {
    modalBusy = false;
    parts.submit.disabled = false;
    if (res.ok) {
      const rid = res.data && res.data.id;
      const recalled = cancelAfterSend && cancelPath && rid;
      closeModal();
      if (onOk) onOk();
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

// ---- 添加成员：部门块标题栏的 ＋ 添加成员 ----

// 已注册 agent 的名字（重名检查的口径）
function agentNames() {
  return new Set(allAgents().map((a) => a.name));
}

// 在途的成员创建请求里的名字
function pendingAgentNames() {
  return new Set(((state && state.requests) || [])
    .filter((r) => r.kind === 'agent' && r.name).map((r) => r.name));
}

// 名字的客户端预检（即时校验只是预检，服务端仍是权威）：字符集与长度、保留名、分隔符、
// 与现有 agent 或在途创建请求重名——名单都来自快照
function agentNameProblem(name) {
  if (!name) return null;                                        // 空着先不报：提交按钮灰着
  if (name.length > 80) return '名字太长：最多 80 个字';
  if (!/^[A-Za-z0-9_-]+$/.test(name)) return '名字只含字母、数字、下划线、连字符';
  if (name === 'link') return '名字不能叫 link';
  if (name.indexOf('__') >= 0) return '名字里不能含 "__"：它是边文件名里的分隔符';
  if (agentNames().has(name)) return '名字已被占用：' + name;
  if (pendingAgentNames().has(name)) return '名字已有创建请求在途：' + name;
  return null;
}

// 手填的能力清单：一行一条 名字=说明（按第一个 = 分开，两头去空白，空行跳过）
function parseCaps(text) {
  const caps = [];
  for (const line of text.split('\n')) {
    const raw = line.trim();
    if (!raw) continue;
    const eq = raw.indexOf('=');
    const cap = eq >= 0 ? { name: raw.slice(0, eq).trim(), desc: raw.slice(eq + 1).trim() } : null;
    if (!cap || !cap.name || !cap.desc) return { problem: '要写成 名字=说明：' + raw, caps: null };
    caps.push(cap);
  }
  return { problem: null, caps: caps };
}

// 一项能力的客户端预检（镜像 ask 的规则：名字 1–40 字、文字数字下划线连字符、不以 - 开头；说明非空、不超过 200 字）
function capProblem(cap) {
  if (!cap.name || cap.name.length > 40 || cap.name.startsWith('-') ||
      !/^[\p{L}\p{N}_-]+$/u.test(cap.name)) {
    return '能力名不合法：“' + cap.name + '”';
  }
  if (!cap.desc.trim()) return '说明不能为空：“' + cap.name + '”';
  if (cap.desc.length > 200) return '说明不能超过 200 字：“' + cap.name + '”';
  return null;
}

function openAgentForm(key) {
  const d = deptOf(key);
  if (!d || modalBusy) return;
  // 名字：即时校验
  const nameInput = el('input');
  nameInput.type = 'text';
  nameInput.maxLength = 80;
  nameInput.autocomplete = 'off';
  nameInput.spellcheck = false;
  const nameError = el('div', 'field-error');
  nameError.hidden = true;
  const nameBox = el('div', 'field');
  nameBox.append(el('div', 'field-label', '名字'), nameInput, nameError);
  // 说明：多行，不超过 500 字
  const descInput = el('textarea');
  descInput.maxLength = 500;
  const descBox = el('div', 'field');
  descBox.append(el('div', 'field-label', '说明'), descInput);
  // 项目（第四期）：跨机器那期起按部门的机器取（快照 departments[].projects）——这个部门能挂
  // 的项目一项一个；第一项「默认（不选）」的值是空串——服务端把空串归默认档。下拉不需要校验：
  // 值不是空串就是注册表里的标题
  const projectInput = el('select');
  const noProject = el('option', '', '默认（不选）');
  noProject.value = '';
  projectInput.append(noProject);
  for (const title of (Array.isArray(d.projects) ? d.projects : [])) {
    if (typeof title !== 'string' || !title) continue;
    const option = el('option', '', title);
    option.value = title;
    projectInput.append(option);
  }
  const projectBox = el('div', 'field');
  projectBox.append(el('div', 'field-label', '项目'), projectInput);
  // 能力档：手填／自动
  const manualInput = el('input');
  manualInput.type = 'radio';
  manualInput.name = 'caps-mode';
  manualInput.checked = true;
  const manualLabel = el('label', 'radio');
  manualLabel.append(manualInput, '手填');
  const autoInput = el('input');
  autoInput.type = 'radio';
  autoInput.name = 'caps-mode';
  const autoLabel = el('label', 'radio');
  autoLabel.append(autoInput, '自动');
  const radios = el('div', 'radios');
  radios.append(manualLabel, autoLabel);
  const modeBox = el('div', 'field');
  modeBox.append(el('div', 'field-label', '能力'), radios);
  // 手填的清单：一行一条 名字=说明，最多 20 条
  const capsInput = el('textarea');
  capsInput.placeholder = '一行一条：名字=说明';
  const capsBox = el('div', 'field');
  capsBox.append(el('div', 'field-label', '能力清单（最多 20 条）'), capsInput);
  // 切到自动：清单收起来，说明预填“<部门名> 仓库代言人”（可改）——空着才填，不盖掉手打的
  const syncMode = () => {
    capsBox.hidden = autoInput.checked;
    if (autoInput.checked && !descInput.value) descInput.value = d.harness + ' 仓库代言人';
  };
  manualInput.addEventListener('change', syncMode);
  autoInput.addEventListener('change', syncMode);
  const parts = buildForm('添加成员', '加进部门：' + d.name, [nameBox, descBox, projectBox, modeBox, capsBox], '提交', doSubmit);
  function doSubmit() {
    if (modalBusy) return;
    const name = nameInput.value;
    if (!name) { formError(parts, '名字还没填'); return; }
    const problem = agentNameProblem(name);
    if (problem) { formError(parts, problem); return; }
    if (descInput.value.length > 500) { formError(parts, '说明不能超过 500 字'); return; }
    const capsMode = autoInput.checked ? 'auto' : 'manual';
    let caps = null;
    if (capsMode === 'manual') {
      const parsed = parseCaps(capsInput.value);
      if (parsed.problem) { formError(parts, parsed.problem); return; }
      if (parsed.caps.length > 20) { formError(parts, '能力项最多 20 条'); return; }
      for (const cap of parsed.caps) {
        const fault = capProblem(cap);
        if (fault) { formError(parts, fault); return; }
      }
      caps = parsed.caps;
    }
    // auto 时 caps 忽略（服务端不校验也不落盘）：字段仍要带上，接口按缺字段算 400。
    // project 空串＝默认档，服务端把空串归 None；machine 是部门的机器（跨机器那期起带上：
    // 对面部门的成员建到对面去，缺席按本机）
    sendForm('/api/agent/create',
             { harness: d.harness, machine: d.machine_id, name: name, desc: descInput.value,
               project: projectInput.value, caps_mode: capsMode, caps: caps },
             parts, null, '/api/request/cancel');
  }
  // 提交在途时「取消」关不掉弹层（closeModal 被 modalBusy 挡着），改成“建好就收回”：
  // 点一下就地变成「正在收回…」，POST 回来 sendForm 自己按这个意图取消那条请求
  parts.cancel.addEventListener('click', () => {
    if (!modalBusy) return;        // 不在途：那一刻还没有请求可撤，走原来的监听（closeModal）
    cancelAfterSend = true;
    parts.cancel.disabled = true;
    parts.cancel.textContent = '正在收回…';
  });
  const sync = () => {
    const problem = agentNameProblem(nameInput.value);
    setText(nameError, problem || '');
    nameError.hidden = !problem;
    parts.submit.disabled = !nameInput.value || problem !== null;
  };
  nameInput.addEventListener('input', sync);
  sync();
  openModal(parts.form);
}

// ---- 新建 harness：通讯录底部常驻的 ＋ 新建 harness（Task 13）----

// 本机已有 zcode（提交的预检，服务端仍是权威）：现有部门 ∪ 在途的建 harness 请求。删除在途
// 的时候部门块还挂着（值守登记没注销），天然挡住——那时也建不出第二个
function localZcodeTaken() {
  const depts = state ? state.departments : [];
  if (depts.some((d) => d.machine_id === 'local' && d.harness === 'zcode')) return true;
  return harnessFlows().some((f) => f.kind === 'harness' && f.machine === 'local' && f.harness === 'zcode');
}

function openHarnessForm() {
  if (modalBusy || !state) return;
  // 机器：本机／连过的机器里 phase 是 idle 的（各带 ssh 目标）／另一台电脑。正在建、就绪、
  // 等密码的机器不在重新建的下拉里
  const machineInput = el('select');
  const localName = localMachineName();
  const localOpt = el('option', '', '本机' + (localName ? '（' + localName + '）' : ''));
  localOpt.value = 'local';
  machineInput.append(localOpt);
  for (const m of knownMachines()) {
    if (m.phase !== 'idle') continue;
    const opt = el('option', '', m.machine + '（' + (m.host || 'ssh 目标未知') + '）');
    opt.value = m.machine;
    machineInput.append(opt);
  }
  const newOpt = el('option', '', '另一台电脑');
  newOpt.value = 'new';
  machineInput.append(newOpt);
  const machineError = el('div', 'field-error');
  machineError.hidden = true;
  const machineBox = el('div', 'field');
  machineBox.append(el('div', 'field-label', '机器'), machineInput, machineError);
  // 机器类型：默认「另一台电脑（装 ZCode）」；选「本 ZCode 的 ssh 项目源」时收起机器下拉、
  // 改填机器名（对面 ssh 项目源的名字），ssh 目标／端口／密钥照填
  const kindOther = el('input');
  kindOther.type = 'radio';
  kindOther.name = 'harness-machine-kind';
  kindOther.value = '';
  kindOther.checked = true;
  const kindSource = el('input');
  kindSource.type = 'radio';
  kindSource.name = 'harness-machine-kind';
  kindSource.value = 'source';
  const kindLabelOther = el('label', 'radio');
  kindLabelOther.append(kindOther, '另一台电脑（装 ZCode）');
  const kindLabelSource = el('label', 'radio');
  kindLabelSource.append(kindSource, '本 ZCode 的 ssh 项目源');
  const kindRadios = el('div', 'radios');
  kindRadios.append(kindLabelOther, kindLabelSource);
  const kindBox = el('div', 'field');
  kindBox.append(el('div', 'field-label', '机器类型'), kindRadios);
  // ssh 目标／端口／密钥：只选「另一台电脑」或「本 ZCode 的 ssh 项目源」时出现——连过的机器
  // 这三样从机器记录里带，不用再填
  const hostInput = el('input');
  hostInput.type = 'text';
  hostInput.placeholder = '用户@主机（或 ~/.ssh/config 里的别名）';
  hostInput.autocomplete = 'off';
  hostInput.spellcheck = false;
  const hostBox = el('div', 'field new-machine-only');
  hostBox.append(el('div', 'field-label', 'ssh 目标'), hostInput);
  // 机器名：只选「本 ZCode 的 ssh 项目源」时出现（排在 hostInput 之后，不改变 text input 的顺序）
  const nameInput = el('input');
  nameInput.type = 'text';
  nameInput.placeholder = '例如 171docker';
  nameInput.autocomplete = 'off';
  nameInput.spellcheck = false;
  const nameBox = el('div', 'field source-only');
  nameBox.hidden = true;
  nameBox.append(el('div', 'field-label', '机器名'), nameInput);
  const portInput = el('input');
  portInput.type = 'text';
  portInput.placeholder = '默认 22';
  portInput.autocomplete = 'off';
  const portBox = el('div', 'field new-machine-only');
  portBox.append(el('div', 'field-label', '端口'), portInput);
  const keyInput = el('select');
  const autoKey = el('option', '', '自动（link 挑第一把）');
  autoKey.value = '';
  keyInput.append(autoKey);
  for (const name of (state.pubkeys || [])) {   // R36：快照带来的只是公钥的名字，没有密钥内容
    const opt = el('option', '', name);
    opt.value = name;
    keyInput.append(opt);
  }
  const newKey = el('option', '', '新建一把');
  newKey.value = 'new';
  keyInput.append(newKey);
  const keyBox = el('div', 'field new-machine-only');
  keyBox.append(el('div', 'field-label', '密钥'), keyInput);
  // harness 类型：现在只有 zcode
  const typeInput = el('input');
  typeInput.type = 'radio';
  typeInput.checked = true;
  const typeLabel = el('label', 'radio');
  typeLabel.append(typeInput, 'zcode');
  const typeBox = el('div', 'field');
  typeBox.append(el('div', 'field-label', 'harness 类型'), typeLabel);
  const parts = buildForm('新建 harness',
                          '建好后在对话框里给你一段话，贴进那台机器的 ZCode 新会话，守护会话就有了。',
                          [machineBox, kindBox, hostBox, nameBox, portBox, keyBox, typeBox], '提交', doSubmit);
  const machineKind = () => (kindSource.checked ? 'source' : '');
  function doSubmit() {
    if (modalBusy) return;
    if (machineKind() === 'source') {
      const name = nameInput.value.trim();
      if (!name) { formError(parts, '请填机器名'); return; }
      const host = hostInput.value.trim();
      if (!host) { formError(parts, '请填 ssh 目标'); return; }
      const body = { harness: 'zcode', machine: name, machine_kind: 'source', host: host };
      const port = portInput.value.trim();
      if (port && (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535)) {
        formError(parts, '端口要是 1 到 65535 的数字');
        return;
      }
      if (port) body.port = Number(port);
      if (keyInput.value) body.key = keyInput.value;
      sendForm('/api/harness/create', body, parts);
      return;
    }
    const which = machineInput.value;
    if (which === 'local' && localZcodeTaken()) { formError(parts, '本机已有 zcode，要先删除才能新建'); return; }
    // machine 与 harness 两个键永远都发（接口的必备键）；连过的机器另带 machine_id，服务端
    // 按它对回机器记录、host／port 从记录里取
    const body = { harness: 'zcode', machine: which === 'local' ? 'local' : 'new' };
    if (which === 'new') {
      const host = hostInput.value.trim();
      if (!host) { formError(parts, '请填 ssh 目标'); return; }
      body.host = host;
      const port = portInput.value.trim();
      if (port && (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535)) {
        formError(parts, '端口要是 1 到 65535 的数字');
        return;
      }
      if (port) body.port = Number(port);
      if (keyInput.value) body.key = keyInput.value;   // 空＝不传（ssh 默认那把）；'new'＝现建一把
    } else if (which !== 'local') {
      body.machine_id = which;
    }
    sendForm('/api/harness/create', body, parts);
  }
  const sync = () => {
    const source = machineKind() === 'source';
    const only = machineInput.value === 'new';
    machineBox.hidden = source;
    for (const box of [hostBox, portBox, keyBox]) box.hidden = source ? false : !only;
    nameBox.hidden = !source;
    const taken = !source && machineInput.value === 'local' && localZcodeTaken();
    setText(machineError, taken ? '本机已有 zcode，要先删除才能新建' : '');
    machineError.hidden = !taken;
    parts.submit.disabled = source
      ? (!nameInput.value.trim() || !hostInput.value.trim())
      : (taken || (only && !hostInput.value.trim()));
  };
  machineInput.addEventListener('change', sync);
  kindOther.addEventListener('change', sync);
  kindSource.addEventListener('change', sync);
  hostInput.addEventListener('input', sync);
  nameInput.addEventListener('input', sync);
  sync();
  openModal(parts.form);
}

// ---- harness 流程的对话框：新建的进度与删除的收尾（Task 13）----

let openFlowId = null;        // 开着的流程对话框对应的那条流程；那条流程没了对话框自关，关掉置 null
let flowSig = '';             // 开着的那条上次画时的摘要：步骤推进了才重画，不每 2 秒闪一次
const autoOpened = new Set(); // 自动开过对话框的删除流程（页面加载时已有在途删除：各自动开一次）

function flowSigOf(f) {
  return JSON.stringify([f.kind, f.steps, f.text]);
}

function openFlowDialog(f) {
  if (modalBusy) return;
  openModal(buildFlowDialog(f));   // openModal 会清 openFlowId：下面两句要在它后面
  openFlowId = f.id;
  flowSig = flowSigOf(f);
}

// 每轮快照后调（render）：开着的对话框按最新状态重画；那条流程没了（贴话完成、兜底删掉）自关；
// 页面加载时已有在途的删除，自动打开一次——界面重启后的删除就是从这里续上的
function watchFlows() {
  const flows = harnessFlows();
  const open = openFlowId ? flows.find((f) => f.id === openFlowId) : null;
  if (openFlowId && !open) {
    openFlowId = null;
    if (!modalBusy) closeModal();
  }
  for (const f of flows) {
    if (f.kind !== 'harness-delete' || autoOpened.has(f.id)) continue;
    if (openFlowId || modalBusy) continue;   // 别的对话框开着：下一轮快照再试
    autoOpened.add(f.id);
    openFlowDialog(f);
  }
  if (open && flowSigOf(open) !== flowSig) {   // 步骤推进了（或那段话出来了）：按新状态重画
    modalEl.textContent = '';
    modalEl.append(buildFlowDialog(open));
    flowSig = flowSigOf(open);
  }
}

// 那段话进剪贴板：clipboard 在无头或旧环境可能没有、也可能被拒。成功后按钮短暂变
// 「已复制」（约 1.5 秒后复原）——点了没回音像没生效；失败在那段话下面留一行提示，
// 操作者手动选中一样能复制
async function copyText(text, copy, hint) {
  let copied = false;
  if (navigator.clipboard) {
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch (e) { copied = false; }   // 被拒（权限、焦点）：走下面的失败提示
  }
  if (copied) {
    copy.textContent = '已复制';
    setTimeout(() => { copy.textContent = '复制这段话'; }, 1500);
    if (hint) hint.hidden = true;
  } else if (hint) {
    setText(hint, '复制失败：请手动选中这段话复制');
    hint.hidden = false;
  }
}

// 进度／删除对话框的骨架：标题、步骤（失败那步带原因），新建失败时的重试与取消，删除的那段话、
// 复制与兜底，最后是关闭。它不是表单：回车、遮罩与 Esc 的关闭都走弹层骨架的公共做法
function buildFlowDialog(f) {
  const form = el('form', 'modal');
  form.addEventListener('submit', (event) => event.preventDefault());
  form.append(el('h2', '', (f.kind === 'harness-delete' ? '删 harness：' : '建 harness：') + flowName(f)));
  const stepsBox = el('div', 'flow-steps');
  for (const s of f.steps) {
    const line = el('div', 'flow-step ' + s.state);
    const mark = s.state === 'done' ? '✓' : s.state === 'failed' ? '×' : s.state === 'now' ? '●' : '○';
    line.append(el('span', 'flow-mark', mark), el('span', 'flow-step-name', FLOW_STEP.get(s.key) || s.key));
    if (s.note) line.append(el('span', 'flow-note', s.note));   // 失败的原因、等同步时的「router 不在线」
    stepsBox.append(line);
  }
  form.append(stepsBox);
  const parts = { form: form, error: el('div', 'form-error'), hint: el('div', 'flow-note') };
  parts.error.hidden = true;
  parts.hint.hidden = true;   // 「正在取消…」这类过程中的提示行：取消的 POST 在途时才亮
  if (f.text) {
    // 那段话（opening_text／leave_text）：白纸黑字摆出来，复制按钮整段进剪贴板
    form.append(el('div', 'form-sub', f.kind === 'harness-delete'
                   ? '把下面这段话贴给守护会话：在它那个会话里原样粘贴、发送。'
                   : '把下面这段话贴进那台机器的 ZCode 新会话：新建一个会话，原样粘贴、发送。'));
    form.append(el('div', 'flow-text', f.text));
    const copy = el('button', 'btn', '复制这段话');
    copy.type = 'button';
    const copyHint = el('div', 'flow-note');   // 复制失败的提示行：失败才亮（不用 form-error——
    copyHint.hidden = true;                     // 对话框的表单错误行另有其用，选择器别撞上）
    copy.addEventListener('click', () => copyText(f.text, copy, copyHint));
    form.append(copy, copyHint);
  }
  const actions = el('div', 'form-actions');
  const step = currentStep(f);
  if (f.kind !== 'harness-delete' && step.state === 'failed') {
    const retry = el('button', 'btn', '重试');
    retry.type = 'button';
    retry.addEventListener('click', () => retryFlow(f, parts, retry));
    const cancel = el('button', 'btn', '取消');
    cancel.type = 'button';
    cancel.addEventListener('click', () => cancelFlow(f, parts, cancel));
    actions.append(retry, cancel);
  }
  if (f.kind === 'harness-delete') {
    const force = el('button', 'btn danger', '守护会话不在了，直接删记录');
    force.type = 'button';
    force.addEventListener('click', () => forceDelete(f, parts, force));
    actions.append(force);
  }
  const close = el('button', 'btn', '关闭');
  close.type = 'button';
  close.addEventListener('click', closeModal);
  actions.append(close);
  form.append(parts.error, parts.hint, actions);
  return form;
}

// 流程对话框的三个动作（重试／取消／兜底）共用一个在途标记：快速双击会对同一条请求
// 起两个流程线程对着跑（取消的第二下得 404、闪一句「没有这个请求」）。标记放在模块级
// 而不是按钮上——watchFlows 在快照推进时会整幅重画对话框，按钮上的标记跟着丢了
let flowBusy = false;

// 失败那步的重试：清掉失败与原因，流程线程从断点接上——新状态随下一份快照上屏，对话框跟着重画
async function retryFlow(f, parts, btn) {
  if (flowBusy) return;
  flowBusy = true;
  btn.disabled = true;
  parts.error.hidden = true;
  try {
    const res = await post('/api/harness/retry', { id: f.id });
    if (!res.ok) formError(parts, res.data && res.data.error ? res.data.error : '没重试成，稍后再试');
    poll();
  } finally {
    flowBusy = false;
    btn.disabled = false;
  }
}

// 失败那步的取消：删掉这条请求——流程从快照里消失，对话框自关（登记没动过：本来的样子还在）。
// 取消的 POST 失败（网络断、status 0）时对话框停在失败态，照 retryFlow 补一行失败反馈，
// 不能一声不吭地把按钮留在一动不动的对话框里。远端机器的取消会在 HTTP 线程里同步跑真 ssh
// （对面不在线时 ConnectTimeout 10 秒起步）：点了先在下面显示一行「正在取消…」，返回后再按结果更新
async function cancelFlow(f, parts, btn) {
  if (flowBusy) return;
  flowBusy = true;
  btn.disabled = true;
  parts.error.hidden = true;
  setText(parts.hint, '正在取消…');
  parts.hint.hidden = false;
  try {
    const res = await post('/api/harness/cancel', { id: f.id });
    parts.hint.hidden = true;
    if (!res.ok) formError(parts, res.data && res.data.error ? res.data.error : '没取消成，稍后再试');
    poll();
  } finally {
    flowBusy = false;
    btn.disabled = false;
  }
}

// 兜底：守护会话不在了，直接删记录。点了再确认一次（那几个 ZCode 会话要你自己归档）。
// 409 是登记没删成（文件被占用）——错误留在对话框里、对话框不关；404 是请求已经不在了——对话框关；
// 成功时流程从快照里消失，对话框自关
async function forceDelete(f, parts, btn) {
  if (flowBusy) return;
  if (!confirm('那几个 ZCode 会话要你自己归档。确定直接删记录？')) return;
  flowBusy = true;
  btn.disabled = true;
  parts.error.hidden = true;
  try {
    const res = await post('/api/harness/delete/force', { id: f.id });
    if (res.ok) { poll(); return; }
    if (res.status === 404) { closeModal(); poll(); return; }
    formError(parts, res.data && res.data.error ? res.data.error : '没删掉，稍后再试');
  } finally {
    flowBusy = false;
    btn.disabled = false;
  }
}

// ⋯ → 删除 harness：先原生 confirm（列出一并删掉的 agent 名，写明三件事），确认了才 POST。
// 400／404（删除已在途、没有登记）不弹第二次确认、也不开对话框：把原因放进底部提示行；成功的
// 删除不用自己开对话框——那条 harness-delete 流程一出现在快照里，watchFlows 就把它打开了。
// 在途的删除再点这个菜单：直接回到删除对话框（后端对第二条删除回 400，不发）
function menuDelete(d) {
  if (modalBusy) return;
  const inflight = harnessFlows().find((f) => f.kind === 'harness-delete'
                                         && f.harness === d.harness
                                         && f.machine === d.machine_id);
  if (inflight) { openFlowDialog(inflight); return; }
  const names = d.agents.map((a) => a.name).join('、');
  if (!confirm('删除 ' + d.name + '？会一并删除它的 ' + d.agents.length + ' 个 agent' +
               (names ? '（' + names + '）' : '') +
               '：会话归档、记录清掉；对面电脑上的代码和数据留着，钩子配置会卸掉。')) return;
  post('/api/harness/delete', { machine: d.machine_id, harness: d.harness }).then((res) => {
    if (!res.ok) setNotice(res.data && res.data.error ? res.data.error : '没删成，稍后再试');
    poll();
  });
}

// ---- 状态对话框：⋯ → 状态…（机器、守护会话、成员、同步健康）----

function openStatusDialog(key) {
  const d = deptOf(key);
  if (!d || modalBusy) return;
  const form = el('form', 'modal');
  form.addEventListener('submit', (event) => event.preventDefault());
  form.append(el('h2', '', '状态 · ' + d.name));
  const rows = el('div', 'status-rows');
  const row = (label, value, bad) => {
    const line = el('div', 'status-row');
    line.append(el('span', 'status-label', label), el('span', 'status-value' + (bad ? ' bad' : ''), value));
    return line;
  };
  // 机器：本机给计算机名，对面给机器名与 ssh 目标
  const m = d.machine_id === 'local' ? null : knownMachines().find((m) => m.machine === d.machine_id);
  rows.append(row('机器', d.machine_id === 'local' ? '本机（' + d.machine + '）'
                                        : d.machine + ' · ' + (m && m.host ? m.host : '—')));
  // 守护会话：在线／失联按快照的 stale；「最近巡检 N 秒前」对面的 last_patrol 要补上时钟差再换算
  const dk = d.doorkeeper;
  const offset = d.sync && typeof d.sync.clock_offset === 'number' ? d.sync.clock_offset : 0;
  let dkText;
  if (!dk.registered) dkText = '未登记';
  else if (!isTime(dk.last_patrol)) dkText = (dk.stale ? '失联 · ' : '在线 · ') + '还没巡检过';
  else dkText = (dk.stale ? '失联 · 最近巡检 ' : '在线 · 最近巡检 ') + ago(state.now - (dk.last_patrol + offset));
  rows.append(row('守护会话', dkText, dk.stale));
  rows.append(row('成员', d.agents.length + ' 个 agent'));
  // 同步：本机「—」；对面按机器记录里 router 那组健康——「正常 · N 秒前」或红字「断开 · 原因」
  const s = d.sync;
  let syncText = '—';
  let syncBad = false;
  if (s) {
    if (s.state === 'online' && isTime(s.last_sync)) syncText = '正常 · ' + ago(state.now - s.last_sync);
    else if (s.state === 'offline') { syncText = '断开 · ' + (s.reason || '原因不明'); syncBad = true; }
    else syncText = '还没同步过';
  }
  rows.append(row('同步', syncText, syncBad));
  // 对面时钟差超过阈值（clock_warn 从快照来，页面不抄常数）：多一行「请校时」
  if (s && isTime(s.clock_offset) && Math.abs(s.clock_offset) > state.clock_warn) {
    rows.append(el('div', 'status-clock', '对面时钟差 ' + Math.round(Math.abs(s.clock_offset)) + ' 秒，请校时'));
  }
  form.append(rows);
  const actions = el('div', 'form-actions');
  const close = el('button', 'btn', '关闭');
  close.type = 'button';
  close.addEventListener('click', closeModal);
  actions.append(close);
  form.append(actions);
  openModal(form);
}

// ---- 新建工作流：工作流页的 ＋ 新建工作流（提交前本地算合并预告） ----

// 合并预告：快照的工作流本是不相交的连通块——选中成员落在哪些块，那些块的成员连同选中成员的并集，
// 就是建好之后的整个工作流（本地预估；真正的名单以服务端落成的边为准）
function mergedMembers(selected) {
  const merged = new Set(selected);
  for (const g of state.groups) {
    if (g.members.some((m) => selected.has(m))) {
      for (const m of g.members) merged.add(m);
    }
  }
  return merged;
}

function openFlowForm() {
  if (modalBusy || !state) return;
  const boxes = [];
  const checks = el('div', 'checks');
  for (const a of allAgents()) {
    const box = el('input');
    box.type = 'checkbox';
    box.value = a.name;
    boxes.push(box);
    const label = el('label', 'check');
    label.title = a.desc;
    label.append(box, ' ' + a.name);
    checks.append(label);
  }
  const preview = el('div', 'preview');
  preview.hidden = true;
  const listBox = el('div', 'field');
  listBox.append(el('div', 'field-label', '成员（至少选两个）'), checks, preview);
  const parts = buildForm('新建工作流', '两两互接成一个工作流；已在工作流里的成员会一起并进来', [listBox], '建工作流', doSubmit);
  function doSubmit() {
    if (modalBusy) return;
    const members = boxes.filter((b) => b.checked).map((b) => b.value);
    if (members.length < 2) { formError(parts, '建工作流至少要两名成员'); return; }
    sendForm('/api/group/create', { members: members }, parts);
  }
  function sync() {
    const selected = boxes.filter((b) => b.checked).map((b) => b.value);
    parts.submit.disabled = selected.length < 2;
    if (boxes.length < 2) {
      setText(preview, '注册的 agent 不到两个，先添成员');
      preview.hidden = false;
      return;
    }
    if (!selected.length) { setText(preview, ''); preview.hidden = true; return; }
    const merged = mergedMembers(new Set(selected));
    setText(preview, '这会把这些成员并成一个 ' + merged.size + ' 人工作流：' + Array.from(merged).sort().join('、'));
    preview.hidden = false;
  }
  for (const box of boxes) box.addEventListener('change', sync);
  sync();
  openModal(parts.form);
}

// ---- 连线到…／拆线…：agent 详情里的两个按钮（放在 app.js 的接线纯函数之上）----

// 连线到…：名单是别的全部 agent（已双向直连的标一句“已直连”，照样能选——等于把那条边重写一遍）。
// 提交后服务端把两个方向都写上：单向的边顺手补成双向
function openWireForm() {
  const me = picked.contacts;
  if (modalBusy || !state || !me) return;
  const boxes = [];
  const checks = el('div', 'checks');
  for (const a of allAgents()) {
    if (a.name === me) continue;
    const box = el('input');
    box.type = 'radio';
    box.name = 'wire';
    box.value = a.name;
    boxes.push(box);
    const label = el('label', 'check');
    label.title = a.desc;
    label.append(box, ' ' + a.name + (isDirect(me, a.name) ? ' 已直连' : ''));
    checks.append(label);
  }
  const listBox = el('div', 'field');
  listBox.append(el('div', 'field-label', '接到谁'), checks);
  const parts = buildForm('连线到…', '接一条双向线：两个方向都能发消息', [listBox], '连线', doSubmit);
  function doSubmit() {
    if (modalBusy) return;
    const chosen = boxes.find((b) => b.checked);
    if (!chosen) { formError(parts, '先选一个 agent'); return; }
    sendForm('/api/wire/create', { a: me, b: chosen.value }, parts);
  }
  openModal(parts.form);
}

// 拆线…：名单只收与它双向直连的人（快照的 wires 本地算，单向的边不算相手，也就不进名单）。
// 说明里说清拆完会不会把这个工作流拆散：会拆散就写出分成哪两块；换选一个人，说明跟着重算
function openUnwireForm() {
  const me = picked.contacts;
  if (modalBusy || !state || !me) return;
  const partners = allAgents().filter((a) => a.name !== me && isDirect(me, a.name));
  const boxes = [];
  const checks = el('div', 'checks');
  for (const a of partners) {
    const box = el('input');
    box.type = 'radio';
    box.name = 'wire';
    box.value = a.name;
    boxes.push(box);
    const label = el('label', 'check');
    label.title = a.desc;
    label.append(box, ' ' + a.name);
    checks.append(label);
  }
  const listBox = el('div', 'field');
  listBox.append(el('div', 'field-label', '拆掉哪一条'), checks);
  // 说明按本地算的结果来（服务端仍是权威）：拆掉哪一条还没选，先按名单里第一个候选算——
  // 一个候选都没有（按钮本该灰着）时拿自己顶，算出来只有一块，落到「还在同一个工作流里」那句
  const wires = wiresOf(me);
  const group = state.groups.find((g) => g.members.includes(me));
  const members = group ? group.members : [];
  function hintText(other) {
    const blocks = blocksAfterDrop(members, wires, me, other);
    return blocks.length > 1
      ? '拆完这个工作流会分成两块：' + blocks.map((b) => b.join('、')).join(' ／ ')
      : '拆完这些人还在同一个工作流里（其余成员没动）';
  }
  const parts = buildForm('拆线…', hintText(partners.length ? partners[0].name : me), [listBox], '拆线', doSubmit);
  // 换一个人拆，说明跟着他重算就地改：拆 B 与拆 D 会分成哪几块可能不一样
  for (const box of boxes) box.addEventListener('change', () => setText(parts.sub, hintText(box.value)));
  function doSubmit() {
    if (modalBusy) return;
    const chosen = boxes.find((b) => b.checked);
    if (!chosen) { formError(parts, '先选一个 agent'); return; }
    sendForm('/api/wire/delete', { a: me, b: chosen.value }, parts);
  }
  openModal(parts.form);
}
