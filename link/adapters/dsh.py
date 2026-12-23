"""dsh 在交互配置的后台任务中运行一次监听，任务完成后由原会话重挂。"""
import json
import os
from pathlib import Path

from link.adapters import node_argv

SESSION_ENV = 'DSH_SESSION_ID'
LISTENER_HINT = '请用原会话的后台任务运行 Link watch --once，缺少后台工具时不能共享'


def _profile() -> str:
    """保留已有交互插件的配置名，不调用重建或覆盖配置的启动参数。"""
    profiles = Path(os.environ.get('DSH_HOME') or Path.home() / '.dsh') / 'profiles'
    if (profiles / 'tui').is_dir():
        return 'tui'
    for package in sorted(profiles.glob('*/package.json')):
        try:
            config = json.loads(package.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        deps = config.get('dependencies') if isinstance(config, dict) else None
        if isinstance(deps, dict) and '@deepseek-harness-tui/dsh-tui' in deps:
            return package.parent.name
    raise RuntimeError('没有找到 dsh 交互配置')


def launch_argv():
    return [*node_argv('dsh', '@deepseek-ai/dsh/lib/bin.js'), '--profile', _profile()]
