'use strict';

// 每个页面使用不同的输入租约。切换标签只销毁本地渲染器，进程和回放缓存归 UI 服务。
const client_id = crypto.randomUUID();
// 一个终端共用一个写入队列。切换并重新打开标签时，已接收的粘贴仍按原顺序提交。
const input_queues = new Map();
let active_screen = null;

// 前台页面等待输入权时，通知同一工作台的后台页面暂停续租。输入权仍由服务端独占分配。
const input_requests = new BroadcastChannel('link-terminal-input');
input_requests.onmessage = ({ data }) => {
  if (!active_screen || active_screen.id !== data || document.hasFocus()) return;
  // 前台每次只读轮询都会再次通知。前台关闭或获得输入权后，后台自动恢复读取。
  active_screen.yield_until = performance.now() + 3000;
};

const WORKSPACE_CONNECTION_HINT = '本机工作台连接已断开，请点击 Windows 托盘中的 Link 图标重新打开';

async function api(path, body) {
  const res = await post('/api/' + path, body);
  if (res.ok) return res.data;
  if (res.data?.error) throw new Error(res.data.error);
  if (!res.status || res.status === 403) throw new Error(WORKSPACE_CONNECTION_HINT);
  if (res.status === 404) throw new Error('本机服务版本与页面不一致，请退出 Link 托盘并重新启动当前版本');
  throw new Error('本机服务请求失败（HTTP ' + res.status + '）');
}

function close_screen() {
  if (!active_screen) return;
  clearTimeout(active_screen.chat_timer);
  $('chat').hidden = true;
  $('compose').value = '';
  clearList($('transcript'));
  active_screen.writable = false;
  active_screen.observer.disconnect();
  active_screen.term.dispose();
  active_screen = null;
  $('screen').replaceChildren();
}

function freeze_screen(queue = active_screen?.queue) {
  if (!queue) return;
  queue.generation++;
  queue.writable = false;
  if (active_screen?.queue === queue) {
    active_screen.writable = false;
    active_screen.term.options.disableStdin = true;
    update_composer(active_screen);
  }
}

function sync_queues(terminals) {
  for (const [id, queue] of input_queues) {
    const item = terminals.find(t => t.terminal_id === id);
    if (!item || item.exited || item.read_only || item.switching) freeze_screen(queue);
    if (!item) {
      input_queues.delete(id);
      continue;
    }
    if (item.generation === queue.process_generation) {
      // dsh 原地切换时进程和模型名都可能不变，余额仍须按新供应商重新查询。
      const provider = item.selection?.provider;
      if (item.runtime === 'dsh' && provider && provider !== queue.provider) {
        queue.provider = provider;
        queue.chat.quota = '';
        queue.chat.quota_due = undefined;
        if (active_screen?.queue === queue) setText($('quota'), '余额待查询');
      }
      continue;
    }
    // 进程替换后旧队列只可结束，迟到的响应不能更新新进程的序号或草稿。
    freeze_screen(queue);
    if (active_screen?.queue === queue) close_screen();
    const { draft, raw, displayed, previous, history } = queue.chat;
    input_queues.set(id, new_queue(item, { draft, raw, sending: false, history: [],
      previous: displayed || previous || history }));
  }
}

function new_queue(item, chat) {
  return { id: item.terminal_id, seq: item.seq, generation: 0, process_generation: item.generation,
    writable: false, writes: Promise.resolve(), provider: item.selection?.provider, chat };
}

function terminal_request(screen, action, params) {
  const generation = (screen.queue || screen).process_generation;
  return api('terminal/' + action, { terminal_id: screen.id, client_id, generation, ...params });
}

function fit_terminal(screen, force = false) {
  if (screen !== active_screen || !$('screen').clientWidth) return;
  screen.fit.fit();
  const { cols, rows } = screen.term;
  if (!screen.writable || (!force && screen.size === cols + '/' + rows)) return;
  screen.size = cols + '/' + rows;
  terminal_request(screen, 'resize', { cols, rows }).catch(() => { screen.size = ''; });
}

async function send_keys(queue, value, generation) {
  const chars = Array.from(value);
  for (let start = 0; start < chars.length; start += 1024) {
    if (!queue.writable || generation !== queue.generation) return;
    const params = { data: chars.slice(start, start + 1024).join(''), seq: queue.seq + 1 };
    // 重试沿用同一序号。若服务端已接收但应答丢失，重试不会重复打字。
    let result;
    try {
      result = await terminal_request(queue, 'input', params);
    } catch (error) {
      if (!queue.writable || generation !== queue.generation) return;
      result = await terminal_request(queue, 'input', params);
    }
    queue.seq = Math.max(queue.seq, result.seq);
  }
  return true;
}

// 两种视图共用写队列。粘贴与提交之间不允许插入其他键，切换标签后仍写入原进程。
function queue_input(queue, data, submit) {
  const generation = queue.generation;
  const write = queue.writes.then(async () => {
    if (!await send_keys(queue, data, generation)) return false;
    if (!submit) return true;
    if (!await submit()) return false;
    return send_keys(queue, '\r', generation);
  });
  queue.writes = write.catch(error => {
    freeze_screen(queue);
    toast(error.message);
  });
  return write;
}

function replacing_process(runtime, state) {
  return runtime !== 'dsh' && ['switching', 'restoring', 'recovery_failed'].includes(state);
}

async function read_output(screen) {
  let after = 0;
  const term = screen.term;
  while (active_screen === screen) {
    try {
      // 每次读取都会续租。先等当前粘贴、对话或菜单操作结束，避免在提交中途交接。
      if (screen.yield_until > performance.now() && !document.hasFocus() &&
          !screen.controlling && !screen.queue.chat.sending && !screen.locked) {
        const writes = screen.queue.writes;
        await writes;
        if (screen !== active_screen || writes !== screen.queue.writes || document.hasFocus()) continue;
        if (screen.queue.writable) freeze_screen(screen.queue);
        setText($('foot'), '已暂停输入，另一页面正在操作');
        await new Promise(resolve => setTimeout(resolve, 500));
        continue;
      }
      const res = await terminal_request(screen, 'read', { after });
      if (active_screen !== screen || res.generation !== screen.queue.process_generation) return;
      const retiring = screen.retiring;
      screen.retiring = replacing_process(screen.runtime, res.switch_state);
      if (res.gap) {
        term.reset();
        screen.truncated = true;
      }
      if (res.data) await new Promise(done => term.write(res.data, done));
      if (active_screen !== screen) return;
      if (res.data || res.gap || retiring !== screen.retiring) schedule_chat(screen);
      after = res.next;
      const writable = res.writable && !screen.locked;
      if (screen.queue.writable && !writable) freeze_screen();
      screen.queue.seq = Math.max(screen.queue.seq, res.seq);
      screen.queue.writable = writable;
      const redraw = writable && (!screen.writable || res.gap);
      screen.writable = writable;
      term.options.disableStdin = !writable;
      const waiting = !writable && !screen.locked && !screen.retiring && !res.exited && document.hasFocus();
      if (waiting) input_requests.postMessage(screen.id);
      const status = res.exited ? '进程已退出' : screen.progress || (screen.locked ? '共享期间只读' :
        writable ? '可输入' : waiting ? '正在等待另一页面释放输入权…' : '另一页面正在操作 · 只读');
      setText($('foot'), status + (screen.truncated ? '  ·  历史输出已截断' : ''));
      update_composer(screen);
      if (res.exited) return;
      if (redraw) {
        fit_terminal(screen, true);
        if (!$('dialog').open && document.activeElement === document.body) focus_view(screen);
      }
    } catch (error) {
      if (active_screen !== screen) return;
      freeze_screen();
      setText($('foot'), error.message + ' · 正在重连');
      await new Promise(resolve => setTimeout(resolve, 1200));
    }
  }
}

function show_terminal(item, locked) {
  const progress = item.switching ? item.switch_message : '';
  if (active_screen?.id === item.terminal_id) {
    if (locked && !active_screen.locked) freeze_screen();
    active_screen.locked = locked;
    active_screen.progress = progress;
    update_composer(active_screen);
    return;
  }
  close_screen();
  const term = new Terminal({
    fontFamily: 'Cascadia Mono, Consolas, Microsoft YaHei UI, monospace', fontSize: 14, lineHeight: 1.18,
    theme: { background: '#101316', foreground: '#dde5e9', cursor: '#abe3c1', selectionBackground: '#354950' },
    cursorBlink: true, scrollback: 6000, disableStdin: true, allowProposedApi: false,
  });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  // 忽略终端输出携带的超链接、剪贴板和通知指令。
  for (const code of [8, 9, 52, 777]) term.parser.registerOscHandler(code, () => true);
  const id = item.terminal_id;
  if (!input_queues.has(id)) input_queues.set(id, new_queue(item));
  const queue = input_queues.get(id);
  const screen = { id, term, fit, locked, progress, writable: false, queue, runtime: item.runtime,
    retiring: replacing_process(item.runtime, item.switch_state) };
  active_screen = screen;
  term.open($('screen'));
  init_chat(screen);
  screen.observer = new ResizeObserver(() => fit_terminal(screen));
  screen.observer.observe($('screen'));
  fit_terminal(screen);
  term.onData(data => {
    if (!screen.writable || screen.locked) return;
    queue_input(queue, data);
  });
  setText($('foot'), '连接本机终端…');
  read_output(screen);
}

function displayed_dsh_resume_id(terminal_id) {
  if (active_screen?.id !== terminal_id) return '';
  // ConPTY 的原始输出可能在命令之后还有光标或窗口标题控制序列。
  // 从 xterm 已渲染的行读取退出提示，并拼回窄窗口中的自动折行。
  const buffer = active_screen.term.buffer.active;
  const lines = [];
  const end = buffer.baseY + buffer.cursorY;
  for (let index = Math.max(0, end - 12); index <= end; index++) {
    const line = buffer.getLine(index);
    if (!line) continue;
    const text = line.translateToString(!buffer.getLine(index + 1)?.isWrapped);
    if (line.isWrapped && lines.length) lines[lines.length - 1] += text;
    else lines.push(text);
  }
  const match = lines.join('\n').trimEnd().match(
    /(?:^|\n)Resume with the command below:\s*\n\s*(?:dsh-tui|dsh tui) --resume ([\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12})$/i
  );
  return match?.[1] || '';
}
