"""Tests for shared request method parsing."""

from e2a.message import ReqMethod

from agent_gateway.common.request_method import (
    is_asset_publish_method,
    parse_request_method,
)


def test_parses_known_method():
    assert parse_request_method(ReqMethod.CHAT_SEND.value) == ReqMethod.CHAT_SEND


def test_returns_none_for_unknown_or_empty_method():
    assert parse_request_method("not.a.protocol.method") is None
    assert parse_request_method("") is None


def test_parses_dynamically_registered_method():
    from agent_gateway.common import protocol_compat

    member = protocol_compat.ensure_req_method("sample.constructor.lookup")

    assert member is not None
    assert parse_request_method(member.value) is member


def test_detects_asset_publish_methods():
    from agent_gateway.common import protocol_compat

    publish_enum = protocol_compat.ensure_req_method("assets.publish.commit")

    assert is_asset_publish_method("assets.publish.commit") is True
    assert is_asset_publish_method("assets.publish.prepare") is True
    assert is_asset_publish_method(publish_enum) is True
    assert is_asset_publish_method("assets.export") is False
    assert is_asset_publish_method(ReqMethod.CHAT_SEND) is False
    assert is_asset_publish_method(None) is False
