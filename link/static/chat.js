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

// 对话只读取当前终端已经渲染的文字。光标移动、清屏和颜色序列均由 xterm 处理。
function chat_lines({ term, runtime, control_prompt }) {
  const buffer = term.buffer.active;
  const lines = [];
  for (let i = 0; i < buffer.length; i++) {
    const line = buffer.getLine(i);
    const text = line.translateToString(true).trimEnd();
    if (line.isWrapped && lines.length) lines[lines.length - 1] += text;
    else lines.push(text);
  }
  // 去掉 CLI 自带的编辑区，防止草稿和占位文字进入对话记录。
  if (runtime === 'dsh') {
    const box = lines.findLastIndex((line, i) => /^\s*╭─+╮$/.test(line) && /^\s*[│⌸]\s*❯/.test(lines[i + 1]));
    if (box >= 0) {
      lines.length = box;
      if (lines.some(line => /^\s*███[▀▄█ ]+$/.test(line))) {
        const first = lines.findIndex(line => /^\s*[❯●]\s/.test(line));
        if (first < 0) return [];
        lines.splice(0, first);
      }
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
      // 斜杠命令的补全列表和输入行属于同一编辑区，不能显示成两条对话。
      const suggestion = lines.findLastIndex((line, i) =>
        i < prompt && i >= prompt - 6 && line.startsWith('› ' + control_prompt + '  '));
      lines.length = suggestion < 0 ? prompt : suggestion;
    } else if (bordered || codex || /^› Ask Codex to do anything$/.test(lines[prompt])) {
      lines.length = prompt;
      if (runtime === 'codex' && control_prompt === '') trim_codex_notice(lines);
    }
  }
  const result = [];
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    // Claude 的模型选择器会回显内部命令。保留切换结果，不产生一条虚假的用户消息。
    if (runtime === 'claude' && /^❯\s*\/model$/.test(line) && /^\s*⎿\s*Set model to /i.test(lines[i + 1])) continue;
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

// 发送前保留已经读到的轮次，避免全屏 CLI 重绘时抹掉前几轮。回显只显示一次。
function chat_turns(chat, lines) {
  const turns = chat.history.slice();
  let start = 0;
  if (turns.length) {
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
  let output = [];
  function flush() {
    const text = output.join('\n').trim();
    if (text) turns.push({ role: 'agent', text });
    output = [];
  }
  for (const line of lines.slice(start)) {
    const match = line.match(/^[›❯]\s+(.+)/);
    if (match && !/^\d+[.)]\s/.test(match[1])) {
      flush();
      turns.push({ role: 'user', text: match[1] });
      continue;
    }
    output.push(line.replace(/^\s*[●•]\s+/, ''));
  }
  flush();
  if (chat.previous?.length) {
    // 恢复后的 CLI 可能回放历史。只拼接尚未显示的部分，不把旧对话写回终端。
    const previous = chat.previous;
    for (let i = 0; i < previous.length; i++) {
      if (previous.length - i > turns.length) continue;
      if (previous.slice(i).every((turn, j) =>
        turn.role === turns[j].role && turn.text === turns[j].text)) {
        return previous.concat(turns.slice(previous.length - i));
      }
    }
    return previous.concat(turns);
  }
  return turns;
}

function terminal_menu(lines) {
  return lines.slice(-4).some(line => /\bEnter\b.*\bEsc\b|\bEsc\b.*\bEnter\b|\bEnter to confirm\b/i.test(line));
}

function render_chat(screen) {
  if (screen !== active_screen || screen.queue.chat.raw) return;
  render_models(screen);
  if (screen.panel || screen.controlling) {
    screen.menu = !!screen.panel;
    update_composer(screen);
    return;
  }
  const log = $('transcript');
  const pinned = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  const lines = chat_lines(screen);
  screen.menu = terminal_menu(lines);
  update_composer(screen);
  const chat = screen.queue.chat;
  // 等待期间继续显示回答，只有正在退出的旧进程可能清屏，此时保留最后展示的内容。
  const turns = screen.retiring && chat.displayed ? chat.displayed : chat_turns(chat, lines);
  chat.displayed = turns.slice(-200);
  const runtime = screen.runtime;
  const rows = turns.map(({ role, text }, index) => [index, role + text, () => {
    const row = el('div', 'chat-row chat-' + role);
    if (role === 'agent') {
      const sender = el('div', 'sender ' + runtime, runtimes[runtime]);
      sender.prepend(icon(runtime));
      row.append(sender);
    }
    row.append(el('div', 'message-body', text));
    return row;
  }]);
  if (!turns.length) rows.push(['intro', runtime, () => {
    const intro = el('div', 'chat-intro ' + runtime);
    intro.append(icon(runtime), el('h2', '', runtimes[runtime]), el('p', '', '在下方输入任务。需要授权或选择选项时，请切换到终端。'));
    return intro;
  }]);
  syncList(log, rows);
  if (pinned) log.scrollTop = log.scrollHeight;
}

function schedule_chat(screen) {
  if (screen.chat_timer || screen.queue.chat.raw) return;
  screen.chat_timer = setTimeout(() => {
    screen.chat_timer = null;
    render_chat(screen);
  }, 80);
}

function update_composer(screen) {
  const chat = screen.queue.chat;
  const input = $('compose');
  update_model_controls(screen);
  // 自动查询占用原生输入时，仍可在对话框中编辑草稿，等查询结束再提交。
  const blocking = screen.controlling && screen.controlling !== 'quota';
  input.disabled = !screen.writable || screen.locked || screen.menu || !!blocking;
  input.readOnly = chat.sending;
  $('composer').setAttribute('aria-busy', String(chat.sending));
  input.placeholder = blocking ? '正在等待 CLI 响应…' : screen.panel ? '请先完成上方操作' :
    screen.menu ? '请切到终端完成选择' :
    screen.control_prompt === '/model' ? '请点击下方模型按钮继续，或在终端取消命令' :
    screen.control_prompt ? '请切到终端完成或取消 ' + screen.control_prompt :
    input.disabled ? '当前会话只读' : '给 ' + runtimes[screen.runtime] + ' 发送消息…';
  $('send').disabled = input.disabled || !!screen.controlling || !!screen.control_prompt || chat.sending || !input.value.trim();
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
  if (!screen) return;
  screen.queue.chat.raw = raw;
  $('show-chat').setAttribute('aria-pressed', String(!raw));
  $('show-terminal').setAttribute('aria-pressed', String(raw));
  $('screen').inert = !raw;
  $('chat').hidden = raw;
  if (!raw) {
    resize_composer();
    render_chat(screen);
  }
  if (!$('dialog').open) focus_view(screen);
}

function init_chat(screen) {
  // 状态跟随现有终端队列，关闭进程时一并释放，不把对话和草稿写进浏览器存储。
  const chat = screen.queue.chat ??= { draft: '', history: [], raw: false, sending: false };
  $('compose').value = chat.draft;
  $('recipient').className = screen.runtime;
  $('recipient').replaceChildren(icon(screen.runtime), runtimes[screen.runtime]);
  update_composer(screen);
  select_view(chat.raw);
}

// Windows 上 Codex 会把紧挨批量输入的回车当作换行。等输入行回显完成后才提交。
async function confirm_paste(screen, text) {
  if (screen.runtime !== 'codex' || !screen.term.modes.bracketedPasteMode) return true;
  const expected = text.replace(/\s/g, '');
  const deadline = performance.now() + 20000;
  while (screen === active_screen && screen.writable && performance.now() < deadline) {
    const buffer = screen.term.buffer.active;
    const rows = [];
    for (let i = buffer.baseY; i < buffer.length; i++) rows.push(buffer.getLine(i).translateToString(true));
    const prompt = rows.findLastIndex(line => /^\s*›/.test(line));
    const echo = rows.slice(Math.max(0, prompt)).join('').replace(/\s/g, '');
    if (echo.includes(expected) || /\[Pasted(?:Content|text)/i.test(echo)) {
      await new Promise(resolve => setTimeout(resolve, 220));
      return true;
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

async function submit_chat() {
  const screen = active_screen;
  if (!screen?.writable || screen.locked || screen.menu || screen.controlling || screen.queue.chat.raw) return;
  if (screen.control_prompt) return toast('请先完成或取消终端中的 ' + screen.control_prompt);
  const chat = screen.queue.chat;
  const text = $('compose').value;
  if (chat.sending || !text.trim()) return;
  if (/[\x00-\x08\x0b-\x1f\x7f]/.test(text)) return toast('消息包含终端控制字符，请移除后发送');
  const paste = screen.term.modes.bracketedPasteMode;
  if (!paste && /[\n\t]/.test(text)) return toast('当前 CLI 未启用多行粘贴，请在终端确认输入状态');
  const data = chat_input(screen.runtime, text, paste);
  const before = chat_lines(screen);
  chat.sending = true;
  update_composer(screen);
  try {
    if (!await queue_input(screen.queue, data, () => confirm_paste(screen, text))) return;
    chat.history = chat_turns(chat, before).slice(-199);
    chat.previous = null;
    chat.history.push({ role: 'user', text });
    chat.before = before;
    chat.draft = '';
    if (active_screen?.queue !== screen.queue) return;
    $('compose').value = '';
    resize_composer();
    render_chat(active_screen);
    $('transcript').scrollTop = $('transcript').scrollHeight;
    if (document.activeElement === $('send')) focus_view(active_screen);
  } finally {
    chat.sending = false;
    if (active_screen?.queue === screen.queue) update_composer(active_screen);
  }
}

$('show-chat').onclick = () => select_view(false);
$('show-terminal').onclick = () => select_view(true);
$('compose').oninput = () => {
  active_screen.queue.chat.draft = $('compose').value;
  resize_composer();
  update_composer(active_screen);
};
$('compose').onkeydown = event => {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  $('composer').requestSubmit();
};
$('composer').onsubmit = event => {
  event.preventDefault();
  run_action(submit_chat);
};
