# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户面的 WS 入口：握手在被接受之前判定，连接使用门禁给出的身份，上行消息逐条复核。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.datastructures import Headers, QueryParams

from agent_gateway.channel_manager.web import web_channel_app
from agent_gateway.channel_manager.web import web_connect as connect_mod
from agent_gateway.channel_manager.web.web_channel_app import _serve_channel_websocket
from agent_gateway.channel_manager.web.web_connect import WebChannel
from agent_gateway.enterprise.user_plane_auth import user_plane_gate as gate_mod
from agent_gateway.enterprise.user_plane_auth.user_plane_gate import (
    RecheckVerdict,
    RequestFacts,
    UserPlaneUnavailable,
    UserPlaneVerdict,
)
from agent_gateway.extensions.auth.identity import AuthMethod, IdentityContract, IdentitySource
from tests.unit_tests.channel._web_channel_factory import make_web_channel
from tests.unit_tests.channel.test_web_a4p_identity import Socket
from tests.unit_tests.gateway.test_web_http_user_plane import _FakeGate, _identity


def _websocket(headers: dict | None = None, query: str = "bot_id=bot-1", path: str = "/ws") -> MagicMock:
    websocket = MagicMock()
    websocket.headers = Headers(headers if headers is not None else {"Authorization": "Bearer t"})
    websocket.url.path = path
    websocket.url.query = query
    websocket.query_params = QueryParams(query)
    websocket.client = MagicMock(host="127.0.0.1", port=9)
    websocket.scope = {}
    websocket.send_denial_response = AsyncMock()
    websocket.accept = AsyncMock()
    return websocket


def _channel() -> WebChannel:
    channel = make_web_channel()
    channel.handle_connection = AsyncMock()
    return channel


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> _FakeGate:
    fake = _FakeGate()
    monkeypatch.setattr(web_channel_app, "user_plane_enabled", lambda: True)
    monkeypatch.setattr(gate_mod, "get_user_plane_gate", lambda: fake)
    return fake


def _denial(websocket: MagicMock) -> tuple[int, str]:
    response = websocket.send_denial_response.await_args.args[0]
    return response.status_code, response.body.decode()


@pytest.mark.usefixtures("native_web_transport")
class TestHandshake:
    @pytest.mark.asyncio
    async def test_an_allowed_handshake_is_accepted_with_the_bound_identity(self, gate: _FakeGate) -> None:
        channel = _channel()
        websocket = _websocket(headers={"Cookie": "openjiuwen_user_access_token=t"})

        await _serve_channel_websocket(channel, websocket)

        websocket.send_denial_response.assert_not_awaited()
        websocket.accept.assert_awaited_once()
        adapter = channel.handle_connection.await_args.args[0]
        assert adapter.user_plane_identity is gate.verdict.identity
        facts = gate.facts[0]
        assert facts.path == "/ws"
        assert facts.headers["Cookie"] == "openjiuwen_user_access_token=t"
        assert gate_mod.multi_values(facts.query, "bot_id") == ["bot-1"]

    @pytest.mark.asyncio
    async def test_the_handshake_is_judged_as_a_websocket_entry(self, gate: _FakeGate) -> None:
        channel = _channel()

        await _serve_channel_websocket(channel, _websocket(query=""))

        # 握手按 WS 入口的规则判定，不按 HTTP 路径的规则。
        assert gate.entries == [True]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "verdict, status, code",
        [
            (UserPlaneVerdict(allowed=False, status=401, code="UNAUTHORIZED", message="not authenticated"), 401, "UNAUTHORIZED"),
            (
                UserPlaneVerdict(allowed=False, status=403, code="INSTANCE_NOT_ADMITTED", message="Agent or instance not admitted"),
                403,
                "INSTANCE_NOT_ADMITTED",
            ),
        ],
    )
    async def test_a_rejected_handshake_is_refused_before_accept(
        self, gate: _FakeGate, verdict: UserPlaneVerdict, status: int, code: str
    ) -> None:
        gate.verdict = verdict
        channel = _channel()
        websocket = _websocket()

        await _serve_channel_websocket(channel, websocket)

        denied_status, _body = _denial(websocket)
        assert denied_status == status
        websocket.accept.assert_not_called()
        channel.handle_connection.assert_not_awaited()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_unavailable_dependencies_refuse_the_handshake_with_503(self, gate: _FakeGate) -> None:
        gate.error = UserPlaneUnavailable("ConnectTimeout")
        channel = _channel()
        websocket = _websocket()

        await _serve_channel_websocket(channel, websocket)

        assert _denial(websocket)[0] == 503
        websocket.accept.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_git_path_is_judged_without_requiring_a_bot_id(self, gate: _FakeGate) -> None:
        channel = _channel()
        websocket = _websocket(query="", path="/ws/git")

        await _serve_channel_websocket(channel, websocket)

        websocket.send_denial_response.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_handshake_already_bound_by_a_hook_keeps_the_existing_path(self, gate: _FakeGate) -> None:
        channel = _channel()
        bound = AsyncMock(return_value=_hook_result("alice"))
        channel.set_handshake_auth(bound)
        websocket = _websocket()

        await _serve_channel_websocket(channel, websocket)

        websocket.accept.assert_awaited_once()
        assert gate.facts == []
        adapter = channel.handle_connection.await_args.args[0]
        assert adapter.user_plane_identity is None
        assert adapter.verified_user_id == "alice"

    @pytest.mark.asyncio
    async def test_nothing_changes_when_the_user_plane_is_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(web_channel_app, "user_plane_enabled", lambda: False)
        consult = AsyncMock()
        monkeypatch.setattr(gate_mod, "get_user_plane_gate", consult)
        channel = _channel()
        websocket = _websocket(headers={})

        await _serve_channel_websocket(channel, websocket)

        consult.assert_not_called()
        websocket.accept.assert_awaited_once()
        assert channel.handle_connection.await_args.args[0].user_plane_identity is None


@pytest.mark.usefixtures("native_web_transport")
class TestMessageMetadata:
    """认证得出的组织列表随每条消息带给 Agent 准入，客户端给出的同名键不生效。"""

    @pytest.mark.asyncio
    async def test_the_organization_list_travels_with_the_message(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import json
        from e2a.gateway_normalize import message_to_e2a

        TestUplinkRecheck._install(monkeypatch, RecheckVerdict())
        channel = _channel()
        channel.routing_keys_for_ws = AsyncMock()
        routed = AsyncMock()
        channel.on_message(routed)
        identity = _identity()
        ws = Socket()
        ws.user_plane_identity = identity
        ws._web_routing = dict(identity.scope)
        ws._web_connection_user_id = identity.user_id
        ws._jiuwen_app_id = "default"

        await channel._handle_raw_message(
            ws,
            json.dumps({
                "type": "req", "id": "rpc", "method": "config.get", "params": {},
                # 客户端在消息里给出的同名键不能代替认证结果。
                "metadata": {"user_groups": {"forged": "Forged"}},
            }),
            {},
        )

        message = routed.await_args.args[0]
        context = message_to_e2a(message).channel_context
        assert context["user_id"] == "u-alice"
        assert context["user_groups"] == {"org-a": "Organization A"}

    @pytest.mark.asyncio
    async def test_connections_without_a_bound_identity_carry_no_list(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import json

        channel = _channel()
        channel.routing_keys_for_ws = AsyncMock()
        routed = AsyncMock()
        channel.on_message(routed)
        ws = Socket()
        ws._jiuwen_app_id = "default"

        await channel._handle_raw_message(ws, json.dumps({"type": "req", "id": "rpc", "method": "config.get", "params": {}}), {})

        assert "user_groups" not in routed.await_args.args[0].metadata


def _hook_result(user: str) -> Any:
    from agent_gateway.extensions.auth.credential_authenticator import AuthResult

    return AuthResult(success=True, user_id=user, extensions={"connection_user_id": user})


class TestConnection:
    """连接处理：握手的身份直接作为连接身份，不再按声明值解析。"""

    def _stopped_channel(self, monkeypatch: pytest.MonkeyPatch) -> tuple[WebChannel, dict[str, Any]]:
        channel = _channel()
        captured: dict[str, Any] = {}

        class _Stop(Exception):
            pass

        async def _register(ws: Any, key: Any) -> None:
            captured["key"] = key
            raise _Stop()

        monkeypatch.setattr(channel, "register_ws", _register)
        return channel, captured

    @pytest.mark.asyncio
    async def test_the_connection_uses_the_authenticated_user(self, monkeypatch: pytest.MonkeyPatch) -> None:
        channel, captured = self._stopped_channel(monkeypatch)
        decide = AsyncMock()
        monkeypatch.setattr(connect_mod, "UnifiedGate", lambda *_a, **_k: MagicMock(decide=decide))
        ws = MagicMock()
        ws.user_plane_identity = _identity("u-alice", bot="bot-1")
        ws.path = "/ws?user_id=u-bob&bot_id=bot-9"

        with pytest.raises(Exception):
            await channel._connection_handler(ws, ws.path)

        assert captured["key"].user_id == "u-alice"
        assert ws._web_connection_user_id == "u-alice"
        # query 里声明的是 bot-9；连接的路由身份取认证出的值，不含未核对的 gateway_id。
        assert ws._web_routing == {"user_id": "u-alice", "group_id": "org-a", "bot_id": "bot-1"}
        decide.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_git_connection_uses_the_authenticated_user(self, monkeypatch: pytest.MonkeyPatch) -> None:
        channel, captured = self._stopped_channel(monkeypatch)
        from agent_gateway.channel_manager.web.git_ws_handler import GitDiffWebSocketHandler

        monkeypatch.setattr(GitDiffWebSocketHandler, "handle_connection", AsyncMock())
        channel.git_watcher_registry = MagicMock()
        ws = MagicMock()
        ws.user_plane_identity = _identity("u-alice", bot="bot-1")

        with pytest.raises(Exception):
            await channel._connection_handler(ws, "/ws/git?user_id=u-bob")

        assert captured["key"].user_id == "u-alice"
        assert ws._web_connection_user_id == "u-alice"

    @pytest.mark.asyncio
    async def test_other_connections_keep_resolving_the_declared_user(self, monkeypatch: pytest.MonkeyPatch) -> None:
        channel, captured = self._stopped_channel(monkeypatch)
        decide = AsyncMock()
        decide.return_value = MagicMock(
            identity=IdentityContract(
                user_id="u-bob",
                scope={"user_id": "u-bob", "bot_id": "bot-9"},
                auth_method=AuthMethod.TRUSTED_HEADER,
                identity_source=IdentitySource.UPSTREAM_DECLARED,
                extensions={"trusted": True, "display_trusted": False, "agent_identity": {}},
            )
        )
        monkeypatch.setattr(connect_mod, "UnifiedGate", lambda *_a, **_k: MagicMock(decide=decide))
        ws = MagicMock(spec=[])
        ws.path = "/ws?user_id=u-bob&bot_id=bot-9"

        with pytest.raises(Exception):
            await channel._connection_handler(ws, ws.path)

        decide.assert_awaited_once()
        assert captured["key"].user_id == "u-bob"


class TestUplinkRecheck:
    """每条上行消息转发之前复核；不通过时这条消息不转发，连接关闭。"""

    @staticmethod
    def _install(monkeypatch: pytest.MonkeyPatch, verdict: RecheckVerdict) -> AsyncMock:
        recheck = AsyncMock(return_value=verdict)
        monkeypatch.setattr(gate_mod, "get_user_plane_gate", lambda: SimpleNamespace(recheck=recheck))
        return recheck

    @staticmethod
    def _ws(identity: Any) -> SimpleNamespace:
        return SimpleNamespace(user_plane_identity=identity, close=AsyncMock())

    def _channel(self) -> WebChannel:
        channel = _channel()
        channel.send_response = AsyncMock()
        return channel

    @pytest.mark.asyncio
    async def test_a_message_on_a_valid_connection_is_processed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._install(monkeypatch, RecheckVerdict())
        channel = self._channel()
        ws = self._ws(_identity())

        # 一帧非法 JSON：复核通过后消息继续往下处理，按原有逻辑回错误响应。
        await channel._handle_raw_message(ws, "not json", {})

        channel.send_response.assert_awaited_once()
        ws.close.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_message_after_revocation_is_not_forwarded_and_the_connection_closes_with_1008(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._install(monkeypatch, RecheckVerdict(401, "UNAUTHORIZED", "user session denied"))
        channel = self._channel()
        ws = self._ws(_identity())

        await channel._handle_raw_message(ws, "not json", {})

        channel.send_response.assert_not_awaited()
        ws.close.assert_awaited_once_with(code=1008, reason="UNAUTHORIZED")

    @pytest.mark.asyncio
    async def test_unavailable_dependencies_close_the_connection_with_1011(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._install(monkeypatch, RecheckVerdict.unavailable())
        channel = self._channel()
        ws = self._ws(_identity())

        await channel._handle_raw_message(ws, "not json", {})

        channel.send_response.assert_not_awaited()
        ws.close.assert_awaited_once_with(code=1011, reason="SERVICE_UNAVAILABLE")

    @pytest.mark.asyncio
    async def test_connections_without_a_bound_identity_are_not_rechecked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        recheck = self._install(monkeypatch, RecheckVerdict())
        channel = self._channel()
        ws = self._ws(None)

        await channel._handle_raw_message(ws, "not json", {})

        recheck.assert_not_awaited()
        channel.send_response.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cancel_first", [False, True])
    async def test_messages_arriving_together_share_one_recheck(
        self, monkeypatch: pytest.MonkeyPatch, cancel_first: bool
    ) -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        calls: list[Any] = []

        class _Slow:
            async def recheck(self, bound: Any) -> RecheckVerdict:
                calls.append(bound)
                started.set()
                await release.wait()
                return RecheckVerdict()

        monkeypatch.setattr(gate_mod, "get_user_plane_gate", lambda: _Slow())
        channel = self._channel()
        ws = self._ws(_identity())

        first = asyncio.create_task(channel._handle_raw_message(ws, "not json", {}))
        await started.wait()
        second = asyncio.create_task(channel._handle_raw_message(ws, "not json", {}))
        await asyncio.sleep(0)
        if cancel_first:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        release.set()
        await second
        if not cancel_first:
            await first
        assert len(calls) == 1
        assert channel.send_response.await_count == (1 if cancel_first else 2)

        # 复核结果不缓存：之后到达的消息重新复核。
        await channel._handle_raw_message(ws, "not json", {})
        assert len(calls) == 2

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("native_web_transport")
    @pytest.mark.parametrize("slow_cancel", [False, True])
    async def test_disconnect_only_retires_its_own_recheck(self, monkeypatch, gate, slow_cancel):
        channel = make_web_channel()
        channel.send_response = AsyncMock()
        started = asyncio.Queue()
        release, cancelled = asyncio.Event(), asyncio.Event()
        frames = AsyncMock(return_value=None)
        monkeypatch.setattr("agent_gateway.extensions_v2.apply_gateway_connect", AsyncMock(return_value=None))
        monkeypatch.setattr("agent_gateway.extensions_v2.filter_gateway_raw_frame", frames)
        if slow_cancel:
            monkeypatch.setattr(connect_mod, "_MESSAGE_HANDLER_GRACE_SECONDS", 0)

        async def recheck(bound):
            started.put_nowait(asyncio.current_task())
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                if slow_cancel:
                    await release.wait()
            return RecheckVerdict()

        def open_connection():
            ws = _websocket()

            async def receive():
                if ws.receive.await_count == 1:
                    return {"type": "websocket.receive", "text": "not json"}
                await asyncio.Future()

            ws.receive = AsyncMock(side_effect=receive)
            return asyncio.create_task(_serve_channel_websocket(channel, ws))

        gate.recheck = AsyncMock(side_effect=recheck)
        tasks = []
        try:
            async with asyncio.timeout(5):
                tasks.append(open_connection())
                first = await started.get()
                tasks.append(open_connection())
                second = await started.get()
                tasks[0].cancel()
                with pytest.raises(asyncio.CancelledError):
                    await tasks[0]
                assert cancelled.is_set() and not second.done()
                assert first.done() is not slow_cancel
                if slow_cancel:
                    assert channel._retiring_rechecks == {first}
                release.set()
                await asyncio.gather(first, second)
                while not channel.send_response.await_count:
                    await asyncio.sleep(0)
                assert frames.await_count == channel.send_response.await_count == 1
                assert not channel._retiring_rechecks
        finally:
            release.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @pytest.mark.usefixtures("native_web_transport")
    @pytest.mark.parametrize("exit_path", ["error", "cancel", "timeout", "normal", "queued"])
    async def test_connection_owns_the_last_recheck(
        self, monkeypatch: pytest.MonkeyPatch, gate: _FakeGate, exit_path: str
    ) -> None:
        channel = make_web_channel()
        channel.send_response = AsyncMock()
        websocket = _websocket()
        started = asyncio.Event()
        release = asyncio.Event()
        cancelled = asyncio.Event()
        handled = asyncio.Event()
        process = channel._handle_raw_message

        async def handle(*args):
            try:
                await process(*args)
            finally:
                handled.set()

        async def recheck(bound):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                # A dependency may finish successfully as cancellation arrives.
                cancelled.set()
            return RecheckVerdict()

        async def receive():
            if websocket.receive.await_count == 1:
                return {"type": "websocket.receive", "text": "not json"}
            if exit_path == "queued":
                raise OSError("read failed before the message ran")
            await started.wait()
            if exit_path == "error":
                raise OSError("read failed during recheck")
            if exit_path == "cancel":
                raise asyncio.CancelledError
            if exit_path == "normal":
                release.set()
            return {"type": "websocket.disconnect", "code": 1000}

        if exit_path == "timeout":
            assert connect_mod._MESSAGE_HANDLER_GRACE_SECONDS == 5.0
            monkeypatch.setattr(connect_mod, "_MESSAGE_HANDLER_GRACE_SECONDS", 0)

        monkeypatch.setattr("agent_gateway.extensions_v2.apply_gateway_connect", AsyncMock(return_value=None))
        frames = AsyncMock(return_value=None)
        monkeypatch.setattr("agent_gateway.extensions_v2.filter_gateway_raw_frame", frames)
        channel._handle_raw_message = handle
        gate.recheck = AsyncMock(side_effect=recheck)
        websocket.receive = AsyncMock(side_effect=receive)
        try:
            async with asyncio.timeout(5):
                if exit_path == "cancel":
                    with pytest.raises(asyncio.CancelledError):
                        await _serve_channel_websocket(channel, websocket)
                else:
                    await _serve_channel_websocket(channel, websocket)
            websocket.accept.assert_awaited_once()
            assert cancelled.is_set() == (exit_path in {"error", "cancel", "timeout"})
        finally:
            release.set()
            await asyncio.wait_for(handled.wait(), 2)

        assert gate.recheck.await_count == (0 if exit_path == "queued" else 1)
        assert frames.await_count == channel.send_response.await_count == (1 if exit_path == "normal" else 0)
