# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业平面 HTTP 路由唯一性：展开 include_router 后再比较方法和路径。"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

_SKIP_METHODS = frozenset({"HEAD", "OPTIONS"})


def normalize_http_path(path: str) -> str:
    """路径参数名不参与冲突判定，与 mapped 路由表口径一致。"""
    parts: list[str] = []
    for part in path.split("/"):
        if part.startswith("{") and part.endswith("}"):
            parts.append("{}")
        else:
            parts.append(part)
    return "/".join(parts)


def join_http_path(prefix: str, path: str) -> str:
    """把 include 前缀补到尚未带该前缀的子路径上。"""
    if not prefix:
        return path
    trimmed = prefix.rstrip("/")
    if path == prefix or path == trimmed or path.startswith(trimmed + "/"):
        return path
    if not path.startswith("/"):
        path = "/" + path
    return trimmed + path


def iter_http_method_paths(routes: Iterable[Any], prefix: str = "") -> Iterator[tuple[str, str]]:
    """递归展开 FastAPI ``_IncludedRouter`` / Mount，产出 (方法, 完整路径)。"""
    for route in routes:
        original = getattr(route, "original_router", None)
        if original is not None:
            context = getattr(route, "include_context", None)
            child_prefix = prefix
            if context is not None:
                child_prefix = join_http_path(prefix, getattr(context, "prefix", "") or "")
            yield from iter_http_method_paths(getattr(original, "routes", ()), child_prefix)
            continue
        nested = getattr(route, "routes", None)
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None)
        if nested and not methods:
            yield from iter_http_method_paths(nested, join_http_path(prefix, path or ""))
            continue
        if not path or not methods:
            continue
        full_path = join_http_path(prefix, path)
        for method in methods:
            if method in _SKIP_METHODS:
                continue
            yield str(method).upper(), full_path


def duplicate_http_routes(app: Any) -> list[tuple[str, str]]:
    """返回重复的 (方法, 规范化路径)。"""
    seen: dict[tuple[str, str], str] = {}
    duplicates: list[tuple[str, str]] = []
    for method, path in iter_http_method_paths(getattr(app, "routes", ())):
        key = (method, normalize_http_path(path))
        if key in seen:
            duplicates.append(key)
            continue
        seen[key] = path
    return duplicates


def assert_unique_http_routes(app: Any) -> None:
    """企业平面挂载完成后，(方法, 路径) 必须唯一。"""
    duplicates = duplicate_http_routes(app)
    if not duplicates:
        return
    rendered = ", ".join(f"{method} {path}" for method, path in duplicates)
    raise ValueError(f"duplicate enterprise HTTP route: {rendered}")
