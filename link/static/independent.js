'use strict';

// 独立对话只向创建它的页面返回。原终端的 client_id 每次加载仍重新生成。
const native_chats = new Map();
const native_drafts = new Map();
const native_reload = performance.getEntriesByType('navigation')[0]?.type === 'reload';
let native_owner = crypto.randomUUID();
const native_ready = claim_native_owner();

// 复制标签也可能被标为刷新。仅在旧页面已释放所有权时恢复，无法验证时使用新标识。
function hold_native_owner(owner) {
  if (!navigator.locks) return false;
  return new Promise(resolve => {
    navigator.locks.request('link_native_owner:' + owner, {ifAvailable:true}, lock => {
      resolve(!!lock);
      if (lock) return new Promise(release => addEventListener('pagehide', event => {
        if (!event.persisted) release();
      }));
    }).catch(() => resolve(false));
  });
}

async function claim_native_owner() {
  const previous = native_reload && sessionStorage.getItem('link_native_owner');
  if (previous && await hold_native_owner(previous)) {
    native_owner = previous;
    return;
  }
  sessionStorage.removeItem('link_native_owner');
  sessionStorage.removeItem('link_native_open');
  await hold_native_owner(native_owner);
}

function native_request(action, body = {}) {
  return api('terminal/structured',{action,client_id:native_owner,...body});
}

async function restore_independent() {
  await native_ready;
  if (!native_reload || !sessionStorage.getItem('link_native_owner')) return;
  const pending = sessionStorage.getItem('link_native_open');
  try {
    const result = await native_request('list');
    for (const item of result.chats) native_chats.set(item.chat_id,item);
    if (!pending) return;
    const found = await recover_open(pending, 20);
    if (!found) return toast('上次启动未完成，请检查终端');
    remember_native(found);
    focus_item(found.chat_id,found.project_id);
  } catch (error) {
    toast(error.message);
    if (pending) setTimeout(()=>restore_independent(),1800);
  }
}

// 首次请求已在后台创建进程时，刷新或响应丢失只做查询，绝不再次启动。
async function recover_open(id, grace = 3) {
  for (let attempt=0; attempt<120 && sessionStorage.getItem('link_native_open')===id; attempt++) {
    const result = await native_request('list');
    const item = result.chats.find(chat=>chat.open_request===id);
    if (item) {
      const data = await native_request('read',{chat_id:item.chat_id});
      sessionStorage.removeItem('link_native_open');
      return data;
    }
    if (attempt>=grace && !result.opening?.includes(id)) break;
    await new Promise(resolve=>setTimeout(resolve,500));
  }
  if (sessionStorage.getItem('link_native_open')===id) sessionStorage.removeItem('link_native_open');
}

async function start_native(action, body) {
  await native_ready;
  if (sessionStorage.getItem('link_native_open')) throw new Error('正在核对上次启动的会话，请稍候或刷新页面');
  const id = crypto.randomUUID();
  sessionStorage.setItem('link_native_owner',native_owner);
  sessionStorage.setItem('link_native_open',id);
  try {
    const data = await native_request(action,{...body,request_id:id});
    sessionStorage.removeItem('link_native_open');
    return data;
  } catch (error) {
    const found = await recover_open(id,action==='takeover' ? 20 : 3);
    if (!found) throw error;
    return found;
  }
}

function remember_native(data) {
  const {chat_id, project_id,runtime,selection,exited} = data;
  sessionStorage.setItem('link_native_owner',native_owner);
  native_chats.set(chat_id,{chat_id,project_id,runtime,selection,exited});
}

function forget_native(screen) {
  native_chats.delete(screen.id);
  native_drafts.delete(screen.id);
  clear_saved_draft(screen.id);
  if (!native_chats.size && !sessionStorage.getItem('link_native_open')) sessionStorage.removeItem('link_native_owner');
}

async function open_independent(runtime, choice, resume_id) {
  if (!active_project()) return add_project(()=>open_independent(runtime,choice,resume_id));
  if (opening) throw new Error('正在启动会话');
  const original = current, pid = project_id;
  opening = true;
  try {
    toast('正在启动本机独立对话…');
    const data = await start_native('open',{project_id:pid,runtime,choice,resume_id});
    remember_native(data);
    if (original !== current || pid !== project_id) return paint();
    focus_item(data.chat_id,pid);
    if (active_screen?.id === data.chat_id) apply_native(active_screen,data);
  } finally { opening = false; }
}

function close_independent_screen(screen) {
  leave_chat(screen);
  screen.writable = false;
  $('chat').hidden = true;
  $('compose').value = '';
  clearList($('transcript'));
  active_screen = null;
}

function native_identity(screen) {
  return {chat_id:screen.id,sid:screen.native?.sid,generation:screen.native?.generation};
}

function apply_native(screen,data) {
  if (screen !== active_screen || data.chat_id !== screen.id) return;
  const prior = screen.native;
  if (prior && (prior.generation > data.generation ||
    prior.generation === data.generation && data.revision < prior.revision)) return;
  if (prior && prior.generation !== data.generation) {
    retire_chat(screen.queue,data);
    screen.queue.chat.outbox = [];
    $('compose').value = screen.queue.chat.draft;
    render_outbox(screen);
  }
  remember_native(data);
  screen.native = data;
  if (!data.capabilities.efforts?.includes(screen.effort)) screen.effort = '';
  if (!data.capabilities.plan) screen.plan = false;
  screen.interrupted = data.status === 'interrupting';
  screen.exited = data.exited;
  screen.writable = !data.exited;
  screen.busy = data.busy;
  screen.menu = !!data.card;
  const chat = screen.queue.chat;
  chat.records = data.turns || [];
  chat.sid = data.sid;
  chat.model = data.model;
  chat.usage = data.usage;
  setText($('quota'),data.model || '模型待确认');
  $('quota').title = '当前独立会话模型';
  setText($('foot'), data.error || (data.exited ? '独立会话已退出' : '本机独立对话 · ' + (data.sid || '等待原生 ID')));
  native_toolbar(screen);
  render_chat(screen);
}

async function poll_native(screen) {
  if (screen!==active_screen || screen.exited) return;
  try {
    if (screen.controlling || document.hidden) return;
    const result = await native_request('read',{chat_id:screen.id,
      revision:screen.writable ? screen.native?.revision : undefined});
    if (screen!==active_screen || screen.controlling) return;
    if (result.unchanged) return;
    if (screen.native?.revision !== result.revision || screen.native?.status !== result.status ||
        !screen.writable) apply_native(screen,result);
  } catch (e) {
    if (screen !== active_screen) return;
    screen.writable = false;
    setText($('foot'),e.message);
    update_composer(screen);
  } finally {
    if (screen===active_screen && !screen.exited)
      screen.record_timer = setTimeout(()=>poll_native(screen),screen.busy ? 250 : 1200);
  }
}

async function native_action(screen,action,params = {}) {
  if (screen!==active_screen || screen.locked || screen.controlling || !screen.native) throw new Error('当前会话不可操作');
  screen.controlling = true;
  update_composer(screen);
  try {
    const response = await native_request(action,{...native_identity(screen),request_id:crypto.randomUUID(),...params});
    if (screen===active_screen && !response.preview && action!=='close') apply_native(screen,response);
    return response;
  } finally {
    screen.controlling = false;
    if (screen===active_screen) update_composer(screen);
  }
}

function send_independent(screen,text,images,steer) {
  return native_action(screen,steer ? 'steer' : 'send',{text,
    images:images.map(({mime,data})=>({mime,data})),plan:screen.plan || undefined,effort:screen.effort || undefined});
}

function paint_independent(item) {
  if (active_screen?.id===item.id) return;
  close_screen();
  const chat = native_drafts.get(item.id) || {draft:'',history:[],raw:false};
  native_drafts.set(item.id,chat);
  const screen = {independent:true,id:item.id,runtime:item.runtime,project:item.project_id,
    queue:{id:item.id,chat}, writable:false};
  active_screen = screen;
  $('screen').hidden = $('outside').hidden = $('views').hidden = true;
  $('tools').replaceChildren(el('span','badge','独立对话'));
  $('quota').textContent='';
  setText($('foot'),'正在读取独立会话…');
  init_chat(screen);
  poll_native(screen);
}

function native_toolbar(screen) {
  const data = screen.native, caps = data.capabilities;
  const key = JSON.stringify([data.selection,data.model,data.busy,data.exited,caps]);
  if (screen.toolbar_key === key) return;
  screen.toolbar_key = key;
  const provider = button('供应商 · ' + (data.selection?.label || data.provider || '默认'),
    ()=>native_provider(screen),'provider-menu');
  provider.disabled = !caps.switch || screen.busy || data.exited;
  const tools = $('tools');
  tools.replaceChildren(el('span','badge','独立对话'),el('span','spacer'),provider);
  if (caps.resume) {
    const transfer = button('转到终端',()=>handoff_terminal(screen),'accent');
    transfer.disabled = screen.busy || !!data.card;
    tools.append(transfer);
  }
  tools.append(button('结束对话',()=>{
    modal('结束独立对话','结束',async()=>{
      await native_action(screen,'close');
      forget_native(screen);
      $('dialog').close();
      close_tab(screen.id);
    });
    explain('这将关闭当前本地 CLI 进程。原生记录仍由 CLI 保存。');
  },'danger'));
}

async function native_provider(screen) {
  const {choices:catalog,reason} = await api('terminal/providers',{runtime:screen.runtime});
  if (screen!==active_screen) return;
  const selected = screen.native.selection;
  const choices = catalog.filter(c => screen.runtime === 'codex' ? c.id === selected?.id :
    screen.runtime !== 'dsh' || c.id !== 'default');
  if (!choices.length) return toast(reason || '没有可切换的配置');
  const original = screen.native.generation;
  modal('切换当前独立对话供应商','切换',async()=>{
    if (screen.busy || original!==screen.native.generation) throw new Error('会话状态已变更，请重新选择');
    const {id,stamp} = choices.find(c=>c.id===provider.value);
    await native_action(screen,'switch',{choice:{id,stamp,model:model.value.trim()}});
    $('dialog').close();
  });
  explain('切换后会使用所选配置重新打开当前原生会话。失败时尝试恢复，并报告结果。');
  const initial = choices.find(c=>c.id===selected?.id) || choices[0];
  const provider = field('供应商',initial.id,'','',choices.map(c=>[c.id,c.label]));
  let model;
  provider.onchange=()=>{
    const target=choices.find(c=>c.id===provider.value);
    model?.parentElement.remove();
    model=field('模型',selected?.id===target.id?selected.model:target.model,'模型 ID','text',
      target.models?.length?target.models.map(m=>[m,m]):null);
  };
  provider.onchange();
}

function independent_options(screen) {
  const data = screen.native, caps = data?.capabilities;
  if (!caps) return;
  if (caps.plan) {
    const mode = field('模式',screen.plan?'plan':'default','','',[['default','默认'],['plan','计划']]);
    mode.onchange=()=>{screen.plan=mode.value==='plan';};
  }
  if (caps.efforts?.length) {
    const effort = field('推理强度',screen.effort || '','','',[['','默认'],...caps.efforts.map(v=>[v,v])]);
    effort.onchange=()=>{screen.effort=effort.value;};
  }
  if (screen.busy || data.card || screen.exited) return;
  if (caps.fork) $('fields').append(button('创建新分支',()=>{
    modal('从当前对话创建分支','确认创建',async()=>{
      if (data.sid!==screen.native.sid) throw new Error('原会话已变化');
      await native_action(screen,'fork');
      $('dialog').close();
    });
    explain('新分支使用新的原生会话 ID，原记录保留。此操作不会修改项目文件。');
  }));
  if (caps.rewind) $('fields').append(button('回退对话…',()=>{
    modal('选择回退范围','预览',async()=>{
      const count = Number(number.value);
      const {preview} = await native_action(screen,'rewind',{count});
      modal('确认回退对话','只回退对话',async()=>{
        await native_action(screen,'rewind',{count,confirm:preview.token});
        $('dialog').close();
      });
      explain('将在新分支中排除最后 ' + preview.count + ' 轮消息。原记录与工作区文件保留。');
      for (const text of preview.messages || data.turns.filter(t=>t.role==='user').slice(-preview.count).map(t=>t.text))
        explain(text.slice(0,120));
    });
    const number=field('回退末尾几轮','1','','number');
    number.min='1';
  }));
}

function handoff_native(screen) {
  modal('转为独立对话','退出终端并恢复',async()=>{
    const chat=screen.queue.chat;
    await screen.queue.writes;
    if (screen!==active_screen || screen.locked || !screen.writable || screen.menu || screen.controlling ||
        screen.busy || chat.sending || chat.outbox.length || chat.attachments.length || screen.control_prompt!=='' ||
        draft_in_terminal(screen)) throw new Error('请先完成任务、终端选择和待发送内容');
    screen.controlling=true;
    update_composer(screen);
    try {
      const data=await start_native('takeover',{terminal_id:screen.id,generation:screen.queue.process_generation,
        seq:screen.queue.seq,writer:client_id,sid:chat.sid,confirmed:true});
      remember_native(data);
      native_drafts.set(data.chat_id,{draft:chat.draft,history:[],raw:false});
      $('dialog').close();
      await refresh();
      focus_item(data.chat_id,screen.project);
    } finally {
      screen.controlling=false;
      if (active_screen===screen) update_composer(screen);
    }
  });
  explain('将请求当前 CLI 正常退出，按原会话 ID 转入独立对话。若失败，可在已退出终端选择“重启并恢复会话”。');
  explain('请确认原生输入框为空，所有授权已处理。未发文本草稿将一并转交。');
}

function handoff_terminal(screen) {
  modal('回到原生终端','关闭并恢复终端',async()=>{
    if (opening || screen.busy || screen.native.card || screen.queue.chat.outbox.length ||
      screen.queue.chat.attachments.length) throw new Error('请先完成任务和待发送内容');
    const sid=screen.native.sid, draft=screen.queue.chat.draft;
    await native_action(screen,'close',{handoff:true});
    forget_native(screen);
    try {
      const item=await api('terminal/resume',{project_id:screen.project,runtime:screen.runtime,
        resume_id:sid,client_id,cols:100,rows:30});
      input_queues.set(item.terminal_id,new_queue(item,{draft,history:[],raw:true}));
      await refresh();
      focus_item(item.terminal_id,item.project_id);
      $('dialog').close();
    } catch (e) {
      close_tab(screen.id);
      modal('恢复终端失败','重试恢复',async()=>{
        await open_terminal('resume',{project_id:screen.project,runtime:screen.runtime,resume_id:sid});
        $('dialog').close();
      });
      explain(e.message);
      field('原会话 ID',sid).readOnly=true;
      if (draft) field('原草稿',draft,'','textarea');
    }
  });
  explain('将关闭当前独立进程，使用相同的原生会话 ID 恢复终端。不会创建新分支。');
}
