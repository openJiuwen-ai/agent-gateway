# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Gateway 扩展基础设施工具函数。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from e2a.template_slots import (
    normalize_template_ref,  # noqa: F401  re-export，保持既有导入路径
)


def utc_now() -> datetime:
    """返回当前 UTC 时间（带 ``timezone.utc`` 的 aware ``datetime``）。"""
    return datetime.now(timezone.utc)


def format_ts(val: Any) -> str:
    """将数据库/ORM 时间值格式化为带时区偏移的 ISO 8601 字符串。"""
    if val is None:
        return ""
    if isinstance(val, datetime):
        dt = val
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    return str(val)


def parse_iso_datetime(value: Any) -> Any:
    """将 ISO 8601 字符串解析为 ``datetime``；已是 ``datetime`` 或空值则原样返回。"""
    if value is None or isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        return datetime.fromisoformat(text)
    return value
