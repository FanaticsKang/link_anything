'use strict';

// 每个标签保留自己的阅读位置。打开历史或追加流式内容时优先锚定可见消息。
function remember_position(screen) {
  const log = $('transcript');
  const chat = screen.queue.chat;
  chat.scroll = log.scrollHeight - log.clientHeight - log.scrollTop < 40 ? null : log.scrollTop;
}

function restore_position(screen) {
  const log = $('transcript');
  log.scrollTop = screen.queue.chat.scroll ?? log.scrollHeight;
}

function find_in_chat(move = 0, preserve = false) {
  const value = $('chat-query').value.toLocaleLowerCase();
  const log = $('transcript');
  const rows = Array.from(log.querySelectorAll('.chat-row'));
  const hits = [];
  for (const row of rows) {
    const matched = !!value && row.querySelector('.message-body')?.textContent.toLocaleLowerCase().includes(value);
    row.classList.toggle('hit', !!matched);
    if (matched) hits.push(row);
    row.classList.remove('current-hit');
  }
  const chat = active_screen.queue.chat;
  chat.hit = hits.length ? (((move || preserve) ? (chat.hit || 0) + move : 0) + hits.length) % hits.length : 0;
  setText($('match-count'), hits.length ? (chat.hit + 1) + ' / ' + hits.length : '0');
  if (hits.length) {
    const selected = hits[chat.hit];
    selected.classList.add('current-hit');
    if (!preserve) {
      for (const box of selected.querySelectorAll('details')) box.open = true;
      selected.scrollIntoView({block:'center'});
    }
  }
}

async function copy_text(value) {
  try {
    await navigator.clipboard.writeText(value);
    toast('已复制');
  } catch {
    const input = el('textarea');
    input.value = value;
    document.body.append(input);
    input.select();
    const success = document.execCommand('copy');
    input.remove();
    toast(success ? '已复制' : '剪贴板不可用，请手动复制');
  }
}

function project_call(screen, options) {
  return api('project/files', {project_id:screen.project, runtime:screen.runtime, ...options});
}

async function open_project_file(screen, path, line = 1) {
  if (!screen || screen !== active_screen) return;
  const data = await project_call(screen, {path});
  if (screen !== active_screen || $('dialog').open) return;
  modal(path, '关闭', () => $('dialog').close());
  if (data.image) {
    const image = el('img', 'image-preview');
    image.src = data.image;
    image.alt = path;
    $('fields').append(image);
    return;
  }
  const pre = el('pre', 'file-preview', data.text);
  $('fields').append(pre);
  pre.scrollTop = Math.max(0, (Number(line) - 3) * parseFloat(getComputedStyle(pre).lineHeight));
}

function text_link(node, label, path) {
  if (/^https?:\/\//i.test(path)) {
    const link = el('a', '', label);
    link.href = path;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.title = path;
    node.append(link);
    return;
  }
  if (/^(?![a-z]:[\\/])[a-z][\w+.-]*:/i.test(path) || path.startsWith('//')) {
    node.append(label);
    return;
  }
  const match = path.match(/^(.*?)(?:(?:#L|:)(\d+)(?::\d+)?)?$/);
  const link = button(label, () => open_project_file(active_screen, match[1], match[2]), 'file-link');
  link.title = path;
  node.append(link);
}

// 对消息仅建立白名单 DOM 节点。行内图片、网址和文件须经点击才会访问。
function inline_text(node, text) {
  const pattern = /(!?\[[^\]\n]{0,400}\]\([^\n)]{1,2048}\)|\x60[^\x60\n]+\x60|\*\*[^*\n]+\*\*|https?:\/\/[^\s<>()]+|(?:[A-Za-z]:[\\/]|\.{0,2}\/)[\w./\\\u4e00-\u9fff-]+\.\w+(?::\d+)?)/g;
  let start = 0;
  for (const match of text.matchAll(pattern)) {
    const token = match[0];
    node.append(text.slice(start, match.index));
    const link = token.match(/^!?\[(.*)\]\((.+)\)$/);
    if (link) text_link(node, link[1] || link[2], link[2]);
    else if (token.startsWith('**')) node.append(el('strong', '', token.slice(2, -2)));
    else if (token.startsWith('\x60')) node.append(el('code', '', token.slice(1, -1)));
    else text_link(node, token, token);
    start = match.index + token.length;
  }
  node.append(text.slice(start));
}

function code_box(value, language, wrapped) {
  const box = el('div', 'code-box');
  const pre = el('pre'), code = el('code');
  const top = el('div', 'code-top');
  const wrap = button('换行', () => {
    wrapped.value = pre.classList.toggle('wrap');
    wrap.setAttribute('aria-pressed',String(wrapped.value));
  });
  pre.classList.toggle('wrap', !!wrapped.value);
  wrap.setAttribute('aria-pressed',String(!!wrapped.value));
  top.append(el('span','',language || '文本'), wrap, button('复制代码', () => copy_text(value)));
  if (language === 'diff' || language === 'patch') {
    for (const row of value.split(/(?<=\n)/)) {
      code.append(el('span', row[0] === '+' ? 'addition' : row[0] === '-' ? 'deletion' : '', row));
    }
  } else if (language && value.length < 60000) {
    const pattern = /(?:\/\/|#)[^\n]*|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|\b(?:def|function|async|await|const|let|var|if|else|return|for|while|in|import|from|class|try|except|catch|true|false|null|True|False|None|new|throw|export|break|continue)\b/g;
    let pos = 0;
    for (const m of value.matchAll(pattern)) {
      code.append(value.slice(pos, m.index),el('span', /^['"]/.test(m[0]) ? 'string' : /^[#\/]/.test(m[0]) ? 'comment' : 'keyword', m[0]));
      pos = m.index + m[0].length;
    }
    code.append(value.slice(pos));
  } else code.textContent = value;
  pre.append(code);
  box.append(top, pre);
  return box;
}

function markdown(body, value, options) {
  const lines = value.split('\n');
  let block = 0;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const start = line.match(/^\s*([\x60]{3,}|~{3,})(.*)$/);
    if (start) {
      const first = i + 1;
      while (++i < lines.length && !lines[i].trimStart().startsWith(start[1])) {}
      const content = lines.slice(first, i).join('\n') + (i < lines.length && i > first ? '\n' : '');
      body.append(code_box(content, start[2].trim().slice(0, 40), options[block++] ??= {}));
      continue;
    }
    if (line.includes('|') && /^\s*\|?\s*:?-{3,}:?\s*\|[|:\s-]+$/.test(lines[i + 1])) {
      const table = el('table');
      const head = i;
      while (i < lines.length && lines[i].includes('|')) {
        if (i !== head + 1) {
          const row = table.insertRow();
          for (const cell of lines[i].trim().replace(/^\||\|$/g,'').split('|')) {
            const part = el(i === head ? 'th' : 'td');
            inline_text(part, cell.trim());
            row.append(part);
          }
        }
        i++;
      }
      i--;
      body.append(table);
      continue;
    }
    const header = line.match(/^(#{1,6})\s+(.*)$/);
    const quote = line.match(/^> (.*)$/);
    const bullet = line.match(/^(\s*)([-*+]|\d+[.)])\s+(?:\[([ xX])\]\s+)?(.*)$/);
    if (header || quote || bullet) {
      const part = el(header ? 'h' + Math.min(header[1].length+2,6) : quote ? 'blockquote' : 'div');
      if (bullet) part.append(bullet[1] + (bullet[3] ? (bullet[3] === ' ' ? '☐' : '☑') :
        /^\d/.test(bullet[2]) ? bullet[2] : '•') + ' ');
      inline_text(part, header?.[2] ?? quote?.[1] ?? bullet[4]);
      body.append(part);
      continue;
    }
    inline_text(body, line);
    if (i < lines.length - 1) body.append('\n');
  }
}

function build_turn(screen, turn, key, tools) {
  const text = turn.text || '';
  const chat = screen.queue.chat;
  const row = el('div','chat-row chat-' + turn.role);
  const body = el('div','message-body');
  const prefs = chat.preferences[key] ??= {blocks:[]};
  if (turn.role === 'agent') {
    const sender = el('div','sender ' + screen.runtime, runtimes[screen.runtime]);
    sender.prepend(icon(screen.runtime));
    row.append(sender);
    markdown(body, text, prefs.blocks);
    row.append(body);
  } else if (['tool','progress'].includes(turn.role)) {
    if (tools>1) {
      const toggle = button('展开或折叠这 ' + tools + ' 次调用',()=>{
        const details = [];
        for (let r=row; r?.classList.contains('chat-tool'); r=r.nextElementSibling)
          details.push(r.querySelector('details'));
        const expand = details.some(d=>!d.open);
        for (const d of details) d.open = expand;
      },'tool-batch');
      row.append(toggle);
    }
    const detail = el('details');
    const summary = el('summary','', [turn.name || (turn.role === 'tool' ? '工具调用' : '进度摘要'),
      turn.status, turn.cwd, turn.exit_code != null ? '退出码 ' + turn.exit_code : '',
      turn.duration_ms != null ? turn.duration_ms + ' ms' : ''].filter(Boolean).join(' · '));
    detail.open = !!prefs.open;
    detail.ontoggle = () => {prefs.open = detail.open;};
    if (turn.name==='计划') {
      const checks=Array.from(text.matchAll(/^\s*[-*]\s+\[([xX ])\]\s/gm));
      if (checks.length) summary.append(' · ' + checks.filter(x=>x[1]!==' ').length + '/' + checks.length);
      markdown(body,text,prefs.blocks);
    } else body.append(text);
    if (turn.output) body.append(code_box(turn.output, '输出', prefs.output ??= {}));
    if (turn.patch) body.append(code_box(turn.patch, 'diff', prefs.diff ??= {}));
    if (turn.error) body.append(el('div','warn',String(turn.error)));
    detail.append(summary,body);
    row.append(detail);
  } else {
    body.textContent = text;
    row.append(body);
  }
  if (text && turn.role !== 'status') {
    const tools = el('div','message-actions');
    tools.append(button('复制', () => copy_text(text)),button('引用', () => {
      const selection = document.getSelection();
      const quote = selection && body.contains(selection.anchorNode) && body.contains(selection.focusNode) ?
        selection.toString() || text : text;
      const input = $('compose');
      if (input.disabled || input.readOnly) return;
      const start = input.selectionStart;
      const replaced = input.value.slice(start,input.selectionEnd);
      const value = quote.split('\n').map(s=>'> '+s).join('\n') + '\n\n';
      insert_text(value);
      chat.quote = {start,value,replaced};
      $('undo-quote').hidden = false;
    },'reply'));
    row.append(tools);
  }
  return row;
}

function show_turns(screen, turns) {
  const log = $('transcript'), chat = screen.queue.chat;
  const selection = document.getSelection();
  if (selection?.toString() && log.contains(selection.anchorNode)) {
    screen.deferred = true;
    return;
  }
  screen.rendered = turns;
  const pin = log.scrollHeight - log.scrollTop - log.clientHeight < 40 && !log.querySelector('details[open]') &&
    $('chat-search').hidden;
  const old = log.scrollHeight;
  const rows = turns.map((turn,index) => {
    const key = turn.id ? turn.role + ':' + turn.id : String(index);
    let count = 0;
    if (turn.role==='tool' && turns[index-1]?.role!=='tool')
      while (turns[index+count]?.role==='tool') count++;
    return [key, count + JSON.stringify(turn), () => build_turn(screen, turn, key, count)];
  });
  if (!rows.length) rows.push(['intro',screen.runtime,()=>{
    const intro = el('div','chat-intro ' + screen.runtime);
    intro.append(icon(screen.runtime),el('h2','',runtimes[screen.runtime]),
      el('p','',screen.launch ? '可以先输入任务，启动完成后发送。' :
        screen.independent ? '独立对话 · 使用 CLI 的本地接口' : '在下方输入任务。原生终端保留完整画面。'));
    return intro;
  }]);
  syncList(log, rows);
  if (chat.loading_more) {
    log.scrollTop += log.scrollHeight - old;
    chat.loading_more = false;
  } else if (pin) log.scrollTop = log.scrollHeight;
  if (turns.at(-1)?.role === 'agent') chat.waiting = false;
  $('older').hidden = screen.independent || !(chat.more && chat.limit < 5000 ||
    !chat.records && screen.term.buffer.active.length > chat.window);
  $('latest').hidden = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  if (!$('chat-search').hidden && $('chat-query').value) find_in_chat(0,true);
}

document.addEventListener('selectionchange',()=>{
  if (!active_screen?.deferred || document.getSelection()?.toString()) return;
  active_screen.deferred = false;
  render_chat(active_screen);
});

$('transcript').onscroll = () => {
  const log = $('transcript');
  $('latest').hidden = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
};
$('latest').onclick = () => { $('transcript').scrollTop = $('transcript').scrollHeight; };
$('undo-quote').onclick = () => {
  const input = $('compose'), quote = active_screen.queue.chat.quote;
  if (!quote || input.disabled || input.readOnly) return;
  const end = quote.start + quote.value.length;
  if (input.value.slice(quote.start,end) !== quote.value) return;
  input.setSelectionRange(quote.start,end);
  insert_text(quote.replaced);
};
$('find-chat').onclick = () => {
  if ($('chat-search').hidden) active_screen.queue.chat.search_origin = $('transcript').scrollTop;
  $('chat-search').hidden = false;
  $('chat-query').focus();
};
$('match-question').onclick = () => {
  const log = $('transcript');
  const hit = log.querySelector('.current-hit');
  let row = hit || Array.from(log.querySelectorAll('.chat-row')).find(node=>
    node.getBoundingClientRect().bottom > log.getBoundingClientRect().top);
  while (row && !row.classList.contains('chat-user')) row = row.previousElementSibling;
  if (!row) return toast('请加载更早的提问');
  hit?.classList.remove('current-hit');
  row.classList.add('current-hit');
  row.scrollIntoView({block:'center'});
};
$('match-return').onclick = () => {
  const origin = active_screen.queue.chat.search_origin;
  $('find-close').click();
  $('transcript').scrollTop = origin || 0;
};
$('find-close').onclick = () => {
  $('chat-search').hidden = true;
  $('chat-query').value = '';
  find_in_chat();
  focus_view(active_screen);
};
$('chat-query').oninput = () => find_in_chat();
$('chat-query').onkeydown = e => {
  if (e.isComposing) return;
  if (e.key === 'Escape') $('find-close').click();
  if (e.key === 'Enter') find_in_chat(e.shiftKey ? -1 : 1);
};
$('match-prev').onclick = () => find_in_chat(-1);
$('match-next').onclick = () => find_in_chat(1);
$('older').onclick = () => {
  const screen = active_screen, chat = screen.queue.chat;
  chat.loading_more = true;
  if (chat.records) {
    chat.limit = Math.min(5000, chat.limit + 200);
    poll_record(screen);
  } else {
    chat.window += 400;
    render_chat(screen);
  }
};
document.addEventListener('keydown', e => {
  if (active_screen && !$('chat').hidden && !$('dialog').open && e.ctrlKey && e.key.toLowerCase() === 'f') {
    e.preventDefault();
    $('find-chat').click();
  }
});
$('metrics').onclick = () => {
  const chat = active_screen.queue.chat;
  modal('模型与用量','关闭',()=> $('dialog').close());
  const usage = chat.usage || {};
  for (const [name,value] of [['模型',usage.model || chat.model],['本轮输入',usage.input_tokens],
    ['本轮输出',usage.output_tokens],['上下文占用',usage.context_tokens ?? usage.context_used],
    ['上下文窗口',usage.context_window],['重置时间',usage.resets_at],['套餐',active_screen.independent ? '' : $('quota').textContent]]) {
    if (value != null && value !== '') explain(name + '　' + value);
  }
  if (!active_screen.independent) explain($('quota').title);
  explain('用量按当前会话提供的字段显示，不估算费用。');
};
