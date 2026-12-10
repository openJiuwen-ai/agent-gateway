# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Concurrent lookups of one job retain separate RPC identities."""

import asyncio
from types import SimpleNamespace

import pytest

from agent_gateway.heartbeat.proxy import HeartbeatControllerProxy


@pytest.mark.asyncio
async def test_concurrent_lookup_keeps_request_ids_and_outcomes_separate():
    requests = asyncio.Queue()
    pending = {}

    class Client:
        async def send_request(self, envelope):
            assert envelope.request_id not in pending
            reply = asyncio.get_running_loop().create_future()
            pending[envelope.request_id] = reply
            requests.put_nowait(envelope)
            return await reply

    proxy = HeartbeatControllerProxy(Client())
    tasks = {
        user: asyncio.create_task(proxy.get_job("daily", access_session_id=session, user_id=user))
        for user, session in (("owner", "first"), ("guest", "second"))
    }
    try:
        incoming = [await asyncio.wait_for(requests.get(), 3) for _ in tasks]
        calls = {request.user_id: request for request in incoming}
        assert calls["owner"].session_id == "first"
        assert calls["guest"].session_id == "second"
        pending[calls["guest"].request_id].set_result(
            SimpleNamespace(ok=False, payload={"code": "FORBIDDEN", "error": "denied"})
        )
        with pytest.raises(PermissionError, match="denied"):
            await tasks["guest"]
        assert not tasks["owner"].done()
        # get_job unwraps result.job; list_jobs returns the whole result object.
        pending[calls["owner"].request_id].set_result(
            SimpleNamespace(ok=True, payload={"result": {"job": {"id": "daily"}}})
        )
        assert await tasks["owner"] == {"id": "daily"}
    finally:
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
