# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest

from agent_gateway.common.webui_resources import (
    decode_resource_route,
    encode_resource_route,
    resource_path,
)


@pytest.mark.parametrize(
    "value",
    (
        "index.html",
        "assets/app.js",
        "icons/icon.woff2",
        "nested/data.JSON",
    ),
)
def test_resource_path_accepts_canonical_relative_paths(value: str) -> None:
    assert resource_path(value) == value


@pytest.mark.parametrize(
    "value",
    (
        "",
        "assets//app.js",
        "../app.js",
        "assets/../app.js",
        "assets/",
        "assets/file./app.js",
        "assets/CON.html",
        "assets/LPT1.css",
        "assets/app.txt",
    ),
)
def test_resource_path_rejects_unsafe_or_unsupported_paths(value: str) -> None:
    with pytest.raises(ValueError, match="Invalid WebUI resource path"):
        resource_path(value)


@pytest.mark.parametrize(
    ("user_id", "session_id", "connection_id"),
    (
        ("alice", "session-1", ""),
        ("bob", "", "connection-1"),
        ("", "session-2", ""),
    ),
)
def test_resource_route_round_trip(
    user_id: str, session_id: str, connection_id: str
) -> None:
    encoded = encode_resource_route(user_id, session_id, connection_id)

    assert decode_resource_route(encoded) == (user_id, session_id, connection_id)


@pytest.mark.parametrize("value", ("", "not valid", "abc=", "_" * 4097))
def test_decode_resource_route_rejects_malformed_values(value: str) -> None:
    with pytest.raises(ValueError, match="Invalid WebUI resource route"):
        decode_resource_route(value)
