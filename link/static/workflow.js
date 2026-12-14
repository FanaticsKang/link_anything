'use strict';

// ================= 工作流：左列表、中会话记录、右排布 =================

// 工作流列表里的预览：最后一条会显示的消息正文的前 20 个字（换行、连续空白压成一个空格），更长的话后面加省略号。
// body 先 String(...)：一条类型不对的消息不能让工作流这一页失效
function previewOf(body) {
  const flat = String(body).replace(/\s+/g, ' ').trim();
  const chars = Array.from(flat);   // 按字符数，不按 UTF-16 码元：不把一个字切成两半
  return chars.length > 20 ? chars.slice(0, 20).join('') + '…' : flat;
}

// 正文为空的带附件消息：左栏的预览是第一个文件名
function filePreview(m) {
  const files = m.files || [];
  return files.length ? '📎 ' + files[0].name + (files.length > 1 ? ' …' : '') : '';
}

// 最后一条消息是几天前：不到一天算今天
function daysAgo(seconds) {
  const days = Math.floor(Math.max(0, seconds) / 86400);
  return days ? days + ' 天前' : '今天';
}

// 会话记录里显示的消息：link 的欢迎信、通道与能力通知（welcome、notice）不显示——它们是接线时的客套，
// 不是谁跟谁说的话。退回、拒绝和“没人能答”的代答照旧显示（灰色的系统消息）：消息没送到、没答上的线索不能丢
function visibleMessages(messages) {
  return messages.filter((m) => !(m.from === 'link' && HIDDEN_KINDS.has(m.kind)));
}

// 左栏的工作流：先是接着线的每一组（顺序照快照），再是没接线的 agent（按名字排序）——后者是“一个人的工作流”
function flowEntries() {
  const entries = state.groups.map((g) => ({ id: g.id, members: g.members, wires: g.wires, messages: g.messages,
                                              truncated: g.truncated, lone: false }));
  const lone = allAgents().filter((a) => a.groups.length === 0).sort((a, b) => a.name < b.name ? -1 : 1);
  for (const a of lone) entries.push({ id: a.name, members: [a.name], wires: [], messages: [], truncated: false, lone: true });
  return entries;
}

// 一行工作流：第一行是成员名（用“、”连接），右端是最后一条消息几天前；第二行是那条消息的前 20 个字
function buildFlowRow(entry, preview, when) {
  const row = el('button', 'row');
  row.type = 'button';
  row.dataset.pick = entry.id;
  const top = el('span', 'row-line split');
  top.append(el('span', 'row-name', entry.members.join('、')), el('span', 'row-sub', when));
  const bottom = el('span', 'row-line');
  bottom.append(el('span', 'row-sub', preview));
  row.append(top, bottom);
  return row;
}

// 附件大小的人话（与 link/blobs.py 的 human 同一规则）
function humanSize(n) {
  if (n < 1024) return n + ' B';
  if (n < 1048576) return Math.max(1, Math.floor((n + 512) / 1024)) + ' KB';
  if (n < 1073741824) return (Math.round(n / 1048576 * 10) / 10).toFixed(1) + ' MB';
  return (Math.round(n / 1073741824 * 10) / 10).toFixed(1) + ' GB';
}

// 一条消息：发送者、时间（MM-DD HH:MM）、正文；还在收件箱里的标“待收”，带附件还在传的标进度，
// 传失败的标「传送失败」（原因跟在附件行后面）。正文下面每个文件一行：📎 名字 · 大小 · 从谁到谁。
// link 发来的（退回、拒绝、没人能答的代答）是灰色的系统消息：一行“系统消息（发给 C）：正文”，时间跟在后面。
// from、body 先 String(...)：一条类型不对的消息不能让工作流这一页失效
function buildMessage(m) {
  const from = String(m.from);
  const body = String(m.body);
  const system = from === 'link';
  const row = el('div', system ? 'msg system' : 'msg');
  const unread = m.transit ? chip('pending', '传输中 ' + humanSize(m.transit.done) + ' / ' + humanSize(m.transit.total))
              : (m.failed ? chip('stuck', '传送失败')
              : (m.unread.length > 0 ? chip('pending', '待收') : null));
  if (system) {
    const to = m.to.length ? '（发给 ' + m.to.join('、') + '）' : '';
    row.append(el('span', 'msg-from', '系统消息' + to + '：'), el('span', 'msg-body', body),
               el('span', 'msg-time', '（' + clock(m.ts) + '）'));
    if (unread) row.append(unread);
  } else {
    const head = el('div', 'msg-head');
    head.append(el('span', 'msg-from', from), el('span', 'msg-time', clock(m.ts)));
    if (unread) head.append(unread);
    row.append(head, el('div', 'msg-body', body));
    for (const f of m.files || []) {
      const to = m.to.length ? ' · ' + from + ' → ' + m.to.join('、') : '';
      row.append(el('div', 'msg-file', '📎 ' + f.name + ' · ' + humanSize(f.size) + to));
    }
    if (m.failed) row.append(el('div', 'msg-file', m.failed));
  }
  return row;
}

// 左栏：每个工作流一行。预览与“几天前”取最后一条会显示的消息——被藏起来的欢迎信不算数
function renderFlows() {
  contactsEl.hidden = true;
  newDeptEl.hidden = true;
  newFlowEl.hidden = false;
  opsEl.hidden = true;   // “进行中的操作”横带挂在通讯录底部：工作流页不显示
  const rows = flowEntries().map((entry) => {
    const shown = visibleMessages(entry.messages);
    const last = shown[shown.length - 1];
    // 正文为空的带附件消息：左栏预览显示第一个文件名
    const preview = last ? (last.body ? previewOf(last.body) : filePreview(last))
                   : (entry.lone ? '未接线' : '还没有消息');
    const when = last ? daysAgo(state.now - last.ts) : '';
    return [entry.id, JSON.stringify([entry.members, preview, when]), () => buildFlowRow(entry, preview, when)];
  });
  showList(flowsEl, rows, '还没有工作流');
  markPicked(flowsEl, picked.workflow);
  renderFlowDetail();
}

// 右栏的工作流：标题、会话记录，右边是排布图；选中的工作流不在了就回到提示
function renderFlowDetail() {
  const entry = flowEntries().find((e) => e.id === picked.workflow);
  if (!entry) { forgetDiagram(); showEmpty('点左边的一个工作流，看会话记录和排布'); return; }
  showPane('workflow');
  flowTitleEl.textContent = '';
  flowTitleEl.append(entry.members.join('、'));
  if (entry.lone) flowTitleEl.append(' ', el('span', 'muted-tag', '未接线'));
  // 换了一个工作流：消息区清空重画，直接滚到底（最新的消息在最后）
  const switched = workflowPaneEl.dataset.flow !== entry.id;
  if (switched) {
    clearList(flowMsgsEl);
    workflowPaneEl.dataset.flow = entry.id;
  }
  truncatedEl.hidden = !entry.truncated;
  const shown = visibleMessages(entry.messages);
  // 原本贴着底的，画完还贴着底。翻上去看旧消息的不碰 scrollTop：重画后把它设回旧值，最旧一条被移走时视口里的内容
  // 会整体挪一条，还盖掉了浏览器自己的滚动锚定——靠它，视口顶端的那条原样不动
  const area = flowAreaEl;
  const stick = switched || area.scrollHeight - area.scrollTop - area.clientHeight < 16;
  syncList(flowMsgsEl, shown.map((m) => [m.id, JSON.stringify(m), () => buildMessage(m)]));
  if (stick) area.scrollTop = area.scrollHeight;
  renderDiagram(entry, shown);
}

// ---- 排布图：一个成员一个框，一根接线一根箭头。点两个框连线／拆线；再点同一个框、或点图上的空白取消选中 ----

let diagram = null;          // 画着的那张图 {sig, arrows, boxes, svg, entry, shown}
let seenIds = null;          // 上一份快照里这个工作流会显示的消息编号；刚换到一个工作流时是 null（不闪）
let pickedBox = null;        // 图上点中的那个框（先点的那个）；没点中时是 null
const litUntil = new Map();  // 箭头编号 → 亮到什么时候（浏览器时钟，毫秒）

// 框心：一个居中；两个左右各一（名字小的在左）；三个及以上按名字排序、从正上方起顺时针围一圈
function diagramLayout(members) {
  const cx = DG.W / 2, cy = DG.H / 2;
  if (members.length === 1) return [{ name: members[0], x: cx, y: cy }];
  if (members.length === 2) return [{ name: members[0], x: cx - 100, y: cy }, { name: members[1], x: cx + 100, y: cy }];
  return members.map((name, i) => {
    const angle = -Math.PI / 2 + i * 2 * Math.PI / members.length;
    return { name: name, x: cx + DG.RADIUS * Math.cos(angle), y: cy + DG.RADIUS * Math.sin(angle) };
  });
}

const arrowKey = (from, to) => from + '>' + to;

// 一根箭头的两个端点：从 from 的框边出发，到 to 的框边前停（给箭头尖留地方）；shift 是并行时让开的位移
function arrowEnds(boxes, from, to, shift) {
  const a = boxes.get(from), b = boxes.get(to);
  let dx = b.x - a.x, dy = b.y - a.y;
  const len = Math.hypot(dx, dy) || 1;
  dx /= len;
  dy /= len;
  const edge = () => Math.min(DG.BW / 2 / Math.abs(dx || 1e-9), DG.BH / 2 / Math.abs(dy || 1e-9));   // 框心到框边
  const start = edge() + 6, stop = edge() + 14;
  return { x1: a.x + dx * start + shift.x, y1: a.y + dy * start + shift.y,
           x2: b.x - dx * stop + shift.x, y2: b.y - dy * stop + shift.y };
}

// 这根箭头要让开多少：对面没有反向的接线就不让。有的话两根各让开半个间距（合起来正好 DG.GAP）——
// 这一对横着排（名字小的在左）时名字小的那根在上，竖着排（名字小的在上）时名字小的那根在左。
// 位移按这一对的摆法定、不按每根箭头自己的方向定：反向那根的法线也是反的，照法线让会把两根推到同一条线上
function wireShift(entry, boxes, from, to) {
  if (!entry.wires.some((w) => w.from === to && w.to === from)) return { x: 0, y: 0 };
  const a = boxes.get(from), b = boxes.get(to);
  const half = from < to ? -DG.GAP / 2 : DG.GAP / 2;
  return Math.abs(b.x - a.x) >= Math.abs(b.y - a.y) ? { x: 0, y: half } : { x: half, y: 0 };
}

const SVG_NS = 'http://www.w3.org/2000/svg';

function svgEl(tag, className) {
  const node = document.createElementNS(SVG_NS, tag);
  if (className) node.setAttribute('class', className);
  return node;
}

// 框里的名字最多 12 个字：更长的留 11 个加省略号（鼠标悬停有 title，是全名）
function shortName(name) {
  const chars = Array.from(name);
  return chars.length > 12 ? chars.slice(0, 11).join('') + '…' : name;
}

// ---- 点框：选中一个、再点一个，按两个框之间现在的接线补一条线或拆一条线 ----

// 提示行：选中一个框之后提示再点一个；取消选中、动作成功时收起来
function showHint(text) {
  setText(diagramHintEl, text);
  diagramHintEl.hidden = false;
}

// 清空选中：提示行收起来、画上的框去掉描边（本地状态与画着的图一起清）
function clearPick() {
  pickedBox = null;
  diagramHintEl.hidden = true;
  if (diagram) for (const box of diagram.boxes.values()) box.classList.remove('pick');
}

// 点一个框：没选中的时候选中它；已经选中时点同一个＝清空、点另一个＝开确认弹层。
// 成员不足两个的图（单飞的 agent）没有别人可连、可拆，点框不做任何事
function clickBox(entry, name) {
  if (entry.members.length < 2) return;
  if (pickedBox === name) { clearPick(); return; }
  if (pickedBox !== null) { openBoxWireForm(entry, pickedBox, name); return; }
  pickedBox = name;
  const box = diagram.boxes.get(name);
  if (box) box.classList.add('pick');
  showHint('再点一个框：和 ' + name + ' 连线／拆线');
}

// 两个框之间已有的那一条边（只有一条时才问）：说明里按实际方向写成“C → D”
function soleWire(a, b) {
  return wiresOf(a).find((w) => (w.from === a && w.to === b) || (w.from === b && w.to === a));
}

// 点中第二个框：按两个框之间的接线开确认弹层——都没线就补一条直连、只有一条（终端留下的单向）就
// 补成双向、两个方向都在就拆掉。标题与说明里的两个名字按点击顺序拼（先点的在前）；取消留着先点的
// 那个框不动（buildForm 的取消只关弹层）
function openBoxWireForm(entry, first, second) {
  if (modalBusy) return;
  const direct = isDirect(first, second);            // 两个方向都在：这一对算「已直连」
  const any = !direct && hasAnyWire(first, second);  // 只有一条：终端留下的单向边
  const wire = any ? soleWire(first, second) : null;
  // 拆线会把工作流拆散：先算好拆完分成哪几块——说明里要写，动作成功后右栏选中的编号也要按它换
  const blocks = direct ? blocksAfterDrop(entry.members, entry.wires, first, second) : null;
  const mine = blocks ? blocks.find((block) => block.includes(first)) : null;
  const title = direct ? '拆掉 ' + first + ' 与 ' + second + ' 的直连'
              : any ? '把 ' + first + ' 和 ' + second + ' 补成双向'
              : '给 ' + first + ' 和 ' + second + ' 补一条直连';
  const sub = direct ? (blocks.length > 1
        ? '拆完这个工作流会分成两块：' + blocks.map((block) => block.join('、')).join(' ／ ')
        : '拆完这些人还在同一个工作流里（其余成员没动）')
    : any ? '现在只有 ' + wire.from + ' → ' + wire.to + ' 这一条（终端接的单向线），补上反方向那条'
    : '两个方向都能发消息（双向）';
  const label = direct ? '拆线' : (any ? '补成双向' : '连线');
  const parts = buildForm(title, sub, [], label, doSubmit);
  function doSubmit() {
    if (modalBusy) return;
    sendForm(direct ? '/api/wire/delete' : '/api/wire/create', { a: first, b: second }, parts, onOk);
  }
  // 成功了才动选中：拆散的要把右栏选中的编号换成第一个框所在的那个新工作流（块里只剩它就是它自己，
  // 否则是块成员用“,”连起来的编号）——不然右栏掉回“点左边的一个工作流”。放在 onOk 里是因为它得赶在
  // poll() 的 render() 之前
  function onOk() {
    clearPick();
    if (mine) picked.workflow = mine.length === 1 ? first : mine.join(',');
  }
  openModal(parts.form);
}

// 画一张图：箭头在下、框在上。返回箭头与框各按名字查的表
function buildDiagram(entry) {
  flowCanvasEl.textContent = '';
  // 选中的框不在这一张图里（换了工作流、或它已经不在这一组了）：选中作废——别留着一个图上点不到的框
  if (pickedBox !== null && !entry.members.includes(pickedBox)) clearPick();
  const svg = svgEl('svg');
  svg.setAttribute('viewBox', '0 0 ' + DG.W + ' ' + DG.H);
  const positions = diagramLayout(entry.members);
  const boxes = new Map(positions.map((p) => [p.name, p]));
  const arrows = new Map(), boxNodes = new Map();
  for (const w of entry.wires) {
    const g = svgEl('g', 'dg-arrow');
    g.dataset.from = w.from;
    g.dataset.to = w.to;
    const shift = wireShift(entry, boxes, w.from, w.to);
    const e = arrowEnds(boxes, w.from, w.to, shift);
    for (const k of ['x1', 'y1', 'x2', 'y2']) g.dataset[k] = e[k];
    g.dataset.sx = shift.x;
    g.dataset.sy = shift.y;       // 让开了多少：测试对着它验
    const dx = e.x2 - e.x1, dy = e.y2 - e.y1, len = Math.hypot(dx, dy) || 1;
    const ux = dx / len, uy = dy / len, nx = -uy, ny = ux;
    const line = svgEl('path', 'dg-line');
    line.setAttribute('d', 'M' + e.x1 + ' ' + e.y1 + ' L' + e.x2 + ' ' + e.y2);
    const head = svgEl('path', 'dg-head');
    head.setAttribute('d', 'M' + (e.x2 - ux * 10 + nx * 5) + ' ' + (e.y2 - uy * 10 + ny * 5) +
                             ' L' + e.x2 + ' ' + e.y2 +
                             ' L' + (e.x2 - ux * 10 - nx * 5) + ' ' + (e.y2 - uy * 10 - ny * 5) + ' Z');
    g.append(line, head);
    arrows.set(arrowKey(w.from, w.to), g);
  }
  for (const p of positions) {
    const box = svgEl('g', 'dg-box');
    box.dataset.name = p.name;
    // 重建（每 2 秒一次的轮询、或接线变了之后的重画）也要把选中那个框的描边补回来
    if (pickedBox === p.name) box.classList.add('pick');
    box.addEventListener('click', () => clickBox(entry, p.name));
    const rect = svgEl('rect');
    for (const [k, v] of [['x', p.x - DG.BW / 2], ['y', p.y - DG.BH / 2], ['width', DG.BW], ['height', DG.BH], ['rx', 8]]) {
      rect.setAttribute(k, v);
    }
    const full = svgEl('title');
    full.textContent = p.name;
    const project = allAgents().find((a) => a.name === p.name).project;   // 框里第二行：所属项目（没有就不写）
    const name = svgEl('text', 'dg-name');
    name.setAttribute('x', p.x);
    name.setAttribute('y', p.y + (project ? -3 : 5));
    name.textContent = shortName(p.name);
    box.append(rect, full, name);
    if (project) {
      const sub = svgEl('text', 'dg-sub');
      sub.setAttribute('x', p.x);
      sub.setAttribute('y', p.y + 15);
      sub.textContent = shortName(project);
      box.append(sub);
    }
    boxNodes.set(p.name, box);
  }
  for (const g of arrows.values()) svg.append(g);
  for (const box of boxNodes.values()) svg.append(box);
  // 点图上的空白＝取消选中。从框上冒泡上来的点击 target 还在框里（closest 找得到 .dg-box），不算空白
  svg.addEventListener('click', (event) => { if (!event.target.closest('.dg-box')) clearPick(); });
  flowCanvasEl.append(svg);
  return { arrows: arrows, boxes: boxNodes, svg: svg };
}

// 画图并让新到的消息点亮它经过的箭头。同一个工作流、接线没变时图不重画，只换箭头的状态——
// 亮着的箭头、跑着的圆点才不会被每 2 秒一次的重画打断
function renderDiagram(entry, shown) {
  const sig = JSON.stringify([entry.id, entry.members, entry.wires]);
  if (!diagram || diagram.sig !== sig) {
    diagram = Object.assign({ sig: sig }, buildDiagram(entry));
    seenIds = null;          // 刚换到这个工作流：只按已有的会话记录摆留痕，不闪
  }
  diagram.entry = entry;
  diagram.shown = shown;
  if (seenIds !== null) {
    for (const m of shown) {
      if (seenIds.has(m.id) || m.from === 'link' || state.now - m.ts >= FRESH_S) continue;
      for (const to of m.to) lightArrow(m.from, to);
    }
  }
  seenIds = new Set(shown.map((m) => m.id));
  applyArrowStates();
}

// 会话记录里沿这根箭头送过消息：留痕
function trailKeys(entry, shown) {
  const wired = new Set(entry.wires.map((w) => arrowKey(w.from, w.to)));
  const keys = new Set();
  for (const m of shown) {
    if (m.from === 'link') continue;
    for (const to of m.to) {
      if (to !== m.from && wired.has(arrowKey(m.from, to))) keys.add(arrowKey(m.from, to));
    }
  }
  return keys;
}

// 每根箭头按此刻该有的样子摆：亮着的亮，其余送过消息的留痕
function applyArrowStates() {
  const now = Date.now();
  for (const [key, until] of litUntil) if (until <= now) litUntil.delete(key);
  const trail = trailKeys(diagram.entry, diagram.shown);
  for (const [key, g] of diagram.arrows) {
    g.classList.toggle('lit', litUntil.has(key));
    g.classList.toggle('trail', !litUntil.has(key) && trail.has(key));
  }
}

// 一根箭头亮起来：一个圆点顺着它滑过去，收件方的框绿一下，LIT_MS 后暗成留痕
function lightArrow(from, to) {
  const key = arrowKey(from, to);
  const g = diagram.arrows.get(key);
  if (!g) return;
  const sig = diagram.sig;
  litUntil.set(key, Date.now() + LIT_MS);
  const box = diagram.boxes.get(to);
  if (box) { box.classList.add('on'); setTimeout(() => box.classList.remove('on'), 700); }
  const dot = svgEl('circle', 'dg-packet');
  dot.setAttribute('r', 4);
  diagram.svg.append(dot);
  let t0 = null;
  const step = (t) => {
    if (t0 === null) t0 = t;                       // 以第一帧的时刻起算：与本页别处一样不拿 performance.now() 对表
    const k = Math.max(0, Math.min(1, (t - t0) / 600));
    dot.setAttribute('cx', +g.dataset.x1 + (+g.dataset.x2 - +g.dataset.x1) * k);
    dot.setAttribute('cy', +g.dataset.y1 + (+g.dataset.y2 - +g.dataset.y1) * k);
    if (k < 1) requestAnimationFrame(step); else dot.remove();
  };
  requestAnimationFrame(step);
  setTimeout(() => dot.remove(), 1200);           // 兜底：标签页在后台时动画不走，圆点也要消失
  setTimeout(() => {                               // 到点暗下来；其间换过图的话，那张图自己管自己
    if (diagram && diagram.sig === sig) applyArrowStates();
  }, LIT_MS + 50);
}

// 不看这张图了：连亮的计时、选中的框一起清
function forgetDiagram() {
  flowCanvasEl.textContent = '';
  clearPick();
  diagram = null;
  seenIds = null;
  litUntil.clear();
}

