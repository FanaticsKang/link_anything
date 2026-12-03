'use strict';

// ================= 桥接：状态条与开关、左话题、右问答记录、最近事件 =================

// 日志行开头的时间（YYYY-MM-DD HH:MM:SS）取 MM-DD HH:MM；对不上返回空串
function lastActivity(events) {
  const m = /^(\d{4})-(\d{2}-\d{2} \d{2}:\d{2})/.exec(events.length ? events[events.length - 1] : '');
  return m ? m[2] : '';
}

// 会话编号的短写：前 8 位…后 4 位（短的原文照写）
function convLabel(conv) {
  return conv.length > 14 ? conv.slice(0, 8) + '…' + conv.slice(-4) : conv;
}

// 左栏：每个话题一行
function renderBridge() {
  contactsEl.hidden = true;
  flowsEl.hidden = true;
  topicsTitleEl.hidden = false;
  newDeptEl.hidden = true;
  newFlowEl.hidden = true;
  opsEl.hidden = true;   // “进行中的操作”横带挂在通讯录底部：桥接页不显示
  const rows = state.bridge.topics.map((t) => [t.id, JSON.stringify(t), () => buildTopicRow(t)]);
  showList(topicsEl, rows, '还没有问答');
  markPicked(topicsEl, picked.bridge);
  renderBridgeDetail();
}

// 一行话题：第一行标题（没起标题的后面跟一句灰字），右端最近一次问话的时间；第二行几问，答失败与等回答的标出来
function buildTopicRow(topic) {
  const row = el('button', 'row');
  row.type = 'button';
  row.dataset.pick = topic.id;
  const name = el('span', 'row-name', topic.title);
  if (!topic.titled) name.append(el('span', 'muted-tag', '（没起标题）'));
  const top = el('span', 'row-line');
  top.append(name);
  const sub = el('span', 'row-sub', clock(topic.ts) + ' · ' + topic.asks + ' 问');
  if (topic.failed) sub.append(el('span', 'bad', '　答失败'));
  if (topic.waiting) sub.append(el('span', 'waiting', '　等回答'));
  const bottom = el('span', 'row-line');
  bottom.append(sub);
  row.append(top, bottom);
  return row;
}

// 状态条、问答记录、最近事件。没选话题时右栏只有状态条和一句提示
function renderBridgeDetail() {
  const b = state.bridge;
  showPane('bridge');
  bridgePillEl.textContent = b.configured ? '开' : '关';
  bridgePillEl.classList.toggle('on', b.configured);
  setText(bridgeNetEl, '网关 127.0.0.1:' + b.port + (b.listening ? ' 在听' : ' 没在听'));
  setText(bridgeLastEl, '最近活动 ' + (lastActivity(b.events) || '—'));
  setText(bridgeRegEl, b.registered ? '' : '还没注册');
  bridgeHintEl.hidden = b.configured === b.listening;
  setText(bridgeHintEl, '开关改过，router 还没重启，现在的状态不算数。');
  bridgeToggleEl.textContent = b.configured ? '停用' : '开启';
  bridgeToggleEl.disabled = bridgeBusy || routerBusy !== '';
  syncList(bridgeEventLinesEl, b.events.map((line) => [line, line, () => el('div', 'line', line)]));
  const topic = b.topics.find((t) => t.id === picked.bridge);
  // 贴底规则同会话记录：原本贴着底的，画完还贴着底
  const area = bridgeAreaEl;
  const stick = bridgeAreaEl.dataset.topic !== (topic ? topic.id : '') || area.scrollHeight - area.scrollTop - area.clientHeight < 16;
  bridgeAreaEl.dataset.topic = topic ? topic.id : '';
  clearList(bridgeQaEl);
  if (!topic) { bridgeTitleEl.textContent = ''; setText(bridgeSubEl, ''); bridgeQaEl.append(el('div', 'truncated', '点左边的一个话题，看问答记录')); }
  else {
    bridgeTitleEl.textContent = topic.title;
    setText(bridgeSubEl, topic.legacy ? 'agent 直接经 link ask 提问　⇄　WorkBuddy 话题'
                                      : 'ZCode 会话 ' + convLabel(topic.id) + '　⇄　WorkBuddy 话题');
    const items = b.qa.filter((q) => (q.conv || '(旧式提问)') === topic.id);
    for (const item of items) bridgeQaEl.append(buildQa(item));
  }
  if (stick) area.scrollTop = area.scrollHeight;
}

// 一条问答：问一块、答一块（答失败的正文红字）；还在等回答的，问的后面跟一句
function buildQa(item) {
  const wrap = el('div', 'qa');
  const q = el('div', 'turn q');
  const qHead = el('div', 'turn-head');
  qHead.append(el('span', 'turn-who', '问'), el('span', '', clock(item.qts)));
  q.append(qHead, el('div', 'turn-body', item.q + (item.qcut ? '（过长，已截）' : '')));
  if (item.a === null) q.append(el('div', 'waiting', '等回答…'));
  wrap.append(q);
  if (item.a !== null) {
    const a = el('div', item.failed ? 'turn a failed' : 'turn a');
    const aHead = el('div', 'turn-head');
    aHead.append(el('span', 'turn-who', '答'), el('span', '', clock(item.ats)));
    a.append(aHead, el('div', 'turn-body', item.a + (item.acut ? '（过长，已截）' : '')));
    wrap.append(a);
  }
  return wrap;
}

// 开关的结果怎么说：200 按 outcome；409 是别的窗口正占着启停锁；500 按出错的那一步；其余是网络断了
function toggleNotice(verb, res) {
  const error = res.data && res.data.error;
  if (res.ok && res.data) {
    const outcome = res.data.outcome;
    if (outcome === 'restarted') return '已' + verb + ' workbuddy 桥，router 已重启。';
    if (outcome === 'saved') return '已' + verb + ' workbuddy 桥，下次启动 router 时生效。';
    if (outcome === 'still_running') return '开关已改，但 router 没停下来；等它停下或手动重启后生效。';
    if (outcome === 'no_heartbeat') return '开关已改，router 停了但没重新起来；点顶栏的 router 按钮启动，原因看 log/router-stderr.log。';
  }
  if (error === 'stop_failed') return '开关已改，但 router 没停下来；等它停下或手动重启后生效。';
  if (error === 'spawn_failed') return '开关已改，router 停了但没重新起来；点顶栏的 router 按钮启动，原因看 log/router-stderr.log。';
  if (res.status === 409) return '另一个窗口正在启停 router，稍后再试。';
  return '没改成，稍后再试。';
}

// 点开关：先弹页面自己的确认框（标题＋三句话，各占一行），确认了才 POST。请求在途期间这个按钮和顶栏的
// router 按钮都灰着；结束后按结果在底部提示行留一句，再取一次快照
function bridgeToggleClick() {
  if (bridgeBusy || routerBusy || !state) return;
  const on = !state.bridge.configured;
  const verb = on ? '开启' : '停用';
  const lines = ['① 开关改了配置，要重启 router 才生效；',
                 '② 重启的那几秒里，正在用 workbuddy 模型的会话会断一下；',
                 '③ 消息投递暂停几秒，重启后接着投。'];
  const parts = buildForm(verb + ' workbuddy 桥？', '', lines.map((line) => el('div', 'form-sub', line)),
                          verb + '并重启 router', doSubmit);
  openModal(parts.form);
  async function doSubmit() {
    if (modalBusy) return;
    closeModal();
    bridgeBusy = true;
    render();
    const res = await post('/api/bridge/toggle', { on: on });
    bridgeBusy = false;
    setNotice(toggleNotice(verb, res));
    render();   // 先把灰着的按钮放开：标签页在后台时 poll 不发
    poll();
  }
}

