# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""身份中心的会话接口客户端。

``GET /v1/auth/user-session`` 用请求头里的凭据换回当前用户和组织列表。响应归为三类：
通过（``IdentityCenterUser``）、拒绝（``IdentityCenterDenied``，携带 401 或 403）、
不可用（``IdentityCenterUnavailable``：超时、网络错误、其他错误状态码、正文不是 JSON
或缺少字段）。调用方据此区分“会话无效”和“依赖故障”，后者不能当成拒绝。

每次调用都发起一次请求，不重试，也不缓存：用户状态和组织列表以身份中心的当前数据为准。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

import httpx

from agent_gateway.extensions.auth.common import header_values

_SESSION_PATH = "/v1/auth/user-session"
# 身份中心用这一项表示“用户不属于任何组织”。
NO_ORGANIZATION = "__none__"
# 占位组织的显示名是固定文案，与 user-backend 的 ``User.groups`` 相同。身份中心为
# ``__none__`` 这一项返回的 ``display_name`` 在这里不取用，user-backend 解析时同样丢弃它。
# Gateway 用这份列表时只按组织标识核对归属，不读取显示名。
_NO_ORGANIZATION_NAME = "无组织"
# 访问令牌所在的 cookie；请求头 Authorization 优先于它。
_TOKEN_COOKIE = "openjiuwen_user_access_token"


class IdentityCenterDenied(Exception):
    """身份中心明确拒绝了这份凭据；``status`` 是它返回的 401 或 403。"""

    def __init__(self, status: int) -> None:
        super().__init__(f"user session denied (status={status})")
        self.status = status


class IdentityCenterUnavailable(Exception):
    """身份中心没有给出可用的答复：既不能放行，也不能判定为拒绝。"""


@dataclass(frozen=True)
class IdentityCenterUser:
    """通过认证的用户。``groups`` 是用户所属组织的标识到显示名称的映射，不含“无组织”的项。"""

    user_id: str
    groups: Mapping[str, str] = field(default_factory=dict)


def _token_from_cookie_header(cookie_header: str) -> str:
    """Extract the access token from one Cookie header; return "" when absent.

    Split on ``;`` and peel each pair on its first ``=`` without validating the
    whole header: ``SimpleCookie`` silently drops the entire Cookie header when
    a neighbor cookie contains characters such as spaces (allowed by RFC 6265
    and written by other services on the same IP), losing the otherwise valid
    token as well. Per-segment extraction keeps a malformed neighbor from
    hiding the token segment, matching Starlette / nginx cookie parsing.
    """
    for part in cookie_header.split(";"):
        name, sep, value = part.partition("=")
        if not sep or name.strip() != _TOKEN_COOKIE:
            continue
        value = value.strip()
        if len(value) > 1 and value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        token = unquote(value)
        if token:
            return token
    return ""


def platform_credential(headers: Any) -> str:
    """从请求头或 cookie 中取出调用身份中心用的 ``Authorization`` 值；没有时返回空串。"""
    for value in header_values(headers, "authorization"):
        if value:
            return value
    for cookie_header in header_values(headers, "cookie"):
        token = _token_from_cookie_header(cookie_header)
        if token:
            return f"Bearer {token}"
    return ""


class IdentityCenterClient:
    """调用身份中心的会话接口。``transport`` 供测试替换，生产环境留空。

    ``timeout`` 约束读、写和连接池三个阶段，``connect_timeout`` 单独约束建立连接：
    一次调用的最坏耗时是两者之和，配置校验要求后者不大于前者。

    连接池随实例复用：首次调用时才建立 ``AsyncClient``，之后的调用复用已有连接，
    不必每次重新建立 TCP 或 TLS 连接。拥有这个实例的组件在停止时调用 ``aclose``。
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 15.0,
        connect_timeout: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = str(base_url or "").strip().rstrip("/")
        self._timeout = httpx.Timeout(timeout, connect=connect_timeout)
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout, trust_env=False, transport=self._transport
            )
        return self._client

    async def aclose(self) -> None:
        """关闭连接池；之后的调用会重新建立。"""
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    async def user_session(self, authorization: str) -> IdentityCenterUser:
        """校验一份凭据。``authorization`` 是请求头 ``Authorization`` 的原值。"""
        try:
            response = await self._http().get(
                f"{self._base_url}{_SESSION_PATH}",
                headers={"Authorization": authorization},
            )
        except httpx.HTTPError as exc:
            # 类名足以定位问题；异常文本里可能带有 URL，不写入日志。
            raise IdentityCenterUnavailable(type(exc).__name__) from exc
        if response.status_code in (401, 403):
            raise IdentityCenterDenied(response.status_code)
        if response.status_code >= 400:
            raise IdentityCenterUnavailable(f"status={response.status_code}")
        return _parse_user(response)


def membership_groups(groups: Mapping[str, str]) -> dict[str, str]:
    """组织归属核对使用的组织列表。

    用户不属于任何组织时，列表里只有占位组织 ``NO_ORGANIZATION``：user-backend 把这类用户
    可用的 Agent 归在这个占位组织下，请求里的 ``group_id`` 就是它。实例授权不按占位组织查询。
    """
    return dict(groups) if groups else {NO_ORGANIZATION: _NO_ORGANIZATION_NAME}


def _parse_user(response: httpx.Response) -> IdentityCenterUser:
    try:
        body = response.json()
        user_id = body["user_id"]
        if not isinstance(user_id, str) or not user_id:
            raise ValueError("user_id")
        groups = {
            item["group_id"]: item.get("display_name") or item["group_id"]
            for item in body["orgs"]
            if item["group_id"] != NO_ORGANIZATION
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise IdentityCenterUnavailable("malformed response") from exc
    return IdentityCenterUser(user_id=user_id, groups=groups)


__all__ = [
    "IdentityCenterClient",
    "IdentityCenterDenied",
    "IdentityCenterUnavailable",
    "IdentityCenterUser",
    "NO_ORGANIZATION",
    "header_values",
    "membership_groups",
    "platform_credential",
]
