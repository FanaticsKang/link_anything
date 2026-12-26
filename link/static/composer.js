'use strict';

// 存储键来自本机终端或独立会话。用户开启之前只保存在当前页面内存。
function clear_saved_draft(id) {
  try { localStorage.removeItem('link_chat_draft:' + id); } catch {}
}

function save_draft(screen) {
  const chat = screen.queue.chat;
  if (!chat.persist) return clear_saved_draft(screen.id);
  const key = 'link_chat_draft:' + screen.id;
  try {
    localStorage.setItem(key, JSON.stringify({project:screen.project, draft:chat.draft, sent:chat.sent}));
  } catch {
    chat.persist = false;
    clear_saved_draft(screen.id);
    toast('本机无法保存草稿，当前草稿仍保留在页面');
  }
}

function init_composer(screen) {
  const chat = screen.queue.chat;
  chat.attachments ??= [];
  chat.outbox ??= [];
  chat.pending ??= [];
  chat.sent ??= [];
  chat.limit ??= 200;
  chat.window ??= 400;
  chat.preferences ??= Object.create(null);
  if (chat.persist == null) {
    chat.persist = false;
    try {
      const saved = JSON.parse(localStorage.getItem('link_chat_draft:' + screen.id));
      if (saved && saved.project === screen.project && typeof saved.draft === 'string') {
        chat.persist = true;
        chat.draft ||= saved.draft;
        chat.sent = Array.isArray(saved.sent) ? saved.sent.filter(t => typeof t === 'string') : [];
      }
    } catch {}
  }
  if ($('compose').value !== chat.draft) $('compose').value = chat.draft || '';
  $('model').hidden = false;
  $('model-panel').hidden = true;
  $('request-card').hidden = true;
  $('suggestions').hidden = true;
  show_attachments(screen);
  render_outbox(screen);
}

function insert_text(text) {
  const input = $('compose');
  if (input.disabled || input.readOnly) return;
  input.setRangeText(text,input.selectionStart,input.selectionEnd,'end');
  input.dispatchEvent(new Event('input'));
  input.focus();
}

function draft_in_terminal(screen) {
  const rows = cli_rows(screen);
  const buffer = screen.term.buffer.active;
  const y = buffer.cursorY;
  if (screen.runtime !== 'dsh' && screen.term.modes.bracketedPasteMode) {
    const claude = screen.runtime === 'claude';
    const start = rows.findLastIndex((row,i) => i<=y && (claude ? /^❯/ : /^›/).test(row));
    if (start >= 0) {
      const end = rows.findIndex((row,i) => i>start && (claude ? /^─{6}/ :
        /for shortcuts| · |context left|^\s*\d+% left/i).test(row) && !buffer.getLine(buffer.baseY+i)?.isWrapped);
      // 光标可以位于草稿中段。软折行接回原行，手动换行仍然保留。
      if (end > y || end < 0 && start < y) {
        const lines = rows.slice(start,end < 0 ? y + 1 : end);
        let value = lines[0].slice(1).trimStart();
        for (let i = 1; i < lines.length; i++) {
          value += buffer.getLine(buffer.baseY+start+i)?.isWrapped ? lines[i] : '\n' + lines[i].replace(/^  /,'');
        }
        if (lines.slice(1).some(row=>row.trim()) || start < y) return value.trim();
      }
    }
  }
  const typed = cli_prompt(screen, rows);
  if (typed != null) return typed;
  if (screen.runtime !== 'dsh') return '';
  const i = rows.findLastIndex((r,n)=> DSH_TOP.test(r) && /^\s*[│⌸]\s*[❯⌘]/.test(rows[n+1]));
  const end = rows.findLastIndex(r=>/^\s*╰─+╯/.test(r));
  if (i < 0 || end <= i + 1) return '';
  return rows.slice(i+1,end).map(r=>r.replace(/^\s*[│⌸]\s*(?:[❯⌘]\s*(?:(?:INSERT|NORMAL)\s*)?)?/,'')
    .replace(/\s*[│⛶]$/,'')).join('\n').trim();
}

function pickup_draft(screen) {
  const value = draft_in_terminal(screen);
  if (!value || screen.queue.chat.draft === value) return;
  toast('终端仍有未提交内容，可在“更多”中复制到对话，原稿不会被删除');
}

function reset_composer(screen) {
  const chat = screen.queue.chat;
  chat.draft = '';
  chat.attachments = [];
  save_draft(screen);
  if (active_screen?.queue !== screen.queue) return;
  $('compose').value = '';
  $('suggestions').hidden = true;
  show_attachments(active_screen);
  resize_composer();
  update_composer(active_screen);
}

function composed_text(chat) {
  return [...chat.attachments.filter(a=>!a.mime).map(a=>a.text), $('compose').value].filter(Boolean).join('\n\n');
}

function show_attachments(screen) {
  const chat = screen.queue.chat;
  $('attachments').replaceChildren();
  for (const a of chat.attachments) {
    const chip = el('span','attachment');
    const view = button(a.name, () => {
      modal(a.name, '关闭', () => $('dialog').close());
      if (a.mime) {
        const image = el('img','image-preview');
        image.src = 'data:' + a.mime + ';base64,' + a.data;
        $('fields').append(image);
      } else {
        $('fields').append(el('pre','file-preview',a.text),button('复制原文',()=>copy_text(a.text)));
      }
    });
    chip.append(view,button('×',()=>{
      chat.attachments = chat.attachments.filter(b=>b!==a);
      show_attachments(screen);
      update_composer(screen);
    }));
    $('attachments').append(chip);
  }
}

async function attach_files(screen, files) {
  const chat = screen.queue.chat;
  const batch = [];
  for (const file of files) {
    if (!file.size || file.size > 4*1024*1024) throw new Error('文件为空或超过 4 MiB');
    const name = file.name;
    if (/^image\/(png|jpeg|webp|gif)$/.test(file.type)) {
      const data = await new Promise((resolve,reject)=>{
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(',')[1]);
        reader.onerror = () => reject(new Error('读取图片失败'));
        reader.readAsDataURL(file);
      });
      batch.push({name,mime:file.type,data});
    } else {
      const text = new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
      if (text.includes('\0') || text.length > 200000) throw new Error('仅支持图片或 20 万字以内的 UTF-8 文本');
      batch.push({name,text:'文件 ' + name + '\n' + text});
    }
  }
  if (active_screen !== screen || chat.sending || !screen.writable) return;
  if (chat.attachments.concat(batch).reduce((n,a)=>n+(a.data || a.text).length,0) > 5700000)
    throw new Error('附件总大小超限，请分批发送');
  chat.attachments.push(...batch);
  show_attachments(screen);
  update_composer(screen);
}

async function file_drop_paths(screen, files) {
  const root = state.cli_projects.find(p=>p.project_id===screen.project)?.root;
  if (!root) throw new Error('当前项目不可用');
  const result = [];
  for (const f of files) {
    const {paths} = await project_call(screen,{query:f.name,size:f.size});
    if (paths.length !== 1) throw new Error('文件不在项目内或有多个同名文件，请手动粘贴路径');
    result.push(root.replace(/[\\/]$/,'') + '\\' + paths[0].replaceAll('/','\\'));
  }
  return result;
}

function render_outbox(screen) {
  const chat = screen.queue.chat;
  $('pending-list').replaceChildren();
  chat.outbox.forEach(({text,attachments},i)=>{
    const row = el('div','queued');
    const summary = [...attachments.map(a=>a.name),text].filter(Boolean).join(' · ');
    row.append(el('span','', '排队 ' + (i+1) + '　' + summary),button('编辑',()=>{
      if ($('compose').disabled || $('compose').readOnly || $('compose').value || chat.attachments.length)
        return toast('请先处理当前草稿或等待会话可编辑');
      chat.outbox.splice(i,1);
      chat.attachments = attachments;
      show_attachments(screen);
      insert_text(text);
      render_outbox(screen);
    }),button('撤销',()=>{chat.outbox.splice(i,1); render_outbox(screen);}));
    if (i===0) row.append(button('继续发送',()=>send_next(screen)));
    $('pending-list').append(row);
  });
}

function send_next(screen) {
  const chat = screen.queue.chat;
  if (screen !== active_screen || !chat.outbox.length || chat.wanted_model || chat.sending || chat.detached || chat.raw || screen.menu ||
      !screen.writable || screen.locked || screen.control_prompt || screen.busy || screen.exited ||
      $('compose').value || chat.attachments.length || screen.controlling || $('dialog').open) return;
  if (!screen.independent && screen.control_prompt !== '') return;
  const entry = chat.outbox.shift();
  chat.attachments = entry.attachments;
  show_attachments(screen);
  insert_text(entry.text);
  render_outbox(screen);
  run_action(() => submit_chat());
}

function terminal_question(screen, rows) {
  while (rows.length && !rows.at(-1).trim()) rows.pop();
  // 只允许完整、连续编号、有明确选中行和确认提示的选择。任意输出不触发按键。
  const hint = rows.findLastIndex(l=>/Enter (?:to )?(?:confirm|select)|Enter 确认/i.test(l) && /Esc/i.test(l));
  if (hint < 0 || screen.control_prompt != null || rows.slice(hint+1).some(l=>l.trim())) return;
  const options = [];
  let cursor = -1;
  let first = hint;
  for (let i = hint - 1; i >= 0; i--) {
    const choice = rows[i].match(/^\s*([›❯]?)\s*(\d+)[.)]\s+(.+?)\s*$/);
    if (!choice) {
      if (!rows[i].trim()) continue;
      break;
    }
    if (choice[1]) {
      if (cursor >= 0) return;
      cursor = +choice[2]-1;
    }
    first = i;
    options.unshift({id:choice[2],label:choice[3]});
  }
  if (cursor < 0 || options.length < 2 || options.length>9 || !options.every((o,i)=>+o.id===i+1)) return;
  const prompt = rows.slice(0,first).join('\n').trimEnd();
  return {id:JSON.stringify(rows), title:'终端待确认',text:prompt,prompt,options,cursor};
}

async function answer_terminal(screen, card, index) {
  if (!can_control(screen) || screen.controlling || screen.locked) return;
  const fresh = () => terminal_question(screen,cli_rows(screen));
  if (fresh()?.id !== card.id) return toast('选项已变化，请重新核对');
  await control_cli(screen,async()=>{
    const delta = index - card.cursor;
    if (delta) {
      if (!await queue_input(screen.queue,(delta>0?'\x1b[B':'\x1b[A').repeat(Math.abs(delta)))) return;
      if (!await wait_cli(screen,()=>fresh()?.cursor===index)) return;
    }
    const now = fresh();
    if (!can_control(screen) || now?.cursor!==index || now.prompt!==card.prompt ||
        JSON.stringify(now.options)!==JSON.stringify(card.options)) return toast('确认内容已变更，请重新核对');
    await queue_input(screen.queue,'\r');
  });
}

function show_card(screen) {
  const box = $('request-card');
  const card = screen.native?.card || screen.question;
  const key = JSON.stringify([screen.id,card,screen.menu,screen.writable,screen.locked,screen.controlling,screen.interrupted]);
  if (key === box.dataset.key) return;
  box.dataset.key = key;
  box.replaceChildren();
  box.hidden = !card && !screen.menu;
  if (box.hidden) return;
  if (card) {
    box.append(el('strong','',card.title || '需要确认'));
    if (card.text) box.append(el('pre','',card.text));
    for (const [i,option] of (card.options || []).entries()) {
      box.append(button(option.label, () => screen.independent ?
        native_action(screen,'answer',{card_id:card.id,option_id:option.id}) : answer_terminal(screen,card,i)));
    }
    if (card.questions?.length) {
      const inputs = [];
      for (const q of card.questions) {
        const line = el('fieldset');
        line.append(el('legend','',q.text));
        for (const opt of q.options || []) {
          const label = el('label'), input = el('input');
          input.type = q.multiple ? 'checkbox' : 'radio';
          input.name = q.id;
          label.append(input,opt.label);
          line.append(label);
          inputs.push([q.id,input,opt.id]);
        }
        if (q.freeform) {
          const text = el('input');
          if (q.secret) {
            text.type = 'password';
            text.autocomplete = 'off';
          }
          text.placeholder = '自行填写';
          line.append(text);
          inputs.push([q.id,text,null]);
        }
        box.append(line);
      }
      box.append(button('提交回答',()=>{
        const answers = Object.create(null);
        for (const [id,input,value] of inputs) {
          if (value === null ? input.value.trim() : input.checked) (answers[id] ??= []).push(value ?? input.value);
        }
        return native_action(screen,'answer',{card_id:card.id,answers});
      },'accent'));
    }
  }
  if (!screen.independent) box.append(button('到终端操作',()=>select_view(true),'accent'));
  if (!screen.writable || screen.locked || screen.controlling || screen.interrupted) {
    for (const control of box.querySelectorAll('button:not(:last-child),input')) control.disabled = true;
    if (screen.independent) for (const b of box.querySelectorAll('button')) b.disabled = true;
  }
}

function update_actions(screen) {
  const chat = screen.queue.chat;
  const busy = screen.busy;
  const source = screen.launch ? runtimes[screen.runtime] : screen.independent ? '独立对话' : chat.source === 'unavailable' ? chat.reason || '记录不可读' :
    chat.records ? '会话记录' : '终端预览';
  const state = screen.native?.status || chat.records?.at(-1)?.state;
  const latest = chat.records?.at(-1);
  const phase = {completed:'已完成',failed:'失败',interrupted:'已停止',compacted:'上下文已压缩'};
  const starting = screen.launch || (chat.connecting || chat.startup) && !screen.exited && !screen.menu && !screen.locked;
  const selecting = chat.wanted_model && !screen.menu && !screen.exited &&
    (chat.wanted_model.applying ? '正在应用所选模型' : '已预选模型，启动后自动应用');
  const status = screen.launch?.error || selecting || (starting ? '启动中，可先输入或排队' : '') ||
    screen.native?.error || screen.progress || (screen.exited ? '进程已退出' :
    screen.interrupted ? '正在停止' : screen.menu ? (state==='question' ? '等待回答' : '等待选择或授权') :
    !screen.writable ? '只读' : busy ? (latest?.role==='tool' && !latest.output ? '正在执行工具' : '运行中') :
    chat.sending ? '发送中' : chat.waiting ? '等待回复' : phase[state] || '就绪');
  setText($('chat-status'),source + ' · ' + status + (screen.truncated ? ' · 历史有缺口' : ''));
  $('chat-status').title = chat.reason || status;
  $('stop-turn').hidden = !busy || (screen.independent ? !screen.native?.capabilities.interrupt : screen.menu);
  $('stop-turn').disabled = !screen.writable || screen.locked || screen.interrupted || chat.sending;
  $('steer-turn').hidden = !busy || !screen.native?.capabilities.steer;
  $('steer-turn').disabled = $('send').disabled;
  const enqueue = busy || starting || !!chat.wanted_model;
  $('send').title = enqueue ? '加入队列' : '发送 (Enter)';
  $('send').setAttribute('aria-label',enqueue ? '加入队列' : '发送');
  $('attach-file').disabled = $('compose').disabled || chat.sending;
  show_card(screen);
  if ((chat.was_busy || chat.outbox[0]?.early && screen.writable && !chat.waiting) &&
      !busy && !screen.menu && !screen.interrupted && !screen.exited &&
      !['failed','interrupted','closed'].includes(state)) queueMicrotask(()=>send_next(screen));
  if (!busy) screen.interrupted = false;
  chat.was_busy = !!busy;
}

async function suggestions(screen) {
  const input = $('compose'), box = $('suggestions');
  const text = input.value.slice(0,input.selectionStart);
  const match = text.match(/(?:^|\s)([@/])([^\s/@]*)$/);
  box.hidden = true;
  box.replaceChildren();
  if (!match || input.selectionStart !== input.selectionEnd) return;
  let values = [];
  if (match[1] === '@') {
    const res = await project_call(screen,{query:match[2]});
    if (active_screen !== screen || input.value.slice(0,input.selectionStart)!==text) return;
    values = res.paths.map(path=>'@'+path);
  } else if (text.startsWith('/')) {
    const known = {claude:['/model','/usage','/compact','/help'],codex:['/model','/status','/compact','/help'],
      dsh:['/model','/balance','/help']};
    const visible = screen.independent ? screen.native?.capabilities.commands || [] :
      cli_rows(screen).map(row=>row.trim().match(/^(\/[\w-]+)\s{2,}/)?.[1]).filter(Boolean);
    if (screen.runtime==='dsh' && screen.independent) {
      const {skills} = await project_call(screen,{skills:true});
      if (active_screen!==screen || input.value.slice(0,input.selectionStart)!==text) return;
      values = skills;
    }
    values = [...new Set(values.concat(visible.length || screen.independent ? visible : known[screen.runtime]))]
      .filter(s=>s.startsWith(text) && s!==text);
  }
  const offset = text.length - match[2].length - 1;
  for (const value of values.slice(0,10)) box.append(button(value,()=>{
    if (active_screen!==screen || !input.value.startsWith(text)) return;
    input.setSelectionRange(offset,text.length);
    insert_text(value + (match[1] === '@'?' ':''));
    box.hidden = true;
  }));
  box.hidden = !box.childElementCount;
  if (!box.hidden) box.firstChild.classList.add('selected');
}

$('compose').oninput = event => {
  const screen = active_screen;
  if (!screen) return;
  screen.queue.chat.draft = $('compose').value;
  save_draft(screen);
  resize_composer();
  update_composer(screen);
  if (!event.isComposing) run_action(()=>suggestions(screen));
};
$('compose').oncompositionend = () => { if (active_screen) active_screen.committed_at = performance.now(); };
$('compose').onkeydown = event => {
  if (event.isComposing || event.keyCode === 229 || event.key==='Enter' && performance.now()-active_screen.committed_at<40) return;
  const box = $('suggestions');
  if (!box.hidden && ['Enter','Tab','Escape','ArrowUp','ArrowDown'].includes(event.key) && !event.shiftKey) {
    event.preventDefault();
    const selected = box.querySelector('.selected');
    if (event.key==='Escape') box.hidden=true;
    else if (event.key==='Enter' || event.key==='Tab') selected.click();
    else {
      const next = event.key==='ArrowUp' ? selected.previousSibling || box.lastChild : selected.nextSibling || box.firstChild;
      selected.classList.remove('selected');
      next.classList.add('selected');
      next.scrollIntoView({block:'nearest'});
    }
    return;
  }
  if (event.key !== 'Enter' || event.shiftKey) return;
  event.preventDefault();
  if (!event.repeat) $('composer').requestSubmit();
};

$('attach-file').onclick = ()=> {
  const screen = active_screen, input = $('attachment-file');
  input.value = '';
  input.onchange = ()=>run_action(()=>attach_files(screen,[...input.files]));
  input.click();
};
$('compose').onpaste = event => {
  const screen = active_screen, clipboard = event.clipboardData;
  if (!clipboard) return;
  if (clipboard.files.length) {
    event.preventDefault();
    return run_action(()=>attach_files(screen,[...clipboard.files]));
  }
  const text = clipboard.getData('text/plain').replace(/\r\n?/g,'\n');
  if (text.length < 4000 || $('compose').value) return;
  event.preventDefault();
  screen.queue.chat.attachments.push({name:'粘贴文本 · ' + text.length + ' 字', text});
  show_attachments(screen);
  update_composer(screen);
};
$('composer').ondragover = e=>e.preventDefault();
$('composer').ondrop = e=>{
  e.preventDefault();
  if (!$('compose').disabled && e.dataTransfer.files.length) run_action(()=>attach_files(active_screen,[...e.dataTransfer.files]));
};
$('steer-turn').onclick = ()=>run_action(()=>submit_chat(true));
$('stop-turn').onclick = ()=>run_action(async()=>{
  const screen = active_screen;
  if (!screen?.busy || screen.interrupted || !screen.writable || screen.locked || screen.controlling) return;
  if (screen.independent ? !screen.native?.capabilities.interrupt : screen.menu) return;
  screen.interrupted = true;
  update_actions(screen);
  try {
    if (screen.independent) await native_action(screen,'interrupt');
    else await queue_input(screen.queue,'\x1b');
  } catch (e) {
    screen.interrupted = false;
    throw e;
  }
});
$('chat-actions').onclick = () => {
  const screen = active_screen, chat = screen.queue.chat;
  let preview;
  modal('对话选项','完成',()=>{
    if (screen!==active_screen) throw new Error('会话已变化，请重新打开选项');
    chat.persist = keep.checked;
    save_draft(screen);
    if (preview && !!chat.preview_only !== preview.checked) {
      chat.preview_only=preview.checked;
      chat.records = null;
      chat.version = '';
      chat.usage = null;
      chat.reported_busy = false;
      chat.reason = chat.preview_only ? '已停用本地记录读取' : '';
      chat.source = '';
      render_chat(screen);
      poll_record(screen);
    }
    $('dialog').close();
  });
  const label = el('label','check'), keep = el('input');
  keep.type = 'checkbox';
  keep.checked = chat.persist;
  label.append(keep,'在本机保存本会话草稿和最近 40 条输入');
  $('fields').append(label);
  explain('默认只在当前页面保留。取消勾选并完成会删除已保存的内容。附件不另存。');
  if (chat.sent.length) {
    const history = el('details');
    history.append(el('summary','','输入历史'));
    for (const value of chat.sent) history.append(button(value.slice(0,70),()=>{
      $('dialog').close();
      insert_text(value);
    }));
    $('fields').append(history);
  }
  if (!screen.independent) {
    const source = el('label','check');
    preview = el('input');
    preview.type = 'checkbox';
    preview.checked = !!chat.preview_only;
    source.append(preview,'仅预览终端，暂停读取本地会话记录');
    $('fields').append(source);
    const value = draft_in_terminal(screen);
    if (value && !/\[(?:Pasted|Image)/i.test(value)) $('fields').append(button('复制终端草稿到对话',()=>{
      if (value!==draft_in_terminal(screen)) return toast('草稿已变化，请重新查看');
      $('dialog').close();
      insert_text(value);
    }));
    if (chat.sid) $('fields').append(button('转为独立对话',()=>handoff_native(screen)));
    if (chat.reason) explain(chat.reason);
    explain('原生对话只读本会话记录。记录还不可用时，终端预览可能不完整。');
  } else independent_options(screen);
};
