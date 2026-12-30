"""验证各服务额度和失败隔离。"""
import json
from unittest.mock import patch

from link.plan_quota import get_plan_quotas


def test_plan_quotas(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    monkeypatch.setenv('DSH_HOME', str(tmp_path))
    (tmp_path / 'auth.json').write_text(json.dumps({'tokens': {'access_token': 'test'}}))
    (tmp_path / '.credentials.yaml').write_text('refs: {DEEPSEEK_API_KEY: ds, ZAI_CODING_CN_API_KEY: glm}')
    folder = tmp_path / 'profiles/desktop'
    folder.mkdir(parents=True)
    (folder / 'cordis.patch.yml').write_text("""
- config:
    providers:
      zai-coding-cn: {}
      team: {baseURL: 'https://example.org', apiKeyEnv: ZAI_CODING_CN_API_KEY}
      mirror: {baseURL: 'https://api.deepseek.com/v1', apiKeyEnv: DEEPSEEK_API_KEY}
""")
    window = {'used_percent': 32, 'limit_window_seconds': 604800}
    limit = {'type': 'TOKENS_LIMIT', 'unit': 3, 'number': 5, 'percentage': 20}
    balance = {'currency': 'CNY', 'total_balance': '32.50'}
    def reply(url, key, account):
        if key == 'glm':
            return {'data': {'limits': [limit]}}
        if key == 'test':
            return {'rate_limit': {'primary_window': window}}
        if url.endswith('/balance'):
            return {'balance_infos': [balance]}
        raise AssertionError

    with patch('link.plan_quota._query', side_effect=reply) as query:
        rows = get_plan_quotas()
        assert [r['name'] for r in rows] == ['ChatGPT', 'DeepSeek', 'zai-coding-cn', 'team', 'mirror']
        assert [r['detail'] for r in rows] == [
            '本周剩余 68%', '余额 ¥32.50', '5 小时剩余 80% · 本周剩余 未知', '不支持查询', '余额 ¥32.50']
        assert query.call_count == 4
        assert all(call.args[0].endswith('/balance') for call in query.call_args_list if call.args[1] == 'ds')
        query.side_effect = TimeoutError()
        assert get_plan_quotas()[-1]['detail'] == '暂无法查询'


def test_zero_and_week():
    from link.plan_quota import _balance, _glm
    assert _balance({'balance_infos': [{'currency': 'CNY', 'total_balance': '0'}]}) == '余额 ¥0.00'
    week = {'type': 'TOKENS_LIMIT', 'unit': 6, 'number': 1, 'percentage': 55}
    short = dict(week, unit=3, number=5, percentage=100)
    assert _glm({'limits': [week, short]}) == '5 小时剩余 0% · 本周剩余 45%'
