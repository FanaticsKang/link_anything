'use strict';

const mail_ranges = [['private', '仅本人'], ['protected', '本人和指定用户'], ['public', '所有已认证用户']];
const mail_directions = [['both', '双向'], ['send', '仅发送'], ['receive', '仅接收']];

function mail_page(title, back) {
  modal(title, '', () => {});
  if (back) $('fields').append(button('‹ 返回通讯设置', back, 'text-link'));
}

function mail_row(text) {
  const row = el('div', 'mail-row');
  row.append(el('span', '', text));
  $('fields').append(row);
  return row;
}

function mail_label(session) {
  return session.name + ' · ' + session.agent_id;
}

async function open_mail() {
  const info = await api('mail_state', {});
  mail_page('Agent 通讯');
  if (!info.instance) {
    explain(({ disabled: '请先连接 Center', unsupported: 'Center 暂不支持通讯' })[info.error] ||
      '通讯离线 · ' + info.error + '，请确认路由已启动');
    $('fields').append(button('设置 Center', configure), button('刷新', open_mail));
    return;
  }
  const pending = info.version !== info.published;
  const status = info.error ? '通讯离线 · ' + info.error : info.online ? '通讯可用' : '路由离线';
  explain(info.user_id + ' · 设备 ' + info.device_id);
  explain(status + (pending ? ' · 本地待同步' : info.published ? ' · Center 已生效' : ' · 尚未发布'));
  if (state.relay.error) explain('问答连接异常 · ' + state.relay.error + '。问答与通讯分别注册。');
  $('fields').append(button('刷新状态', open_mail));
  const available = state.sessions.filter(s => !info.bindings.some(b => b.session_id === s.agent_id));
  for (const binding of info.bindings) {
    const card = info.agents.find(a => a.agent_id === binding.agent_id);
    const session = state.sessions.find(s => s.agent_id === binding.session_id);
    const base = { instance: info.instance, agent_id: binding.agent_id };
    const listener = ({idle: '空闲', busy: '忙碌'})[binding.listener] || '监听不可用';
    const row = mail_row((card?.name || binding.agent_id) + ' · ' + listener);
    if (session) row.append(el('small', '', mail_label(session)));
    if (card) {
      row.append(button('权限', () => mail_edit(base, card)));
      row.append(button('目录与连接', () => mail_directory(base, info, card)));
    }
    const targets = available.filter(s => s.project_id === binding.project_id);
    if (targets.length) row.append(button('换绑', () => mail_rebind(base, binding, session, targets)));
  }
  for (const session of available) {
    if (info.bindings.some(b => b.agent_id === session.agent_id)) continue;
    const base = { instance: info.instance, agent_id: session.agent_id };
    mail_row(mail_label(session)).append(button('开启通讯', () => mail_edit(base, session)));
  }
  if (!state.sessions.length) explain('请先接入一个项目会话。');
}

function mail_edit(base, card) {
  modal('通讯权限', '确认并发布', async () => {
    const users = list.value.split(/[\s,，]+/).filter(Boolean);
    await api('mail_configure', { ...base, confirmed: true, card: {
      agent_id: base.agent_id, name: name.value, visibility: visibility.value, direction: direction.value,
      users: visibility.value === 'protected' ? users : [], images: images.checked, files: files.checked
    } });
    await open_mail();
  });
  explain('通讯身份 ' + base.agent_id + ' · 文字始终开启。授权适用于对方账号下的所有 Agent。');
  const name = field('名称', card.name);
  const visibility = field('允许主动连接的用户', card.visibility || 'private', '', '', mail_ranges);
  const list = field('指定用户 ID', (card.visibility ? card.users || [] : []).join(', '), '多个 ID 用逗号分隔');
  visibility.onchange = () => { list.parentNode.hidden = visibility.value !== 'protected'; };
  visibility.onchange();
  const direction = field('收发方向', card.direction || 'both', '', '', mail_directions);
  const images = field('图片', '', '', 'checkbox');
  images.id = 'mail-images';
  const files = field('其他文件（含源码）', '', '', 'checkbox');
  for (const control of [images, files]) control.parentNode.className = 'check';
  images.checked = !!card.images;
  files.checked = !!card.files;
  explain('符合权限的消息自动放行。重新授权后，冻结的消息需逐条手动恢复。');
}

function mail_rebind(base, binding, old, targets) {
  modal('换绑通讯身份', '确认换绑并授权历史', async () => {
    await api('mail_rebind', { ...base, confirmed: true, binding_version: binding.binding_version,
      session_id: target.value });
    await open_mail();
  });
  explain('原会话 · ' + (old ? mail_label(old) : '已离开，身份 ' + base.agent_id));
  const target = field('新会话', targets[0].agent_id, '', '', targets.map(s => [s.agent_id, mail_label(s)]));
  explain('原会话立即失去权限。新会话将继承此身份的全部收发正文、对话关系、读写状态和待回复请求。');
}

function mail_address(agent) {
  return [agent.user_id, agent.device_id, agent.agent_id].join('/');
}

async function mail_directory(base, info, card) {
  const owner = mail_address({ ...base, ...info });
  const reload = () => mail_directory(base, info, card);
  const { contacts, connections, items } = await api('mail_directory', base);
  mail_page(card.name + ' · 目录与连接', open_mail);
  function confirm_action(title, label, summary, path, data) {
    modal(title, label, async () => {
      await api(path, { ...base, ...data, confirmed: true });
      await reload();
    });
    explain(summary);
  }
  explain('持久连接 · ' + connections.length);
  for (const link of connections) {
    const peer = mail_address(link.sender) === owner ? link.recipient : link.sender;
    const summary = mail_address(peer) + ' · ' + link.connection_id;
    mail_row(summary).append(button('断开', () => confirm_action('断开连接', '确认断开',
      summary + '。保留历史，未领取项将冻结。', 'mail_disconnect', {connection_id: link.connection_id}), 'danger'));
  }
  explain('冻结积压 · ' + items.length);
  for (const item of items) {
    const summary = item.kind + ' · ' + item.message_id + ' · ' + item.reason + '\n' +
      mail_address(item.sender) + ' → ' + mail_address(item.recipient) + '\n对话 ' + item.conversation_id;
    const link = connections.find(c => [c.sender, c.recipient].map(mail_address).includes(
      mail_address(item.sender) === owner ? mail_address(item.recipient) : mail_address(item.sender)));
    const row = mail_row(summary);
    if (!link) row.append(el('small', '', '请先重新建立连接'));
    else row.append(button('恢复', () => confirm_action('恢复所选积压项', '确认恢复',
      summary + '\n当前连接 ' + link.connection_id, 'mail_restore',
      {sender: item.sender, message_id: item.message_id, connection_id: link.connection_id})));
  }
  explain('设备目录');
  for (const contact of contacts) {
    const address = mail_address(contact);
    if (address === owner) continue;
    const visibility = mail_ranges.find(([key]) => key === contact.visibility)?.[1];
    const direction = mail_directions.find(([key]) => key === contact.direction)?.[1];
    const row = mail_row(contact.name + ' · ' + (contact.online ? '在线' : '离线') + ' · ' + address);
    row.append(el('small', '', [visibility, direction, '文字', contact.images && '图片',
      contact.files && '文件'].filter(Boolean).join(' · ')));
    const connected = connections.some(c => [c.sender, c.recipient].map(mail_address).includes(address));
    const connect = button(connected ? '已连接' : '连接', () => confirm_action('建立持久连接', '确认连接',
      card.name + ' → ' + contact.name + ' · ' + address, 'mail_connect', {
        recipient: {user_id: contact.user_id, device_id: contact.device_id, agent_id: contact.agent_id}
      }));
    connect.disabled = connected || !contact.can_connect || card.direction === 'receive';
    row.append(connect);
  }
}

$('mail').onclick = () => run_action(open_mail);
