# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``gateway.auth.observer``：从磁盘经真实的 manifest / loader 路径加载，核对三件事。

- 它挂在三个入口上并各记一行日志，且日志里没有凭据和身份的值；
- 它不接管：握手、WS 帧、HTTP 分发的结果与不装包时语义相同；
- 处理器抛错、握手链超时、卸载三种情况下，结果仍与不装包时相同。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_gateway.extensions_v2.config import GatewayExtensionConfig
from agent_gateway.extensions_v2.loader import LoadedPackage
from agent_gateway.extensions_v2.models import (
    EVENT_GATEWAY_HANDSHAKE,
    EVENT_GATEWAY_REQUEST,
)
from agent_gateway.extensions_v2.registry import HandlerDeclaration
from agent_gateway.extensions_v2 import runtime as runtime_module
from agent_gateway.extensions_v2.runtime import GatewayRuntime

PACKAGE_ID = "gateway.auth.observer"
EXAMPLES = Path(__file__).resolve().parents[4] / "examples" / "extensions"
OBSERVER_ROOT = EXAMPLES / "gateway-auth-observer"
# loader 把包当作一个生成的顶层包执行，logger 名形如 agent_gateway_ext_<hash>.auth_observer.extension
_OBSERVER_LOGGER_SUFFIX = "auth_observer.extension"


class FakeChannel:
    channel_id = "web"

    def __init__(self) -> None:
        self.responses: list[dict] = []

    async def ensure_ws_id(self, ws) -> str:
        if not getattr(ws, "_jiuwen_ws_id", ""):
            ws._jiuwen_ws_id = "ws-observer"
        return ws._jiuwen_ws_id

    def connection_user_id(self, ws):
        return getattr(ws, "_user", None)

    def routing_identity(self, ws):
        return dict(getattr(ws, "_web_routing", {}) or {})

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append(
            {"id": req_id, "ok": ok, "payload": payload or {}, "error": error, "code": code}
        )


class FakeOutbound:
    def __init__(self) -> None:
        self.frames: list[dict] = []
        self._jiuwen_ws_id = "http-observer"

    def accept_frame(self, frame: dict) -> None:
        self.frames.append(frame)


async def _runtime(tmp_path, *, installed: bool = True) -> tuple[GatewayRuntime, FakeChannel]:
    channel = FakeChannel()
    runtime = GatewayRuntime(
        channel=channel,
        config=GatewayExtensionConfig(
            install_dir=OBSERVER_ROOT if installed else tmp_path / "empty",
            data_dir=tmp_path / "data",
        ),
    )
    await runtime.start()
    return runtime, channel


def _ws(user: str | None = None) -> SimpleNamespace:
    ws = SimpleNamespace(closed=False)
    if user is not None:
        ws._user = user
    ws._web_routing = {"group_id": "g1", "bot_id": "b1"}
    return ws


def _opinion(decision):
    """把握手结论归一成“有没有意见”：None 与 CORE 的无意见等价。"""
    if decision is None or not decision.handled:
        return None
    return (decision.allow, decision.user_id, decision.bind_connection_identity)


async def _three_entries(runtime: GatewayRuntime) -> dict:
    handshake = await runtime.handshake(
        path="/ws?token=secret-token&user_id=alice",
        headers={"authorization": "Bearer secret-bearer"},
        query={"token": "secret-token", "user_id": "alice"},
    )
    frame = await runtime.intercept(_ws(), "r1", "chat.send", {"q": "hi"})
    outbound = FakeOutbound()
    http = await runtime.intercept_http(
        method="chat.send", params={"x": 1}, request_id="h1", outbound=outbound
    )
    return {
        "handshake": _opinion(handshake),
        "frame": frame,
        "http": http,
        "http_frames": outbound.frames,
        "responses": list(runtime.channel.responses),
    }


def _observer_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name.endswith(_OBSERVER_LOGGER_SUFFIX) and "[AuthObserver]" in r.getMessage()
    ]


# ── 加载与挂载 ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_package_loads_from_disk_and_mounts_both_events(tmp_path):
    runtime, _ = await _runtime(tmp_path)
    try:
        assert runtime.active is True
        assert [p.package_id for p in runtime.active_packages()] == [PACKAGE_ID]
        handlers = runtime.published_handlers(PACKAGE_ID)
        assert any("gateway.handshake" in h for h in handlers)
        assert any("gateway.request" in h for h in handlers)
    finally:
        await runtime.shutdown()


# ── 只观察：三个入口各记一行，且不漏值 ───────────────────────────────────────


@pytest.mark.asyncio
async def test_handshake_line_records_presence_only(tmp_path, caplog):
    runtime, _ = await _runtime(tmp_path)
    try:
        with caplog.at_level(logging.INFO):
            await runtime.handshake(
                path="/ws?token=secret-token&user_id=alice",
                headers={"Authorization": "Bearer secret-bearer", "X-Token": "x"},
                query={"token": "secret-token", "user_id": "alice"},
                channel_id="web",
                transport="websocket",
            )
    finally:
        await runtime.shutdown()
    line = next(m for m in _observer_lines(caplog) if "handshake" in m)
    assert line == (
        "[AuthObserver] handshake channel=web transport=websocket path=/ws "
        "present=authorization,x-token,query-user-id"
    )
    for secret in ("secret-token", "secret-bearer", "alice", "?token="):
        assert secret not in "\n".join(_observer_lines(caplog))


@pytest.mark.asyncio
async def test_ws_frame_line_records_presence_only(tmp_path, caplog):
    runtime, _ = await _runtime(tmp_path)
    try:
        with caplog.at_level(logging.INFO):
            await runtime.intercept(_ws(), "r1", "chat.send", {"q": "hi"})
    finally:
        await runtime.shutdown()
    line = next(m for m in _observer_lines(caplog) if "ws_frame" in m)
    assert line == (
        "[AuthObserver] ws_frame channel=web method=chat.send connection_identity=no "
        "present=- routing_keys=bot_id,group_id"
    )


@pytest.mark.asyncio
async def test_http_dispatch_line_records_presence_only(tmp_path, caplog):
    runtime, _ = await _runtime(tmp_path)
    try:
        with caplog.at_level(logging.INFO):
            await runtime.intercept_http(
                method="session.create", params={}, user_id="alice", request_id="h1",
                routing={"group_id": "g1", "bot_id": "b1"}, outbound=FakeOutbound(),
            )
    finally:
        await runtime.shutdown()
    line = next(m for m in _observer_lines(caplog) if "http_dispatch" in m)
    assert line == (
        "[AuthObserver] http_dispatch channel=web method=session.create "
        "connection_identity=yes routing_keys=bot_id,group_id"
    )
    assert "alice" not in line


@pytest.mark.asyncio
async def test_log_lines_stay_readable_under_log_masking(tmp_path, caplog):
    """Gateway 的日志脱敏按键名打码；观察行记的是“有没有”，不能被它打成掩码。"""
    runtime, _ = await _runtime(tmp_path)
    try:
        with caplog.at_level(logging.INFO):
            await runtime.handshake(
                path="/ws", query={"user_id": "a"},
                headers={"Authorization": "Bearer secret-bearer"},
            )
            await runtime.intercept(
                _ws("alice"), "r1", "chat.send", {"q": "hi"},
                request_context={"headers": {"authorization": "Bearer secret-bearer"}},
            )
            await runtime.intercept_http(
                method="session.create", params={}, user_id="alice", request_id="h1",
                routing={"group_id": "g1"}, outbound=FakeOutbound(),
            )
    finally:
        await runtime.shutdown()
    lines = [m for m in _observer_lines(caplog) if m.startswith("[AuthObserver]")]
    assert [line.split()[1] for line in lines] == ["handshake", "ws_frame", "http_dispatch"]
    assert "present=authorization" in lines[0] and "query-user-id" in lines[0]
    assert "connection_identity=yes" in lines[1] and "present=authorization" in lines[1]
    assert "connection_identity=yes" in lines[2]
    # 同一行交给两层脱敏（源头脱敏、企业版引擎），都必须原样保留。
    from agent_gateway.common.log_masking.engine import LogMaskingEngine
    from agent_gateway.common.log_sanitize import mask_sensitive

    engine = LogMaskingEngine.get_instance()
    for line in lines:
        assert "******" not in line
        assert mask_sensitive(line) == line
        assert engine.sanitize(line) == line


@pytest.mark.asyncio
async def test_http_pre_route_is_passed_through_without_a_line(tmp_path, caplog):
    runtime, _ = await _runtime(tmp_path)
    try:
        from openjiuwen.core.events import Event, SessionContext
        from agent_gateway.extensions_v2.models import GatewayRequestInput

        with caplog.at_level(logging.INFO):
            result = await runtime.bus.trigger(
                Event(
                    EVENT_GATEWAY_REQUEST,
                    GatewayRequestInput(
                        method="GET", transport="http", path="/x", entry="http_pre_route"
                    ),
                ),
                SessionContext("gateway:pre-route"),
            )
    finally:
        await runtime.shutdown()
    assert result.handled is False and result.route == "forward"
    assert _observer_lines(caplog) == []


# ── 不接管：结果与不装包时相同 ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_results_match_a_runtime_without_the_package(tmp_path):
    with_package, _ = await _runtime(tmp_path / "with")
    without, _ = await _runtime(tmp_path / "without", installed=False)
    try:
        assert without.active is False
        assert await _three_entries(with_package) == await _three_entries(without)
    finally:
        await with_package.shutdown()
        await without.shutdown()


@pytest.mark.asyncio
async def test_handshake_never_takes_over(tmp_path):
    runtime, _ = await _runtime(tmp_path)
    try:
        decision = await runtime.handshake(path="/ws", headers={}, query={})
        assert decision is not None
        assert decision.handled is False
        assert decision.allow is True
        assert decision.user_id is None
        assert decision.bind_connection_identity is False
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_http_dispatch_never_claims_a_verified_identity(tmp_path):
    runtime, _ = await _runtime(tmp_path)
    outbound = FakeOutbound()
    try:
        handled, params, verified = await runtime.intercept_http(
            method="chat.send", params={"x": 1}, user_id="spoofed", outbound=outbound
        )
        assert (handled, params, verified) == (False, {"x": 1}, None)
        assert outbound.frames == []
    finally:
        await runtime.shutdown()


# ── 故障：抛错、超时、卸载 ─────────────────────────────────────────────────


def _package(handler, event_type: str) -> LoadedPackage:
    return LoadedPackage(
        package_id="fault",
        version="0.0.0",
        root=Path("/tmp/fault"),
        handlers=(HandlerDeclaration(event_type, handler, {}, "local-fault"),),
    )


@pytest.mark.asyncio
async def test_a_crashing_handler_keeps_the_no_opinion_result(tmp_path):
    runtime, _ = await _runtime(tmp_path)
    try:
        async def broken(event, ops, next_handler):
            raise RuntimeError("boom")

        runtime.publish(_package(broken, EVENT_GATEWAY_HANDSHAKE))
        runtime.publish(_package(broken, EVENT_GATEWAY_REQUEST))
        decision = await runtime.handshake(path="/ws", headers={}, query={})
        assert _opinion(decision) is None
        assert await runtime.intercept(_ws(), "r1", "chat.send", {"q": "hi"}) == (
            False, {"q": "hi"}
        )
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_a_slow_handler_keeps_the_v1_only_result(tmp_path, monkeypatch):
    runtime, _ = await _runtime(tmp_path)
    try:
        async def slow(event, ops, next_handler):
            await asyncio.sleep(0.05)
            return await next_handler(event)

        runtime.publish(_package(slow, EVENT_GATEWAY_HANDSHAKE))
        monkeypatch.setattr(runtime_module, "REQUEST_TIMEOUT_S", 0.01)
        # 握手链超时：入口返回 None，调用方按纯 V1 处理。
        assert await runtime.handshake(path="/ws", headers={}, query={}) is None
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_uninstalling_the_package_restores_the_uninstalled_behaviour(tmp_path):
    runtime, _ = await _runtime(tmp_path)
    without, _ = await _runtime(tmp_path / "without", installed=False)
    try:
        assert runtime.unpublish(PACKAGE_ID) is True
        assert runtime.active is False
        assert await _three_entries(runtime) == await _three_entries(without)
    finally:
        await runtime.shutdown()
        await without.shutdown()
