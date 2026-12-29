'use strict';

const by_id = id => document.getElementById(id);
const feed = by_id('feed');
const sessions = by_id('sessions');
const picker = by_id('picker');
const removal = by_id('removal');
const filter = by_id('filter');
const names = {codex: 'ChatGPT Desktop', dsh: 'DSH 本地'};
const tasks = {running: '执行中', completed: '已完成', interrupted: '已中断', failed: '失败', unknown: '未知'};
const roles = {user: '用户输入', agent: '助手回复', progress: '公开进度'};
const token = new URLSearchParams(location.hash.slice(1)).get('token') || sessionStorage.getItem('la_token');
history.replaceState(null, '', location.pathname);
if (token) sessionStorage.setItem('la_token', token);

let rows = [], candidates = [];
let current = '', selected = '', pending_removal = '', version = '';
let generation = 0, discovery = 0, timer;
let busy = false;

function element(tag, text, style = '') {
  const node = document.createElement(tag);
  node.className = style;
  node.textContent = text;
  return node;
}

async function api(action, body = {}) {
  const response = await fetch('/api/desktop/' + action, {
    method: 'POST',
    headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(response.status);
  return response.json();
}

function describe(row) {
  const archive = row.archived == null ? '归档未知' : row.archived ? '已归档' : '未归档';
  const nodes = [
    element('strong', names[row.runtime] + ' · ' + archive),
    element('small', row.root),
    element('small', row.sid, 'sid'),
    element('small', '最近活动  ' + new Date(row.updated * 1000).toLocaleString('zh-CN')),
  ];
  if (row.status) {
    const state = row.reason || (row.status === 'ready' ? '监控中' : '等待记录');
    nodes.push(element('small', state + '  ·  输入 ' + row.inputs + '  ·  回复 ' + row.replies));
  }
  return nodes;
}

function entry(row, key, click) {
  const button = element('button', '');
  button.setAttribute('aria-pressed', row.key === key);
  button.append(...describe(row));
  button.onclick = click;
  return button;
}

function render() {
  const active = rows.find(row => row.key === current);
  by_id('count').textContent = rows.length;
  sessions.replaceChildren(...rows.map(row => entry(row, current, () => {
    if (busy || row.key === current) return;
    select(row.key);
    refresh();
  })));
  by_id('empty').hidden = !!active;
  by_id('heading').hidden = !active;
  by_id('identity').replaceChildren();
  if (!active) return;
  by_id('identity').append(element('strong', active.root),
    element('small', names[active.runtime] + '  ·  任务状态 ' + tasks[active.task]),
    element('small', active.sid, 'sid'));
}

function select(key) {
  if (removal.open && key !== pending_removal) removal.close();
  generation++;
  current = key;
  version = '';
  feed.replaceChildren();
  render();
}

function show_detail(data) {
  if (!data.turns) return;
  const top = feed.scrollTop;
  const follow = !version || feed.scrollHeight - feed.clientHeight - top < 24;
  const edge = feed.getBoundingClientRect().top;
  const anchor = !follow && Array.from(feed.children).find(node => node.getBoundingClientRect().bottom > edge);
  const offset = anchor && anchor.getBoundingClientRect().top - edge;
  version = data.version;
  const messages = data.turns.map(turn => {
    const article = element('article', '', turn.role);
    article.dataset.id = turn.id;
    article.append(element('strong', roles[turn.role]), document.createTextNode(turn.text));
    return article;
  });
  feed.replaceChildren(...messages);
  if (!messages.length) feed.append(element('p', data.reason || '暂无可见消息'));
  if (follow) {
    feed.scrollTop = feed.scrollHeight;
    return;
  }
  // 首条可见消息仍在窗口内时保留其相对位置，已被淘汰时从最早可读处开始。
  const target = anchor && messages.find(node => node.dataset.id === anchor.dataset.id);
  feed.scrollTop = target ? feed.scrollTop + target.getBoundingClientRect().top - edge - offset : 0;
}

function report_error(error) {
  by_id('error').textContent = error.message === '403' ? '请从托盘重新打开监控页。' : '读取失败，请检查本机服务后重试。';
}

async function refresh() {
  clearTimeout(timer);
  if (busy) return;
  let id = generation;
  try {
    const updated = await api('snapshot');
    if (generation !== id) return;
    const changed = JSON.stringify(updated) !== JSON.stringify(rows);
    rows = updated;
    if (!rows.some(row => row.key === current) && (current || rows.length)) {
      select(rows[0]?.key || '');
      id = generation;
    } else if (changed) render();
    if (current) {
      const data = await api('detail', {key: current, version});
      if (id !== generation) return;
      show_detail(data);
    }
    by_id('error').textContent = '';
  } catch (error) {
    if (id === generation) report_error(error);
  } finally {
    if (id === generation) timer = setTimeout(refresh, 750);
  }
}

function choices() {
  const query = filter.value.trim().toLowerCase();
  const matches = candidates.filter(row => [names[row.runtime], row.root, row.sid]
    .some(value => value.toLowerCase().includes(query)));
  if (!matches.some(row => row.key === selected)) selected = '';
  by_id('confirm').disabled = !selected;
  by_id('choices').replaceChildren(...matches.map(row => entry(row, selected, () => {
    selected = row.key;
    choices();
  })));
  if (!matches.length) by_id('choices').textContent = '未找到匹配的本机会话。';
}

by_id('import').onclick = by_id('start').onclick = async () => {
  if (busy) return;
  const id = ++discovery;
  filter.value = selected = '';
  candidates = [];
  by_id('confirm').disabled = true;
  by_id('choices').textContent = '正在查找本机记录…';
  picker.showModal();
  try {
    const found = await api('discover');
    if (id !== discovery || !picker.open) return;
    candidates = found;
    choices();
  } catch {
    if (id === discovery) by_id('choices').textContent = '无法获取候选，请重新打开导入窗口。';
  }
};
filter.oninput = choices;
by_id('cancel').onclick = () => picker.close();
by_id('remove').onclick = () => {
  pending_removal = current;
  removal.showModal();
};
by_id('keep').onclick = () => removal.close();

async function change(action, key) {
  if (busy || !key) return;
  busy = true;
  generation++;
  if (action === 'remove') select('');
  try {
    const result = await api(action, {key});
    rows = rows.filter(row => row.key !== key);
    if (action === 'add') rows.unshift(result);
    select(rows[0]?.key || '');
  } catch (error) {
    report_error(error);
  } finally {
    busy = false;
    refresh();
  }
}

by_id('confirm').onclick = () => {
  picker.close();
  change('add', selected);
};
by_id('forget').onclick = () => {
  removal.close();
  if (pending_removal === current) change('remove', pending_removal);
};
if (token) refresh();
else report_error(new Error('403'));
