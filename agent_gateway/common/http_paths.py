# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""HTTP 路由路径的公共口径。"""

from __future__ import annotations


def normalize_route_path(path: str) -> str:
    """路径参数名不参与冲突判定：``/a/{id}`` 与 ``/a/{name}`` 视为同一路径。"""
    parts: list[str] = []
    for part in path.split("/"):
        if part.startswith("{") and part.endswith("}"):
            parts.append("{}")
        else:
            parts.append(part)
    return "/".join(parts)
