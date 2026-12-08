# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve the Manager-authorized display name for main Agent traces."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import OrderedDict
from time import monotonic
from typing import Any

import httpx

from agent_gateway.common.mode_matrix import deprecate_mode, is_single_agent_mode, is_team_mode
from agent_gateway.common.request_ext import (
    METADATA_KEY,
    TRACE_AGENT_NAME_KEY,
    RequestExtCodecError,
    attach_to_metadata,
    encode_internal_header,
)
from agent_gateway.enterprise import is_enterprise

logger = logging.getLogger(__name__)

# A turn can stop waiting while the shared Manager request is still in flight.
_CHAT_WAIT_S = 0.1
_MANAGER_TIMEOUT_S = 1.0
_CACHE_TTL_S = 30.0
_FAILED_LOOKUP_TTL_S = 3.0
_CACHE_MAX_ENTRIES = 256
_ROUTING_FIELDS = ("user_id", "group_id", "bot_id")
USER_ACCESS_TOKEN_COOKIE = "openjiuwen_user_access_token"
LEGACY_ACCESS_TOKEN_COOKIE = "openjiuwen_access_token"

AgentContextScope = tuple[str, str, str, str]


def _context_id(value: Any) -> str:
    return str(value or "").strip()


async def _query_agent_name(scope: AgentContextScope, authorization: str) -> str | None:
    from agent_gateway.enterprise.config.manager_config.core.instance.instance_service import (
        resolve_manager_http_base,
    )

    base_url = resolve_manager_http_base()
    if not base_url:
        return None
    async with asyncio.timeout(_MANAGER_TIMEOUT_S):
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.get(
                f"{base_url}/api/v1/user-console/agent-contexts",
                headers={"authorization": authorization, "accept": "application/json"},
            )
            response.raise_for_status()
            body = response.json()

    data = body.get("data") if isinstance(body, dict) else None
    contexts = data.get("contexts") if isinstance(data, dict) else None
    if not isinstance(contexts, list):
        return None
    matches = [
        item.get("agent_name")
        for item in contexts
        if isinstance(item, dict)
        and _context_id(item.get("cluster_id") or item.get("jiuwenclaw_id")) == scope[0]
        and tuple(_context_id(item.get(field)) for field in _ROUTING_FIELDS) == scope[1:]
    ]
    if len(matches) != 1 or not isinstance(matches[0], str):
        return None
    name = matches[0].strip()
    return name if 0 < len(name) <= 128 else None


class TraceAgentNameLookup:
    """Share short-lived lookups across Web requests and connections."""

    def __init__(self) -> None:
        self._lookups: OrderedDict[
            tuple[AgentContextScope, bytes], tuple[float, asyncio.Task[str | None]]
        ] = OrderedDict()

    async def attach(
        self,
        *,
        params: dict[str, Any],
        metadata: dict[str, Any] | None,
        routing: dict[str, str],
        cluster_id: str,
        authorization: str,
        access_token: str,
        prefetch_only: bool = False,
    ) -> dict[str, Any] | None:
        mode = deprecate_mode(params.get("mode", "agent"))
        if not is_enterprise() or not (is_single_agent_mode(mode) or is_team_mode(mode)):
            return metadata

        cluster_id = _context_id(cluster_id)
        user_id = _context_id(routing.get("user_id"))
        group_id = _context_id(routing.get("group_id"))
        bot_id = _context_id(routing.get("bot_id"))
        if not (cluster_id and user_id and bot_id):
            return metadata

        authorization = authorization or f"Bearer {access_token}"
        scheme, _, credential = authorization.partition(" ")
        if scheme.lower() != "bearer" or not credential.strip():
            return metadata

        task = self._get_or_start((cluster_id, user_id, group_id, bot_id), authorization)
        if task is None or prefetch_only:
            return metadata
        try:
            async with asyncio.timeout(_CHAT_WAIT_S):
                name = await asyncio.shield(task)
        except TimeoutError:
            return metadata
        if not name:
            return metadata

        ext = dict((metadata or {}).get(METADATA_KEY) or {})
        ext[TRACE_AGENT_NAME_KEY] = {"bot_id": bot_id, "name": name}
        try:
            encode_internal_header(ext)
        except RequestExtCodecError:
            # Keep existing request extensions if the optional name exceeds the carrier budget.
            return metadata
        return attach_to_metadata(metadata, ext=ext)

    @staticmethod
    async def _resolve(scope: AgentContextScope, authorization: str) -> str | None:
        try:
            return await _query_agent_name(scope, authorization)
        except Exception as exc:
            # A prefetch may never have a waiter. Never log the credential.
            logger.debug("[WebChannel] Agent display name lookup failed: %s", type(exc).__name__)
            return None

    @staticmethod
    def _expired(task: asyncio.Task[str | None], age: float) -> bool:
        if not task.done():
            return False
        if task.cancelled():
            return True
        ttl = _FAILED_LOOKUP_TTL_S if task.result() is None else _CACHE_TTL_S
        return age >= ttl

    def _get_or_start(self, scope: AgentContextScope, authorization: str) -> asyncio.Task[str | None] | None:
        # An authorization result can only be reused by the same credential and routing scope.
        key = (scope, hashlib.sha256(authorization.encode()).digest())
        now = monotonic()
        started_at, task = self._lookups.get(key, (0.0, None))
        if task is None or self._expired(task, now - started_at):
            if task is None and len(self._lookups) >= _CACHE_MAX_ENTRIES:
                # Keep in-flight tasks discoverable and cap speculative requests.
                oldest_done = next((k for k, (_, t) in self._lookups.items() if t.done()), None)
                if oldest_done is None:
                    return None
                del self._lookups[oldest_done]
            task = asyncio.create_task(self._resolve(scope, authorization))
            self._lookups[key] = (now, task)
        self._lookups.move_to_end(key)
        return task
