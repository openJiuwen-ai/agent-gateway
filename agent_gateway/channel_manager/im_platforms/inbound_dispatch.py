# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared inbound message dispatch for IM platform channels."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from typing import Any

from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.extensions_v2.business_models import (
    AdmissionInput, AnonymousPrincipal, BusinessContext,
    IdentityInput, Rejected, ResolvedPrincipal,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business, make_native_admission

logger = logging.getLogger(__name__)


async def dispatch_inbound_message(
    message: Message,
    *,
    router: RobotMessageRouter,
    callback: Callable[[Message], Any] | None,
    claim_delivery: Callable[[], bool] | None = None,
) -> None:
    """Dispatch a message through the channel callback, falling back to the bus.

    A registered callback owns the message: any awaitable result (coroutine,
    generator-coroutine, future) is awaited and its return value is ignored.
    Without a registered callback the message is routed to the bus.
    A deferred sender may synchronously claim delivery after admission.
    A failed claim suppresses both destinations.
    """
    metadata = dict(message.metadata or {})
    provider = str(message.provider or metadata.get("platform") or message.channel_id)
    # These are adapter-decoded platform identifiers, not IAM verification.
    # Existing platform signature/authentication checks remain in adapters.
    platform_user_id = message.user_id or next((metadata.get(key) for key in (
        "user_id", "im_sender_user_id", "feishu_open_id", "open_id",
        "dingtalk_sender_id", "discord_user_id", "slack_user_id",
        "wecom_user_id", "wechat_user_id", "sender_id",
    ) if metadata.get(key)), None)
    identity_hint: dict[str, Any] = {
        "provider": provider,
        "channel_id": str(message.channel_id or ""),
        "session_id": str(message.session_id or ""),
        "user_id": str(platform_user_id) if platform_user_id else None,
    }
    if message.chat_id:
        identity_hint["chat_id"] = str(message.chat_id)
    identity_input = IdentityInput(
        BusinessContext("im", "identity", session_id=message.session_id),
        provider=provider,
        hint=identity_hint,
    )

    async def native_identity(value: IdentityInput):
        if value.provider != identity_input.provider or value.hint != identity_input.hint:
            return Rejected("NOT_SUPPORTED", "native IM identity does not support input changes")
        user_id = value.hint.get("user_id")
        if not user_id:
            return AnonymousPrincipal()
        return ResolvedPrincipal(str(user_id), provenance="platform", attributes={"provider": provider})

    try:
        principal = await invoke_business("gateway.identity_resolve", identity_input, native_identity)
        if isinstance(principal, Rejected):
            return
        resolved = isinstance(principal, ResolvedPrincipal)
        admission_input = AdmissionInput(
            BusinessContext(
                "im", "admission",
                principal_id=principal.principal_id if resolved else None,
                tenant_id=principal.tenant_id if resolved else None,
                session_id=message.session_id,
                provenance=principal.provenance if resolved else "anonymous",
                attributes=principal.attributes,
            ),
            intent="message",
        )

        native_admission = make_native_admission(
            intent=admission_input.intent, attributes=admission_input.attributes, label="IM",
        )

        admission = await invoke_business("gateway.admission_decide", admission_input, native_admission)
        if isinstance(admission, Rejected):
            return
    except Exception:
        logger.warning("IM inbound business decision failed")
        return

    message.user_id = principal.principal_id if resolved else None
    if resolved or "user_id" in metadata:
        metadata["user_id"] = message.user_id
    metadata["gateway_identity"] = {
        "principal_id": message.user_id,
        "tenant_id": principal.tenant_id if resolved else None,
        "provenance": principal.provenance if resolved else "anonymous",
        "attributes": dict(principal.attributes),
    }
    metadata["gateway_admission"] = dict(admission.attributes)
    message.metadata = metadata

    if claim_delivery is not None and not claim_delivery():
        return

    if callback is not None:
        result = callback(message)
        if inspect.isawaitable(result):
            result = await result
        return

    await router.route_user_message(message)


__all__ = ["dispatch_inbound_message"]
