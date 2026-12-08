# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户面门禁：按固定顺序组合平台会话认证、声明身份对账和实例准入。

顺序与 user-backend 相同：取凭据并校验会话；收集并核对声明值；按路径判断是否必须带
``bot_id``；确认实例准入。任何一步不通过即拒绝。身份中心或 Manager 库不可用时抛出
``UserPlaneUnavailable``，由各入口按自己的故障语义处理，不当成拒绝，也不放行。

通过的请求得到一个身份：用户取自会话，作用域里的 ``group_id``、``bot_id`` 取客户端
声明并已核对的值。握手的凭据随身份保存在连接上，供 WS 上行消息复核使用，不写入日志。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Mapping

from agent_gateway.common.request_identity import (
    normalize_agent_identity,
    normalize_routing_identity,
)
from agent_gateway.enterprise.user_plane_auth.enabled import bot_id_required
from agent_gateway.enterprise.user_plane_auth.grants import ManagerDbGrantSource
from agent_gateway.enterprise.user_plane_auth.identity_center import (
    IdentityCenterClient,
    IdentityCenterUnavailable,
    header_values,
    platform_credential,
)
from agent_gateway.enterprise.user_plane_auth.instance_admission import (
    InstanceAdmissionAuthorizer,
)
from agent_gateway.enterprise.user_plane_auth.platform_session_authenticator import (
    GROUPS_KEY,
    STATUS_KEY,
    PlatformSessionAuthenticator,
)
from agent_gateway.enterprise.user_plane_auth.reconciliation import (
    GROUP_NOT_MEMBER,
    USER_MISMATCH,
    ScopeConflict,
    check_declared,
    declared_scope,
)
from agent_gateway.enterprise.user_plane_auth.settings import get_user_plane_settings
from agent_gateway.extensions.auth.authorization import AuthorizationRequest, Outcome
from agent_gateway.extensions.auth.identity import (
    AuthMethod,
    IdentityContract,
    IdentitySource,
)

logger = logging.getLogger(__name__)

# 没有凭据；与 HTTP 入口既有的 401 错误码一致。
_NOT_AUTHENTICATED = (401, "UNAUTHORIZED", "not authenticated")
_SESSION_DENIED = "user session denied"
# 同一个字段的声明值不唯一。
_SCOPE_CONFLICT = (403, "AMBIGUOUS_USER_ID", "conflicting request identity or Agent scope")
_USER_MISMATCH = (403, USER_MISMATCH, "user mismatch")
_GROUP_NOT_MEMBER = (403, GROUP_NOT_MEMBER, "group is not one of the user's organizations")
_AGENT_SCOPE_REQUIRED = (403, "AGENT_SCOPE_REQUIRED", "Agent scope required")
_NOT_ADMITTED = (403, "INSTANCE_NOT_ADMITTED", "Agent or instance not admitted")

# 握手凭据在身份的 extensions 里的键名。只保存在内存中的连接对象上。
CREDENTIAL_KEY = "session_credential"
# 标记声明值已经核对过，与 TrustedHeaderAuthenticator 的 trusted 键同义。
TRUSTED_KEY = "trusted"
_DISPLAY_AGENT_HEADERS = (
    ("agent_name", "X-Agent-Name"),
    ("agent_id", "X-Agent-Identity-Id"),
    ("runtime_template_id", "X-Runtime-Template-Id"),
    ("agent_template_id", "X-Agent-Template-Id"),
)


class UserPlaneUnavailable(Exception):
    """身份中心或 Manager 库没有给出可用的答复。"""


@dataclass(frozen=True)
class RequestFacts:
    """入口提供给门禁的事实。``query`` 支持带 ``getlist`` 的容器，或名称到值列表的映射。"""

    path: str = ""
    headers: Any = None
    query: Any = None
    body: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class UserPlaneVerdict:
    """门禁结论。放行时带有身份；否则带有状态码、错误码和说明。"""

    allowed: bool
    identity: IdentityContract | None = None
    status: int = 0
    code: str = ""
    message: str = ""

    @classmethod
    def reject(cls, result: tuple[int, str, str]) -> UserPlaneVerdict:
        status, code, message = result
        return cls(allowed=False, status=status, code=code, message=message)

    @classmethod
    def unavailable(cls) -> UserPlaneVerdict:
        return cls(
            allowed=False,
            status=503,
            code="SERVICE_UNAVAILABLE",
            message="User access data unavailable",
        )

    def frame(self, request_id: str) -> dict[str, Any]:
        """合成一个 ``res`` 帧，供 HTTP 入口按原有的错误码映射返回状态码。"""
        return {
            "type": "res",
            "id": request_id,
            "ok": False,
            "error": self.message,
            "code": self.code,
            "payload": {},
        }


def multi_values(container: Any, name: str) -> list[str]:
    """某个名称在 query 容器里的全部值。"""
    if container is None:
        return []
    if hasattr(container, "getlist") or hasattr(container, "get_all"):
        return header_values(container, name)
    if isinstance(container, Mapping):
        value = container.get(name, [])
        if isinstance(value, (list, tuple)):
            return [str(item) for item in value]
        return [str(value)] if value else []
    return []


class UserPlaneGate:
    """组合三个步骤；``authenticator`` 和 ``authorizer`` 可替换，便于测试。"""

    def __init__(
        self,
        authenticator: PlatformSessionAuthenticator,
        authorizer: InstanceAdmissionAuthorizer,
    ) -> None:
        self._authenticator = authenticator
        self._authorizer = authorizer

    async def decide(self, facts: RequestFacts, *, websocket: bool = False) -> UserPlaneVerdict:
        """处理一次 HTTP 请求或一次 WS 握手。"""
        credential = platform_credential(facts.headers)
        if not credential:
            return self._finish(UserPlaneVerdict.reject(_NOT_AUTHENTICATED), websocket)
        try:
            decision = await self._authenticator.authenticate_credential(credential)
        except IdentityCenterUnavailable as exc:
            raise UserPlaneUnavailable(type(exc).__name__) from exc
        if not decision.allowed or decision.identity is None:
            # 身份中心的状态码原样返回：401 表示凭据无效，403 表示会话不允许用于用户面。
            status = int(decision.extensions.get(STATUS_KEY) or 401)
            code = "UNAUTHORIZED" if status == 401 else "FORBIDDEN"
            return self._finish(
                UserPlaneVerdict(allowed=False, status=status, code=code, message=_SESSION_DENIED),
                websocket,
            )
        identity = decision.identity
        try:
            declared = declared_scope(
                lambda name: header_values(facts.headers, name),
                lambda name: multi_values(facts.query, name),
                facts.body,
            )
        except ScopeConflict:
            return self._finish(UserPlaneVerdict.reject(_SCOPE_CONFLICT), websocket)
        error = check_declared(declared, identity.user_id or "", identity.extensions.get(GROUPS_KEY) or {})
        if error == USER_MISMATCH:
            return self._finish(UserPlaneVerdict.reject(_USER_MISMATCH), websocket)
        if error == GROUP_NOT_MEMBER:
            return self._finish(UserPlaneVerdict.reject(_GROUP_NOT_MEMBER), websocket)
        if bot_id_required(facts.path, websocket=websocket) and not declared["bot_id"]:
            return self._finish(UserPlaneVerdict.reject(_AGENT_SCOPE_REQUIRED), websocket)
        principal = _with_scope(identity, declared, facts.headers, credential)
        admission = await self._authorizer.evaluate(
            AuthorizationRequest(principal=principal, operation="instance.access")
        )
        if admission.outcome is Outcome.ERROR:
            raise UserPlaneUnavailable(admission.reason)
        if admission.outcome is not Outcome.ALLOW:
            return self._finish(UserPlaneVerdict.reject(_NOT_ADMITTED), websocket)
        return self._finish(UserPlaneVerdict(allowed=True, identity=principal), websocket)

    @staticmethod
    def _finish(verdict: UserPlaneVerdict, websocket: bool) -> UserPlaneVerdict:
        logger.log(
            logging.DEBUG if verdict.allowed else logging.WARNING,
            "[UserPlane] decision outcome=%s entry=%s status=%s code=%s",
            "allow" if verdict.allowed else "deny",
            "ws_handshake" if websocket else "http",
            verdict.status,
            verdict.code,
        )
        return verdict


def _with_scope(
    identity: IdentityContract,
    declared: Mapping[str, str],
    headers: Any,
    credential: str,
) -> IdentityContract:
    """把核对过的声明值和握手凭据并入认证得出的身份。

    作用域只含 ``group_id`` 和 ``bot_id``：两者都经过核对。请求里的 ``gateway_id``
    没有可供核对的依据，下游也不按它路由，不写入身份。
    """
    extensions = dict(identity.extensions)
    extensions[TRUSTED_KEY] = True
    # 两个入口读取身份时沿用的键：声明值已核对，Agent 展示身份可以采信。
    extensions["display_trusted"] = True
    extensions[CREDENTIAL_KEY] = credential
    extensions["agent_identity"] = normalize_agent_identity(
        {key: next(iter(header_values(headers, name)), "") for key, name in _DISPLAY_AGENT_HEADERS}
    )
    scope = normalize_routing_identity(
        {
            "user_id": identity.user_id or "",
            "group_id": declared.get("group_id", ""),
            "bot_id": declared.get("bot_id", ""),
        }
    )
    return IdentityContract(
        user_id=identity.user_id,
        scope=scope,
        auth_method=AuthMethod.PLATFORM_SESSION,
        identity_source=IdentitySource.VERIFIED,
        extensions=extensions,
    )


_gate: UserPlaneGate | None = None


def get_user_plane_gate() -> UserPlaneGate:
    """进程内共用的门禁实例；依赖按首次构造时的配置建立。

    配置在首次构造后固定。之后环境变量的变化（身份中心地址、Manager 库连接、超时）
    不会反映到这个实例上，需要重新读取配置时先调用 ``reset_user_plane_gate``。
    """
    global _gate
    if _gate is None:
        settings = get_user_plane_settings()
        client = IdentityCenterClient(
            settings.identity_center_url,
            timeout=settings.identity_center_timeout_s,
            connect_timeout=settings.identity_center_connect_timeout_s,
        )
        _gate = UserPlaneGate(
            PlatformSessionAuthenticator(client),
            InstanceAdmissionAuthorizer(ManagerDbGrantSource(settings)),
        )
    return _gate


def reset_user_plane_gate() -> None:
    """丢弃共用的门禁实例；下一次使用时按当前配置重新构造。"""
    global _gate
    _gate = None


__all__ = [
    "CREDENTIAL_KEY",
    "TRUSTED_KEY",
    "RequestFacts",
    "UserPlaneGate",
    "UserPlaneUnavailable",
    "UserPlaneVerdict",
    "get_user_plane_gate",
    "multi_values",
    "reset_user_plane_gate",
]
