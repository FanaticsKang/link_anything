"""wbmark.py：HTML→markdown 还原器（纯函数，无 IO）。

把 WorkBuddy 回复容器的 innerHTML 还原成 ZCode 可直接使用的 markdown，
给桥接驱动当输出件。只实现约定标签，其余未知标签一律降级为纯文本（标签
本身透明、只留内容）；实体解码由 HTMLParser 的 convert_charrefs 自带
（等价 html.unescape 语义）。规则：

- 块级 h1~h6/p 按块分段，块间空行，标题加 # 前缀；
- 行内 strong/em/a 直接换 **、*、[]() 标记，两个已闭合标记相邻时中间补
  一个空格，防 ** 与 * 拼出 *** 边界歧义；
- pre/code 进围栏缓冲，输出 ``` 围栏（pre 内标签一律透明）；
- ul/ol 靠解析栈处理嵌套：li 前缀（- 或 n.）由栈深推缩进，嵌套列表的
  渲染行带绝对缩进后挂到外层 li 的续行；
- table 收集 tr/th/td 成行后拼管道表，首行后插 |---| 分隔行。
"""
from html.parser import HTMLParser

__all__ = ['html_to_markdown']

# 标签 → 标题级别
_HEADING_LEVELS = {'h1': 1, 'h2': 2, 'h3': 3, 'h4': 4, 'h5': 5, 'h6': 6}

# 列表标签 → 是否有序
_ORDERED = {'ul': False, 'ol': True}


class _Converter(HTMLParser):
    """事件驱动的还原器：块级产物进 _out，行内文本攒在 _buf。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._out = []          # 已完成的 markdown 块
        self._buf = []          # 当前行内文本片段（段落/标题/单元格/li 头共用）
        self._marks = []        # 未闭合的行内标记（strong/em/a）
        self._href = ''         # 最近打开的 <a> 的 href
        self._in_pre = False    # 围栏模式：<pre> 内数据原样收集
        self._pre = []          # 围栏原始文本片段
        self._lists = []        # 列表上下文栈：{'ordered': bool, 'items': [...]}
        self._item = None       # 正在收集的 li：{'head': str, 'tail': [str]}
        self._rows = None       # 表格行集合，None 表示不在表里
        self._row = None        # 正在收集的 tr

    def result(self):
        """全部块用空行拼接的最终 markdown。"""
        return '\n\n'.join(self._out)

    def close(self):
        """解析收尾：未闭合的 pre/li/列表也按既有内容落位。"""
        super().close()
        if self._in_pre:
            self._close_pre()
        self._flush_para()
        while self._lists:
            self._close_list()

    # ---- HTMLParser 事件 ----

    def handle_starttag(self, tag, attrs):
        if self._in_pre:
            return                                  # 围栏里标签一律透明
        if tag in _HEADING_LEVELS or tag == 'p':
            self._flush_para()                      # 新块开始，先收口前文
        elif tag == 'pre':
            self._flush_para()
            self._in_pre = True
            self._pre = []
        elif tag in _ORDERED:
            self._open_list(_ORDERED[tag])
        elif tag == 'li':
            self._open_item()
        elif tag == 'table':
            self._flush_para()
            self._rows = []
        elif tag == 'tr':
            self._flush_para()
            self._row = []
        elif tag in ('th', 'td'):
            self._flush_para()                      # 单元格从空白缓冲开始
        elif tag == 'strong':
            self._open_mark('**')
        elif tag == 'em':
            self._open_mark('*')
        elif tag == 'a':
            self._href = dict(attrs).get('href') or ''
            self._open_mark('[')
        # 其余标签：未知 → 透明，只留内容文本

    def handle_endtag(self, tag):
        if self._in_pre:
            if tag == 'pre':
                self._close_pre()
            return                                  # 围栏里其它标签透明
        if tag in _HEADING_LEVELS:
            text = self._inline_text()
            if text:
                self._emit_block('#' * _HEADING_LEVELS[tag] + ' ' + text)
        elif tag == 'p':
            self._flush_para()
        elif tag == 'pre':
            self._close_pre()                       # 容错：孤立的 </pre>
        elif tag in _ORDERED:
            self._close_list()
        elif tag == 'li':
            self._close_item()
        elif tag == 'table':
            self._close_table()
        elif tag == 'tr':
            if self._rows is not None and self._row is not None:
                self._rows.append(self._row)
            self._row = None
        elif tag in ('th', 'td'):
            if self._row is not None:
                self._row.append(self._cell_text())
            self._reset_inline()
        elif tag == 'strong':
            self._close_mark('**')
        elif tag == 'em':
            self._close_mark('*')
        elif tag == 'a':
            self._close_mark('](%s)' % self._href)
        # 其余标签：未知 → 透明

    def handle_data(self, data):
        if self._in_pre:
            self._pre.append(data)                  # 围栏文本原样保留
        else:
            self._buf.append(data)

    # ---- 行内 ----

    def _open_mark(self, marker):
        """行内标记开头：嵌套（标记栈非空）直接拼；与已闭合标记相邻（缓冲以
        * 结尾）时先补一个空格，防 ** 与 * 拼出 *** 边界歧义。"""
        if not self._marks and ''.join(self._buf).endswith('*'):
            self._buf.append(' ')
        self._buf.append(marker)
        self._marks.append(marker)

    def _close_mark(self, closer):
        self._buf.append(closer)
        if self._marks:
            self._marks.pop()

    def _inline_text(self):
        """收口行内缓冲：返回去边空白的拼接文本并清空。"""
        text = ''.join(self._buf).strip()
        self._reset_inline()
        return text

    def _cell_text(self):
        """单元格文本：HTML 里换行等价空格，故折叠成空格再去边空白。"""
        return ' '.join(''.join(self._buf).split('\n')).strip()

    def _reset_inline(self):
        self._buf = []
        self._marks = []

    # ---- 块级 ----

    def _flush_para(self):
        """收口当前行内缓冲：在 li 里进 item，否则非空才成段。"""
        text = self._inline_text()
        if not text:
            return
        if self._item is not None:
            self._append_item_text(text)
        else:
            self._out.append(text)

    def _emit_block(self, text):
        """块级产物落位：在 li 里作当前 item 的续行（补内容缩进），否则入块队列。"""
        if not text:
            return
        if self._item is not None:
            pad = '  ' * len(self._lists)
            self._item['tail'].extend(pad + line for line in text.split('\n'))
        else:
            self._out.append(text)

    def _close_pre(self):
        self._in_pre = False
        text = ''.join(self._pre).strip('\n')
        self._pre = []
        if text:
            self._emit_block('```\n%s\n```' % text)

    def _close_table(self):
        rows, self._rows, self._row = self._rows, None, None
        self._flush_para()                          # 丢掉表内残余空白
        if not rows:
            return
        lines = ['| ' + ' | '.join(rows[0]) + ' |',
                 '|' + '---|' * len(rows[0])]
        for row in rows[1:]:
            lines.append('| ' + ' | '.join(row) + ' |')
        self._emit_block('\n'.join(lines))

    # ---- 列表 ----

    def _open_list(self, ordered):
        self._flush_para()                          # li 内文本先进 item，表外散文本成段
        self._lists.append({'ordered': ordered, 'items': []})

    def _open_item(self):
        if not self._lists:
            return                                  # 孤立 <li>：当普通文本流
        self._flush_para()
        item = {'head': '', 'tail': []}
        self._lists[-1]['items'].append(item)
        self._item = item

    def _close_item(self):
        self._flush_para()                          # 残余文本进当前 item
        self._item = None

    def _close_list(self):
        if not self._lists:
            return                                  # 孤立 </ul>
        ctx = self._lists.pop()
        if not ctx['items']:
            return                                  # 空列表不出块
        indent = '  ' * len(self._lists)            # 弹出后的栈深 = 绝对缩进层级
        lines = []
        for no, item in enumerate(ctx['items'], 1):
            marker = '%d. ' % no if ctx['ordered'] else '- '
            lines.append((indent + marker + item['head']).rstrip())
            lines.extend(item['tail'])              # 续行已带绝对缩进，原样接
        if self._lists:                             # 嵌套列表：挂外层最近 item 的续行
            outer = self._lists[-1]['items']
            if outer:
                outer[-1]['tail'].extend(lines)
                return
        self._out.append('\n'.join(lines))

    def _append_item_text(self, text):
        """文本进当前 li：首个非空文本当 head（跟列表前缀），其余当续行。"""
        if self._item is None or not text:
            return
        if self._item['head'] == '' and not self._item['tail']:
            self._item['head'] = text
        else:
            self._item['tail'].append('  ' * len(self._lists) + text)


def _strip_invisible(text):
    """洗掉 WorkBuddy 答案里的零宽水印：零宽空格（U+200B）与它的实体字面量
    ——反爬水印落在代码里会让答案没法直接用（`__&#8203;main__` 跑不起来）。"""
    for token in ('\u200b', '\ufeff', '&#8203;', '&ZeroWidthSpace;'):
        text = text.replace(token, '')
    return text


def html_to_markdown(html):
    """把 HTML 片段还原成 markdown 文本（纯函数，无 IO，未知标签降级纯文本）。"""
    converter = _Converter()
    converter.feed(html)
    converter.close()
    return _strip_invisible(converter.result())
