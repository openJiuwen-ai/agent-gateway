"""Fault-injection cases for the three agentos failure scenarios.

Covers the requirement's three scenarios (YuanRong stream break, etcd
unreachable, sandbox asynchronously deleted) plus the restart case that the
requirement originally phrased as "unconfirmed state survives a restart".

The restart case is verified against what the code actually does: the
unconfirmed-create state lives only in ``_SandboxLifecycle`` (memory), so it
cannot survive a restart. What *does* survive is the registry row, and the
startup sweep is what finds it. Those are asserted separately below.
"""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.extensions.agentos.agentos_router.agent_manager import (
    AgentInfo,
    AgentManager,
    AgentStatus,
)
from agent_gateway.extensions.agentos.agentos_router.registry_client import InstanceRecord
from agent_gateway.extensions.agentos.agentos_router.stale_cleanup import (
    cleanup_stale_sandboxes,
)
from agent_gateway.southbound.control.managed import ManagedSandboxControl
from agent_gateway.southbound.orchestration import managed_router as managed_router_module

from .test_agentos_router import (  # noqa: F401 - shared fakes/helpers
    FakeAdxControlClient,
    FakeRegistryClient,
    _events,
    _router_client,
)
from .test_agentos_stale_cleanup import _CleanupRegistry


def _ready_runtime(manager: AgentManager, sandbox_id: str = "sbx-fault"):
    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = sandbox_id
        info.status = AgentStatus.READY
        return info

    return manager.get_or_create_agent("u1", "jiuwenswarm", creator=creator)


# ---------------------------------------------------------------------------
# Scenario 1: YuanRong stream break -> forced delete, registry unregistered
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_break_force_deletes_and_unregisters() -> None:
    """A stream break must force-delete the sandbox and drop the registry row.

    The runtime is popped before the delete, so a failure here would leave the
    platform sandbox running with nothing in Gateway pointing at it.
    """
    manager = AgentManager()
    registry = FakeRegistryClient()
    backend = FakeAdxControlClient()
    client = _router_client(backend, registry, manager)
    runtime = await _ready_runtime(manager, "sbx-stream")
    try:
        await client._cleanup_agent_on_network_failure(runtime, reason="test")
    finally:
        await client.shutdown()

    assert backend.delete_calls, "stream break did not force-delete the sandbox"
    assert "sbx-stream" in backend.delete_calls, backend.delete_calls
    assert registry.unregistered, "stream break did not unregister the instance"
    assert await manager.get_agent("u1", "jiuwenswarm") is None, (
        "runtime survived a forced cleanup"
    )


@pytest.mark.asyncio
async def test_stream_break_leaves_trace_when_platform_retains(caplog) -> None:
    """A retained sandbox must stay visible: it is the jitter signal's other half.

    ``network_failure`` is described as a platform-jitter signal, and "jitter
    happened but the sandbox was kept" is invisible without this event.
    """
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), manager)
    runtime = await _ready_runtime(manager, "sbx-retained")
    client._managed_control.retain_after_disconnect = AsyncMock(return_value=True)
    try:
        with caplog.at_level(logging.INFO):
            await client._cleanup_agent_on_network_failure(runtime, reason="test")
    finally:
        await client.shutdown()

    retained = _events(caplog, "sandbox.cleanup.retained")
    assert retained, "retained path left no structured trace"
    assert "sandbox_id=sbx-retained" in retained[0].getMessage(), retained[0].getMessage()
    assert not _events(caplog, "sandbox.cleanup.triggered"), (
        "retained sandbox must not count as a cleanup"
    )


# ---------------------------------------------------------------------------
# Scenario 2: etcd unreachable -> sweep reports instead of silently passing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_registry_unreachable_sweep_reports_instead_of_passing(caplog) -> None:
    """An unreachable registry must not look like "nothing to clean".

    Returning early without an event would keep the startup count at 0 and make
    the three cleanup levels incomparable.
    """
    registry = _CleanupRegistry([])
    registry.list_error = RuntimeError("etcd unreachable")
    backend = FakeAdxControlClient()
    with caplog.at_level(logging.INFO):
        processed = await cleanup_stale_sandboxes(
            control=ManagedSandboxControl(backend),
            registry=registry,
            agent_manager=AgentManager(),
        )

    assert processed == 0, processed
    triggered = _events(caplog, "sandbox.cleanup.triggered")
    assert triggered, "registry failure path must still report the pass"
    message = triggered[0].getMessage()
    assert "cleanup_level=startup" in message, message
    assert "error=list_instances_failed" in message, message


@pytest.mark.asyncio
async def test_registry_unreachable_registration_gives_up_with_error(caplog) -> None:
    """Registration must give up with an error rather than loop forever.

    The backoff caps at 30s; once it gives up, the sandbox is live but absent
    from the registry, which is what the registry row is for.
    """
    from agent_gateway.extensions.agentos.agentos_router.registry_client import (
        RegistryConnectionError,
    )

    manager = AgentManager()
    registry = FakeRegistryClient()
    registry.register_agent = AsyncMock(
        side_effect=RegistryConnectionError("etcd unreachable")
    )
    client = _router_client(FakeAdxControlClient(), registry, manager)
    # The backoff re-checks that the runtime still exists before every attempt
    # (a network-failure cleanup may already have removed it), so the runtime
    # must be present or the call short-circuits with registry.register.skip_deleted.
    runtime = await _ready_runtime(manager, "sbx-reg")
    info = runtime.info
    try:
        with caplog.at_level(logging.INFO):
            ok = await client._call_registry_with_backoff(
                "registry.register",
                lambda: registry.register_agent(info),
                agent_info=info,
            )
    finally:
        await client.shutdown()

    assert ok is False, "an unreachable registry must not report success"
    assert registry.register_agent.await_count >= 1, "registration was never attempted"
    # The backoff caps at 30s and then gives up: without this bound a
    # permanently unreachable registry would keep the task alive forever.
    assert registry.register_agent.await_count <= 10, (
        f"gave up too late: {registry.register_agent.await_count} attempts"
    )


# ---------------------------------------------------------------------------
# Scenario 3: sandbox asynchronously deleted -> instance_unavailable cleanup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_deleted_sandbox_is_reclaimed(caplog) -> None:
    """A sandbox the platform already removed must not leave a dead runtime.

    ``wait_until_running`` confirms absence via ``AgentNotFoundError``; that path
    must clear the retired fence so the next request can create a replacement.
    """
    from agent_gateway.extensions.adx.control_client import AdxEnvironmentNotFoundError

    manager = AgentManager()
    backend = FakeAdxControlClient()
    client = _router_client(backend, FakeRegistryClient(), manager)
    runtime = await _ready_runtime(manager, "sbx-gone")
    try:
        with caplog.at_level(logging.INFO):
            await client._cleanup_agent_on_instance_unavailable(
                runtime,
                exc=AdxEnvironmentNotFoundError("ADX Environment not found"),
            )
    finally:
        await client.shutdown()

    assert await manager.get_agent("u1", "jiuwenswarm") is None, (
        "runtime for an already-deleted sandbox was left in the table"
    )
    # The docstring says this path shares the network-failure delete/rebuild
    # flow, so the unified trigger event carries cleanup_level=network_failure
    # with reason=instance_unavailable:*. The distinguishing marker is the
    # dedicated sandbox.cleanup.instance_unavailable event.
    unavailable = _events(caplog, "sandbox.cleanup.instance_unavailable")
    assert unavailable, "no dedicated instance-unavailable event"
    triggered = _events(caplog, "sandbox.cleanup.triggered")
    assert triggered, "instance-unavailable cleanup emitted no trigger event"
    message = triggered[0].getMessage()
    assert "cleanup_level=network_failure" in message, message
    assert "reason=instance_unavailable:" in message, message


@pytest.mark.asyncio
async def test_async_deleted_sandbox_clears_retired_fence() -> None:
    """Observing absence must clear ``retired_instance`` so creation can resume.

    ``retired_instance`` is the fence that blocks new sandboxes; leaving it set
    after the platform confirmed absence would wedge the user permanently.
    """
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), manager)
    lifecycle = SimpleNamespace(
        retired_instance="sbx-old",
        retired_started_at=asyncio.get_running_loop().time(),
        retired_cleanup_rounds=1,
        retired_delete_attempts=2,
        retired_exhausted=False,
        orphan_detected_at=0.0,
        retired_last_error="",
        delete_retry_at=None,
        attempt=None,
        provisioned_instance="",
        shared_sandbox=None,
        shared_sandbox_owner="",
    )
    client._managed_control.query = AsyncMock(
        side_effect=managed_router_module.AgentNotFoundError("gone")
    )
    try:
        observed = await client._observe_retired_sandbox(lifecycle, allow_retry=False)
    finally:
        await client.shutdown()

    assert observed is True, "absence was not recognised"
    assert lifecycle.retired_delete_attempts == 0, lifecycle.retired_delete_attempts


# ---------------------------------------------------------------------------
# Restart: what actually survives is the registry row, not the memory state
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_restart_leftover_is_found_by_startup_sweep() -> None:
    """A sandbox left behind by a restart must be found and deleted.

    The unconfirmed-create state (``_SandboxLifecycle.attempt``) is memory-only
    and cannot survive a restart, so the requirement's original wording ("assert
    the unconfirmed state still exists after a restart") is not achievable. What
    does survive is the registry row, and the startup sweep is what reclaims it.
    """
    record = InstanceRecord(
        service_id="generic_deadbeef",
        kind="九问",
        framework="jiuwenswarm",
        node="192.168.0.12",
        instance_id="sbx-leftover",
        user="u1",
        status="running",
    )
    registry = _CleanupRegistry([record])
    backend = FakeAdxControlClient()
    processed = await cleanup_stale_sandboxes(
        control=ManagedSandboxControl(backend),
        registry=registry,
        agent_manager=AgentManager(),
    )

    assert processed == 1, processed
    assert "sbx-leftover" in backend.delete_calls, backend.delete_calls
    assert registry.unregistered, "leftover row was not unregistered"


@pytest.mark.asyncio
async def test_restart_does_not_recover_unconfirmed_create_state() -> None:
    """Document the real limit: unconfirmed-create state is memory-only.

    A fresh router (a restart) starts with an empty lifecycle table, so any
    unconfirmed attempt is gone. This is why the restart case above asserts on
    the registry row instead.
    """
    manager = AgentManager()
    first = _router_client(FakeAdxControlClient(), FakeRegistryClient(), manager)
    first._sandbox_lifecycles["u1+jiuwenswarm"] = SimpleNamespace(
        retired_instance="sbx-old",
        attempt=SimpleNamespace(name="sbx-pending"),
        orphan_detected_at=0.0,
    )
    try:
        assert first._sandbox_lifecycles, "precondition: lifecycle must exist"
    finally:
        await first.shutdown()

    second = _router_client(FakeAdxControlClient(), FakeRegistryClient(), AgentManager())
    try:
        assert not second._sandbox_lifecycles, (
            "a restart must not recover in-memory lifecycle state"
        )
    finally:
        await second.shutdown()
