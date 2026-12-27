# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Short-TTL STS client for minting caller principal assertion JWTs."""

from __future__ import annotations

import hashlib
import logging
import os
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_PRINCIPAL_CACHE_TTL_S = 45.0
_PRINCIPAL_CACHE_MAX = 1024


class PrincipalAssertionClient:
    """Short-TTL cache calling identity-center STS ``POST /trust/v1/principal``."""

    def __init__(self) -> None:
        self._cache: dict[tuple[str, str, str], tuple[str, float]] = {}

    def clear_cache(self) -> None:
        self._cache.clear()

    def _sts_config(self) -> tuple[str, str]:
        base = (
            os.getenv("SWARM_TRUST_STS_URL")
            or os.getenv("GATEWAY_IDENTITY_CENTER_URL")
            or os.getenv("IDENTITY_CENTER_URL")
            or ""
        ).strip().rstrip("/")
        key = (
            os.getenv("SWARM_TRUST_PRINCIPAL_KEY")
            or os.getenv("TRUST_PROXY_PRINCIPAL_KEY")
            or ""
        ).strip()
        return base, key

    async def mint_principal(
        self,
        *,
        user_id: str,
        org_id: str = "",
        tenant_id: str = "",
        authorization: str = "",
    ) -> str:
        base, key = self._sts_config()
        auth_header = authorization.strip()
        if not base or not user_id or (not auth_header and not key):
            return ""
        resolved_tenant = (tenant_id or org_id).strip()
        cred_digest = hashlib.sha256((auth_header or key).encode("utf-8")).hexdigest()[:16]
        cache_key = (user_id, resolved_tenant, cred_digest)
        now = time.monotonic()
        cached = self._cache.get(cache_key)
        if cached is not None and cached[1] > now:
            return cached[0]
        if auth_header:
            payload: dict[str, Any] = {"tenant": resolved_tenant} if resolved_tenant else {}
            req_headers = {"Authorization": auth_header}
        else:
            payload = {"sub": user_id}
            if org_id:
                payload["org_id"] = org_id
            if tenant_id:
                payload["tenant_id"] = tenant_id
            req_headers = {"Authorization": f"Bearer {key}"}
        try:
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                resp = await client.post(
                    f"{base}/trust/v1/principal",
                    json=payload,
                    headers=req_headers,
                )
        except httpx.HTTPError as exc:
            logger.warning("STS principal exchange unavailable: %s", exc)
            return ""
        if resp.status_code != 200:
            logger.warning("STS principal exchange returned HTTP %s", resp.status_code)
            return ""
        try:
            data = resp.json()
        except ValueError:
            return ""
        token = str(data.get("principal") or data.get("token") or "").strip()
        if not token:
            return ""
        if len(self._cache) >= _PRINCIPAL_CACHE_MAX:
            self._cache = {k: v for k, v in self._cache.items() if v[1] > now}
            if len(self._cache) >= _PRINCIPAL_CACHE_MAX:
                self._cache.clear()
        self._cache[cache_key] = (token, now + _PRINCIPAL_CACHE_TTL_S)
        return token


_PRINCIPAL_CLIENT = PrincipalAssertionClient()


def get_principal_client() -> PrincipalAssertionClient:
    return _PRINCIPAL_CLIENT


__all__ = ["PrincipalAssertionClient", "get_principal_client"]
