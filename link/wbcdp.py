"""CDP 传输层＋WorkBuddy 聊天驱动。

传输层（find_page / CDPPage）：目标发现与按 id 关联的命令收发，不懂上层
聊天页语义。find_page 向 Chrome 调试端口的 /json/list 要目标列表，挑第一个
type 为 page 且 url 含目标特征的 webSocketDebuggerUrl；CDPPage 把
wbws.WSClient 当通道：send 每次自增 id 发 {'id','method','params'}，循环收
帧直到 id 对上——中途到达的无 id 事件通知不是这趟命令的回音，跳过继续等；
收到 error 抛 CDPError。等待响应超时＝整趟 send 失败：超时后流里可能残留半
帧，续读会把余字节错当帧头（wbws 的 recv 语义），所以当场关掉连接作废，
上层换新连接重来，本层不做重试。evaluate 包一层 Runtime.evaluate
(returnByValue=True)，页面脚本抛错（exceptionDetails）转 CDPError。

聊天驱动（SELECTORS / WorkBuddyDriver）：把传输层当通道，驱动 WorkBuddy
聊天页走「连接→新建（续问时跳过）→（有残留时键盘清空）→打字→等按钮启用→发送→
等完成→读回复→关连接」一条流程。选择器集中在 SELECTORS 常量表（值是勘察真实页面后回填
的，逻辑不随值变）。ask 一问一连：等完成期间的轮询每步都是独立 evaluate，
任何一步超时连接都会被传输层作废，所以一问用一条全新连接、完毕（无论成败）
立刻 close，绝不复用。对话同步三层还靠两个侧栏读法：switch_topic(title) 点
侧栏文本匹配条目切回旧话题（找不到返回 False，桥侧据此降级）；
current_topic_title() 读侧栏当前话题条目标题（读不到返回 ''，桥侧用问题前
30 字兜底）——sidebar_item 选择器 W1' 勘察未做、值先空串，两个读法都不开
连接直接报「读不到」。完成信号（W2 逐拍实测）：**回答帧状态行的
cr-collapse--completed 类**——生成中状态行挂 --streaming（深度思考中）、
过程态无 completed 类（继续处理任务过程），都算还在答（忙碌态优先，
此期间文本稳定不得抢答）；挂上 --completed＝答完。状态行不在的界面
版本才落文本稳定兜底（正文连续 stable_seconds 不变即判完，空正文不判
完）。硬超时 total_timeout 到点带 [截断] 标记返回当前内容。纯标准库实现。
"""
import json
import time
import urllib.parse
import urllib.request

from link import wbmark, wbws


class CDPError(Exception):
    """CDP 调用层错误：响应报 error、传输失败、超时作废、响应不是 JSON。"""


class ConnectError(CDPError):
    """连接不上 CDP 端点：发现请求失败、握手失败、找不到目标页面。"""


def find_page(port, url_pattern, timeout=10.0):
    """GET http://127.0.0.1:<port>/json/list，返回第一个匹配页面的调试 ws 地址。

    匹配条件：type=='page' 且 url_pattern 是 entry['url'] 的子串，取第一个。
    连不上、响应不是合法 JSON、没有匹配项，都抛 ConnectError。回环调试端口
    不走系统代理——urllib 默认会读系统代理，常驻代理（Clash 之类）会把回环
    请求路由出去，这里显式建空代理的 opener 直连。
    """
    url = 'http://127.0.0.1:%d/json/list' % port
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            data = resp.read()
    except OSError as exc:                     # URLError/HTTPError/socket 错误都在 OSError 旗下
        raise ConnectError('连不上 CDP 调试端口：%s' % exc) from exc
    try:
        entries = json.loads(data.decode('utf-8'))
    except ValueError as exc:                  # 含 UnicodeDecodeError（也是 ValueError）
        raise ConnectError('/json/list 返回的不是合法 JSON：%s' % exc) from exc
    if not isinstance(entries, list):
        raise ConnectError('/json/list 返回的不是目标列表')
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get('type') != 'page' or url_pattern not in entry.get('url', ''):
            continue
        ws_url = entry.get('webSocketDebuggerUrl')
        if ws_url:
            return ws_url
    raise ConnectError('没有 url 含「%s」的 page 目标' % url_pattern)


class CDPPage:
    """一条 CDP 命令通道：一个 ws 连接上按自增 id 一问一答。"""

    def __init__(self, ws_url, timeout=10.0):
        """解析 ws://host:port/path 并立即完成握手；连不上或握手失败抛 ConnectError。"""
        try:
            parsed = urllib.parse.urlsplit(ws_url)
            port = parsed.port
        except ValueError as exc:              # 端口段不是数字等
            raise CDPError('ws 地址不合法：%s' % ws_url) from exc
        if parsed.scheme != 'ws' or not parsed.hostname or port is None:
            raise CDPError('ws 地址不合法：%s' % ws_url)
        self._ws = wbws.WSClient(parsed.hostname, port, parsed.path or '/', timeout=timeout)
        self._id = 0
        try:
            self._ws.handshake()
        except (wbws.WSError, OSError) as exc:  # handshake 前段的连接错误不包 WSError
            raise ConnectError('CDP websocket 连不上：%s' % exc) from exc

    def send(self, method, params=None):
        """发一条命令并等到它自己的响应，返回 result 字段；失败抛 CDPError。

        无 id 的事件通知（以及迟到的旧响应）不是这趟的回音，跳过继续等；
        响应带 error 抛 CDPError。等待超时视作整趟失败并当场作废连接——
        超时后流里可能残留半帧，续读会错位，上层必须换新连接重发。
        """
        self._id += 1
        req_id = self._id
        request = {'id': req_id, 'method': method, 'params': params or {}}
        try:
            self._ws.send_text(json.dumps(request, ensure_ascii=False))
        except (wbws.WSError, OSError) as exc:
            self._ws.close()                   # 发送半途失败同样会弄脏流，作废
            raise CDPError('发送 %s 失败：%s' % (method, exc)) from exc
        while True:
            try:
                text = self._ws.recv_text()
            except TimeoutError:
                self._ws.close()               # 超时＝连接作废，不得在同一 socket 上续读
                raise CDPError('等待 %s（id=%d）响应超时，连接作废' % (method, req_id)) from None
            except (wbws.WSError, OSError) as exc:
                raise CDPError('等待 %s 响应时连接断开：%s' % (method, exc)) from exc
            try:
                message = json.loads(text)
            except ValueError as exc:
                raise CDPError('收到非 JSON 响应：%r' % text[:200]) from exc
            if not isinstance(message, dict) or message.get('id') != req_id:
                continue                       # 事件通知或别人的响应：不是这趟的回音
            if 'error' in message:
                err = message['error'] if isinstance(message['error'], dict) else {}
                raise CDPError('%s 调用失败：%s' % (method, err.get('message', message['error'])))
            return message.get('result', {})

    def evaluate(self, expr):
        """在页面里执行 JS 表达式并取回值（Runtime.evaluate，returnByValue）。

        exceptionDetails 存在＝页面脚本抛了异常，转成 CDPError；正常时返回
        result.value（无值则为 None）。
        """
        result = self.send('Runtime.evaluate', {'expression': expr, 'returnByValue': True})
        details = result.get('exceptionDetails')
        if details:
            text = details.get('text', details) if isinstance(details, dict) else details
            raise CDPError('Runtime.evaluate 执行抛错：%s' % text)
        return (result.get('result') or {}).get('value')

    def close(self):
        """关掉这条 ws 通道（幂等，重复调用无副作用）。"""
        self._ws.close()


# WorkBuddy 聊天页选择器：值是对真实页面勘察后回填的常量表，逻辑不随值变
SELECTORS = {
    'new_chat': 'button.workspace-new-task-button',   # 侧边栏「新建任务」按钮；找不到＝降级续聊
    'input': '[data-slate-editor="true"]',            # 聊天输入框（Slate 编辑器＝页面唯一 contenteditable）
    'send': 'button.cr-send-button',                  # 发送按钮（aria-label「发送」）
    'replies': '.cr-frame--left',                     # 回答帧（左列气泡）；第 0..N-1 个＝按出现序
    'reply_body': '.cr-agent__content > :last-child',
    # ↑ 回答帧内的正文块（**相对单帧**）：.cr-agent__content 的最后一个子节点是
    #   markdown 正文；它前一个子节点是状态行、它的兄弟节点是消耗页脚——都在
    #   正文之外，不混进答案（W2 实锤）。相对单帧取是刻意的：完成判定与读回都
    #   锚定「本问的第 baseline 帧」（_frame_state）——全文档取「最后一个」在
    #   续问的新帧壳已挂、内容未挂的窗口里会落到上一轮旧正文（真机实锤：第二问
    #   7 秒拿到第一问的答案）
    'busy': '.cr-collapse:not(.cr-collapse--completed)',
    # ↑ 忙碌态（相对单帧）＝该帧状态行还没挂 cr-collapse--completed（W2 逐拍实测：
    #   帧的 data-status 从出生就是 "complete"，不是流式信号；真实信号在
    #   .cr-collapse 状态行——生成中挂 --streaming（深度思考中）、过程态无
    #   completed 类（继续处理任务过程）、完成才挂 --completed。状态行整个
    #   不在的界面版本不误报忙碌，落文本稳定兜底）
    'sidebar_item': '.conversation-item',
    # ↑ 侧栏话题条目（对话同步三层的回切/读标题靠它；W1' 真机勘察定谳）。
    #   值被清空/显式置空时 switch_topic/current_topic_title 不开连接直接报
    #   「读不到」，桥侧回切走降级、标题走 q 前 30 字兜底
    'sidebar_title': '[class*="_titleStatic"]',
    # ↑ 条目里的标题节点（W1' 勘察：CSS-module 散列类 _titleStatic_xxx，属性
    #   包含选择器抗散列后缀变化）。条目全文混着相对时间戳（「12分钟前」，会
    #   随时间变）——标题匹配/读取必须用这个纯标题节点，不能用条目全文
    'sidebar_active': '[class*="_selected_"]',
    # ↑ 当前话题条目的标记（W1' 勘察：当前条目的卡片挂 CSS-module 散列类
    #   _selected_xxx；属性包含选择器抗散列后缀变化）
}


def _js(value):
    """Python 字符串 → JS 字符串字面量：json.dumps 的产物即合法 JS 字面量，
    内嵌引号（如 input 选择器里的 "true"）会被转义。"""
    return json.dumps(value)


def _q_head(question):
    """问题开头（锚定用）：空白折叠成单空格、取前 30 字。答案帧＝「最后一条
    文本含它的右帧」之后的第一条左帧——右帧 innerText 在 JS 侧同样折叠空白后
    indexOf 比对（见 _frame_state）。取 30 字够唯一、又不至于被渲染层的换行/
    折叠差异绊倒。"""
    return ' '.join(str(question).split())[:30]


class WorkBuddyDriver:
    """驱动 WorkBuddy 聊天页回答问题：ask 一次＝一条全新 CDP 连接。"""

    def __init__(self, port=9222, url_pattern='app.asar/renderer', step_timeout=10.0,
                 total_timeout=180.0, stable_seconds=4.0, selectors=None, log=None):
        """selectors 传入时与 SELECTORS 合并，可只覆盖个别键；log 是可选回调
        （收一行文本），桥用它接收「降级续聊」这类驱动侧事件，None＝不记。"""
        self._port = port
        self._url_pattern = url_pattern
        self._step_timeout = step_timeout
        self._total_timeout = total_timeout
        self._stable_seconds = stable_seconds
        self._selectors = dict(SELECTORS)
        if selectors:
            self._selectors.update(selectors)
        self.log = log

    def ask(self, question, new_topic=True):
        """把问题发给 WorkBuddy 聊天页并等回复，返回 markdown 文本。

        new_topic=False 跳过 _click_new_chat（续问：同话题直接打字，对话同步
        三层的第一层）；True＝点新建开新话题（带压缩历史前缀的首条由调用侧拼
        好传进来）。连不上目标页抛 ConnectError；回复还原后 strip 为空抛
        CDPError('没读到回复')。一问一连：本趟无论成败，返回前都 close 掉
        这条连接——传输层的超时语义会让作废连接不可复用，换新连接重来。
        """
        ws_url = find_page(self._port, self._url_pattern, timeout=self._step_timeout)
        page = CDPPage(ws_url, timeout=self._step_timeout)
        try:
            if new_topic:
                self._click_new_chat(page)
            self._type_question(page, question)
            q_head = _q_head(question)
            self._click_send(page)
            truncated = self._wait_completion(page, q_head)
            return self._read_reply(page, truncated, q_head)
        finally:
            page.close()

    # ---- 话题侧栏（对话同步三层的回切与读标题；选择器 W1' 待勘察） ----

    def switch_topic(self, title) -> bool:
        """点侧栏里标题文本匹配的话题条目，切回旧话题；条目不在返回 False（不抛
        ——调用侧据此降级：新建话题＋压缩历史）。sidebar_item 或 sidebar_title
        选择器为空串时同样 False：不开连接、不碰页面。一问一连的同款纪律：
        本趟无论成败都关连接。

        匹配＝条目的标题节点（sidebar_title）文本 trim 后与标题全等——W1'
        真机实锤：条目全文混着相对时间戳（会随时间变），全文匹配永远对不上
        （精确优先，逻辑不随选择器值变）。
        """
        if not self._selectors['sidebar_item'] or not self._selectors['sidebar_title']:
            return False
        ws_url = find_page(self._port, self._url_pattern, timeout=self._step_timeout)
        page = CDPPage(ws_url, timeout=self._step_timeout)
        try:
            found = page.evaluate(
                '(function(){var items=document.querySelectorAll(%s);'
                'for(var i=0;i<items.length;i++){'
                'var t=items[i].querySelector(%s);'
                'if(t&&(t.textContent||"").trim()===%s){items[i].click();return true;}}'
                'return false;})()'
                % (_js(self._selectors['sidebar_item']),
                   _js(self._selectors['sidebar_title']), _js(title)))
            return bool(found)
        finally:
            page.close()

    def current_topic_title(self) -> str:
        """读侧栏当前话题条目的标题文本；读不到返回 ''（调用侧用问题前 30 字
        兜底）。当前条目＝带 sidebar_active 标记（W1' 勘察：卡片挂 CSS-module
        散列 _selected 类）的那个；标题取它的 sidebar_title 节点（条目全文混
        时间戳，不可用）。读不到＝侧栏不在/没有当前条目/标题节点不在，或两个
        侧栏选择器任一为空串（不开连接直接 ''）。一问一连的同款纪律：读完就
        关连接。
        """
        if not self._selectors['sidebar_item'] or not self._selectors['sidebar_title']:
            return ''
        ws_url = find_page(self._port, self._url_pattern, timeout=self._step_timeout)
        page = CDPPage(ws_url, timeout=self._step_timeout)
        try:
            title = page.evaluate(
                '(function(){var items=document.querySelectorAll(%s);'
                'for(var i=0;i<items.length;i++){'
                'if(items[i].querySelector(%s)){'
                'var t=items[i].querySelector(%s);'
                'return t?(t.textContent||"").trim():"";}}'
                'return "";})()'
                % (_js(self._selectors['sidebar_item']),
                   _js(self._selectors['sidebar_active']),
                   _js(self._selectors['sidebar_title'])))
            return title if isinstance(title, str) else ''
        finally:
            page.close()

    # ---- 发问单步 ----

    def _click_new_chat(self, page):
        """点新建对话；按钮不在＝降级续在当前对话（log 给了就记一行），不算错。
        点完歇半秒：从会话视图切到新建落地页时编辑器会被换装（旧元素连字带
        焦点一起卸载），抢在卸载前打字会把字丢掉（W2 实锤）——给换装留时间。"""
        found = page.evaluate(
            '(function(){var el=document.querySelector(%s);'
            'if(el){el.click();return true;}return false;})()'
            % _js(self._selectors['new_chat']))
        if not found and callable(self.log):
            self.log('新建对话按钮找不到，降级续在当前对话')
        time.sleep(0.5)

    def _send_enabled(self, page) -> bool:
        """发送按钮当前是否启用——WorkBuddy 的可靠语义：启用＝输入框 state 里有字
        （空 state 时禁用，与发送中/完成与否无关，两个视图一致，W2 实测）。"""
        return bool(page.evaluate(
            '(function(){var b=document.querySelector(%s);'
            'return !!(b && !b.disabled);})()' % _js(self._selectors['send'])))

    def _press_key(self, page, key, code, vk, modifiers=0):
        """向页面发一对真键盘事件（keyDown＋keyUp）。Slate 编辑器只认输入事件，
        execCommand 式的 selectAll/delete 会打断它的状态与焦点（W2 实锤：
        清空后 insertText 落空）——全选与退格都走 CDP 的 Input 键盘事件。"""
        for kind in ('keyDown', 'keyUp'):
            page.send('Input.dispatchKeyEvent', {
                'type': kind, 'key': key, 'code': code,
                'windowsVirtualKeyCode': vk, 'modifiers': modifiers})

    def _clear_input(self, page):
        """输入框里有上一条残留（发送按钮还亮着）时清空：聚焦→Ctrl+A→退格，
        全走真键盘事件；最多等 2 秒按钮转禁用（state 清空的信号），没转＝
        抛 CDPError 响亮失败。"""
        self._press_key(page, 'a', 'KeyA', 65, modifiers=2)
        self._press_key(page, 'Backspace', 'Backspace', 8)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if not self._send_enabled(page):
                return
            time.sleep(0.05)
        raise CDPError('输入框清空失败')

    def _wait_send_enabled(self, page, seconds) -> bool:
        """最多等 seconds 秒发送按钮转启用——按钮亮＝输入框 state 收到了字
        （两个视图语义一致，W2 实测）。"""
        deadline = time.monotonic() + seconds
        while True:
            if self._send_enabled(page):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def _type_question(self, page, question):
        """聚焦输入框、有残留先清（发送键亮＝state 有字）、Input.insertText 打字，
        并确认字真的落下了：新建对话的换装窗口里第一下可能打在被卸载的旧
        编辑器上——1.5 秒内发送键没亮就重新聚焦再打（最多 3 次；重打前若
        state 里已有半截字，残留清理会先清掉，不黏连）。3 次仍没落下抛
        CDPError。输入框不在抛 CDPError。"""
        for _ in range(3):
            page.evaluate(
                '(function(){var el=document.querySelector(%s);'
                "if(!el){throw new Error('找不到聊天输入框');}"
                'el.focus();return true;})()' % _js(self._selectors['input']))
            if self._send_enabled(page):
                self._clear_input(page)
            page.send('Input.insertText', {'text': question})
            if self._wait_send_enabled(page, 1.5):
                return
        raise CDPError('打字没有落进输入框')

    def _click_send(self, page):
        """点发送按钮：打字后按钮要过一小会儿才启用（React 状态跟上输入有
        窗口，未启用就点会静默落空——W2 实锤），先等它启用（上限
        step_timeout，到点仍没启用抛 CDPError）；按钮不在抛 CDPError。"""
        if not self._wait_send_enabled(page, self._step_timeout):
            raise CDPError('发送按钮一直未启用')
        page.evaluate(
            '(function(){var el=document.querySelector(%s);'
            "if(!el){throw new Error('找不到发送按钮');}"
            'el.click();return true;})()' % _js(self._selectors['send']))

    # ---- 等完成与读回复 ----

    def _count_replies(self, page) -> int:
        """此刻在场的回答帧数量（诊断/测试用；完成判定不再靠它——见 _frame_state）。"""
        return int(page.evaluate(
            'document.querySelectorAll(%s).length' % _js(self._selectors['replies'])) or 0)

    def _frame_state(self, page, q_head):
        """本问答案帧**自己**的状态：{exists, text, busy}。

        锚定法（W 真机实锤，两轮）：**最后一条文本含本问开头（q_head）的
        .cr-frame--right（用户的问题帧）之后的第一条 .cr-frame--left**。
        不按计数/序号——消息列表是虚拟化的（cr-message-list--virtual-anchored），
        旧帧卸载让 .cr-frame--left 的数量/序号都漂，按序号锚定会锚空（第三问
        180 秒硬超时交白卷 '[截断]'）；也不在全文档取「最后一条正文」——续问
        发送后新帧壳先挂、内容块/状态行晚挂，窗口里最后一条正文是**上一轮的
        旧答案**（非空＋稳定＋不忙），稳定兜底会抢答（第二问 7 秒拿到第一问
        的答案）。问题帧与新答案永远在底部、永远挂载；问题帧还没挂＝exists
        False（不回退到上一条右帧——那又回到抢答竞态）。锚定后：帧不在＝等；
        正文空＝等（首字未到）；busy 在本帧上判。q_head＝本问打进去的文本
        开头（空白折叠后），ask() 给。"""
        return page.evaluate(
            '(function(){var frames=document.querySelectorAll(".cr-frame");var anchor=-1;'
            'for(var i=0;i<frames.length;i++){'
            'if(frames[i].classList.contains("cr-frame--right")'
            '&&((frames[i].innerText||"").replace(/\\s+/g," ").indexOf(%s)>=0)){anchor=i;}}'
            'if(anchor<0){return {exists:false,text:"",busy:false};}'
            'for(var j=anchor+1;j<frames.length;j++){'
            'if(!frames[j].classList.contains("cr-frame--left")){continue;}'
            'var f=frames[j];var b=f.querySelector(%s);'
            'return {exists:true,text:(b?(b.innerText||""):""),busy:!!f.querySelector(%s)};}'
            'return {exists:false,text:"",busy:false};})()'
            % (_js(q_head), _js(self._selectors['reply_body']), _js(self._selectors['busy'])))

    def _wait_completion(self, page, q_head):
        """等回复写完，返回是否硬超时截断。一切判据锚定本问的答案帧
        （_frame_state：最后一条含本问开头的右帧之后的第一条左帧）。

        完成信号（W2 逐拍实测于真实页）：答案帧出现之后看它自己的忙碌态——
        busy 命中＝帧的状态行还没挂 cr-collapse--completed＝还在答（深度思考
        中／继续处理任务过程都算），此期间文本稳定兜底不得抢答；状态行挂上
        --completed＝答完。状态行不在的界面版本才允许文本稳定兜底：本帧正文
        innerText 连续 stable_seconds 不变即判完——**正文为空时两条判据都
        不生效**（帧已挂、首字未到≠答完，空正文稳定 4 秒会被当成答完而交白
        卷——W2 实锤）。答案帧还没出现（排队／首字未到）时同样一直等到
        total_timeout 用尽＝截断。轮询里每步 evaluate 的超时都是构造时的
        step_timeout。
        """
        deadline = time.monotonic() + self._total_timeout
        poll = max(0.02, min(0.25, self._stable_seconds / 5.0))
        seen_busy = False
        last_text = None
        last_change = time.monotonic()
        while True:
            if time.monotonic() >= deadline:
                return True                 # 硬超时：截断
            state = self._frame_state(page, q_head)
            if state['exists']:
                busy = bool(state['busy'])
                if busy:
                    seen_busy = True
                text = state['text']
                if text.strip():            # 空正文＝首字未到：不判完，继续等
                    if not busy and seen_busy:
                        return False        # busy 见过命中后转空：答完
                    if text != last_text:
                        last_text = text
                        last_change = time.monotonic()
                    elif not busy and time.monotonic() - last_change >= self._stable_seconds:
                        return False        # 文本稳定：答完（兜底，busy 亮着不生效）
            remaining = deadline - time.monotonic()
            time.sleep(min(poll, remaining) if remaining > 0 else 0.0)

    def _read_reply(self, page, truncated, q_head):
        """读**本问答案帧**正文的 innerHTML 还原成 markdown（锚定法同
        _frame_state：最后一条含本问开头的右帧之后的第一条左帧；状态行与
        消耗页脚在正文节点之外，不会混进答案）；strip 后为空抛
        CDPError('没读到回复')。截断时在结尾补 '\\n\\n[截断]' 标记。"""
        html = page.evaluate(
            '(function(){var frames=document.querySelectorAll(".cr-frame");var anchor=-1;'
            'for(var i=0;i<frames.length;i++){'
            'if(frames[i].classList.contains("cr-frame--right")'
            '&&((frames[i].innerText||"").replace(/\\s+/g," ").indexOf(%s)>=0)){anchor=i;}}'
            'if(anchor<0){return "";}'
            'for(var j=anchor+1;j<frames.length;j++){'
            'if(!frames[j].classList.contains("cr-frame--left")){continue;}'
            'var b=frames[j].querySelector(%s);return b?(b.innerHTML||""):"";}'
            'return "";})()'
            % (_js(q_head), _js(self._selectors['reply_body'])))
        text = wbmark.html_to_markdown(html if isinstance(html, str) else '')
        if truncated:
            text += '\n\n[截断]'
        text = text.strip()
        if not text:
            raise CDPError('没读到回复')
        return text
