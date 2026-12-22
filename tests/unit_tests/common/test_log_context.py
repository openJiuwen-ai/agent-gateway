# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Log lines written while a message is handled name the session and the request of that message."""

import types

import pytest

from agent_gateway.common.log_context import current_log_ids, log_message_scope
from agent_gateway.telemetry import bind_message_trace


def test_scope_binds_the_ids_of_the_message_and_unbinds_them_afterwards():
    assert current_log_ids() == ("", "")
    with log_message_scope("session-1", "request-1"):
        assert current_log_ids() == ("session-1", "request-1")
    assert current_log_ids() == ("", "")


def test_scope_unbinds_the_ids_also_when_the_block_raises():
    with pytest.raises(RuntimeError):
        with log_message_scope("session-2", "request-2"):
            raise RuntimeError("the message could not be delivered")

    assert current_log_ids() == ("", "")


def test_inner_scope_restores_the_ids_of_the_outer_one():
    with log_message_scope("session-3", "request-3"):
        with log_message_scope("session-4", "request-4"):
            assert current_log_ids() == ("session-4", "request-4")
        assert current_log_ids() == ("session-3", "request-3")
    assert current_log_ids() == ("", "")


def test_missing_ids_are_bound_as_empty():
    with log_message_scope(None, "  "):
        assert current_log_ids() == ("", "")


def test_handling_a_message_labels_its_log_lines_with_its_ids():
    message = types.SimpleNamespace(session_id="session-5", id="request-5", type="msg")

    with bind_message_trace(message):
        assert current_log_ids() == ("session-5", "request-5")

    assert current_log_ids() == ("", "")
