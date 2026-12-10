# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Manager 写库后通知 agent-runtime 强制刷新 AgentServer Pod（与 RuntimeRoutedAgentClient 无关）。"""
# 走 config_refresh（优雅日落）：老 Pod 停接新会话、存量会话亲和不受影响，
# runtime 重读 DB 存量配置后由 autoscale 重建——区别于 cleanup 批删（强杀，
# 中断进行中会话，仅灾难恢复/重部署用）。

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from typing import TYPE_CHECKING, Any

import httpx

from agent_gateway.enterprise.plane import load_gateway_link_profile

if TYPE_CHECKING:
    from openjiuwen_runtime.foundation.security.link_profile import LinkProfile


def _read_env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()

logger = logging.getLogger(__name__)

_DEBOUNCE_SECONDS = 2.0
_config_update_handle: asyncio.TimerHandle | None = None


def _invalidate_gateway_enterprise_config_caches() -> None:
    """失效 Gateway 进程内企业配置缓存。

    Manager 写库后立刻清掉本进程 ``effective.loader`` 的 TTL 缓存，
    避免后续读配置仍命中旧数据。
    """
    try:
        from agent_gateway.enterprise.config.effective.loader import (
            invalidate_enterprise_config_caches,
        )

        invalidate_enterprise_config_caches()
    except Exception:  # noqa: BLE001
        logger.debug(
            "[ManagerConfigReceiver] invalidate gateway enterprise config cache failed",
            exc_info=True,
        )


def trigger_runtime_config_update() -> None:
    """企业配置变更：先失效本进程缓存，再防抖请求 agent-runtime 强制刷新（日落老 Pod + 按新配置重建）。"""
    # 必须在任何 early-return 之前：即便 Runtime URL 未配置，本进程读配置也要看到新库。
    _invalidate_gateway_enterprise_config_caches()
    base = _read_env("GATEWAY_RUNTIME_MANAGER_URL")
    if not base:
        try:
            profile = load_gateway_link_profile()
            if profile is not None and "runtime" in profile.current().get("endpoints", {}):
                base = "link://runtime"
        except Exception:
            logger.exception("[ManagerConfigReceiver] invalid runtime link profile")
            return
    if not base:
        logger.debug(
            "[ManagerConfigReceiver] GATEWAY_RUNTIME_MANAGER_URL unset, skip runtime notify"
        )
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning(
            "[ManagerConfigReceiver] no running event loop, runtime config update skipped"
        )
        return

    global _config_update_handle
    if _config_update_handle is not None:
        _config_update_handle.cancel()
    _config_update_handle = loop.call_later(
        _DEBOUNCE_SECONDS,
        _schedule_agentserver_refresh,
    )
    logger.info(
        "[ManagerConfigReceiver] agentserver refresh debounced %.1fs",
        _DEBOUNCE_SECONDS,
    )


def _schedule_agentserver_refresh() -> None:
    global _config_update_handle
    _config_update_handle = None
    try:
        loop = asyncio.get_running_loop()

        async def _reload_then_refresh() -> None:
            # reload first: cancelling old-policy rounds on the live
            # Pods recovers their stuck sessions within seconds. The sunset
            # below rebuilds Pods for future sessions at its own pace.
            await _broadcast_agent_reload_on_connected_pods()
            await _request_agentserver_refresh()

        loop.create_task(
            _reload_then_refresh(),
            name="runtime-agentserver-refresh",
        )
    except RuntimeError:
        logger.warning(
            "[ManagerConfigReceiver] no running event loop, agentserver refresh skipped"
        )


async def _broadcast_agent_reload_on_connected_pods() -> None:
    """Ask connected AgentServer Pods to apply the manager-side config change.

    The config_refresh sunset preserves live session affinity on purpose: a
    Pod holding a live team runtime never re-reads the changed template
    until it is asked. ``agent.reload_config`` cancels those old-policy rounds
    so the stuck sessions recover while the sunset rebuild handles the
    future ones. Non-runtime deployments have no pod-routed client and skip
    this broadcast (their reload travels the local config-save path).
    """
    try:
        from agent_gateway.extensions.registry import ExtensionRegistry

        ext = ExtensionRegistry.get_instance().get_agent_server_client_extension()
        client = ext.get_client() if ext is not None else None
    except Exception as exc:  # noqa: BLE001 - the sunset path must still run
        logger.warning(
            "[ManagerConfigReceiver] agent reload client lookup failed: %s", exc
        )
        return
    broadcast = getattr(client, "broadcast_agent_reload", None)
    if not callable(broadcast):
        return
    try:
        outcomes = await broadcast()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[ManagerConfigReceiver] agent reload broadcast failed: %s", exc
        )
        return
    logger.info(
        "[ManagerConfigReceiver] agent reload broadcast outcomes: %s", outcomes
    )


async def _request_agentserver_refresh(
    link_profile: LinkProfile | None = None,
) -> None:
    base = _read_env("GATEWAY_RUNTIME_MANAGER_URL").rstrip("/")
    profile = link_profile if link_profile is not None else load_gateway_link_profile()
    if not base and profile is not None:
        base = "link://runtime"
    if not base:
        return
    # 与 session route 客户端共用同一变量，未配置时同为 300s。
    # config_refresh 在锁内按 scope 日落，规模大时可超过原先的 40s。
    try:
        timeout = float(_read_env("GATEWAY_RUNTIME_MANAGER_TIMEOUT", "300") or "300")
    except (TypeError, ValueError):
        timeout = 300.0
    if timeout <= 0:
        timeout = 300.0

    # config_refresh 是无载荷端点（rawdata 非空 → 400），配置由 runtime 自行重读 DB
    url = f"{base}/api/session/config_refresh"
    body: dict[str, Any] = {
        "type": "config_refresh",
        "metadata": {"request_id": f"cfg-{uuid.uuid4().hex[:12]}"},
        "rawdata": {},
    }
    try:
        if profile is not None:
            base = profile.endpoint(base, role="runtime")
            url = f"{base}/api/session/config_refresh"
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(5.0, timeout)),
            follow_redirects=False,
            trust_env=False,
            **(profile.client_kwargs(role="runtime") if profile is not None else {}),
        ) as client:
            resp = await client.post(
                url,
                json=body,
                headers=profile.headers() if profile is not None else {},
            )
        if resp.status_code != 200:
            logger.warning(
                "[ManagerConfigReceiver] agentserver refresh failed status=%s body=%s",
                resp.status_code,
                resp.text[:200],
            )
            return
        payload = resp.json()
        raw = payload.get("rawdata") if isinstance(payload.get("rawdata"), dict) else payload
        scopes_refreshed = raw.get("scopes_refreshed") if isinstance(raw, dict) else None
        pods_sunset = raw.get("pods_sunset") if isinstance(raw, dict) else None
        logger.info(
            "[ManagerConfigReceiver] agentserver refresh ok scopes_refreshed=%s pods_sunset=%s",
            scopes_refreshed,
            pods_sunset,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[ManagerConfigReceiver] agentserver refresh request failed: %s",
            exc,
        )
