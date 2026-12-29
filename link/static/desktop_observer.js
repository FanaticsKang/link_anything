'use strict';

// 只在观察窗口打开时跟随所选会话，切换后丢弃上一轮迟到的响应。
{
  const panel = $('desktop');
  const title = $('desktop-title');
  const status = $('desktop-status');
  const feed = $('desktop-feed');
  const filter = $('desktop-filter');
  const list = $('desktop-list');
  const count = $('desktop-count');
  const names = {codex: 'ChatGPT Desktop', dsh: 'DSH'};
  const roles = {user: '你', agent: 'Agent', progress: '进度'};
  let rows = [];
  let generation = 0;
  let timer;

  function show_list() {
    const query = filter.value.trim().toLowerCase();
    list.replaceChildren();
    for (const row of rows) {
      const name = names[row.runtime];
      if (![name, row.root, row.sid].some(value => value.toLowerCase().includes(query))) continue;
      const entry = button('', () => follow(row, entry));
      entry.append(el('strong', '', name), el('small', '', new Date(row.updated * 1000).toLocaleString()),
        el('span', '', row.root), el('small', '', row.sid));
      entry.title = row.root + '\n' + row.sid;
      entry.dataset.key = row.key;
      entry.setAttribute('aria-pressed', String(row.key === feed.dataset.key));
      list.append(entry);
    }
    count.textContent = list.childElementCount + ' 条本机记录 · 按最近更新排序';
  }

  function follow(row, entry) {
    const id = ++generation;
    clearTimeout(timer);
    list.querySelector('[aria-pressed=true]')?.setAttribute('aria-pressed', 'false');
    entry.setAttribute('aria-pressed', 'true');
    title.textContent = names[row.runtime] + ' · ' + row.sid;
    feed.dataset.key = row.key;
    feed.replaceChildren();
    status.textContent = '正在读取本机记录…';
    let version = '';
    async function poll() {
      if (!panel.open || id !== generation) return;
      try {
        const result = await api('desktop/observe', {key: row.key, version});
        if (!panel.open || id !== generation) return;
        if (result.turns && result.version !== version) {
          const bottom = !version || feed.scrollHeight - feed.scrollTop - feed.clientHeight < 50;
          const offset = feed.scrollTop;
          feed.replaceChildren(...result.turns.map(turn => {
            const message = el('article', turn.role);
            message.append(el('strong', '', roles[turn.role]), el('div', '', turn.text));
            return message;
          }));
          feed.scrollTop = bottom ? feed.scrollHeight : offset;
          version = result.version || '';
        }
        if (result.status !== 'ready') {
          version = '';
          feed.replaceChildren();
        }
        setText(status, result.reason || '只读观察中 · 每秒检查本机记录' + (result.more ? ' · 仅显示最近消息' : ''));
      } catch (error) {
        if (id === generation) setText(status, '更新中断，正在重试 · ' + error.message);
      }
      if (panel.open && id === generation) timer = setTimeout(poll, 1000);
    }
    poll();
  }

  $('desktop-open').onclick = async () => {
    const id = ++generation;
    panel.showModal();
    filter.value = '';
    filter.focus();
    count.textContent = '正在查找本机会话…';
    title.textContent = '选择会话，只读导入';
    status.textContent = '点选后查看近期输入和回复。仅支持本机有记录的开发会话，DSH 可能包含终端会话。';
    try {
      const result = await api('desktop/observe', {});
      if (!panel.open || id !== generation) return;
      rows = result.sessions;
      show_list();
      if (result.warnings.length) status.textContent = result.warnings.join(' · ');
    } catch (error) {
      if (id === generation) count.textContent = error.message;
    }
  };
  filter.oninput = show_list;
  $('desktop-close').onclick = () => panel.close();
  panel.onclose = () => {
    generation++;
    clearTimeout(timer);
    rows = [];
    list.replaceChildren();
    feed.replaceChildren();
    delete feed.dataset.key;
  };
}
