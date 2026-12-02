"""wbmark.py 测试：标题/段落分块、嵌套列表缩进、代码围栏、管道表格、
行内标记与实体解码、未知标签降级纯文本、空输入。断言逐字对齐 brief；唯一
偏差是行内标记那条走了 brief 授权的逃逸口：相邻标记拼出 *** 边界歧义，
给 *斜* 前后补空格，断言随之逐字对应。"""
import unittest

from link import wbmark


class TestHtmlToMarkdown(unittest.TestCase):

    def test_headings_and_paragraphs(self):
        self.assertEqual(wbmark.html_to_markdown('<h1>标题</h1><p>段落一</p>'), '# 标题\n\n段落一')
        self.assertEqual(wbmark.html_to_markdown('<h3>小节</h3>'), '### 小节')

    def test_lists_nested(self):
        self.assertEqual(wbmark.html_to_markdown('<ul><li>甲</li><li>乙</li></ul>'), '- 甲\n- 乙')
        self.assertEqual(wbmark.html_to_markdown('<ol><li>一</li><li>二</li></ol>'), '1. 一\n2. 二')
        self.assertIn('  - 内', wbmark.html_to_markdown('<ul><li>外<ul><li>内</li></ul></li></ul>'))

    def test_code_fence(self):
        self.assertEqual(wbmark.html_to_markdown('<pre><code>x = 1</code></pre>'), '```\nx = 1\n```')

    def test_table(self):
        html = '<table><tr><th>甲</th><th>乙</th></tr><tr><td>1</td><td>2</td></tr></table>'
        self.assertEqual(wbmark.html_to_markdown(html), '| 甲 | 乙 |\n|---|---|\n| 1 | 2 |')

    def test_inline_and_entities(self):
        self.assertEqual(wbmark.html_to_markdown('<p><strong>重</strong><em>斜</em><a href="u">文</a></p>'),
                         '**重** *斜* [文](u)')   # 逃逸口：brief 原字面量拼出歧义，给 *斜* 前后补空格
        self.assertEqual(wbmark.html_to_markdown('<p>a &amp; b &lt;c&gt;</p>'), 'a & b <c>')

    def test_unknown_tag_degrades_to_text(self):
        self.assertEqual(wbmark.html_to_markdown('<foo>文字</foo>'), '文字')

    def test_zero_width_watermark_is_stripped(self):
        # WorkBuddy 反爬水印：零宽空格及其实体字面量混在代码里（__&#8203;main__
        # 照抄跑不起来）——还原时洗掉，代码类答案回 ZCode 可直接用
        self.assertEqual(wbmark.html_to_markdown('<p>__&#8203;main__</p>'), '__main__')
        self.assertEqual(wbmark.html_to_markdown('<p>__\u200bmain__</p>'), '__main__')

    def test_empty(self):
        self.assertEqual(wbmark.html_to_markdown(''), '')


if __name__ == '__main__':
    unittest.main()
