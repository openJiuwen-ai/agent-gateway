# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared S_18 settings-menu contribution builder for gateway webui tests."""


def settings_items(package_id: str, title: dict | None = None, instance_key: str = "main") -> list[dict]:
    title = title or {"zh": "主题", "en": "Theme"}
    menu, section = f"{package_id}::menu", f"{package_id}::section"
    slot = {"type": "web.slot.contribution", "slot": "application.settings"}
    return [
        {**slot, "id": "menu", "kind": "menu", "location": {"after": "extensions"},
         "title": title, "icon": "image"},
        {**slot, "id": "section", "kind": "section", "location": {"menu": menu}, "title": title},
        {**slot, "id": "main", "location": {"menu": menu, "section": section},
         "renderer": {"kind": "webui-tree"}, "scope": "application", "instanceKey": instance_key},
    ]
