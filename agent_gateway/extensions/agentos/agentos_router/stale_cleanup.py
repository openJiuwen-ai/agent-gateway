# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Startup clean-slate: list registry instances and destroy leftover sandboxes.

Gateway memory is empty after restart. Environment sandboxes and registry rows
from the previous process are still there. This module lists every instance
from the registry and, asynchronously, deletes the Environment sandbox (by
``instance_id``) then unregisters the row.

Live runtimes created after connect are skipped so a concurrent first request
cannot have its new sandbox reaped by the startup pass. Local live snapshots
are a same-process fast path only: a sibling worker's upsert is invisible to
this ``AgentManager``, and an upsert can still land during the DELETE HTTP
round-trip after the re-read. Unregister is therefore a registry CAS on the
deleted ``instance_id``, not an unconditional ``service_id`` delete.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from typing import NamedTuple

from agent_gateway.extensions.agentos.agentos_router.logutil import log_agentos
from agent_gateway.extensions.agentos.agentos_router.registry_client import (
    InstanceRecord,
    RegistryClient,
    RegistryNotFoundError,
    instance_service_id,
)
from agent_gateway.southbound.control.managed import ManagedSandboxControl
from agent_gateway.southbound.orchestration.managed.agent_manager import AgentManager
from agent_gateway.telemetry import bind_cleanup_trace, get_cleanup_result, record_cleanup_result, trace_operation

logger = logging.getLogger(__name__)

_FRONTEND_DELETE_OP = "frontend.delete"
_REGISTRY_UNREGISTER_OP = "registry.unregister"


class _DeleteStageResult(NamedTuple):
    """Outcome of the sandbox deletion stage for one stale registry record."""

    should_continue: bool
    sandbox_is_live: bool


def _cleanup_exception_outcome(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        return "timeout"
    return "failed"


def _log_cleanup_event(level: int, event: str, record: InstanceRecord, *, service_id: str, instance_id: str) -> None:
    log_agentos(
        logger,
        level,
        event,
        service_id=service_id,
        user_id=record.user,
        agent_type=record.framework,
        sandbox_id=instance_id,
        instance=instance_id,
    )


def _log_startup_trigger(*, processed: int, records: int, error: str = "") -> None:
    fields: dict[str, object] = {"cleanup_level": "startup", "processed": processed, "records": records}
    if error:
        fields["error"] = error
    log_agentos(logger, logging.INFO, "sandbox.cleanup.triggered", **fields)


async def cleanup_stale_sandboxes(
    *,
    control: ManagedSandboxControl,
    registry: RegistryClient,
    agent_manager: AgentManager,
    is_closed: Callable[[], bool] | None = None,
    sandbox_guard: (
        Callable[
            [InstanceRecord],
            AbstractAsyncContextManager[Callable[[], Awaitable[bool]] | None],
        ]
        | None
    ) = None,
) -> int:
    """List registry instances and best-effort destroy each leftover sandbox.

    Returns the number of records processed (attempted). Errors are logged and
    do not abort the remaining entries.
    """
    if not registry.enabled:
        return 0
    try:
        records = await registry.list_instances(include_unhealthy=True)
    except Exception:  # noqa: BLE001 - startup must not fail closed
        logger.exception("[AgentOS] sandbox.cleanup.list.fail")
        # Registry unreachable at startup is the main failure source; stay silent
        # here and the startup level would read 0, breaking the three-level
        # comparison. Report the pass with processed=0 and an explicit error.
        _log_startup_trigger(processed=0, records=0, error="list_instances_failed")
        return 0

    log_agentos(
        logger,
        logging.INFO,
        "sandbox.cleanup.startup",
        count=len(records),
    )
    processed = 0
    for record in records:
        if is_closed is not None and is_closed():
            break
        try:
            guard = sandbox_guard(record) if sandbox_guard is not None else nullcontext(None)
            async with guard as retire:
                await _cleanup_one(
                    record,
                    control=control,
                    registry=registry,
                    agent_manager=agent_manager,
                    retire=retire,
                )
        except Exception:  # noqa: BLE001 - one bad row must not abort the rest
            logger.exception(
                "[AgentOS] sandbox.cleanup.record.fail service_id=%s",
                record.service_id,
            )
        processed += 1
    # Unified cleanup trigger event, so the three cleanup levels can be compared
    # with a single grep. ``sandbox.cleanup.startup`` above is kept for
    # backward compatibility.
    _log_startup_trigger(processed=processed, records=len(records))
    return processed


async def _cleanup_one(
    record: InstanceRecord,
    *,
    control: ManagedSandboxControl,
    registry: RegistryClient,
    agent_manager: AgentManager,
    retire: Callable[[], Awaitable[bool]] | None = None,
) -> None:
    with (
        trace_operation(
            "gw.agent.sweep",
            root=True,
            attributes={
                "source": "startup.sweep",
                "instance_id": str(record.instance_id or ""),
                "service_id": str(record.service_id or ""),
                "user_id": record.user,
                "agent_type": record.framework,
            },
        ) as operation,
        bind_cleanup_trace(operation),
    ):
        await _cleanup_one_impl(record, control=control, registry=registry, agent_manager=agent_manager, retire=retire)


async def _delete_stale_sandbox_stage(
    record: InstanceRecord,
    *,
    control: ManagedSandboxControl,
    live_sandboxes: set[str],
    instance_id: str,
    service_id: str,
    retire: Callable[[], Awaitable[bool]] | None,
) -> _DeleteStageResult:
    """Execute the sandbox deletion stage and report whether the unregister stage may continue."""
    if instance_id and instance_id not in live_sandboxes:
        try:
            if retire is None:
                await control.delete(instance_id)
            elif not await retire():
                record_cleanup_result(_FRONTEND_DELETE_OP, "skipped", reason="lifecycle_in_progress")
                record_cleanup_result(_REGISTRY_UNREGISTER_OP, "skipped", reason="lifecycle_in_progress")
                return _DeleteStageResult(should_continue=False, sandbox_is_live=False)
            if get_cleanup_result(_FRONTEND_DELETE_OP) is None:
                record_cleanup_result(_FRONTEND_DELETE_OP, "incomplete", reason="delete_result_unconfirmed")
            _log_cleanup_event(
                logging.INFO,
                "sandbox.cleanup.delete.ok",
                record,
                service_id=service_id,
                instance_id=instance_id,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort per record
            record_cleanup_result(_FRONTEND_DELETE_OP, _cleanup_exception_outcome(exc), reason=type(exc).__name__)
            logger.exception(
                "[AgentOS] sandbox.cleanup.delete.fail sandbox_id=%s service_id=%s",
                instance_id,
                service_id,
            )
        return _DeleteStageResult(should_continue=True, sandbox_is_live=False)

    if not instance_id:
        record_cleanup_result(_FRONTEND_DELETE_OP, "skipped", reason="instance_id_missing")
        logger.warning(
            "[AgentOS] sandbox.cleanup.skip_no_instance_id "
            "service_id=%s user=%s framework=%s",
            service_id,
            record.user,
            record.framework,
        )
        return _DeleteStageResult(should_continue=True, sandbox_is_live=False)

    record_cleanup_result(_FRONTEND_DELETE_OP, "skipped", reason="live_instance")
    return _DeleteStageResult(should_continue=True, sandbox_is_live=True)


async def _should_unregister_service(
    record: InstanceRecord,
    *,
    agent_manager: AgentManager,
    service_id: str,
    instance_id: str,
    sandbox_is_live: bool,
) -> bool:
    if not service_id:
        record_cleanup_result(_REGISTRY_UNREGISTER_OP, "skipped", reason="service_id_missing")
        return False
    # Same-process fast path: skip DELETE when this Gateway already has a
    # live runtime for the service. Do not treat this as the correctness
    # check — multi-worker upserts never appear here (RELPROC-004).
    live_service_ids = await _refresh_live_service_ids(agent_manager)
    if live_service_ids is not None:
        if service_id in live_service_ids:
            record_cleanup_result(_REGISTRY_UNREGISTER_OP, "skipped", reason="live_runtime")
            _log_cleanup_event(
                logging.INFO,
                "sandbox.cleanup.unregister.skip_live",
                record,
                service_id=service_id,
                instance_id=instance_id,
            )
            return False
        return True

    if sandbox_is_live:
        record_cleanup_result(_REGISTRY_UNREGISTER_OP, "skipped", reason="live_check_failed")
        # Live sandbox is still in memory; do not wipe its registry row just
        # because the follow-up service-id snapshot failed.
        _log_cleanup_event(
            logging.WARNING,
            "sandbox.cleanup.unregister.skip_live_check_fail",
            record,
            service_id=service_id,
            instance_id=instance_id,
        )
        return False

    # Sandbox was treated as stale (deleted or missing id). Skipping
    # unregister would leave a row pointing at a gone instance. Fall
    # through to CAS unregister; a concurrent upsert of a new
    # instance_id is rejected by the registry instead of wiping the row.
    _log_cleanup_event(
        logging.WARNING,
        "sandbox.cleanup.unregister.live_check_fail",
        record,
        service_id=service_id,
        instance_id=instance_id,
    )
    return True


async def _unregister_stale_service_stage(
    record: InstanceRecord,
    *,
    registry: RegistryClient,
    service_id: str,
    instance_id: str,
) -> None:
    try:
        # Identity CAS: delete only if the row still points at the instance
        # this pass cleaned. Covers DELETE-round-trip and other workers.
        result = await registry.unregister_instance(
            service_id,
            expected_instance_id=instance_id,
        )
    except RegistryNotFoundError:
        record_cleanup_result(_REGISTRY_UNREGISTER_OP, "skipped", reason="already_absent")
        return
    except Exception as exc:  # noqa: BLE001 - best-effort per record
        record_cleanup_result(_REGISTRY_UNREGISTER_OP, _cleanup_exception_outcome(exc), reason=type(exc).__name__)
        logger.exception(
            "[AgentOS] sandbox.cleanup.unregister.fail service_id=%s",
            service_id,
        )
        return

    if get_cleanup_result(_REGISTRY_UNREGISTER_OP) is None:
        if result.get("deleted") is False:
            record_cleanup_result(_REGISTRY_UNREGISTER_OP, "skipped", reason=result.get("reason") or "already_absent")
        elif result.get("deleted") is True:
            record_cleanup_result(_REGISTRY_UNREGISTER_OP, "success")
        else:
            record_cleanup_result(_REGISTRY_UNREGISTER_OP, "incomplete", reason="unregister_result_unconfirmed")
    if result.get("reason") == "instance_id_mismatch":
        _log_cleanup_event(
            logging.INFO,
            "sandbox.cleanup.unregister.skip_cas",
            record,
            service_id=service_id,
            instance_id=instance_id,
        )


async def _cleanup_one_impl(
    record: InstanceRecord,
    *,
    control: ManagedSandboxControl,
    registry: RegistryClient,
    agent_manager: AgentManager,
    retire: Callable[[], Awaitable[bool]] | None = None,
) -> None:
    live_sandboxes = await _live_sandbox_ids(agent_manager)
    instance_id = str(record.instance_id or "").strip()
    service_id = str(record.service_id or "").strip()

    stage = await _delete_stale_sandbox_stage(
        record,
        control=control,
        live_sandboxes=live_sandboxes,
        instance_id=instance_id,
        service_id=service_id,
        retire=retire,
    )
    if not stage.should_continue:
        return
    if not await _should_unregister_service(
        record,
        agent_manager=agent_manager,
        service_id=service_id,
        instance_id=instance_id,
        sandbox_is_live=stage.sandbox_is_live,
    ):
        return
    await _unregister_stale_service_stage(record, registry=registry, service_id=service_id, instance_id=instance_id)


async def _live_sandbox_ids(agent_manager: AgentManager) -> set[str]:
    sandboxes: set[str] = set()
    for runtime in await agent_manager.list_all_agents():
        sandbox_id = str(runtime.info.sandbox_id or "").strip()
        if sandbox_id:
            sandboxes.add(sandbox_id)
    return sandboxes


async def _live_service_ids(agent_manager: AgentManager) -> set[str]:
    service_ids: set[str] = set()
    for runtime in await agent_manager.list_all_agents():
        user = str(runtime.info.user_id or "").strip()
        framework = str(runtime.info.agent_type or "").strip()
        if user and framework:
            service_ids.add(instance_service_id(user, framework))
    return service_ids


async def _refresh_live_service_ids(agent_manager: AgentManager) -> set[str] | None:
    """Re-read live service ids after delete. None means both attempts failed."""
    for attempt in (1, 2):
        try:
            return await _live_service_ids(agent_manager)
        except Exception:  # noqa: BLE001 - caller chooses unregister fallback
            logger.exception(
                "[AgentOS] sandbox.cleanup.live_service_ids.fail attempt=%s",
                attempt,
            )
    return None
