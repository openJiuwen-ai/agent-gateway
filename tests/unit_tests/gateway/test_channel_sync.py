# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_gateway.channel_manager.web.channel_sync import (
    merge_channel_snapshots,
    schedule_channel_snapshot,
    select_channel_snapshot,
    sync_channel_config,
)
from agent_gateway.extensions.agentos.agentos_router.agent_manager import BUILTIN_AGENT_TYPE
from agent_gateway.extensions.agentos.agentos_router.router_client import AgentOSRouterClient
from agent_gateway.southbound.orchestration.managed.channel_sync import ManagedChannelSync


def test_select_channel_snapshot_keeps_as_channels_and_minimal_other_channels() -> None:
    snapshot = select_channel_snapshot({
        "feishu": {"apps": [{"app_id": "a"}], "send_file_allowed": True},
        "telegram": {"bot_token": "secret-token", "send_file_allowed": False},
        "discord": {"bot_token": "drop-me"},
    })

    assert snapshot == {
        "feishu": {"apps": [{"app_id": "a"}], "send_file_allowed": True},
        "telegram": {"send_file_allowed": False},
    }


@pytest.mark.asyncio
async def test_single_channel_sync_uses_client_update_contract() -> None:
    class Client:
        async def update_channel_config(self, channels):
            assert channels == {"telegram": {"send_file_allowed": True}}
            return True

    assert await sync_channel_config(
        Client(), "telegram", {"send_file_allowed": True, "bot_token": "secret"}
    )


@pytest.mark.asyncio
async def test_legacy_managed_channel_sync_requires_fanout() -> None:
    class Client:
        managed_routing = True

        async def send_request(self, envelope):
            pytest.fail("Managed channel sync must not issue a contextless request")

    assert not await sync_channel_config(Client(), "feishu", {"apps": []})


@pytest.mark.asyncio
async def test_schedule_channel_snapshot_runs_in_background() -> None:
    called = asyncio.Event()

    class _Client:
        def __init__(self) -> None:
            self.channels = None

        async def sync_channel_config(self, channels):
            self.channels = channels
            called.set()
            return True

    client = _Client()
    schedule_channel_snapshot(client, {"feishu": {"apps": []}})

    await asyncio.wait_for(called.wait(), timeout=1.0)
    assert client.channels == {"feishu": {"apps": []}}


@pytest.mark.asyncio
async def test_schedule_channel_snapshot_coalesces_to_latest() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowClient:
        def __init__(self) -> None:
            self.calls = []
            self.second = asyncio.Event()

        async def sync_channel_config(self, channels):
            self.calls.append(channels)
            if len(self.calls) == 1:
                started.set()
                await release.wait()
            else:
                self.second.set()
            return True

    client = _SlowClient()
    schedule_channel_snapshot(client, {"feishu": {"apps": [{"app_id": "v1"}]}})
    await asyncio.wait_for(started.wait(), timeout=1.0)
    schedule_channel_snapshot(client, {"feishu": {"apps": [{"app_id": "v2"}]}})

    assert len(client.calls) == 1
    release.set()
    await asyncio.wait_for(client.second.wait(), timeout=1.0)
    assert client.calls[-1] == {"feishu": {"apps": [{"app_id": "v2"}]}}


def test_merge_channel_snapshots_uses_later_sections() -> None:
    merged = merge_channel_snapshots(
        {"feishu": {"apps": [{"app_id": "old"}]}},
        {"feishu": {"apps": []}},
        {"telegram": {"bot_token": "drop-me", "send_file_allowed": True}},
    )

    assert merged == {
        "feishu": {"apps": []},
        "telegram": {"send_file_allowed": True},
    }


class _Runtime:
    def __init__(self, sandbox_id: str = "sandbox-1") -> None:
        self.info = SimpleNamespace(
            agent_type=BUILTIN_AGENT_TYPE,
            sandbox_id=sandbox_id,
            user_id="user-1",
        )
        self.envelope = None

    def attach_to_envelope(self, envelope) -> None:
        self.envelope = envelope

    def is_ready(self) -> bool:
        return True


class _Manager:
    def __init__(self, runtimes) -> None:
        self.runtimes = runtimes

    async def list_all_agents(self):
        return self.runtimes


class _Client:
    def __init__(self, *, ok: bool = True, error: Exception | None = None) -> None:
        self.ok = ok
        self.error = error
        self.envelopes = []

    async def send_request(self, envelope, *, timeout):
        _ = timeout
        self.envelopes.append(envelope)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(ok=self.ok)


def _router() -> AgentOSRouterClient:
    router = object.__new__(AgentOSRouterClient)
    router._envelope_preparer = None
    router._managed_control = Mock()
    router._channel_sync = ManagedChannelSync(router._send_channel_config)
    router.set_or_update_server_config(config={
        "channels": {
            "feishu": {"apps": [{"app_id": "old"}]},
            "telegram": {"bot_token": "drop-me", "send_file_allowed": False},
            "discord": {"bot_token": "drop-me"},
        }
    })
    router._channel_sync._last_snapshot = {"feishu": {"apps": []}}
    return router


def _bound_router() -> AgentOSRouterClient:
    router = _router()
    router.bind_channel_runtime(
        subscribe_events=Mock(),
        select_snapshot=select_channel_snapshot,
        merge_snapshot=merge_channel_snapshots,
    )
    return router


def test_bind_channel_runtime_registers_event_sink_and_snapshot_rules() -> None:
    router = _router()
    callbacks = []

    router.bind_channel_runtime(
        subscribe_events=callbacks.append,
        select_snapshot=select_channel_snapshot,
        merge_snapshot=merge_channel_snapshots,
    )

    assert callbacks == [router._on_channel_event]
    assert router._channel_sync._select_snapshot is select_channel_snapshot
    assert router._channel_sync._merge_snapshot is merge_channel_snapshots


@pytest.mark.asyncio
async def test_unbound_managed_client_does_not_sync_channel_snapshot() -> None:
    router = _router()
    router._agent_manager = _Manager([_Runtime()])

    assert await router.sync_channel_config({"feishu": {"apps": []}}) is False


@pytest.mark.asyncio
async def test_managed_prepares_initial_and_fanout_snapshots_before_sending() -> None:
    router = _bound_router()
    runtime = _Runtime()
    client = _Client()
    router._agent_manager = _Manager([runtime])

    async def prepare(envelope):
        assert runtime.envelope is envelope
        envelope.channel_context["prepared"] = len(client.envelopes)

    async def get_client(_runtime):
        return client

    router._envelope_preparer = prepare
    router._get_ws_client = get_client
    await router._channel_sync.ensure_current(runtime, client)
    assert await router.sync_channel_config({"feishu": {"apps": []}})
    assert [env.channel_context["prepared"] for env in client.envelopes] == [0, 1]


@pytest.mark.asyncio
async def test_initial_sync_uses_merged_filtered_snapshot() -> None:
    router = _bound_router()
    client = _Client()

    await router._channel_sync.ensure_current(_Runtime(), client)

    assert client.envelopes[0].params == {
        "channels": {
            "feishu": {"apps": []},
            "telegram": {"send_file_allowed": False},
        }
    }
    assert router._channel_sync._synced_sandboxes == {"sandbox-1"}


@pytest.mark.asyncio
async def test_initial_sync_stops_after_repeated_failures() -> None:
    router = _bound_router()
    client = _Client(error=TimeoutError())

    for _ in range(4):
        await router._channel_sync.ensure_current(_Runtime(), client)

    assert len(client.envelopes) == 3
    assert router._channel_sync._failures["sandbox-1"] == 3


@pytest.mark.asyncio
async def test_fanout_partial_failure_keeps_last_snapshot() -> None:
    router = _bound_router()
    router._channel_sync._last_snapshot = {"feishu": {"apps": [{"app_id": "old"}]}}
    ok_client = _Client()
    reject_client = _Client(ok=False)
    clients = {"sandbox-ok": ok_client, "sandbox-bad": reject_client}
    router._agent_manager = _Manager([_Runtime("sandbox-ok"), _Runtime("sandbox-bad")])

    async def get_client(runtime):
        return clients[runtime.info.sandbox_id]

    router._get_ws_client = get_client

    accepted = await router.sync_channel_config({"feishu": {"apps": []}})

    assert accepted is False
    assert router._channel_sync._last_snapshot == {
        "feishu": {"apps": [{"app_id": "old"}]}
    }


@pytest.mark.asyncio
async def test_fanout_does_not_mark_sandbox_when_config_changed_mid_flight() -> None:
    router = _bound_router()
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowClient(_Client):
        async def send_request(self, envelope, *, timeout):
            _ = timeout
            self.envelopes.append(envelope)
            started.set()
            await release.wait()
            return SimpleNamespace(ok=True)

    client = _SlowClient()
    router._agent_manager = _Manager([_Runtime("sandbox-1")])

    async def get_client(runtime):
        return client

    router._get_ws_client = get_client
    task = asyncio.create_task(
        router.sync_channel_config({"feishu": {"apps": []}})
    )
    await asyncio.wait_for(started.wait(), timeout=1.0)

    router.set_or_update_server_config(config=router._server_config)
    release.set()

    assert await asyncio.wait_for(task, timeout=1.0) is False
    assert router._channel_sync._synced_sandboxes == set()
