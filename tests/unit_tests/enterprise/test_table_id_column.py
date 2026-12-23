# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版表定义的自增整数主键列：包内只有一个定义，每张表各拿一个新实例."""

from __future__ import annotations

import ast
import importlib
import pkgutil
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("openjiuwen_runtime")

from openjiuwen_runtime.foundation.db.table_def import ColumnDefinition, TableDefinition

from agent_gateway.config.enterprise.tables import columns as columns_module
from agent_gateway.config.enterprise.tables.columns import id_column

TABLES_DIR = Path(columns_module.__file__).resolve().parent
PACKAGE = "agent_gateway.config.enterprise.tables"


def _is_surrogate_id(column: ColumnDefinition) -> bool:
    return (
        column.name == "id"
        and column.data_type == "integer"
        and column.primary_key
        and column.autoincrement
        and not column.nullable
    )


def _collect(value: Any, tables: dict[str, TableDefinition]) -> None:
    if isinstance(value, TableDefinition):
        tables.setdefault(value.table_name, value)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            _collect(item, tables)
    elif isinstance(value, dict):
        for item in value.values():
            _collect(item, tables)


def _module_tables(module_name: str) -> dict[str, TableDefinition]:
    """模块级 ``TableDefinition``（含列表 / 元组里的），按表名去重."""
    module = importlib.import_module(f"{PACKAGE}.{module_name}")
    tables: dict[str, TableDefinition] = {}
    for name in dir(module):
        if not name.startswith("__"):
            _collect(getattr(module, name), tables)
    return tables


def _all_tables() -> dict[str, TableDefinition]:
    tables: dict[str, TableDefinition] = {}
    for info in pkgutil.iter_modules([str(TABLES_DIR)]):
        tables.update(_module_tables(info.name))
    return tables


def _module_names() -> list[str]:
    return sorted(info.name for info in pkgutil.iter_modules([str(TABLES_DIR)]))


def _literal_id_column_sites(path: Path) -> list[int]:
    """源码里逐字写出 id 主键列的 ``ColumnDefinition`` 调用行号."""
    sites: list[int] = []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name != "ColumnDefinition":
            continue
        try:
            args = [ast.literal_eval(arg) for arg in node.args]
            kwargs = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords}
        except ValueError:
            continue
        if (
            args[:2] == ["id", "integer"]
            and kwargs.get("primary_key") is True
            and kwargs.get("autoincrement") is True
            and kwargs.get("nullable") is False
        ):
            sites.append(node.lineno)
    return sites


def test_id_column_matches_the_surrogate_primary_key_contract() -> None:
    column = id_column()

    assert isinstance(column, ColumnDefinition)
    assert (column.name, column.data_type) == ("id", "integer")
    assert column.primary_key is True
    assert column.autoincrement is True
    assert column.nullable is False
    assert column.default is None
    assert column.unique is False
    assert column.length is None


def test_id_column_returns_a_fresh_instance_each_call() -> None:
    first, second = id_column(), id_column()

    assert first is not second
    assert first == second

    first.nullable = True

    assert second.nullable is False
    assert id_column().nullable is False


def test_every_surrogate_id_column_equals_the_shared_definition() -> None:
    expected = id_column()
    tables = _all_tables()
    matched = 0

    for table_name, table in sorted(tables.items()):
        for column in table.columns:
            if _is_surrogate_id(column):
                assert column == expected, table_name
                matched += 1

    assert matched == 37, "本轮收敛的 37 处自增整数主键列全部来自共享助手"


def test_no_two_tables_share_an_id_column_instance() -> None:
    seen: dict[int, str] = {}

    for table_name, table in sorted(_all_tables().items()):
        for column in table.columns:
            if not _is_surrogate_id(column):
                continue
            owner = seen.get(id(column))
            assert owner is None, f"{table_name} 与 {owner} 共享同一个 id 列对象"
            seen[id(column)] = table_name


def test_the_surrogate_id_column_is_defined_once_in_the_package() -> None:
    sites = {
        path.name: _literal_id_column_sites(path)
        for path in sorted(TABLES_DIR.glob("*.py"))
    }
    defined = {name: lines for name, lines in sites.items() if lines}

    assert list(defined) == ["columns.py"], "除共享助手外不应再有逐字写出的 id 主键列"
    assert len(defined["columns.py"]) == 1


def test_every_module_declaring_tables_with_a_surrogate_id_imports_the_helper() -> None:
    for module_name in _module_names():
        path = TABLES_DIR / f"{module_name}.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        declares_tables = any(
            isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Name) and node.func.id == "TableDefinition")
                or getattr(node.func, "attr", None) == "TableDefinition"
            )
            for node in ast.walk(tree)
        )
        if not declares_tables:
            continue
        tables = _module_tables(module_name)
        if not any(_is_surrogate_id(column) for table in tables.values() for column in table.columns):
            continue

        imports = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "columns" and node.level == 1
            for alias in node.names
        }
        assert "id_column" in imports, module_name
