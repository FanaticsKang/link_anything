'use strict';

// 跨电脑配对只使用工作台返回的设备和会话名片，不把远端会话加入本机监控树。
function setup_device_pairs() {
  const entry = by_id('device_open'), view = by_id('device_view'), heading = by_id('pair_heading');
  const login = by_id('device_login'), password = by_id('device_password'), account = by_id('device_account');
  const editor = by_id('device_editor'), save = by_id('device_save'), peer = by_id('device_peer');
  const policy = by_id('device_policy'), access = by_id('device_access'), confirm = by_id('device_confirm');
  const pending = by_id('device_pending'), inbox = by_id('device_inbox'), notice = by_id('device_notice');
  const policies = {deny: '不接受工作', confirm: '每次单独确认', allow: '始终允许'};
  const states = {idle: '空闲', busy: '忙碌', closed: '已关闭，请手动打开原会话', unavailable: '会话不可用'};
  const kinds = {message: '消息', received: 'LA 已接收', question: '反问', supplement: '补充', status: '进度', result: '结果'};
  const progress = {
    queued: '排队中', waiting_open: '请手动打开原会话', waiting_confirmation: '待确认',
    submitted: '已提交，等待原应用接手', running: '执行中', completed: '已完成', declined: '已拒绝',
    busy: '会话忙碌', expired: '已过期', unavailable: '不可用', interrupted: '等待中断，请核实原应用',
    unknown: '结果未知，操作可能继续，请在原应用中核实',
  };
  const errors = {
    unsupported: 'Center 不支持跨电脑配对，请升级后重试。', invalid_url: '请填写可信 Center 的 HTTPS 地址。',
    invalid_credentials: '账号、密码或登录凭据无效，请重新登录。', credentials_unavailable: '本机凭据不可用，请检查存储权限。',
    offline: '无法连接 Center，请检查地址和网络。', device_removed: '此设备已移除，请重新登录。',
    logout_pending: '本机退出尚未保存，请重试退出登录。', logged_out_locally: '本机已退出，Center 尚未确认注销。',
    stale_pair: '配对已变更，请刷新后核对。', stale_card: '会话信息或权限已变更，请关闭并重新打开窗口以刷新选择。',
    stale_decision: '此待办已变更、处理或到期，请核对最新状态。', unavailable: '请核对设备、会话和可用能力。',
    rate_limited: '操作过于频繁，请稍后重试。', 403: '请从托盘重新打开工作台。',
  };
  let active = false, saving = false, serial = 0, reading, state, selected = '', editing;
  let directory = '', shown = '';
  const approvals = new Map();
  const local_id = () => state.connection.device_id;
  const device = id => state.devices.find(row => row.device_id === id);
  const card = (id, agent) => state.cards.find(row => row.device_id === id && row.agent_id === agent);
  const recipient = key => state?.cards.find(row => row.device_id === local_id() && row.key === key);
  const stamp = seconds => new Date(seconds * 1000).toLocaleString('zh-CN', {hour12: false});

  function button(label, style, action) {
    const item = element('button', label, style);
    item.onclick = action;
    return item;
  }

  function alert(box, message = '') {
    box.querySelector('[role=alert]').textContent = message;
  }

  function show(dialog) {
    alert(dialog);
    dialog.showModal();
  }

  function device_name(id) {
    const row = device(id);
    if (!row) return id;
    return state.devices.some(d => d !== row && d.name === row.name) ? row.name + ' · ' + id : row.name;
  }

  function identity(item) {
    const row = card(item.device_id, item.agent_id);
    return device_name(item.device_id) + ' / ' + (row ? [row.name, row.runtime === 'dsh' ? 'DSH' : 'Codex',
      row.short_id, row.project_label || '项目未标注'].join(' · ') : '会话 ' + item.agent_id);
  }

  function permission(row) {
    const label = element('span', policies[row.policy], 'device_permission');
    label.dataset.policy = row.policy;
    label.dataset[row.device_id === local_id() ? 'local' : 'peer'] = '';
    return label;
  }

  function endpoint(device_id, agent_id, paired = false) {
    const row = card(device_id, agent_id);
    const node = element('span', '', 'pair_node');
    const online = device(device_id)?.online;
    if (paired) {
      const host = element('small', (device_id === local_id() ? '本机 · ' : '') + device_name(device_id));
      host.append(element('span', online ? '在线' : '离线', online ? 'device_online' : ''));
      node.append(host);
    }
    if (!row) {
      node.append(element('b', '会话 ' + agent_id), element('small', '暂无会话名片'));
      return node;
    }
    const title = element('b', row.name);
    title.prepend(icon(row.runtime));
    const info = [row.runtime === 'dsh' ? 'DSH' : 'Codex', row.short_id, row.project_label || '项目未标注'];
    const {identify, read, execute} = row.capabilities;
    const ability = [states[row.state], !identify ? '身份未核实' : read ? '受限问答' : '问答不可用',
      execute && identify ? '支持执行' : '执行不可用'];
    const mode = element('small', '接收工作 · ');
    mode.append(permission(row));
    node.append(title, element('small', info.join(' · ')), element('small', ability.join(' · ')), mode);
    return node;
  }

  // 不从转发记录恢复决定。只接受当前待办中的本机接收会话和一次性决定编号。
  function waiting() {
    if (!state?.connection.online) return [];
    return state.pending.filter(item => item.decision_id && item.expires_at * 1000 > Date.now() &&
      item.target.device_id === local_id() && state.pairs.some(edge => edge.pair_id === item.pair_id &&
        edge.key === item.key && edge.agent_id === item.target.agent_id &&
        edge.peer_device_id === item.source.device_id && edge.peer_agent_id === item.source.agent_id));
  }

  function request(item) {
    const box = element('section', '', 'summary');
    box.append(element('strong', '来源　' + identity(item.source)), element('strong', '接收　' + identity(item.target)),
      element('small', '确认截止　' + stamp(item.expires_at)), element('h3', '原文'), element('div', item.body, 'device_text'),
      element('h3', '拟执行的操作'));
    const tools = {write_file: '写入文件', run_script: '运行脚本', run_tests: '运行测试', ssh: 'SSH 命令', deploy: '部署'};
    const fields = {content: '写入内容', command: '远程命令', argv: '参数列表'};
    for (const {tool, target, args} of item.operations) {
      box.append(element('b', (tools[tool] || tool) + ' · ' + target));
      for (const [key, value] of Object.entries(args)) {
        // 保留完整参数和字符串边界，含换行、空串和多个命令行参数。
        box.append(element('div', (fields[key] || key) + '　' + JSON.stringify(value), 'device_text'));
      }
    }
    box.append(element('p', '可能使用原应用已有工具、SSH 连接和授权，并在原应用中留痕。', 'warning'));
    const actions = element('div', '', 'actions');
    const {message_id, decision_id} = item;
    function decide(allow) {
      if (!inbox.open || !box.isConnected || !waiting().some(row =>
        row.message_id === message_id && row.decision_id === decision_id)) return;
      submit(inbox, 'decide', {message_id, decision_id, allow});
    }
    actions.append(button('拒绝', 'danger device_reject', () => decide(false)),
      button('同意本次工作', 'primary device_approve', () => decide(true)));
    box.append(actions);
    return box;
  }

  function finish_pending(decision_id, label) {
    const actions = approvals.get(decision_id)?.querySelector('.actions');
    if (!actions?.querySelector('button:enabled')) return;
    const done = element('button', label);
    done.disabled = true;
    actions.replaceChildren(done);
  }

  function draw_pending() {
    const items = waiting();
    pending.hidden = !items.length;
    pending.textContent = '跨电脑待确认 ' + items.length;
    if (!inbox.open) return;
    // 本次开窗只追加新行。已处理、到期或在别处失效的待办保留原位，避免连点落到下一项。
    const list = by_id('device_requests');
    const current_ids = new Set(items.map(item => item.decision_id));
    for (const id of approvals.keys()) {
      if (!current_ids.has(id)) finish_pending(id, '已处理或已失效');
    }
    for (const item of items) {
      if (approvals.has(item.decision_id)) continue;
      const row = request(item);
      approvals.set(item.decision_id, row);
      list.append(row);
    }
  }

  function timeline(edge) {
    const log = element('div', '', 'pair_history');
    log.id = 'device_log';
    const edit = button('此会话的工作权限', '', () => edit_policy(edge.key));
    edit.id = 'device_edit';
    edit.disabled = !recipient(edge.key);
    const title = element('div', '', 'pair_filters');
    title.append(element('h2', '转发记录'), edit);
    log.append(title, element('p', '本机保留此连接最近 200 条记录，远端接收权限仅可在对端修改。', 'note'));
    // 服务按 seq 升序返回。重启后的最后一条可能是带中断标记的回执或反问。
    const groups = new Map();
    for (const event of state.messages) {
      if (event.pair_id !== edge.pair_id) continue;
      if (!groups.has(event.message_id)) groups.set(event.message_id, []);
      groups.get(event.message_id).push(event);
    }
    if (!groups.size) log.append(element('p', '暂无通过 LA 转发的消息。', 'pair_tip'));
    for (const [id, events] of groups) {
      const group = element('section', '', 'device_thread');
      const last = events.at(-1);
      const name = element('div', '', 'pair_author');
      name.append(element('b', '消息 · ' + id), element('span', progress[last.state] || kinds[last.kind], 'pair_kind'));
      group.append(name);
      for (const event of events) {
        const from = event.incoming ? device_name(edge.peer_device_id) : '本机';
        const author = element('div', '', 'pair_author');
        const label = event.kind === 'status' ? progress[event.state] : kinds[event.kind];
        author.append(element('span', from + ' · ' + label), element('time', stamp(event.created)));
        group.append(author);
        if (event.body) group.append(element('div', event.body, 'device_text'));
      }
      log.append(group);
    }
    return log;
  }

  function connection(edge) {
    const {agent_id, peer_device_id, peer_agent_id, pair_id, revision} = edge;
    const box = element('section', '', 'device_link');
    box.dataset.pair = pair_id;
    const strip = element('div', '', 'device_strip');
    const detail = button(selected === pair_id ? '收起详情' : '查看详情', 'device_detail', () => {
      selected = selected === pair_id ? '' : pair_id;
      draw_connections();
      by_id('device_log')?.scrollIntoView({block: 'nearest'});
    });
    detail.setAttribute('aria-expanded', selected === pair_id);
    const cut = button('断开', 'danger device_cut', () => {
      const local = identity({device_id: local_id(), agent_id});
      const remote = identity({device_id: peer_device_id, agent_id: peer_agent_id});
      confirm_change('断开', local + ' ↔ ' + remote, '两端 LA 将清除此连接的转发记录，离线端上线后同步。其他配对和会话权限保留。',
        'unpair', {pair_id, revision});
    });
    const actions = element('div', '', 'device_tools');
    actions.append(detail, cut);
    strip.append(endpoint(local_id(), agent_id, true), icon('link'), endpoint(peer_device_id, peer_agent_id, true), actions);
    box.append(strip);
    if (selected === pair_id) box.append(timeline(edge));
    return box;
  }

  function draw_connections() {
    const list = by_id('device_connections');
    if (!state.pairs.some(edge => edge.pair_id === selected)) selected = '';
    by_id('device_total').textContent = '已配对 · ' + state.pairs.length;
    list.replaceChildren(...state.pairs.map(connection));
    if (state.pairs.length) return;
    const empty = element('div', '', 'pair_empty');
    empty.append(icon('link'), element('h2', '还没有跨电脑配对'),
      element('p', '在另一台电脑登录同一个账号，再选择两端的会话。'));
    list.append(empty);
  }

  function draw_account() {
    const {online, url, user_id, error, revocations} = state.connection;
    const status = element('b', online ? '在线' : error ? '离线' : '同步中', online ? 'device_online' : 'warning');
    const host = element('b', device_name(local_id()) + ' · 本机');
    host.append(status);
    const profile = by_id('device_status');
    profile.replaceChildren(host, element('div', user_id + ' · ' + url, 'note'));
    if (error) profile.append(element('div', errors[error] || '同步异常，请检查 Center。', 'warning'));
    if (revocations.length) profile.append(element('div', revocations.length + ' 条断开操作待同步', 'warning'));
    by_id('device_new').disabled = !online;
    by_id('device_logout').textContent = error === 'logout_pending' ? '重试退出登录' : '退出登录';
    by_id('device_list').replaceChildren(...state.devices.map(row => {
      const item = element('div', '', 'row');
      const local = row.device_id === local_id();
      const name = device_name(row.device_id) + (local ? ' · 本机' : '');
      const remove = button('移除设备', 'danger', () => confirm_change('移除设备', name,
        '撤销该设备的登录、所有配对和会话工作权限。两端 LA 将清除相关转发记录，离线端上线后同步。',
        'remove', {device_id: row.device_id}));
      remove.disabled = !online;
      item.append(element('b', name), element('span', row.online ? '在线' : '离线', row.online ? 'device_online' : 'note'), remove);
      return item;
    }));
  }

  function confirm_change(label, subject, effect, action, data) {
    by_id('device_confirm_title').textContent = label + '？';
    by_id('device_subject').textContent = subject;
    by_id('device_effect').textContent = effect;
    const accept = by_id('device_accept');
    accept.textContent = '确认' + label;
    accept.onclick = () => submit(confirm, action, data);
    show(confirm);
  }

  function choice_input(group, value, type = 'radio') {
    const input = element('input');
    input.name = group;
    input.type = type;
    input.value = value;
    return input;
  }

  function edit_policy(key) {
    editing = recipient(key);
    if (!editing) return;
    const {card_revision: expected, policy: previous} = editing;
    const submit_policy = by_id('device_policy_save');
    by_id('device_recipient').replaceChildren(element('strong', identity(editing)),
      element('small', editing.capabilities.execute ? '支持执行' : '当前执行不可用，修改权限不会增加原端能力。'));
    by_id('device_risk').hidden = previous !== 'allow';
    submit_policy.disabled = true;
    by_id('device_modes').replaceChildren(...Object.entries(policies).map(([value, label]) => {
      const item = element('label', label, 'pair_choice');
      const input = choice_input('device_mode', value);
      input.checked = value === previous;
      input.onchange = () => {
        by_id('device_risk').hidden = value !== 'allow';
        submit_policy.disabled = value === previous || recipient(key)?.card_revision !== expected;
        submit_policy.onclick = () => submit(policy, 'policy', {key, expected, policy: value});
      };
      item.prepend(input);
      return item;
    }));
    show(policy);
  }

  function directory_version() {
    return JSON.stringify([state.connection.online, state.devices, state.pairs,
      state.cards.map(row => [row.device_id, row.agent_id, row.card_revision, row.capabilities])]);
  }

  function choose() {
    directory = directory_version();
    const sources = by_id('device_sources'), targets = by_id('device_targets');
    const preview = by_id('device_preview');
    const remotes = state.devices.filter(d => d.device_id !== local_id());
    let source;
    const selected_cards = new Set();
    function count() {
      const count = selected_cards.size;
      save.disabled = !count || directory !== directory_version();
      save.textContent = count ? '确认配对（' + count + '）' : '确认配对';
      preview.replaceChildren();
      for (const target of selected_cards) {
        const row = element('div');
        row.append(source.name + ' · ' + source.short_id + '（', permission(source), '） ↔ ',
          target.name + ' · ' + target.short_id + '（', permission(target), '）');
        preview.append(row);
      }
      if (count && [source, ...selected_cards].some(row => row.policy === 'allow')) {
        preview.append(element('strong', '始终允许也适用于这些新来源，可能修改项目、运行工具并消耗额度。', 'warning'));
      }
    }
    function choices(list, id, local) {
      const rows = state.cards.filter(row => row.device_id === id);
      list.replaceChildren(...rows.map(row => {
        const label = element('label', '', 'pair_choice');
        const input = choice_input(list.id, row.agent_id, local ? 'radio' : 'checkbox');
        const paired = !local && source && state.pairs.some(edge => edge.agent_id === source.agent_id &&
          edge.peer_device_id === id && edge.peer_agent_id === row.agent_id);
        const node = endpoint(id, row.agent_id);
        if (paired) node.append(element('small', '已配对', 'pair_shared'));
        input.disabled = !device(id)?.online || !row.capabilities.identify || !row.capabilities.read ||
          row.state === 'unavailable' || (!local && (!source || paired));
        input.onchange = () => {
          if (local) {
            source = row;
            fill_targets();
            return;
          }
          if (input.checked) selected_cards.add(row);
          else selected_cards.delete(row);
          count();
        };
        label.append(input, node);
        return label;
      }));
      if (!rows.length) list.append(element('p', local ? '请先导入可核实的本机会话。' :
        '请让另一台电脑登录同一账号并导入会话。', 'note'));
    }
    function fill_targets() {
      selected_cards.clear();
      choices(targets, peer.value, false);
      count();
    }
    by_id('device_origin').textContent = device_name(local_id()) + ' · 本机单选';
    choices(sources, local_id(), true);
    peer.replaceChildren(...remotes.map(d => {
      const option = element('option', device_name(d.device_id) + (d.online ? ' · 在线' : ' · 离线'));
      option.value = d.device_id;
      option.disabled = !d.online;
      return option;
    }));
    peer.hidden = !remotes.length;
    peer.onchange = fill_targets;
    fill_targets();
    const point = ({device_id, agent_id, card_revision}) => ({device_id, agent_id, card_revision});
    save.onclick = () => submit(editor, 'pair', {source: point(source), targets: [...selected_cards].map(point)});
    show(editor);
  }

  function stale(box) {
    alert(box, errors.stale_card);
    if (box === editor) {
      directory = '';
      save.disabled = true;
    } else by_id('device_policy_save').disabled = true;
  }

  async function submit(box, action, data) {
    if (saving || (box === login ? login.hidden : !box.open)) return;
    const id = generation;
    saving = box.inert = true;
    serial++;
    notice.textContent = '';
    alert(box);
    try {
      const result = await api('device_' + action, data);
      if (id !== generation) return;
      const revoking = action === 'unpair' && result.error === 'offline';
      if (result.error && !revoking && !['logged_out_locally', 'logout_pending'].includes(result.error)) {
        if (result.error === 'stale_card' && (box === editor || box === policy)) return stale(box);
        return alert(box, errors[result.error] || '操作未完成，请刷新并核对当前状态。');
      }
      if (box !== login && box !== inbox) box.close();
      if (action === 'decide') finish_pending(data.decision_id, data.allow ? '已同意本次工作' : '已拒绝本次工作');
      if (account.open) account.close();
      if (action === 'pair') notice.textContent = '已提交所选配对。';
      if (action === 'unpair') notice.textContent = '本机已断开此连接。';
    } catch (error) {
      if (id === generation) alert(box, errors[error.message] || '操作结果未知，请核对最新状态。');
    } finally {
      // 保持按钮锁定，直到工作台读回最新决定和名片版本。
      try {
        if (id === generation) await update(id, true);
      } finally {
        saving = box.inert = false;
      }
    }
  }

  function warn_on_remove(key) {
    // 解除监控按本机会话清理所有站点的绑定，当前登录的名片和配对无法反映完整范围。
    const supported = rows.some(row => row.key === key && ['codex', 'dsh'].includes(row.runtime));
    for (const warning of document.querySelectorAll('.device_warning')) {
      warning.hidden = !supported;
      warning.textContent = '若此会话有跨电脑配对或工作权限，将在所有 Center 站点和账号下撤销。' +
        '两端 LA 将清除相关连接的转发记录。离线端上线后同步，已开始的操作可能继续。';
    }
  }

  function clear_view() {
    for (const dialog of [editor, policy, account, confirm, inbox]) dialog.close();
    password.value = selected = shown = notice.textContent = '';
    login.hidden = by_id('device_dashboard').hidden = true;
    by_id('device_connections').replaceChildren();
    alert(login);
  }

  async function update(id, after_submit = false) {
    // 同一视图的慢读取不叠加，切换视图或提交后的刷新可以取代旧读取。
    if (id !== generation || (!after_submit && (saving || reading === id))) return;
    reading = id;
    const request = ++serial;
    let next;
    try {
      next = await api('device_state');
      if (!next.connection) throw new Error(next.error);
    } catch (error) {
      if (id !== generation || request !== serial) return;
      state = null;
      clear_view();
      by_id('device_count').textContent = '';
      access.hidden = true;
      draw_pending();
      if (active) notice.textContent = errors[error.message] || '暂时无法读取跨电脑配对，请检查本机服务。';
      return;
    } finally {
      if (request === serial) reading = undefined;
    }
    if (id !== generation || request !== serial) return;
    const c = next.connection, previous = state?.connection;
    if (!previous || c.device_id !== previous.device_id || c.user_id !== previous.user_id || c.url !== previous.url) {
      clear_view();
    }
    state = next;
    by_id('device_count').textContent = state.pairs.length || '';
    access.hidden = !recipient(current);
    if (policy.open && recipient(editing.key)?.card_revision !== editing.card_revision) stale(policy);
    if (editor.open && directory !== directory_version()) stale(editor);
    draw_pending();
    if (!active) return;
    login.hidden = !!local_id();
    by_id('device_dashboard').hidden = !local_id();
    if (!local_id()) {
      if (c.error && !login.querySelector('[role=alert]').textContent) alert(login, errors[c.error] || '请重新登录。');
      return;
    }
    const events = state.messages.filter(item => item.pair_id === selected).map(item => [item.seq, item.state]);
    const version = JSON.stringify([c, state.devices, state.cards, state.pairs, events]);
    if (shown === version) return;
    shown = version;
    draw_account();
    draw_connections();
  }

  function leave() {
    access.hidden = true;
    if (!active) return;
    active = false;
    serial++;
    entry.setAttribute('aria-pressed', 'false');
    heading.hidden = view.hidden = true;
    heading.replaceChildren();
    clear_view();
  }

  entry.onclick = () => {
    if (busy || saving) return;
    if (narrow.matches) sidebar(false);
    select('');
    active = true;
    entry.setAttribute('aria-pressed', 'true');
    by_id('empty').hidden = true;
    heading.hidden = view.hidden = false;
    heading.replaceChildren(icon('link'), element('h1', '跨电脑配对'));
    refresh();
  };
  for (const item of document.querySelectorAll('[data-dismiss]')) item.onclick = () => item.closest('dialog').close();
  login.onsubmit = event => {
    event.preventDefault();
    const data = {url: by_id('device_url').value.trim(), username: by_id('device_user').value.trim(),
      password: password.value, device_name: by_id('device_name').value.trim()};
    password.value = '';
    submit(login, 'login', data);
  };
  by_id('device_manage').onclick = () => account.showModal();
  by_id('device_logout').onclick = () => confirm_change('退出登录', device_name(local_id()),
    '停止本机跨电脑协作，未完成的授权失效。保留现有配对与会话工作权限。', 'logout', {});
  by_id('device_new').onclick = choose;
  access.onclick = () => edit_policy(current);
  function clear_pending() {
    if (inbox.open) return;
    approvals.clear();
    by_id('device_requests').replaceChildren();
  }
  pending.onclick = () => {
    // 快速重开时，上次关闭事件可能还未派发。
    clear_pending();
    if (!waiting().length) return draw_pending();
    show(inbox);
    draw_pending();
  };
  inbox.onclose = clear_pending;
  return {get active() { return active; }, update, leave, warn_on_remove};
}
