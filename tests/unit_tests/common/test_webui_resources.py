# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest

from agent_gateway.common.webui_resources import (
    MAX_RESOURCE_BYTES,
    MAX_STATIC_RESOURCE_BYTES,
    MAX_STATIC_RESOURCE_BYTES_ENV,
    decode_resource_route,
    encode_resource_route,
    max_resource_bytes_for_path,
    resource_path,
    static_resource_limit_bytes,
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


@pytest.mark.parametrize(
    ("path", "static_asset", "expected"),
    (
        ("molstar.js", True, MAX_STATIC_RESOURCE_BYTES),
        ("vendor/theme.CSS", True, MAX_STATIC_RESOURCE_BYTES),
        ("molstar.js", False, MAX_RESOURCE_BYTES),
        ("theme.css", False, MAX_RESOURCE_BYTES),
        ("page.html", True, MAX_RESOURCE_BYTES),
        ("icon.png", True, MAX_RESOURCE_BYTES),
    ),
)
def test_max_resource_bytes_for_path(path: str, static_asset: bool, expected: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(MAX_STATIC_RESOURCE_BYTES_ENV, raising=False)
    assert max_resource_bytes_for_path(path, static_asset=static_asset) == expected


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    (
        ("", MAX_STATIC_RESOURCE_BYTES),
        ("not-a-number", MAX_STATIC_RESOURCE_BYTES),
        ("1", MAX_RESOURCE_BYTES),
        (str(2 * 1024 * 1024), 2 * 1024 * 1024),
        (str(MAX_STATIC_RESOURCE_BYTES), MAX_STATIC_RESOURCE_BYTES),
        (str(MAX_STATIC_RESOURCE_BYTES * 4), MAX_STATIC_RESOURCE_BYTES),
    ),
)
def test_static_resource_limit_bytes_env_clamping(
    raw_value: str, expected: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(MAX_STATIC_RESOURCE_BYTES_ENV, raw_value)
    assert static_resource_limit_bytes() == expected
