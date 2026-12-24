'use strict';

// 只解释当前可见的 CLI 界面。菜单项始终来自当前进程，不拼接或执行返回的模型名称。
const QUOTA_COMMAND = { claude: '/usage', codex: '/status', dsh: '/balance' };
const QUOTA_REFRESH_MS = 5 * 60 * 1000;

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
  if (!box || !/^\s*╭─+╮/.test(rows[y - 1]) || !/^\s*╰─+╯/.test(rows[y + 1])) return;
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
  const model = footer.split(' ·')[0].trim();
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
  return { heading, options, cursor, session, scroll: lines.some(row => /^[↑↓]$/.test(row.trim())) };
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
  const box = rows.findLastIndex((row, i) => /^\s*╭─+╮/.test(row) && /^\s*[│⌸]\s*❯/.test(rows[i + 1]));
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
  if (active_screen === screen && screen.controlling !== 'quota') toast('未确认 CLI 状态，请切到终端检查');
  return false;
}

function can_control(screen) {
  return active_screen === screen && screen.writable && !screen.locked &&
    !screen.queue.chat.raw && !screen.queue.chat.sending;
}

async function control_cli(screen, action, automatic = false) {
  if (!can_control(screen) || screen.controlling) return;
  screen.controlling = automatic ? 'quota' : true;
  update_composer(screen);
  try {
    await action();
  } finally {
    screen.controlling = false;
    if (active_screen === screen) render_chat(screen);
  }
}

// 每个终端各自计时。只在可写对话的空提示符查询，不能覆盖草稿或提交未完成的命令。
function refresh_quota() {
  const screen = active_screen;
  if (!screen || document.hidden || !can_control(screen) || screen.controlling || screen.menu ||
      screen.panel || screen.chat_timer || screen.control_prompt !== '' || $('dialog').open || $('compose').value) return;
  const chat = screen.queue.chat;
  const now = performance.now();
  chat.quota_due ??= now + 2000;
  if (now < chat.quota_due) return;
  return open_model_control(QUOTA_COMMAND[screen.runtime], true);
}

async function open_model_control(command, automatic = false) {
  const screen = active_screen;
  if (!screen || screen.menu || screen.controlling || !can_control(screen)) return;
  const pending = control_prompt(screen, cli_rows(screen));
  if (pending === undefined || (automatic && pending !== '')) return;
  const chat = screen.queue.chat;
  if (command !== '/model') chat.quota_due = performance.now() + QUOTA_REFRESH_MS;
  // 新会话的 /status 可能一直没有额度。先独立读取当前 CLI 账户，不占用输入队列。
  if (command === '/status' && !pending) {
    if (screen.reading_quota) return;
    const seq = screen.queue.seq;
    screen.reading_quota = true;
    render_models(screen);
    update_model_controls(screen);
    const result = await terminal_request(screen, 'codex-quota').catch(() => null);
    screen.reading_quota = false;
    if (result?.quota) chat.quota = result.quota;
    if (active_screen !== screen || chat.raw) return;
    render_chat(screen);
    // 等待期间可能已经开始任务、切换模型或输入新内容。禁止向新状态补发按键。
    if (!can_control(screen) || screen.menu || screen.controlling || screen.queue.seq !== seq ||
        screen.control_prompt !== '' || $('dialog').open || document.hidden || (automatic && $('compose').value)) return;
    if (result?.quota) {
      if (!automatic) {
        display_panel(screen, { heading: '套餐与余额', details: result.quota, account: true });
        render_chat(screen);
      }
      return;
    }
  }
  return control_cli(screen, async () => {
    if (automatic && !chat.quota) setText($('quota-value'), '查询中…');
    // 上次回显后被打断时，同一命令只补回车。切换命令先逐字退格，确认清空后再输入。
    if (pending && pending !== command) {
      if (!await queue_input(screen.queue, '\x7f'.repeat(pending.length))) return;
      if (!await wait_cli(screen, rows => control_prompt(screen, rows) === '')) return;
    }
    const sent = await queue_input(screen.queue, pending === command ? '' : command, async () => {
      const echoed = rows => cli_prompt(screen, rows) === command;
      if (!await wait_cli(screen, echoed)) return false;
      // Codex 在 Windows 上会把紧邻多字符输入的回车识别为换行。
      if (screen.runtime === 'codex') await new Promise(resolve => setTimeout(resolve, 220));
      return can_control(screen) && echoed(cli_rows(screen));
    });
    if (!sent) {
      if (automatic) chat.quota = screen.runtime === 'dsh' ? '余额不可用' : '额度不可用';
      return;
    }
    if (command === '/model') return wait_cli(screen, rows => native_panel(screen, rows)?.options);
    const dsh = screen.runtime === 'dsh';
    const ready = await wait_cli(screen, rows => {
      const result = dsh ? dsh_balance(rows) : native_panel(screen, rows)?.quota;
      if (!result || (automatic && (result === '查询中…' || (dsh && cli_prompt(screen, rows) !== '')))) return false;
      chat.quota = result;
      return true;
    });
    if (!ready) chat.quota = dsh ? '余额不可用' : '额度不可用';
    // dsh 的余额以内联卡片返回。仅关闭本次自动查询打开、且仍能识别的原生额度面板。
    if (!automatic || dsh || !can_control(screen) || !native_panel(screen, cli_rows(screen))?.quota) return;
    if (await queue_input(screen.queue, '\x1b')) {
      await wait_cli(screen, rows => !native_panel(screen, rows)?.quota);
    }
  }, automatic);
}

function select_model(screen, panel, index) {
  return control_cli(screen, async () => {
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
    if (!can_control(screen) || !await queue_input(screen.queue, panel.session ? 's' : '\r')) return;
    await wait_cli(screen, rows => {
      const next = menu(rows);
      return next?.heading !== panel.heading || next.options.join('\n') !== panel.options.join('\n');
    });
  });
}

function display_panel(screen, panel) {
  const box = $('model-panel');
  box.hidden = !panel;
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
  if (screen.panel.account) {
    display_panel(screen, null);
    return render_chat(screen);
  }
  return control_cli(screen, () => {
    const rows = cli_rows(screen);
    const panel = native_panel(screen, rows);
    if (panel && panel.heading === screen.panel.heading) return queue_input(screen.queue, key);
  });
}

function render_models(screen) {
  if (screen.controlling === 'quota') return;
  const rows = cli_rows(screen);
  const chat = screen.queue.chat;
  const panel = native_panel(screen, rows);
  screen.control_prompt = panel ? undefined : control_prompt(screen, rows);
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
  if (panel?.quota) chat.quota = panel.quota;
  if (screen.runtime === 'dsh') chat.quota = dsh_balance(rows) || chat.quota;
  setText($('model-name'), chat.model || '选择模型');
  const label = screen.reading_quota ? '查询中…' : chat.quota || (screen.runtime === 'dsh' ? '余额待查询' : '额度待查询');
  setText($('quota-value'), label);
  const account = screen.panel?.account && screen.control_prompt === '' ? screen.panel : null;
  display_panel(screen, panel || account);
}

function update_model_controls(screen) {
  const disabled = !can_control(screen) || screen.controlling;
  const blocked = disabled || screen.menu || screen.control_prompt === undefined;
  $('model').disabled = !!blocked;
  $('quota').disabled = !!blocked || !!screen.reading_quota;
  $('model').setAttribute('aria-expanded', String(!!screen.panel?.options));
  const reason = !screen.writable || screen.locked ? '当前会话只读' :
    screen.controlling === 'quota' ? '正在自动查询，请稍候' : '请等待 CLI 空闲，并清空终端输入';
  $('model').title = blocked ? reason : '选择模型 · /model';
  const hint = '空闲时每 ' + QUOTA_REFRESH_MS / 60000 + ' 分钟自动查询 · 点击刷新';
  $('quota').title = [$('quota-value').textContent, blocked ? reason : hint].join(' · ');
  for (const item of $('model-panel').querySelectorAll('button')) item.disabled = !!disabled;
}

$('model').onclick = () => run_action(() => open_model_control('/model'));
$('quota').onclick = () => run_action(() => open_model_control(QUOTA_COMMAND[active_screen.runtime]));
$('close-model').onclick = () => run_action(() => panel_key(active_screen, '\x1b'));
setInterval(() => run_action(refresh_quota), 1000);
