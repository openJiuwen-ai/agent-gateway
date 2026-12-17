# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""声明身份对账：核对客户端声明的 ``user_id``、``group_id``、``bot_id``。

规则与 user-backend 的 ``_scope`` 相同：三个字段的声明值可以出现在请求头、query 和
JSON 正文里，空值不计；同一个字段出现不同的值即冲突。声明值只用于核对，不作为身份
来源，用户取自认证结果。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

# 字段名与携带它的请求头。
SCOPE_FIELDS = {"user_id": "x-user-id", "group_id": "x-group-id", "bot_id": "x-bot-id"}

# 同一个字段的声明值不唯一；沿用 Gateway 握手已有的错误码。
AMBIGUOUS_USER_ID = "AMBIGUOUS_USER_ID"
# 声明的用户与认证出的用户不一致；沿用 Gateway 握手已有的错误码。
USER_MISMATCH = "USER_MISMATCH"
# 声明的组织不属于用户的组织列表。
GROUP_NOT_MEMBER = "GROUP_NOT_MEMBER"


class ScopeConflict(Exception):
    """同一个身份字段出现了不同的声明值。"""

    def __init__(self, field: str) -> None:
        super().__init__(f"conflicting declared value for {field}")
        self.field = field


def declared_scope(
    header_values: Callable[[str], list[str]],
    query_values: Callable[[str], list[str]],
    body: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """收集三个身份字段的声明值；没有声明的字段记为空串。

    ``header_values`` 和 ``query_values`` 返回某个名称的全部值。正文只认字符串值，
    与 user-backend 一致。
    """
    declared: dict[str, str] = {}
    for field, header in SCOPE_FIELDS.items():
        body_value = (body or {}).get(field)
        values = set(
            filter(
                None,
                [
                    *header_values(header),
                    *query_values(field),
                    body_value if isinstance(body_value, str) else None,
                ],
            )
        )
        if len(values) > 1:
            raise ScopeConflict(field)
        declared[field] = next(iter(values), "")
    return declared


def check_declared(
    declared: Mapping[str, str],
    user_id: str,
    groups: Iterable[str] | Mapping[str, str],
) -> str:
    """核对声明值与认证结果；通过时返回空串，否则返回错误码。"""
    declared_user = declared.get("user_id", "")
    if declared_user not in ("", user_id):
        return USER_MISMATCH
    group = declared.get("group_id", "")
    if group and group not in groups:
        return GROUP_NOT_MEMBER
    return ""


__all__ = [
    "AMBIGUOUS_USER_ID",
    "GROUP_NOT_MEMBER",
    "SCOPE_FIELDS",
    "USER_MISMATCH",
    "ScopeConflict",
    "check_declared",
    "declared_scope",
]
