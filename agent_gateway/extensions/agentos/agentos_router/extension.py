# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

from __future__ import annotations

import ssl
from collections.abc import Callable, Mapping
from typing import Any

from agent_gateway.southbound.clients.base import AgentServerClient
from agent_gateway.common.client.third_agent import ThirdAgent

from agent_gateway.extensions.sdk.agent_server_client import AgentServerClientExtension
from agent_gateway.extensions.sdk.third_agent import ThirdAgentExtension
from agent_gateway.common.config import get_config
from agent_gateway.common.security.link_tls import ClientTLS
from agent_gateway.extensions.agentos.agentos_router.agentos_authenticator import AgentOSAuthenticator
from agent_gateway.extensions.agentos.agentos_router.config import (
    agentos_router_selected,
)
from agent_gateway.extensions.adx.config import (
    AdxRouterConfig, load_router_config as load_adx_config,
)
from agent_gateway.extensions.agentos.agentos_router.third_agent import AgentOSThirdAgent


class AgentOSRouter(AgentServerClientExtension, ThirdAgentExtension):
    """AgentOS southbound Router extension (AgentServerClient + ThirdAgent)."""

    def __init__(self, config: AdxRouterConfig) -> None:
        from agent_gateway.extensions.adx.router_client import AdxRouterClient
        self._config = config
        settings = config.router
        auth_client = None
        if settings.auth_enabled:
            auth_client = AgentOSAuthenticator(
                settings.auth_service_url, settings.timeout,
                ssl_context=ClientTLS.from_env("auth_service").ssl_context(settings.auth_service_url),
            )
        self._router_client = AdxRouterClient(config, auth_client=auth_client)
        self._third_agent = AgentOSThirdAgent(self._router_client)
        self._closed = False

    async def initialize(self, config) -> None:
        del config

    def get_client(self) -> AgentServerClient:
        return self._router_client

    def create_config_updater(
        self,
        config: Mapping[str, Any],
        *,
        config_provider: Callable[[], Mapping[str, Any]],
    ) -> Any:
        from agent_gateway.extensions.agentos.config_updater.service import ConfigUpdaterService
        from agent_gateway.common.cron_settings import load_cron_store_settings

        return ConfigUpdaterService(
            etcd_endpoints=list(load_cron_store_settings(dict(config)).endpoints),
            config=config,
            config_provider=config_provider,
            overrides_handler=self._router_client.apply_remote_overrides,
        )

    def get_third_agent(self) -> ThirdAgent:
        return self._third_agent

    @property
    def web_ssl_context(self) -> ssl.SSLContext | None:
        """Trust settings for the web-proxy upstream, which is the ADX ingress."""
        return self._router_client.ingress_ssl_context

    async def resolve_web_endpoint(
        self,
        user_id: str,
        agent_type: str,
        protocol: str,
        *,
        acquire: bool = False,
        trace_id: str | None = None,
    ) -> str | None:
        """Delegate to router client for the WebChannel agent UI proxy."""
        kwargs: dict[str, Any] = {"acquire": acquire}
        if trace_id:
            kwargs["trace_id"] = trace_id
        return await self._router_client.resolve_web_endpoint(
            user_id, agent_type, protocol, **kwargs
        )

    async def release_web_endpoint(self, user_id: str, agent_type: str) -> None:
        """Drop one web-proxy task hold taken by ``resolve_web_endpoint``."""
        await self._router_client.release_web_endpoint(user_id, agent_type)

    async def acquire_web_endpoint(
        self, user_id: str, agent_type: str, protocol: str, *, trace_id: str | None = None,
    ):
        """Resolve an endpoint with a generation-specific activity hold."""
        kwargs: dict[str, Any] = {"acquire": True, "return_hold": True}
        if trace_id:
            kwargs["trace_id"] = trace_id
        return await self._router_client.resolve_web_endpoint(
            user_id, agent_type, protocol, **kwargs
        )

    def set_key_issuer(
        self,
        key_issuer,
        *,
        ephemeral_key_ttl_sec: float = 300.0,
    ) -> None:
        """Inject AgentOS SSH key issuer (or clear)."""
        self._router_client.set_key_issuer(
            key_issuer,
            ephemeral_key_ttl_sec=ephemeral_key_ttl_sec,
        )

    async def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._router_client.shutdown()


async def register_extensions(registry):
    config = get_config()
    if not agentos_router_selected(config):
        return []
    settings = load_adx_config(config)
    extension = AgentOSRouter(settings)
    registry.register_agent_server_client(extension)
    registry.register_third_agent(extension)
    return [extension]
