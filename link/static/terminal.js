'use strict';

// 工作台只持有当前视图。进程和有界回放归本机服务，已接收的输入按终端与进程代次排队。
const client_id = crypto.randomUUID();
const input_queues = new Map();
let active_screen = null;

const input_requests = new BroadcastChannel('link-terminal-input');
input_requests.onmessage = ({ data }) => {
  if (!active_screen?.term || active_screen.id !== data || document.hasFocus()) return;
  // 前台只读时持续请求交接，停止请求后后台恢复轮询。输入权由服务端独占分配。
  active_screen.yield_until = performance.now() + 3000;
};

const WORKSPACE_CONNECTION_HINT = '本机工作台连接已断开，请点击 Windows 托盘中的 Link 图标重新打开';

async function api(path, body) {
  if (path === 'terminal/input') {
    // 只限制单个输入分块的应答时间。中止等待并不代表服务器没有执行，后续只可沿用原序号。
    let response, data;
    try {
      response = await request('/api/terminal/input', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
        signal: AbortSignal.timeout(20000),
      });
      data = await response.json();
    } catch {
      throw new Error('未确认终端输入是否送达，请先检查原终端');
    }
    if (response.ok && Number.isSafeInteger(data?.seq) && data.seq >= body.seq) return data;
    if (data?.error) throw new Error(data.error);
    throw new Error('未确认终端输入是否送达，请先检查原终端');
  }
  const res = await post('/api/' + path, body);
  if (res.ok) return res.data;
  if (res.data?.error) throw new Error(res.data.error);
  if (!res.status || res.status === 403) throw new Error(WORKSPACE_CONNECTION_HINT);
  if (res.status === 404) throw new Error('本机服务版本与页面不一致，请退出 Link 托盘并重新启动当前版本');
  throw new Error('本机服务请求失败（HTTP ' + res.status + '）');
}

function close_screen() {
  const screen = active_screen;
  if (!screen) return;
  if (screen.independent) return close_independent_screen(screen);
  leave_chat(screen);
  $('chat').hidden = true;
  $('compose').value = '';
  clearList($('transcript'));
  screen.writable = false;
  active_screen = null;
  dispose_terminal_view(screen);
}

function freeze_screen(queue = active_screen?.queue) {
  if (!queue || (active_screen?.independent && active_screen.queue === queue)) return;
  queue.generation++;
  queue.writable = false;
  if (active_screen?.queue !== queue) return;
  active_screen.writable = false;
  active_screen.term.options.disableStdin = true;
  update_composer(active_screen);
}

function new_queue(item, chat) {
  return { id: item.terminal_id, seq: item.seq, generation: 0, process_generation: item.generation,
    writable: false, writes: Promise.resolve(), provider: item.selection?.provider, chat };
}

function sync_queues(terminals) {
  for (const [id, queue] of input_queues) {
    const item = terminals.find(t => t.terminal_id === id);
    if (!item || item.generation !== queue.process_generation) {
      freeze_screen(queue);
      if (active_screen?.queue === queue) close_screen();
      retire_chat(queue, item);
      if (!item) {
        input_queues.delete(id);
        continue;
      }
      const { draft, raw, displayed, previous, history, attachments } = queue.chat;
      input_queues.set(id, new_queue(item, { draft, raw, attachments: attachments?.slice(), sending: false, history: [],
        previous: displayed || previous || history }));
      continue;
    }
    if (item.exited || item.read_only || item.switching) freeze_screen(queue);
    // dsh 原地切换供应商时进程代次可能保持不变。
    const provider = item.selection?.provider;
    const wanted = queue.chat.wanted_model;
    if (item.runtime==='dsh' && wanted?.request && item.request_id===wanted.request && !item.switching) {
      if (item.switch_state==='success' && item.verified && item.selection?.stamp===wanted.stamp &&
          item.selection.model===wanted.model) {
        queue.chat.model = wanted.model;
        queue.chat.wanted_model = null;
      } else model_failed(queue,item.switch_message || 'dsh 未确认所选模型');
    }
    if (item.runtime !== 'dsh' || !provider || provider === queue.provider) continue;
    if (queue.provider && !wanted && queue.chat.outbox?.length) retire_chat(queue, item);
    queue.provider = provider;
    queue.chat.quota = '';
    queue.chat.quota_due = undefined;
    queue.chat.last_panel_quota = undefined;
    queue.chat.usage = null;
    if (active_screen?.queue === queue) setText($('quota'), '余额待查询');
  }
}

function terminal_request(screen, action, params) {
  const generation = (screen.queue || screen).process_generation;
  return api('terminal/' + action, { terminal_id: screen.id, client_id, generation, ...params });
}

async function send_keys(queue, value, generation) {
  const chars = Array.from(value);
  for (let start = 0; start < chars.length; start += 1024) {
    if (!queue.writable || generation !== queue.generation) return false;
    const params = { data: chars.slice(start, start + 1024).join(''), seq: queue.seq + 1 };
    let result;
    try {
      result = await terminal_request(queue, 'input', params);
    } catch (error) {
      if (!queue.writable || generation !== queue.generation) return false;
      // 只重试同一代的同一分块，已接收但应答丢失时由服务端按序号去重。
      result = await terminal_request(queue, 'input', params);
    }
    if (!queue.writable || generation !== queue.generation) return false;
    queue.seq = Math.max(queue.seq, result.seq);
  }
  return true;
}

function queue_input(queue, data, submit) {
  const generation = queue.generation;
  const write = queue.writes.then(async () => {
    if (!queue.writable || generation !== queue.generation) return false;
    // 文件路径也在队内解析，后续回车必须等到整段写入成功。
    const value = typeof data === 'function' ? await data() : data;
    if (!await send_keys(queue, value, generation)) return false;
    if (!submit) return true;
    if (!await submit()) return false;
    return send_keys(queue, '\r', generation);
  });
  queue.writes = write.catch(error => {
    if (generation !== queue.generation) return;
    freeze_screen(queue);
    if (active_screen?.queue === queue) toast(error.message);
  });
  return write;
}

function replacing_process(runtime, state) {
  return runtime !== 'dsh' && ['switching', 'restoring', 'recovery_failed'].includes(state);
}

function terminal_status(screen, res) {
  const waiting = !screen.writable && !screen.locked && !screen.retiring && !res.exited && document.hasFocus();
  if (waiting) input_requests.postMessage(screen.id);
  const status = res.exited ? '进程已退出 · 可复制输出或在上方恢复会话' : screen.progress ||
    (screen.locked ? '共享期间只读' : screen.writable ? '可输入' :
      waiting ? '正在等待另一页面释放输入权…' : '另一页面正在操作 · 只读');
  setText($('foot'), status + (screen.truncated ? '  ·  历史输出已截断' : ''));
  update_composer(screen);
}

async function read_output(screen) {
  let after = 0;
  let recovering = false;
  const queue = screen.queue;
  while (active_screen === screen) {
    try {
      // 每次读取都会续租。等已接收的粘贴与菜单操作结束后再交接。
      if (screen.yield_until > performance.now() && !document.hasFocus() &&
          !screen.controlling && !queue.chat.sending && !screen.locked) {
        const writes = queue.writes;
        await writes;
        if (screen !== active_screen || writes !== queue.writes || document.hasFocus()) continue;
        if (queue.writable) freeze_screen(queue);
        setText($('foot'), '已暂停输入，另一页面正在操作');
        await new Promise(resolve => setTimeout(resolve, 500));
        continue;
      }
      const generation = queue.generation;
      const res = await terminal_request(screen, 'read', { after });
      if (active_screen !== screen) return;
      if (res.generation !== queue.process_generation) {
        freeze_screen(queue);
        return;
      }
      const retiring = screen.retiring;
      screen.retiring = replacing_process(screen.runtime, res.switch_state);
      screen.exited = res.exited;
      const writable = res.writable && !screen.locked && !res.exited && !screen.retiring;
      if (queue.writable && !writable) freeze_screen(queue);
      const redraw = !screen.writable || res.gap;
      try {
        // 每次只交付一批，等 xterm 解析完成才推进游标或拉取下一批。
        await render_terminal_output(screen, res);
      } catch (error) {
        if (screen !== active_screen) return;
        freeze_screen(queue);
        if (recovering || res.exited) {
          setText($('foot'), res.exited ? '进程已退出 · 显示不完整，可在上方恢复会话' :
            '终端显示失败 · 请刷新工作台重新连接原进程');
          return;
        }
        recovering = true;
        setText($('foot'), '正在重建终端显示…');
        dispose_terminal_view(screen);
        open_terminal_view(screen);
        terminal_view_changed(screen, queue.chat.raw);
        after = 0;
        continue;
      }
      if (screen !== active_screen) return;
      recovering = false;
      after = res.next;
      if (res.data || res.gap || res.exited || retiring !== screen.retiring) schedule_chat(screen);
      queue.seq = Math.max(queue.seq, res.seq);
      // 等待读取或重绘期间可能已主动冻结，旧响应不能恢复写权限。
      screen.writable = queue.writable = writable && !screen.locked && generation === queue.generation;
      queue.chat.connecting = false;
      screen.term.options.disableStdin = !screen.writable;
      terminal_status(screen, res);
      if (res.exited) return;
      if (!redraw || !screen.writable) continue;
      fit_terminal(screen, true);
      if (!$('dialog').open && document.activeElement === document.body) focus_view(screen);
    } catch (error) {
      if (active_screen !== screen) return;
      freeze_screen(queue);
      setText($('foot'), error.message + ' · 正在重连');
      await new Promise(resolve => setTimeout(resolve, 1200));
    }
  }
}

function show_terminal(item, locked) {
  const id = item.terminal_id;
  const progress = item.switching ? item.switch_message : '';
  if (active_screen?.term && active_screen.id === id && active_screen.queue.process_generation === item.generation) {
    if (locked && !active_screen.locked) freeze_screen();
    active_screen.locked = locked;
    active_screen.progress = progress;
    update_composer(active_screen);
    return;
  }
  close_screen();
  if (!input_queues.has(id)) input_queues.set(id, new_queue(item));
  const queue = input_queues.get(id);
  const screen = { id, locked, progress, writable: false, queue, runtime: item.runtime,
    retiring: replacing_process(item.runtime, item.switch_state) };
  active_screen = screen;
  open_terminal_view(screen);
  init_chat(screen);
  setText($('foot'), '连接本机终端…');
  read_output(screen);
}

function displayed_dsh_resume_id(terminal_id) {
  if (!active_screen?.term || active_screen.id !== terminal_id) return '';
  // ConPTY 的恢复命令之后还可能有控制序列，只读 xterm 拼回软折行后的末尾提示。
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
