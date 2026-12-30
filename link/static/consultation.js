'use strict';

// 问答与只读监控分别刷新。连接故障不影响本机消息阅读。
function setup_consultation() {
  const config = by_id('qa_config');
  const binding = by_id('qa_binding');
  const inbox = by_id('qa_inbox');
  const disconnect = by_id('qa_removal');
  const center = by_id('qa_center');
  const pending = by_id('qa_pending');
  const role = by_id('qa_role');
  const secret = by_id('qa_token');
  const errors = {
    unsupported: 'Center 版本过旧，请联系管理员升级后重试。',
    offline: 'Center 离线，请检查网络、地址和凭据。',
    unavailable: '问答暂不可用，请检查 Center 和本机客户端。',
    account_changed: 'Center 账号已变更，请重新核对凭据和会话授权。',
    unsafe_runtime: '未开放答疑。请打开原应用，核对 Codex 版本、管理员的联网搜索策略、钩子和通知设置后重试。',
  };
  let state, target, timer, shown;
  let request = 0, saving = false;

  function notice(text) {
    by_id('qa_message').textContent = text;
    by_id('qa_notice').hidden = !text;
  }

  function message(dialog, text) {
    dialog.querySelector('[role=alert]').textContent = text;
  }

  function show(dialog) {
    notice('');
    message(dialog, '');
    dialog.showModal();
  }

  function bound(key) {
    return state?.bindings.find(item => item.key === key);
  }

  function session(key) {
    return rows.find(item => item.key === key);
  }

  function identify(node, row) {
    node.append(element('strong', row.root), element('small', names[row.runtime] + ' · ' + row.sid, 'sid'));
  }

  function waiting() {
    return (state?.pending || []).filter(item => item.status === 'waiting_confirmation' &&
      item.expires_at * 1000 > Date.now() && bound(item.key)?.role === 'serving' && session(item.key));
  }

  function question(item) {
    const box = element('div', '', 'summary');
    const time = new Date(item.expires_at * 1000).toLocaleTimeString('zh-CN');
    box.append(element('strong', item.from + ' → ' + bound(item.key).name));
    identify(box, session(item.key));
    box.append(element('div', item.body, 'question'), element('small', time + ' 到期'));
    if (!state.connected) {
      box.append(element('p', 'Center 暂时离线，重新连接后可继续处理。', 'warning'));
    } else if (item.reason === 'offline') {
      box.append(element('p', '请先打开原应用，连接恢复后再确认本次答疑。', 'warning'));
    }
    const actions = element('div', '', 'actions');
    for (const [decision, label] of [['reject', '拒绝'], ['later', '稍后处理'], ['resume', '恢复并回答']]) {
      const button = element('button', label, decision === 'resume' ? 'primary' : '');
      button.dataset.decision = decision;
      button.disabled = decision !== 'later' && !state.connected;
      button.onclick = () => {
        if (!box.isConnected || !waiting().some(row => row.id === item.id)) return;
        save(inbox, 'qa_decide', {id: item.id, decision});
      };
      actions.append(button);
    }
    box.append(actions);
    return box;
  }

  function render() {
    const row = session(current);
    const card = bound(current);
    const online = !!state?.connected;
    const status = !state ? (state === null ? '读取失败' : '读取中') :
      online ? '已连接' : state.error ? '连接异常' : state.url ? '连接中' : '未连接';
    center.disabled = !state;
    by_id('qa_status').textContent = status;
    by_id('qa_status').classList.toggle('online', online);
    by_id('qa_account').textContent = online ? '当前账号 · ' + state.user_id :
      errors[state?.error] || (state?.error ? '连接失败，请检查 Center 配置。' : status);
    const reset = !!state?.bindings.length;
    if (by_id('qa_reset').hidden && reset) by_id('qa_ack').checked = false;
    by_id('qa_reset').hidden = !reset;
    by_id('qa_disconnect').hidden = !state?.url;
    role.hidden = !row || !state?.supported.includes(row.runtime) || (!card && row.archived !== false);
    role.textContent = !card ? '问答设置' : card.role === 'serving' ? '已开放答疑' : '仅提问';
    role.classList.toggle('enabled', !!card);
    by_id('remove').textContent = card ? '断开连接' : '解除监控';
    if (card && removal.open) removal.close();
    // 另一窗口已更换授权或移除会话时，不能将当前表单套用到新绑定。
    const switched = !state || target?.connection !== state.connection;
    const stale = switched || !row || current !== target?.key || card?.revision !== target?.revision;
    if ((config.open && switched) || (disconnect.open && stale) || (binding.open && (stale || !online || role.hidden ||
        target.account !== state.user_id || target.url !== state.url))) {
      config.close();
      binding.close();
      disconnect.close();
      notice('会话、连接或授权已变更，请核对后重新操作。');
    }
    const items = waiting();
    pending.hidden = !items.length;
    pending.textContent = '待确认 ' + items.length;
    if (!inbox.open) return;
    if (!items.length) return inbox.close();
    // 内容未变时保留焦点和滚动位置。
    const latest = JSON.stringify([online, items]);
    if (shown === latest) return;
    shown = latest;
    by_id('qa_questions').replaceChildren(...items.map(question));
  }

  async function poll() {
    clearTimeout(timer);
    const id = ++request;
    try {
      const latest = await api('qa_state');
      if (id !== request) return;
      state = latest;
    } catch {
      if (id !== request) return;
      state = null;
    }
    render();
    timer = setTimeout(poll, 1500);
  }

  async function save(dialog, action, data) {
    if (!dialog.open || saving) return;
    saving = true;
    clearTimeout(timer);
    request++;
    message(dialog, action === 'qa_bind' && data.role === 'serving' ? '正在核对原会话和权限…' : '');
    dialog.inert = true;
    try {
      const result = await api(action, data);
      if (result.error) return message(dialog, errors[result.error] || '操作失败，请核对当前配置。');
      dialog.close();
      if (action === 'qa_remove') {
        const summary = result.archived ? '已归档并断开。' : '已断开，未归档。请检查原应用是否在线、会话是否空闲。';
        notice(data.archive ? summary : '已断开连接，原会话保持不变。');
      }
    } catch (error) {
      message(dialog, error.message === '403' ? '请从托盘重新打开工作台。' :
        action === 'qa_configure' ? '无法保存，请核对 HTTPS 地址和凭据。' :
        '未能完成操作，请检查会话、授权和连接状态后重试。');
    } finally {
      await poll();
      dialog.inert = false;
      saving = false;
    }
  }

  by_id('qa_dismiss').onclick = () => notice('');
  for (const button of document.querySelectorAll('[data-close]')) {
    button.onclick = () => button.closest('dialog').close();
  }
  center.onclick = () => {
    target = {connection: state.connection};
    by_id('qa_url').value = state.url;
    secret.value = '';
    by_id('qa_ack').checked = false;
    show(config);
  };
  config.onclose = () => { secret.value = ''; };
  function configure(clear) {
    if (!config.open) return;
    if (!by_id('qa_reset').hidden && !by_id('qa_ack').checked) {
      return message(config, '请先确认清除全部问答授权。');
    }
    const url = clear ? '' : by_id('qa_url').value.trim();
    const token = clear ? '' : secret.value.trim();
    secret.value = '';
    save(config, 'qa_configure', {url, token, connection: target.connection});
  }
  by_id('qa_disconnect').onclick = () => configure(true);
  by_id('qa_settings').onsubmit = event => {
    event.preventDefault();
    configure(false);
  };

  function mode() {
    const serving = by_id('qa_serving').checked;
    by_id('qa_card').hidden = by_id('qa_card').disabled = !serving;
    by_id('qa_asking').hidden = serving;
    by_id('qa_bind').textContent = serving ? '确认开放答疑' : '启用提问';
    message(binding, '');
  }

  function open_target(dialog, node) {
    target = {key: current, revision: bound(current)?.revision, connection: state.connection,
      account: state.user_id, url: state.url};
    node.replaceChildren();
    identify(node, session(current));
    if (target.account) node.append(element('small', '当前账号 · ' + target.account + ' · ' + target.url));
    show(dialog);
  }

  role.onclick = () => {
    if (!state?.connected) return center.click();
    const card = bound(current);
    by_id('qa_serving').checked = card?.role === 'serving';
    by_id('qa_private').checked = !by_id('qa_serving').checked;
    by_id('qa_name').value = card?.name || '';
    by_id('qa_description').value = card?.description || '';
    by_id('qa_users').value = (card?.users || []).join('，');
    by_id('qa_caps').value = (card?.capabilities || []).join('，');
    by_id('qa_replace').hidden = !card;
    mode();
    open_target(binding, by_id('qa_target'));
  };
  by_id('qa_private').onchange = by_id('qa_serving').onchange = mode;

  function entries(id) {
    return [...new Set(by_id(id).value.split(/[,，\s]+/).filter(Boolean))];
  }

  by_id('qa_permissions').onsubmit = event => {
    event.preventDefault();
    if (!binding.open) return;
    // 使用开窗时的连接和授权版本，服务端据此拒绝两次刷新之间已过时的操作。
    const prior = {key: target.key, connection: target.connection, previous_revision: target.revision ?? ''};
    if (by_id('qa_private').checked) return save(binding, 'qa_bind', {...prior, role: 'private'});
    const name = by_id('qa_name').value.trim();
    const description = by_id('qa_description').value.trim();
    const users = entries('qa_users');
    const capabilities = entries('qa_caps');
    if (!name || !description) return message(binding, '请填写展示名和简短说明。');
    if (!users.length || users.some(user => !/^[A-Za-z0-9_-]{1,80}$/.test(user) || user === state.user_id)) {
      return message(binding, '请填写其他账号，只能用英文字母、数字、下划线和连字符，每个账号最多 80 个字符。');
    }
    if (!capabilities.length || capabilities.length > 20 ||
        capabilities.some(cap => !/^(?!-)[\p{L}\p{N}_-]{1,40}$/u.test(cap))) {
      return message(binding, '请填写 1 至 20 个标签，每个最多 40 字。可用文字、数字、下划线和连字符，不能以连字符开头。');
    }
    save(binding, 'qa_bind', {...prior, role: 'serving', name, description, users, capabilities});
  };

  pending.onclick = () => {
    show(inbox);
    render();
  };
  inbox.onclose = () => {
    if (inbox.open) return;
    shown = null;
    by_id('qa_questions').replaceChildren();
  };

  function remove() {
    if (!bound(current)) return false;
    open_target(disconnect, by_id('qa_removal_target'));
    return true;
  }
  function unlink(archive) {
    save(disconnect, 'qa_remove', {key: target.key, revision: target.revision, archive});
  }
  by_id('qa_unlink').onclick = () => unlink(false);
  by_id('qa_archive').onclick = () => unlink(true);
  poll();
  return {render, remove};
}
