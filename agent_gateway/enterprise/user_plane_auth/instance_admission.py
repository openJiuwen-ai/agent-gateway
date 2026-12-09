# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""实例准入判定：用户是否获准使用本实例。

规则与 user-backend 相同：取授权给该用户或其组织的行，只看启用且未过期的；
``login_policy`` 为 ``deny`` 的行进入拒绝集合，其余进入允许集合；结论是允许集合减去
拒绝集合，为空即不通过，也就是拒绝优先。组织只指用户真正所属的组织，无组织用户的
占位组织 ``__none__`` 不参与查询。数据来自可替换的 ``InstanceGrantSource``，
判定本身不依赖数据从哪里读取。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Iterable

from agent_gateway.enterprise.user_plane_auth.grants import (
    GrantsUnavailable,
    InstanceGrantSource,
)
from agent_gateway.enterprise.user_plane_auth.identity_center import NO_ORGANIZATION
from agent_gateway.enterprise.user_plane_auth.platform_session_authenticator import GROUPS_KEY
from agent_gateway.extensions.auth.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
)

logger = logging.getLogger(__name__)

SUBJECT_USER = "user"
SUBJECT_ORG = "org"
LOGIN_POLICY_DENY = "deny"

_NOT_ADMITTED = ("Agent or instance not admitted", "FORBIDDEN")
_UNAVAILABLE = ("User access data unavailable", "SERVICE_UNAVAILABLE")


def expiry(value: Any) -> datetime | None:
    """把行里的到期时间统一成带时区的 ``datetime``；没有到期时间时返回 None。

    字符串按 ISO 8601 解析，不带时区的值按 UTC 处理，与 Agent 准入的做法相同。
    读不出来时抛出 ``ValueError``。
    """
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        raise ValueError("unreadable expiry")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def enabled_flag(value: Any) -> bool:
    """授权行的启用标记是否表示启用。

    只认三种取值：PostgreSQL 读回的布尔值、MySQL 读回的 1、文本 ``"1"``，与 Agent
    准入的写法相同。其余取值（0、"0"、"false"、空值、字节）一律按未启用处理：
    读不出明确的启用标记时不能放行。
    """
    return value in (1, True, "1")


def grant_is_active(row: Any, now: datetime) -> bool:
    """这一行授权当前是否有效：已启用，并且没有过期。"""
    if not enabled_flag(row.enabled):
        return False
    try:
        expires = expiry(row.expires_at)
    except (TypeError, ValueError):
        # 到期时间读不出来时按无效处理，不放行。
        return False
    return expires is None or expires > now


def login_policy(row: Any) -> str:
    return str(row.login_policy or "allow").strip().lower()


def admitted(rows: Iterable[Any], now: datetime) -> bool:
    """按一组授权行判定；``rows`` 只应包含授权给该用户或其组织的行。"""
    allowed = False
    denied = False
    for row in rows:
        if not grant_is_active(row, now):
            continue
        if login_policy(row) == LOGIN_POLICY_DENY:
            denied = True
        else:
            allowed = True
    return allowed and not denied


class InstanceAdmissionAuthorizer:
    """实现一期的 ``Authorizer``：每次判定向数据来源查询一次，不做缓存。"""

    name = "enterprise.instance_admission"

    def __init__(self, source: InstanceGrantSource) -> None:
        self._source = source

    async def evaluate(self, request: AuthorizationRequest) -> AuthorizationDecision:
        principal = request.principal
        if principal is None or not principal.user_id:
            return AuthorizationDecision.deny("not_authenticated", _NOT_ADMITTED)
        # 实例授权只按真实组织查询：无组织用户的占位组织不是可以授权的组织。
        raw_groups = principal.extensions.get(GROUPS_KEY)
        groups = raw_groups if isinstance(raw_groups, Mapping) else {}
        groups = {
            group_id: name
            for group_id, name in groups.items()
            if group_id != NO_ORGANIZATION
        }
        try:
            rows = await self._source.active_grants(principal.user_id, groups)
        except GrantsUnavailable as exc:
            logger.warning("[UserPlane] instance admission unavailable reason=%s", exc)
            return AuthorizationDecision.error("grants_unavailable", _UNAVAILABLE)
        if not admitted(rows, datetime.now(timezone.utc)):
            return AuthorizationDecision.deny("not_admitted", _NOT_ADMITTED)
        return AuthorizationDecision.allow("admitted")

    async def aclose(self) -> None:
        """释放数据来源持有的连接；数据来源没有提供关闭方法时不做任何事。"""
        close = getattr(self._source, "aclose", None)
        if callable(close):
            await close()


__all__ = [
    "InstanceAdmissionAuthorizer",
    "LOGIN_POLICY_DENY",
    "SUBJECT_ORG",
    "SUBJECT_USER",
    "admitted",
    "enabled_flag",
    "expiry",
    "grant_is_active",
    "login_policy",
]
