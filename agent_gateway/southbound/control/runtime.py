# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runtime Manager 会话路由客户端：``route`` / ``touch``，不发业务消息。"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx

from agent_gateway.enterprise.plane import require_gateway_link_profile
from agent_gateway.southbound.contracts import ConnectionTarget, TransportKind
from agent_gateway.southbound.control.interfaces import DelegatedControl, ResolvedTarget, TargetRequest

if TYPE_CHECKING:
    from openjiuwen_runtime.foundation.security.link_profile import LinkProfile

logger = logging.getLogger(__name__)

# HLD §3.1：过载可重试；CONFIG_NOT_FOUND 虽是 503 但不可重试。
_RETRYABLE_CODES = frozenset(
    {"SCOPE_QUEUE_FULL", "SCOPE_FULL_TIMEOUT", "NO_POD_AVAILABLE", "TRANSPORT"}
)
_FATAL_CODES = frozenset({"VALIDATION", "CONFIG_NOT_FOUND"})


@dataclass(frozen=True)
class RouteResult:
    pod_sse_url: str
    pod_id: str
    request_id: str
    mtls_deployment_id: str = ""
    mtls_binding_id: str = ""
    mtls_binding_epoch: int = 0
    allocation_token: str = ""


class RouteError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        retry_after: int | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after
        self.status_code = status_code


def failed_before_dispatch(error: BaseException, request_id: str) -> bool:
    """Match an interrupted admission or failed initial route to this exact stream."""
    return bool(request_id) and getattr(error, "_gateway_undispatched_request_id", None) == request_id


class RetryableRouteError(RouteError):
    """编排可用同一 ``request_id`` 再调 ``route``。"""


class FatalRouteError(RouteError):
    """参数错 / 无配置，不要重试。"""


class AgentAdmissionError(FatalRouteError):
    """Agent authorization stopped the request before any host dispatch."""


class RuntimeTargetControl:
    """Adapt the Runtime session API to the shared target contract."""

    def __init__(self, client: DelegatedControl[RouteResult]) -> None:
        self._client = client
        self._allocations: dict[str, str] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._lock_refs: dict[str, int] = {}

    def _retain_session_lock(self, session_id: str) -> asyncio.Lock:
        lock = self._session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_id] = lock
        self._lock_refs[session_id] = self._lock_refs.get(session_id, 0) + 1
        return lock

    def _release_session_lock(self, session_id: str, *, release: bool) -> None:
        lock = self._session_locks.get(session_id)
        if lock is not None and release and lock.locked():
            lock.release()
        refs = self._lock_refs.get(session_id, 1) - 1
        if refs <= 0:
            self._lock_refs.pop(session_id, None)
            if lock is not None and self._session_locks.get(session_id) is lock:
                self._session_locks.pop(session_id, None)
        else:
            self._lock_refs[session_id] = refs

    async def resolve_target(self, request: TargetRequest) -> ResolvedTarget:
        # Serialize allocation, commit and release for one session so a later
        # allocation cannot overwrite the credential of an in-flight route.
        lock = self._retain_session_lock(request.session_id)
        try:
            await lock.acquire()
        except BaseException:
            self._release_session_lock(request.session_id, release=False)
            raise
        try:
            result = await self._client.route(
                session_id=request.session_id,
                group_id=request.group_id,
                bot_id=request.bot_id,
                request_id=request.request_id,
                user_id=request.user_id,
            )
            parsed = urlsplit((result.pod_sse_url or "").strip())
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise FatalRouteError("invalid pod_sse_url", code="VALIDATION")
            binding = None
            if result.mtls_deployment_id and result.mtls_binding_id and result.mtls_binding_epoch > 0:
                from openjiuwen_runtime.foundation.security.link_mtls_config import MTLSDeploymentIdentity

                binding = MTLSDeploymentIdentity(
                    result.mtls_deployment_id, result.mtls_binding_id, result.mtls_binding_epoch,
                )
            target = ConnectionTarget(
                TransportKind.HTTP_SSE, f"{parsed.scheme}://{parsed.netloc}",
                instance_id=result.pod_id, binding=binding,
            )
            token = result.allocation_token or None
        except BaseException:
            self._release_session_lock(request.session_id, release=True)
            raise
        if token is None:
            self._release_session_lock(request.session_id, release=True)
        else:
            self._allocations[request.session_id] = token
        return ResolvedTarget(target, result.request_id, allocation_token=token)

    async def commit_target(self, request: TargetRequest, allocation_token: str | None = None) -> None:
        """Forget the allocation credential once the route is committed."""
        if not allocation_token or self._allocations.get(request.session_id) != allocation_token:
            return
        self._allocations.pop(request.session_id, None)
        self._release_session_lock(request.session_id, release=True)

    async def release_target(
        self, request: TargetRequest, allocation_token: str | None = None,
    ) -> None:
        """Best-effort compensation for an allocation that was not committed."""
        if not allocation_token or self._allocations.get(request.session_id) != allocation_token:
            return
        self._allocations.pop(request.session_id, None)
        try:
            await self._client.rebind(
                from_session_id=request.session_id,
                to_session_id=None,
                request_id=uuid.uuid4().hex,
            )
        finally:
            self._release_session_lock(request.session_id, release=True)


class RuntimeSessionRouteClient:
    """``POST /api/session/route``、``POST /api/session/touch``。"""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
        http_client: httpx.AsyncClient | None = None,
        link_profile: LinkProfile | None = None,
    ) -> None:
        require_gateway_link_profile(link_profile)
        root = (
            (
                base_url
                or os.getenv("GATEWAY_RUNTIME_MANAGER_URL", "http://127.0.0.1:8091")
            )
            .strip()
            .rstrip("/")
        )
        if not root:
            root = "http://127.0.0.1:8091"
        self._link_profile = link_profile
        if link_profile is not None:
            if base_url is None and not os.getenv("GATEWAY_RUNTIME_MANAGER_URL", ""):
                root = "link://runtime"
            root = link_profile.endpoint(root, role="runtime")
        self._route_url = f"{root}/api/session/route"
        self._touch_url = f"{root}/api/session/touch"
        self._rebind_url = f"{root}/api/session/rebind"
        if http_client is not None:
            self._http = http_client
            self._owns_http = False
        else:
            timeout = timeout_seconds
            if timeout is None:
                try:
                    timeout = float(os.getenv("GATEWAY_RUNTIME_MANAGER_TIMEOUT", "300"))
                except (TypeError, ValueError):
                    timeout = 300.0
            if timeout <= 0:
                timeout = 300.0
            # route 可能排队到 scope_full_timeout（默认 30s），连接超时单独收短
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(timeout, connect=min(5.0, timeout)),
                follow_redirects=False,
                trust_env=False,
                **(link_profile.client_kwargs(role="runtime") if link_profile is not None else {}),
            )
            self._owns_http = True

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "RuntimeSessionRouteClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def route(
        self,
        *,
        session_id: str,
        group_id: str,
        bot_id: str,
        request_id: str,
        user_id: str | None = None,
    ) -> RouteResult:
        session_id = (session_id or "").strip()
        group_id = (group_id or "").strip()
        bot_id = (bot_id or "").strip()
        request_id = (request_id or "").strip()
        user_id = (user_id or "").strip() or None
        if not (session_id and group_id and bot_id and request_id):
            raise FatalRouteError(
                "route requires session_id/group_id/bot_id/request_id",
                code="VALIDATION",
            )

        metadata = {
            "request_id": request_id,
            "session_id": session_id,
            "bot_id": bot_id,
            "extra": {"group_id": group_id},
        }
        if user_id:
            metadata["user_id"] = user_id
        body = await self._post(
            self._route_url,
            {"type": "route", "metadata": metadata, "rawdata": {}},
        )
        rawdata = _rawdata(body)
        pod_sse_url = str(rawdata.get("pod_sse_url") or "").strip()
        pod_id = str(rawdata.get("pod_id") or "").strip()
        if not pod_sse_url or not pod_id:
            raise FatalRouteError(
                "route response missing pod_sse_url/pod_id",
                code="VALIDATION",
            )
        logger.debug(
            "[SessionRoute] routed: session=%s pod=%s url=%s request_id=%s",
            session_id,
            pod_id,
            pod_sse_url,
            request_id,
        )
        result = RouteResult(
            pod_sse_url=pod_sse_url,
            pod_id=pod_id,
            request_id=request_id,
            mtls_deployment_id=str(rawdata.get("mtls_deployment_id") or "").strip(),
            mtls_binding_id=str(rawdata.get("mtls_binding_id") or "").strip(),
            mtls_binding_epoch=_positive_int(rawdata.get("mtls_binding_epoch")),
            allocation_token=str(rawdata.get("allocation_token") or "").strip(),
        )
        self._validate_route_binding(result)
        return result

    async def touch(self, *, session_id: str, request_id: str) -> bool:
        """保活。返回 False 表示会话已过期，编排应重新 ``route``。"""
        session_id = (session_id or "").strip()
        request_id = (request_id or "").strip()
        if not (session_id and request_id):
            raise FatalRouteError(
                "touch requires session_id/request_id",
                code="VALIDATION",
            )
        body = await self._post(
            self._touch_url,
            {
                "type": "touch",
                "metadata": {"request_id": request_id, "session_id": session_id},
                "rawdata": {},
            },
        )
        rawdata = _rawdata(body)
        touched = bool(rawdata.get("touched"))
        logger.debug("[SessionRoute] touch: session=%s touched=%s", session_id, touched)
        return touched

    async def rebind(
        self,
        *,
        from_session_id: str,
        to_session_id: str | None,
        request_id: str,
    ) -> str:
        """session.create 临时 key 原子改绑为真实 id（2026-09-session-create-rebind）。

        ``to_session_id`` 为空 = 驱逐（create 失败立即释放槽位）。返回 runtime 侧
        action（noop/rubble/evicted/overtaken/rebound）；失败上抛 ``RouteError``，
        由调用方（routed client 钩子）决定降级——本方法不吞错。
        """
        from_session_id = (from_session_id or "").strip()
        request_id = (request_id or "").strip()
        to_session_id = (to_session_id or "").strip()
        if not (from_session_id and request_id):
            raise FatalRouteError(
                "rebind requires from_session_id/request_id",
                code="VALIDATION",
            )
        body = await self._post(
            self._rebind_url,
            {
                "type": "rebind",
                "metadata": {"request_id": request_id, "session_id": from_session_id},
                "rawdata": {"to": to_session_id},
            },
        )
        rawdata = _rawdata(body)
        action = str(rawdata.get("action") or "").strip()
        if not action:
            raise FatalRouteError(
                "rebind response missing action",
                code="VALIDATION",
            )
        logger.debug(
            "[SessionRoute] rebind: from=%s to=%s action=%s request_id=%s",
            from_session_id,
            to_session_id or "(evict)",
            action,
            request_id,
        )
        return action

    async def _post(self, url: str, envelope: dict) -> dict:
        try:
            response = await self._http.post(
                url,
                json=envelope,
                headers=self._link_profile.headers() if self._link_profile is not None else {},
            )
        except httpx.RequestError as exc:
            logger.warning("[SessionRoute] transport error: url=%s error=%s", url, exc)
            raise RetryableRouteError(
                f"request failed: {exc}", code="TRANSPORT"
            ) from exc
        body = _json_object(response)
        if response.status_code >= 400 or body.get("ok") is False:
            raise _error_from_response(response, body)
        return body

    def _validate_route_binding(self, result: RouteResult) -> None:
        profile = self._link_profile
        if profile is None:
            return
        if (
            result.mtls_deployment_id != profile.mtls_deployment_id
            or result.mtls_binding_id != profile.mtls_binding_id
            or result.mtls_binding_epoch != profile.mtls_binding_epoch
        ):
            raise FatalRouteError(
                "runtime route response link binding mismatch",
                code="LINK_BINDING_MISMATCH",
            )


def _rawdata(body: dict) -> dict:
    raw = body.get("rawdata")
    return raw if isinstance(raw, dict) else body


def _positive_int(value: object) -> int:
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def _json_object(response: httpx.Response) -> dict:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _error_from_response(response: httpx.Response, body: dict) -> RouteError:
    code = str(body.get("error_code") or "").strip()
    if not code:
        code = (
            "TRANSPORT"
            if response.status_code >= 500 or response.status_code == 429
            else "VALIDATION"
        )
    message = str(body.get("error_message") or body.get("message") or "").strip()
    if not message:
        message = f"request failed: http={response.status_code} code={code}"
    retry_after = body.get("retry_after")
    if retry_after is None:
        retry_after = response.headers.get("Retry-After")
    try:
        retry_after_int = int(retry_after) if retry_after not in (None, "") else None
    except (TypeError, ValueError):
        retry_after_int = None
    if code in _RETRYABLE_CODES:
        cls = RetryableRouteError
    elif code in _FATAL_CODES:
        cls = FatalRouteError
    elif response.status_code >= 500 or response.status_code == 429:
        cls = RetryableRouteError
    else:
        cls = FatalRouteError
    return cls(
        message,
        code=code,
        retry_after=retry_after_int,
        status_code=response.status_code,
    )
