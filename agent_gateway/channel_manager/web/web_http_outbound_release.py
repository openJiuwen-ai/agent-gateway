# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Shared release for the request-scoped outbound bound by ``dispatch_http_request``.

Every Web HTTP handler binds one outbound per request and must release it in
``finally``. This module stays stdlib-only on purpose: the route modules import
it at top level without adding a cycle, and the route tests that stub the heavy
``web_http_dispatch`` module still exercise the real release logic.
"""

from __future__ import annotations

import logging
from typing import Any

__all__ = ["release_request_outbound"]


async def release_request_outbound(
    channel: Any,
    outbound: Any,
    *,
    caller_logger: logging.Logger,
) -> None:
    """Release ``outbound`` on ``channel`` without masking the handler response.

    A missing outbound is a no-op. A release failure is logged at DEBUG with
    ``exc_info`` on ``caller_logger``, so the record keeps the handler's logger
    name. ``BaseException`` (cancellation) still propagates.
    """
    if outbound is None:
        return
    try:
        await channel.unregister_request_outbound(outbound)
    except Exception:  # noqa: BLE001
        caller_logger.debug("[WebHTTP] unregister_request_outbound failed", exc_info=True)
