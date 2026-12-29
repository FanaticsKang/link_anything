"""查询旧投递记录，只读。"""
import json

from link.ported import read_text_retry

SWEEP_INTERVAL = 5.0
MAX_ATTEMPTS = 3


def _readable_agents(store, on_bad=None):
    """逐个读 agents/*.json（按文件名排序），返回 [(文件名, 记录)]。

    一个坏文件不能拖垮整轮：FileNotFoundError（刚好被别人拿走）静默跳过；
    其他 OSError、ValueError（含 json.JSONDecodeError）以及读出来不是字典的算坏记录——
    on_bad 不为 None 时把文件名交给它——然后跳过。"""
    recs = []
    for f in sorted(store.agents_dir.glob('*.json')):
        try:
            rec = json.loads(read_text_retry(f))
        except FileNotFoundError:
            continue  # 刚好被别人拿走
        except (OSError, ValueError):
            # 在 except 里回调：router 的日志带着这次读文件的异常
            if on_bad is not None:
                on_bad(f.name)
            continue
        if isinstance(rec, dict):
            recs.append((f.name, rec))
        elif on_bad is not None:
            on_bad(f.name)  # 读出来不是字典
    return recs


def stuck(store):
    """「叫不醒」的 agent：连续被认领 MAX_ATTEMPTS 次以上。按名字排序。
    坏记录（读不出、不是字典、没有 name）跳过：一个坏文件不能让 status 崩溃。"""
    names = []
    for _f, rec in _readable_agents(store):
        name = rec.get('name')
        if isinstance(name, str) and store.wake_state(name).get('claims', 0) >= MAX_ATTEMPTS:
            names.append(name)
    return sorted(names)


def last_claim(store):
    """全部 agent 中最近的认领时间；都没有返回 None。坏记录跳过，理由同 stuck。"""
    latest = None
    for _f, rec in _readable_agents(store):
        name = rec.get('name')
        if not isinstance(name, str):
            continue
        claimed_at = store.wake_state(name).get('claimed_at')
        if claimed_at is not None and (latest is None or claimed_at > latest):
            latest = claimed_at
    return latest
