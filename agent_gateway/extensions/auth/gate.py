# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""U2 统一门禁接口：WS 握手、WS 业务帧、HTTP 请求三个入口共用一套请求、结论和认证器协议。

门禁只有放行和拒绝两种结论。“未覆盖”是授权接口（``authorization``）的概念，不是门禁的。
认证器抛出的异常原样向上抛：既有握手回调与 ``authenticate_http`` 都不捕获异常，
归一后保持同样的依赖故障语义。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping, Protocol

from agent_gateway.extensions.auth.credential_authenticator import AuthResult
from agent_gateway.extensions.auth.identity import IdentityContract
from agent_gateway.extensions.auth.observability import log_decision

logger = logging.getLogger(__name__)


class GateEntry(StrEnum):
    """触发门禁的入口。"""

    WS_HANDSHAKE = "ws_handshake"
    WS_FRAME = "ws_frame"
    HTTP_REQUEST = "http_request"


class GateOutcome(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


@dataclass(frozen=True, slots=True)
class GateRequest:
    """交给认证器的结构化事实。场景和渠道由服务端入口选定，不看客户端声明。"""

    entry: GateEntry
    channel: str = ""  # web / tui / file-api / web-proxy
    path: str = ""
    query: Mapping[str, str] = field(default_factory=dict)  # 单值视图；重复值的识别仍看原始 path 与 headers
    headers: Any = None  # 原始头容器，保留 getlist / get_all
    # 来源地址：HTTP 入口传客户端主机字符串；WS 入口传 (host, port)，与信任开关的入参一致。
    remote: Any = None
    connection_user_id: str | None = None  # 握手已绑定的连接身份（握手入口）；WS 帧入口沿用

    def __post_init__(self) -> None:
        # 允许用字符串构造请求；入口始终以 GateEntry 保存，未知取值在构造时就报错。
        object.__setattr__(self, "entry", GateEntry(self.entry))

    def __repr__(self) -> str:
        # path 带 query，query 与 headers 可能携带凭据，都不进日志；这里只记有没有。
        return (
            f"GateRequest(entry={self.entry!r}, channel={self.channel!r}, "
            f"remote={self.remote!r}, has_query={bool(self.query)!r}, "
            f"has_headers={self.headers is not None!r})"
        )


@dataclass(frozen=True, slots=True)
class GateDecision:
    """门禁结论。``code`` 沿用既有的 ``error_code`` 取值。"""

    outcome: GateOutcome
    identity: IdentityContract | None = None
    error: str = ""
    code: str = ""  # 沿用既有的 error_code 取值，用于日志
    # 拒绝时沿用的完整 extensions（认证器自己的失败结果可能带更多键）；为空时按 code 生成。
    extensions: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def allow(cls, identity: IdentityContract | None = None) -> GateDecision:
        return cls(outcome=GateOutcome.ALLOW, identity=identity)

    @classmethod
    def deny(
        cls,
        error: str,
        code: str = "",
        extensions: Mapping[str, Any] | None = None,
    ) -> GateDecision:
        return cls(
            outcome=GateOutcome.DENY, error=error, code=code, extensions=dict(extensions or {})
        )

    @property
    def allowed(self) -> bool:
        return self.outcome is GateOutcome.ALLOW

    def to_auth_result(self) -> AuthResult:
        """映射成既有 ``AuthResult``，调用方拿到的形状与归一前一致。

        放行结果只多一个 ``identity_source`` 键；拒绝结果与既有失败结果完全一致：
        调用方给了 ``extensions`` 就原样透出，否则按 ``code`` 生成，没有错误码时连
        ``error_code`` 键都没有。
        """
        if self.outcome is GateOutcome.ALLOW:
            if self.identity is None:
                return AuthResult(success=True)
            extensions = dict(self.identity.extensions)
            if self.identity.identity_source is not None:
                extensions["identity_source"] = self.identity.identity_source.value
            return AuthResult(
                success=True, user_id=self.identity.user_id or "", extensions=extensions
            )
        if self.extensions:
            return AuthResult(
                success=False, user_id="", error=self.error, extensions=dict(self.extensions)
            )
        extensions = {"error_code": self.code} if self.code else {}
        return AuthResult(success=False, user_id="", error=self.error, extensions=extensions)


class GateAuthenticator(Protocol):
    """场景认证器：每个入口一个方法，由服务端已选定的场景决定用哪一个实现。"""

    scenario: str

    async def authenticate_handshake(self, request: GateRequest) -> GateDecision: ...

    async def authenticate_frame(self, request: GateRequest) -> GateDecision: ...

    async def authenticate_http(self, request: GateRequest) -> GateDecision: ...


_ENTRY_METHODS = {
    GateEntry.WS_HANDSHAKE: "authenticate_handshake",
    GateEntry.WS_FRAME: "authenticate_frame",
    GateEntry.HTTP_REQUEST: "authenticate_http",
}


class UnifiedGate:
    """按入口把请求交给场景认证器并记录决策；不捕获认证器的异常。

    ``allow_level`` 是放行决策的日志级别。每个业务请求都会经过的入口（企业 HTTP 分发）
    用 DEBUG，避免每个请求多一行 INFO；握手与鉴权开关路径用默认的 INFO。
    """

    def __init__(
        self, authenticator: GateAuthenticator, *, allow_level: int = logging.INFO
    ) -> None:
        for method_name in _ENTRY_METHODS.values():
            if not callable(getattr(authenticator, method_name, None)):
                raise TypeError(f"authenticator is missing {method_name}()")
        self._authenticator = authenticator
        self._allow_level = allow_level

    @property
    def scenario(self) -> str:
        return str(getattr(self._authenticator, "scenario", "") or "")

    async def decide(self, request: GateRequest) -> GateDecision:
        method_name = _ENTRY_METHODS[GateEntry(request.entry)]
        decision = await getattr(self._authenticator, method_name)(request)
        if not isinstance(decision, GateDecision):
            raise TypeError(
                f"authenticator returned {type(decision).__name__}, expected GateDecision"
            )
        log_decision(
            logger,
            entry=request.entry.value,
            scenario=self.scenario,
            channel=request.channel,
            outcome=decision.outcome.value,
            identity_source=(
                decision.identity.identity_source.value
                if decision.identity is not None and decision.identity.identity_source is not None
                else None
            ),
            code=decision.code,
            allow_level=self._allow_level,
        )
        return decision
