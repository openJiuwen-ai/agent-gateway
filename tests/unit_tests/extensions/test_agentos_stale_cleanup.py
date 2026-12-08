# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

from __future__ import annotations

from typing import Any

import pytest

from agent_gateway.extensions.agentos.agentos_router.agent_manager import AgentManager
from agent_gateway.extensions.agentos.agentos_router.models import AgentInfo, AgentStatus
from agent_gateway.extensions.agentos.agentos_router.registry_client import (
    InstanceRecord,
    instance_service_id,
)
from agent_gateway.extensions.agentos.agentos_router.router_client import AgentOSRouterClient
from agent_gateway.extensions.agentos.agentos_router.stale_cleanup import (
    cleanup_stale_sandboxes,
)
from agent_gateway.southbound.control.managed import ManagedSandboxControl
from tests.unit_tests.extensions.test_agentos_router import (
    FakeRegistryClient,
    FakeAdxControlClient,
    _router_client,
)


class _CleanupRegistry:
    enabled = True
    node = "192.168.0.12"

    def __init__(self, records: list[InstanceRecord]) -> None:
        self.records = list(records)
        self.unregistered: list[str] = []
        self.list_calls = 0
        self.list_error: Exception | None = None

    async def list_instances(self, **kwargs: Any) -> list[InstanceRecord]:
        self.list_calls += 1
        assert kwargs.get("include_unhealthy") is True
        if self.list_error is not None:
            raise self.list_error
        return list(self.records)

    async def unregister_instance(
        self,
        service_id: str,
        *,
        expected_instance_id: str = "",
    ) -> dict[str, Any]:
        expected = str(expected_instance_id or "").strip()
        if expected:
            current = next(
                (
                    row
                    for row in self.records
                    if str(row.service_id or "").strip() == service_id
                ),
                None,
            )
            current_id = str(current.instance_id or "").strip() if current else ""
            if current_id and current_id != expected:
                return {
                    "service_id": service_id,
                    "deleted": False,
                    "reason": "instance_id_mismatch",
                }
        self.unregistered.append(service_id)
        return {"service_id": service_id, "deleted": True}

    async def close(self) -> None:
        return None


def _record(*, user: str, framework: str, instance_id: str) -> InstanceRecord:
    return InstanceRecord(
        service_id=instance_service_id(user, framework),
        framework=framework,
        instance_id=instance_id,
        user=user,
        status="运行",
    )


@pytest.mark.asyncio
async def test_cleanup_deletes_all_listed_sandboxes_and_unregisters() -> None:
    backend = FakeAdxControlClient()
    records = [
        _record(user="u1", framework="jiuwenswarm", instance_id="sbx-old-1"),
        _record(user="u2", framework="opencode", instance_id="sbx-old-2"),
    ]
    registry = _CleanupRegistry(records)
    processed = await cleanup_stale_sandboxes(
        control=ManagedSandboxControl(backend),
        registry=registry,  # type: ignore[arg-type]
        agent_manager=AgentManager(),
    )
    assert processed == 2
    assert backend.delete_calls == ["sbx-old-1", "sbx-old-2"]
    assert registry.unregistered == [row.service_id for row in records]


@pytest.mark.asyncio
async def test_cleanup_continues_after_one_record_fails() -> None:
    backend = FakeAdxControlClient()
    records = [
        _record(user="u1", framework="jiuwenswarm", instance_id="sbx-boom"),
        _record(user="u2", framework="opencode", instance_id="sbx-ok"),
    ]
    registry = _CleanupRegistry(records)

    class _FlakyManager(AgentManager):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        async def list_all_agents(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("snapshot boom")
            return await super().list_all_agents()

    processed = await cleanup_stale_sandboxes(
        control=ManagedSandboxControl(backend),
        registry=registry,  # type: ignore[arg-type]
        agent_manager=_FlakyManager(),
    )
    assert processed == 2
    assert backend.delete_calls == ["sbx-ok"]
    assert registry.unregistered == [instance_service_id("u2", "opencode")]


@pytest.mark.asyncio
async def test_cleanup_does_not_unregister_service_upserted_during_delete() -> None:
    """RELPROC-004: refresh live service_ids after delete_sandbox.

    T0 snapshot has no runtime. During delete_sandbox a concurrent request
    creates a new sandbox for the same (user, framework) and upserts the
    registry row. Unregister must not wipe that new row.
    """
    manager = AgentManager()
    stale = _record(user="u1", framework="jiuwenswarm", instance_id="sbx-old")
    other = _record(user="u2", framework="opencode", instance_id="sbx-stale")

    class _EnvironmentCreatesLiveOnDelete(FakeAdxControlClient):
        async def delete_sandbox(self, sandbox_id: str) -> None:
            await super().delete_sandbox(sandbox_id)
            if sandbox_id != stale.instance_id:
                return

            async def creator(info: AgentInfo) -> AgentInfo:
                info.sandbox_id = "sbx-new"
                info.status = AgentStatus.READY
                return info

            await manager.get_or_create_agent(
                stale.user,
                stale.framework,
                creator=creator,
                metadata={},
            )

    backend = _EnvironmentCreatesLiveOnDelete()
    registry = _CleanupRegistry([stale, other])
    await cleanup_stale_sandboxes(
        control=ManagedSandboxControl(backend),
        registry=registry,  # type: ignore[arg-type]
        agent_manager=manager,
    )
    assert backend.delete_calls == ["sbx-old", "sbx-stale"]
    assert "sbx-new" not in backend.delete_calls
    assert registry.unregistered == [other.service_id]


@pytest.mark.asyncio
async def test_cleanup_cas_skips_unregister_when_row_retargeted() -> None:
    """CAS keeps a retargeted row even when AgentManager never sees it."""
    manager = AgentManager()
    stale = _record(user="u1", framework="jiuwenswarm", instance_id="sbx-old")
    other = _record(user="u2", framework="opencode", instance_id="sbx-stale")
    registry = _CleanupRegistry([stale, other])

    class _EnvironmentUpsertsRowOnDelete(FakeAdxControlClient):
        async def delete_sandbox(self, sandbox_id: str) -> None:
            await super().delete_sandbox(sandbox_id)
            if sandbox_id != stale.instance_id:
                return
            registry.records = [
                _record(user="u1", framework="jiuwenswarm", instance_id="sbx-new"),
                other,
            ]

    backend = _EnvironmentUpsertsRowOnDelete()
    await cleanup_stale_sandboxes(
        control=ManagedSandboxControl(backend),
        registry=registry,  # type: ignore[arg-type]
        agent_manager=manager,
    )
    assert backend.delete_calls == ["sbx-old", "sbx-stale"]
    assert registry.unregistered == [other.service_id]


@pytest.mark.asyncio
async def test_cleanup_cas_skips_sibling_upsert_during_unregister() -> None:
    """Upsert during the DELETE round-trip (or from another worker) must keep the new row.

    Live re-read happens before unregister. The registry row is retargeted
    only when DELETE runs, so agent_manager cannot see it.
    """
    stale = _record(user="u1", framework="jiuwenswarm", instance_id="sbx-old")
    other = _record(user="u2", framework="opencode", instance_id="sbx-stale")

    class _RegistrySiblingUpsert(_CleanupRegistry):
        async def unregister_instance(
            self,
            service_id: str,
            *,
            expected_instance_id: str = "",
        ) -> dict[str, Any]:
            if service_id == stale.service_id:
                self.records = [
                    _record(user="u1", framework="jiuwenswarm", instance_id="sbx-new"),
                    other,
                ]
            return await super().unregister_instance(
                service_id,
                expected_instance_id=expected_instance_id,
            )

    registry = _RegistrySiblingUpsert([stale, other])
    backend = FakeAdxControlClient()
    await cleanup_stale_sandboxes(
        control=ManagedSandboxControl(backend),
        registry=registry,  # type: ignore[arg-type]
        agent_manager=AgentManager(),
    )
    assert backend.delete_calls == ["sbx-old", "sbx-stale"]
    assert registry.unregistered == [other.service_id]
    assert [
        row.instance_id
        for row in registry.records
        if row.service_id == stale.service_id
    ] == ["sbx-new"]


class _FailAfterFirstSnapshot(AgentManager):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def list_all_agents(self):
        self.calls += 1
        if self.calls == 1:
            return await super().list_all_agents()
        raise RuntimeError("service snapshot boom")


@pytest.mark.asyncio
async def test_cleanup_unregisters_when_live_service_refresh_fails_after_delete() -> None:
    backend = FakeAdxControlClient()
    stale = _record(user="u1", framework="jiuwenswarm", instance_id="sbx-stale")
    registry = _CleanupRegistry([stale])
    await cleanup_stale_sandboxes(
        control=ManagedSandboxControl(backend),
        registry=registry,  # type: ignore[arg-type]
        agent_manager=_FailAfterFirstSnapshot(),
    )
    assert backend.delete_calls == ["sbx-stale"]
    assert registry.unregistered == [stale.service_id]


@pytest.mark.asyncio
async def test_cleanup_keeps_registry_row_when_live_sandbox_refresh_fails() -> None:
    backend = FakeAdxControlClient()
    manager = _FailAfterFirstSnapshot()

    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-live"
        info.status = AgentStatus.READY
        return info

    await manager.get_or_create_agent(
        "u1",
        "jiuwenswarm",
        creator=creator,
        metadata={},
    )
    live = _record(user="u1", framework="jiuwenswarm", instance_id="sbx-live")
    registry = _CleanupRegistry([live])
    await cleanup_stale_sandboxes(
        control=ManagedSandboxControl(backend),
        registry=registry,  # type: ignore[arg-type]
        agent_manager=manager,
    )
    assert backend.delete_calls == []
    assert registry.unregistered == []


@pytest.mark.asyncio
async def test_cleanup_skips_live_sandbox_and_service() -> None:
    backend = FakeAdxControlClient()
    manager = AgentManager()
    live = AgentInfo(
        user_id="u1",
        agent_type="jiuwenswarm",
        sandbox_id="sbx-live",
        status=AgentStatus.READY,
    )

    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-live"
        info.status = AgentStatus.READY
        return info

    await manager.get_or_create_agent(
        live.user_id,
        live.agent_type,
        creator=creator,
        metadata={},
    )

    records = [
        _record(user="u1", framework="jiuwenswarm", instance_id="sbx-live"),
        _record(user="u2", framework="opencode", instance_id="sbx-stale"),
    ]
    registry = _CleanupRegistry(records)
    await cleanup_stale_sandboxes(
        control=ManagedSandboxControl(backend),
        registry=registry,  # type: ignore[arg-type]
        agent_manager=manager,
    )
    assert backend.delete_calls == ["sbx-stale"]
    assert registry.unregistered == [instance_service_id("u2", "opencode")]


@pytest.mark.asyncio
async def test_connect_lists_and_clears_sandboxes_in_background() -> None:
    backend = FakeAdxControlClient()
    records = [_record(user="u1", framework="opencode", instance_id="sbx-left")]
    registry = _CleanupRegistry(records)
    client = _router_client(backend, registry, AgentManager())  # type: ignore[arg-type]
    await client.connect("http://adx.test")
    task = client._stale_cleanup_task
    assert task is not None
    await task
    assert backend.delete_calls == ["sbx-left"]
    assert registry.unregistered == [records[0].service_id]
    await client.disconnect()
    assert client._stale_cleanup_task is None


@pytest.mark.asyncio
async def test_connect_skips_cleanup_when_registry_disabled() -> None:
    backend = FakeAdxControlClient()
    client = _router_client(backend, FakeRegistryClient(), AgentManager())
    await client.connect("http://adx.test")
    assert client._stale_cleanup_task is None
    assert backend.delete_calls == []
    await client.disconnect()


@pytest.mark.asyncio
async def test_startup_cleanup_emits_unified_trigger_event(caplog) -> None:
    """启动清扫必须纳入统一 cleanup_level 体系。

    三级清理（延迟 / 空闲回收 / 启动清扫）需要能用一条命令对比，因此启动
    清扫也要发出 ``sandbox.cleanup.triggered``，而不仅是既有的
    ``sandbox.cleanup.startup``。
    """
    import logging

    backend = FakeAdxControlClient()
    # An empty registry keeps this test on the event path only: it must not
    # depend on the per-record delete/unregister machinery, otherwise a
    # regression in the event itself could be masked by an unrelated failure.
    registry = _CleanupRegistry([])
    client = _router_client(backend, registry, AgentManager())  # type: ignore[arg-type]
    try:
        with caplog.at_level(logging.INFO):
            processed = await cleanup_stale_sandboxes(
                control=backend,  # type: ignore[arg-type]
                registry=registry,  # type: ignore[arg-type]
                agent_manager=AgentManager(),
            )
    finally:
        await client.shutdown()

    assert processed == 0
    triggered = [
        r for r in caplog.records
        if "sandbox.cleanup.triggered" in r.getMessage()
    ]
    assert triggered, "startup cleanup did not emit the unified trigger event"
    message = triggered[0].getMessage()
    assert "cleanup_level=startup" in message
    assert "processed=0" in message


@pytest.mark.asyncio
async def test_startup_cleanup_reports_trigger_when_registry_unreachable(caplog) -> None:
    """注册中心启动瞬间不可达时也必须上报，否则 startup 计数恒为 0。

    这是启动清扫最主要的故障源；早退路径保持静默会破坏三级清理的可比口径。
    """
    import logging

    backend = FakeAdxControlClient()
    registry = _CleanupRegistry([])
    registry.list_error = RuntimeError("registry unreachable")
    client = _router_client(backend, registry, AgentManager())  # type: ignore[arg-type]
    try:
        with caplog.at_level(logging.INFO):
            processed = await cleanup_stale_sandboxes(
                control=backend,  # type: ignore[arg-type]
                registry=registry,  # type: ignore[arg-type]
                agent_manager=AgentManager(),
            )
    finally:
        await client.shutdown()

    assert processed == 0
    triggered = [
        r for r in caplog.records
        if "sandbox.cleanup.triggered" in r.getMessage()
    ]
    assert triggered, "registry failure path must still report the startup pass"
    message = triggered[0].getMessage()
    assert "cleanup_level=startup" in message
    assert "error=list_instances_failed" in message
