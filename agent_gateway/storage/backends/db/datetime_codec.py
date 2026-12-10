# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""datetime 列读写转换：字符串按 UTC 墙钟；MySQL naive，PG aware UTC。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime

from agent_gateway.storage.backends.db.column_metadata import (
    column_names,
    normalize_columns_for_read,
    normalize_columns_for_write,
)


def _parse_utc_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        text_value = value.strip()
        if not text_value:
            return None
        parsed = datetime.fromisoformat(text_value.replace("Z", "+00:00"))
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise TypeError(f"unsupported datetime value: {type(value)!r}")
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _datetime_column_names(handler: Any, table_name: str) -> set[str]:
    return column_names(handler, table_name, DateTime)


def normalize_datetime_columns_for_write(
    handler: Any, table_name: str, data: dict[str, Any] | None
) -> dict[str, Any]:
    return normalize_columns_for_write(
        handler,
        table_name,
        data,
        column_type=DateTime,
        value_type=datetime,
        pg_convert=pg_datetime_for_write,
        mysql_convert=mysql_datetime_for_write,
    )


def mysql_datetime_for_write(value: Any) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _parse_utc_datetime(value).replace(tzinfo=None)


def pg_datetime_for_write(value: Any) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _parse_utc_datetime(value)


def normalize_datetime_columns_for_read(
    handler: Any, table_name: str, record: Any
) -> Any:
    return normalize_columns_for_read(
        handler,
        table_name,
        record,
        column_type=DateTime,
        pg_convert=pg_datetime_for_read,
        mysql_convert=mysql_datetime_for_read,
    )


def mysql_datetime_for_read(value: Any) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.isoformat(sep=" ")
        return value.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    return _parse_utc_datetime(value).replace(tzinfo=None).isoformat(sep=" ")


def pg_datetime_for_read(value: Any) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _parse_utc_datetime(value).replace(tzinfo=None).isoformat(sep=" ")


__all__ = [
    "mysql_datetime_for_read",
    "mysql_datetime_for_write",
    "normalize_datetime_columns_for_read",
    "normalize_datetime_columns_for_write",
    "pg_datetime_for_read",
    "pg_datetime_for_write",
]
