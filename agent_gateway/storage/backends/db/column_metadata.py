# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared database column and dialect metadata helpers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_PG_DIALECTS = frozenset({"postgresql", "postgres", "pg", "gaussdb", "opengauss"})


def dialect_name(handler: Any) -> str:
    return handler.get_engine().dialect.name


def column_names(handler: Any, table_name: str, column_type: type[Any]) -> set[str]:
    get_table = getattr(handler, "get_table", None)
    if not callable(get_table):
        return set()
    try:
        table = get_table(table_name)
    except (ValueError, AttributeError):
        return set()
    return {
        column.name
        for column in table.columns
        if isinstance(column.type, column_type)
    }


def is_postgres_dialect(name: str) -> bool:
    return name in _PG_DIALECTS


def normalize_columns_for_write(
    handler: Any,
    table_name: str,
    data: dict[str, Any] | None,
    *,
    column_type: type[Any],
    value_type: type[Any],
    pg_convert: Callable[[Any], Any],
    mysql_convert: Callable[[Any], Any],
) -> dict[str, Any]:
    if not data:
        return {} if data is None else data
    names = column_names(handler, table_name, column_type)
    convert = (
        pg_convert
        if is_postgres_dialect(dialect_name(handler))
        else mysql_convert
    )
    out = dict(data)
    for key, value in data.items():
        if key not in names and not isinstance(value, value_type):
            continue
        if isinstance(value, (list, tuple, set)):
            out[key] = [convert(item) for item in value]
        else:
            out[key] = convert(value)
    return out


class QueryColumns:
    """Lazy metadata for decoding the rows of one list query."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self._names: dict[tuple[str, type[Any]], set[str]] = {}
        self._postgres: bool | None = None

    def names(self, table_name: str, column_type: type[Any]) -> set[str]:
        key = table_name, column_type
        if key not in self._names:
            self._names[key] = column_names(self._handler, table_name, column_type)
        return self._names[key]

    def is_postgres(self) -> bool:
        if self._postgres is None:
            self._postgres = is_postgres_dialect(dialect_name(self._handler))
        return self._postgres


def normalize_columns_for_read(
    handler: Any,
    table_name: str,
    record: Any,
    *,
    column_type: type[Any],
    pg_convert: Callable[[Any], Any],
    mysql_convert: Callable[[Any], Any],
) -> Any:
    if record is None:
        return None
    batch = isinstance(handler, QueryColumns)
    names = handler.names(table_name, column_type) if batch else column_names(handler, table_name, column_type)
    if not names:
        return record
    postgres = handler.is_postgres() if batch else is_postgres_dialect(dialect_name(handler))
    convert = pg_convert if postgres else mysql_convert
    if isinstance(record, dict):
        out = dict(record)
        for name in names:
            if name in out:
                out[name] = convert(out[name])
        return out
    for name in names:
        setattr(record, name, convert(getattr(record, name, None)))
    return record
