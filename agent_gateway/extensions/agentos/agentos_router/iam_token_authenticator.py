# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""U3 AgentOS 场景的认证器：封装现有 IAM 校验与已覆盖渠道的声明身份对账。

判定逻辑从 ``ManagedRouter.authenticate_http`` 及其辅助方法原样迁入。
``GateDecision.to_auth_result()`` 给出的 ``AuthResult`` 与归一前逐字段相同，放行结果只多一个
``identity_source`` 审计键。

- 鉴权关闭：沿用声明身份（``X-User-Id`` 头，Web 再用 ``?user_id=`` 覆盖），
  ``identity_source=fallback-declared``。
- 鉴权开启：调认证器校验 token；``web``、``tui`` 做声明对账；Web 把核对过的名字写入
  ``extensions["connection_user_id"]``。``identity_source=verified``。
- 认证器抛出的异常原样向上抛，与归一前一致。
"""

from __future__ import annotations

import logging
import urllib.parse
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from agent_gateway.channel_manager.base import ChannelType
from agent_gateway.extensions.agentos.agentos_router.logutil import log_agentos
from agent_gateway.extensions.auth.common import (
    extract_token_from_path_and_headers,
    header_values,
    headers_to_dict,
)
from agent_gateway.extensions.auth.credential_authenticator import (
    AuthContext,
    AuthResult,
    CredentialAuthenticator,
)
from agent_gateway.extensions.auth.gate import GateDecision, GateRequest
from agent_gateway.extensions.auth.identity import (
    AuthMethod,
    IdentityContract,
    IdentitySource,
)

# Web/TUI 连接的身份是握手时声明的 user_id（query / X-User-Id）；IAM 启用时须属于该 token。
_DECLARED_IDENTITY_CHANNELS = frozenset({ChannelType.WEB.value, ChannelType.CLI.value})

_WEB = ChannelType.WEB.value


def _header_user_id(headers: Mapping[str, str]) -> str:
    lowered = {str(k).lower(): str(v or "") for k, v in headers.items()}
    return str(lowered.get("x-user-id", "") or "").strip()


def _query_user_id(path: str) -> str:
    query = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
    return str((query.get("user_id") or [""])[0] or "").strip()


class IamTokenAuthenticator:
    """``scenario="agentos"``：V1 握手回调与 ``authenticate_http`` 共用这一段判定。"""

    scenario = "agentos"

    def __init__(
        self,
        verifier: CredentialAuthenticator | None,
        *,
        logger: logging.Logger,
    ) -> None:
        self._verifier = verifier
        self._logger = logger
        self.reconcile_cron_owner: Callable[[str, str], Awaitable[None]] | None = None

    @property
    def enabled(self) -> bool:
        return self._verifier is not None

    async def authenticate_handshake(self, request: GateRequest) -> GateDecision:
        return await self.authenticate_http(request)

    async def authenticate_frame(self, request: GateRequest) -> GateDecision:
        # WS 帧沿用握手已绑定的连接身份；一期不逐帧外呼 IAM。
        return GateDecision.allow(
            IdentityContract(user_id=request.connection_user_id, auth_method=AuthMethod.DECLARED)
        )

    async def authenticate_http(self, request: GateRequest) -> GateDecision:
        """``request.path`` 已由调用方按 ``allow_query_token`` 处理过。"""
        header_map = headers_to_dict(request.headers)
        token = extract_token_from_path_and_headers(request.path, header_map or request.headers)
        verifier = self._verifier
        if verifier is None:
            return self._declared_fallback(request, header_map)
        context = AuthContext(
            channel_type=request.channel,
            credentials={"token": token or ""},
            headers=dict(header_map),
            remote_addr=request.remote,
        )
        result = await verifier.authenticate(context)
        if result.success:
            log_agentos(
                self._logger,
                logging.INFO,
                "auth.ok",
                user_id=result.user_id,
                channel=request.channel,
                remote=request.remote,
            )
            decision = self._bind_declared_user(request, result)
            reconcile = self.reconcile_cron_owner
            if not decision.allowed or request.channel not in _DECLARED_IDENTITY_CHANNELS or reconcile is None:
                return decision
            username = str((result.extensions or {}).get("username") or "").strip()
            iam_id = str(result.user_id or "").strip()
            if not username or not iam_id:
                return GateDecision.deny("authenticated user identity is missing")
            try:
                await reconcile(username, iam_id)
            except Exception:
                self._logger.exception("Cron owner reconciliation failed during %s handshake", request.channel)
                return GateDecision.deny("Cron owner reconciliation failed", "CRON_OWNER_RECONCILIATION_FAILED")
            return decision
        error_code = ""
        if isinstance(result.extensions, dict):
            error_code = str(result.extensions.get("error_code") or "")
        log_agentos(
            self._logger,
            logging.WARNING,
            "auth.deny",
            user_id=result.user_id,
            channel=request.channel,
            remote=request.remote,
            error=error_code or result.error or "unauthorized",
        )
        # 认证器的失败结果原样透出：错误消息与 extensions 都是它给的那一份。
        return GateDecision.deny(result.error, error_code, extensions=result.extensions)

    def _declared_fallback(self, request: GateRequest, header_map: Mapping[str, str]) -> GateDecision:
        # auth 未启用时回落使用握手头里的 X-User-Id，
        # 否则 user_id 为空会跳过连接计数/延迟清理，导致 agent 泄漏不回收。
        fallback_user_id = _header_user_id(header_map)
        fields: dict[str, Any] = {
            "user_id": fallback_user_id,
            "channel": request.channel,
            "remote": request.remote,
        }
        if not fallback_user_id:
            fields["uid_empty"] = "yes"
        log_agentos(self._logger, logging.DEBUG, "auth.skip", **fields)
        user_id = fallback_user_id
        if request.channel == _WEB:
            query_user_id = _query_user_id(request.path)
            if query_user_id:
                user_id = query_user_id
        return GateDecision.allow(
            IdentityContract(
                user_id=user_id,
                auth_method=AuthMethod.DECLARED,
                identity_source=IdentitySource.FALLBACK_DECLARED,
            )
        )

    def _bind_declared_user(self, request: GateRequest, result: AuthResult) -> GateDecision:
        """Bind the user a Web or TUI connection declares to the token, or refuse the connection.

        The connection's identity is the user_id it declares (query ``user_id``
        or ``X-User-Id``), and AgentServer checks Session ownership against it.
        Each source may declare once: a header container and a dict view of it
        pick different values from repeats. Every declared value must be the
        token's username; declaring nothing is allowed. The IAM user id is not
        accepted, unlike on ``/file-api`` and the web proxy: runtimes, workspaces
        and Session owners are keyed by username, so a connection named by its
        IAM user id would not reach that user's own Sessions. When IAM names no
        username there is no name to bind to, so every declaration is refused.
        For Web the verified identity is recorded as
        ``extensions["connection_user_id"]``, so the connection uses exactly the
        name that was checked instead of reading the request again.
        """
        channel = request.channel
        remote = request.remote
        extensions = dict(result.extensions or {})
        username = str(extensions.get("username") or "").strip()
        if channel in _DECLARED_IDENTITY_CHANNELS:
            # The original container: a dict view keeps only one of repeated values.
            query_values = urllib.parse.parse_qs(urllib.parse.urlparse(request.path).query).get(
                "user_id", []
            )
            declared_headers = header_values(request.headers, "x-user-id")
            if len(query_values) > 1 or len(declared_headers) > 1:
                self._refuse_declared_user(result.user_id, "AMBIGUOUS_USER_ID", channel, remote)
                return GateDecision.deny("user_id 声明不唯一", "AMBIGUOUS_USER_ID")
            declared_query = query_values[0].strip() if query_values else ""
            declared_header = declared_headers[0].strip() if declared_headers else ""
            declared = {value for value in (declared_query, declared_header) if value}
            if not declared <= {username}:
                self._refuse_declared_user(
                    result.user_id, "USER_MISMATCH", channel, remote, declared
                )
                return GateDecision.deny("user_id 与 token 不匹配", "USER_MISMATCH")
            if channel == _WEB:
                extensions["connection_user_id"] = username if declared else ""
        if channel == _WEB and not str(result.user_id or "").strip():
            return GateDecision.deny("authenticated user identity is missing")
        return GateDecision.allow(
            IdentityContract(
                user_id=result.user_id or None,
                extensions=extensions,
                auth_method=AuthMethod.TOKEN,
                identity_source=IdentitySource.VERIFIED,
            )
        )

    def _refuse_declared_user(
        self,
        user_id: str,
        code: str,
        channel: str,
        remote: str,
        declared: set[str] | None = None,
    ) -> None:
        log_agentos(
            self._logger,
            logging.WARNING,
            "auth.user_mismatch",
            user_id=user_id,
            declared=",".join(sorted(declared or ())),
            channel=channel,
            remote=remote,
            error=code,
        )
