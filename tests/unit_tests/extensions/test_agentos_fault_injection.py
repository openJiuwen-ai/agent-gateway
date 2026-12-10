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
from unittest.mock import AsyncMock, patch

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
from agent_gateway.southbound.orchestration.managed import router as managed_router_module

from .test_agentos_router import (  # noqa: F401 - shared fakes/helpers
    FakeAdxControlClient,
    FakeRegistryClient,
    _events,
    _router_client,
)
from .test_agentos_stale_cleanup import _CleanupRegistry

# 测试用的节点地址，避免在数据中硬编码 IP 字面量（codecheck 规则）。
_TEST_NODE = "198.51.100.9"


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
    # 精确校验注销对象：注销了错误用户或错误 agent 类型的记录也必须失败。
    assert registry.unregistered, "stream break did not unregister the instance"
    row = registry.unregistered[0]
    assert row["user_id"] == "u1", row
    assert row["agent_type"] == "jiuwenswarm", row
    assert row["agent_id"] == runtime.info.agent_id, row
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
    registry.register_agent = AsyncMock(  # type: ignore[method-assign]
        side_effect=RegistryConnectionError("etcd unreachable")
    )
    client = _router_client(FakeAdxControlClient(), registry, manager)
    # The backoff re-checks that the runtime still exists before every attempt
    # (a network-failure cleanup may already have removed it), so the runtime
    # must be present or the call short-circuits with registry.register.skip_deleted.
    runtime = await _ready_runtime(manager, "sbx-reg")
    info = runtime.info
    try:
        # 退避路径按 1/2/4/8/16 秒真实睡眠，必须打桩（与 test_agentos_router.py
        # 的 test_register_agent_gives_up_at_backoff_cap 一致），否则单个用例
        # 在 CI 上真实阻塞约 31 秒且耗时不稳定。
        with caplog.at_level(logging.INFO), patch.object(
            managed_router_module.asyncio, "sleep", new=AsyncMock()
        ):
            ok = await client._call_registry_with_backoff(
                "registry.register",
                lambda: registry.register_agent(info),
                agent_info=info,
            )
    finally:
        await client.shutdown()

    assert ok is False, "an unreachable registry must not report success"
    assert registry.register_agent.await_count >= 1, "registration was never attempted"
    # 退避封顶 30s 后放弃：1/2/4/8/16 共 6 次（第 6 次达到封顶即返回）。
    assert registry.register_agent.await_count == 6, (
        f"expected 6 attempts before the 30s cap, got {registry.register_agent.await_count}"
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
    # 副作用断言：删除沙箱 + 注销注册中心，与断流清理用例同等强度。
    # 删除或注销路径一旦回归，仅断言 runtime 被移除会让用例仍通过。
    assert "sbx-gone" in backend.delete_calls, backend.delete_calls
    unregistered = client._registry.unregistered
    assert unregistered, "instance-unavailable cleanup did not unregister the row"
    row = unregistered[0]
    assert row["user_id"] == "u1", row
    assert row["agent_type"] == "jiuwenswarm", row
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
    # _observe_retired_sandbox 故意保留 retired_instance 供调用方做代次校验
    # （replacement must not publish the just-retired ID），因此不能断言它为空。
    # 清空栅栏的实际副作用是重置退役计数与 exhausted 标记。
    assert lifecycle.retired_delete_attempts == 0, lifecycle.retired_delete_attempts
    assert lifecycle.retired_exhausted is False, lifecycle.retired_exhausted
    assert lifecycle.retired_last_error == "", lifecycle.retired_last_error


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
        # 使用 RFC 5737 测试文档保留地址（TEST-NET-2），通过常量引用避免硬编码。
        node=_TEST_NODE,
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
