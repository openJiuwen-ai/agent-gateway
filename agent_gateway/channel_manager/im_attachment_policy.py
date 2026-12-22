# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Select the IM attachment guard for the client bound to the upload hook."""

from typing import Any, Callable

from agent_gateway.routing import e2a_proxy


def select_im_attachment_guard(client: Any) -> Callable[[], None]:
    if e2a_proxy.is_agentos_routing_client(client):
        return _require_authenticated_im_route
    return _allow_im_attachment


def _require_authenticated_im_route() -> None:
    raise RuntimeError("IM attachment routing requires an authenticated AgentOS user_id")


def _allow_im_attachment() -> None:
    pass
