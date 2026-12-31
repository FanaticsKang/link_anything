'use strict';

const by_id = id => document.getElementById(id);
const feed = by_id('feed');
const sessions = by_id('sessions');
const search = by_id('search');
const picker = by_id('picker');
const filter = by_id('filter');
const details = by_id('details');
const alias = by_id('alias');
const removal = by_id('removal');
const narrow = matchMedia('(max-width: 760px)');
const collapsed = new Set();
const names = {dsh: 'DeepSeek', codex: 'Codex', zcode: 'ZCode'};
let source = 'dsh';
const tasks = {running: '执行中', completed: '已完成', interrupted: '已中断', failed: '失败', unknown: '未知'};
const roles = {user: '用户输入', agent: '助手回复', progress: '公开进度'};
const paths = {
  link: 'M9 15l6-6M8 10l-3 3a4.2 4.2 0 006 6l3-3M10 8l3-3a4.2 4.2 0 016 6l-3 3',
  panel: 'M4 4h16v16H4zM10 4v16',
  plus: 'M5 12h14M12 5v14',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
  info: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 11v5M12 7v.2',
  close: 'M6 6l12 12M6 18L18 6',
  folder: 'M3 6h6l2 2h10v11H3z',
  down: 'M6 9l6 6 6-6',
  lock: 'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3',
  codex: 'M3 12a9 9 0 1 1 18 0 9 9 0 1 1-18 0M8 9l3 3-3 3m5 0h3',
  dsh: 'M3 6h7a6 6 0 1 1 0 12H3l4-6zM16 7l4-3v4',
  zcode: 'M5 5h14L5 19h14',
};

function icon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add(name);
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', paths[name]);
  svg.append(path);
  return svg;
}

for (const node of document.querySelectorAll('[data-icon]')) node.prepend(icon(node.dataset.icon));

function element(tag, text, style = '') {
  const node = document.createElement(tag);
  node.className = style;
  node.textContent = text;
  return node;
}

const token = new URLSearchParams(location.hash.slice(1)).get('token') || sessionStorage.getItem('la_token');
history.replaceState(null, '', location.pathname);
if (token) sessionStorage.setItem('la_token', token);

async function api(action, body = {}) {
  const response = await fetch('/api/desktop/' + action, {
    method: 'POST',
    headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(response.status);
  return response.json();
}

let rows = [], candidates = [];
let current = '', version = '', selected = '';
let generation = 0, discovery = 0, edit_revision = 0, timer;
let busy = '';

function update_controls() {
  for (const id of ['save', 'restore', 'remove', 'forget', 'import', 'start']) {
    by_id(id).disabled = !!busy;
  }
  by_id('confirm').disabled = !!busy || !selected;
  const removing = busy === 'remove' && current === removal.dataset.key;
  by_id('info').disabled = busy === 'add' || removing;
  alias.disabled = removing;
}

function sidebar(open) {
  by_id('sidebar').hidden = !open;
  by_id('toggle').hidden = open && !narrow.matches;
  document.querySelector('main').inert = open && narrow.matches;
}

by_id('toggle').onclick = () => {
  sidebar(true);
  search.focus();
};
by_id('collapse').onclick = () => {
  sidebar(false);
  by_id('toggle').focus();
};
by_id('sidebar').onkeydown = event => {
  if (event.key === 'Escape' && narrow.matches && !search.value) by_id('collapse').click();
};
narrow.onchange = () => sidebar(!narrow.matches);
sidebar(!narrow.matches);

function matches(row, query) {
  return [row.custom_name, row.native_title, '会话 ' + row.number, row.runtime, names[row.runtime], project(row), row.root, row.sid]
    .some(value => value && value.toLowerCase().includes(query));
}

function archive(row) {
  if (row.archived == null) return '归档未知';
  return row.archived ? '已归档' : '未归档';
}

function monitoring(row) {
  if (row.status === 'ready') return '监控中';
  return row.reason || (row.status === 'waiting' ? '等待记录' : '读取失败');
}

function state(row) {
  if (row.status !== 'ready') return monitoring(row);
  return row.archived ? '已归档' : tasks[row.task];
}

// linked worktree 由服务端指回主仓库，旧数据回退会话目录。
function project(row) {
  return row.project || row.root;
}

// 原生路径已由服务端规范化，Windows 路径忽略大小写。
function project_key(root) {
  const path = root.replaceAll('\\', '/').replace(/\/+$/, '') || '/';
  return /^[a-z]:|^\/\//i.test(path) ? path.toLowerCase() : path;
}

function project_labels(items = rows) {
  const projects = new Map();
  for (const row of items) {
    const path = project(row);
    const key = project_key(path);
    projects.set(key, path.split(/[\\/]+/).filter(Boolean));
  }
  const labels = new Map();
  for (const [key, parts] of projects) {
    let depth = 1;
    const segments = key.split('/');
    while (depth < parts.length) {
      const suffix = '/' + segments.slice(-depth).join('/');
      if (![...projects.keys()].some(other => other !== key && other.endsWith(suffix))) break;
      depth++;
    }
    const parent = parts.slice(-depth, -1).join('/');
    labels.set(key, (parts.at(-1) || '/') + (parent ? ' · ' + parent : ''));
  }
  return labels;
}

function session_button(row) {
  const button = element('button', '', 'session');
  button.dataset.key = row.key;
  button.setAttribute('aria-pressed', row.key === current);
  button.title = names[row.runtime] + ' · ' + row.display_name + ' · ' + state(row);
  button.setAttribute('aria-label', button.title);
  const status = element('small', state(row), row.archived ? '' : row.task);
  button.append(icon(row.runtime), element('span', row.display_name));
  if (row.pair_count) {
    const links = element('b', row.pair_count, 'pair_badge');
    links.prepend(icon('link'));
    links.title = '本机配对 ' + row.pair_count + ' 条';
    button.append(links);
    button.setAttribute('aria-label', button.title + ' · ' + links.title);
  }
  button.append(status);
  button.onclick = () => {
    if (narrow.matches) by_id('collapse').click();
    if (current === row.key && !pairing?.active) return;
    select(row.key);
    refresh();
  };
  return button;
}

function project_groups(items) {
  const groups = new Map();
  for (const row of items) {
    const key = project_key(project(row));
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  return groups;
}

function tree(labels = project_labels()) {
  const query = search.value.trim().toLowerCase();
  const groups = project_groups(rows.filter(row => matches(row, query)));
  const focus = document.activeElement.dataset.key;
  const nodes = [];
  for (const [key, group] of groups) {
    const button = element('button', '', 'group');
    button.dataset.key = key;
    button.title = project(group[0]);
    button.append(icon('folder'), element('span', labels.get(key)), icon('down'));
    const open = !collapsed.has(key);
    button.setAttribute('aria-expanded', open);
    button.onclick = () => {
      if (open) collapsed.add(key);
      else collapsed.delete(key);
      tree(labels);
    };
    nodes.push(button);
    if (open) nodes.push(...group.map(session_button));
  }
  sessions.replaceChildren(...nodes);
  if (!nodes.length) sessions.textContent = rows.length ? '没有匹配的会话' : '尚未导入会话';
  if (focus) nodes.find(node => node.dataset.key === focus)?.focus({preventScroll: true});
}

search.oninput = () => {
  if (search.value) collapsed.clear();
  tree();
};

function show_info(row) {
  by_id('native').textContent = (row.native_title || '暂无原生标题') + (row.title_stale ? '（暂未更新）' : '');
  by_id('source').textContent = names[row.runtime];
  const path = project(row);
  by_id('path').textContent = path;
  by_id('cwd').textContent = row.root;
  by_id('cwd_row').hidden = row.root === path;
  by_id('sid').textContent = row.sid;
  by_id('monitor').textContent = monitoring(row) + ' · ' + archive(row) + ' · ' + tasks[row.task];
}

function render() {
  update_controls();
  const labels = project_labels();
  tree(labels);
  by_id('count').textContent = rows.length;
  const total = rows.reduce((count, row) => count + (row.runtime === 'codex' ? row.pair_count || 0 : 0), 0);
  by_id('pair_count').textContent = total || '';
  by_id('running').textContent = rows.filter(row => row.task === 'running').length;
  const active = rows.find(row => row.key === current);
  by_id('empty').hidden = !!active || pairing?.active || devices?.active;
  by_id('heading').hidden = by_id('summary').hidden = feed.hidden = !active;
  consultation?.render();
  if (!active) return;
  by_id('project').textContent = labels.get(project_key(project(active)));
  by_id('identity').textContent = by_id('identity').title = active.display_name;
  by_id('status').textContent = active.archived ? '已归档 · ' + tasks[active.task] : state(active);
  by_id('status').className = active.task;
  by_id('inputs').textContent = '输入 ' + active.inputs;
  by_id('replies').textContent = '回复 ' + active.replies;
  if (details.open) show_info(active);
}

function select(key) {
  removal.close();
  details.close();
  generation++;
  pairing?.leave();
  devices?.leave();
  current = key;
  version = '';
  feed.replaceChildren();
  render();
}

function highlight_code(code, language) {
  try {
    if (language && window.hljs?.getLanguage(language)) {
      return hljs.highlight(code, {language}).value;
    }
  } catch {
    // 返回空串，由 Markdown 解析器转义代码原文。
  }
  return '';
}

function create_markdown() {
  const parser = window.markdownit({html: false, linkify: false, highlight: highlight_code});
  parser.disable(['autolink', 'reference']);
  const rules = parser.renderer.rules;
  parser.validateLink = url => /^https?:\/\//i.test(url);
  // 只在行内解析阶段识别转义链接，保留代码块和行内代码原文。
  parser.core.ruler.before('inline', 'escaped_links', state => {
    for (const token of state.tokens) {
      if (token.type !== 'inline') continue;
      token.content = token.content.replace(/\]\\\((https?\\:\/\/[^\s()]+)\)/gi,
        (_, url) => '](' + url.replace(/\\([:/.])/g, '$1') + ')');
    }
  });
  rules.link_open = (tokens, index) => {
    const href = parser.utils.escapeHtml(tokens[index].attrGet('href'));
    return `<a href="${href}" target="_blank" rel="noopener noreferrer">`;
  };
  rules.image = (tokens, index) => parser.utils.escapeHtml(tokens[index].content);
  rules.table_open = () => '<div class="table"><table>\n';
  rules.table_close = () => '</table></div>\n';
  // 将表格对齐转换为固定类名，避免内联样式。
  rules.th_open = rules.td_open = (tokens, index) => {
    const cell = tokens[index];
    const align = cell.attrGet('style');
    if (align === 'text-align:right') return `<${cell.tag} class="right">`;
    if (align === 'text-align:center') return `<${cell.tag} class="center">`;
    return `<${cell.tag}>`;
  };
  return parser;
}

let markdown;
function render_answer(text) {
  if (!window.markdownit) return document.createTextNode(text);
  try {
    markdown ??= create_markdown();
    const body = element('div', '', 'markdown');
    body.innerHTML = markdown.render(text);
    return body;
  } catch {
    return document.createTextNode(text);
  }
}

function show_detail(data) {
  if (!data.turns) return;
  const edge = feed.getBoundingClientRect().top;
  const follow = !version || feed.scrollHeight - feed.clientHeight - feed.scrollTop < 24;
  const anchor = !follow && Array.from(feed.children).find(node => node.getBoundingClientRect().bottom > edge);
  const offset = anchor && anchor.getBoundingClientRect().top;
  version = data.version;
  const messages = data.turns.map(turn => {
    const article = element('article', '', turn.role);
    article.dataset.id = turn.id;
    const author = element('strong', turn.role === 'agent' ? names[data.runtime] : roles[turn.role], 'author');
    if (turn.role === 'agent') author.prepend(icon(data.runtime));
    article.append(author, turn.role === 'agent' ? render_answer(turn.text) : document.createTextNode(turn.text));
    return article;
  });
  feed.replaceChildren(...messages);
  if (!messages.length) feed.append(element('p', data.reason || '暂无可见消息'));
  if (follow) {
    feed.scrollTop = feed.scrollHeight;
    return;
  }
  const target = anchor && messages.find(node => node.dataset.id === anchor.dataset.id);
  feed.scrollTop = target ? feed.scrollTop + target.getBoundingClientRect().top - offset : 0;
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
    if (!pairing?.active && !devices?.active && (current || rows.length) && !rows.some(row => row.key === current)) {
      select(rows[0]?.key || '');
      id = generation;
    } else if (changed) render();
    devices?.update(id);
    if (pairing?.active) {
      await pairing.update(id, changed);
    } else if (current) {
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
  const matches_query = candidates.filter(row => matches(row, query));
  by_id('sources').replaceChildren(...Object.entries(names).map(([runtime, name]) => {
    const button = element('button', '', 'row');
    const count = matches_query.filter(row => row.runtime === runtime).length;
    button.append(icon(runtime), element('span', name), element('small', String(count)));
    button.setAttribute('aria-pressed', runtime === source);
    button.onclick = () => {
      if (runtime === source) return;
      source = runtime;
      selected = '';
      choices();
    };
    return button;
  }));
  const found = matches_query.filter(row => row.runtime === source);
  const groups = project_groups(found);
  const labels = project_labels(found);
  if (!found.some(row => row.key === selected)) selected = '';
  by_id('confirm').disabled = !selected;
  const list = by_id('choices');
  list.scrollTop = 0;
  const choice_button = row => {
    const button = element('button', '');
    const title = element('strong', row.display_name, 'row');
    title.prepend(icon(row.runtime));
    button.append(title, element('small', [names[row.runtime], archive(row),
      new Date(row.updated * 1000).toLocaleString('zh-CN')].join(' · ')),
      element('small', row.root), element('small', row.sid, 'sid'));
    button.setAttribute('aria-pressed', row.key === selected);
    button.onclick = () => {
      list.querySelector('[aria-pressed=true]')?.setAttribute('aria-pressed', false);
      button.setAttribute('aria-pressed', true);
      selected = row.key;
      by_id('confirm').disabled = false;
    };
    return button;
  };
  list.replaceChildren(...Array.from(groups, ([key, group]) => {
    const folder = element('details', '');
    const heading = element('summary', '', 'row');
    heading.title = project(group[0]);
    heading.append(icon('folder'), element('span', labels.get(key)),
      element('small', String(group.length)), icon('down'));
    folder.open = groups.size === 1 || !!query || group.some(row => row.key === selected);
    folder.append(heading, ...group.map(choice_button));
    folder.ontoggle = () => {
      if (folder.open || !folder.isConnected) return;
      const active = folder.querySelector('[aria-pressed=true]');
      if (!active) return;
      active.setAttribute('aria-pressed', false);
      selected = '';
      by_id('confirm').disabled = true;
    };
    return folder;
  }));
  if (!found.length) list.textContent = candidates.length ? '没有匹配的会话' : '未找到本机会话';
}

by_id('import').onclick = by_id('start').onclick = async () => {
  if (busy) return;
  const id = ++discovery;
  filter.value = selected = '';
  candidates = [];
  choices();
  by_id('choices').textContent = '正在查找本机记录…';
  picker.showModal();
  try {
    const found = await api('discover');
    if (id !== discovery || !picker.open) return;
    candidates = found;
    if (!found.some(row => row.runtime === source) && found.length) source = found[0].runtime;
    choices();
  } catch {
    if (id === discovery) by_id('choices').textContent = '无法获取候选，请重新打开导入窗口。';
  }
};
filter.oninput = choices;
by_id('cancel').onclick = () => picker.close();

by_id('info').onclick = () => {
  const row = rows.find(row => row.key === current);
  if (!row) return;
  details.dataset.key = row.key;
  edit_revision++;
  alias.value = row.custom_name || '';
  by_id('notice').textContent = '';
  show_info(row);
  details.showModal();
};
by_id('close').onclick = () => details.close();
by_id('remove').onclick = () => {
  if (details.dataset.key !== current) return;
  pairing?.warn_on_remove(current);
  devices?.warn_on_remove(current);
  if (consultation?.remove()) {
    details.close();
    return;
  }
  removal.dataset.key = details.dataset.key;
  by_id('target').textContent = by_id('identity').textContent;
  removal.showModal();
};
by_id('keep').onclick = () => removal.close();

async function change(action, key, name) {
  if (busy || !key) return;
  busy = action;
  update_controls();
  const id = ++generation;
  const revision = edit_revision;
  const notice = by_id('notice');
  try {
    const result = await api(action, {key, name});
    if (id !== generation) return;
    if (action === 'rename') {
      rows = rows.map(row => row.key === key ? result : row);
      render();
      if (details.open && revision === edit_revision) {
        alias.value = result.custom_name || '';
        notice.textContent = result.custom_name ? '已保存到 LA' : '已恢复默认显示';
      }
      return;
    }
    rows = rows.filter(row => row.key !== key);
    if (action === 'add') {
      rows.unshift(result);
      collapsed.delete(project_key(project(result)));
      search.value = '';
      if (narrow.matches) by_id('collapse').click();
    }
    select(rows[0]?.key || '');
    sessions.querySelector('[aria-pressed=true]')?.scrollIntoView({block: 'nearest'});
  } catch (error) {
    if (id !== generation || revision !== edit_revision) return;
    if (details.open) notice.textContent = error.message === '400' ? '名称须为单行，最多 80 个字符' : '操作失败，请重试';
    else report_error(error);
  } finally {
    busy = '';
    update_controls();
    refresh();
  }
}

by_id('editor').onsubmit = event => {
  event.preventDefault();
  change('rename', details.dataset.key, alias.value);
};
alias.oninput = () => {
  edit_revision++;
  by_id('notice').textContent = '';
};
by_id('restore').onclick = () => change('rename', details.dataset.key, '');
by_id('confirm').onclick = () => {
  picker.close();
  change('add', selected);
};
by_id('forget').onclick = () => {
  removal.close();
  change('remove', removal.dataset.key);
};

const quota_interval = 300000;
let quota_pending = false, quota_due = 0, quota_timer;

async function refresh_plan_quota() {
  if (document.hidden || quota_pending || Date.now() < quota_due) return;
  quota_pending = true;
  clearTimeout(quota_timer);
  const bar = by_id('plan_quota');
  try {
    const {items} = await api('plan_quota');
    bar.replaceChildren(...items.map(({name, detail}) => {
      const item = element('span');
      item.append(element('b', name), detail);
      return item;
    }));
  } catch {
    bar.textContent = '暂无法查询';
  } finally {
    quota_pending = false;
    quota_due = Date.now() + quota_interval;
    quota_timer = setTimeout(refresh_plan_quota, quota_interval);
  }
}

const pairing = token && typeof setup_pairs === 'function' ? setup_pairs() : null;
const devices = token && typeof setup_device_pairs === 'function' ? setup_device_pairs() : null;
const consultation = token && typeof setup_consultation === 'function' ? setup_consultation() : null;
render();
if (token) {
  refresh();
  refresh_plan_quota();
  document.addEventListener('visibilitychange', refresh_plan_quota);
}
else report_error(new Error('403'));
