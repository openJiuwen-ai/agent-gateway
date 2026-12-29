# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Ids of the message being handled, for the correlation column of log lines.

JiuWenSwarm writes the lines of this package into its own log files when both are installed.
Their correlation column names the session and the request of the message being handled.
The ids come from here, so this package does not need to import JiuWenSwarm.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_session_id: ContextVar[str] = ContextVar("gateway_log_session_id", default="")
_request_id: ContextVar[str] = ContextVar("gateway_log_request_id", default="")


@contextmanager
def log_message_scope(session_id: object, request_id: object) -> Iterator[None]:
    """Bind the ids of the message being handled to the log lines written inside the block.

    The ids are unbound when the block ends, also when it ends with an exception.
    """
    session_token = _session_id.set(str(session_id or "").strip())
    request_token = _request_id.set(str(request_id or "").strip())
    try:
        yield
    finally:
        _request_id.reset(request_token)
        _session_id.reset(session_token)


def current_log_ids() -> tuple[str, str]:
    """Return the session id and the request id of the message being handled, empty when there is none."""
    return _session_id.get(), _request_id.get()
