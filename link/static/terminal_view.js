'use strict';

// 仅保存在本页面的终端队列，切换项目时不把字体、回看位置与选区交给其他进程。
const TERMINAL_FONTS = [
  ['默认字体', 'Cascadia Mono, Consolas, Microsoft YaHei UI, Segoe UI Emoji, monospace'],
  ['Consolas', 'Consolas, NSimSun, Microsoft YaHei UI, Segoe UI Emoji, monospace'],
  ['中文等宽', 'NSimSun, SimSun, Consolas, Microsoft YaHei UI, Segoe UI Emoji, monospace'],
];

// 随包 xterm 的 Unicode 6 表能处理普通中英文。补齐新表情、肤色和零宽连接符，保留原始码点。
function terminal_unicode(term) {
  const unicode = term.unicode;
  const base = term._core?.unicodeService?._providers?.[unicode.activeVersion];
  if (!base?.charProperties) return;
  const wide = code => code >= 0x231a && /\p{Emoji_Presentation}/u.test(String.fromCodePoint(code));
  unicode.register({
    version: 'link-emoji',
    wcwidth(code) {
      if (code >= 0x1f3fb && code <= 0x1f3ff) return 0;
      return wide(code) ? 2 : base.wcwidth(code);
    },
    charProperties(code, previous) {
      const width = (previous >> 1) & 3;
      const kind = previous >> 3;
      // 属性低位依次为合字标记和单元格宽度，其余位供当前提供者记住组合状态。
      if (width && code === 0xfe0f) return (2 << 1) | 1;
      if (width && code === 0x200d) return (0x200d << 3) | (width << 1) | 1;
      if (width && (kind === 0x200d || (code >= 0x1f3fb && code <= 0x1f3ff))) return (width << 1) | 1;
      if (code >= 0x1f1e6 && code <= 0x1f1ff) return kind === 1 ? 5 : (1 << 3) | 4;
      if (wide(code)) return 2 << 1;
      return base.charProperties(code, previous);
    },
  });
  unicode.activeVersion = 'link-emoji';
}

function open_terminal_view(screen) {
  const { queue } = screen;
  const canvas = el('div', 'terminal-canvas');
  const term = new Terminal({
    cols: queue.viewport?.cols || 100, rows: queue.viewport?.rows || 30,
    fontFamily: TERMINAL_FONTS[queue.font || 0][1], fontSize: queue.font_size || 14, lineHeight: 1.18,
    theme: { background: '#101316', foreground: '#dde5e9', cursor: '#abe3c1', selectionBackground: '#354950' },
    cursorBlink: true, scrollback: 6000, disableStdin: true, allowProposedApi: true,
    reflowCursorLine: true, logLevel: 'off',
  });
  screen.term = term;
  screen.fit = new FitAddon.FitAddon();
  term.loadAddon(screen.fit);
  terminal_unicode(term);
  // 终端输出不能导航、弹通知或触碰系统剪贴板。文件链接单独处理用户的点击。
  for (const code of [8, 9, 52, 777]) term.parser.registerOscHandler(code, () => true);
  const view = screen.view = { canvas, events: new AbortController(), ready: false };
  $('screen').replaceChildren(terminal_toolbar(screen), canvas);
  term.open(canvas);
  install_terminal_input(screen);
  install_terminal_links(screen);
  const signal = view.events.signal;
  const finish_drag = () => {
    if (!view.dragging) return;
    view.dragging = false;
    fit_terminal(screen);
  };
  canvas.addEventListener('mousedown', event => { view.dragging = event.button === 0; }, {capture: true, signal});
  window.addEventListener('mouseup', finish_drag, {signal});
  window.addEventListener('blur', finish_drag, {signal});
  document.addEventListener('visibilitychange', () => terminal_view_changed(screen, queue.chat.raw), {signal});
  term.onSelectionChange(() => {
    if (!term.hasSelection()) fit_terminal(screen);
  });
  view.observer = new ResizeObserver(() => fit_terminal(screen));
  view.observer.observe(canvas);
}

function dispose_terminal_view(screen) {
  const { view, term, queue } = screen;
  const buffer = term.buffer.normal;
  if (view.ready && term.buffer.active.type === 'normal') {
    const y = buffer.viewportY;
    const selection = term.getSelectionPosition();
    // 只保存必要的定位信息，回放缺失或行已变化时绝不沿用旧选区。
    queue.viewport = { cols: term.cols, rows: term.rows, y, pinned: y === buffer.baseY,
      anchor: buffer.getLine(y)?.translateToString(true), selection,
      selected: selection && term.getSelection().slice(0, 4096) };
  }
  view.events.abort();
  view.observer.disconnect();
  clearTimeout(view.fit_timer);
  term.dispose();
  $('screen').replaceChildren();
}

function restore_terminal_position(screen) {
  const { term, queue } = screen;
  const saved = queue.viewport;
  delete queue.viewport;
  if (!saved || saved.cols !== term.cols || term.buffer.active.type !== 'normal') return;
  const buffer = term.buffer.normal;
  if (!saved.pinned && buffer.getLine(saved.y)?.translateToString(true) === saved.anchor) term.scrollToLine(saved.y);
  if (!saved.selection) return;
  const { start, end } = saved.selection;
  if (end.y >= buffer.length) return;
  term.select(start.x, start.y, (end.y - start.y) * term.cols + end.x - start.x);
  if (term.getSelection().slice(0, 4096) !== saved.selected) term.clearSelection();
}

async function render_terminal_output(screen, res) {
  const { view, term, queue } = screen;
  if (!term.element?.isConnected) throw new Error('终端渲染器已断开');
  if (res.gap) {
    screen.truncated = true;
    delete queue.viewport;
    term.options.disableStdin = true;
    term.reset();
  }
  if ((!view.ready || !screen.writable) && res.cols && res.rows && !term.hasSelection()) {
    if (term.cols !== res.cols || term.rows !== res.rows) term.resize(res.cols, res.rows);
    view.size = res.cols + '/' + res.rows;
  }
  if (res.data) {
    set_terminal_cleared(screen, false);
    // 很多短行会先挤满 xterm 回滚。只有首行确实被挤出时才报告缺口。
    const buffer = term.buffer.normal;
    if (!screen.truncated && term.buffer.active.type === 'normal') {
      view.origin ??= term.registerMarker(-buffer.baseY - buffer.cursorY);
    }
    await new Promise((resolve, reject) => {
      const done = () => {
        clearTimeout(timeout);
        view.events.signal.removeEventListener('abort', done);
        resolve();
      };
      const timeout = setTimeout(() => reject(new Error('终端显示超时')), 15000);
      view.events.signal.addEventListener('abort', done, {once: true});
      term.write(res.data, done);
    });
    if (view.origin?.isDisposed) {
      if (buffer.baseY >= term.options.scrollback) screen.truncated = true;
      view.origin = null;
    }
  }
  if (screen !== active_screen || view !== screen.view || view.ready) return;
  view.ready = true;
  restore_terminal_position(screen);
}

function terminal_view_changed(screen, raw) {
  if (!screen?.term || screen !== active_screen) return;
  if (!raw || document.hidden) {
    clearTimeout(screen.view.fit_timer);
    return;
  }
  screen.term.refresh(0, screen.term.rows - 1);
  fit_terminal(screen);
}

function can_fit_terminal(screen, view) {
  return screen === active_screen && view === screen.view && view.ready && !view.dragging &&
    !document.hidden && !$('screen').inert && !screen.term.hasSelection() &&
    view.canvas.clientWidth > 0 && view.canvas.clientHeight > 0;
}

// 等拖动、窗口大小和字体变化稳定下来。只读端遵循原进程的列数，不能改变写入端布局。
function fit_terminal(screen, force = false) {
  if (!screen?.term || !can_fit_terminal(screen, screen.view)) return;
  const { view, term, queue } = screen;
  clearTimeout(view.fit_timer);
  view.fit_timer = setTimeout(async () => {
    if (!screen.writable || !can_fit_terminal(screen, view)) return;
    const proposed = screen.fit.proposeDimensions();
    if (!proposed || !Number.isFinite(proposed.cols + proposed.rows)) return;
    const cols = Math.min(1000, proposed.cols), rows = Math.min(500, proposed.rows);
    const size = cols + '/' + rows;
    if (view.size === size && term.cols === cols && term.rows === rows) return;
    if (view.resizing) {
      view.pending_fit = true;
      return;
    }
    view.resizing = true;
    try {
      await queue.writes;
      if (!screen.writable || !can_fit_terminal(screen, view)) return;
      if (term.cols !== cols || term.rows !== rows) term.resize(cols, rows);
      await terminal_request(screen, 'resize', {cols, rows});
      view.size = size;
    } catch (error) {
      if (screen === active_screen && view === screen.view) toast(error.message);
    } finally {
      view.resizing = false;
      if (view.pending_fit && view === screen.view) {
        view.pending_fit = false;
        fit_terminal(screen);
      }
    }
  }, force ? 0 : 65);
}

function terminal_can_type(screen) {
  return screen === active_screen && screen.view.ready && screen.writable && screen.queue.writable &&
    !screen.term.options.disableStdin && !screen.locked && !screen.retiring && !screen.exited && !screen.controlling;
}

function install_terminal_input(screen) {
  const { term, view, queue } = screen;
  const signal = view.events.signal;
  const capture = {capture: true, signal};
  let composing = false, confirm_enter = false, guard_until = 0;
  // xterm 负责唯一一次上屏。候选确认键在 Windows 上可能在 compositionend 后再派发。
  term.textarea.addEventListener('compositionstart', () => {
    composing = true;
    confirm_enter = false;
  }, capture);
  term.textarea.addEventListener('compositionend', () => {
    composing = false;
    guard_until = confirm_enter ? performance.now() + 60 : 0;
  }, capture);
  term.textarea.addEventListener('keyup', event => {
    if (event.key === 'Enter' || event.code === 'Enter') guard_until = 0;
  }, capture);
  term.textarea.addEventListener('blur', () => {
    composing = confirm_enter = false;
    guard_until = 0;
  }, {signal});
  term.attachCustomKeyEventHandler(event => {
    if (event.type !== 'keydown') return true;
    const enter = event.key === 'Enter' || event.code === 'Enter' || event.code === 'NumpadEnter';
    if (composing || event.isComposing || event.keyCode === 229) {
      if (enter || event.keyCode === 229 && !event.code) confirm_enter = true;
      return false;
    }
    const key = event.key.toLowerCase();
    const ctrl = event.ctrlKey && !event.altKey && !event.metaKey;
    if (ctrl && key === 'v') return false;
    let action;
    if (enter && performance.now() < guard_until) {
      guard_until = 0;
    } else if (enter && event.shiftKey && !event.altKey && !event.ctrlKey && !event.metaKey) {
      const newline = screen.runtime === 'codex' ? CODEX_NEWLINE : screen.runtime === 'dsh' ? '\x1b[13;2u' : '\x1b\r';
      action = () => terminal_can_type(screen) && queue_input(queue, newline);
    } else if (ctrl && key === 'c' && term.hasSelection()) {
      action = () => navigator.clipboard.writeText(term.getSelection());
    } else if (ctrl && key === 'f') {
      action = () => show_terminal_find(screen);
    } else if (ctrl && ['+', '=', '-', '0'].includes(key)) {
      action = () => terminal_zoom(screen, key === '0' ? 0 : key === '-' ? -1 : 1);
    } else {
      return true;
    }
    event.preventDefault();
    event.stopPropagation();
    if (action) run_action(action);
    return false;
  });
  // 普通滚动、鼠标上报和 Shift 选区由 xterm 按实际鼠标模式处理，避免额外滚动一次。
  view.canvas.addEventListener('wheel', event => {
    if (!event.ctrlKey || !event.deltaY || term.modes.mouseTrackingMode !== 'none') return;
    event.preventDefault();
    event.stopPropagation();
    terminal_zoom(screen, event.deltaY < 0 ? 1 : -1);
  }, {capture: true, passive: false, signal});
  view.canvas.addEventListener('dragover', event => event.preventDefault(), capture);
  for (const type of ['paste', 'drop']) {
    view.canvas.addEventListener(type, event => {
      event.preventDefault();
      event.stopImmediatePropagation();
      if (composing || !terminal_can_type(screen)) return;
      run_action(() => terminal_paste(screen, event.clipboardData || event.dataTransfer, type === 'drop'));
    }, capture);
  }
  term.onData(data => {
    if (view !== screen.view || !terminal_can_type(screen)) return;
    set_terminal_cleared(screen, false);
    if (data === '\r' && queue.chat.raw) {
      const command = cli_prompt(screen, cli_rows(screen));
      if (['/usage', '/model', '/balance', '/status'].includes(command)) note_manual_command(screen, command);
    }
    queue_input(queue, data);
  });
}

async function terminal_paste(screen, transfer, drop) {
  if (!transfer) return;
  const { term, queue } = screen;
  const generation = queue.generation;
  if (transfer.files.length) {
    // 事件结束后浏览器会收回文件列表，先取出文件对象再排队。
    const files = Array.from(transfer.files);
    try {
      const sent = await queue_input(queue, async () => {
        const paths = await file_drop_paths(screen, files);
        if (term !== screen.term || generation !== queue.generation || !terminal_can_type(screen) || !queue.chat.raw)
          throw new Error('终端状态已变化');
        if (paths.length !== files.length || paths.some(path => !path || /["\x00-\x1f\x7f-\x9f]/.test(path)))
          throw new Error('文件路径无效');
        term.focus();
        const text = paths.map(path => '"' + path + '"').join(' ');
        return chat_input(screen.runtime, text, term.modes.bracketedPasteMode);
      });
      if (!sent) throw new Error('终端状态已变化');
      return true;
    } catch (error) {
      toast(error.message + '，已取消后续排队输入');
      return false;
    }
  }
  let text = transfer.getData('text/plain');
  if (drop && /^[a-z]:[\\/][^\r\n"]+$/i.test(text)) {
    text = '"' + text + '"';
  }
  if (!text) return;
  if (/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/.test(text)) return toast('粘贴内容含终端控制字符，已取消');
  const brackets = term.modes.bracketedPasteMode;
  if (!brackets && /[\r\n\t]/.test(text)) return toast('终端未开启安全粘贴，已阻止多行或制表符输入');
  term.focus();
  // Codex 的 Win32 按键与 dsh 首页的首个换行须按各自模式处理，整段占用同一个写队列。
  return queue_input(queue, chat_input(screen.runtime, text.replace(/\r\n?/g, '\n'), brackets));
}

// 按软折行拼回一条逻辑行。查找和文件链接共用同一套 UTF-16 索引到终端单元格的映射。
function terminal_logical_line(buffer, start) {
  let text = '', end = start;
  do {
    const wrapped = buffer.getLine(end + 1)?.isWrapped;
    text += buffer.getLine(end).translateToString(!wrapped);
    end++;
  } while (end < buffer.length && buffer.getLine(end).isWrapped);
  return {text, start, end};
}

function terminal_match_cells(term, row, match) {
  const buffer = term.buffer.active;
  let offset = 0, first;
  for (let y = row.start; y < row.end; y++) {
    const line = buffer.getLine(y);
    for (let x = 0; x < term.cols; x++) {
      const cell = line.getCell(x);
      const width = cell.getWidth();
      if (!width) continue;
      offset += cell.getChars().length || 1;
      if (offset <= match.index) continue;
      first ??= {x, y};
      if (offset >= match.index + match[0].length) return {first, last: {x: x + width - 1, y}};
    }
  }
}

function install_terminal_links(screen) {
  const { term } = screen;
  // 只识别文件名、相对路径与本机盘符路径；解析和悬停都不读取文件。
  const pattern = /(?:^|(?<=[\s("'‘“]))((?:[a-z]:[\\/][^<>:"|?*\r\n]+?|(?:[\p{L}\p{N}_.-]+[\\/])*[\p{L}\p{N}_.-]+)\.[a-z0-9_-]{1,16})(?::(\d+)(?::\d+)?)?(?=$|[\s)"',;‘’“”。，])/giu;
  term.registerLinkProvider({
    provideLinks(number, done) {
      const buffer = term.buffer.active;
      let start = number - 1;
      if (!buffer.getLine(start)) return done([]);
      while (start > 0 && buffer.getLine(start).isWrapped) start--;
      const row = terminal_logical_line(buffer, start);
      const links = [];
      for (const match of row.text.matchAll(pattern)) {
        const cells = terminal_match_cells(term, row, match);
        if (!cells || cells.first.y >= number || cells.last.y < number - 1) continue;
        const { first, last } = cells;
        links.push({
          text: match[0],
          range: {start: {x: first.x + 1, y: first.y + 1}, end: {x: last.x + 1, y: last.y + 1}},
          activate(event) {
            if (event.button !== 0 || event.shiftKey || term.hasSelection() || screen !== active_screen ||
                screen.term !== term || term.modes.mouseTrackingMode !== 'none') return;
            run_action(() => open_project_file(screen, match[1], Number(match[2]) || 1));
          },
        });
      }
      done(links);
    },
  });
}

function show_terminal_find(screen) {
  const find = screen.view.find;
  find.parentElement.hidden = false;
  find.focus();
  find.select();
}

function terminal_search(screen, step) {
  const { term, view } = screen;
  const buffer = term.buffer.active;
  term.clearSelection();
  const query = view.find.value;
  view.count.textContent = '';
  if (!query) return;
  const escaped = query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const pattern = new RegExp(escaped, view.exact ? 'gu' : 'giu');
  const target = step ? view.index + step : 0;
  let count = 0, first, last, selected;
  for (let y = 0; y < buffer.length;) {
    const row = terminal_logical_line(buffer, y);
    y = row.end;
    for (const match of row.text.matchAll(pattern)) {
      last = {row, match, index: count};
      first ??= last;
      if (count === target) selected = last;
      count++;
    }
  }
  selected ??= target < 0 ? last : first;
  view.index = selected?.index ?? 0;
  view.count.textContent = selected ? (view.index + 1) + '/' + count : '无匹配';
  if (!selected) return;
  const cells = terminal_match_cells(term, selected.row, selected.match);
  if (!cells) return;
  const { first: start, last: end } = cells;
  term.select(start.x, start.y, (end.y - start.y) * term.cols + end.x - start.x + 1);
  if (start.y < buffer.viewportY || end.y >= buffer.viewportY + term.rows) {
    term.scrollToLine(Math.max(0, start.y - Math.floor(term.rows / 3)));
  }
}

function terminal_zoom(screen, change) {
  const { term, queue } = screen;
  queue.font_size = change ? Math.max(9, Math.min(32, term.options.fontSize + change)) : 14;
  term.options.fontSize = queue.font_size;
  setText(screen.view.zoom, queue.font_size + 'px');
  fit_terminal(screen);
  term.focus();
}

function set_terminal_cleared(screen, cleared) {
  const view = screen.view;
  if (view.cleared === cleared) return;
  view.cleared = cleared;
  view.canvas.classList.toggle('terminal-cleared', cleared);
  setText(view.clear, cleared ? '还原' : '清屏');
}

function clear_terminal_scrollback(screen) {
  const { term } = screen;
  if (term.buffer.active.type !== 'normal') return toast('退出全屏程序后可清除回滚');
  const limit = term.options.scrollback;
  term.clearSelection();
  term.scrollToBottom();
  // 仅缩减本地缓存，保留当前屏的每行、光标位置和模式。绝不向 CLI 写入清屏序列。
  term.options.scrollback = 0;
  term.options.scrollback = limit;
  term.refresh(0, term.rows - 1);
  term.focus();
  toast('已清除本次显示的回滚，CLI 会话历史不变');
}

function terminal_toolbar(screen) {
  const { term, queue, view } = screen;
  const bar = el('div', 'terminal-bar');
  bar.setAttribute('role', 'group');
  bar.setAttribute('aria-label', '终端工具');
  function control(id, text, title, action) {
    const node = el('button', '', text);
    node.type = 'button';
    node.id = 'terminal-' + id;
    node.title = title;
    node.setAttribute('aria-label', title);
    node.onclick = action;
    return node;
  }
  const search = el('div', 'terminal-search');
  search.hidden = true;
  view.index = 0;
  view.find = el('input');
  view.find.type = 'search';
  view.find.id = 'terminal-find';
  view.find.placeholder = '查找终端输出';
  view.find.setAttribute('aria-label', '查找终端输出');
  view.count = el('small');
  view.count.setAttribute('role', 'status');
  const close = () => {
    search.hidden = true;
    term.clearSelection();
    term.focus();
  };
  view.find.oninput = () => terminal_search(screen, 0);
  view.find.onkeydown = event => {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape') close();
    else if (event.key === 'Enter') terminal_search(screen, event.shiftKey ? -1 : 1);
    else return;
    event.preventDefault();
  };
  const exact = control('case', 'Aa', '区分大小写', () => {
    view.exact = !view.exact;
    exact.setAttribute('aria-pressed', String(view.exact));
    terminal_search(screen, 0);
  });
  exact.setAttribute('aria-pressed', 'false');
  search.append(view.find, view.count, exact,
    control('previous', '↑', '上一个匹配', () => terminal_search(screen, -1)),
    control('next', '↓', '下一个匹配', () => terminal_search(screen, 1)),
    control('close-find', '×', '关闭查找', close));
  const font = el('select');
  font.id = 'terminal-font';
  font.setAttribute('aria-label', '终端字体');
  for (const [label, family] of TERMINAL_FONTS) font.add(new Option(label, family));
  font.selectedIndex = queue.font || 0;
  font.onchange = () => {
    queue.font = font.selectedIndex;
    term.options.fontFamily = font.value;
    fit_terminal(screen);
    term.focus();
  };
  view.zoom = control('reset', term.options.fontSize + 'px', '重置字号 (Ctrl+0)', () => terminal_zoom(screen, 0));
  view.clear = control('clear', '清屏', '临时隐藏画面，收到新输出后还原', () => {
    set_terminal_cleared(screen, !view.cleared);
    term.focus();
  });
  bar.append(control('search', '查找', '查找终端输出 (Ctrl+F)', () => show_terminal_find(screen)),
    font, control('smaller', '−', '缩小字号', () => terminal_zoom(screen, -1)), view.zoom,
    control('larger', '+', '放大字号', () => terminal_zoom(screen, 1)), el('span', 'spacer'), view.clear,
    control('scrollback', '清回滚', '清除本次显示的回滚，保留当前屏与 CLI 历史', () => clear_terminal_scrollback(screen)),
    search);
  return bar;
}
