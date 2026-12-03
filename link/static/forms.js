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

function closeModal() {
  if (modalBusy) return;
  modalEl.textContent = '';
  modalEl.hidden = true;
  document.removeEventListener('keydown', onModalKey);
}

function onModalKey(event) {
  if (event.isComposing) return;   // 组合中的 Esc 是撤销输入法候选，不当关
  if (event.key === 'Escape') { event.preventDefault(); closeModal(); }
}

function openModal(form) {
  modalEl.textContent = '';
  modalEl.append(form);
  modalEl.hidden = false;
  document.addEventListener('keydown', onModalKey);
  const first = form.querySelector('input');
  if (first) first.focus();
}

// 一张弹层表单的公共骨架：标题、副题、若干字段、错误行、按钮排。提交只走按钮与回车（原生 submit 一律
// 拦下）；回车在 textarea 里是换行、在 select 上是展开选项列表（第四期加的项目下拉），组合中的回车是
// 确认输入法候选——都不当提交，照改名输入框的做法
function buildForm(title, sub, fields, submitLabel, onSubmit) {
  const form = el('form', 'modal');
  form.addEventListener('submit', (event) => event.preventDefault());
  form.append(el('h2', '', title));
  if (sub) form.append(el('div', 'form-sub', sub));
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
  return { form, error, submit };
}

// 表单的错误行：写一句、亮出来（表单不关，改了再交）
function formError(parts, text) {
  setText(parts.error, text);
  parts.error.hidden = false;
}

// 提交一张表单：POST 成了关弹层、立刻刷一轮快照；败了（非 2xx 的 error 正文）把那句留在错误行里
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
  // 项目（第四期）：注册表里的标题一项一个；第一项「默认（不选）」的值是空串——服务端把空串
  // 归默认档。下拉不需要校验：值不是空串就是注册表里的标题
  const projectInput = el('select');
  const noProject = el('option', '', '默认（不选）');
  noProject.value = '';
  projectInput.append(noProject);
  for (const title of projectTitles()) {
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
    // project 空串＝默认档，服务端把空串归 None
    sendForm('/api/agent/create',
             { harness: d.harness, name: name, desc: descInput.value, project: projectInput.value,
               caps_mode: capsMode, caps: caps },
             parts);
  }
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

// ---- 新建部门：通讯录底部常驻的 ＋ 新建部门 ----

// 现有部门的 harness（重名检查的口径：快照里的部门∪在途的建部门请求）
function harnesses() {
  return new Set((state ? state.departments : []).map((d) => d.harness));
}

function pendingHarnesses() {
  return new Set(((state && state.requests) || [])
    .filter((r) => r.kind === 'harness' && r.harness).map((r) => r.harness));
}

// 部门名的客户端预检（镜像服务端的规则：字符集与 64 字上限、保留名、分隔符、不与现有部门重名）
function harnessProblem(harness) {
  if (!harness) return null;
  if (harness.length > 64) return '部门名太长：最多 64 个字';
  if (!/^[A-Za-z0-9_-]+$/.test(harness)) return '部门名只含字母、数字、下划线、连字符';
  if (harness === 'link') return '部门名不能叫 link';
  if (harness.indexOf('__') >= 0) return '部门名里不能含 "__"';
  if (harnesses().has(harness)) return '部门已存在：' + harness;
  if (pendingHarnesses().has(harness)) return '部门已有创建请求在途：' + harness;
  return null;
}

function openHarnessForm() {
  if (modalBusy || !state) return;
  const input = el('input');
  input.type = 'text';
  input.maxLength = 64;
  input.autocomplete = 'off';
  input.spellcheck = false;
  const inputError = el('div', 'field-error');
  inputError.hidden = true;
  const box = el('div', 'field');
  box.append(el('div', 'field-label', '部门名（harness）'), input, inputError);
  const parts = buildForm('新建部门', '写一条请求，由这个机器上的值守执行', [box], '提交', doSubmit);
  function doSubmit() {
    if (modalBusy) return;
    const harness = input.value;
    if (!harness) { formError(parts, '部门名还没填'); return; }
    const problem = harnessProblem(harness);
    if (problem) { formError(parts, problem); return; }
    sendForm('/api/harness/create', { harness: harness }, parts);
  }
  const sync = () => {
    const problem = harnessProblem(input.value);
    setText(inputError, problem || '');
    inputError.hidden = !problem;
    parts.submit.disabled = !input.value || problem !== null;
  };
  input.addEventListener('input', sync);
  sync();
  openModal(parts.form);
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

