# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runtime extension assembly and compatibility entry point."""

from functools import partial

from agent_gateway.enterprise.plane import load_gateway_link_profile
from agent_gateway.extensions.runtime_management_extension.agent_authorization import authorize_agent
from agent_gateway.extensions.runtime_management_extension.invoke_ids import apply_invoke_ids_to_envelope
from agent_gateway.extensions.runtime_management_extension.pod_http_client import HttpSseAgentServerClient
from agent_gateway.southbound.adx import AdxIngress
from agent_gateway.southbound.orchestration.delegated import client as delegated_client
from agent_gateway.southbound.orchestration.delegated.client import DelegatedAgentClient


class RuntimeRoutedAgentClient(DelegatedAgentClient):
    """Supply Runtime-specific dependencies at the extension boundary."""

    def __init__(self, **kwargs):
        link_profile = load_gateway_link_profile()
        super().__init__(
            adx=AdxIngress.from_env(),
            authorize=authorize_agent,
            prepare_envelope=apply_invoke_ids_to_envelope,
            http_factory=partial(HttpSseAgentServerClient, link_profile=link_profile),
            link_profile=link_profile,
            **kwargs,
        )


def __getattr__(name):
    return getattr(delegated_client, name)
