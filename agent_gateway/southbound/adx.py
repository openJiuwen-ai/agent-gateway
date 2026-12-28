# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Single-tenant ADX ingress policy for delegated Runtime connections."""

import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx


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
