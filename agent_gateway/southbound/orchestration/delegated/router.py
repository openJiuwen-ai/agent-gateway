# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Select AgentServer endpoints for Runtime-managed sessions."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from itertools import chain

from agent_gateway.southbound.control.interfaces import TargetRequest
from agent_gateway.southbound.control.runtime import (
    FatalRouteError,
    RetryableRouteError,
    RouteResult,
    connection_target_from_route,
)
from agent_gateway.southbound.orchestration.delegated.rpc_origins import RpcOriginTable
from agent_gateway.southbound.orchestration.route_policy import RoutePolicy

# Keep retry warnings under the existing client logger.
logger = logging.getLogger("agent_gateway.southbound.orchestration.delegated.client")

# 路由阶段总预算（含每次 route 请求本身的耗时）：覆盖 Runtime Manager 默认
# 30s 分配队列后仍有重试余量。
_ROUTE_BUDGET_SECONDS = 60.0
# 单次重试前允许的最长等待。超过这个值的 Retry-After 不做等待，直接放弃重试并
# 把原始可重试错误抛回 —— 提前重试会加重上游拥塞，照睡会挂住用户请求。
_MAX_RETRY_DELAY_SECONDS = 5.0


class RoutelessTargetMissing(FatalRouteError):
    """routeless 管理请求没有可用的目标地址。

    独立 Pod 部署下 Gateway 与 AgentServer 不在同一主机，回环地址必然连不上；
    与其等到 HTTP 连接失败，不如在发请求前明确报错。
    """

    def __init__(self, method: str) -> None:
        super().__init__(
            f"routeless method {method!r} has no target: set "
            "GATEWAY_RUNTIME_DEFAULT_HTTP_BASE (or AGENT_SERVER_HOST/AGENT_HTTP_PORT) "
            "to the AgentServer HTTP endpoint; for a colocated AgentServer, "
            "set GATEWAY_RUNTIME_COLOCATED_AGENT=1",
            code="SERVICE_UNAVAILABLE",
        )


def default_http_base() -> str | None:
    """管理类请求（reload_config 等）的 Agent HTTP Base；无法确定时返回 ``None``。

    解析顺序：
    1. ``GATEWAY_RUNTIME_DEFAULT_HTTP_BASE`` —— 显式目标，最可靠；
    2. ``AGENT_SERVER_HOST`` / ``AGENT_HTTP_PORT`` —— 显式主机端口；
    3. 两者都没配时**不再默认回环地址**：只有 Gateway 与 AgentServer 同机
       （``GATEWAY_RUNTIME_COLOCATED_AGENT=1``）才回落到 ``127.0.0.1:8766``。

    须指向 Agent ``http_server``（默认 ``AGENT_HTTP_PORT=8766``），**不要**打 WS 口
    ``AGENT_SERVER_PORT=18092``（对该口发 HTTP 会 426/400 且无 JSON）。
    """
    explicit = os.getenv("GATEWAY_RUNTIME_DEFAULT_HTTP_BASE", "").strip()
    if explicit:
        return explicit.rstrip("/")
    host = os.getenv("AGENT_SERVER_HOST", "").strip()
    port = os.getenv("AGENT_HTTP_PORT", "").strip()
    if host or port:
        return f"http://{host or '127.0.0.1'}:{port or '8766'}"
    if os.getenv("GATEWAY_RUNTIME_COLOCATED_AGENT", "").strip().lower() in {
        "1", "true", "yes", "on",
    }:
        # Gateway 与 AgentServer 同机的显式确认。
        return "http://127.0.0.1:8766"
    return None


class DelegatedRouter(RoutePolicy[TargetRequest, tuple[str, str]]):
    """Select Pods without owning their lifecycle, push connections or business requests."""

    def __init__(
        self, *, route: Callable[..., Awaitable[RouteResult]], rpc_origins: RpcOriginTable, route_attempts: int,
    ) -> None:
        self._route = route
        self._rpc_origins = rpc_origins
        self._route_attempts = max(1, int(route_attempts))

    def resolve_reply(self, *, session_id: str, jsonrpc_id: str | int | None) -> str:
        """Reply only to the Pod waiting for this call, even if session routing has changed."""
        key = (session_id, str(jsonrpc_id) if jsonrpc_id is not None else "")
        return self._rpc_origins.consume(key).base_url

    @staticmethod
    def interrupt_targets(streaming: Sequence[str], routed: str, connected: Sequence[str]) -> list[str]:
        """Try the most recent streams first, then the routed Pod and other connected Pods."""
        ordered: list[str] = []
        for candidate in chain(reversed(streaming), (routed,)):
            text = (candidate or "").strip()
            if text and text not in ordered:
                ordered.append(text)
        for base in connected:
            if base and base not in ordered:
                ordered.append(base)
        return ordered

    @asynccontextmanager
    async def resolve(self, request: TargetRequest) -> AsyncIterator[tuple[str, str]]:
        """Yield the Pod URL and route ID for one send. Runtime owns the Pod lifetime."""
        yield await self.lookup(request)

    async def lookup(
        self,
        request: TargetRequest,
        *,
        budget_seconds: float = _ROUTE_BUDGET_SECONDS,
    ) -> tuple[str, str]:
        """Retry only the Runtime lookup, keeping one request ID and one deadline."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget_seconds
        budget = asyncio.timeout_at(deadline)
        last_error: RetryableRouteError | None = None
        try:
            async with budget:
                for attempt in range(1, self._route_attempts + 1):
                    try:
                        result = await self._route(
                            session_id=request.session_id,
                            group_id=request.group_id,
                            bot_id=request.bot_id,
                            request_id=request.request_id,
                            user_id=request.user_id,
                        )
                        target = connection_target_from_route(result)
                    except RetryableRouteError as exc:
                        last_error = exc
                        delay = exc.retry_after
                        if delay is None or delay <= 0:
                            delay = 1.0
                        # Do not retry earlier than the server requested. Return the
                        # original retryable error when we cannot afford the wait.
                        if (
                            attempt >= self._route_attempts
                            or delay > _MAX_RETRY_DELAY_SECONDS
                            or delay >= deadline - loop.time()
                        ):
                            raise
                        logger.warning(
                            "[RuntimeRouted] route retry: code=%s attempt=%s/%s sleep=%.1fs",
                            exc.code, attempt, self._route_attempts, delay,
                        )
                        await asyncio.sleep(delay)
                    else:
                        return target.endpoint, result.request_id or request.request_id
        except TimeoutError as exc:
            if not budget.expired():
                raise
            if last_error is not None:
                # 预算到点前服务端已经给过退避提示（retry_after），直接重抛原错误，
                # 让调用方能按服务端建议的时长退避；换成通用错误会丢掉这个信息。
                logger.warning(
                    "[RuntimeRouted] route budget exhausted (%.1fs), "
                    "re-raising last retryable error: code=%s retry_after=%s",
                    budget_seconds,
                    last_error.code,
                    last_error.retry_after,
                )
                raise last_error from exc
            raise RetryableRouteError("route deadline exceeded", code="TRANSPORT") from exc
        raise RetryableRouteError("route failed", code="TRANSPORT")
