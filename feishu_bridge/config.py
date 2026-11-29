# coding=utf-8
"""守护进程配置读取。

配置放在 feishu_bridge/.env（不入库），只用标准库解析，避免给录制主程序引入额外依赖。
环境变量优先级高于 .env，方便 launchd 注入覆盖。
"""
from __future__ import annotations

import math
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BRIDGE_DIR.parent
ENV_PATH = BRIDGE_DIR / '.env'


class ConfigError(RuntimeError):
    """配置缺失或不合法。"""


def _parse_env_file(path: Path) -> dict:
    result = {}
    if not path.is_file():
        return result
    for raw_line in path.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        else:
            # 支持 `KEY=value # 注释`，但保留值中间的 #（密钥可能包含它）。
            value = re.split(r'\s+#', value, maxsplit=1)[0].strip()
        if key:
            result[key] = value
    return result


def _split_ids(value: str) -> frozenset:
    return frozenset(x.strip() for x in value.replace(',', ' ').split() if x.strip())


@dataclass(frozen=True)
class Config:
    app_id: str
    app_secret: str
    # 实际接受 union_id 与 open_id 两种用户标识，不再叫 open_ids。
    allowed_user_ids: frozenset
    allowed_chat_ids: frozenset
    project_dir: Path
    python: str
    stop_timeout: float
    run_dir: Path


def load(env_path: Path = ENV_PATH) -> Config:
    raw = _parse_env_file(env_path)

    def get(key: str, default: str = '') -> str:
        value = os.environ.get(key)
        if value is None or value == '':
            value = raw.get(key, default)
        return value

    app_id = get('FEISHU_APP_ID')
    app_secret = get('FEISHU_APP_SECRET')
    # 新键语义更准确；旧键继续兼容用户已有的 .env，两者取并集。
    user_ids = (
        _split_ids(get('FEISHU_ALLOW_USER_IDS'))
        | _split_ids(get('FEISHU_ALLOW_OPEN_IDS'))
    )
    chat_ids = _split_ids(get('FEISHU_ALLOW_CHAT_IDS'))
    project_dir = Path(get('DYLR_PROJECT_DIR', str(PROJECT_DIR))).expanduser().resolve()
    python = get('DYLR_PYTHON', sys.executable)

    try:
        stop_timeout = float(get('DYLR_STOP_TIMEOUT', '20'))
    except ValueError as exc:
        raise ConfigError('DYLR_STOP_TIMEOUT 必须是数字（秒）') from exc
    if not math.isfinite(stop_timeout) or stop_timeout <= 0:
        raise ConfigError('DYLR_STOP_TIMEOUT 必须是正数（秒）')
    stop_timeout = min(300.0, max(1.0, stop_timeout))

    missing = []
    if not app_id:
        missing.append('FEISHU_APP_ID')
    if not app_secret:
        missing.append('FEISHU_APP_SECRET')
    if not user_ids:
        missing.append('FEISHU_ALLOW_USER_IDS（或旧键 FEISHU_ALLOW_OPEN_IDS）')
    if missing:
        raise ConfigError(
            '缺少必要配置：' + ', '.join(missing)
            + f'。请把 {ENV_PATH.name}.example 复制为 {ENV_PATH.name} 后填写。'
        )
    if not Path(python).expanduser().is_file():
        raise ConfigError(f'DYLR_PYTHON 指向的解释器不存在：{python}')

    if not project_dir.is_dir():
        raise ConfigError(f'DYLR_PROJECT_DIR 目录不存在：{project_dir}')
    if not (project_dir / 'main.pyw').is_file():
        raise ConfigError(f'在 {project_dir} 下找不到 main.pyw，请检查 DYLR_PROJECT_DIR')

    run_dir = project_dir / 'logs' / 'feishu_bridge'
    run_dir.mkdir(parents=True, exist_ok=True)
    return Config(
        app_id=app_id,
        app_secret=app_secret,
        allowed_user_ids=user_ids,
        allowed_chat_ids=chat_ids,
        project_dir=project_dir,
        python=python,
        stop_timeout=stop_timeout,
        run_dir=run_dir,
    )
