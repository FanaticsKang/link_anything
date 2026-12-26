'use strict';

// 只解释当前可见的 CLI 界面。菜单项始终来自当前进程，不拼接或执行返回的模型名称。
const DSH_TOP = /^\s*╭(?:─+|─+ .+ ─+)╮\s*$/;
const QUOTA_REFRESH_MS = 60 * 1000;

function cli_rows({ term }) {
  const buffer = term.buffer.active;
  return Array.from({ length: term.rows }, (_, i) =>
    buffer.getLine(buffer.baseY + i)?.translateToString(true).trimEnd() || '');
}

function cli_prompt(screen, rows) {
  const { term, runtime } = screen;
  const { cursorY: y, cursorX: x } = term.buffer.active;
  const line = rows[y];
  if (!term.modes.bracketedPasteMode || !line) return;
  // 短对话的状态栏可能紧跟输入框，下面还留着多行空白。
  if (rows.slice(Math.max(0, Math.min(y - 2, rows.length - 8)))
    .some(row => /esc to interrupt|esc to stop|esc 中断|esc 停止/i.test(row))) return;
  if (runtime === 'claude') {
    if (!/^❯/.test(line) || !/^─{6}/.test(rows[y - 1]) || !/^─{6}/.test(rows[y + 1])) return;
    return line.slice(1).trim();
  }
  if (runtime === 'codex') {
    if (!/^›/.test(line) || /^›\s*\d+[.)]\s/.test(line)) return;
    if (!rows.slice(y + 1).some(row => / ·|for shortcuts/.test(row))) return;
    const text = line.slice(1).trim();
    // 占位提示可能随 Codex 版本和项目变化。实际输入不会带占位提示的淡色样式。
    const cell = term.buffer.active.getLine(term.buffer.active.baseY + y)?.getCell(2);
    if (x === 2 && (cell?.isDim() || /^(Ask Codex to do anything|Write tests for @filename|Explain this codebase)$/.test(text))) return '';
    return text;
  }
  const box = line.match(/^\s*[│⌸]\s*[❯⌘]\s*(.*?)\s*[│⛶]$/);
  if (!box || !DSH_TOP.test(rows[y - 1]) || !/^\s*╰─+╯/.test(rows[y + 1])) return;
  box[1] = box[1].replace(/^(?:INSERT|NORMAL)\b\s*/, '');
  return /^(说点什么，或输入 \/ 看命令|Say something.*\/)/i.test(box[1]) ? '' : box[1];
}

function current_model(runtime, rows) {
  if (runtime === 'claude') {
    const changed = rows.findLast(row => /^\s*⎿\s*Set model to /i.test(row));
    if (changed) return changed.split(/Set model to /i)[1].split(/ and | for this | \(/)[0];
    const banner = rows.findIndex(row => /Claude Code v\d/.test(row));
    if (banner < 0) return;
    return rows[banner + 1]?.match(/^\s*[\u2580-\u259f ]+\s+(.+?)\s+·/)?.[1];
  }
  const prompt = rows.findLastIndex(row => runtime === 'dsh' ? /^\s*[│⌸]\s*[❯⌘]/.test(row) : /^›/.test(row));
  if (prompt < 0) return;
  // 窄窗口会在分隔点后换行。只取提示符下面的首个状态字段，防止把路径当成模型。
  const footer = rows.slice(prompt + 1, prompt + 5).find(row => row.trim() && !/^\s*(?:[─╰]|\d+\/[\d.]+[KM])/i.test(row));
  if (!footer || !footer.includes(' ·') || /for shortcuts|^\s*(?:~|[A-Za-z]:\\|\/)/.test(footer)) return;
  const [first, second] = footer.trim().split(/\s+·\s*/);
  // 工作台用「会话 ID · 模型」核验 Codex 恢复。保留原生「模型 · 目录」的识别。
  if (runtime === 'codex' && /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(first)) return second || undefined;
  const model = first;
  if (runtime === 'dsh') return model;
  return model.replace(/ (default|minimal|low|medium|high|xhigh|extra high|max|ultra)$/i, '');
}

// 空串表示可输入，完整的控制命令可以继续提交。其他草稿、启动页和菜单一律不写入。
function control_prompt(screen, rows) {
  const text = cli_prompt(screen, rows);
  if (screen.runtime !== 'codex') return text === '' ? '' : undefined;
  // “? for shortcuts” 在加载期间就会出现，等到模型状态栏就绪再接受操作。
  if (text === undefined || !current_model('codex', rows)) return;
  const { cursorX: x, cursorY: y } = screen.term.buffer.active;
  if (rows[y + 1] && !/^─+$/.test(rows[y + 1])) return;
  if (!text) return '';
  if (text !== '/model' && text !== '/status') return;
  if (rows[y] === '› ' + text && x === text.length + 2) return text;
}

function model_menu(runtime, rows) {
  const dsh = runtime === 'dsh';
  const title = rows.findLastIndex(row => dsh ? /^\s*(模型|Model)$/i.test(row) :
    /^\s*Select (model\b|reasoning (level|effort))/i.test(row));
  if (title < 0) return;
  const lines = rows.slice(title + 1);
  const help = lines.find(row => /enter.*esc/i.test(row));
  if (!help) return;
  const options = [];
  let cursor = -1;
  if (dsh) {
    if (!/Tab.*(提供商|provider)/i.test(help)) return;
    // dsh 的分组标题和说明位于选项之外。选中行的箭头给出了选项的起始列。
    const active = lines.findIndex(row => /^\s*❯ /.test(row));
    if (active < 0) return;
    const column = lines[active].indexOf('❯');
    let first = active;
    while (first > 0 && lines[first - 1].trim()) first--;
    for (let i = first; i < lines.length && lines[i].trim(); i++) {
      if (i === active) cursor = options.length;
      const label = lines[i].slice(column + 2).trim();
      if (i !== active && /[.…。]$/.test(label)) break;
      options.push(label);
    }
  } else {
    for (const line of lines) {
      const match = line.match(/^\s*([❯›]?)\s*\d+[.)]\s+(.+?)(?:\s{2,}.*)?$/);
      if (!match) continue;
      if (match[1]) cursor = options.length;
      options.push(match[2]);
    }
  }
  if (cursor < 0) return;
  const session = /\bs (?:session|to use this session only)\b/i.test(help);
  const heading = /select reasoning/i.test(rows[title]) ? '选择推理强度' : '选择模型';
  const up = lines.some(row=>row.trim()==='↑');
  const down = lines.some(row=>row.trim()==='↓');
  return { heading, options, cursor, session, up, down, scroll:up || down };
}

// 只接受明确标注的套餐窗口、点数和余额。上下文比例、会话花费及单价都不属于额度。
function plan_limits(lines) {
  const result = [];
  let window_name = '';
  for (const row of lines) {
    const line = row.trim();
    const window = line.match(/^(Current session|Current week|Weekly limit|\d+\s*[hd] limit)\b(?:\s*\([^)]+\))?/i);
    if (window) {
      window_name = window[0].replace(/current session/i, '本时段').replace(/current week|weekly limit/i, '本周')
        .replace(/\s*\(all models\)/i, '').replace(/ limit/i, '').replace(/h$/i, ' 小时');
    }
    const amount = line.slice(window?.[0].length || 0).match(/^[\s:│\[\]#=\-\u2580-\u259f]*(\d+(?:\.\d+)?)%\s*(used|left|remaining)\b/i);
    if (window_name && amount && +amount[1] <= 100) {
      const left = amount[2].toLowerCase() === 'used' ? 100 - amount[1] : +amount[1];
      result.push(window_name + ' 剩余 ' + +left.toFixed(2) + '%');
      window_name = '';
    } else if (line && !window) window_name = '';
    const credits = line.match(/^(?:Credits(?: remaining)?|Credit balance|Balance):\s*([$¥￥]?[\d,.]+)/i);
    if (credits) result.push((/^credits/i.test(line) ? '剩余点数 ' : '余额 ') + credits[1]);
  }
  return result;
}

function dsh_balance(rows) {
  // 余额卡片紧贴输入框上沿。聊天正文里引用的示例金额不写入额度栏。
  const box = rows.findLastIndex((row, i) => DSH_TOP.test(row) && /^\s*[│⌸]\s*❯/.test(rows[i + 1]));
  if (box < 0) return;
  const report = rows.slice(Math.max(0, box - 2), box).find(row => /^\s*DeepSeek (余额|balance) /i.test(row));
  if (!report) return;
  const money = report.match(/[$¥￥]-?[\d,.]+(?=\s*·\s*(?:不可用|可用|unavailable|available))/i);
  if (money) return '余额 ' + money[0];
  if (/失败|failed/i.test(report)) return '余额不可用';
  if (/查询中|querying/i.test(report)) return '查询中…';
}

function quota_panel(runtime, rows) {
  if (runtime === 'dsh') return;
  const start = rows.findLastIndex(row => runtime === 'codex' ? /^\s*>_ Session status/i.test(row) :
    /^\s*Settings\b.*\bUsage\b/i.test(row));
  if (start < 0) return;
  const lines = rows.slice(start + 1);
  // 窄窗口中的 Codex 会把 “esc close” 缩成单独的 “esc”。
  if (!lines.some(row => /\besc(?: (?:to )?close\b|$)/i.test(row))) return;
  const limits = plan_limits(lines);
  const loading = lines.some(row => /loading|fetching/i.test(row));
  const quota = limits.join(' · ') || (loading ? '查询中…' : '额度不可用');
  const details = limits.length || loading ? quota : '额度不可用，当前 CLI 未返回套餐余量或余额。';
  return { heading: '套餐与余额', quota, details };
}

function native_panel(screen, rows) {
  // 编辑光标还在输入框时，正文中的菜单示例不能变成可操作的 CLI 控件。
  if (cli_prompt(screen, rows) !== undefined) return;
  return model_menu(screen.runtime, rows) || quota_panel(screen.runtime, rows);
}

// 等待终端确认回显或光标，不能把回车送到已切换的会话、输入框或另一层菜单。
async function wait_cli(screen, check) {
  const deadline = performance.now() + 8000;
  while (performance.now() < deadline && can_control(screen)) {
    if (check(cli_rows(screen))) return true;
    await new Promise(resolve => setTimeout(resolve, 60));
  }
  if (active_screen === screen) toast('未确认 CLI 状态，请切到终端检查');
  return false;
}

function can_control(screen) {
  return active_screen === screen && screen.writable && !screen.locked &&
    !screen.queue.chat.raw && !screen.queue.chat.detached && !screen.queue.chat.sending;
}

// 菜单打开期间屏幕状态可能尚未刷新。原生记录仍在运行时，保留授权答复，禁止切换模型。
function can_control_model(screen) {
  return can_control(screen) && !screen.busy && !screen.queue.chat.reported_busy;
}

function control_model(screen, action) {
  if (!can_control_model(screen)) return;
  return control_cli(screen, async () => {
    await screen.queue.writes;
    if (can_control_model(screen)) return action();
  });
}

async function control_cli(screen, action) {
  if (!can_control(screen) || screen.controlling) return;
  screen.controlling = true;
  update_composer(screen);
  try {
    await action();
  } finally {
    screen.controlling = false;
    if (active_screen === screen) render_chat(screen);
  }
}

// 额度只能旁路读取。没有可靠来源时保持未知，不向用户终端补发命令。
async function refresh_quota() {
  const screen = active_screen;
  if (state?.catalog || !screen || screen.independent || screen.runtime !== 'codex' || document.hidden ||
      !can_control(screen) || screen.controlling || screen.menu || screen.reading_quota ||
      screen.panel || screen.chat_timer || screen.control_prompt !== '' || $('dialog').open || $('compose').value) return;
  const chat = screen.queue.chat;
  const now = performance.now();
  chat.quota_due ??= now + 2000;
  if (now < chat.quota_due) return;
  chat.quota_due = now + QUOTA_REFRESH_MS;
  const generation = screen.queue.generation, model = chat.model, previous = chat.quota_at;
  screen.reading_quota = true;
  update_model_controls(screen);
  const data = await terminal_request(screen, 'codex-quota').catch(() => null);
  screen.reading_quota = false;
  if (screen !== active_screen || generation !== screen.queue.generation || model !== chat.model ||
      previous !== chat.quota_at) return;
  remember_quota(chat, data?.quota || '额度不可用', 'Codex 账户');
  if (!chat.raw) update_model_controls(screen);
}

function remember_quota(chat, value, source) {
  chat.quota = value;
  chat.quota_source = source;
  chat.quota_at = Date.now();
}

async function open_model_control(command) {
  const screen = active_screen;
  if (!screen || screen.menu || screen.controlling || !can_control_model(screen) || command !== '/model') return;
  const pending = control_prompt(screen, cli_rows(screen));
  if (pending === undefined) return;
  if (pending && pending !== command) {
    toast('请先到终端处理未提交的命令，当前草稿已保留');
    return;
  }
  return control_model(screen, async () => {
    if (control_prompt(screen, cli_rows(screen)) !== pending) return;
    const sent = await queue_input(screen.queue, pending ? '' : command, async () => {
      const echoed = rows => cli_prompt(screen, rows) === command;
      if (!await wait_cli(screen, echoed)) return false;
      if (screen.runtime === 'codex') await new Promise(resolve => setTimeout(resolve, 220));
      return can_control_model(screen) && echoed(cli_rows(screen));
    });
    if (sent) await wait_cli(screen, rows => native_panel(screen, rows)?.options);
  });
}

function select_model(screen, panel, index) {
  return control_model(screen, async () => {
    const menu = rows => native_panel(screen, rows);
    const current_menu = menu(cli_rows(screen));
    if (JSON.stringify(current_menu) !== JSON.stringify(panel)) return;
    const offset = index - panel.cursor;
    if (offset) {
      const key = offset > 0 ? '\x1b[B' : '\x1b[A';
      if (!await queue_input(screen.queue, key.repeat(Math.abs(offset)))) return;
      const selected = await wait_cli(screen, rows => {
        const live = menu(rows);
        return live?.heading === panel.heading && live.options[live.cursor] === panel.options[index];
      });
      if (!selected) return;
    }
    // 有仅限本会话的快捷键时优先使用，避免修改新会话的默认模型。
    if (!can_control_model(screen) || !await queue_input(screen.queue, panel.session ? 's' : '\r')) return;
    await wait_cli(screen, rows => {
      const next = menu(rows);
      return next?.heading !== panel.heading || next.options.join('\n') !== panel.options.join('\n');
    });
  });
}

function display_panel(screen, panel) {
  const box = $('model-panel');
  // 自动预选仍需解析每一帧原生菜单。仅在用户需要接手时显示。
  box.hidden = !panel || !!(panel.options && screen.queue.chat.wanted_model?.applying);
  if (!panel) {
    screen.panel = null;
    return;
  }
  if (JSON.stringify(panel) === JSON.stringify(screen.panel)) return;
  screen.panel = panel;
  setText($('model-heading'), panel.heading);
  const options = $('model-options');
  const nav = $('model-nav');
  options.replaceChildren();
  nav.replaceChildren();
  if (panel.details) {
    for (const value of panel.details.split(' · ')) {
      const row = el('p', '', value);
      const percent = value.match(/([\d.]+)%$/);
      if (percent) {
        const bar = el('progress');
        bar.max = 100;
        bar.value = Number(percent[1]);
        bar.setAttribute('aria-label', value);
        row.append(bar);
      }
      options.append(row);
    }
    return;
  }
  panel.options.forEach((label, i) => {
    const row = button(label, () => select_model(screen, panel, i));
    row.setAttribute('aria-current', String(panel.cursor === i));
    row.title = label;
    options.append(row);
  });
  if (screen.runtime === 'dsh') nav.append(button('切换提供商 →', () => panel_key(screen, '\t')));
  if (panel.scroll) nav.append(button('↑ 上一项', () => panel_key(screen, '\x1b[A')),
    button('↓ 下一项', () => panel_key(screen, '\x1b[B')));
  if (screen.runtime === 'dsh') nav.append(el('small', '', '同时设为 dsh 默认模型'));
  else if (panel.session) nav.append(el('small', '', '仅当前会话'));
  else if (!panel.scroll) nav.append(el('small', '', '按 CLI 默认方式保存'));
  options.querySelector('[aria-current=true]')?.scrollIntoView({ block: 'nearest' });
}

function panel_key(screen, key) {
  if (!screen?.panel) return;
  return control_model(screen, () => {
    const rows = cli_rows(screen);
    const panel = native_panel(screen, rows);
    if (panel && panel.heading === screen.panel.heading) return queue_input(screen.queue, key);
  });
}

function render_models(screen, defer_controls = false) {
  const rows = cli_rows(screen);
  const chat = screen.queue.chat;
  const panel = native_panel(screen, rows);
  screen.control_prompt = panel ? undefined : control_prompt(screen, rows);
  if (screen.control_prompt==='') chat.startup = false;
  // 补全列表重绘时状态栏可能短暂显示旧模型，只在没有已知模型时用它补全名称。
  if (!panel && (screen.control_prompt === '' || (screen.control_prompt && !chat.model) || screen.runtime === 'dsh')) {
    const model = current_model(screen.runtime, rows);
    if (model) {
      if (chat.model && model !== chat.model) {
        chat.quota = '';
        chat.quota_due = undefined;
      }
      chat.model = model;
    }
  }
  const provider = screen.queue.provider;
  const deepseek = (!provider || /^deepseek(?:-api)?$/i.test(provider)) && /^deepseek[-/]/i.test(chat.model || '');
  const balance = screen.runtime === 'dsh' && deepseek && dsh_balance(rows);
  const value = panel?.quota || balance;
  if (value && value !== chat.last_panel_quota) remember_quota(chat, value, '当前 CLI');
  chat.last_panel_quota = value;
  if (chat.quota_at && Date.now() - chat.quota_at > 2 * QUOTA_REFRESH_MS) chat.quota = '';
  if (panel) screen.picker = '';
  if (!screen.picker || screen.panel) display_panel(screen, panel);
  if (!defer_controls) update_model_controls(screen);
}

function model_key(text) {
  return (text || '').replace(/\s*\((?:current|default)\)|[✓✔]/gi,'').toLowerCase().replace(/[\s-]+/g,'');
}

function current_route(screen) {
  const item = items.find(i=>i.id===screen.id);
  const selection = screen.native?.selection || item?.selection;
  const routes = state?.catalog?.[screen.runtime] || [];
  const row = routes.find(r=>r.id===(selection?.id || 'default') &&
    (!selection?.stamp || r.stamp===selection.stamp) && (!selection?.provider || r.provider===selection.provider));
  return {row,selection,item,routes};
}

function quota_text(row) {
  if (row?.quota) return row.quota + (row.stale ? '（上次）' : '');
  if (row?.pending) return '查询中…';
  return row?.stale ? '查询失败' : '未提供额度接口';
}

function close_picker(screen) {
  screen.picker = '';
  screen.picker_key = '';
  $('model-panel').hidden = true;
  $('model').setAttribute('aria-expanded','false');
  $('quota').setAttribute('aria-expanded','false');
}

async function apply_claude_model(screen,model) {
  const command = '/model ' + model;
  await control_model(screen,async()=>{
    if (control_prompt(screen,cli_rows(screen))!=='') return;
    const sent = await queue_input(screen.queue,command,async()=>{
      const echoed = rows=>cli_prompt(screen,rows)===command;
      return await wait_cli(screen,echoed) && can_control_model(screen) && echoed(cli_rows(screen));
    });
    if (sent) await wait_cli(screen, rows=>control_prompt(screen,rows)==='' || native_panel(screen,rows));
  });
}

function confirm_claude_model(screen, row, model, on_confirm) {
  if (!/^[\w][\w./:+@\-[\]]{0,191}$/.test(model)) return toast('请在原生菜单中选择模型');
  const command = '/model ' + model;
  modal('切换 Claude Code 模型','确认切换',async()=>{
    if (on_confirm) {
      $('dialog').close();
      return on_confirm();
    }
    const current = current_route(screen).row;
    if (!can_control_model(screen) || screen.menu || screen.controlling ||
        !current?.custom || row.stamp!==current.stamp || !current.models.includes(model) ||
        control_prompt(screen,cli_rows(screen))!=='') throw new Error('当前会话或模型列表已变化，请重新选择');
    $('dialog').close();
    await apply_claude_model(screen,model);
  });
  explain('将在当前终端执行 ' + command + '。Claude Code 可能同时更新默认模型。');
}

function can_preselect(screen) {
  const chat = screen.queue.chat;
  const waiting = screen.runtime==='dsh' && chat.wanted_model && !screen.queue.provider;
  return !!(screen.launch || chat.connecting || chat.startup || waiting) && !screen.launch?.error &&
    !screen.exited && !screen.locked && !screen.menu && !screen.busy && !screen.controlling &&
    !chat.sending && !chat.detached && !chat.wanted_model?.applying;
}

// 只在本会话草稿中记住最后一次选择。启动页交接给实际终端时会沿用同一份草稿。
function preselect_model(screen, row, model) {
  const chat = screen.queue.chat;
  close_picker(screen);
  const select = ()=>{
    if (active_screen?.queue.chat!==chat) return;
    chat.wanted_model = {id:row.id,stamp:row.stamp,model,custom:row.custom};
    update_composer(active_screen);
    focus_view(active_screen);
  };
  if (screen.runtime==='claude' && row.custom && !(screen.launch?.independent ?? screen.independent)) {
    return confirm_claude_model(screen,row,model,select);
  }
  select();
}

function model_failed(queue, reason) {
  const chat = queue.chat;
  chat.wanted_model = null;
  if (chat.outbox.length) retire_chat(queue,{});
  if (active_screen?.queue===queue) {
    show_attachments(active_screen);
    toast(reason + '，消息未发送，已保留草稿');
  }
}

function model_choice({id,stamp,model}) {
  return {id,stamp,model};
}

async function apply_preselection(screen,target) {
  const {queue} = screen, chat = queue.chat;
  if (screen!==active_screen || chat.wanted_model!==target || target.applying || screen.launch ||
      !can_control_model(screen) || screen.menu || screen.controlling || $('dialog').open) return;
  if (!screen.independent && control_prompt(screen,cli_rows(screen))!=='') return;
  const {item,row,routes} = current_route(screen);
  if (screen.runtime==='dsh' && !screen.independent && !item?.verified) {
    // 空闲提示可能早于插件的首份状态。超时后把消息交还给用户，不能改用未核实的供应商发送。
    target.waiting_since ??= performance.now();
    if (performance.now()-target.waiting_since>12000) model_failed(queue,'未能核实 dsh 的当前供应商');
    return;
  }
  const group = routes.find(r=>r.id===target.id && r.stamp===target.stamp);
  const matches = value=>model_key(value)===model_key(target.model);
  target.applying = true;
  try {
    if (!group?.models.includes(target.model) || (screen.runtime!=='dsh' && group!==row) ||
        (screen.runtime==='claude' && !!group.custom!==!!target.custom))
      throw new Error('模型清单或供应商已变化，请重新选择');
    if (screen.independent) {
      if (group!==row || !matches(screen.native.model)) {
        const result = await native_action(screen,'switch',{choice:model_choice(target)});
        if (result.error || !matches(result.model) || result.selection?.stamp!==target.stamp)
          throw new Error('独立会话未确认目标模型');
      }
    } else if (screen.runtime==='dsh') {
      if (group!==row || !matches(item.selection?.model)) {
        target.request = crypto.randomUUID();
        await switch_provider(item,'switch',target.request,model_choice(target));
        // dsh 在原进程内异步切换，后续快照核实请求编号和实际模型后才放行。
        return;
      }
    } else if (!matches(current_model(screen.runtime,cli_rows(screen)))) {
      if (screen.runtime==='claude' && group.custom) await apply_claude_model(screen,target.model);
      else await select_cached_cli(screen,target.model);
      // Codex 有时还会要求选择推理强度。沿用高亮档位，仅在支持本会话快捷键时自动确认。
      const panel = screen.panel;
      if (screen.runtime==='codex' && panel?.heading==='选择推理强度' && panel.session)
        await select_model(screen,panel,panel.cursor);
      if (screen.panel || !await wait_cli(screen,rows=>control_prompt(screen,rows)==='' &&
          matches(current_model(screen.runtime,rows)))) throw new Error('未确认所选模型，请检查原生菜单');
    }
    if (chat.wanted_model===target) chat.wanted_model = null;
  } catch (error) {
    if (chat.wanted_model===target) model_failed(queue,error.message);
  } finally {
    if (screen===active_screen) {
      if (screen.panel && !chat.wanted_model) render_chat(screen);
      else update_composer(screen);
    }
  }
}

async function choose_cached_model(screen, row, model) {
  if (screen===active_screen && can_preselect(screen)) return preselect_model(screen,row,model);
  if (screen!==active_screen || screen.controlling || screen.menu || !can_control_model(screen)) return;
  const {row:current,item} = current_route(screen);
  if (!current || current.stamp!==row.stamp || !current.models.includes(model)) return;
  close_picker(screen);
  if (screen.independent) return native_provider(screen,model);
  if (screen.runtime==='dsh' && item.verified) return provider_menu(screen.runtime,item,model);
  if (screen.runtime==='claude' && row.custom) {
    if (item.verified && screen.queue.chat.records?.length) return provider_menu(screen.runtime,item,model);
    return confirm_claude_model(screen,row,model);
  }
  return select_cached_cli(screen,model);
}

async function select_cached_cli(screen,model) {
  if (screen.control_prompt!=='') return toast('请先完成终端启动或处理未提交的输入');
  // 只自动选择原生菜单里唯一匹配的选项。
  await open_model_control('/model');
  // Codex 原生菜单有时只能显示八项。按箭头提示翻页，每次核对菜单变化后再定位。
  let backwards = false;
  const seen = new Set();
  while (can_control_model(screen) && screen.panel?.heading==='选择模型') {
    const menu = screen.panel;
    const matches = menu.options.map((name,i)=>model_key(name)===model_key(model) ? i : -1).filter(i=>i>=0);
    if (matches.length===1) return select_model(screen,menu,matches[0]);
    if (matches.length || screen.runtime!=='codex' || !menu.scroll) break;
    if (!menu.down) backwards = true;
    if (backwards && !menu.up) break;
    const page = menu.options.join('\n');
    const key = String(backwards) + page;
    if (seen.has(key) || seen.size>=32) break;
    seen.add(key);
    await control_model(screen,async()=>{
      if (JSON.stringify(native_panel(screen,cli_rows(screen)))!==JSON.stringify(menu)) return;
      const move = backwards ? '\x1b[A'.repeat(menu.cursor+1) : '\x1b[B'.repeat(menu.options.length-menu.cursor);
      if (!await queue_input(screen.queue,move)) return;
      await wait_cli(screen,rows=>{
        const next = native_panel(screen,rows);
        return next?.heading==='选择模型' && next.options.join('\n')!==page;
      });
    });
  }
  if (active_screen!==screen) return;
  toast('请在 CLI 返回的模型清单中确认选择');
}

function render_picker(screen, route, model, ready) {
  const {row,routes} = route;
  const early = can_preselect(screen);
  const wanted = screen.queue.chat.wanted_model;
  const accounts = screen.picker==='quota';
  const key = JSON.stringify([screen.picker,row?.stamp,routes,model,ready,early,wanted?.id,$('quota').textContent]);
  if (screen.picker_key===key && !$('model-panel').hidden) return;
  screen.picker_key = key;
  $('model-panel').hidden = false;
  setText($('model-heading'), accounts ? '套餐与余额' : '选择模型');
  const options = $('model-options'), nav = $('model-nav');
  options.replaceChildren();
  nav.replaceChildren();
  if (accounts) {
    const entries = routes.filter(r=>r===row || r.quota || r.pending || r.stale);
    if (!entries.length || screen.queue.chat.quota) options.append(el('p','', '当前 CLI · ' + $('quota').textContent));
    for (const entry of entries) {
      const label = provider_label(entry,screen.runtime) + (entry===row ? '（当前）' : '');
      const at = entry.at ? ' · ' + new Date(entry.at).toLocaleTimeString() : '';
      options.append(el('p','',label + ' · ' + quota_text(entry) + at));
    }
    nav.append(el('small','',state?.catalog ? '后台自动更新，仅显示各账户自己的数据' : '当前 CLI 返回的额度'));
    return;
  }
  const groups = row?.models.length ? [row] : screen.runtime==='dsh' && !row?.provider ? routes : [];
  for (const group of groups) {
    for (const name of group.models) {
      const option = button(name,()=>choose_cached_model(screen,group,name));
      option.disabled = !early && (!ready || group!==row);
      option.setAttribute('aria-current',String((wanted ? group.id===wanted.id : group===row) && model_key(name)===model_key(model)));
      if (group!==row) option.append(el('small','',group.label));
      options.append(option);
    }
  }
  if (!options.childElementCount) {
    const loading = state?.catalog && !(screen.runtime in state.catalog);
    options.append(el('p','',loading ? '正在读取本机模型清单…' : '当前配置未列出模型'));
  }
  if (early) {
    nav.append(el('small','','可先选择，启动后自动应用'));
    if (wanted) nav.append(button('取消预选',()=>{
      screen.queue.chat.wanted_model = null;
      close_picker(screen);
      update_composer(screen);
    }));
  } else if (ready) {
    nav.append(button(screen.independent ? '供应商与模型…' : '打开 CLI 模型菜单',()=>{
      close_picker(screen);
      return screen.independent ? native_provider(screen) : open_model_control('/model');
    }));
  } else nav.append(el('small','','等待 CLI 空闲并清空终端输入后可切换'));
}

function update_model_controls(screen) {
  const chat = screen.queue.chat;
  if (screen.exited && chat.wanted_model) model_failed(screen.queue,'启动进程已退出');
  const route = current_route(screen);
  const {row,selection,routes} = route;
  const wanted = chat.wanted_model;
  const model = wanted?.model || chat.model || chat.usage?.model || selection?.model || row?.model;
  setText($('model-name'), model || '选择模型');
  const other = screen.runtime==='dsh' && routes.find(r=>r!==row && r.id==='deepseek-official' && r.quota);
  const pending = screen.runtime==='dsh' ? '余额未知' : '额度未知';
  const loading = state?.catalog && !(screen.runtime in state.catalog);
  const fallback = other && !row?.quota ? 'DeepSeek · ' + quota_text(other) :
    loading ? '正在读取额度…' : state?.catalog ? quota_text(row) : pending;
  // 旧服务只有单条状态文本。常驻服务提供分账户快照时，才开启可用键盘访问的详情面板。
  if (state?.catalog && $('quota').tagName==='SPAN') {
    const details = button('',()=>toggle_picker('quota'));
    details.id = 'quota';
    details.setAttribute('aria-controls','model-panel');
    details.setAttribute('aria-live','polite');
    $('quota').replaceWith(details);
  }
  setText($('quota'), chat.quota || (screen.reading_quota ? '查询中…' : fallback));
  const at = chat.quota ? chat.quota_at : (row?.at || other?.at);
  $('quota').title = (chat.quota_source || '套餐与余额') + (at ? ' · ' + new Date(at).toLocaleTimeString() : '');
  const disabled = !can_control_model(screen) || screen.controlling || !!wanted?.applying;
  const ready = !disabled && !screen.menu && (screen.independent ? !!screen.native?.capabilities.switch :
    screen.control_prompt==='' || screen.control_prompt==='/model');
  const browse = !!state?.catalog || screen.independent;
  if (wanted && !wanted.applying && ready) queueMicrotask(()=>apply_preselection(screen,wanted));
  const blocked = browse ? !!screen.panel || !!screen.controlling || !!chat.detached || !!wanted?.applying :
    disabled || screen.menu || screen.control_prompt === undefined || screen.control_prompt === '/status';
  $('model').disabled = !!blocked;
  $('quota').disabled = !!screen.panel || !!screen.controlling || !!chat.detached;
  if (screen.picker && $('quota').disabled) close_picker(screen);
  $('model').setAttribute('aria-expanded', String(!!screen.panel?.options && !wanted?.applying || screen.picker==='models'));
  $('quota').setAttribute('aria-expanded',String(screen.picker==='quota'));
  const reason = !screen.writable || screen.locked ? '当前会话只读' :
    '请等待 CLI 空闲，并清空终端输入';
  $('model').title = blocked ? reason : '选择模型 · /model';
  if (screen.picker) {
    $('close-model').disabled = false;
    return render_picker(screen,route,model,ready);
  }
  for (const item of $('model-panel').querySelectorAll('button')) item.disabled = !!disabled;
}

function toggle_picker(kind) {
  const screen = active_screen;
  if (!screen || screen.panel) return;
  if (screen.picker===kind) return close_picker(screen);
  screen.picker = kind;
  update_model_controls(screen);
}

$('model').onclick = () => run_action(() => state?.catalog || active_screen?.independent ?
  toggle_picker('models') : open_model_control('/model'));
$('close-model').onclick = () => run_action(() => active_screen?.picker ? close_picker(active_screen) : panel_key(active_screen, '\x1b'));
setInterval(() => run_action(refresh_quota), 1000);
