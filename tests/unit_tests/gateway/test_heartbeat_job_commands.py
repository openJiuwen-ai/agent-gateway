# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.heartbeat.proxy import HeartbeatControllerProxy


@pytest.mark.parametrize("method,kwargs,action,data", [
    ("run_now", {}, "run_now", {"reschedule": False}),
    ("run_now", {"reschedule": True}, "run_now", {"reschedule": True}),
    ("cancel_run", {}, "cancel", {"pause_schedule": False}),
    ("cancel_run", {"pause_schedule": True}, "cancel", {"pause_schedule": True}),
    ("preview_job", {}, "preview", {"count": 5}),
    ("preview_job", {"count": 2}, "preview", {"count": 2}),
    ("delete_job", {}, "delete", {}),
])
async def test_job_command_keeps_scope_and_scheduling_options(method, kwargs, action, data):
    result = {"job_id": "nightly", "accepted": True}
    send = AsyncMock(return_value=SimpleNamespace(ok=True, payload={"result": result}))
    proxy = HeartbeatControllerProxy(SimpleNamespace(send_request=send))
    response = await getattr(proxy, method)("nightly", access_session_id="team", user_id="owner", **kwargs)
    send.assert_awaited_once()
    request = send.await_args.args[0]
    assert (request.session_id, request.user_id) == ("team", "owner")
    assert request.params == {"action": action, "data": {"job_id": "nightly", **data}}
    assert response == result


@pytest.mark.parametrize("method,argument,action,data", [
    ("toggle_job", False, "toggle", {"enabled": False}),
    ("toggle_job", True, "toggle", {"enabled": True}),
    ("update_job", {"title": "evening"}, "update", {"patch": {"title": "evening"}}),
])
async def test_job_edits_return_updated_job_without_rpc_metadata(method, argument, action, data):
    job = {"id": "nightly", "revision": 8}
    send = AsyncMock(return_value=SimpleNamespace(ok=True, payload={"result": {"job": job, "revision": 8}}))
    proxy = HeartbeatControllerProxy(SimpleNamespace(send_request=send))
    actual = await getattr(proxy, method)("nightly", argument, access_session_id="team", user_id="owner")
    assert actual == job
    send.assert_awaited_once()
    request = send.await_args.args[0]
    assert request.params == {"action": action, "data": {"job_id": "nightly", **data}}
    assert (request.session_id, request.user_id) == ("team", "owner")
