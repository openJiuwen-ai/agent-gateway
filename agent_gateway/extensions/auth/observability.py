# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""门禁决策日志：固定的 ``[AuthGate] 事件 key=value`` 行，敏感键一律不输出。"""

from __future__ import annotations

import logging
from typing import Any

PREFIX = "[AuthGate]"

# 与 extensions/agentos/agentos_router/logutil.py 的脱敏键保持一致，另加头、cookie 和凭据容器。
REDACT_KEYS = frozenset(
    {
        "token",
        "authorization",
        "payload",
        "query",
        "password",
        "api_key",
        "ssh_private_key",
        "cookie",
        "credentials",
        "headers",
    }
)

# 固定先输出的键，便于 grep；其余键按传入顺序跟在后面。
PRIMARY_KEYS = ("entry", "scenario", "channel", "outcome", "identity_source", "code")


def _clean(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    # 等号会被日志解析当成新字段的开始，替换成下划线；空白压成单个空格。
    text = str(value).replace("=", "_").replace("|", " ")
    return " ".join(text.split())


def _render(key: str, value: Any) -> str | None:
    # 脱敏判断不分大小写：Authorization 与 authorization 同样对待。
    if key.lower() in REDACT_KEYS:
        return None
    if value is None:
        return None
    if isinstance(value, str) and not value:
        return None
    return f"{key}={_clean(value)}"


def format_auth(event: str, **fields: Any) -> str:
    """返回 ``[AuthGate] event key=value``；空值省略，敏感键省略。"""
    parts = [f"{PREFIX} {_clean(event)}"]
    seen: set[str] = set()
    for key in PRIMARY_KEYS:
        if key not in fields:
            continue
        seen.add(key)
        rendered = _render(key, fields[key])
        if rendered is not None:
            parts.append(rendered)
    for key, value in fields.items():
        if key in seen:
            continue
        rendered = _render(key, value)
        if rendered is not None:
            parts.append(rendered)
    return " ".join(parts)


def log_decision(
    logger: logging.Logger,
    *,
    entry: str,
    scenario: str,
    channel: str,
    outcome: str,
    identity_source: str | None = None,
    code: str = "",
    allow_level: int = logging.INFO,
) -> None:
    """记一行门禁决策：放行用 ``allow_level``（默认 INFO），其余一律 WARNING。调用方只传这几个字段。"""
    level = allow_level if outcome == "allow" else logging.WARNING
    if not logger.isEnabledFor(level):
        return
    logger.log(
        level,
        format_auth(
            "decision",
            entry=entry,
            scenario=scenario,
            channel=channel,
            outcome=outcome,
            identity_source=identity_source,
            code=code,
        ),
    )
