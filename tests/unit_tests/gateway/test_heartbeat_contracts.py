# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway consumer contracts for cross-process Heartbeat requests."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest
from e2a.message import EventType, ReqMethod

from agent_gateway.health_check import (
    GatewayHealthCheckService,
    HealthCheckConfig,
)
from agent_gateway.heartbeat import (
    HeartbeatControllerProxy,
    HeartbeatServiceUnavailableError,
)
from agent_gateway.heartbeat.job_rpc import make_heartbeat_job_handlers
from agent_gateway.message_handler import MessageHandler


def test_health_check_accepts_legacy_probe_wire_names() -> None:
    assert ReqMethod.HEARTBEAT_GET_CONF.value == "heartbeat.get_conf"
    assert ReqMethod.HEARTBEAT_SET_CONF.value == "heartbeat.set_conf"
    assert EventType.HEARTBEAT_RELAY is EventType.HEALTH_CHECK_RELAY
    assert EventType("heartbeat.relay") is EventType.HEALTH_CHECK_RELAY
    assert EventType("health_check.relay") is EventType.HEALTH_CHECK_RELAY


def test_legacy_health_check_relay_normalizes_at_gateway_ingress() -> None:
    message = MessageHandler._response_to_message(
        SimpleNamespace(
            request_id="legacy-probe",
            channel_id="web",
            payload={"event_type": "heartbeat.relay", "heartbeat": "HEALTH_CHECK_OK"},
            metadata={},
            agent_ref=None,
            ok=True,
        ),
        "health-check-session",
    )

    assert message.type == "event"
    assert message.event_type is EventType.HEALTH_CHECK_RELAY
    assert message.payload == {
        "event_type": "health_check.relay",
        "heartbeat": "HEALTH_CHECK_OK",
        "health_check": "HEALTH_CHECK_OK",
    }


async def test_health_check_relay_keeps_legacy_payload_alias() -> None:
    published = []

    class Client:
        async def send_request(self, envelope):  # noqa: ANN001
            return SimpleNamespace(payload={"health_check": "HEALTH_CHECK_OK"})

    class Handler:
        async def publish_robot_messages(self, message):  # noqa: ANN001
            published.append(message)

    service = GatewayHealthCheckService(
        Client(),
        HealthCheckConfig(interval_seconds=30, relay_channel_id="web"),
        message_handler=Handler(),
    )
    await service._tick()

    assert len(published) == 1
    assert published[0].event_type is EventType.HEALTH_CHECK_RELAY
    assert published[0].payload == {
        "health_check": "HEALTH_CHECK_OK",
        "heartbeat": "HEALTH_CHECK_OK",
    }


async def test_gateway_proxy_uses_one_unary_heartbeat_rpc() -> None:
    captured = []

    class Client:
        async def send_request(self, envelope):  # noqa: ANN001
            captured.append(envelope)
            return SimpleNamespace(
                ok=True,
                payload={"result": {"jobs": [{"id": "job-1"}]}},
            )

    proxy = HeartbeatControllerProxy(Client())
    result = await proxy.list_jobs(
        {}, access_session_id="session-1", user_id="user-1"
    )
    assert result == {"jobs": [{"id": "job-1"}]}
    envelope = captured[0]
    assert envelope.method == ReqMethod.HEARTBEAT_JOB.value
    assert envelope.session_id == "session-1"
    assert envelope.user_id == "user-1"
    assert envelope.params == {"action": "list", "data": {}}


@pytest.mark.parametrize(
    ("method", "action", "kwargs", "fields"),
    [
        ("get_job", "get", {}, {}),
        ("update_job", "update", {"patch": {"name": "new"}}, {"patch": {"name": "new"}}),
        ("delete_job", "delete", {}, {}),
        ("toggle_job", "toggle", {"enabled": False}, {"enabled": False}),
        ("preview_job", "preview", {}, {"count": 5}),
        ("run_now", "run_now", {"reschedule": True}, {"reschedule": True}),
        ("cancel_run", "cancel", {}, {"pause_schedule": False}),
    ],
)
async def test_gateway_proxy_scopes_job_requests(method, action, kwargs, fields) -> None:
    captured = []
    result = {"job": {"id": "hb_1"}, "other": "preserved"}

    class Client:
        async def send_request(self, envelope):  # noqa: ANN001
            captured.append(envelope)
            return SimpleNamespace(ok=True, payload={"result": result})

    proxy = HeartbeatControllerProxy(Client())
    response = await getattr(proxy, method)(
        "hb_1", access_session_id="session-1", user_id="user-1", **kwargs
    )

    envelope, = captured
    assert envelope.method == ReqMethod.HEARTBEAT_JOB.value
    assert envelope.channel == "web"
    assert envelope.session_id == "session-1"
    assert envelope.user_id == "user-1"
    assert envelope.params == {"action": action, "data": {"job_id": "hb_1", **fields}}
    assert response == (result["job"] if action in {"get", "update", "toggle"} else result)


@pytest.mark.parametrize(
    ("code", "error_type"),
    [
        ("BAD_REQUEST", ValueError),
        ("FORBIDDEN", PermissionError),
        ("NOT_FOUND", KeyError),
        ("CONFLICT", RuntimeError),
        ("SERVICE_UNAVAILABLE", HeartbeatServiceUnavailableError),
    ],
)
async def test_gateway_proxy_preserves_error_classes(code, error_type) -> None:
    class Client:
        async def send_request(self, envelope):  # noqa: ANN001
            return SimpleNamespace(
                ok=False,
                payload={"code": code, "error": "failed"},
            )

    with pytest.raises(error_type):
        await HeartbeatControllerProxy(Client()).get_job(
            "job-1",
            access_session_id="session-1",
        )


HEARTBEAT_JOB_ACTIONS = (
    "list",
    "meta",
    "get",
    "create",
    "update",
    "delete",
    "toggle",
    "preview",
    "run_now",
    "cancel",
)

_UNSET = object()


class _RecordingChannel:
    """记录 ``send_response`` 的最小渠道替身。"""

    def __init__(self) -> None:
        self.responses: list[dict] = []

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append(
            {"id": req_id, "ok": ok, "payload": payload, "error": error, "code": code}
        )


class _StubHeartbeatController:
    """记录每次调用，并按 ``result`` / ``error`` 返回或抛出。"""

    def __init__(self, *, result=_UNSET, error: BaseException | None = None) -> None:
        self.calls: list[tuple] = []
        self.result = {} if result is _UNSET else result
        self.error = error

    async def _call(self, name, *args, **kwargs):
        self.calls.append((name, *args, kwargs))
        if self.error is not None:
            raise self.error
        return self.result

    async def list_jobs(self, params, **kwargs):
        return await self._call("list_jobs", params, **kwargs)

    async def get_meta(self, **kwargs):
        return await self._call("get_meta", **kwargs)

    async def get_job(self, job_id, **kwargs):
        return await self._call("get_job", job_id, **kwargs)

    async def create_job(self, params, **kwargs):
        return await self._call("create_job", params, **kwargs)

    async def update_job(self, job_id, patch, **kwargs):
        return await self._call("update_job", job_id, patch, **kwargs)

    async def delete_job(self, job_id, **kwargs):
        return await self._call("delete_job", job_id, **kwargs)

    async def toggle_job(self, job_id, enabled, **kwargs):
        return await self._call("toggle_job", job_id, enabled, **kwargs)

    async def preview_job(self, job_id, **kwargs):
        return await self._call("preview_job", job_id, **kwargs)

    async def run_now(self, job_id, **kwargs):
        return await self._call("run_now", job_id, **kwargs)

    async def cancel_run(self, job_id, **kwargs):
        return await self._call("cancel_run", job_id, **kwargs)


def _job_rpc(controller=None, **kwargs):
    channel = _RecordingChannel()
    handlers = make_heartbeat_job_handlers(
        channel, controller, channel_id="web", source="web_rpc", **kwargs
    )
    return channel, handlers


def test_job_rpc_registers_every_heartbeat_job_method() -> None:
    _channel, handlers = _job_rpc(_StubHeartbeatController())
    assert set(handlers) == {f"heartbeat.job.{action}" for action in HEARTBEAT_JOB_ACTIONS}


@pytest.mark.parametrize("action", HEARTBEAT_JOB_ACTIONS)
@pytest.mark.parametrize("controller", [None, {"value": None}])
async def test_job_rpc_reports_unavailable_without_controller(action, controller) -> None:
    channel, handlers = _job_rpc(controller)
    await handlers[f"heartbeat.job.{action}"](object(), "req-1", {}, "sess-1", user_id="user-1")
    assert channel.responses == [
        {
            "id": "req-1",
            "ok": False,
            "payload": None,
            "error": "heartbeat not available",
            "code": "SERVICE_UNAVAILABLE",
        }
    ]


@pytest.mark.parametrize(
    ("action", "params", "error"),
    [
        ("get", "not-an-object", "params must be object"),
        ("update", None, "params must be object"),
        ("toggle", [1], "params must be object"),
        ("create", "not-an-object", "params must be object"),
        ("get", {}, "id is required"),
        ("delete", {"id": "  "}, "id is required"),
        ("preview", {"id": None}, "id is required"),
        ("update", {"id": "job-1"}, "patch must be object"),
        ("update", {"id": "job-1", "patch": "x"}, "patch must be object"),
        ("toggle", {"id": "job-1"}, "enabled must be boolean"),
        ("toggle", {"id": "job-1", "enabled": "yes"}, "enabled must be boolean"),
        ("run_now", {"id": "job-1", "reschedule": "yes"}, "reschedule must be boolean"),
        ("cancel", {"id": "job-1", "pause_schedule": "yes"}, "pause_schedule must be boolean"),
    ],
)
async def test_job_rpc_rejects_invalid_params_before_calling_controller(
    action, params, error
) -> None:
    controller = _StubHeartbeatController()
    channel, handlers = _job_rpc(controller)
    await handlers[f"heartbeat.job.{action}"](object(), "req-1", params, "sess-1", user_id="user-1")
    assert controller.calls == []
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "BAD_REQUEST"
    assert channel.responses[-1]["error"] == error


@pytest.mark.parametrize(
    ("action", "error", "code", "message"),
    [
        ("list", ValueError("bad"), "BAD_REQUEST", "bad"),
        ("list", PermissionError("denied"), "FORBIDDEN", "denied"),
        ("list", HeartbeatServiceUnavailableError("offline"), "SERVICE_UNAVAILABLE", "offline"),
        ("create", ValueError("bad"), "BAD_REQUEST", "bad"),
        ("create", HeartbeatServiceUnavailableError("offline"), "SERVICE_UNAVAILABLE", "offline"),
        ("meta", HeartbeatServiceUnavailableError("offline"), "SERVICE_UNAVAILABLE", "offline"),
        ("update", KeyError("missing"), "NOT_FOUND", "job not found"),
        ("update", ValueError("bad"), "BAD_REQUEST", "bad"),
        ("update", PermissionError("denied"), "FORBIDDEN", "denied"),
        ("update", HeartbeatServiceUnavailableError("offline"), "SERVICE_UNAVAILABLE", "offline"),
        ("delete", RuntimeError("conflict"), "CONFLICT", "conflict"),
        ("cancel", KeyError("missing"), "NOT_FOUND", "job not found"),
    ],
)
async def test_job_rpc_maps_controller_errors(action, error, code, message) -> None:
    controller = _StubHeartbeatController(error=error)
    channel, handlers = _job_rpc(controller)
    params = {} if action in {"list", "meta", "create"} else {"id": "job-1", "patch": {}, "enabled": True}
    await handlers[f"heartbeat.job.{action}"](object(), "req-1", params, "sess-1", user_id="user-1")
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == code
    assert channel.responses[-1]["error"] == message


async def test_job_rpc_get_propagates_errors_outside_its_known_set() -> None:
    """get 只捕获 PermissionError / KeyError / 不可用，其余上抛给渠道调度器。"""
    controller = _StubHeartbeatController(error=ValueError("bad"))
    _channel, handlers = _job_rpc(controller)
    with pytest.raises(ValueError):
        await handlers["heartbeat.job.get"](
            object(), "req-1", {"id": "job-1"}, "sess-1", user_id="user-1"
        )


@pytest.mark.parametrize(
    ("action", "params", "result", "call", "payload"),
    [
        (
            "list",
            {"a": 1},
            {"jobs": [{"id": "job-1"}]},
            ("list_jobs", {"a": 1}, {"access_session_id": "sess-1", "user_id": "user-1"}),
            {"jobs": [{"id": "job-1"}]},
        ),
        (
            "meta",
            {},
            {"statuses": []},
            ("get_meta", {"user_id": "user-1"}),
            {"statuses": []},
        ),
        (
            "get",
            {"id": " job-1 "},
            {"id": "job-1"},
            ("get_job", "job-1", {"access_session_id": "sess-1", "user_id": "user-1"}),
            {"job": {"id": "job-1"}},
        ),
        (
            "create",
            {"name": "n", "channel_id": "other", "session_id": "other", "source": "x"},
            {"id": "job-1"},
            (
                "create_job",
                {
                    "name": "n",
                    "channel_id": "web",
                    "session_id": "sess-1",
                    "source": "web_rpc",
                },
                {"user_id": "user-1"},
            ),
            {"job": {"id": "job-1"}},
        ),
        (
            "update",
            {"id": "job-1", "patch": {"name": "new"}},
            {"id": "job-1"},
            (
                "update_job",
                "job-1",
                {"name": "new"},
                {"access_session_id": "sess-1", "user_id": "user-1"},
            ),
            {"job": {"id": "job-1"}},
        ),
        (
            "delete",
            {"id": "job-1"},
            {"deleted": True},
            ("delete_job", "job-1", {"access_session_id": "sess-1", "user_id": "user-1"}),
            {"deleted": True},
        ),
        (
            "toggle",
            {"id": "job-1", "enabled": False},
            {"id": "job-1"},
            ("toggle_job", "job-1", False, {"access_session_id": "sess-1", "user_id": "user-1"}),
            {"job": {"id": "job-1"}},
        ),
        (
            "preview",
            {"id": "job-1", "count": 3},
            {"runs": []},
            (
                "preview_job",
                "job-1",
                {"count": 3, "access_session_id": "sess-1", "user_id": "user-1"},
            ),
            {"runs": []},
        ),
        (
            "run_now",
            {"id": "job-1", "reschedule": True},
            {"started": True},
            (
                "run_now",
                "job-1",
                {"reschedule": True, "access_session_id": "sess-1", "user_id": "user-1"},
            ),
            {"started": True},
        ),
        (
            "cancel",
            {"id": "job-1", "pause_schedule": True},
            {"cancelled": True},
            (
                "cancel_run",
                "job-1",
                {"pause_schedule": True, "access_session_id": "sess-1", "user_id": "user-1"},
            ),
            {"cancelled": True},
        ),
    ],
)
async def test_job_rpc_forwards_scoped_requests(action, params, result, call, payload) -> None:
    controller = _StubHeartbeatController(result=result)
    channel, handlers = _job_rpc(controller)
    await handlers[f"heartbeat.job.{action}"](object(), "req-1", params, "sess-1", user_id="user-1")
    assert controller.calls == [call]
    assert channel.responses[-1] == {
        "id": "req-1",
        "ok": True,
        "payload": payload,
        "error": None,
        "code": None,
    }


async def test_job_rpc_defaults_preview_count_and_boolean_flags() -> None:
    controller = _StubHeartbeatController()
    _channel, handlers = _job_rpc(controller)
    await handlers["heartbeat.job.preview"](object(), "req-1", {"id": "job-1"}, "sess-1")
    await handlers["heartbeat.job.preview"](object(), "req-2", {"id": "job-1", "count": 0}, "sess-1")
    await handlers["heartbeat.job.run_now"](object(), "req-3", {"id": "job-1"}, "sess-1")
    await handlers["heartbeat.job.cancel"](object(), "req-4", {"id": "job-1"}, "sess-1")
    assert [call[-1] for call in controller.calls] == [
        {"count": 5, "access_session_id": "sess-1", "user_id": ""},
        {"count": 5, "access_session_id": "sess-1", "user_id": ""},
        {"reschedule": False, "access_session_id": "sess-1", "user_id": ""},
        {"pause_schedule": False, "access_session_id": "sess-1", "user_id": ""},
    ]


async def test_job_rpc_get_reports_missing_job() -> None:
    controller = _StubHeartbeatController(result=None)
    channel, handlers = _job_rpc(controller)
    await handlers["heartbeat.job.get"](object(), "req-1", {"id": "job-1"}, "sess-1")
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "NOT_FOUND"
    assert channel.responses[-1]["error"] == "job not found"


@pytest.mark.parametrize(
    ("action", "uses_actor"),
    [
        ("list", False),
        ("meta", False),
        ("get", False),
        ("create", True),
        ("update", True),
        ("delete", True),
        ("toggle", True),
        ("preview", True),
        ("run_now", True),
        ("cancel", True),
    ],
)
async def test_job_rpc_applies_actor_user_id_to_job_writes_only(action, uses_actor) -> None:
    controller = _StubHeartbeatController()
    _channel, handlers = _job_rpc(
        controller,
        actor_user_id=lambda ws, user_id: str(
            user_id or getattr(ws, "_gateway_user_id", None) or ""
        ),
    )
    ws = SimpleNamespace(_gateway_user_id="conn-user")
    params = {"id": "job-1", "patch": {}, "enabled": True}
    await handlers[f"heartbeat.job.{action}"](ws, "req-1", params, "sess-1")
    assert controller.calls[0][-1]["user_id"] == ("conn-user" if uses_actor else "")


@pytest.mark.parametrize("action", ["create", "update", "delete", "toggle", "preview", "run_now", "cancel"])
@pytest.mark.parametrize("user_id", [None, ""])
async def test_job_rpc_keeps_empty_dispatched_identity(action, user_id) -> None:
    controller = _StubHeartbeatController()
    _channel, handlers = _job_rpc(controller, actor_user_id=lambda ws, uid: "later-user")
    params = {"id": "job-1", "patch": {}, "enabled": True}
    await handlers[f"heartbeat.job.{action}"](object(), "req-1", params, "sess-1", user_id=user_id)
    assert controller.calls[0][-1]["user_id"] == ""


async def test_job_rpc_converts_unexpected_error_only_for_declared_actions(caplog) -> None:
    controller = _StubHeartbeatController(error=TypeError("boom"))
    channel, handlers = _job_rpc(
        controller,
        internal_error_actions=frozenset({"update"}),
        log_internal_error=True,
    )
    with caplog.at_level(logging.WARNING):
        await handlers["heartbeat.job.update"](object(), "req-1", {"id": "job-1", "patch": {}}, "sess-1")
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "INTERNAL_ERROR"
    assert channel.responses[-1]["error"] == "boom"
    assert "[heartbeat.job.update] boom" in caplog.text

    with pytest.raises(TypeError):
        await handlers["heartbeat.job.delete"](object(), "req-2", {"id": "job-1"}, "sess-1")


@pytest.mark.parametrize(
    ("checks_enabled_first", "error"),
    [(False, "id is required"), (True, "enabled must be boolean")],
)
async def test_job_rpc_toggle_validation_order(checks_enabled_first, error) -> None:
    controller = _StubHeartbeatController()
    channel, handlers = _job_rpc(controller, toggle_checks_enabled_first=checks_enabled_first)
    await handlers["heartbeat.job.toggle"](object(), "req-1", {"enabled": "yes"}, "sess-1")
    assert controller.calls == []
    assert channel.responses[-1]["code"] == "BAD_REQUEST"
    assert channel.responses[-1]["error"] == error


async def test_concurrent_job_queries_keep_unique_request_ids_and_sessions() -> None:
    captured = []
    stats = {"in_flight": 0, "max_in_flight": 0}

    class Client:
        async def send_request(self, envelope):  # noqa: ANN001
            stats["in_flight"] += 1
            stats["max_in_flight"] = max(stats["max_in_flight"], stats["in_flight"])
            captured.append(envelope)
            await asyncio.sleep(0)
            stats["in_flight"] -= 1
            if envelope.params["action"] == "get":
                return SimpleNamespace(ok=False, payload={"code": "FORBIDDEN", "error": "denied"})
            return SimpleNamespace(ok=True, payload={"result": {"jobs": [{"id": "job-1"}]}})

    proxy = HeartbeatControllerProxy(Client())
    results = await asyncio.gather(
        proxy.get_job("job-1", access_session_id="session-a", user_id="user-a"),
        proxy.list_jobs({}, access_session_id="session-b", user_id="user-b"),
        return_exceptions=True,
    )

    assert stats["max_in_flight"] == 2
    assert type(results[0]) is PermissionError
    assert results[1] == {"jobs": [{"id": "job-1"}]}
    request_ids = {envelope.request_id for envelope in captured}
    assert len(request_ids) == 2
    assert all(request_id.startswith("heartbeat-rpc-") for request_id in request_ids)
    envelopes = {envelope.params["action"]: envelope for envelope in captured}
    assert envelopes["get"].method == ReqMethod.HEARTBEAT_JOB.value
    assert envelopes["get"].session_id == "session-a"
    assert envelopes["get"].user_id == "user-a"
    assert envelopes["list"].session_id == "session-b"
    assert envelopes["list"].user_id == "user-b"
