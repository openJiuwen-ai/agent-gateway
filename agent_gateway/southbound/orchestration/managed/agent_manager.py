# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from e2a.models import E2AEnvelope

from agent_gateway.extensions.agentos.agentos_router.backend import (
    AgentApiError,
    AgentCreateUncertainError,
    AgentFailedError,
    AgentGenerationMismatchError,
    AgentTimeoutError,
)
from agent_gateway.extensions.agentos.agentos_router.logutil import (
    format_agentos,
    log_agentos,
)
from agent_gateway.extensions.agentos.agentos_router.models import (
    AgentFailure,
    AgentInfo,
    AgentStatus,
    is_allowed_status_transition,
)
from agent_gateway.telemetry import current_request_trace, trace_operation
from agent_gateway.trace_context import current_trace_id

logger = logging.getLogger("agent_gateway.extensions.agentos.agentos_router.agent_manager")


AgentCreator = Callable[[AgentInfo], Awaitable[AgentInfo | None]]
AgentKey = tuple[str, ...]
BUILTIN_AGENT_TYPE = "jiuwenswarm"
OPENCLAW_AGENT_TYPE = "openclaw"
SUPPORTED_AGENT_KEY_FIELDS = frozenset({"user_id", "agent_type", "session_id"})
DEFAULT_AGENT_KEY_FIELDS = ("user_id", "agent_type")

AGENT_STATE_CHANGED_EVENT = "agent.state.changed"
AGENT_STATE_INVALID_TRANSITION_EVENT = "agent.state.invalid_transition"

# Closed vocabulary for delete/migration reasons. Keeping these as constants
# prevents dashboards from splitting one action into multiple spellings.
DELETE_REASON_EXPLICIT = "explicit_delete"
DELETE_REASON_IDLE = "idle_reaper"
DELETE_REASON_DISCONNECT = "disconnect_cleanup"
DELETE_REASON_NETWORK_FAILURE = "network_failure"
DELETE_REASON_INSTANCE_UNAVAILABLE = "instance_unavailable"
DELETE_REASON_CREATE_NOT_RUNNING = "create_not_running"
DELETE_REASON_WARMUP_FAILURE = "warmup_failure"
DELETE_REASON_FAILED_RECLAIM = "failed_reclaim"
DELETE_REASON_UNSPECIFIED = "delete"


def is_third_party_agent_type(agent_type: str) -> bool:
    """True when *agent_type* is not the builtin swarm type."""
    return str(agent_type or "").strip().lower() not in {"", BUILTIN_AGENT_TYPE}


def is_openclaw_agent_type(agent_type: str) -> bool:
    """True when *agent_type* is the openclaw type."""
    return str(agent_type or "").strip().lower() == OPENCLAW_AGENT_TYPE


def normalize_agent_key_fields(raw: Any = None) -> tuple[str, ...]:
    """Normalize configured agent key fields.

    Default is ``user_id + agent_type``. Supported fields:
    ``user_id``, ``agent_type``, ``session_id``. Both ``user_id`` and
    ``agent_type`` are always required.
    """

    if raw is None:
        fields = list(DEFAULT_AGENT_KEY_FIELDS)
    elif isinstance(raw, str):
        text = raw.strip().lower().replace("+", ",").replace("|", ",")
        fields = [part.strip() for part in text.split(",") if part.strip()]
    elif isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray)):
        fields = [str(part).strip().lower() for part in raw if str(part).strip()]
    else:
        raise ValueError(
            "agent_key_fields must be a string or list, "
            f"got {type(raw).__name__}"
        )

    if not fields:
        fields = list(DEFAULT_AGENT_KEY_FIELDS)

    unique: list[str] = []
    seen: set[str] = set()
    for name in fields:
        if name not in SUPPORTED_AGENT_KEY_FIELDS:
            raise ValueError(f"unsupported agent_key_field: {name}")
        if name not in seen:
            seen.add(name)
            unique.append(name)

    if "user_id" not in seen or "agent_type" not in seen:
        raise ValueError("agent_key_fields must include user_id and agent_type")
    return tuple(unique)


class AgentCreating(RuntimeError):
    """Another request is already creating this agent; caller should retry."""

    retry_after_seconds = 5


class AgentCreatingTimeout(TimeoutError):
    """Timed out while waiting for another request to create an Agent."""


class AgentDeleted(RuntimeError):
    """Agent was deleted while creation was in flight."""


class AgentCreateFailed(RuntimeError):
    """Previous create failed; automatic retry is disabled to avoid double create."""

    def __init__(self, message: str, *, failure: AgentFailure | None = None) -> None:
        super().__init__(message)
        self.failure = failure


class AgentPreCreateError(ValueError):
    """Creator failed before sandbox creation; discard the runtime placeholder."""


class AgentImageNotFound(AgentPreCreateError):
    """The requested image must be registered before creation can succeed."""

    code = "IMAGE_NOT_FOUND"

    def __init__(self, agent_type: str) -> None:
        self.message = f"No image registered for agent_type={agent_type}"
        # SSH and direct requests only forward the exception text.
        super().__init__(f"{self.code}: {self.message}")


class AgentInstanceLimitExceeded(AgentPreCreateError):
    """A new Agent key was rejected because the process instance limit is full."""


class AgentRebuildPending(ValueError):
    """Rebuild is still being reconciled by the router."""

    retry_after_seconds = 5

    def __init__(self, message: str, *, resume_same_attempt: bool = False) -> None:
        super().__init__(message)
        self.resume_same_attempt = resume_same_attempt


class AgentSandboxCleanupExhausted(AgentRebuildPending):
    """The retired sandbox could not be deleted within the cleanup budget."""

    retry_after_seconds = 60


class AgentCreateInterrupted(asyncio.CancelledError):
    """The router can resume creation from its retained lifecycle state."""


def _failure_message(exc: BaseException) -> str:
    text = exc.message if isinstance(exc, AgentImageNotFound) else str(exc)
    return (text.strip() or type(exc).__name__)[:1000]


def classify_failure(
    exc: BaseException,
    *,
    stage: str = "create",
    attempts: int = 1,
) -> AgentFailure:
    """Map a create failure to a stable category without changing its handling."""
    if isinstance(exc, AgentCreateFailed) and exc.failure is not None:
        return exc.failure

    status = getattr(exc, "status_code", None)
    name = type(exc).__name__
    retryable = False

    if isinstance(exc, AgentImageNotFound):
        code = exc.code
    elif isinstance(exc, AgentPreCreateError):
        code = "PRE_CREATE_FAILED"
        retryable = True
    elif isinstance(exc, (AgentCreateInterrupted, asyncio.CancelledError)):
        code = "CREATE_CANCELLED"
        retryable = True
    elif isinstance(exc, AgentCreateUncertainError):
        code = "SANDBOX_CREATE_UNCERTAIN"
        retryable = True
    elif isinstance(exc, AgentCreatingTimeout):
        code = "CREATE_TIMEOUT"
        retryable = True
    elif isinstance(exc, AgentTimeoutError):
        code = "PLATFORM_TIMEOUT"
        retryable = True
    elif isinstance(exc, AgentFailedError):
        code = "SANDBOX_START_FAILED"
        retryable = True
    elif isinstance(exc, AgentGenerationMismatchError):
        code = "GENERATION_MISMATCH"
        retryable = True
    elif isinstance(exc, AgentApiError):
        if status == 429:
            code = "PLATFORM_RATE_LIMITED"
            retryable = True
        elif status == 408 or (isinstance(status, int) and status >= 500):
            code = "PLATFORM_UNAVAILABLE"
            retryable = True
        elif isinstance(status, int) and 400 <= status < 500:
            code = "PLATFORM_REJECTED"
        else:
            code = "PLATFORM_ERROR"
    elif isinstance(exc, AgentDeleted):
        code = "AGENT_DELETED"
        retryable = True
    elif isinstance(exc, AgentCreateFailed):
        code = "CREATE_FAILED"
    elif "Registry" in name:
        code = "REGISTRY_UNAVAILABLE"
        retryable = True
    else:
        code = "UNKNOWN"

    return AgentFailure(
        code=code,
        message=_failure_message(exc),
        occurred_at=time.time(),
        attempts=max(1, int(attempts)),
        stage=stage,
        retryable=retryable,
    )


def format_failure(failure: AgentFailure, *, key_desc: str = "") -> str:
    prefix = f"AGENT_CREATE_FAILED[{failure.code}]"
    if key_desc:
        prefix = f"{prefix} {key_desc}:"
    flags = f"attempts={failure.attempts}, retryable={str(failure.retryable).lower()}"
    return f"{prefix} {failure.message} ({flags})"


@dataclass
class AgentRuntime:
    """In-process agent record: business info plus create-wait signaling."""

    info: AgentInfo
    key: AgentKey
    creating_event: asyncio.Event = field(default_factory=asyncio.Event)
    # Sandbox activity accounting: task_count is held for the whole lifetime
    # of a chat request / stream / SSH relay / web proxy; the idle clock only
    # starts once it drops back to zero.
    task_count: int = 0
    last_active_at: float = field(default_factory=time.time)
    rebuild_pending: str | None = None

    def touch(self) -> None:
        self.last_active_at = time.time()

    def is_ready(self) -> bool:
        return self.info.status is AgentStatus.READY

    def is_creating(self) -> bool:
        return self.info.status is AgentStatus.CREATING

    def is_failed(self) -> bool:
        return self.info.status is AgentStatus.FAILED

    def is_deleted(self) -> bool:
        return self.info.status is AgentStatus.DELETED

    def snapshot(self) -> AgentRuntime:
        """Return a detached runtime view for callers (info only)."""
        return AgentRuntime(
            info=self.info.copy(),
            key=self.key,
            task_count=self.task_count,
            last_active_at=self.last_active_at,
        )

    def attach_to_envelope(self, envelope: E2AEnvelope) -> None:
        # Only the resolved runtime is trusted. Incoming channel_context can be client-supplied.
        if current_request_trace() is not None:
            envelope._gateway_trace_target = (self.info.sandbox_id, self.info.agent_type)
        envelope.channel_context["agent_id"] = self.info.agent_id
        envelope.channel_context["agent_type"] = self.info.agent_type
        if self.info.sandbox_id:
            envelope.channel_context["sandbox_id"] = self.info.sandbox_id

    @staticmethod
    def apply_creator_result(created: AgentInfo | None, *, base: AgentInfo) -> AgentInfo:
        resolved = created.copy() if created is not None else base.copy()
        resolved.agent_id = base.agent_id
        resolved.user_id = base.user_id
        resolved.agent_type = base.agent_type
        resolved.status = AgentStatus.READY
        resolved.error = None
        resolved.failure = None
        resolved.updated_at = time.time()
        return resolved

    def _check_transition(
        self, target: AgentStatus, reason: str,
    ) -> AgentStatus:
        """Validate a transition; illegal ones are reported but not rejected."""
        previous = self.info.status
        if previous is target:
            return previous
        if not is_allowed_status_transition(previous, target):
            _log_state_event(
                self, previous, target, reason,
                event=AGENT_STATE_INVALID_TRANSITION_EVENT, level=logging.ERROR,
            )
        return previous

    def _commit_status_transition(self, target: AgentStatus, reason: str, next_info: AgentInfo) -> None:
        previous = self._check_transition(target, reason)
        next_info.status = target
        next_info.updated_at = time.time()
        self.info = next_info
        if previous is not target:
            _log_state_event(self, previous, target, reason, event=AGENT_STATE_CHANGED_EVENT, level=logging.INFO)
        self.creating_event.set()

    def mark_ready(
        self, resolved: AgentInfo, *, reason: str = "create_ok",
    ) -> None:
        ready = resolved.copy()
        ready.error = None
        ready.failure = None
        self._commit_status_transition(AgentStatus.READY, reason, ready)

    def mark_failed(
        self,
        exc: BaseException,
        *,
        reason: str = "create_failed",
        failure: AgentFailure | None = None,
    ) -> None:
        resolved_failure = failure or classify_failure(exc)
        failed = self.info.copy()
        failed.error = resolved_failure.message
        failed.failure = resolved_failure
        self._commit_status_transition(AgentStatus.FAILED, reason, failed)

    def mark_deleted(self, *, reason: str = DELETE_REASON_UNSPECIFIED) -> None:
        deleted = self.info.copy()
        deleted.error = "agent deleted"
        self._commit_status_transition(AgentStatus.DELETED, reason, deleted)

    async def wait_until_settled(self, timeout: float) -> None:
        await asyncio.wait_for(self.creating_event.wait(), timeout=timeout)

    @staticmethod
    def normalize_agent_type(raw: Any) -> str:
        """Normalize agent_type; any non-empty name is accepted (no allowlist).

        Registry ``name`` is case-sensitive and is kept as-is (strip only).
        Builtin ``jiuwenswarm`` stays case-insensitive and is canonicalized
        to lowercase so mixed-case chat/switch still reuse the same agent.
        """
        agent_type = str(raw or "").strip()
        if not agent_type or agent_type.lower() == BUILTIN_AGENT_TYPE:
            return BUILTIN_AGENT_TYPE
        return agent_type

    @staticmethod
    def normalize_session_id(raw: Any) -> str:
        session_id = str(raw or "").strip()
        if not session_id:
            raise ValueError("session_id is required by agent_key_fields")
        return session_id

    @staticmethod
    def normalize_key_value(field_name: str, raw: Any) -> str:
        if field_name == "user_id":
            value = str(raw or "").strip()
            if not value:
                raise ValueError("user_id is required")
            return value
        if field_name == "agent_type":
            return AgentRuntime.normalize_agent_type(raw)
        if field_name == "session_id":
            return AgentRuntime.normalize_session_id(raw)
        value = str(raw or "").strip()
        if not value:
            raise ValueError(f"{field_name} is required by agent_key_fields")
        return value

    @staticmethod
    def format_key(key: AgentKey, key_fields: Sequence[str]) -> str:
        parts = [
            f"{field_name}={value}"
            for field_name, value in zip(key_fields, key, strict=False)
        ]
        return " ".join(parts)

    @classmethod
    def build_key(
        cls,
        key_fields: Sequence[str],
        *,
        user_id: str,
        agent_type: str,
        key_values: Mapping[str, Any] | None = None,
    ) -> AgentKey:
        values: dict[str, Any] = {
            "user_id": user_id,
            "agent_type": agent_type,
            **dict(key_values or {}),
        }
        return tuple(
            cls.normalize_key_value(name, values.get(name)) for name in key_fields
        )

    @classmethod
    def for_key(
        cls,
        key: AgentKey,
        *,
        user_id: str,
        agent_type: str,
        metadata: dict[str, Any] | None = None,
    ) -> AgentRuntime:
        return cls(
            key=key,
            info=AgentInfo(
                user_id=user_id,
                agent_type=agent_type,
                metadata=dict(metadata or {}),
            ),
        )


def _state_event_attributes(
    runtime: AgentRuntime,
    previous: AgentStatus,
    target: AgentStatus,
    reason: str,
) -> dict[str, Any]:
    return {
        "from_status": previous.value,
        "to_status": target.value,
        "reason": reason,
        "agent_type": runtime.info.agent_type,
    }


def _log_state_event(
    runtime: AgentRuntime,
    previous: AgentStatus,
    target: AgentStatus,
    reason: str,
    *,
    event: str,
    level: int,
) -> None:
    """Record a structured state event in logs and the active trace.

    Observability is best-effort: a broken exporter must never break the
    lifecycle transition itself.
    """
    try:
        attrs = _state_event_attributes(runtime, previous, target, reason)
        operation = current_request_trace()
        if operation is not None:
            operation.event(event, attrs)
        log_agentos(
            logger,
            level,
            event,
            user_id=runtime.info.user_id,
            sandbox_id=str(runtime.info.sandbox_id or ""),
            **attrs,
        )
    except Exception:  # noqa: BLE001 - observability must never break lifecycle
        logger.debug("Unable to record agent state event %s", event, exc_info=True)


class AgentManager:
    """In-memory Agent store with configurable key fields and single-flight creation."""

    def __init__(
        self,
        *,
        creating_timeout_seconds: float = 60.0,
        key_fields: Sequence[str] | str | None = None,
    ) -> None:
        self._key_fields = normalize_agent_key_fields(key_fields)
        self._instance_limit_provider: Callable[[], int] | None = None
        self._runtimes: dict[AgentKey, AgentRuntime] = {}
        self._runtimes_lock = asyncio.Lock()
        self._creating_timeout_seconds = max(0.1, float(creating_timeout_seconds))
        # 用户连接计数：user_id → 当前活跃连接数
        self._user_connection_counts: dict[str, int] = {}

    def bind_instance_limit(self, provider: Callable[[], int]) -> None:
        """Bind the owning router's effective limit before serving requests."""
        self._instance_limit_provider = provider

    @property
    def key_fields(self) -> tuple[str, ...]:
        return self._key_fields

    @staticmethod
    def _failed_message(runtime: AgentRuntime, key_desc: str) -> str:
        failure = runtime.info.failure
        if failure is not None:
            return format_failure(failure, key_desc=key_desc)
        detail = str(runtime.info.error or "").strip() or "unknown error"
        return f"AGENT_CREATE_FAILED: {key_desc}: {detail}"

    # ── 用户连接计数 ──

    def increment_user_connections(self, user_id: str) -> None:
        """递增用户连接计数。"""
        uid = str(user_id or "").strip()
        self._user_connection_counts[uid] = self._user_connection_counts.get(uid, 0) + 1

    def decrement_user_connections(self, user_id: str) -> int:
        """递减用户连接计数，返回递减后的值（最小为 0）。"""
        uid = str(user_id or "").strip()
        count = self._user_connection_counts.get(uid, 0) - 1
        if count <= 0:
            self._user_connection_counts.pop(uid, None)
            return 0
        self._user_connection_counts[uid] = count
        return count

    def get_user_connection_count(self, user_id: str) -> int:
        """获取用户当前连接数。"""
        uid = str(user_id or "").strip()
        return self._user_connection_counts.get(uid, 0)

    def _make_key(
        self,
        user_id: str,
        agent_type: str,
        *,
        key_values: Mapping[str, Any] | None = None,
    ) -> AgentKey:
        return AgentRuntime.build_key(
            self._key_fields,
            user_id=user_id,
            agent_type=agent_type,
            key_values=key_values,
        )

    def _identity_from_key(self, key: AgentKey) -> tuple[str, str]:
        values = dict(zip(self._key_fields, key, strict=False))
        return values["user_id"], values["agent_type"]

    @staticmethod
    def _acquire_locked(runtime: AgentRuntime) -> None:
        """Increment task holding under ``_runtimes_lock``."""
        runtime.task_count += 1
        runtime.touch()

    def _get_matching_runtime_locked(self, key: AgentKey, expected_agent_id: str | None = None) -> AgentRuntime | None:
        """Return the runtime for ``key`` when it is the ``expected_agent_id`` generation; ``None`` matches any."""
        runtime = self._runtimes.get(key)
        if runtime is None:
            return None
        if expected_agent_id is not None and runtime.info.agent_id != expected_agent_id:
            return None
        return runtime

    async def get_or_create_agent(
        self,
        user_id: str,
        agent_type: str,
        *,
        key_values: Mapping[str, Any] | None = None,
        creator: AgentCreator | None = None,
        timeout_seconds: float | None = None,
        metadata: dict[str, Any] | None = None,
        trace_id: str | None = None,
        acquire: bool = False,
        wait: bool = True,
    ) -> AgentRuntime:
        """Get a READY Agent runtime or create one, waiting for in-flight creation.

        With ``acquire=True`` the stored runtime's ``task_count`` is
        incremented atomically before the snapshot is returned, so the idle
        reaper can never reclaim an agent between resolve and use. Callers
        must pair it with :meth:`release`.

        ``wait=False`` still single-flights create (only one owner), but
        non-owners raise :class:`AgentCreating` instead of blocking.
        """

        resolved_trace_id = str(trace_id or "").strip()
        if not resolved_trace_id:
            resolved_trace_id = current_trace_id()

        key = self._make_key(user_id, agent_type, key_values=key_values)
        key_user_id, key_agent_type = self._identity_from_key(key)
        wait_timeout = (
            self._creating_timeout_seconds
            if timeout_seconds is None
            else max(0.1, float(timeout_seconds))
        )
        key_desc = AgentRuntime.format_key(key, self._key_fields)
        session_id = str((key_values or {}).get("session_id") or (metadata or {}).get("session_id") or "")

        while True:
            owner = False
            async with self._runtimes_lock:
                existing = self._runtimes.get(key)
                if existing is not None and existing.is_ready():
                    operation = current_request_trace()
                    if operation is not None:
                        operation.event("agent.reused", {"instance_id": str(existing.info.sandbox_id or "")})
                    if acquire:
                        self._acquire_locked(existing)
                    else:
                        # Plain resolve (e.g. 3rdagent.switch) still counts as
                        # activity for the idle clock.
                        existing.touch()
                    return existing.snapshot()

                if existing is None:
                    limit_provider = self._instance_limit_provider
                    if limit_provider is not None:
                        limit = limit_provider()
                        count = len(self._runtimes)
                        if limit > 0 and count >= limit:
                            raise AgentInstanceLimitExceeded(
                                "AGENT_INSTANCE_LIMIT_REACHED: "
                                f"count={count}, limit={limit}"
                            )
                    create_metadata = dict(metadata or {})
                    if resolved_trace_id:
                        create_metadata["trace_id"] = resolved_trace_id
                    runtime = AgentRuntime.for_key(
                        key,
                        user_id=key_user_id,
                        agent_type=key_agent_type,
                        metadata=create_metadata,
                    )
                    self._runtimes[key] = runtime
                    operation = current_request_trace()
                    if operation is not None:
                        setattr(runtime, "_gateway_create_trace", operation)
                    owner = True
                else:
                    runtime = existing
                    if resolved_trace_id:
                        runtime.info.metadata.setdefault("trace_id", resolved_trace_id)
                    if runtime.is_failed():
                        # Do not reset_for_retry: a cancelled/failed create may
                        # still have provisioned a Environment sandbox; retrying
                        # here would spawn a second one.
                        raise AgentCreateFailed(
                            self._failed_message(runtime, key_desc),
                            failure=runtime.info.failure,
                        )
                    if not wait:
                        operation = current_request_trace()
                        if operation is not None:
                            operation.event("agent.create.shared", {"outcome": "creating"})
                        raise AgentCreating(f"AGENT_CREATING: {key_desc}")
                creator_base = runtime.info.copy()

            if owner:
                return await self._run_creator(
                    key,
                    creator_base,
                    creator,
                    owner_runtime=runtime,
                    acquire=acquire,
                )

            log_agentos(
                logger,
                logging.DEBUG,
                "sandbox.create.wait",
                user_id=key_user_id,
                session_id=session_id,
                agent_type=key_agent_type,
                key=key_desc,
            )
            try:
                owner_trace = getattr(runtime, "_gateway_create_trace", None)
                with trace_operation("gw.agent.create.wait", attributes={"agent_type": agent_type},
                                     links=[owner_trace] if owner_trace is not None else None) as operation:
                    await runtime.wait_until_settled(wait_timeout)
                    if operation is not None and runtime.info.sandbox_id:
                        operation.set_attribute("instance_id", runtime.info.sandbox_id)
                    if operation is not None and runtime.is_failed():
                        operation.record_outcome("failed", reason="creator_failed")
                    elif operation is not None and runtime.is_deleted():
                        operation.record_outcome("incomplete", reason="deleted")
                    elif operation is not None and runtime.rebuild_pending is not None:
                        operation.record_outcome("incomplete", reason="rebuild_pending")
                    elif operation is not None and runtime.is_creating():
                        # A discarded pre-create placeholder wakes waiters to retry, not to use an instance.
                        operation.record_outcome("incomplete", reason="precreate_retry")
            except asyncio.TimeoutError as exc:
                log_agentos(
                    logger,
                    logging.WARNING,
                    "sandbox.create.timeout",
                    user_id=key_user_id,
                    session_id=session_id,
                    agent_type=key_agent_type,
                    key=key_desc,
                )
                raise AgentCreatingTimeout(
                    f"AGENT_CREATING_TIMEOUT: {key_desc}"
                ) from exc
            if runtime.is_deleted():
                raise AgentDeleted(f"AGENT_DELETED: {key_desc}")
            if runtime.is_failed():
                raise AgentCreateFailed(
                    self._failed_message(runtime, key_desc),
                    failure=runtime.info.failure,
                )
            if runtime.rebuild_pending is not None:
                raise AgentRebuildPending(runtime.rebuild_pending)

    async def get_agent(
        self,
        user_id: str,
        agent_type: str,
        *,
        key_values: Mapping[str, Any] | None = None,
        acquire: bool = False,
    ) -> AgentRuntime | None:
        """Return a snapshot of an existing runtime, or ``None``.

        With ``acquire=True`` and a READY runtime, increment ``task_count``
        under the lock (same contract as :meth:`get_or_create_agent`) so the
        idle reaper cannot reclaim the sandbox between resolve and use.
        Callers must pair it with :meth:`release`.
        """
        key = self._make_key(user_id, agent_type, key_values=key_values)
        async with self._runtimes_lock:
            runtime = self._runtimes.get(key)
            if runtime is None:
                return None
            if acquire and runtime.is_ready():
                self._acquire_locked(runtime)
            return runtime.snapshot()

    async def wait_for_creation(
        self, user_id: str, agent_type: str, *, expected_agent_id: str,
        key_values: Mapping[str, Any] | None = None,
    ) -> bool:
        """Wait for this exact creation to settle before explicit deletion."""
        key = self._make_key(user_id, agent_type, key_values=key_values)
        async with self._runtimes_lock:
            runtime = self._runtimes.get(key)
            if runtime is None or runtime.info.agent_id != expected_agent_id:
                return False
            if not runtime.is_creating():
                return True
            event = runtime.creating_event
        try:
            await asyncio.wait_for(
                event.wait(), timeout=self._creating_timeout_seconds,
            )
        except TimeoutError:
            return False
        return True

    async def delete_agent(
        self,
        user_id: str,
        agent_type: str,
        *,
        key_values: Mapping[str, Any] | None = None,
        reason: str = DELETE_REASON_EXPLICIT,
    ) -> None:
        await self.pop_agent(
            user_id, agent_type, key_values=key_values, reason=reason,
        )

    async def is_current(self, runtime: AgentRuntime) -> bool:
        """Check that a snapshot still identifies the READY runtime for its key."""
        async with self._runtimes_lock:
            current = self._runtimes.get(runtime.key)
            return bool(
                current is not None
                and current.is_ready()
                and current.info.agent_id == runtime.info.agent_id
            )

    def _shared_sandbox_runtimes_locked(
        self, key: AgentKey, runtime: AgentRuntime, include_shared_sandbox: bool,
    ) -> list[tuple[AgentKey, AgentRuntime]]:
        sandbox_id = runtime.info.sandbox_id
        if not include_shared_sandbox or not sandbox_id or "session_id" not in self._key_fields:
            return [(key, runtime)]
        return [
            (other_key, other)
            for other_key, other in self._runtimes.items()
            if other.info.sandbox_id == sandbox_id
        ]

    async def pop_agent(
        self,
        user_id: str,
        agent_type: str,
        *,
        key_values: Mapping[str, Any] | None = None,
        expected_agent_id: str | None = None,
        include_shared_sandbox: bool = False,
        reason: str = DELETE_REASON_EXPLICIT,
    ) -> AgentRuntime | None:
        """Detach and return a deleted snapshot if the generation still matches."""
        key = self._make_key(user_id, agent_type, key_values=key_values)
        async with self._runtimes_lock:
            runtime = self._get_matching_runtime_locked(key, expected_agent_id)
            if runtime is None:
                return None
            for other_key, other in self._shared_sandbox_runtimes_locked(
                key, runtime, include_shared_sandbox,
            ):
                self._runtimes.pop(other_key)
                other.mark_deleted(reason=reason)
            return runtime.snapshot()

    async def discard_failed(self, user_id: str, agent_type: str, *, expected_agent_id: str) -> None:
        """Detach only this failed generation, retaining its result for waiters."""
        key = self._make_key(user_id, agent_type)
        async with self._runtimes_lock:
            runtime = self._runtimes.get(key)
            if (runtime is not None and runtime.is_failed()
                    and runtime.info.agent_id == expected_agent_id):
                self._runtimes.pop(key)

    async def release(
        self, key: AgentKey, *, expected_agent_id: str | None = None
    ) -> None:
        """Drop one task holding acquired via ``get_or_create_agent`` / ``get_agent``.

        No-op when the runtime is already gone (e.g. explicitly deleted).
        """
        async with self._runtimes_lock:
            runtime = self._get_matching_runtime_locked(key, expected_agent_id)
            if runtime is None:
                return
            runtime.task_count = max(0, runtime.task_count - 1)
            runtime.touch()

    async def pop_if_idle(
        self,
        key: AgentKey,
        idle_timeout_seconds: float,
        *,
        expected_agent_id: str | None = None,
        include_shared_sandbox: bool = False,
        reason: str = DELETE_REASON_IDLE,
    ) -> AgentRuntime | None:
        """Atomically remove a READY runtime idle beyond the timeout.

        Returns a detached snapshot (status DELETED) when reclaimed so the
        caller can release the underlying sandbox, or ``None`` when the
        runtime is missing, replaced, still held (``task_count > 0``), not
        READY, or not idle long enough.
        """
        timeout = float(idle_timeout_seconds)
        if timeout <= 0:
            return None
        async with self._runtimes_lock:
            runtime = self._get_matching_runtime_locked(key, expected_agent_id)
            if runtime is None:
                return None
            if include_shared_sandbox and "session_id" in self._key_fields:
                user_index = self._key_fields.index("user_id")
                type_index = self._key_fields.index("agent_type")
                if any(
                    other_key != key
                    and other_key[user_index] == key[user_index]
                    and other_key[type_index] == key[type_index]
                    and other.is_creating()
                    for other_key, other in self._runtimes.items()
                ):
                    return None
            candidates = self._shared_sandbox_runtimes_locked(
                key, runtime, include_shared_sandbox,
            )
            now = time.time()
            if any(
                not other.is_ready() or other.task_count > 0
                or now - other.last_active_at < timeout
                for _, other in candidates
            ):
                return None
            for other_key, other in candidates:
                self._runtimes.pop(other_key)
                other.mark_deleted(reason=reason)
            return runtime.snapshot()

    async def list_keys(self) -> list[AgentKey]:
        async with self._runtimes_lock:
            return list(self._runtimes.keys())

    async def list_all_agents(self) -> list[AgentRuntime]:
        async with self._runtimes_lock:
            return [runtime.snapshot() for runtime in self._runtimes.values()]

    async def list_user_agents(self, user_id: str) -> list[AgentRuntime]:
        normalized_user_id = str(user_id or "").strip()
        async with self._runtimes_lock:
            return [
                runtime.snapshot()
                for runtime in self._runtimes.values()
                if runtime.info.user_id == normalized_user_id
            ]

    async def list_failed_agents(
        self, stale_after_seconds: float,
    ) -> list[AgentRuntime]:
        """Return FAILED runtimes that are unheld and older than the threshold."""
        threshold = max(0.0, float(stale_after_seconds))
        async with self._runtimes_lock:
            now = time.time()
            return [
                runtime.snapshot()
                for runtime in self._runtimes.values()
                if runtime.is_failed()
                and runtime.task_count == 0
                and now - float(runtime.info.updated_at or 0.0) >= threshold
            ]

    async def pop_failed_if_expired(
        self,
        key: AgentKey,
        stale_after_seconds: float,
        *,
        expected_agent_id: str | None = None,
        reason: str = DELETE_REASON_FAILED_RECLAIM,
    ) -> AgentRuntime | None:
        """Atomically remove a stale FAILED runtime and mark it DELETED."""
        threshold = max(0.0, float(stale_after_seconds))
        async with self._runtimes_lock:
            runtime = self._get_matching_runtime_locked(key, expected_agent_id)
            if runtime is None or not runtime.is_failed():
                return None
            if runtime.task_count > 0:
                return None
            if time.time() - float(runtime.info.updated_at or 0.0) < threshold:
                return None
            self._runtimes.pop(key)
            runtime.mark_deleted(reason=reason)
            return runtime.snapshot()

    async def _mark_creator_failed(
        self,
        key: AgentKey,
        exc: BaseException,
        *,
        owner_runtime: AgentRuntime,
        failure: AgentFailure | None = None,
    ) -> None:
        resolved_failure = failure or classify_failure(exc)
        async with self._runtimes_lock:
            if self._runtimes.get(key) is not owner_runtime:
                return
            reason = (
                "creator_cancelled"
                if isinstance(exc, asyncio.CancelledError)
                else "create_failed"
            )
            owner_runtime.mark_failed(
                exc, reason=reason, failure=resolved_failure,
            )
        session_id = str(owner_runtime.info.metadata.get("session_id") or "")
        sandbox_id = str(owner_runtime.info.sandbox_id or "")
        fields = {
            "user_id": owner_runtime.info.user_id,
            "session_id": session_id,
            "sandbox_id": sandbox_id,
            "agent_type": owner_runtime.info.agent_type,
            "error": type(exc).__name__,
            "failure_code": resolved_failure.code,
            "attempts": resolved_failure.attempts,
            "retryable": str(resolved_failure.retryable).lower(),
            "key": AgentRuntime.format_key(key, self._key_fields),
        }
        if isinstance(exc, asyncio.CancelledError):
            log_agentos(logger, logging.WARNING, "sandbox.create.fail", **fields)
            return
        logger.exception(
            format_agentos("sandbox.create.fail", **fields),
            extra={k: v for k, v in (("session_id", session_id), ("sandbox_id", sandbox_id)) if v},
        )

    async def _discard_precreate_failure(
        self,
        key: AgentKey,
        *,
        owner_runtime: AgentRuntime,
        rebuild_pending: str | None = None,
    ) -> None:
        """Allow a later request to resume without repeating this request in waiters."""
        async with self._runtimes_lock:
            if self._runtimes.get(key) is not owner_runtime:
                return
            self._runtimes.pop(key, None)
            owner_runtime.rebuild_pending = rebuild_pending
            owner_runtime.creating_event.set()

    async def _run_creator(
        self,
        key: AgentKey,
        agent: AgentInfo,
        creator: AgentCreator | None,
        *,
        owner_runtime: AgentRuntime,
        acquire: bool = False,
    ) -> AgentRuntime:
        key_desc = AgentRuntime.format_key(key, self._key_fields)
        session_id = str(agent.metadata.get("session_id") or "")
        log_agentos(
            logger,
            logging.INFO,
            "sandbox.create.start",
            user_id=agent.user_id,
            session_id=session_id,
            agent_type=agent.agent_type,
            key=key_desc,
        )
        try:
            created = await creator(agent.copy()) if creator is not None else agent
            resolved = AgentRuntime.apply_creator_result(created, base=agent)
            async with self._runtimes_lock:
                if self._runtimes.get(key) is not owner_runtime:
                    raise AgentDeleted(f"AGENT_DELETED: {key_desc}")
                owner_runtime.mark_ready(resolved)
                if acquire:
                    self._acquire_locked(owner_runtime)
                return owner_runtime.snapshot()
        except AgentCreateInterrupted:
            await self._discard_precreate_failure(
                key, owner_runtime=owner_runtime,
                rebuild_pending="AGENT_REBUILD_PENDING: creation was interrupted",
            )
            raise
        except asyncio.CancelledError as exc:
            await self._mark_creator_failed(
                key,
                exc,
                owner_runtime=owner_runtime,
                failure=classify_failure(exc),
            )
            raise
        except AgentDeleted:
            raise
        except (AgentPreCreateError, AgentRebuildPending) as exc:
            await self._discard_precreate_failure(
                key, owner_runtime=owner_runtime,
                rebuild_pending=str(exc) if isinstance(exc, AgentRebuildPending) else None,
            )
            raise
        except Exception as exc:
            failure = classify_failure(exc)
            await self._mark_creator_failed(
                key,
                exc,
                owner_runtime=owner_runtime,
                failure=failure,
            )
            raise AgentCreateFailed(
                format_failure(failure, key_desc=key_desc),
                failure=failure,
            ) from exc
        finally:
            if hasattr(owner_runtime, "_gateway_create_trace"):
                delattr(owner_runtime, "_gateway_create_trace")
