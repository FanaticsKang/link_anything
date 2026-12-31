'use strict';

// 工作台的本机配对视图。按授权编号区分同一个 DSH 参与的不同问答。
function setup_pairs() {
  const entry = by_id('pair_open');
  const view = by_id('pair_view');
  const heading = by_id('pair_heading');
  const editor = by_id('pair_editor');
  const confirm = by_id('pair_removal');
  const save = by_id('pair_save');
  const labels = {
    idle: '已配对', queued: '排队中', processing: '处理中', answered: '已回复',
    question: '等待 Codex 回复', waiting_confirmation: '等待确认', failed: '问答失败',
    expired: '已超时', revoked: '授权已失效', unavailable: '会话不可用',
  };
  const kinds = {ask: '提问', answer: '回复', question: '反问', reply: '答复'};
  const clock = new Intl.DateTimeFormat('zh-CN', {month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false});
  let active = false, group = '', filter_key = '', last = '', cursor = '';
  let pairs = [], messages = [], pending = false, serial = 0, selected_source = '';
  let notice = '', legacy = false, plugin = '';
  const row_for = key => rows.find(row => row.key === key);
  const peers = key => pairs.filter(edge => edge.codex === key);
  const shares = key => pairs.filter(edge => edge.dsh === key).length;
  const available = row => row && row.status === 'ready' && row.archived === false;

  function button(text, style, action, id = '') {
    const item = element('button', text, style);
    item.type = 'button';
    if (id) item.id = id;
    item.onclick = action;
    return item;
  }

  function node(row) {
    const box = element('span', '', 'pair_node');
    const title = element('b', row.display_name);
    title.prepend(icon(row.runtime));
    const name = row.runtime === 'dsh' ? 'DSH' : 'Codex';
    box.append(title, element('small', [name, project(row).split(/[\\/]/).pop(), '会话 ' + row.number].join(' · ')));
    box.title = row.root + '\n' + row.sid;
    return box;
  }

  function open_group(key, peer = '') {
    const same = group === key;
    group = key;
    filter_key = peer;
    notice = '';
    if (!same) {
      cursor = '';
      messages = [];
      view.scrollTop = 0;
    }
    serial++;
    draw();
    if (group && !same) update(generation).catch(report_error);
  }

  function cut(edge) {
    const a = row_for(edge.codex), b = row_for(edge.dsh);
    by_id('pair_names').replaceChildren(node(a), icon('link'), node(b));
    confirm.querySelector('[role=alert]').textContent = '';
    by_id('pair_disconnect').onclick = () => change_pair(confirm, 'pair_remove', {id: edge.id},
      '已断开「' + a.display_name + '」与「' + b.display_name + '」的配对。');
    confirm.showModal();
  }

  function graph(source, edges, detail) {
    const box = element('div', '', 'pair_group' + (detail ? ' pair_detail' : ''));
    box.dataset.key = source.key;
    const origin = element('div', '', 'pair_origin');
    const focus = button('', 'pair_source', () => open_group(source.key));
    focus.append(element('small', '已配对 ' + edges.length + ' 个 DSH 会话'), node(source));
    if (detail) focus.title = '查看整组对话';
    else focus.append(element('span', '查看详情 ›', 'pair_more'));
    const add = button('添加配对', 'pair_add', () => create_pair(source.key));
    add.disabled = !available(source);
    if (add.disabled) add.title = '请先确认 Codex 原会话可用';
    add.prepend(icon('plus'));
    origin.append(focus, add);
    const targets = element('div', '', 'pair_branches');
    for (const edge of edges) {
      const peer = row_for(edge.dsh);
      const branch = element('div', '', 'pair_branch');
      const target = button('', 'pair_target', () => open_group(source.key,
        detail && filter_key === edge.id ? '' : edge.id));
      target.dataset.key = peer.key;
      if (detail) target.setAttribute('aria-pressed', edge.id === filter_key);
      const description = node(peer);
      const count = shares(peer.key);
      if (count > 1) description.append(element('small', '与 ' + count + ' 个 Codex 配对', 'pair_shared'));
      const state = element('span', labels[edge.status] || '状态未知', 'pair_status');
      state.dataset.status = edge.status;
      target.append(description, state);
      const unlink = button('断开', 'danger pair_cut', () => cut(edge));
      unlink.setAttribute('aria-label', '断开与' + peer.display_name + '的配对');
      branch.append(target, unlink);
      targets.append(branch);
    }
    box.append(origin, element('div', '', edges.length === 1 ? 'pair_line single' : 'pair_line'), targets);
    if (!detail) {
      // 整组空白处与源卡片均可进入。按钮各自响应，避免断开时误导航。
      box.onclick = event => {
        if (!event.target.closest('button')) open_group(source.key);
      };
    }
    return box;
  }

  function conversation(source, edges) {
    const bar = element('div', '', 'pair_filters');
    bar.append(element('h2', 'Agent 对话'));
    const tabs = element('div', '', 'pair_tabs');
    for (const edge of [null, ...edges]) {
      const id = edge?.id || '';
      const peer = edge && row_for(edge.dsh);
      const tab = button(peer ? peer.display_name : '全部', '', () => open_group(group, id), peer ? '' : 'pair_all');
      tab.setAttribute('aria-pressed', id === filter_key);
      if (peer) tab.title = peer.sid;
      tabs.append(tab);
    }
    bar.append(tabs);
    const log = element('div', '', 'pair_history');
    log.id = 'pair_log';
    const targets = new Map(edges.filter(p => !filter_key || filter_key === p.id).map(p => [p.id, row_for(p.dsh)]));
    if (!targets.size) {
      log.append(element('p', '这条连接已断开，请选择其他会话或查看全部。', 'pair_tip'));
      return [bar, log];
    }
    const items = document.createDocumentFragment();
    for (const message of messages) {
      const peer = targets.get(message.pair);
      if (!peer) continue;
      const forward = message.kind === 'ask' || message.kind === 'reply';
      const [from, to] = forward ? [source, peer] : [peer, source];
      const article = element('article', '', 'pair_message');
      const author = element('div', '', 'pair_author');
      const sender = element('b', from.display_name, from.runtime);
      const receiver = element('span', '→ ' + to.display_name);
      sender.title = from.sid;
      receiver.title = to.sid;
      author.append(sender, receiver, element('span', kinds[message.kind], 'pair_kind'),
        element('time', clock.format(new Date(message.created * 1000))));
      article.append(icon(from.runtime), author, element('p', message.body));
      items.append(article);
    }
    if (!items.childElementCount) items.append(element('p', '暂无通过 LA 转发的问答。', 'pair_tip'));
    log.append(items);
    return [bar, log];
  }

  function draw() {
    const groups = new Map();
    for (const edge of pairs) {
      if (!row_for(edge.codex) || !row_for(edge.dsh)) continue;
      if (!groups.has(edge.codex)) groups.set(edge.codex, []);
      groups.get(edge.codex).push(edge);
    }
    const anchor = document.activeElement;
    const old = view.scrollTop;
    const follow = view.scrollHeight - view.clientHeight - old < 48;
    const body = element('div', '', 'pair_body');
    const title = element('h1', '本机配对');
    const create = button('新建配对', 'primary', () => create_pair(), 'pair_new');
    create.prepend(icon('plus'));
    if (group && !groups.has(group)) {
      group = filter_key = cursor = '';
      messages = [];
    }
    if (notice) body.append(element('div', notice, 'pair_note'));
    if (plugin) body.append(element('p', plugin === 'outdated' ?
      '检测到旧版 DSH 插件。请更新本机插件并重新加载，再使用多对多问答。' :
      '未在默认目录找到 DSH 插件。转发前请在 DSH 桌面端加载 LA 本机插件。', 'pair_tip'));
    if (group) {
      const source = row_for(group), edges = groups.get(group);
      const back = button('本机配对', '', () => open_group(''), 'pair_back');
      back.prepend(icon('down'));
      title.textContent = source.display_name;
      heading.replaceChildren(back, element('span', '/', 'pair_sep'), title);
      body.append(graph(source, edges, true));
      if (edges.some(p => p.status === 'waiting_confirmation')) {
        body.append(element('p', '请在 DSH 中确认并打开原会话，再由 Codex 重新提问。', 'pair_tip'));
      }
      body.append(...conversation(source, edges));
    } else {
      heading.replaceChildren(icon('link'), title, create);
      if (legacy) {
        body.append(element('p', '原配对尚未匹配，请先导入原 Codex 和 DSH 会话。', 'pair_tip'));
      }
      if (groups.size) {
        const total = element('div', '', 'pair_total');
        total.append(element('b', '按 Codex 会话分组'), element('span', groups.size + ' 组　·　' + pairs.length + ' 条连接'));
        body.append(total);
        for (const [key, edges] of groups) body.append(graph(row_for(key), edges, false));
      } else {
        const empty = element('div', '', 'pair_empty');
        empty.append(icon('link'), element('h2', '还没有本机配对'),
          element('p', '从已监控的会话中选择一个 Codex 和一个或多个 DSH。'),
          button('新建配对', 'primary', () => create_pair()));
        body.append(empty);
      }
    }
    view.replaceChildren(body);
    view.scrollTop = group && follow && old > 0 ? view.scrollHeight : old;
    if (anchor?.id && by_id(anchor.id) && !anchor.isConnected) by_id(anchor.id).focus({preventScroll: true});
  }
  function create_pair(fixed = '') {
    const sources = by_id('pair_sources'), targets = by_id('pair_targets');
    const error = editor.querySelector('[role=alert]');
    by_id('pair_title').textContent = fixed ? '添加配对' : '新建配对';
    error.textContent = '';
    selected_source = fixed;
    function options(runtime, container, type, existing = []) {
      const choices = rows.filter(row => row.runtime === runtime && (!fixed || runtime !== 'codex' || row.key === fixed));
      const items = choices.map(row => {
        const label = element('label', '', 'pair_choice');
        const input = element('input', '');
        input.type = type;
        input.name = runtime;
        input.value = row.key;
        const paired = existing.some(edge => edge.dsh === row.key);
        input.checked = paired || row.key === selected_source;
        input.disabled = !available(row) || paired || (runtime === 'codex' && !!fixed);
        input.onchange = () => {
          if (runtime === 'codex') {
            selected_source = row.key;
            fill_targets();
          }
          count();
        };
        const name = node(row);
        if (paired || !available(row)) {
          name.append(element('small', paired ? '已配对' : row.archived ? '已归档' : '暂不可用'));
        }
        label.append(input, name);
        return label;
      });
      container.replaceChildren(...items);
      if (!choices.length) container.append(element('p', '请先导入要配对的 ' + (runtime === 'codex' ? 'Codex' : 'DSH') + ' 会话。'));
    }
    function fill_targets() {
      if (selected_source) options('dsh', targets, 'checkbox', peers(selected_source));
      else targets.replaceChildren(element('p', '请先选择一个 Codex 会话。'));
    }
    const checked = () => [...targets.querySelectorAll('input:checked:enabled')].map(input => input.value);
    function count() {
      const n = checked().length;
      save.disabled = !n || !available(row_for(selected_source)) || pending;
      save.textContent = n ? '确认配对（' + n + '）' : '确认配对';
    }
    options('codex', sources, 'radio');
    fill_targets();
    count();
    save.onclick = () => change_pair(editor, 'pair_add', {codex: selected_source, targets: checked()}, '已建立所选配对。');
    editor.showModal();
  }

  async function change_pair(dialog, action, body, message) {
    if (pending || !dialog.open) return;
    pending = true;
    serial++;
    const error = dialog.querySelector('[role=alert]');
    error.textContent = '';
    dialog.inert = true;
    try {
      await api(action, body);
      dialog.close();
      notice = message;
      last = '';
      await update(generation);
    } catch (err) {
      if (dialog.open) error.textContent = err.message === '403' ? '请从托盘重新打开工作台。' :
        '会话或配对状态已变化，请关闭后重新选择。';
      else report_error(err);
    } finally {
      dialog.inert = false;
      pending = false;
    }
  }

  async function update(id, changed = false) {
    if (group && !row_for(group)) open_group('');
    const request = ++serial;
    const state = await api('pair_state', {codex: group, cursor});
    if (id !== generation || request !== serial || !active) return;
    if (state.messages) messages = state.messages;
    const fingerprint = JSON.stringify([state.pairs, state.cursor, state.legacy_pending, state.plugin]);
    pairs = state.pairs;
    legacy = state.legacy_pending;
    plugin = state.plugin;
    cursor = state.cursor || '';
    by_id('pair_count').textContent = pairs.length || '';
    if (changed || last !== fingerprint) draw();
    last = fingerprint;
  }

  function leave() {
    if (!active) return;
    active = false;
    group = filter_key = cursor = last = notice = '';
    messages = [];
    serial++;
    entry.setAttribute('aria-pressed', 'false');
    heading.hidden = view.hidden = true;
    view.replaceChildren();
    heading.replaceChildren();
  }

  entry.onclick = () => {
    if (busy || pending) return;
    if (narrow.matches) sidebar(false);
    select('');
    active = true;
    entry.setAttribute('aria-pressed', 'true');
    by_id('empty').hidden = true;
    heading.hidden = view.hidden = false;
    view.textContent = '正在读取本机配对…';
    refresh();
  };
  by_id('pair_close').onclick = by_id('pair_abandon').onclick = () => editor.close();
  by_id('pair_cancel').onclick = () => confirm.close();
  function warn_on_remove(key) {
    const linked = pairs.some(edge => edge.codex === key || edge.dsh === key);
    for (const warning of document.querySelectorAll('.pair_warning')) warning.hidden = !linked;
    // 跨窗口添加或断开后，按当前授权重新核对提示。
    api('pair_state').then(state => {
      if (key !== current) return;
      const count = state.pairs.filter(edge => edge.codex === key || edge.dsh === key).length;
      for (const warning of document.querySelectorAll('.pair_warning')) {
        warning.hidden = !count;
        if (count) warning.textContent = '将同时解除 ' + count + ' 条本机配对，清除这些连接的 LA 问答记录。';
      }
    }).catch(() => {
      for (const warning of document.querySelectorAll('.pair_warning')) warning.hidden = false;
    });
  }
  return {leave, update, warn_on_remove, get active() { return active; }};
}
