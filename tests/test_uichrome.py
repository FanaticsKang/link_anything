"""tests.uichrome 的 OS 密码缓存播种：纯文件操作，不拉 Chrome。Chrome 158 对全新 profile
首启会用空密码调一次 LogonUser 探"Windows 密码是否为空"（4625、撞锁定策略锁屏，2026-12-09
根因，见 spec 2026-12-09-headless-chrome-4625-fix-design.md）；播种的 Local State 让
need_recheck 判假永不探测。断言按 Chrome 自己的落盘形状：嵌套在 "password_manager" 字典下、
时间戳是十进制字符串（int64 pref 存 string，JSON 数字会被当 double 读不回来）。"""
import json
import tempfile
import time
import unittest
from pathlib import Path

from tests.uichrome import seed_os_password_cache

US1601_OFFSET = 11644473600000000  # base::Time 纪元 1601-01-01 对 1970-01-01 的偏移（µs）


def local_state_path(user_data_dir):
    return Path(user_data_dir).joinpath('Local State')


def read_pm_section(user_data_dir):
    state = json.loads(local_state_path(user_data_dir).read_text(encoding='utf-8'))
    return state['password_manager']


class SeedOsPasswordCacheTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def now_us1601(self):
        return int(time.time() * 1_000_000) + US1601_OFFSET

    def test_seeds_future_cache_in_fresh_dir(self):
        seed_os_password_cache(self.dir)
        pm = read_pm_section(self.dir)
        self.assertIs(pm['os_password_blank'], False)
        self.assertIsInstance(pm['os_password_last_changed'], str)
        self.assertGreater(int(pm['os_password_last_changed']),
                           self.now_us1601() + 29 * 86400 * 1_000_000)

    def test_leaves_existing_local_state_alone(self):
        existing = {'password_manager': {'os_password_blank': True}, 'marker': 'chrome-wrote-this'}
        path = local_state_path(self.dir)
        path.write_text(json.dumps(existing), encoding='utf-8')
        before = path.read_bytes()
        seed_os_password_cache(self.dir)
        self.assertEqual(path.read_bytes(), before)

    def test_reseed_after_chrome_writes_is_noop(self):
        seed_os_password_cache(self.dir)
        # 模拟 Chrome 之后自己重写了缓存（换值）：再播种不得覆盖
        path = local_state_path(self.dir)
        path.write_text(json.dumps({'password_manager': {
            'os_password_blank': False,
            'os_password_last_changed': '13418879757774234'}}), encoding='utf-8')
        before = path.read_bytes()
        seed_os_password_cache(self.dir)
        self.assertEqual(path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
