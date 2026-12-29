# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Single-tenant ADX ingress policy for delegated Runtime connections."""

import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from agent_gateway.extensions.runtime_management_extension.pod_http_client import HttpSseAgentServerClient
from agent_gateway.southbound.contracts import ConnectionTarget, TransportKind
from agent_gateway.southbound.control.interfaces import DelegatedControl, ResolvedTarget
from agent_gateway.southbound.control.runtime import FatalRouteError, RouteResult, RuntimeTargetControl


@dataclass(frozen=True)
class AdxIngress:
    origin: str
    port: str
    key: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "AdxIngress | None":
        enabled = os.getenv("GATEWAY_RUNTIME_ADX_ENABLED", "false").strip().lower()
        if enabled in {"", "false", "0"}:
            return None
        if enabled not in {"true", "1"}:
            raise ValueError("invalid GATEWAY_RUNTIME_ADX_ENABLED")
        origin = os.getenv("GATEWAY_RUNTIME_ADX_INGRESS_URL", "").removesuffix("/")
        port = os.getenv("GATEWAY_RUNTIME_ADX_AGENT_PORT", "8766")
        key = os.getenv("GATEWAY_RUNTIME_ADX_INGRESS_KEY", "")
        if not re.fullmatch(r"https://(?:[A-Za-z0-9.-]+|\[[A-Fa-f0-9:]+\])(?::[1-9][0-9]{0,4})?", origin):
            raise ValueError("invalid ADX HTTPS origin")
        if urlsplit(origin).port == 0:
            raise ValueError("invalid ADX ingress port")
        if not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535:
            raise ValueError("invalid ADX agent port")
        if not re.fullmatch(r"[!-~]+", key):
            raise ValueError("invalid ADX ingress key")
        return cls(origin, port, key)

    def endpoint(self, pod_id: str, sse_url: str) -> str:
        base = f"{self.origin}/{pod_id}/{self.port}"
        self.validate_base(base)
        if sse_url != base + "/api/v1/events/stream":
            raise ValueError("invalid ADX route")
        return base

    def validate_base(self, base: str) -> None:
        pattern = re.escape(self.origin) + r"/[A-Za-z0-9_-][A-Za-z0-9._-]*/" + self.port
        if not re.fullmatch(pattern, base):
            raise ValueError("invalid ADX target")

    def authorize(self, root: str, url: str, headers: dict[str, str]) -> None:
        """Bind each outbound request to the exact validated instance prefix."""
        self.validate_base(root.removesuffix("/api/v1"))
        if not root.endswith("/api/v1") or not url.startswith(root + "/"):
            raise ValueError("unexpected ADX destination")
        parsed = httpx.URL(url)
        if (not parsed.path.startswith(urlsplit(root).path + "/")
                or ".." in parsed.path.split("/") or "\\" in parsed.path or parsed.fragment):
            raise ValueError("invalid ADX path")
        reserved = {"authorization", "x-auth", "x-adx-auth", "host", "proxy-authorization"}
        if any(name.lower() in reserved for name in headers):
            raise ValueError("conflicting ADX headers")
        headers["X-Auth"] = self.key


class AdxTargetControl(RuntimeTargetControl):
    def __init__(self, client: DelegatedControl[RouteResult], ingress: AdxIngress) -> None:
        super().__init__(client)
        self._ingress = ingress

    def _resolve_route(self, result: RouteResult) -> ResolvedTarget:
        if result.mtls_deployment_id or result.mtls_binding_id or result.mtls_binding_epoch:
            raise FatalRouteError("ADX cannot use link mTLS binding", code="VALIDATION")
        try:
            endpoint = self._ingress.endpoint(result.pod_id, result.pod_sse_url)
        except ValueError:
            raise FatalRouteError("invalid ADX route", code="VALIDATION") from None
        target = ConnectionTarget(TransportKind.HTTP_SSE, endpoint, instance_id=result.pod_id)
        return ResolvedTarget(target, result.request_id)


class AdxHttpClient(HttpSseAgentServerClient):
    """Only routed traffic may use this connection, including push reconnects."""

    def __init__(self, ingress: AdxIngress, *, retry_push_connect: bool = True) -> None:
        super().__init__(retry_push_connect=retry_push_connect)
        self._ingress = ingress

    async def connect(self, uri: str) -> None:
        self._ingress.validate_base(uri)
        await super().connect(uri)

    def _resolve_api_root(self, base_url: str | None) -> str:
        if base_url:
            self._ingress.validate_base(base_url)
        return super()._resolve_api_root(base_url)

    def _outbound_headers(
        self, headers: dict[str, str], base_url: str | None, url: str,
    ) -> dict[str, str]:
        merged = self._request_headers(headers)
        self._ingress.authorize(self._resolve_api_root(base_url), url, merged)
        return merged
