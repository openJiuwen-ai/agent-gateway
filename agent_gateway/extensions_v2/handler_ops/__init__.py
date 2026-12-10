# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``ops.build`` handlers that publish Gateway capability namespaces."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from openjiuwen.core.events import (
    Event,
    EventHandler,
    EventHandlerOps,
    EventHandlerOpsBuilder,
    EventNext,
)


def make_ops_build_handler(
    configure: Callable[[EventHandlerOpsBuilder], None],
) -> EventHandler:
    """Wrap an ``EventHandlerOpsBuilder`` callback as an ``ops.build`` BUILTIN handler."""

    async def ops_build(
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> EventHandlerOpsBuilder:
        del ops
        builder = await next_handler(event)
        if not isinstance(builder, EventHandlerOpsBuilder):
            raise TypeError("ops.build must return EventHandlerOpsBuilder")
        configure(builder)
        return builder

    return ops_build


def make_namespace_ops_build_handler(
    namespace: str,
    methods: Mapping[str, Callable[..., Any]],
) -> EventHandler:
    """Build an ``ops.build`` handler that registers one namespace and its methods."""
    frozen_methods = tuple(methods.items())

    def configure(builder: EventHandlerOpsBuilder) -> None:
        builder.add_namespace(namespace)
        for method_name, method in frozen_methods:
            builder.add_method(namespace, method_name, method)

    return make_ops_build_handler(configure)


__all__ = [
    "make_namespace_ops_build_handler",
    "make_ops_build_handler",
]
