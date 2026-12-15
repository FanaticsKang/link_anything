'use strict';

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
