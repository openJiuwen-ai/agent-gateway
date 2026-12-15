# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``ops.build`` handler that exposes the Gateway WebUI namespaces."""

from __future__ import annotations

from dataclasses import replace

from openjiuwen.core.events import (
    Event,
    EventHandler,
    EventHandlerOps,
    ExtensionEventBus,
)

from agent_gateway.extensions_v2.handler_ops import make_namespace_ops_build_handler
from agent_gateway.extensions_v2.models import EVENT_UI_RENDER
from agent_gateway.extensions_v2.webui.call_context import CallerFactory
from agent_gateway.extensions_v2.webui.models import (
    RenderStatus,
    UiRenderInput,
    UiRenderOutput,
)


def build_ui_ops_build_handler(
    bus: ExtensionEventBus, *, caller_for: CallerFactory | None = None,
) -> EventHandler:
    """Build the BUILTIN handler that adds the ``ops.ui`` namespace."""

    async def ui_render(ops_view: EventHandlerOps, request: UiRenderInput) -> object:
        # Verb: start a new ui.render chain. The current chain is not advanced.
        owner = ops_view.package_metadata.package_id if ops_view.package_metadata else ""
        if owner:
            if request.target.package_id and request.target.package_id != owner:
                raise ValueError("render target does not belong to the calling package")
            request = replace(request, target=replace(request.target, package_id=owner))
        caller = caller_for(ops_view) if caller_for is not None else None
        if caller_for is not None and (caller is None or not caller.current(request.target)):
            return UiRenderOutput(status=RenderStatus.REJECTED)
        return await bus.trigger(Event(EVENT_UI_RENDER, request), ops_view.session_context, trigger_context=caller)

    return make_namespace_ops_build_handler("ui", {"render": ui_render})
