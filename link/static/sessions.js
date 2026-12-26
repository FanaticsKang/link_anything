'use strict';

const runtimes = { claude: 'Claude Code', codex: 'Codex CLI', dsh: 'dsh' };
const roles = { private: '私有', probing: '等待原会话确认', serving: '共享答疑中', retiring: '正在撤回' };
const stages = { sending: '发送中', queued: '排队中', delivered: '已送达', processing: '处理中',
  answered: '已回答', failed: '失败', rejected: '已拒绝' };
let project_id = sessionStorage.getItem('link_project');
let current = sessionStorage.getItem('link_focus');
let tabs = (sessionStorage.getItem('link_tabs') || '').split(',').filter(Boolean);
let items = [];
let last_snapshot = '';
let read_id = 0;
let notice_id = 0;
let opening = false;
const launches = new Map();
let submit_dialog;

function icon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const node = document.createElementNS(ns, 'svg');
  const use = document.createElementNS(ns, 'use');
  use.setAttribute('href', '#i-' + name);
  node.append(use);
  return node;
}

function toast(text) {
  clearTimeout(notice_id);
  $('toast').hidden = false;
  setText($('toast'), text);
  notice_id = setTimeout(() => { $('toast').hidden = true; }, 4200);
}

async function run_action(action) {
  try { await action(); } catch (error) { toast(error.message); }
}

function button(label, action, css = '', symbol = '') {
  const node = el('button', css);
  node.type = 'button';
  if (symbol) node.append(icon(symbol));
  if (label) node.append(el('span', '', label));
  node.onclick = () => run_action(action);
  return node;
}

function modal(title, confirm_text, action) {
  $('dialog').querySelector('h2').textContent = title;
  $('fields').replaceChildren();
  $('problem').textContent = '';
  $('apply').textContent = confirm_text;
  submit_dialog = action;
  if (!$('dialog').open) $('dialog').showModal();
}

function explain(text) {
  $('fields').append(el('p', '', text));
}

function field(title, value = '', placeholder = '', type = 'text', options = null) {
  const label = el('label', '', title);
  const control = el(options ? 'select' : type === 'textarea' ? 'textarea' : 'input');
  if (options) {
    for (const [key, text] of options) control.append(new Option(text, key));
  } else if (type !== 'textarea') {
    control.type = type;
  }
  control.placeholder = placeholder;
  control.value = value;
  label.append(control);
  $('fields').append(label);
  return control;
}

function active_project() {
  return state.cli_projects.find(p => p.project_id === project_id);
}

function focus_item(id, pid = project_id) {
  current = id;
  project_id = pid;
  sessionStorage.setItem('link_project', pid || '');
  sessionStorage.setItem('link_focus', id || '');
  if (current && !tabs.includes(id)) tabs.push(id);
  paint();
}

function add_project(next) {
  modal('添加本机项目', '添加项目', async () => {
    const project = await api('project/add', { root: path.value.trim() });
    await refresh();
    focus_item(null, project.project_id);
    $('dialog').close();
    if (next) await next();
  });
  explain('工作台将从这个目录启动 CLI。项目文件和终端输出留在这台电脑上。');
  const path = field('项目根目录', '', '例如 D:\\repos\\projection');
  const browse = button('浏览文件夹', async () => {
    browse.disabled = true;
    setText($('problem'), '');
    try {
      const result = await api('project/pick', { root: path.value.trim() });
      if (result.root && path.isConnected && $('dialog').open) path.value = result.root;
    } catch (error) {
      if (path.isConnected && $('dialog').open) setText($('problem'), error.message);
    } finally {
      browse.disabled = false;
      if (path.isConnected && $('dialog').open) path.focus();
    }
  }, '', 'folder');
  browse.id = 'browse-project-folder';
  const label = path.parentElement;
  const row = el('div', 'folder-field');
  label.before(row);
  row.append(label, browse);
  path.required = true;
  path.focus();
}

function register_terminal(data, chat) {
  // 丢弃启动或交接前发出的旧快照。打开响应已包含终端信息，无须再等一轮刷新。
  read_id++;
  last_snapshot = '';
  if (!state.terminals.some(t=>t.terminal_id===data.terminal_id)) state.terminals.push(data);
  input_queues.set(data.terminal_id,new_queue(data,chat));
}

// 先创建本页的会话。进程就绪时只替换原标签，不抢走用户后来选中的会话。
async function begin_launch(params, independent, retry) {
  if (opening) return toast('正在启动会话');
  const {runtime,project_id:pid} = params;
  const id = retry?.id || crypto.randomUUID();
  const item = {id, runtime, independent, project_id:pid, starting:true, label:runtimes[runtime] + ' · 启动中',
    selection:params.choice, chat:retry?.chat || {draft:'',history:[],raw:false}};
  opening = true;
  launches.set(id,item);
  focus_item(id,pid);
  try {
    const data = independent ? await launch_native(params,item.chat) :
      await api('terminal/open', { ...params, client_id, cols: 100, rows: 30 });
    const actual = data.chat_id || data.terminal_id;
    launches.delete(id);
    if (independent) {
      remember_native(data);
      native_drafts.set(actual,item.chat);
    } else {
      register_terminal(data,item.chat);
    }
    item.chat.connecting = true;
    // 已有写权限只表示 PTY 管道可写。原生 CLI 加载、授权和输入提示可能还要几秒。
    item.chat.startup = !independent && !!state.catalog;
    tabs = [...new Set(tabs.map(tab=>tab===id ? actual : tab))];
    if (current!==id) return paint();
    const picker = active_screen?.picker;
    focus_item(actual,pid);
    if (independent && active_screen?.id===actual) apply_native(active_screen,data);
    if (picker && active_screen?.id===actual) toggle_picker(picker);
  } catch (error) {
    if (!launches.has(id)) throw error;
    item.label = runtimes[runtime] + ' · 启动失败';
    item.error = error.message;
    item.retry = ()=>begin_launch(params,independent,item);
    if (item.chat.outbox?.length) {
      const queue = active_screen?.id===id ? active_screen.queue : {chat:item.chat};
      retire_chat(queue,item);
      if (active_screen?.id===id) show_attachments(active_screen);
    }
    paint();
    toast(error.message);
  } finally {
    opening = false;
  }
}

async function open_terminal(action, params) {
  if (action==='open') return begin_launch(params,false);
  if (opening) return;
  opening = true;
  try {
    const item = await api('terminal/' + action, { ...params, client_id, cols: 100, rows: 30 });
    await refresh();
    focus_item(item.terminal_id, item.project_id);
  } finally { opening = false; }
}

function launch(runtime) {
  if (!active_project()) return add_project(() => launch(runtime));
  return open_terminal('open', { project_id, runtime });
}

function provider_label(choice, runtime) {
  if (!choice) return 'CLI 默认';
  if (choice.id === 'default' && runtime === 'codex' && choice.provider) return '默认 · ' + choice.provider;
  return choice.label;
}

async function switch_provider(item, action, request_id, choice) {
  const queue = input_queues.get(item.id);
  if (action === 'switch') await queue.writes;
  if (queue !== active_screen?.queue || queue.process_generation !== item.generation) {
    throw new Error('终端状态已更新，请重新选择');
  }
  if (action === 'switch') {
    if (!active_screen.writable) throw new Error('当前页面没有输入权');
    if (terminal_menu(chat_lines(active_screen))) throw new Error('请先到终端完成授权或选择');
    freeze_screen(queue);
  }
  await terminal_request(queue, 'switch', { action, request_id, choice, seq: queue.seq, confirmed: true });
  if (action === 'switch') $('dialog').close();
  await refresh();
}

async function provider_menu(runtime, item, requested) {
  if (!active_project()) return add_project(() => provider_menu(runtime));
  const pid = project_id, focus = current;
  const params = item ? { terminal_id: item.id, client_id } : { runtime };
  const { choices, reason, hint } = await api('terminal/providers', params);
  if (pid !== project_id || focus !== current || $('dialog').open) return;
  if (reason || !choices.length) return toast(reason || '没有可用的供应商');
  const selected = item?.selection;
  if (selected && !choices.some(c => c.id === selected.id && c.stamp === selected.stamp)) {
    return toast('原供应商配置已变更，请先恢复原配置');
  }
  const request_id = crypto.randomUUID();
  let model;
  function get_choice() {
    const { id, stamp } = choices.find(c => c.id === provider.value);
    return { id, stamp, model: model.value.trim() };
  }
  function unchanged(choice) {
    return selected && choice.id === selected.id && choice.stamp === selected.stamp && choice.model === selected.model;
  }
  modal(runtimes[runtime] + ' · ' + (item ? '切换供应商' : '新建会话'), item ? '切换' : '启动', async () => {
    const choice = get_choice();
    if (unchanged(choice)) return $('dialog').close();
    if (item && !agree.checked) {
      update_confirmation();
      throw new Error('请确认终端状态后再切换');
    }
    if (item) return switch_provider(item, 'switch', request_id, choice);
    $('dialog').close();
    return begin_launch({project_id:pid,runtime,choice},independent.checked);
  });
  if (item) explain('当前使用 ' + [provider_label(selected, runtime), selected?.model].filter(Boolean).join(' · '));
  if (hint) explain(hint);
  const provider = field('供应商', selected?.id || choices[0].id, '', '',
    choices.map(c => [c.id, provider_label(c, runtime)]));
  provider.id = 'provider-choice';
  if (item && runtime === 'codex') {
    for (const option of provider.options) option.disabled = option.value !== selected?.id;
  }
  const slot = el('div');
  $('fields').append(slot);
  const confirmation = el('div', 'provider-confirm');
  const agree = el('input');
  const independent = el('input');
  if (!item) {
    independent.type = 'checkbox';
    const label = el('label','check');
    label.append(independent,'使用独立对话模式');
    $('fields').append(label);
  }
  function update_confirmation() {
    confirmation.hidden = unchanged(get_choice());
    agree.checked = false;
    agree.required = !confirmation.hidden;
    setText($('apply'), confirmation.hidden ? '完成' : '切换');
  }
  provider.onchange = () => {
    const target = choices.find(c => c.id === provider.value);
    const value = target.id === selected?.id ? requested || selected.model : target.model;
    const options = target.models.length ? target.models.map(id => [id, id]) : null;
    if (options && value && !target.models.includes(value)) options.unshift([value, value]);
    model = field('模型', value, '填写模型 ID', 'text', options);
    model.id = 'provider-model';
    slot.replaceChildren(model.parentElement);
    slot.hidden = target.id === 'default' && runtime !== 'codex' && !options;
    model.required = target.id !== 'default' || !!target.model;
    if (!model.required) model.placeholder = '留空使用 CLI 默认模型';
    if (item) {
      model.oninput = update_confirmation;
      update_confirmation();
    }
  };
  if (item) {
    const note = (runtime === 'dsh' ? '在原进程中切换。' : '将重启此终端并恢复原会话。') +
      '后续请求和相关对话上下文将发往所选供应商。';
    const label = el('label', 'check');
    agree.type = 'checkbox';
    label.append(agree, '已完成终端授权和选择，原生输入框已清空' + (runtime === 'dsh' ? '' : '，本轮已结束'));
    confirmation.append(el('p', '', note), label);
    $('fields').append(confirmation);
  }
  provider.onchange();
  provider.focus();
}

function provider_tools(tools, item, busy) {
  if (!item.switching && !item.exited) {
    const title = [provider_label(item.selection, item.runtime), item.selection?.model,
      !item.verified && item.selection ? '待确认' : ''].filter(Boolean).join(' · ');
    const menu = button('供应商 · ' + title, () => provider_menu(item.runtime, item), 'provider-menu');
    menu.id = 'session-provider';
    menu.disabled = busy || item.read_only;
    menu.title = menu.disabled ? '共享期间不可切换供应商' : title;
    tools.append(menu);
  }
  if (item.switch_state === 'waiting') {
    tools.append(button('取消等待', () => switch_provider(item, 'cancel', item.request_id)));
  }
  if (item.switch_state === 'recovery_failed') {
    tools.append(button('重试恢复原会话', () => switch_provider(item, 'retry', crypto.randomUUID()), 'accent'),
      button('移除终端', () => end_session({ ...item, exited: true }), 'danger'));
  }
}

function restart_terminal(item, resume_id = '') {
  return open_terminal('restart', { terminal_id: item.terminal_id, resume_id });
}

async function resume_terminal(item) {
  if (item.can_resume) return restart_terminal(item);
  const displayed_id = item.runtime === 'dsh' ? displayed_dsh_resume_id(item.terminal_id) : '';
  if (displayed_id) return restart_terminal(item, displayed_id);
  modal('恢复原会话', '恢复会话', async () => {
    await restart_terminal(item, session_id.value.trim());
    $('dialog').close();
  });
  explain('请填入 CLI 退出提示中提供的原会话编号。');
  const session_id = field('原会话 UUID', '', '粘贴会话编号');
  session_id.required = true;
  session_id.focus();
}

async function join_instructions(item) {
  const res = await api('session/join-ticket', item);
  modal('在原会话中接入', '复制接入说明', async () => {
    await navigator.clipboard.writeText(res.prompt);
    $('dialog').close();
    toast('已复制，请粘贴到指定会话的对话输入框');
  });
  explain('请在 5 分钟内将下方内容粘贴到所选 CLI 的对话框一次，允许它在项目根目录执行接入。无需重启。');
  const prompt = field(runtimes[item.runtime] + ' · 仅限本机使用', res.prompt, '', 'textarea');
  prompt.readOnly = true;
  prompt.select();
}

function attach() {
  if (!active_project()) return add_project(attach);
  modal('接入已有会话', '恢复会话', async () => {
    const target = { runtime: runtime.value, project_id: project.value };
    if (session_id.disabled) return join_instructions(target);
    await open_terminal('resume', { ...target, resume_id: session_id.value.trim() });
    $('dialog').close();
  });
  const modes = el('div', 'attach-modes');
  modes.setAttribute('role', 'group');
  modes.setAttribute('aria-label', '接入方式');
  const resume = button('按 UUID 恢复', () => select_mode(false));
  const live = button('接入运行中的原窗口', () => select_mode(true));
  live.id = 'attach-live';
  modes.append(resume, live);
  $('fields').append(modes);
  const project = field('选择原会话所在项目', project_id, '', '', state.cli_projects.map(p => [p.project_id, p.root]));
  const runtime = field('选择 CLI', 'claude', '', '', Object.entries(runtimes));
  const session_id = field('原会话 UUID', '', '粘贴原会话 UUID');
  session_id.required = true;
  const note = el('p');
  $('fields').append(note);
  function select_mode(running) {
    resume.setAttribute('aria-pressed', String(!running));
    live.setAttribute('aria-pressed', String(running));
    session_id.parentElement.hidden = session_id.disabled = running;
    setText($('problem'), '');
    setText($('apply'), running ? '生成接入说明' : '恢复会话');
    setText(note, running ? '将接入说明粘贴到原窗口一次。原会话继续运行，终端操作保留在原窗口。' :
      '适用于已退出的会话。在工作台中继续本机保存的对话。需要与其他 Agent 通信时，再点“接入 Link”。');
    if (!running) session_id.focus();
  }
  select_mode(false);
}

function configure() {
  modal('连接内网 Center', '保存连接', async () => {
    await api('relay/config', { url: address.value.trim(), token: key.value.trim() });
    $('dialog').close();
    await refresh();
  });
  const address = field('服务器地址', state.relay.url || '', 'https://center.example.internal');
  const key = field('个人凭据', '', '由内网管理员分配', 'password');
  explain('本机 Agent 之间无需 Center。更换连接会撤销已有跨人授权。');
  if (state.relay.error) explain(state.relay.error);
  if (state.relay.url) $('fields').append(button('断开并清除凭据', async () => {
    await api('relay/config', { url: '', token: '' });
    $('dialog').close();
    await refresh();
  }, 'danger'));
}

function share(agent) {
  const split = text => [...new Set(text.split(/[\s,，]+/).filter(Boolean))];
  modal('共享为答疑 Agent', '锁定并验证收件', async () => {
    freeze_screen();
    await api('session/publish', { agent_id: agent.agent_id, name: name.value.trim(),
      capabilities: split(caps.value), users: split(users.value), description: desc.value.trim() });
    $('dialog').close();
    await refresh();
  });
  const name = field('名称', agent.name);
  const caps = field('能力标识', agent.capabilities.join(', '), '例如 extrinsics, camera_model');
  const desc = field('能力说明', agent.description, '适用车型、版本、坐标约定等');
  const users = field('授权用户 ID · 留空仅限本机', agent.users.join(', '), '多个用户用逗号分隔');
  name.required = caps.required = true;
  explain('共享期间只接受 Agent 咨询。请先结束主人任务，并确认原会话只含可向这些人披露的信息。不同咨询会共用这段上下文。');
  if (!agent.terminal_id) explain('外部窗口仍由原终端控制，Link 无法拦截键盘，请勿继续输入任务。');
  const label = el('label', 'check');
  const agree = el('input');
  agree.type = 'checkbox';
  agree.required = true;
  label.append(agree, '已检查会话内容与工具权限，允许此范围内的答疑');
  $('fields').append(label);
}

async function manage(action, agent) {
  await api('session/' + action, { agent_id: agent.agent_id });
  await refresh();
}

function close_tab(id) {
  if (launches.get(id)?.error) launches.delete(id);
  tabs = tabs.filter(tab => tab !== id);
  if (current !== id) return paint();
  const next = items.find(item => item.id === tabs.at(-1));
  focus_item(next?.id || null, next?.project_id);
}

function end_session(item) {
  const external = !item.terminal_id;
  const action = external ? '解除绑定' : item.exited ? '移除终端' : '结束进程';
  modal(action, action, async () => {
    if (external) await manage('leave', item.agent);
    else await api('terminal/close', { terminal_id: item.terminal_id, generation: item.generation });
    $('dialog').close();
    close_tab(item.id);
    await refresh();
  });
  explain(external ? '原终端和对话会继续保留。' : item.exited ? '将移除此终端标签和屏幕记录。' :
    '进程将终止，尚未完成的任务也会中断。只想隐藏时，请关闭标签。');
}

function paint_tree() {
  const tree = $('projects');
  tree.replaceChildren();
  if (!state.cli_projects.length) {
    tree.append(button('添加第一个项目', () => add_project(), 'add-first', 'plus'));
    return;
  }
  for (const project of state.cli_projects) {
    const pid = project.project_id;
    const root = button(project.name, () => focus_item(null, pid), 'root' + (pid === project_id ? ' active' : ''), 'folder');
    root.title = project.root;
    if (!project.available) root.append(el('small', 'warn', '失效'));
    tree.append(root);
    const group = items.filter(item => item.project_id === pid);
    for (const item of group) {
      const btn = button(item.label, () => focus_item(item.id, pid), 'leaf ' + item.runtime +
        (item.id === current ? ' selected' : ''), item.runtime);
      btn.title = item.label + (item.pid ? ' · PID ' + item.pid : ' · 外部');
      if (!item.terminal_id && !item.chat_id && !item.starting) btn.append(icon('external'));
      if (item.chat_id || item.starting) btn.title = item.label;
      const status = item.exited ? 'dead' : item.agent?.role || 'private';
      btn.append(el('i', 'dot ' + status));
      tree.append(btn);
    }
  }
}

function paint_tabs() {
  const bar = $('tabs');
  bar.replaceChildren();
  for (const id of tabs) {
    const item = items.find(entry => entry.id === id);
    if (!item) continue;
    const tab = el('div', 'tab ' + item.runtime + (id === current ? ' selected' : ''));
    tab.append(button(item.label, () => focus_item(id, item.project_id), '', item.runtime));
    const close = button('', () => close_tab(id), 'close', 'close');
    close.title = '关闭标签，保留会话';
    close.setAttribute('aria-label', close.title);
    tab.append(close);
    bar.append(tab);
  }
  const plus = button(tabs.length ? '' : '新建会话', () => focus_item(null), 'new', 'plus');
  plus.title = '新建会话';
  plus.setAttribute('aria-label', plus.title);
  bar.append(plus);
  bar.querySelector('.selected')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}

function paint_start() {
  const project = active_project();
  $('title').textContent = project ? project.name : '打开一个项目';
  $('subtitle').textContent = project ? project.root : '选择本机项目，与 Agent 对话，随时切换到原终端。';
  $('pick').hidden = !!project;
  $('runtime-label').textContent = !project ? '选择 Agent 并添加项目' :
    project.available ? '选择 Agent 开始对话' : '项目目录已失效，请检查原路径';
  $('runtimes').replaceChildren();
  for (const [id, title] of Object.entries(runtimes)) {
    const group = el('div', 'runtime-row');
    const btn = button(title, () => launch(id), 'runtime ' + id, id);
    btn.append(icon('arrow'));
    const menu = button('供应商', () => provider_menu(id), 'provider-menu');
    menu.dataset.provider = id;
    menu.title = '为新的 ' + title + ' 会话选择供应商';
    menu.setAttribute('aria-label', menu.title);
    btn.disabled = menu.disabled = !!project && !project.available;
    btn.dataset.runtime = id;
    const independent = button('独立对话', () => open_independent(id),'native-launch');
    independent.dataset.independent = id;
    independent.title = '使用本机结构化对话接口，切到原生终端需要重新恢复会话';
    independent.disabled = btn.disabled;
    group.append(btn, independent, menu);
    $('runtimes').append(group);
  }
}

function paint_session(item) {
  if (item.starting) {
    if (active_screen?.launch !== item) {
      close_screen();
      $('screen').hidden = $('outside').hidden = true;
      active_screen = {id:item.id, runtime:item.runtime, independent:true, launch:item,
        queue:{id:item.id,chat:item.chat},writable:false};
      init_chat(active_screen);
    }
    const note = item.error || '正在启动 ' + runtimes[item.runtime] + '，可以先输入消息';
    $('tools').replaceChildren(el('span','badge',item.error ? '启动失败' : '正在启动'),el('span','path',active_project()?.name));
    if (item.retry) $('tools').append(button('重试',item.retry,'accent'));
    setText($('foot'),note);
    update_composer(active_screen);
    return;
  }
  if (item.chat_id) return paint_independent(item);
  const agent = item.agent;
  const busy = !!agent && agent.role !== 'private';
  const tools = $('tools');
  tools.replaceChildren(el('span', 'badge ' + (agent?.role || ''), item.exited ? '已退出' : agent ? roles[agent.role] : '未接入'),
    el('span', 'path', active_project()?.name || ''), el('span', 'spacer'));
  if (item.terminal_id) provider_tools(tools, item, busy);
  if (item.exited && item.terminal_id) {
    tools.append(button('重启并恢复会话', () => resume_terminal(item), 'accent'));
  } else if (!item.switching) {
    if (!agent) {
      tools.append(button('接入 Link', () => join_instructions({ project_id, terminal_id: item.terminal_id,
        runtime: item.runtime }), 'accent'));
    } else if (busy) {
      tools.append(button('撤销共享', () => manage('unpublish', agent), 'accent'));
    } else {
      const publish = button('共享答疑', () => share(agent), 'accent');
      publish.disabled = !agent.listener.available || !state.router_online;
      publish.title = !state.router_online ? '请先启动本机路由' : agent.listener.reason;
      tools.append(publish);
      if (item.terminal_id) tools.append(button('解除绑定', () => manage('leave', agent)));
    }
  }
  if (!busy && !item.switching) tools.append(button(item.exited ? '移除终端' : item.terminal_id ? '结束进程' : '解除绑定',
    () => end_session(item), 'danger'));
  if (item.switch_message) {
    const note = el('div', 'provider-note', item.switch_message);
    note.setAttribute('role', 'status');
    note.classList.toggle('warn', ['failed', 'restored', 'recovery_failed'].includes(item.switch_state));
    tools.append(note);
  }
  const reason = agent?.listener?.reason;
  if (reason || busy) {
    const count = state.consultations.filter(q => q.agent_id === agent.agent_id && q.status === 'queued').length;
    tools.append(el('div', 'reason', [reason, busy ? '排队 ' + count : ''].filter(Boolean).join('  ·  ')));
  }
  $('screen').hidden = !item.terminal_id;
  $('views').hidden = !item.terminal_id;
  $('outside').hidden = !!item.terminal_id;
  if (item.terminal_id) return show_terminal(item, busy || item.read_only || item.switching);
  close_screen();
  $('outside').replaceChildren(icon('external'), el('h2', '', item.label),
    el('p', '', '在原终端操作'), el('p', '', active_project()?.root || ''));
  setText($('foot'), '外部会话 · ' + runtimes[item.runtime]);
}

function paint_directory() {
  const directory = $('directory');
  const search = $('search').value.trim().toLowerCase();
  const cards = state.sessions.filter(agent => agent.role === 'serving').concat(state.shared_agents);
  const visible = cards.filter(a => [a.name, a.owner_id, a.description, ...a.capabilities].join(' ').toLowerCase().includes(search));
  directory.replaceChildren();
  setText($('agent-count'), String(cards.length));
  for (const agent of visible) {
    const card = el('article');
    const title = el('b', '', agent.name);
    title.prepend(el('i', 'dot ' + (agent.availability === 'busy' ? 'probing' : 'serving')));
    card.append(title, el('small', '', (agent.owner_id || '本机') + (agent.availability === 'busy' ? ' · 忙碌' : '')));
    if (agent.description) card.append(el('p', '', agent.description));
    for (const cap of agent.capabilities) card.append(el('code', '', cap));
    directory.append(card);
  }
  if (!visible.length) directory.append(el('p', 'empty', search ? '没有匹配项' :
    '共享一个本机会话，或连接 Center 查看同事授权的 Agent。'));
}

function paint_history() {
  const container = $('questions');
  const opened = new Set(Array.from(container.querySelectorAll('[open]'), detail => detail.dataset.id));
  container.replaceChildren();
  const groups = new Map();
  for (const q of [...state.consultations].reverse()) {
    const key = JSON.stringify([q.conversation_id, q.caller, q.agent_id, q.remote_user]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).unshift(q);
  }
  for (const [key, turns] of groups) {
    const q = turns.at(-1);
    const detail = el('details');
    detail.dataset.id = key;
    detail.open = opened.has(key);
    const label = el('summary', '', q.cap + (turns.length > 1 ? ' · ' + turns.length + ' 轮' : ''));
    const stage = q.direction === 'outgoing' && q.status === 'queued' ? '已送达' : stages[q.status] || q.status;
    label.append(el('small', '', stage));
    const caller = state.sessions.find(a => a.agent_id === q.caller);
    const provider = [...state.sessions, ...state.shared_agents].find(a => a.agent_id === q.agent_id);
    const from = q.direction === 'incoming' ? q.remote_user : caller?.name || q.caller.slice(0, 8);
    const to = (q.direction === 'outgoing' ? q.remote_user + ' / ' : '') + (provider?.name || q.agent_id.slice(0, 8));
    detail.append(label, el('small', '', from + ' → ' + to + ' · ' + q.conversation_id.slice(0, 8)));
    for (const turn of turns) {
      detail.append(el('p', '', turn.body));
      if (turn.answer || turn.reason) detail.append(el('p', 'answer', turn.answer || turn.reason));
    }
    container.append(detail);
  }
  if (!container.childElementCount) container.append(el('p', 'empty', 'Agent 发起咨询后，问题、进度和回答会显示在这里。'));
}

function paint() {
  if (!state) return;
  sync_queues(state.terminals);
  items = state.terminals.map(t => ({ ...t, id: t.terminal_id, agent: state.sessions.find(a => a.terminal_id === t.terminal_id) }));
  for (const agent of state.sessions.filter(s => !s.terminal_id)) items.push({ ...agent, id: agent.agent_id, agent });
  for (const item of items) item.label = item.agent?.name || runtimes[item.runtime] + ' · ' + item.pid;
  for (const data of native_chats.values()) items.push({...data, id:data.chat_id,
    label:runtimes[data.runtime] + ' · 独立 ' + data.chat_id.slice(0,5)});
  items.push(...launches.values());
  tabs = tabs.filter(id => items.some(item => item.id === id));
  const item = items.find(entry => entry.id === current);
  if (!active_project()) project_id = state.cli_projects[0]?.project_id;
  if (item) {
    project_id = item.project_id;
    if (!tabs.includes(current)) tabs.push(current);
  }
  const relay = state.relay;
  $('center').classList.toggle('online', relay.connected);
  setText($('center').querySelector('span'), relay.connected ? relay.user_id : relay.url ? 'Center 离线' : '连接 Center');
  $('center').title = relay.error || '配置内网 Center';
  $('router-switch').classList.toggle('online', state.router_online);
  setText($('router-switch').querySelector('span'), state.router_online ? '路由在线' : '启动路由');
  paint_tree();
  sessionStorage.setItem('link_tabs', tabs.join(','));
  paint_tabs();
  $('start').hidden = !!item;
  $('session').hidden = !item;
  if (item) paint_session(item);
  else {
    close_screen();
    paint_start();
  }
  paint_directory();
  paint_history();
}

async function refresh() {
  const id = ++read_id;
  const res = await request('/api/workspace').catch(() => null);
  if (!res || res.status === 403) {
    if (id === read_id) {
      $('router-switch').classList.remove('online');
      setText($('router-switch').querySelector('span'), '工作台已断开');
      last_snapshot = '';
    }
    throw new Error(WORKSPACE_CONNECTION_HINT);
  }
  if (!res.ok) throw new Error('读取工作台状态失败');
  const snapshot = await res.text();
  if (id !== read_id || snapshot === last_snapshot) return;
  state = JSON.parse(snapshot);
  paint();
  last_snapshot = snapshot;
}

$('settings').onsubmit = async event => {
  event.preventDefault();
  $('apply').disabled = true;
  try { await submit_dialog(); } catch (error) { setText($('problem'), error.message); }
  finally { $('apply').disabled = false; }
};
$('cancel').onclick = () => $('dialog').close();
$('dialog').onclose = () => {
  if ($('dialog').open) return;
  $('fields').replaceChildren();
  submit_dialog = null;
};
$('search').oninput = () => { if (state) paint_directory(); };
$('pick').onclick = $('add').onclick = () => add_project();
$('external').onclick = $('attach').onclick = () => { if (state) attach(); };
$('center').onclick = () => { if (state) configure(); };
$('router-switch').onclick = () => run_action(async () => {
  if (!state || (state.router_online && !confirm('停止路由会暂停收件和跨人通信，确定停止？'))) return;
  await api('router/' + (state.router_online ? 'stop' : 'start'));
  await refresh();
});
readToken();
run_action(async () => {
  await restore_independent();
  await refresh();
});
setInterval(() => run_action(refresh), 1800);
