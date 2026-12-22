# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Select the IM attachment guard for the client bound to the upload hook."""

from __future__ import annotations

from typing import Any, Callable

from agent_gateway.routing import e2a_proxy


def require_authenticated_im_route() -> None:
    raise RuntimeError("IM attachment routing requires an authenticated AgentOS user_id")


def allow_im_attachment() -> None:
    pass


def select_im_attachment_guard_from_client(client: Any) -> Callable[[], None]:
    if e2a_proxy.is_agentos_routing_client(client):
        return require_authenticated_im_route
    return allow_im_attachment
