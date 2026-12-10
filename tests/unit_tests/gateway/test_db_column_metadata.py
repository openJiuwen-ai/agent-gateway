"""Tests for shared persistent DB column metadata helpers."""

from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import Boolean, Column, DateTime, Integer, MetaData, Table

from agent_gateway.storage.backends.db.bool_codec import (
    normalize_boolean_columns_for_read,
    normalize_boolean_columns_for_write,
)
from agent_gateway.storage.backends.db.column_metadata import (
    column_names,
    dialect_name,
    is_postgres_dialect,
)
from agent_gateway.storage.backends.db.datetime_codec import (
    normalize_datetime_columns_for_read,
    normalize_datetime_columns_for_write,
)


class _Handler:
    def __init__(self, table: Table, dialect: str = "sqlite") -> None:
        self._table = table
        self._dialect = dialect

    def get_engine(self):
        return SimpleNamespace(dialect=SimpleNamespace(name=self._dialect))

    def get_table(self, table_name: str) -> Table:
        if table_name != self._table.name:
            raise ValueError(table_name)
        return self._table


def _table() -> Table:
    return Table(
        "records",
        MetaData(),
        Column("created_at", DateTime()),
        Column("enabled", Boolean()),
        Column("name", Integer()),
    )


def test_column_names_selects_columns_by_sqlalchemy_type() -> None:
    handler = _Handler(_table())

    assert column_names(handler, "records", DateTime) == {"created_at"}
    assert column_names(handler, "records", Boolean) == {"enabled"}
    assert column_names(handler, "missing", DateTime) == set()


def test_column_names_handles_handlers_without_table_lookup() -> None:
    assert column_names(object(), "records", DateTime) == set()


def test_dialect_helpers_preserve_supported_postgres_aliases() -> None:
    handler = _Handler(_table(), "gaussdb")

    assert dialect_name(handler) == "gaussdb"
    assert all(
        is_postgres_dialect(name)
        for name in ("postgresql", "postgres", "pg", "gaussdb", "opengauss")
    )
    assert not is_postgres_dialect("mysql")


def test_boolean_and_datetime_codecs_share_write_and_read_normalization() -> None:
    mysql_handler = _Handler(_table(), "mysql")
    pg_handler = _Handler(_table(), "postgresql")

    assert normalize_boolean_columns_for_write(mysql_handler, "records", None) == {}
    assert normalize_datetime_columns_for_write(pg_handler, "records", {}) == {}

    written_mysql = normalize_boolean_columns_for_write(
        mysql_handler,
        "records",
        {"enabled": [True, "false"], "extra_flag": True, "name": 7},
    )
    assert written_mysql == {"enabled": [1, 0], "extra_flag": 1, "name": 7}

    written_pg_dt = normalize_datetime_columns_for_write(
        pg_handler,
        "records",
        {"created_at": "2026-12-10T08:00:00Z", "name": 7},
    )
    assert written_pg_dt == {
        "created_at": datetime(2026, 12, 10, 8, 0, tzinfo=UTC),
        "name": 7,
    }

    read_pg_dict = normalize_boolean_columns_for_read(
        pg_handler,
        "records",
        {"enabled": 1, "name": 7},
    )
    assert read_pg_dict == {"enabled": True, "name": 7}

    obj_record = SimpleNamespace(
        created_at=datetime(2026, 12, 10, 8, 0, tzinfo=UTC),
        enabled=1,
        name=7,
    )
    read_mysql_obj = normalize_datetime_columns_for_read(
        mysql_handler,
        "records",
        obj_record,
    )
    assert read_mysql_obj.created_at == "2026-12-10 08:00:00"
    assert normalize_boolean_columns_for_read(mysql_handler, "records", None) is None
