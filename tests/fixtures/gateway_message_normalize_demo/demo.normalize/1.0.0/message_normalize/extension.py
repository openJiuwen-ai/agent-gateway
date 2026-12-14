# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Demo package: exercise ``gateway.message_normalize`` through real packaging.

The handler uses the documented ``ops.gateway.message_normalize`` capability and
covers rewrite, direct response, drop and reject outcomes.
"""

from __future__ import annotations

from agent_gateway.extensions_v2.business_models import (
    EVENT_MESSAGE_NORMALIZE,
    BusinessMessage,
    DirectResponse,
    Dropped,
    Rejected,
)


class MessageNormalizeDemo:
    """Rewrite the prompt unless the text asks for a terminal outcome."""

    def register(self, registrar) -> None:
        registrar.register_event_handler(EVENT_MESSAGE_NORMALIZE, self.on_normalize)

    async def on_normalize(self, event, ops, next_handler):
        text = event.event_input.message.text or ""
        if text == "answer":
            return DirectResponse("demo answer")
        if text == "drop":
            return Dropped("demo policy")
        if text == "reject":
            return Rejected("DEMO_DENIED", "blocked by demo package")
        return await ops.gateway.message_normalize(message=BusinessMessage(text.upper()))


def create_extension() -> MessageNormalizeDemo:
    return MessageNormalizeDemo()
