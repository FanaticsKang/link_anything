'use strict';

// ConPTY 下 Codex 读取 Win32 按键。用 Ctrl+J 的按下和释放表示换行，避免回车提前提交。
const CODEX_NEWLINE = '\x1b[74;36;10;1;8;1_\x1b[74;36;10;0;8;1_';

// Codex 的可忽略通知在编辑框上方也有 › 选项和 Enter / Esc 提示。
// 只在编辑框可用且明确允许继续输入时过滤，不向终端发送任何确认或取消键。
function trim_codex_notice(lines) {
  const hint = lines.findLastIndex(line => /^\s*↑↓\s+choose\b/i.test(line));
  if (hint < 0) return;
  const help = lines.slice(hint).join(' ').replace(/\s+/g, ' ').trim();
  if (!/^↑↓ choose · enter select · esc dismiss · type to continue$/i.test(help)) return;
  // 通知依次为标题、空行、选项、空行和按键说明，选中行可以是任一选项。
  let first = lines.findLastIndex(line => /^› /.test(line));
  if (first < 0 || hint - first > 6 || lines[hint - 1]) return;
  while (first > 0 && /^  \S/.test(lines[first - 1])) first--;
  const title = first >= 2 && !lines[first - 1] && /^  \S/.test(lines[first - 2]);
  lines.length = title ? first - 2 : first;
}

function note_manual_command(screen, text) {
  const chat = screen.queue.chat;
  chat.pending.push({id:crypto.randomUUID(), role:'user', text, command:true});
  chat.manual = [...(chat.manual || []), text].slice(-100);
}

// 仅在没有正式记录时解析终端。保留自动折行的内部空格，避免拆坏代码。
function chat_lines(screen) {
  const {term, runtime, control_prompt} = screen;
  const buffer = term.buffer.active;
  const lines = [];
  const start = Math.max(0, buffer.length - (screen.queue.chat.window || 400));
  for (let i = start; i < buffer.length; i++) {
    const line = buffer.getLine(i);
    const text = line.translateToString(!buffer.getLine(i + 1)?.isWrapped);
    if (line.isWrapped && lines.length) lines[lines.length - 1] += text;
    else lines.push(text);
  }
  if (runtime === 'dsh') {
    const box = lines.findLastIndex((line, i) => DSH_TOP.test(line) && /^\s*[│⌸]\s*[❯⌘]/.test(lines[i + 1]));
    if (box >= 0) lines.length = box;
    const first = lines.findIndex(l => /^\s*[❯●]\s+\S/.test(l));
    const launch = lines.slice(0, first < 0 ? undefined : first).some(l =>
      /dsh[- ]tui\s+v\d|^\s*(?:[\u2580-\u259f]\s*){4,}$|\/tips\b.*技巧|探索未知之境|^.*Ctrl\+P.*已加载上下文/i.test(l));
    if (launch) {
      if (first < 0) return [];
      lines.splice(0, first);
    }
    if (box >= 0 && !terminal_menu(lines)) {
      // 欢迎区和余额卡片可在回答后重绘。只移除紧贴输入区的已知控件。
      while (lines.length && (!lines.at(-1).trim() ||
        /^\s*(?:DeepSeek (?:余额|balance).*(?:·.*|failed)|刚刚从 .+ 过来[？?]\s*\/migrate(?:\s*来快速迁移)?|.*Ctrl\+P.*已加载上下文|探索未知之境[！!])\s*$/i.test(lines.at(-1)))) lines.pop();
      for (let i = 0; i < lines.length; i++) lines[i] = lines[i].replace(/^\s+❯/, '❯');
    }
  }
  const divider = /^\s*[─━]{6,}$/;
  const prompt = lines.findLastIndex(line => /^[›❯]/.test(line));
  if (prompt >= 0) {
    const footer = lines.slice(prompt + 1);
    const bordered = divider.test(lines[prompt - 1]) && footer.some(line => divider.test(line));
    const codex = lines[prompt].startsWith('›') && footer.some(line => /[?] for shortcuts/.test(line));
    if (runtime === 'codex' && control_prompt && lines[prompt] === '› ' + control_prompt) {
      const suggestion = lines.findLastIndex((line, i) =>
        i < prompt && i >= prompt - 6 && line.startsWith('› ' + control_prompt + '  '));
      lines.length = suggestion < 0 ? prompt : suggestion;
    } else if (bordered || codex || /^› Ask Codex to do anything$/.test(lines[prompt])) {
      lines.length = prompt;
      if (runtime === 'codex' && control_prompt === '') trim_codex_notice(lines);
    }
  }
  if (screen.exited) {
    const hint = lines.findLastIndex(row=>/^\s*(?:Resume with the command below:|To continue this session.*(?:resume|run))/i.test(row));
    if (hint >= 0) lines.length = hint;
  }
  if (screen.truncated) {
    const first = lines.findIndex(row=>/^[›❯]\s+\S/.test(row));
    if (first<0) return [];
    lines.splice(0,first);
  }
  const result = [];
  const manual = (screen.queue.chat.manual || []).slice();
  let fence = '';
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const marker = line.match(/^\s*(?:[●•]\s*)?([\x60~]{3,})/);
    if (fence || marker) {
      if (marker) fence = fence ? (marker[1].startsWith(fence) ? '' : fence) : marker[1];
      result.push(line);
      continue;
    }
    // Codex 会把模型回执和快捷键写入滚动历史。仅跳过完整状态行，保留用户输入和代码示例。
    if (runtime === 'codex' && (
      /^\s*(?:•\s+)?Model changed to [\w./:+-]+(?: (?:\w+|extra high))? for this session only\.?\s*$/i.test(line) ||
      /^\s*Local\s+ctrl\+x\s+b\s+cycle\s*$/i.test(line))) continue;
    if (runtime === 'claude' && (/^❯\s*\/model(?: \S+)?$/.test(line) && /^\s*⎿\s*Set model to /i.test(lines[i + 1]) ||
        /^❯\s*\/usage$/.test(line) && /^\s*⎿\s*Settings dialog dismissed\s*$/i.test(lines[i + 1]))) {
      // 旧版定时器留下的完整菜单回执。手动提交另有独立的本地记录。
      const index = manual.indexOf(line.slice(1).trim());
      if (index >= 0) {
        result.push(line);
        manual.splice(index,1);
      }
      i++;
      continue;
    }
    if (/^\s*>_ OpenAI Codex\b/.test(line)) {
      if (/^\s{4,}/.test(lines[i + 1])) i++;
      continue;
    }
    if (/^[\s~·\u2580-\u259f]*Claude Code v\d/.test(line)) {
      while (/^[\s~·]*[\u2580-\u259f]/.test(lines[i + 1])) i++;
      continue;
    }
    if (divider.test(line) || /^[\s\u2800-\u28ff]+$/.test(line) || /^\s*● .* · \/effort$/.test(line)) continue;
    if (/^\s*(Worked for .* • \d\d:|[✻✶✽✢✳·] .* · done \d\d:)/.test(line)) continue;
    if (!line && !result.at(-1)) continue;
    result.push(line);
  }
  if (!result.at(-1)) result.pop();
  return result;
}

function chat_turns(chat, lines) {
  const turns = chat.history.slice();
  let start = 0;
  if (turns.length && chat.before) {
    const sent = turns.at(-1).text.replace(/\s/g, '');
    while (start < lines.length && lines[start] === chat.before[start]) start++;
    for (let i = start; i < lines.length; i++) {
      let echo = lines[i].replace(/^\s*[›❯>]\s*/, '').replace(/\s/g, '');
      if (!echo || !sent.startsWith(echo)) continue;
      let end = i + 1;
      while (end < lines.length && echo.length < sent.length) echo += lines[end++].replace(/\s/g, '');
      if (echo !== sent) continue;
      start = end;
      break;
    }
  }
  let output = [], fence = '';
  function flush() {
    const text = output.join('\n').replace(/^\n+|\n+$/g, '');
    if (text.trim()) turns.push({ role: 'agent', text });
    output = [];
  }
  for (const line of lines.slice(start)) {
    const match = !fence && line.match(/^[›❯]\s+(.+)/);
    if (match && !/^\d+[.)]\s/.test(match[1])) {
      flush();
      turns.push({ role: 'user', text: match[1] });
      continue;
    }
    const text = fence ? line : line.replace(/^\s*[●•]\s+/, '');
    const marker = text.match(/^\s*([\x60~]{3,})/);
    if (marker) fence = fence ? (marker[1].startsWith(fence) ? '' : fence) : marker[1];
    output.push(text);
  }
  flush();
  if (!chat.previous?.length) return turns;
  const previous = chat.previous;
  for (let i = Math.max(0, previous.length - turns.length); i < previous.length; i++) {
    if (previous.slice(i).every((turn, j) =>
      turn.role === turns[j].role && turn.text === turns[j].text)) return previous.slice(0, i).concat(turns);
  }
  return previous.concat(turns);
}

function terminal_menu(lines) {
  const tail = lines.slice(-6);
  const last = tail.findLast(line=>line.trim()) || '';
  // 部分信任菜单没有按键说明。要求尾部连续选项且有选中标记，单独的编号提问仍能发送。
  let count = 0, selected = false;
  for (let i=lines.length-1; i>=0; i--) {
    if (!lines[i].trim()) continue;
    const option = lines[i].match(/^\s*([›❯]?)\s*\d+[.)]\s+\S/);
    if (!option) break;
    selected ||= !!option[1];
    if (++count>=2 && selected) return true;
  }
  return /[[(]\s*y(?:es)?\s*\/\s*n(?:o)?\s*[\])]\s*[:：]?\s*$|(?:trust (?:this|the)|是否信任).*[?？]|(?:sign in|log in|登录).*(?:continue|继续)/i.test(last) ||
    tail.some(line=>/\bEnter\b.*\bEsc\b|\bEsc\b.*\bEnter\b|\bEnter to confirm\b/i.test(line));
}

function apply_record(screen, data) {
  if (screen !== active_screen) return;
  const chat = screen.queue.chat;
  const changed = chat.sid && data.sid && chat.sid !== data.sid;
  if (data.detached || changed) {
    // 已排队的分块和提交键也必须失效。保留同一原生会话暂时失联前的草稿。
    screen.queue.generation++;
    if (chat.sid) chat.held = {sid:chat.sid,draft:chat.draft,attachments:chat.attachments,sent:chat.sent};
    chat.draft = $('compose').value = '';
    chat.attachments = [];
    chat.sent = [];
    chat.preferences = Object.create(null);
    chat.model = '';
    chat.wanted_model = null;
    chat.waiting = false;
    screen.control_prompt = undefined;
    screen.question = screen.panel = null;
    $('model-panel').hidden = $('suggestions').hidden = true;
    $('quota').textContent = '';
    $('model-name').textContent = '选择模型';
    show_attachments(screen);
    clear_saved_draft(screen.id);
    syncList($('transcript'), []);
    chat.sid = '';
    chat.more = chat.loading_more = false;
    chat.fallback = null;
    chat.records = chat.displayed = chat.previous = null;
    chat.history = [];
    chat.pending = [];
    chat.outbox = [];
    chat.usage = null;
    chat.quota = '';
    chat.version = '';
    chat.reported_busy = false;
    chat.manual = [];
  }
  if (data.detached || changed) chat.detached = true;
  if (data.sid) {
    chat.sid = data.sid;
    if (data.status === 'ready' && data.turns) {
      if (chat.held?.sid === data.sid) {
        Object.assign(chat,chat.held);
        $('compose').value = chat.draft;
        show_attachments(screen);
        save_draft(screen);
      }
      chat.held = null;
      chat.detached = false;
    }
  }
  chat.reason = data.reason;
  chat.source = data.status;
  if (data.status === 'ready') {
    chat.version = data.version;
    chat.more = data.more;
    if (data.usage) chat.usage = data.usage;
    if (data.turns) {
      const prior = chat.records || [];
      const seen = new Set(prior.map(t => t.id));
      const pending = chat.pending;
      const latest = prior.at(-1)?.id;
      const after = latest ? data.turns.findLastIndex(t=>t.id===latest) : -1;
      for (const turn of data.turns.slice(after + 1)) {
        if (turn.role !== 'user' || seen.has(turn.id)) continue;
        const i = pending.findIndex(t => t.text.trim() === turn.text.trim());
        if (i >= 0) pending.splice(i, 1);
      }
      chat.records = data.turns;
      if (chat.usage?.model && data.turns.some(t=>t.state==='model_rerouted')) chat.model = chat.usage.model;
    }
  }
  chat.reported_busy = data.busy;
  if (!chat.raw) render_chat(screen);
}

// 同一终端仅有一个进行中的读请求。切换标签和换代后迟到的结果不再生效。
async function poll_record(screen) {
  const chat = screen.queue.chat;
  if (active_screen !== screen || screen.independent || screen.reading_record) return;
  clearTimeout(screen.record_timer);
  screen.reading_record = true;
  try {
    if (!document.hidden && !screen.retiring && !chat.raw && !screen.locked && !chat.preview_only) {
      const limit = chat.limit || 200;
      const result = await terminal_request(screen, 'transcript', {limit, version: chat.version || ''});
      if (screen === active_screen && !screen.retiring && !screen.locked &&
          limit === chat.limit && !chat.preview_only &&
          (result.detached && !chat.detached || result.turns || result.status !== chat.source || result.busy !== chat.reported_busy ||
           result.reason !== chat.reason || result.sid && result.sid !== chat.sid)) apply_record(screen, result);
    }
  } catch {
    if (screen === active_screen && !screen.retiring && !chat.preview_only) {
      chat.reason = '会话记录暂不可读';
      chat.source = 'unavailable';
      chat.loading_more = false;
      update_actions(screen);
    }
  } finally {
    screen.reading_record = false;
    if (active_screen === screen && !screen.exited)
      screen.record_timer = setTimeout(() => poll_record(screen), screen.busy ? 400 : 1400);
  }
}

function render_chat(screen) {
  if (screen !== active_screen || screen.queue.chat.raw) return;
  const chat = screen.queue.chat;
  if (!screen.independent) {
    if (chat.detached) {
      screen.busy = screen.menu = false;
      screen.question = null;
      screen.rendered = null;
      syncList($('transcript'), []);
      $('older').hidden = $('latest').hidden = true;
      render_outbox(screen);
      update_composer(screen);
      return;
    }
    // 菜单停留期间也会收到新的忙闲状态。控件刷新前先核实，避免停在旧状态。
    const visible = cli_rows(screen);
    while (visible.length && !visible.at(-1).trim()) visible.pop();
    screen.busy = !screen.exited && (chat.reported_busy ||
      visible.slice(-10).some(row => /\besc (?:to (?:interrupt|stop)|中断|停止)/i.test(row)));
    // 先解析原生菜单，再由 update_composer 按最新的授权状态更新模型控件。
    render_models(screen, true);
    if (screen.panel || screen.controlling) {
      screen.menu = !!screen.panel && !buffer_model_input(screen);
      update_composer(screen);
      return;
    }
    const lines = chat.records ? visible : chat_lines(screen);
    screen.menu = terminal_menu(visible);
    if (screen.runtime === 'codex' && screen.control_prompt === '' && screen.menu &&
        /type to continue/i.test(lines.slice(-10).join(' '))) {
      const cleaned = lines.slice();
      trim_codex_notice(cleaned);
      screen.menu = terminal_menu(cleaned);
    }
    if (!chat.records) chat.fallback = chat_turns(chat, lines);
    screen.question = screen.menu ? terminal_question(screen, visible) : null;
  }
  let turns = chat.records ? (chat.pending?.length ? chat.records.concat(chat.pending) : chat.records) : chat.fallback || [];
  if (screen.retiring && chat.displayed) turns = chat.displayed;
  chat.displayed = turns.slice(-200);
  if (screen.rendered !== turns || chat.loading_more && !chat.records) show_turns(screen, turns);
  update_composer(screen);
}

function schedule_chat(screen) {
  if (screen.chat_timer || screen.queue.chat.raw) return;
  screen.chat_timer = setTimeout(() => {
    screen.chat_timer = null;
    render_chat(screen);
  }, 80);
}

// 自动操作模型菜单时，输入只进入本地队列，不能把文字发给原生菜单。
function buffer_model_input(screen) {
  return !screen.independent && screen.queue.chat.wanted_model?.applying &&
    (screen.controlling || !!screen.panel?.options);
}

function update_composer(screen) {
  if (screen !== active_screen) return;
  const chat = screen.queue.chat;
  const input = $('compose');
  const reason = screen.independent ? terminal_handoff_reason(screen) : '';
  $('show-terminal').disabled = !!reason;
  $('show-terminal').title = reason || (screen.independent ? '在原生终端恢复当前会话' : '');
  update_model_controls(screen);
  const buffering = buffer_model_input(screen);
  input.disabled = (!screen.writable && !screen.launch && !chat.connecting) || screen.locked ||
    !!chat.detached || !!screen.menu || (!!screen.controlling && !buffering);
  input.readOnly = !!chat.sending;
  if (chat.quote && input.value.slice(chat.quote.start,chat.quote.start+chat.quote.value.length)!==chat.quote.value)
    chat.quote = null;
  $('undo-quote').hidden = !chat.quote;
  $('composer').setAttribute('aria-busy', String(!!chat.sending));
  input.placeholder = screen.exited ? '进程已退出' : screen.menu ? '请先完成当前选择' :
    screen.control_prompt && !buffering ? '请到终端处理 ' + screen.control_prompt :
    input.disabled ? '当前会话只读' : '给 ' + runtimes[screen.runtime] + ' 发送消息…';
  $('send').disabled = input.disabled || !!screen.launch?.error || (!!screen.control_prompt && !buffering) || chat.sending ||
    (!input.value.trim() && !chat.attachments?.length);
  update_actions(screen);
}

function resize_composer() {
  const input = $('compose');
  input.style.height = 'auto';
  input.style.height = input.scrollHeight + 'px';
}

function focus_view(screen) {
  if (screen.queue.chat.raw) screen.term.focus();
  else $('compose').focus({ preventScroll: true });
}

function select_view(raw) {
  const screen = active_screen;
  if (!screen || screen.independent && raw) return;
  const chat = screen.queue.chat;
  if (raw && !chat.raw) remember_position(screen);
  if (!raw && chat.raw) pickup_draft(screen);
  chat.raw = raw;
  $('show-chat').setAttribute('aria-pressed', String(!raw));
  $('show-terminal').setAttribute('aria-pressed', String(raw));
  $('screen').inert = !raw;
  if (!screen.independent && typeof terminal_view_changed === 'function') terminal_view_changed(screen, raw);
  $('chat').hidden = raw;
  if (!raw) {
    resize_composer();
    render_chat(screen);
    restore_position(screen);
    if (!screen.independent) poll_record(screen);
  }
  if (!$('dialog').open) focus_view(screen);
}

function init_chat(screen) {
  const chat = screen.queue.chat ??= {draft: '', history: [], raw: false, sending: false};
  screen.project = project_id;
  $('views').hidden = false;
  init_composer(screen);
  $('recipient').className = screen.runtime;
  $('recipient').replaceChildren(icon(screen.runtime), runtimes[screen.runtime]);
  select_view(chat.raw);
}

function leave_chat(screen) {
  clearTimeout(screen.record_timer);
  clearTimeout(screen.chat_timer);
  if (!screen.queue.chat.raw) remember_position(screen);
  $('chat-search').hidden = $('model-panel').hidden = $('request-card').hidden = $('suggestions').hidden = true;
  $('chat-query').value = '';
  $('request-card').replaceChildren();
  delete $('request-card').dataset.key;
  $('attachments').replaceChildren();
  $('pending-list').replaceChildren();
}

function retire_chat(queue, item) {
  const chat = queue.chat;
  if (!item) clear_saved_draft(queue.id);
  if (!item || !chat.outbox?.length) return;
  chat.draft = [chat.draft, ...chat.outbox.map(item=>typeof item==='string' ? item : item.text)].filter(Boolean).join('\n\n');
  chat.attachments.push(...chat.outbox.flatMap(item=>item.attachments || []));
  chat.outbox = [];
  if (active_screen?.queue === queue) {
    $('compose').value = chat.draft;
    render_outbox(active_screen);
    save_draft(active_screen);
  }
  toast('会话已切换，排队消息未发送，已放回草稿');
}

async function confirm_paste(screen, text) {
  const chat = screen.queue.chat;
  const sid = chat.sid;
  const safe = () => !chat.detached && (!sid || sid===chat.sid) && !screen.menu && !screen.locked;
  if (!safe()) return false;
  if (screen.runtime !== 'codex' || !screen.term.modes.bracketedPasteMode) return true;
  const expected = text.replace(/\s/g, '');
  const deadline = performance.now() + 20000;
  const echoed = () => {
    const rows = cli_rows(screen);
    while (rows.length && !rows.at(-1).trim()) rows.pop();
    if (terminal_menu(rows)) return false;
    const prompt = rows.findLastIndex(line => /^\s*›/.test(line));
    if (prompt<0) return false;
    if (/^\s*›\s*\d+[.)]\s/.test(rows[prompt]) &&
        !expected.startsWith(rows[prompt].trimStart().slice(1).replace(/\s/g,''))) return false;
    const echo = rows.slice(prompt).join('').replace(/\s/g, '').slice(1);
    return echo.startsWith(expected) || /^\[Pasted(?:Content|text)/i.test(echo);
  };
  while (screen === active_screen && screen.writable && safe() && performance.now() < deadline) {
    if (echoed()) {
      await new Promise(resolve => setTimeout(resolve, 220));
      return screen===active_screen && screen.writable && safe() && echoed();
    }
    await new Promise(resolve => setTimeout(resolve, 80));
  }
  toast('未确认 Codex 回显，请切到原终端检查输入后再提交');
  return false;
}

function chat_input(runtime, text, paste) {
  if (!paste) return text;
  if (runtime === 'codex') return text.replace(/\n/g, CODEX_NEWLINE);
  // dsh 首页是单行编辑框。先用 Shift+Enter 进入会话，再粘贴后续行。
  if (runtime === 'dsh') text = text.replace('\n', '\x1b[201~\x1b[13;2u\x1b[200~');
  return '\x1b[200~' + text.replace(/\n/g, '\r') + '\x1b[201~';
}

async function submit_chat(steer = false) {
  const screen = active_screen;
  if (!screen || screen.launch?.error || (!screen.writable && !screen.launch && !screen.queue.chat.connecting) ||
      screen.locked || screen.menu || screen.queue.chat.raw) return;
  const chat = screen.queue.chat;
  const buffering = buffer_model_input(screen);
  if ((screen.controlling && !buffering) || (steer && chat.wanted_model)) return;
  if (screen.control_prompt && !buffering) return toast('请先完成或取消终端中的 ' + screen.control_prompt);
  if (chat.sending || chat.detached) return;
  const text = composed_text(chat);
  const typed = $('compose').value;
  const images = chat.attachments.filter(a => a.mime);
  if (!text.trim() && !images.length) return;
  if (/[\x00-\x08\x0b-\x1f\x7f]/.test(text)) return toast('消息包含终端控制字符，请移除后发送');
  if (images.length && !screen.native?.capabilities.images) return toast('当前模式不能发送图片，请移除后重试或改用支持图片的独立对话');
  if ((!screen.writable || chat.startup || chat.wanted_model || screen.busy) && !steer) {
    if (images.length) return toast('任务结束后再发送图片');
    chat.outbox.push({text:typed,attachments:chat.attachments,early:!screen.writable || !!chat.startup || !!chat.wanted_model});
    reset_composer(screen);
    render_outbox(screen);
    return;
  }
  if (steer && !screen.native?.capabilities.steer) return;
  chat.sending = true;
  update_composer(screen);
  try {
    if (screen.independent) {
      await send_independent(screen, text, images, steer);
    } else {
      const paste = screen.term.modes.bracketedPasteMode;
      if (!paste && /[\n\t]/.test(text)) return toast('当前 CLI 未启用多行粘贴，请在终端确认输入状态');
      if (draft_in_terminal(screen)) return toast('终端中还有未提交的草稿，请先到终端处理');
      if (paste && screen.runtime === 'claude' && /^[!/]/.test(text) && screen.control_prompt !== '') {
        return toast('无法确认 Claude 输入模式，请到终端执行命令');
      }
      const prior = chat.records;
      const before = chat.records ? [] : chat_lines(screen);
      const data = chat_input(screen.runtime, text, paste);
      const sent = await queue_input(screen.queue, data, () => confirm_paste(screen, text));
      if (!sent) return toast('尚未确认提交，请核对终端，原草稿已保留');
      const echoed = chat.records !== prior && chat.records?.some(t=>t.role === 'user' &&
        t.text.trim()===text.trim() && !prior?.some(old=>old.id===t.id));
      if (!echoed) {
        chat.pending.push({id:crypto.randomUUID(), role:'user', text});
        chat.pending = chat.pending.slice(-200);
      }
      if (!chat.records) {
        chat.history = chat_turns(chat, before).slice(-199);
        chat.previous = null;
        chat.history.push({ role:'user', text });
        chat.before = before;
      }
      chat.waiting = true;
    }
    if (typed) chat.sent = [typed, ...chat.sent].slice(0, 40);
    reset_composer(screen);
    if (active_screen?.queue !== screen.queue) return;
    render_chat(active_screen);
    $('transcript').scrollTop = $('transcript').scrollHeight;
    if (document.activeElement === $('send')) focus_view(active_screen);
  } finally {
    chat.sending = false;
    if (active_screen?.queue === screen.queue) update_composer(active_screen);
  }
}

$('show-chat').onclick = () => select_view(false);
$('show-terminal').onclick = () => {
  if (active_screen?.independent) return handoff_terminal(active_screen);
  select_view(true);
};
$('composer').onsubmit = event => {
  event.preventDefault();
  run_action(() => submit_chat());
};
