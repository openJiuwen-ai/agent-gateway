# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for shared ``ops.build`` namespace registration helpers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from openjiuwen.core.events import Event, EventHandlerOpsBuilder

from agent_gateway.extensions_v2.handler_ops import (
    make_namespace_ops_build_handler,
    make_ops_build_handler,
)
from agent_gateway.extensions_v2.handler_ops.gateway_ops import (
    build_gateway_ops_build_handler,
)


async def test_make_namespace_ops_build_handler_registers_namespace_and_methods() -> None:
    async def ping(ops_view, value: str) -> str:
        del ops_view
        return f"pong:{value}"

    handler = make_namespace_ops_build_handler("demo_ns", {"ping": ping})
    seed_builder = EventHandlerOpsBuilder()

    async def next_handler(_event: Event) -> EventHandlerOpsBuilder:
        return seed_builder

    returned = await handler(Event("ops.build", None), None, next_handler)

    assert returned is seed_builder
    built_ops = returned.build()
    assert await built_ops.demo_ns.ping("ok") == "pong:ok"


async def test_make_ops_build_handler_rejects_non_builder_chain_output() -> None:
    called = False

    def configure(_builder: EventHandlerOpsBuilder) -> None:
        nonlocal called
        called = True

    handler = make_ops_build_handler(configure)

    async def bad_next(_event: Event) -> object:
        return object()

    with pytest.raises(TypeError, match="EventHandlerOpsBuilder"):
        await handler(Event("ops.build", None), None, bad_next)
    assert called is False


async def test_gateway_ops_share_target_connection_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identities = {
        "ws-self": {
            "connection_id": "ws-self",
            "user_id": "alice",
            "claims": {},
            "found": True,
            "identity_source": "verified",
        },
        "ws-peer": {
            "connection_id": "ws-peer",
            "user_id": "alice",
            "claims": {},
            "found": True,
            "identity_source": "verified",
        },
        "ws-other": {
            "connection_id": "ws-other",
            "user_id": "bob",
            "claims": {},
            "found": True,
            "identity_source": "verified",
        },
    }
    calls: list[tuple[str, str]] = []

    async def send_event(cid: str, event: str, payload=None) -> dict[str, object]:
        _ = payload
        calls.append(("send", f"{cid}:{event}"))
        return {"ok": True, "code": None}

    async def close_conn(cid: str, code: int, reason: str) -> dict[str, object]:
        _ = reason
        calls.append(("close", f"{cid}:{code}"))
        return {"ok": True, "code": None}

    fake_runtime = SimpleNamespace(
        caller_for=lambda _ops: SimpleNamespace(
            current=lambda: True,
            connection_id="ws-self",
        ),
        connection_identity=lambda cid: identities.get(
            cid,
            {
                "connection_id": cid,
                "user_id": None,
                "claims": {},
                "found": False,
                "identity_source": "none",
            },
        ),
        send_connection_event=send_event,
        close_connection=close_conn,
    )
    monkeypatch.setattr(
        "agent_gateway.extensions_v2.handler_ops.gateway_ops._current_runtime",
        lambda: fake_runtime,
    )

    handler = build_gateway_ops_build_handler(bus=SimpleNamespace())  # type: ignore[arg-type]
    seed_builder = EventHandlerOpsBuilder()

    async def next_handler(_event: Event) -> EventHandlerOpsBuilder:
        return seed_builder

    await handler(Event("ops.build", None), None, next_handler)
    ops = seed_builder.build()

    assert await ops.gateway.identity() == identities["ws-self"]
    normalized = await ops.gateway.message_normalize()
    assert getattr(normalized, "code", None) == "FORBIDDEN"
    assert await ops.gateway.identity("ws-peer") == identities["ws-peer"]
    assert await ops.gateway.identity("ws-other") == {
        "connection_id": "ws-other",
        "user_id": None,
        "claims": {},
        "found": False,
        "identity_source": "none",
    }
    assert await ops.gateway.send("ws-peer", "ping") == {"ok": True, "code": None}
    assert await ops.gateway.send("ws-other", "ping") == {
        "ok": False,
        "code": "FORBIDDEN",
    }
    assert await ops.gateway.close("missing") == {
        "ok": False,
        "code": "CONNECTION_NOT_FOUND",
    }
    assert await ops.gateway.close("ws-peer", 1000, "bye") == {
        "ok": True,
        "code": None,
    }
    assert calls == [("send", "ws-peer:ping"), ("close", "ws-peer:1000")]
