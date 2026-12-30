"""Managed-router capabilities used by AgentOS instance cleanup."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from agent_gateway.extensions.agentos.agentos_router.agent_manager import AgentManager
from agent_gateway.extensions.agentos.agentos_router.models import AgentInfo, AgentStatus
from agent_gateway.southbound.control.managed import SandboxInfo

from .test_agentos_router import (  # noqa: F401 - shared fakes/helpers
    FakeAdxControlClient,
    FakeRegistryClient,
    _router_client,
)


async def test_stop_instance_waits_for_restore_and_stops_matching_sandbox(monkeypatch) -> None:
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    manager = AgentManager()
    router = _router_client(backend, registry, manager)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def find_reusable(*_args: Any, **_kwargs: Any) -> SandboxInfo:
        entered.set()
        await release.wait()
        return SandboxInfo("sbx-restored")

    monkeypatch.setattr(router._managed_control, "find_reusable", find_reusable)
    try:
        creation = asyncio.create_task(
            manager.get_or_create_agent("u1", "jiuwenswarm", creator=router._create_agent)
        )
        await asyncio.wait_for(entered.wait(), timeout=1.0)
        stop = asyncio.create_task(
            router.stop_instance("u1", "jiuwenswarm", "sbx-restored")
        )
        await asyncio.sleep(0)
        assert not stop.done()
        release.set()
        await creation
        assert await asyncio.wait_for(stop, timeout=2.0) is True
        assert backend.delete_calls == ["sbx-restored"]
        assert await manager.get_agent("u1", "jiuwenswarm") is None
        assert registry.unregistered_expected == ["sbx-restored"]
    finally:
        release.set()
        await router.shutdown()


async def test_stop_instance_preserves_replacement_recovered_during_wait(monkeypatch) -> None:
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    manager = AgentManager()
    router = _router_client(backend, registry, manager)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def find_reusable(*_args: Any, **_kwargs: Any) -> SandboxInfo:
        entered.set()
        await release.wait()
        return SandboxInfo("sbx-replacement")

    monkeypatch.setattr(router._managed_control, "find_reusable", find_reusable)
    try:
        creation = asyncio.create_task(
            manager.get_or_create_agent("u1", "jiuwenswarm", creator=router._create_agent)
        )
        await asyncio.wait_for(entered.wait(), timeout=1.0)
        stop = asyncio.create_task(
            router.stop_instance("u1", "jiuwenswarm", "sbx-old")
        )
        await asyncio.sleep(0)
        release.set()
        await creation
        assert await asyncio.wait_for(stop, timeout=2.0) is False
        assert backend.delete_calls == []
        runtime = await manager.get_agent("u1", "jiuwenswarm")
        assert runtime is not None
        assert runtime.info.sandbox_id == "sbx-replacement"
        assert registry.unregistered_expected == []
    finally:
        release.set()
        await router.shutdown()


async def test_stop_instance_uses_session_key_values_internally() -> None:
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    manager = AgentManager(key_fields=("user_id", "agent_type", "session_id"))
    router = _router_client(backend, registry, manager)

    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-session"
        info.status = AgentStatus.READY
        return info

    try:
        await manager.get_or_create_agent(
            "u1",
            "opencode",
            key_values={"session_id": "sess-1"},
            creator=creator,
        )
        assert await router.stop_instance("u1", "opencode", "sbx-session") is True
        assert backend.delete_calls == ["sbx-session"]
        assert await manager.get_agent(
            "u1", "opencode", key_values={"session_id": "sess-1"}
        ) is None
    finally:
        await router.shutdown()


async def test_stop_user_instances_stops_all_agent_types() -> None:
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    manager = AgentManager()
    router = _router_client(backend, registry, manager)

    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = f"sbx-{info.agent_type}"
        info.status = AgentStatus.READY
        return info

    try:
        await manager.get_or_create_agent("u1", "opencode", creator=creator)
        await manager.get_or_create_agent("u1", "jiuwenswarm", creator=creator)
        assert await router.stop_user_instances("u1") is True
        assert sorted(backend.delete_calls) == ["sbx-jiuwenswarm", "sbx-opencode"]
        assert await manager.list_user_agents("u1") == []
    finally:
        await router.shutdown()


async def test_delete_agent_retries_registry_unregister_with_original_identity() -> None:
    class FlakyRegistry(FakeRegistryClient):
        def __init__(self) -> None:
            super().__init__()
            self.attempts = 0

        async def unregister_agent(
            self,
            agent_id: str,
            *,
            user_id: str | None = None,
            agent_type: str | None = None,
            expected_instance_id: str = "",
        ) -> None:
            self.attempts += 1
            if self.attempts == 1:
                raise TimeoutError("registry unregister timed out")
            await super().unregister_agent(
                agent_id,
                user_id=user_id,
                agent_type=agent_type,
                expected_instance_id=expected_instance_id,
            )

    backend = FakeAdxControlClient()
    registry = FlakyRegistry()
    manager = AgentManager()
    router = _router_client(backend, registry, manager)

    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-flaky"
        info.status = AgentStatus.READY
        return info

    try:
        await manager.get_or_create_agent("u1", "opencode", creator=creator)
        assert await router.delete_agent("u1", "opencode") is True
        assert registry.attempts == 2
        assert registry.unregistered_expected == ["sbx-flaky"]
        assert await manager.get_agent("u1", "opencode") is None
        assert backend.delete_calls == ["sbx-flaky"]
    finally:
        await router.shutdown()


async def test_delete_agent_reports_registry_unregister_exhaustion(caplog) -> None:
    class AlwaysTimeoutRegistry(FakeRegistryClient):
        def __init__(self) -> None:
            super().__init__()
            self.attempts = 0

        async def unregister_agent(
            self,
            agent_id: str,
            *,
            user_id: str | None = None,
            agent_type: str | None = None,
            expected_instance_id: str = "",
        ) -> None:
            self.attempts += 1
            assert expected_instance_id == "sbx-timeout"
            raise TimeoutError("registry unregister timed out")

    backend = FakeAdxControlClient()
    registry = AlwaysTimeoutRegistry()
    manager = AgentManager()
    router = _router_client(backend, registry, manager)

    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-timeout"
        info.status = AgentStatus.READY
        return info

    try:
        await manager.get_or_create_agent("u1", "opencode", creator=creator)
        with caplog.at_level(logging.ERROR):
            with pytest.raises(TimeoutError):
                await router.delete_agent("u1", "opencode")
        assert registry.attempts == 3
        assert any("registry_exhausted" in record.getMessage() for record in caplog.records)
        assert await manager.get_agent("u1", "opencode") is None
    finally:
        await router.shutdown()
