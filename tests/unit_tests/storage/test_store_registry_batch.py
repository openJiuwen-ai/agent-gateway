# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest

from agent_gateway.storage.registry.store_registry import DbLayout, StoreLayout, StoreRegistry


@pytest.mark.parametrize(("name", "layout", "error"), [
    ("  ", StoreLayout(), ValueError),
    ("invalid", None, TypeError),
])
def test_failed_batch_leaves_previous_layouts_active(name, layout, error):
    registry = StoreRegistry()
    original = StoreLayout(db=DbLayout("current"))
    replacement = StoreLayout(db=DbLayout("replacement"))
    registry.register("current", original)

    with pytest.raises(error):
        registry.register_many({
            " current ": replacement,
            "new": StoreLayout(db=DbLayout("new_table")),
            name: layout,
        })

    assert registry.get("current") is original
    assert registry.get("new") is None
    assert registry.db_table_names() == {"current"}

    registry.register_many({" current ": replacement, "new": original})
    assert registry.get("current") is replacement
    assert registry.get("new") is original
    assert registry.db_table_names() == {"current", "replacement"}
