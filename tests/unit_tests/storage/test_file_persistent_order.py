# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Direction words inside field names must not break file store ordering."""

from agent_gateway.storage.backends.file_persistent import _apply_order


def test_field_name_with_direction_word_sorts_ascending() -> None:
    rows = [{"item description": "2"}, {"item description": "3"}, {"item description": "1"}]
    ordered = _apply_order(rows, "item description")
    assert [row["item description"] for row in ordered] == ["1", "2", "3"]


def test_field_name_with_direction_word_and_desc_suffix() -> None:
    rows = [{"item description": "2"}, {"item description": "3"}, {"item description": "1"}]
    ordered = _apply_order(rows, "item description DESC")
    assert [row["item description"] for row in ordered] == ["3", "2", "1"]


def test_mixed_case_direction_suffix_is_recognized() -> None:
    rows = [{"name": "2"}, {"name": "3"}, {"name": "1"}]
    ordered = _apply_order(rows, "name Desc")
    assert [row["name"] for row in ordered] == ["3", "2", "1"]


def test_asc_suffix_keeps_ascending() -> None:
    rows = [{"name": "2"}, {"name": "3"}, {"name": "1"}]
    ordered = _apply_order(rows, "name ASC")
    assert [row["name"] for row in ordered] == ["1", "2", "3"]


def test_missing_field_values_sort_last() -> None:
    rows = [{"id": "b"}, {"id": "a"}, {"name": "x"}]
    ordered = _apply_order(rows, "name")
    assert ordered[0] == {"name": "x"}
    assert ordered[1] == {"id": "b"}
    assert ordered[2] == {"id": "a"}


def test_blank_order_by_keeps_rows() -> None:
    rows = [{"id": "b"}]
    assert _apply_order(rows, "") == rows
    assert _apply_order(rows, "   ") == rows
