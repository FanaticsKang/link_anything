"""本机终端视图的浏览器回归，使用临时项目、ConPTY 和随工作台发布的 xterm。"""
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from link.adapters import codex
from tests.uichrome import UiChromeCase, cdp


@unittest.skipUnless(sys.platform == 'win32' and importlib.util.find_spec('winpty'), '需要 Windows ConPTY')
class TestTerminalView(UiChromeCase):
    def setUp(self):
        self.enterContext(patch.object(codex, 'read_quota', return_value=''))
        self.start_ui()
        self.page = cdp.CDPPage(cdp.find_page(self.port, '', timeout=10), timeout=10)
        self.addCleanup(self.page.close)
        self.page.send('Page.navigate', {'url': self.server.workspace_url})
        self.wait("!!document.querySelector('[data-runtime=claude]')")
        self.click('#pick')
        self.js("$('fields').querySelector('input').value = " + json.dumps(self._tmp.name))
        self.click('#apply')
        self.wait("!$('dialog').open && !!document.querySelector('.root')")

    def start(self, script="print('READY'); input()", runtime='claude'):
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-X', 'utf8', '-c', script]):
            self.click('[data-runtime=' + runtime + ']')
            self.wait("active_screen?.writable && document.querySelector('.xterm-rows').textContent.includes('READY')")
        self.click('#show-terminal')
        # 隔离自动化窗口触发的焦点上报，避免它与键入内容混淆。
        self.write('\x1b[?1004l')
        # 只截取 HTTP 输入边界上的序号与数据，不让测试控制符进入宿主程序。
        self.js(r"""
            const received = [], sizes = [], service = api;
            api = async (path, params) => {
              if (path === 'terminal/input') {
                received.push(params);
                return {seq: params.seq};
              }
              if (path === 'terminal/resize') sizes.push([params.cols, params.rows]);
              return service(path, params);
            };
            const terminal = active_screen.term;
            function key(key, keyCode, options = {}) {
              terminal.textarea.dispatchEvent(new KeyboardEvent('keydown',
                {bubbles: true, cancelable: true, key, keyCode, ...options}));
            }
            function paste(value, type = 'paste') {
              const data = new DataTransfer();
              data.setData('text/plain', value);
              const ev = type === 'drop' ? new DragEvent(type, {dataTransfer: data, bubbles: true}) :
                new ClipboardEvent(type, {clipboardData: data, bubbles: true});
              terminal.textarea.dispatchEvent(ev);
            }
        """)
        self.wait("document.activeElement === terminal.textarea")
        self.settle()

    def settle(self):
        self.js("window.settled = false; setTimeout(() => active_screen.queue.writes.then(() => settled = true), 150)")
        self.wait("settled")

    def write(self, data):
        self.js("window.written = false; active_screen.term.write(" + json.dumps(data) + ", () => written = true)")
        self.wait("written")

    def inputs(self):
        self.settle()
        return self.js("received.map(p => p.data)")

    def test_pty_text_and_cell_width_are_independent(self):
        sample = '中e\u0301👩‍💻▓▒─🙂'
        self.start(f"import sys; print('READY'); sys.stdout.write({sample!r}); input()")
        item = self.server.terminals._get(self.js('current'))
        with item.changed:
            self.assertIn(sample, ''.join(item.chunks))
        self.write('\x1b[2J\x1b[H中e')
        self.write('\u0301👩‍')
        self.write('💻▓▒─🙂')
        self.assertEqual(self.js("terminal.buffer.active.cursorX"), 10)
        self.assertEqual(self.js("terminal.buffer.active.getLine(0).getCell(3).getChars()"), '👩‍💻')
        self.js("terminal.select(0, 0, 10)")
        self.assertEqual(self.js("terminal.getSelection()"), sample)
        self.write('\r\n❤️👍🏽🇨🇳')
        self.assertEqual(self.js("terminal.buffer.active.cursorX"), 6)

    def test_split_control_sequences_and_alternate_screen(self):
        self.start()
        self.write('\x1b[2J\x1b[Hprogress\r\x1b[2K\x1b[3')
        self.write('2m▓▒\x1b[0m\x1b]52;c;SGk=')
        self.write('\x07\x1b]8;;https://example.invalid\x07OK\x1b]8;;\x07\x1b[?10')
        self.write('49hFULL')
        self.assertEqual(self.js("terminal.buffer.active.type"), 'alternate')
        self.write('\x1b[?1049l')
        self.assertEqual(self.js("terminal.buffer.normal.getLine(0).translateToString(true)"), '▓▒OK')
        self.assertEqual(self.js("terminal.buffer.normal.getLine(0).getCell(0).getFgColor()"), 2)
        self.assertEqual(self.inputs(), [])

    def test_hidden_resize_deferred_during_selection_and_coalesced(self):
        self.start()
        self.js("sizes.length = 0; terminal.select(0, 0, 5); $('screen').style.right = '120px'")
        self.settle()
        self.assertEqual(self.js("sizes"), [])
        self.assertEqual(self.js("terminal.getSelection()"), 'READY')
        self.js("terminal.clearSelection()")
        self.wait("sizes.length === 1")
        self.click('#show-chat')
        self.js("sizes.length = 0; $('screen').style.right = '20px'; fit_terminal(active_screen)")
        self.settle()
        self.assertEqual(self.js("sizes"), [])
        self.click('#show-terminal')
        self.js("for (let i = 0; i < 15; i++) fit_terminal(active_screen)")
        self.settle()
        self.assertEqual(self.js("sizes"), self.js("[[terminal.cols, terminal.rows]]"))

    def test_switch_restores_scrolled_output_and_selection(self):
        self.start("for i in range(95): print('row', i)\nprint('READY'); input()")
        self.js("terminal.scrollToLine(10); terminal.select(0, 10, 6)")
        expected = self.js("terminal.getSelection()")
        self.assertEqual(expected, 'row 10')
        self.click('.new')
        self.click('.leaf.claude')
        self.wait("active_screen?.writable && active_screen.term !== terminal")
        self.settle()
        self.assertEqual(self.js("active_screen.term.buffer.normal.viewportY"), 10)
        self.assertEqual(self.js("active_screen.term.getSelection()"), expected)
        self.assertEqual(self.js("document.querySelectorAll('.terminal-bar').length"), 1)

    def test_ime_commit_cancel_and_shortcuts(self):
        self.start(runtime='dsh')
        self.js(r"""
            function compose(text) {
              const fire = (name, data) => terminal.textarea.dispatchEvent(
                new CompositionEvent(name, {bubbles: true, data}));
              fire('compositionstart', '');
              fire('compositionupdate', 'ni');
              key('Enter', 229, {isComposing: true});
              terminal.textarea.value = text;
              fire('compositionend', text);
              key('Enter', 13);
              terminal.textarea.dispatchEvent(new KeyboardEvent('keyup', {key: 'Enter', keyCode: 13, bubbles: true}));
            }
            compose('你');
        """)
        self.assertEqual(self.inputs(), ['你'])
        self.js("terminal.textarea.value = ''; compose('')")
        self.assertEqual(self.inputs(), ['你'])
        self.js("key('Enter', 13, {shiftKey: true}); key('ArrowUp', 38); key('Tab', 9); key('Escape', 27); key('Enter', 13)")
        self.assertEqual(self.inputs()[1:], ['\x1b[13;2u', '\x1b[A', '\t', '\x1b', '\r'])

    def test_chromium_composition_commits_only_once(self):
        self.start()
        self.page.send('Input.imeSetComposition', dict(text='zhong', selectionStart=5, selectionEnd=5))
        self.page.send('Input.insertText', dict(text='中'))
        self.assertEqual(self.inputs(), ['中'])
        self.js("key('Enter', 13, {shiftKey: true})")
        self.assertEqual(self.inputs(), ['中', '\x1b\r'])

    def test_unknown_ime_confirmation_and_fast_next_enter(self):
        self.start()
        self.js("""
            const target = terminal.textarea;
            target.dispatchEvent(new CompositionEvent('compositionstart', {bubbles: true}));
            key('Process', 229, {isComposing: true});
            target.value = '文';
            target.dispatchEvent(new CompositionEvent('compositionend', {data: '文', bubbles: true}));
            key('Enter', 13);
            target.dispatchEvent(new KeyboardEvent('keyup', {key:'Enter', bubbles:true}));
        """)
        self.assertEqual(self.inputs(), ['文'])
        self.js("key('Enter', 13)")
        self.assertEqual(self.inputs(), ['文', '\r'])

    def test_unknown_input_delivery_times_out_and_retries_only_the_same_chunk(self):
        self.start()
        self.js("""
            api = service;
            const request_fetch = window.fetch, deadline = AbortSignal.timeout;
            AbortSignal.timeout = () => deadline.call(AbortSignal, 10);
            window.fetch = (path, options) => {
              if (path !== '/api/terminal/input') return request_fetch(path, options);
              received.push(JSON.parse(options.body));
              if (!options.signal) return Promise.reject(new TypeError('no timeout'));
              return new Promise((resolve,reject) =>
                options.signal.addEventListener('abort', () => reject(options.signal.reason)));
            };
            queue_input(active_screen.queue, 'x'.repeat(2000), () => true);
        """)
        self.assertEqual(self.inputs(), ['x' * 1024, 'x' * 1024])
        self.assertTrue(self.js("received[0].seq === received[1].seq"))
        self.assertIn('未确认', self.js("$('toast').textContent"))

    def test_paste_is_serial_and_disabled_without_brackets(self):
        self.start()
        self.js(r"paste('one\r\ntwo'); paste('one\tmore'); paste('\x1b[201~run')")
        self.assertEqual(self.inputs(), [])
        self.write('\x1b[?2004h')
        self.js(r"paste('🙂'.repeat(2050) + '\r\na\tb'); key('Enter', 13)")
        pieces = self.inputs()
        self.assertEqual(''.join(pieces[:-1]), '\x1b[200~' + '🙂' * 2050 + '\ra\tb\x1b[201~')
        self.assertEqual(pieces[-1], '\r')
        self.assertTrue(all(0 < len(part) <= 1024 for part in pieces))
        self.assertEqual(self.js("received.every((p, i) => p.seq === received[0].seq + i)"), True)

    def test_codex_newline_and_cancelled_input_do_not_cross_generation(self):
        self.start(runtime='codex')
        self.js("key('Enter', 13, {shiftKey: true})")
        self.assertEqual(self.inputs(), ['\x1b[74;36;10;1;8;1_\x1b[74;36;10;0;8;1_'])
        self.js("""
            received.length = 0;
            const before = api;
            api = async (path, params) => {
              if (path === 'terminal/input') freeze_screen();
              return before(path, params);
            };
            queue_input(active_screen.queue, 'a'.repeat(2048), () => true);
        """)
        self.assertEqual(self.inputs(), ['a' * 1024])

    def test_late_poll_cannot_undo_frozen_writer(self):
        self.start()
        self.js("""
            const poll_api = api;
            let release;
            api = (path, params) => path !== 'terminal/read' ? poll_api(path, params) :
              new Promise(resolve => { release = () => resolve({generation: params.generation, writable: true,
                exited: false, seq: 0, data: '', next: params.after}); });
        """)
        self.wait("!!release")
        self.js("freeze_screen(); release()")
        self.settle()
        self.assertFalse(self.js("active_screen.writable"))
        self.js("key('Enter', 13); paste('late')")
        self.assertEqual(self.inputs(), [])

    def test_terminal_enter_records_explicit_command_only(self):
        self.start()
        self.js("window.commands = []; window.note_manual_command = (screen, value) => commands.push(value)")
        self.write('\x1b[?2004h\x1b[2J\x1b[H────────\r\n❯ /usage\r\n────────\x1b[2;9H')
        self.assertEqual(self.js('commands'), [])
        self.js("key('Enter', 13)")
        self.write('\x1b[2;9H more')
        self.js("key('Enter', 13)")
        self.assertEqual(self.inputs(), ['\r', '\r'])
        self.assertEqual(self.js("commands"), ['/usage'])

    def test_dsh_provider_change_retires_outbox_and_old_usage(self):
        self.start(runtime='dsh')
        self.js("""
            const item = state.terminals.find(t => t.terminal_id === current);
            sync_queues([{...item,selection:{provider:'previous'}}]);
            const chat = active_screen.queue.chat;
            chat.usage = {model:'old'};
            chat.last_panel_quota = 'old';
            chat.draft = 'draft';
            chat.outbox.push('pending');
            sync_queues([{...item,selection:{provider:'new'}}]);
        """)
        self.assertFalse(self.js("!!chat.last_panel_quota || !!chat.usage || !!chat.outbox.length"))
        self.assertEqual(self.js("chat.draft"), "draft\n\npending")
        self.assertEqual(self.inputs(), [])

    def test_search_wrapped_case_sensitive_text_and_copy_interrupt(self):
        self.start()
        self.write('\x1b[2J\x1b[H' + '中' + 'x' * (self.js("terminal.cols") - 3) + 'Word word')
        self.js("key('f', 70, {ctrlKey: true})")
        self.assertTrue(self.js("document.activeElement === $('terminal-find')"))
        self.js("$('terminal-find').value = 'Word'; $('terminal-find').dispatchEvent(new Event('input'))")
        self.assertEqual(self.js("terminal.getSelection()"), 'Word')
        self.click('#terminal-next')
        self.assertEqual(self.js("terminal.getSelection()"), 'word')
        self.click('#terminal-case')
        self.click('#terminal-previous')
        self.assertEqual(self.js("terminal.getSelection()"), 'Word')
        self.js("window.copied = ''; navigator.clipboard.writeText = async text => copied = text; key('c', 67, {ctrlKey:true})")
        self.assertEqual(self.inputs(), [])
        self.assertEqual(self.js("copied"), 'Word')
        self.js("terminal.clearSelection(); key('c', 67, {ctrlKey: true})")
        self.assertEqual(self.inputs(), ['\x03'])

    def test_zoom_resets_font_and_wheel_belongs_to_mouse_program(self):
        self.start()
        self.js("key('=', 187, {ctrlKey: true})")
        self.assertEqual(self.js("terminal.options.fontSize"), 15)
        self.js("key('0', 48, {ctrlKey: true})")
        self.assertEqual(self.js("terminal.options.fontSize"), 14)
        self.js("$('terminal-font').selectedIndex = 1; $('terminal-font').dispatchEvent(new Event('change'))")
        self.assertIn('Consolas', self.js("terminal.options.fontFamily"))
        self.assertTrue(self.js("document.activeElement === terminal.textarea"))
        self.write('\x1b[?1049h\x1b[?1000h\x1b[?1006h')
        self.js("""
            const canvas = document.querySelector('.xterm-screen');
            const box = canvas.getBoundingClientRect();
            canvas.dispatchEvent(new WheelEvent('wheel', {deltaY: 120, clientX: box.left + 8,
              clientY: box.top + 10, bubbles: true, cancelable: true}));
        """)
        self.assertEqual(len(self.inputs()), 1)
        self.assertRegex(self.js('received[0].data'), r'^\x1b\[<65;\d+;\d+M$')

    def test_normal_wheel_and_read_only_keyboard(self):
        self.start()
        self.write('scroll\r\n' * 100)
        self.settle()
        self.js("const box = document.querySelector('.xterm-screen').getBoundingClientRect()")
        self.page.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=self.js('box.left+8'),
                                                       y=self.js('box.top+10'), deltaX=0, deltaY=-120))
        self.wait("terminal.buffer.active.viewportY < terminal.buffer.active.baseY")
        self.server.terminals.set_read_only(self.js('current'), True)
        self.wait("!active_screen.writable")
        self.js("""
            sizes.length = 0;
            $('screen').style.right = '70px';
            key('Enter',13);
            key('Enter',13,{shiftKey:true});
            paste('hidden');
        """)
        self.assertEqual(self.inputs(), [])
        self.assertEqual(self.js("sizes"), [])

    def test_drop_quotes_path_and_never_executes(self):
        self.start()
        self.js(r"paste('C:\\项目 a\\file.txt', 'drop')")
        self.assertEqual(self.inputs(), ['"C:\\项目 a\\file.txt"'])
        self.js(r"paste('C:\\项目 a\\file.txt\r\nrun', 'drop')")
        self.assertEqual(self.inputs(), ['"C:\\项目 a\\file.txt"'])

    def test_browser_file_paste_resolves_only_unique_project_files(self):
        self.start()
        path = Path(self._tmp.name) / 'file name.txt'
        path.write_bytes(b'abc')
        self.js("""
            const files = new DataTransfer();
            files.items.add(new File(['abc'], 'file name.txt'));
            terminal.textarea.dispatchEvent(new ClipboardEvent('paste', {clipboardData: files, bubbles: true}));
        """)
        self.wait("received.length > 0")
        self.assertEqual(self.inputs(), [f'"{path}"'])
        duplicate = path.parent / 'sub' / path.name
        duplicate.parent.mkdir()
        duplicate.write_bytes(b'abc')
        self.js("terminal.textarea.dispatchEvent(new ClipboardEvent('paste', {clipboardData: files, bubbles: true}))")
        self.wait("$('toast').textContent.includes('同名')")
        self.assertEqual(self.inputs(), [f'"{path}"'])

    def start_pending_file_paste(self):
        self.start()
        self.js("""
            const files = new DataTransfer();
            files.items.add(new File(['abc'], 'file name.txt'));
            let complete, fail;
            file_drop_paths = () => new Promise((resolve, reject) => { complete = resolve; fail = reject; });
            terminal.textarea.dispatchEvent(new ClipboardEvent('paste', {clipboardData: files, bubbles: true}));
            key('Enter', 13);
        """)
        self.wait("!!complete")

    def test_enter_waits_for_file_lookup(self):
        self.start_pending_file_paste()
        self.js(r"complete(['C:\\project\\file name.txt'])")
        self.assertEqual(self.inputs(), ['"C:\\project\\file name.txt"', '\r'])

    def test_failed_file_lookup_cancels_queued_enter(self):
        self.start_pending_file_paste()
        self.js("fail(new Error('未找到项目文件'))")
        self.assertEqual(self.inputs(), [])
        self.assertIn('取消', self.js("$('toast').textContent"))

    def test_file_lookup_invalidated_by_view_change_cancels_enter(self):
        self.start_pending_file_paste()
        self.click('#show-chat')
        self.js(r"complete(['C:\\project\\file name.txt'])")
        self.assertEqual(self.inputs(), [])
        self.assertIn('取消', self.js("$('toast').textContent"))

    def test_unsent_large_paste_survives_generation_only_in_same_terminal(self):
        self.start()
        self.click('#show-chat')
        self.js("""
            const data = new DataTransfer();
            data.setData('text/plain', '文'.repeat(4500));
            $('compose').dispatchEvent(new ClipboardEvent('paste', {clipboardData:data, bubbles:true}));
        """)
        self.assertEqual(self.js("$('attachments').childElementCount"), 1)
        item = self.server.terminals._get(self.js('current'))
        with item.changed:
            item.provider.generation += 1
        self.js("run_action(refresh)")
        self.wait("active_screen?.term !== terminal && active_screen?.writable")
        self.assertEqual(self.js("$('attachments').childElementCount"), 1)
        self.assertEqual(self.js("composed_text(active_screen.queue.chat)"), '文' * 4500)
        self.click('.new')
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', "print('SECOND'); input()"]):
            self.click('[data-runtime=claude]')
            self.wait("active_screen?.writable && document.querySelector('.xterm-rows').textContent.includes('SECOND')")
        self.assertEqual(self.js("$('attachments').childElementCount"), 0)
        self.assertEqual(self.js("composed_text(active_screen.queue.chat)"), '')

    def test_link_activation_opens_project_file_only_when_clicked(self):
        self.start()
        self.js("window.opened = []; window.open_project_file = (screen, path, line) => opened.push([path, line])")
        self.write('\x1b[2J\x1b[H检查 src/app.py:23')
        self.js("""
            const box = document.querySelector('.xterm-screen').getBoundingClientRect();
            const point = {x: box.left + 8 * box.width / terminal.cols, y: box.top + 0.5 * box.height / terminal.rows};
        """)
        point = self.js("point")
        self.page.send('Input.dispatchMouseEvent', dict(type='mouseMoved', **point))
        self.settle()
        self.assertEqual(self.js('opened'), [])
        for event in ('mousePressed', 'mouseReleased'):
            self.page.send('Input.dispatchMouseEvent', dict(type=event, button='left', clickCount=1, **point))
        self.assertEqual(self.js('opened'), [['src/app.py', 23]])
        self.assertEqual(self.inputs(), [])

    def test_gap_resets_parser_without_replaying_device_replies(self):
        self.start()
        item = self.server.terminals._get(self.js('current'))
        with item.changed:
            item.chunks.clear()
            item.chunks.append('\x1b[6nGAP')
            item.chars = len(item.chunks[-1])
            item.cursor += 3
            item.changed.notify_all()
        self.wait("active_screen.truncated && $('foot').textContent.includes('截断')")
        self.assertIn('GAP', self.js("document.querySelector('.xterm-rows').textContent"))
        self.assertEqual(self.inputs(), [])

    def test_scrollback_limit_reports_truncation_even_when_pty_buffer_is_complete(self):
        self.start()
        item = self.server.terminals._get(self.js('current'))
        # 短行先挤满浏览器回滚，服务端的字节总数仍低于上限。
        data = '\r\nrow' * 6200 + '\r\nEND'
        with item.changed:
            item.chunks.append(data)
            item.chars += len(data)
            item.cursor += 1
            item.changed.notify_all()
        self.wait("document.querySelector('.xterm-rows').textContent.includes('END')")
        self.assertTrue(self.js("terminal.buffer.normal.length <= terminal.rows + terminal.options.scrollback"))
        self.assertTrue(self.js("active_screen.truncated && $('foot').textContent.includes('截断')"))
        self.js("key('Tab', 9)")
        self.assertEqual(self.inputs(), ['\t'])

    def test_clear_screen_and_scrollback_keep_cli_and_viewport(self):
        self.start()
        self.write(''.join(f'\r\nline {i}' for i in range(80)))
        self.assertTrue(self.js("!!$('terminal-clear') && !!$('terminal-scrollback')"))
        self.click('#terminal-clear')
        self.assertTrue(self.js("terminal.buffer.normal.baseY > 0"))
        self.assertFalse(self.js("document.querySelector('.xterm-rows').checkVisibility({visibilityProperty:true})"))
        self.assertTrue(self.js("document.activeElement === terminal.textarea && "
                                "terminal.textarea.checkVisibility({visibilityProperty:true})"))
        self.click('#terminal-clear')
        self.click('#terminal-scrollback')
        self.assertEqual(self.js("terminal.buffer.normal.baseY"), 0)
        self.assertEqual(self.js("terminal.buffer.normal.getLine(terminal.buffer.normal.cursorY).translateToString(true)"),
                         'line 79')
        self.assertEqual(self.inputs(), [])

    def test_renderer_failure_replays_existing_process_then_stops_on_exit(self):
        self.start("print('READY'); input(); print('DONE')")
        item = self.server.terminals._get(self.js('current'))
        self.js("terminal.write = () => { throw new Error('renderer error') }")
        item.pty.write('x')
        self.wait("active_screen?.term !== terminal && active_screen?.writable", timeout=4)
        self.assertEqual(self.server.terminals.list_terminals()[0]['pid'], item.pty.pid)
        item.pty.write('\r')
        self.wait("$('foot').innerText.includes('进程已退出')")
        self.assertTrue(self.js("active_screen.exited && !active_screen.writable"))
        self.assertIn('DONE', self.js("document.querySelector('.xterm-rows').textContent"))
        self.assertEqual(self.inputs(), [])
