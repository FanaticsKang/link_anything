'use strict';

// 每个页面使用不同的输入租约。切换标签只销毁本地渲染器，进程和回放缓存归 UI 服务。
const client_id = crypto.randomUUID();
let active_screen = null;

async function api(path, body) {
  const res = await post('/api/' + path, body);
  if (!res.ok) throw new Error(res.data?.error || (res.status === 403 ? '请从本机托盘重新打开工作台' : '无法连接本机服务'));
  return res.data;
}

function close_screen() {
  if (!active_screen) return;
  active_screen.writable = false;
  active_screen.observer.disconnect();
  active_screen.term.dispose();
  active_screen = null;
  $('screen').replaceChildren();
}

function freeze_screen() {
  if (!active_screen) return;
  active_screen.generation++;
  active_screen.writable = false;
  active_screen.term.options.disableStdin = true;
}

function terminal_request(screen, action, params) {
  return api('terminal/' + action, { terminal_id: screen.id, client_id, ...params });
}

function fit_terminal(screen, force = false) {
  if (screen !== active_screen || !$('screen').clientWidth) return;
  screen.fit.fit();
  const { cols, rows } = screen.term;
  if (!screen.writable || (!force && screen.size === cols + '/' + rows)) return;
  screen.size = cols + '/' + rows;
  terminal_request(screen, 'resize', { cols, rows }).catch(() => { screen.size = ''; });
}

async function send_keys(screen, value, generation) {
  const chars = Array.from(value);
  for (let start = 0; start < chars.length; start += 1024) {
    if (screen !== active_screen || !screen.writable || generation !== screen.generation) return;
    const params = { data: chars.slice(start, start + 1024).join(''), seq: screen.seq + 1 };
    // 重试沿用同一序号。若服务端已接收但应答丢失，重试不会重复打字。
    let result;
    try {
      result = await terminal_request(screen, 'input', params);
    } catch (error) {
      if (screen !== active_screen || !screen.writable || generation !== screen.generation) return;
      result = await terminal_request(screen, 'input', params);
    }
    screen.seq = Math.max(screen.seq, result.seq);
  }
}

async function read_output(screen) {
  let after = 0;
  const term = screen.term;
  while (active_screen === screen) {
    try {
      const res = await terminal_request(screen, 'read', { after });
      if (active_screen !== screen) return;
      if (res.gap) {
        term.reset();
        screen.truncated = true;
      }
      if (res.data) await new Promise(done => term.write(res.data, done));
      if (active_screen !== screen) return;
      after = res.next;
      const writable = res.writable && !screen.locked;
      if (screen.writable && !writable) freeze_screen();
      screen.seq = Math.max(screen.seq, res.seq);
      const redraw = writable && (!screen.writable || res.gap);
      screen.writable = writable;
      term.options.disableStdin = !writable;
      const status = res.exited ? '进程已退出' : screen.locked ? '共享期间只读' :
        writable ? '可输入' : '另一页面正在操作 · 只读';
      setText($('foot'), status + (screen.truncated ? '  ·  历史输出已截断' : ''));
      if (res.exited) return;
      if (redraw) {
        fit_terminal(screen, true);
        if (!$('dialog').open && document.activeElement === document.body) term.focus();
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
  if (active_screen?.id === item.terminal_id) {
    if (locked && !active_screen.locked) freeze_screen();
    active_screen.locked = locked;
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
  const screen = { id: item.terminal_id, term, fit, locked, writable: false, seq: 0, generation: 0 };
  active_screen = screen;
  term.open($('screen'));
  screen.observer = new ResizeObserver(() => fit_terminal(screen));
  screen.observer.observe($('screen'));
  fit_terminal(screen);
  let writes = Promise.resolve();
  term.onData(data => {
    if (!screen.writable || screen.locked) return;
    const generation = screen.generation;
    writes = writes.then(() => send_keys(screen, data, generation)).catch(error => {
      if (active_screen !== screen) return;
      freeze_screen();
      toast(error.message);
    });
  });
  setText($('foot'), '连接本机终端…');
  read_output(screen);
}
