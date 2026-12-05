"""ported.py 文件原语的测试：移植自 zbridge hub.py 的原语必须行为不变。"""
import tempfile
import threading
import time
import unittest
from pathlib import Path

from link.ported import (
    locked,
    new_id,
    now,
    read_json,
    read_text_retry,
    replace_retry,
    valid_key,
    write_json,
)


class TestPorted(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_json_roundtrip_chinese(self):
        obj = {'名字': '会话一', '嵌套': {'body': '你好，世界\n第二行'}, 'n': 3}
        path = self.tmp / 'a.json'
        write_json(path, obj)
        self.assertEqual(read_json(path), obj)

    def test_new_id_unique(self):
        ids = [new_id() for _ in range(100)]
        self.assertEqual(len(set(ids)), 100)

    def test_valid_key(self):
        self.assertTrue(valid_key('A-b_2'))
        self.assertTrue(valid_key('x' * 80))
        self.assertFalse(valid_key('a b'))
        self.assertFalse(valid_key(''))
        self.assertFalse(valid_key('x' * 81))
        # 正则里的 $ 也匹配尾随换行之前的位置：以换行结尾的名字或会话 ID 不得放行
        self.assertFalse(valid_key('sid\n'))
        self.assertFalse(valid_key('A\n'))
        # 非字符串按不合法处理，不抛异常
        self.assertFalse(valid_key(None))
        self.assertFalse(valid_key(123))

    def test_valid_key_rejects_windows_reserved_device_names(self):
        # F3：名叫 con／aux／nul 的 agent 会让 inbox/con/ 在 Win32 上建不出目录（OSError），
        # 同步整轮崩。不分大小写、按第一个点之前的词干比（con.json 也算）；console、
        # con-1 这类只共享前缀的照旧放行
        for bad in ('con', 'NUL', 'com1', 'LPT9', 'con.json', 'AUX.txt', 'nul'):
            with self.subTest(bad=bad):
                self.assertFalse(valid_key(bad), bad)
        for ok in ('console', 'con-1', 'control', 'null-safe', 'com1x'):
            self.assertTrue(valid_key(ok), ok)

    def test_locked_mutual_exclusion(self):
        folder = self.tmp / 'box'
        events = []

        def holder():
            with locked(folder):
                events.append(('a_enter', time.time()))
                time.sleep(0.2)
                events.append(('a_exit', time.time()))

        t = threading.Thread(target=holder)
        t.start()
        time.sleep(0.05)  # 让 A 先拿到锁
        b_enter = None
        with locked(folder):
            b_enter = time.time()
        t.join()
        a_exit = next(ts for name, ts in events if name == 'a_exit')
        self.assertGreaterEqual(b_enter, a_exit)

    def test_replace_retry_moves_file(self):
        src = self.tmp / 'src.json'
        dst = self.tmp / 'dst.json'
        src.write_text('{"ok": 1}', encoding='utf-8')
        replace_retry(src, dst)
        self.assertFalse(src.exists())
        self.assertEqual(read_json(dst), {'ok': 1})

    def test_read_text_retry_reads(self):
        path = self.tmp / 't.txt'
        path.write_text('中文内容', encoding='utf-8')
        self.assertEqual(read_text_retry(path), '中文内容')

    def test_now_is_float(self):
        self.assertIsInstance(now(), float)
        self.assertGreater(now(), 0)


if __name__ == '__main__':
    unittest.main()
