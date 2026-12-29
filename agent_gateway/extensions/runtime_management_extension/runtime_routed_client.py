# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runtime extension assembly and compatibility entry point."""

from functools import partial

from agent_gateway.enterprise.plane import load_gateway_link_profile
from agent_gateway.extensions.runtime_management_extension.agent_authorization import authorize_agent
from agent_gateway.extensions.runtime_management_extension.invoke_ids import apply_invoke_ids_to_envelope
from agent_gateway.extensions.runtime_management_extension.pod_http_client import HttpSseAgentServerClient
from agent_gateway.extensions.runtime_management_extension.adx import AdxHttpClient, AdxIngress, AdxTargetControl
from agent_gateway.southbound.orchestration.delegated import client as delegated_client
from agent_gateway.southbound.orchestration.delegated.client import DelegatedAgentClient


class RuntimeRoutedAgentClient(DelegatedAgentClient):
    """Supply Runtime-specific dependencies at the extension boundary."""

    def __init__(self, **kwargs):
        link_profile = load_gateway_link_profile()
        self._ingress = AdxIngress.from_env()
        if self._ingress:
            if link_profile is not None or kwargs.get("http_client") is not None:
                raise ValueError("ADX requires dedicated HTTPS clients without link mTLS")
            factory = partial(AdxHttpClient, self._ingress)
        else:
            factory = partial(HttpSseAgentServerClient, link_profile=link_profile)
        super().__init__(
            authorize=authorize_agent,
            prepare_envelope=apply_invoke_ids_to_envelope,
            http_factory=factory,
            link_profile=link_profile,
            **kwargs,
        )
        if self._ingress:
            self._routeless_http = HttpSseAgentServerClient()

    def _make_target_control(self):
        if self._ingress:
            return AdxTargetControl(self._route, self._ingress)
        return super()._make_target_control()

    async def _interrupt_fallbacks(self) -> list[str]:
        # With ADX, never fan a session interrupt out to unrelated instances.
        return [] if self._ingress else await super()._interrupt_fallbacks()

    async def list_broadcast_targets(self) -> list[str]:
        if not self._ingress:
            return await super().list_broadcast_targets()
        endpoints = await self._known_endpoints()
        for endpoint in endpoints:
            self._ingress.validate_base(endpoint)
        return sorted(endpoints)


def __getattr__(name):
    return getattr(delegated_client, name)
