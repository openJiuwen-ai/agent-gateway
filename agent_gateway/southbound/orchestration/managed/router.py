# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

from __future__ import annotations

import asyncio
import contextvars
from dataclasses import dataclass, field
import logging
import random
import re
import shlex
import stat
import time
import uuid
import urllib.parse
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing, asynccontextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Coroutine
from uuid import UUID

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope
from e2a.message import ReqMethod

from agent_gateway.channel_manager.base import ChannelType
from agent_gateway.common.retry import jittered_delay
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.channel_manager.web.channel_sync import (
    merge_channel_snapshots,
    select_channel_snapshot,
)
from agent_gateway.southbound.client import SouthboundAgentClient
from agent_gateway.southbound.orchestration.managed.agent_manager import (
    BUILTIN_AGENT_TYPE,
    AgentCreateInterrupted,
    AgentCreateFailed,
    AgentCreatingTimeout,
    AgentDeleted,
    AgentFailure,
    AgentImageNotFound,
    AgentManager,
    AgentPreCreateError,
    AgentRebuildPending,
    AgentRuntime,
    AgentSandboxCleanupExhausted,
    classify_failure,
    format_failure,
    DELETE_REASON_CREATE_NOT_RUNNING,
    DELETE_REASON_DISCONNECT,
    DELETE_REASON_EXPLICIT,
    DELETE_REASON_IDLE,
    DELETE_REASON_INSTANCE_UNAVAILABLE,
    DELETE_REASON_NETWORK_FAILURE,
    is_third_party_agent_type,
)
from agent_gateway.extensions.agentos.agentos_router.agentos_authenticator import (
    AgentOSAuthenticator,
)
from agent_gateway.extensions.agentos.agentos_router.config import (
    DEFAULT_AGENT_WORKSPACE_ROOT,
    TOOL_SANDBOX_CPU_ENV,
    TOOL_SANDBOX_IDLE_TIMEOUT_ENV,
    TOOL_SANDBOX_MEMORY_ENV,
    SshChannelEndpoint,
    read_mapping_path,
    read_optional_float,
    read_optional_int,
)
from agent_gateway.extensions.agentos.agentos_router.logutil import (
    agentos_extra,
    format_agentos,
    log_agentos,
)
from agent_gateway.extensions.agentos.agentos_router.models import (
    AgentInfo,
    AgentStatus,
    ImageInfo,
)
from agent_gateway.extensions.agentos.agentos_router.registry_client import (
    InstanceRecord,
    RegistryClient,
    RegistryConflictError,
    RegistryConnectionError,
    RegistryError,
    RegistryNotFoundError,
    RegistryValidationError,
    cmd_for_access_mode,
    compute_backoff_delay,
    http_web_port_from_access_mode,
    instance_service_id,
    parse_access_mode,
)
from agent_gateway.extensions.agentos.agentos_router.ssh_relay import (
    DEFAULT_CLIENT_KEYS_DIR,
    DEFAULT_SSH_PORT,
    SshSouthConnectError,
    SshRelay,
    _is_ssh_connect_retryable,
    resolve_client_keys_dir,
)
from agent_gateway.extensions.agentos.agentos_router.stale_cleanup import (
    cleanup_stale_sandboxes,
)
from agent_gateway.extensions.agentos.registry_watcher.decode import (
    web_svc_port as _web_svc_port,
)
from agent_gateway.extensions.agentos.agentos_router.iam_token_authenticator import (
    IamTokenAuthenticator,
)
from agent_gateway.extensions.auth.credential_authenticator import AuthResult
from agent_gateway.extensions.auth.gate import GateEntry, GateRequest, UnifiedGate
from agent_gateway.extensions.auth.ssh_key_issuer import SshKeyIssuer
from agent_gateway.extensions.agentos.agentos_router.backend import (
    AGENT_GENERATION_ENV,
    DEFAULT_RUNTIME_PROBE_SETTINGS,
    DEFAULT_THIRD_AGENT_PROBE_SETTINGS,
    AgentFileDownloadChunk,
    AgentRuntimeSpec,
    RuntimeProbeSettings,
    SandboxInfo,
    AgentApiError,
    AgentFileError,
    AgentCreateUncertainError,
    AgentDeleteRejectedError,
    AgentFailedError,
    AgentGenerationMismatchError,
    AgentNotFoundError,
    AgentNotVisibleError,
    AgentRequestNotSentError,
    AgentTimeoutError,
    bind_southbound_trace_id,
    deterministic_agent_instance_id,
    extract_trace_id,
)
from agent_gateway.routing.agent_client import WebSocketAgentServerClient
from agent_gateway.southbound.control.managed import ManagedSandboxControl, SandboxCreateRequest
from agent_gateway.southbound.data.managed_websocket import ManagedWebSocketPool
from agent_gateway.telemetry import (
    TraceOperation, bind_request_trace, current_request_trace, current_trace_env,
    start_gateway_trace, trace_operation, unsampled_background_trace, bind_cleanup_trace, current_cleanup_trace,
    get_cleanup_result, record_cleanup_result,
)
from agent_gateway.trace_context import current_trace_id
from agent_gateway.routing.container_files import (
    AgentOSFileTransferError,
    normalize_agent_file_download_path,
    normalize_agent_file_upload_path,
)

if TYPE_CHECKING:
    from agent_gateway.extensions.adx.control_client import AdxControlClient


logger = logging.getLogger("agent_gateway.extensions.agentos.agentos_router.router_client")
_CHANNEL_SYNC_FAILURE_LIMIT = 3

_ws_readiness_required: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "agentos_ws_readiness_required", default=False,
)


_cleanup_trigger: contextvars.ContextVar[tuple[str, bool]] = contextvars.ContextVar(
    "agentos_cleanup_trigger", default=("explicit", False),
)

_cleanup_nested_delete: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "agentos_cleanup_nested_delete", default=False,
)


def _cleanup_step(step: str, outcome: str, reason: str = "") -> None:
    stage = {
        "ws": "ws.close", "frontend": "frontend.delete", "runtime": "runtime.remove",
        "registry": "registry.unregister", "delete": "operation",
    }[step]
    if step == "runtime" and outcome == "skipped":
        stage = "guard"
    if outcome == "failed" and "timeout" in reason.lower():
        outcome = "timeout"
    record_cleanup_result(stage, outcome, reason=reason)


def _trace_cleanup_skip(source: str, user_id: str, reason: str, instance_id: str = "") -> None:
    with trace_operation(
        "gw.agent.delete",
        attributes={"source": source, "trigger": source, "user_id": user_id, "instance_id": instance_id},
        root=True,
    ) as operation:
        with bind_cleanup_trace(operation):
            record_cleanup_result("guard", "skipped", reason=reason)


def _cleanup_identity(info: AgentInfo) -> None:
    operation = current_cleanup_trace()
    if operation is not None:
        try:
            operation.span.set_attribute("instance_id", str(info.sandbox_id or ""))
            operation.span.set_attribute("session_id", str(info.metadata.get("session_id") or ""))
        except Exception:
            logger.debug("Unable to record cleanup identity", exc_info=True)


@dataclass
class _PreparationTrace:
    operation: TraceOperation
    ws_required: bool
    owner_task: asyncio.Task[Any] | None = None
    registered: bool = False
    ready: bool = False


@dataclass
class _RunningObservation:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    info: dict[str, Any] | None = None
    consumers: set[str] = field(default_factory=set)


@dataclass
class _SandboxAttempt:
    generation: str
    deterministic_id: str
    create: Callable[[str | None], Awaitable[SandboxInfo]]
    sandbox: SandboxInfo | None = None
    uncertain_attempts: int = 0


@dataclass
class _SandboxLifecycle:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0
    name: str = ""
    retired_instance: str = ""
    retired_started_at: float = 0.0
    retired_cleanup_rounds: int = 0
    retired_delete_attempts: int = 0
    retired_exhausted: bool = False
    # Wall-clock time (time.time) at which this sandbox became an orphan.
    # retired_started_at uses loop.time() and cannot be compared across
    # processes or reported to operators, so the leak age needs its own stamp.
    orphan_detected_at: float = 0.0
    # Delete attempts made from the observability loop after the sandbox was
    # already an orphan. Only reported, never used to stop retrying: an orphan
    # wedged behind the retired-instance fence blocks every later create for
    # that user, so giving up costs more than one more cheap delete request.
    orphan_retry_rounds: int = 0
    retired_last_error: str = ""
    delete_retry_at: float | None = None
    retirement_task: asyncio.Task[None] | None = None
    attempt: _SandboxAttempt | None = None
    provisioned_instance: str = ""
    shared_sandbox: SandboxInfo | None = None
    shared_sandbox_owner: str = ""


def sandbox_name(user_id: str, agent_type: str) -> str:
    return f"{user_id.strip()}+{AgentRuntime.normalize_agent_type(agent_type)}"


_WORKSPACE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
# Builtin jiuwenswarm create only: sandbox env so agentserver can locate
# the host workspace bind path (``/home/agentos/users/<user_id>``).
USER_DIRECTORY_ENV_KEY = "JIUWENSWARM_USER_DIRECTORY"

_TEAM_MODES = frozenset({"team", "code.team", "team.plan"})
# An instance that is not ready holds no request to send: the native cancel
# result stays an explicit unavailable rejection instead of a terminal claim.
_CANCEL_UNAVAILABLE_CODE = "CANCEL_UNAVAILABLE"
# Operation params a cancel handler needs to tell requests apart and locate
# targets; ``CancelInput`` cannot carry them, so the trusted context keeps them.
_CANCEL_OPERATION_PARAMS = ("intent", "mode", "target_request_id", "target_team_id", "wait_for_stop")
# Web/TUI 握手成功后预热内置沙箱；SSH/IM 等不走 agentserver WS，不预热。
_CONNECT_WARMUP_CHANNELS = frozenset(
    {ChannelType.WEB.value, ChannelType.CLI.value}
)

# create 后先 GET 等到 status=running（端口探针成功），再连 WS。
# 探针刚过时代理仍可能 502，故保留 deadline 内重试。
_WS_CONNECT_READY_TIMEOUT_SECONDS = 60.0
_WS_CONNECT_RETRY_INTERVAL_SECONDS = 1.0
_WS_CONNECT_RETRYABLE_HTTP_STATUS = frozenset({502, 503, 504})


_WS_CONNECT_RETRYABLE_TEXT_TOKENS = (
    "http 502",
    "http 503",
    "http 504",
    "connection refused",
    "temporarily unavailable",
)


def _is_team_mode(params: Any) -> bool:
    """Return True if params["mode"] is a team variant."""
    if not isinstance(params, dict):
        return False
    return str(params.get("mode") or "").strip().lower() in _TEAM_MODES


def _is_ws_connect_retryable(exc: BaseException) -> bool:
    """冷启动期间 proxy/agentserver 未就绪的可重试错误."""
    status = getattr(exc, "status_code", None)
    if status in _WS_CONNECT_RETRYABLE_HTTP_STATUS:
        return True
    if isinstance(exc, (ConnectionError, TimeoutError, asyncio.TimeoutError, OSError)):
        return True
    text = str(exc).lower()
    for token in _WS_CONNECT_RETRYABLE_TEXT_TOKENS:
        if token in text:
            return True
    return False


def ws_connect_ready_timeout_seconds() -> float:
    """Return the shared AgentServer WebSocket readiness deadline."""
    return _WS_CONNECT_READY_TIMEOUT_SECONDS


def ws_connect_retry_interval_seconds() -> float:
    """Return the shared AgentServer WebSocket retry interval."""
    return _WS_CONNECT_RETRY_INTERVAL_SECONDS


def is_ws_connect_retryable(exc: BaseException) -> bool:
    """Return whether an AgentServer WebSocket connection can be retried."""
    return _is_ws_connect_retryable(exc)


# AgentServer 请求阶段网络层错误的文本特征：WebSocketAgentServerClient 将
# 连接断开 / 收包失败 / unary 超时统一包装成 RuntimeError，只能按文本识别。
_AGENT_NETWORK_ERROR_TEXT_TOKENS = (
    "connection closed",
    "connection refused",
    "temporarily unavailable",
    "http 502",
    "http 503",
    "http 504",
    "unreachable",
    "请求超时",
    "connection reset",
)


# 断连清理的有限重试：断连后先等 disconnect_cleanup_timeout_seconds，再按固定
# 间隔最多重试几次，覆盖「chat 尾部 release / 延迟 cancel 的 interrupt 与
# 「断连+timeout」同秒到期」等短暂竞态；超限后交回 600s idle reaper 兜底。
_DISCONNECT_CLEANUP_RETRY_INTERVAL_SECONDS = 1.0
_DISCONNECT_CLEANUP_MAX_ATTEMPTS = 3
# pop_if_idle 的固定 idle 宽限（秒）：真正的安全守卫是连接数==0 + task_count==0
# + READY，宽限只需覆盖 release 的 touch 落地竞态，秒级即可。
_DISCONNECT_CLEANUP_IDLE_GRACE_SECONDS = 1.0
# FAILED runtime 的超龄回收阈值（秒）。过短会对“平台明确拒绝”反复重试；
# 过长则用户等待成本过高。实际回收发生在超过阈值后的下一个巡检周期
# （_sandbox_idle_check_interval_seconds，默认 30 秒）。
_FAILED_RUNTIME_RECLAIM_SECONDS = 300.0

# 断连后的后台预重连：先随机错开首次尝试，再限制全局并发，避免平台恢复瞬间
# 被大量在线沙箱同时重连打满。真实请求不经过这个并发上限。
_PRE_RECONNECT_MAX_DELAY_SECONDS = 5.0
_PRE_RECONNECT_MAX_CONCURRENCY = 4

# 在线用户 READY 沙箱的低频探针：只查询平台状态，确认 failed/deleted/missing
# 后才清理；网络错误、5xx、超时一律跳过，避免瞬时抖动误删。
_SANDBOX_PROBE_INTERVAL_SECONDS = 300.0
_SANDBOX_PROBE_QUERY_TIMEOUT_SECONDS = 10.0
_SANDBOX_PROBE_CONCURRENCY = 8
_SANDBOX_UNAVAILABLE_STATUSES = frozenset({"failed", "deleted", "deleting"})

# 旧沙箱删除的终态预算：后台清理最多 20 轮，或从退役开始超过 10 分钟；
# 任一满足后停止删除重试，保留 retired_instance 栅栏，等待人工/启动清扫。
_RETIRED_SANDBOX_MAX_CLEANUP_ROUNDS = 20
_RETIRED_SANDBOX_BUDGET_SECONDS = 600.0
_RETIRED_SANDBOX_LOG_EVERY = 10

# 同一个 attempt 的创建结果不确定时，首次 + 最多 3 次同名重放；超限后
# 退役当前实例并转 FAILED，避免确定性 5xx 让用户永远停在 pending。
_MAX_UNCERTAIN_CREATE_ATTEMPTS = 4
# 当前请求内的自动续建与跨请求总次数是两个独立上限：前者避免单次请求
# 长期占用，后者避免确定性的平台错误让同一个 attempt 永远重放。
_AUTO_RESUME_MAX_RETRIES = 3
_AUTO_RESUME_INITIAL_BACKOFF_SECONDS = 0.5
_AUTO_RESUME_MAX_BACKOFF_SECONDS = 2.0

# 沙箱存量的低频可观测报告：每 5 分钟比对一次，只在存量变化时输出一行，
# 避免稳定运行时持续刷日志。统计是纯只读快照，不 touch 空闲时钟，
# 因此不影响空闲回收判定（READY + task_count==0 + 空闲超时）。
_SANDBOX_INVENTORY_INTERVAL_SECONDS = 300.0
# 稳态孤儿每 N 轮重报一次（300s × 12 = 1 小时）。只在孤儿存在时生效，避免
# 泄漏时长停在首次上报的数值，同时不让告警按 5 分钟节奏轰炸。
_ORPHAN_REPORT_EVERY_PASSES = 12
# 单轮孤儿删除重试的时间上限。正常情况（几十个孤儿 × 同步删除的数百毫秒）
# 远低于此值；只有在平台侧堆积出成百上千个删不掉的沙箱时才会触顶，此时
# 剩下的留给下一轮，而不是让本轮把巡检周期撑爆。
_ORPHAN_DELETE_RETRY_BUDGET_SECONDS = 60.0
# 孤儿数超过此值说明问题已不在 Gateway 的重试能力范围内：清理路径只在上游
# 平台恢复后才会成功，应由平台侧排查，而不是让告警继续按常规级别上报。
_ORPHAN_ESCALATION_THRESHOLD = 50

# 注册中心写操作的指数退避重试：初始 1s、倍率 2、上限 30s。
# 连接类错误（RegistryConnectionError / 5xx）按此退避重试直至成功、agent 被
# 删除、或退避达到封顶 30s（此时记 error 视为本轮注册中心不可恢复）；409 冲突
# 单次重试（幂等 upsert 覆盖）；语义错误（4xx）快速失败。注册是后台任务。
_REGISTRY_BACKOFF_INITIAL_SECONDS = 1.0
_REGISTRY_BACKOFF_MULTIPLIER = 2.0
_REGISTRY_BACKOFF_MAX_SECONDS = 30.0
_REGISTRY_UNREGISTER_MAX_ATTEMPTS = 3
_REGISTRY_UNREGISTER_RETRY_INITIAL_SECONDS = 0.1
_REGISTRY_UNREGISTER_RETRY_MAX_SECONDS = 0.5


def _is_agent_network_error(exc: BaseException) -> bool:
    """True when *exc* indicates an AgentServer network-layer failure.

    覆盖两类场景：
    - 连接阶段：``_connect_ws_until_ready`` 重试耗尽后抛出的原始网络异常
      （ConnectionError / Timeout / OSError / 502 等）；
    - 请求阶段：WebSocketAgentServerClient 包装的 ``RuntimeError``（连接
      断开、非流式请求超时）。

    业务层错误（ValueError、duplicate request_id 等非网络 RuntimeError）
    返回 False，交由原有路径处理。
    """
    if isinstance(exc, (ConnectionError, TimeoutError, asyncio.TimeoutError, OSError)):
        return True
    status = getattr(exc, "status_code", None)
    if status in _WS_CONNECT_RETRYABLE_HTTP_STATUS:
        return True
    text = str(exc).lower()
    for token in _AGENT_NETWORK_ERROR_TEXT_TOKENS:
        # 部分中文 token 在 lower() 后不受影响，直接子串匹配
        if token in text:
            return True
    return False


def _first_nonempty(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _pick_keys(source: Mapping[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """Copy only the ``keys`` that exist in ``source``."""
    return {key: source[key] for key in keys if key in source}


def _extract_placement_ips(instance_info: Mapping[str, Any] | None) -> tuple[str, str]:
    """Read node / sandbox IP from Environment GET, including jiuwenbox aliases.

    Register leaves ``address`` and ``node`` empty. Placement must be
    PATCHed once the actual IPs exist. Environment may use ``node_ip`` /
    ``sandbox_ip`` or pass through jiuwenbox ``ip_address``.
    """
    if not isinstance(instance_info, Mapping):
        return "", ""
    node_ip = _first_nonempty(
        instance_info.get("node_ip"),
        instance_info.get("nodeIp"),
    )
    sandbox_ip = _first_nonempty(
        instance_info.get("sandbox_ip"),
        instance_info.get("sandboxIp"),
        instance_info.get("ip_address"),
        instance_info.get("ipAddress"),
    )
    return node_ip, sandbox_ip


class UnsupportedAgentType(ValueError):
    pass


class BusinessRejected(ValueError):
    """Business-boundary rejection that keeps its machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class EphemeralKeyIssueError(RuntimeError):
    """A configured issuer could not mint an ephemeral SSH key."""


def build_auth_headers_from_mapping(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Build Authorization header for Environment file APIs from WS/auth headers."""
    if not headers:
        return {}
    lowered = {str(k).lower(): str(v) for k, v in headers.items() if v is not None}
    auth = lowered.get("authorization", "").strip()
    if auth:
        return {"Authorization": auth}
    token = lowered.get("x-token", "").strip()
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {}


def build_auth_headers_from_token(token: str | None) -> dict[str, str]:
    text = str(token or "").strip()
    if not text:
        return {}
    if text.lower().startswith("bearer "):
        return {"Authorization": text}
    return {"Authorization": f"Bearer {text}"}


def build_inline_runtime_spec(image_info: ImageInfo) -> AgentRuntimeSpec:
    """Take registry ``metadata.runtime_spec`` (Environment ``RuntimeSpec`` shape)."""
    meta = image_info.metadata if isinstance(image_info.metadata, dict) else {}
    raw_spec = meta.get("runtime_spec")
    if not isinstance(raw_spec, Mapping) or not raw_spec:
        raise ValueError(
            f"runtime_spec is required from registry for agent_type={image_info.image_name}"
        )
    return dict(raw_spec)  # type: ignore[return-value]


def _positive_int(value: Any) -> int | None:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return None
    return port if port > 0 else None


def _access_mode_from_image_metadata(meta: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(meta, Mapping):
        return []
    raw = meta.get("access_mode")
    if not raw:
        launch = meta.get("launch_spec")
        if isinstance(launch, Mapping):
            raw = launch.get("access_mode")
    return parse_access_mode(raw)


def _resolve_agent_web_port(
    *,
    image_metadata: Mapping[str, Any] | None = None,
) -> int | None:
    """HTTP web port from registry ``access_mode`` (not written into rootfs.ports).

    Prefer ``access_mode`` row ``name=web`` with HTTP protocol; then a
    configured ``web_port``. No hardcoded default.
    """
    meta = image_metadata if isinstance(image_metadata, Mapping) else {}
    port = http_web_port_from_access_mode(_access_mode_from_image_metadata(meta))
    if port is None:
        port = _positive_int(meta.get("web_port"))
    return port


def _web_port_from_runtime(runtime: AgentRuntime) -> int | None:
    meta = runtime.info.metadata if runtime.info is not None else {}
    if not isinstance(meta, dict):
        meta = {}
    port = _positive_int(meta.get("web_port"))
    if port:
        return port
    return http_web_port_from_access_mode(_access_mode_from_image_metadata(meta))


def _file_failure_code(exc: BaseException) -> tuple[str | None, int | None]:
    """Recover the backend code hidden behind a create wrapper.

    File-transfer callers already rely on the backend's stable code (for
    example ADX ``SERVICE_UNAVAILABLE`` or ``instance_not_found``).  The
    create path wraps those errors in ``AgentCreateFailed`` for the same
    classification used by chat and web proxy, so walk the cause chain here
    and keep the file API contract unchanged.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, AgentApiError):
            code = getattr(current, "code", None)
            if isinstance(code, str) and code:
                if code == "NOT_FOUND":
                    code = "instance_not_found"
                return code, getattr(current, "status_code", None)
        current = current.__cause__
    return None, None


def _third_agent_ssh_probe_port(ssh_relay: SshRelay | None) -> int:
    """Environment SSH 南向端口（默认 2222），无 web access_mode 时用作探针。"""
    if ssh_relay is not None:
        try:
            port = int(getattr(ssh_relay, "backend_port", 0) or 0)
        except (TypeError, ValueError):
            port = 0
        if port > 0:
            return port
    return DEFAULT_SSH_PORT


def _third_agent_probe_port(
    ssh_relay: SshRelay | None,
    *,
    image_metadata: Mapping[str, Any] | None = None,
) -> int:
    """3rdagent Environment TCP 探针端口：有 ``access_mode.web`` 用 web port，否则 SSH。"""
    web_port = _resolve_agent_web_port(image_metadata=image_metadata)
    if web_port:
        return web_port
    return _third_agent_ssh_probe_port(ssh_relay)


def _resolve_third_agent_probe_settings(
    probe_settings: RuntimeProbeSettings | None,
) -> RuntimeProbeSettings:
    """Use gateway/env probe timings when customized; else 3rdagent defaults.

    ``gateway.agentos.probes`` / ``AGENTOS_PROBE_*`` load into the same
    ``RuntimeProbeSettings`` as builtin. Unchanged TCP timings keep
    ``DEFAULT_THIRD_AGENT_PROBE_SETTINGS`` (delay 2 / failure 8).
    """
    if probe_settings is None:
        return DEFAULT_THIRD_AGENT_PROBE_SETTINGS
    if probe_settings.same_tcp_timings(DEFAULT_RUNTIME_PROBE_SETTINGS):
        return DEFAULT_THIRD_AGENT_PROBE_SETTINGS
    return probe_settings


def _with_default_third_agent_probes(
    runtime_spec: Mapping[str, Any],
    *,
    ssh_port: int,
    probe_settings: RuntimeProbeSettings | None = None,
) -> dict[str, Any]:
    """Registry 未带 probes 时补 startup+liveness TCP。

    端口由调用方传入（有 ``access_mode.web`` 用 web port，否则 SSH 默认 2222）。
    未改 gateway/env 探针时序时：startup delay 2 / period 3 / timeout 2 /
    failure 8；liveness timeout 2 / failure 3。yaml 或 AGENTOS_PROBE_* 相对
    builtin 默认值有改动时改用配置值。
    """
    spec = dict(runtime_spec)
    probes = spec.get("probes")
    if isinstance(probes, Mapping) and any(
        isinstance(probes.get(key), Mapping) and probes.get(key)
        for key in ("startup", "liveness", "readiness")
    ):
        return spec
    settings = _resolve_third_agent_probe_settings(probe_settings)
    spec["probes"] = settings.tcp_probes(int(ssh_port), with_liveness=True)
    return spec


_ACCESS_MODE_CMD_CONTINUATION = re.compile(r"\\\s+")
_ACCESS_MODE_CMD_SPACES = re.compile(r"[ \t]+")


def _normalize_access_mode_shell_cmd(cmd: str) -> str:
    """Collapse registry line-continuation backslashes in ``access_mode.cmd``."""
    text = _ACCESS_MODE_CMD_CONTINUATION.sub(" ", str(cmd or "").strip())
    return _ACCESS_MODE_CMD_SPACES.sub(" ", text).strip()


def _with_web_access_cmds(
    runtime_spec: Mapping[str, Any],
    *,
    image_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Prepend ``access_mode`` ``name=web`` command to ``runtime_spec.cmds``.

    Environment bootstrap reads ``cmds`` as a list of argv arrays. The web start
    command is always placed first; existing registry cmds follow it.
    """
    spec = dict(runtime_spec)
    existing = spec.get("cmds")
    rest = (
        [row for row in existing if isinstance(row, list)]
        if isinstance(existing, list)
        else []
    )
    cmd = _normalize_access_mode_shell_cmd(
        cmd_for_access_mode(_access_mode_from_image_metadata(image_metadata), "web")
    )
    argv = shlex.split(cmd, posix=True) if cmd else []
    if not argv:
        if rest:
            spec["cmds"] = rest
        else:
            spec.pop("cmds", None)
        return spec
    spec["cmds"] = [argv, *rest]
    return spec


def resolve_agent_workspace(user_id: str, *, workspace_root: str | None = None) -> str:
    """Return the absolute public workspace path for the user's bind mount.

    Default: ``/home/agentos/users/<user_id>``. Optional ``workspace_root``
    overrides the parent directory (``{workspace_root}/<user_id>``).

    The gateway does **not** create the directory. It only validates that the
    directory already exists and is a directory. The directory's owner/group
    and permission setup is validated by other management-plane components,
    so no permission check is performed here. Any validation failure raises
    :class:`ValueError`, which the caller turns into a failed request.
    """
    safe_user = _WORKSPACE_NAME_RE.sub("_", str(user_id or "").strip()) or "default"
    if safe_user in {".", ".."}:
        raise ValueError("invalid workspace name")
    root = Path(workspace_root or DEFAULT_AGENT_WORKSPACE_ROOT).expanduser().absolute()
    workspace = root / safe_user
    # ADX forbids '..'. Resolve only through the last parent traversal so the
    # public workspace links used for affinity survive in the mount path.
    if ".." in root.parts:
        prefix = next(parent for parent in workspace.parents if parent.name == "..")
        try:
            workspace = prefix.resolve(strict=True) / workspace.relative_to(prefix)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"cannot resolve workspace root: {root}") from exc
    _validate_agent_workspace(workspace)
    return str(workspace)


def _validate_agent_workspace(workspace: Path) -> None:
    """Raise :class:`ValueError` unless *workspace* exists and is a directory.

    Owner/group and permission validation is delegated to other management-plane
    components, so only existence and type are checked here.
    """
    if not workspace.exists():
        raise ValueError(
            f"agent workspace does not exist: {workspace} "
            "(create it before creating a sandbox)"
        )
    if not stat.S_ISDIR(workspace.stat().st_mode):
        raise ValueError(f"agent workspace is not a directory: {workspace}")


class ManagedRouter(SouthboundAgentClient):
    """Request and lifecycle coordination for managed AgentServer instances."""

    managed_routing = True

    def __init__(
        self,
        managed_control: ManagedSandboxControl,
        registry: RegistryClient,
        agent_manager: AgentManager,
        ssh_relay: SshRelay | None = None,
        ssh_channel_endpoint: SshChannelEndpoint | None = None,
        key_issuer: SshKeyIssuer | None = None,
        ephemeral_key_ttl_sec: float = 300.0,
        workspace_root: str | None = None,
        sandbox_idle_timeout_seconds: float = 600.0,
        agent_sandbox_cpu: int = 2000,
        agent_sandbox_memory: int = 4096,
        tool_sandbox_idle_timeout_seconds: int = 600,
        tool_sandbox_cpu: int = 2000,
        tool_sandbox_memory: int = 4096,
        sandbox_idle_check_interval_seconds: float = 30.0,
        disconnect_cleanup_timeout_seconds: float = 60.0,
        max_instances_per_node: int = 0,
        connect_warmup_enabled: bool = True,
        auth_client: AgentOSAuthenticator | None = None,
        ws_client_factory: Callable[[], WebSocketAgentServerClient] | None = None,
        probe_settings: RuntimeProbeSettings | None = None,
        strict_ws_headers: bool = False,
    ) -> None:
        self._managed_control = managed_control
        self._backend = managed_control.backend
        self._strict_ws_headers = strict_ws_headers
        self._registry = registry
        self._agent_manager = agent_manager
        self._sandbox_lifecycles: dict[str, _SandboxLifecycle] = {}
        # 登记失败后留下的待补登标记：注册中心不可用时登记是后台任务，退避封顶
        # 后放弃本轮。沙箱照常服务，但注册中心没有它 —— Gateway 重启后启动清扫
        # 只认登记表，这样的沙箱会成为平台上的孤儿。由空闲回收巡检顺带补登。
        self._pending_registers: dict[str, AgentInfo] = {}
        self._ssh_relay = ssh_relay
        self._ssh_channel_endpoint = ssh_channel_endpoint
        self._key_issuer = key_issuer
        self._ssh_key_ready = asyncio.Event()
        self._ssh_key_ready_timeout = 30.0
        if key_issuer is not None:
            self._ssh_key_ready.set()
        self._ephemeral_key_ttl_sec = float(ephemeral_key_ttl_sec)
        self._workspace_root = (
            str(workspace_root or "").strip() or DEFAULT_AGENT_WORKSPACE_ROOT
        )
        # <= 0 disables idle sandbox reclamation entirely.
        self._sandbox_idle_timeout_seconds = float(sandbox_idle_timeout_seconds)
        # Builtin jiuwenswarm agent sandbox resources; overridden at runtime by
        # the management-plane (etcd) values.
        self._agent_sandbox_cpu = int(agent_sandbox_cpu)
        self._agent_sandbox_memory = int(agent_sandbox_memory)
        self._tool_sandbox_idle_timeout_seconds = int(
            tool_sandbox_idle_timeout_seconds
        )
        self._tool_sandbox_cpu = int(tool_sandbox_cpu)
        self._tool_sandbox_memory = int(tool_sandbox_memory)
        self._sandbox_idle_check_interval_seconds = max(
            1.0, float(sandbox_idle_check_interval_seconds)
        )
        # <= 0 disables the channel-disconnect cleanup path entirely.
        self._disconnect_cleanup_timeout_seconds = float(
            disconnect_cleanup_timeout_seconds
        )
        # 单节点 agent 实例上限；0 = 不限制。配置项侧只提供取值，
        # 计数与准入由生命周期逻辑决定。
        self._max_instances_per_node = int(max_instances_per_node)
        self._agent_manager.bind_instance_limit(lambda: self.max_instances_per_node)
        self._connect_warmup_enabled = bool(connect_warmup_enabled)
        self._probe_settings = probe_settings or DEFAULT_RUNTIME_PROBE_SETTINGS
        self._idle_reaper_task: asyncio.Task[None] | None = None
        self._sandbox_inventory_task: asyncio.Task[None] | None = None
        self._stale_cleanup_task: asyncio.Task[None] | None = None
        self._sandbox_probe_task: asyncio.Task[None] | None = None
        self._server_ready = False
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._closed = False
        # 用户当前 agent_type（3rdagent.switch 成功后更新）；SSH 接入跟随此值。
        self._current_agent_types: dict[str, str] = {}
        self._inflight_switches: set[asyncio.Task[Any]] = set()
        self._auth_client = auth_client
        self._gate = UnifiedGate(IamTokenAuthenticator(auth_client, logger=logger))
        # 延迟清理任务：user_id → pending cleanup task
        self._pending_cleanups: dict[str, asyncio.Task[None]] = {}
        # Web/TUI 连接预热：user_id → in-flight warmup task（同用户合并）
        self._warmup_tasks: dict[str, asyncio.Task[None]] = {}
        # 断连后台预重连：instance_id → in-flight task（同一沙箱合并）
        self._pre_reconnect_tasks: dict[str, asyncio.Task[None]] = {}
        self._pre_reconnect_semaphore = asyncio.Semaphore(
            _PRE_RECONNECT_MAX_CONCURRENCY
        )
        # create 后走 Environment frontend 的 WS 代理直连 instance（不走 invoke 链路）：
        # instance_id(sandbox_id) → 已连接的 WebSocketAgentServerClient
        self._ws_pool = ManagedWebSocketPool(ws_client_factory or WebSocketAgentServerClient)
        self._preparation_traces: dict[str, _PreparationTrace] = {}
        self._running_observations: dict[tuple[str, str], _RunningObservation] = {}
        # sandbox_id 集合：已确认 web 南向 running。所有访问同一沙箱的请求
        # 共享就绪结果，热了直接跳过（避免每请求一次 GET）；沙箱删除时移除。
        self._web_ready_sandboxes: set[tuple[str, str]] = set()
        self._server_config: dict[str, Any] = {}
        self._last_channel_snapshot: dict[str, Any] = {}
        self._channel_synced_sandboxes: set[str] = set()
        self._channel_sync_failures: dict[str, int] = {}
        # 每次全局配置保存自增；在途 fanout 只有仍属于最新一代时才能更新
        # 快照/已同步标记，避免旧 fanout 晚到后覆盖新配置。
        self._channel_sync_generation: int = 0

    def set_channel_manager(self, channel_manager: ChannelManager, *, authenticate_http=None) -> None:
        """Attach handshake IAM for Web/TUI and subscribe channel disconnect events."""
        web_channel = channel_manager.get_channel(ChannelType.WEB)
        tui_channel = channel_manager.get_channel(ChannelType.CLI)

        authenticate = authenticate_http or self.authenticate_http
        if web_channel:
            web_channel.set_handshake_auth(authenticate)
        if tui_channel:
            tui_channel.set_handshake_auth(authenticate)

        channel_manager.subscribe_channel_events(self._on_channel_event)

    @staticmethod
    def _runtime_log_fields(runtime: AgentRuntime) -> dict[str, Any]:
        info = runtime.info
        sandbox_id = str(info.sandbox_id or "")
        return {
            "user_id": info.user_id,
            "session_id": str(info.metadata.get("session_id") or ""),
            "sandbox_id": sandbox_id,
            "agent_type": info.agent_type,
            "instance": sandbox_id,
        }

    @staticmethod
    def _envelope_log_fields(envelope: E2AEnvelope) -> dict[str, Any]:
        return {
            "user_id": str(envelope.user_id or ""),
            "session_id": str(envelope.session_id or ""),
            "request_id": str(envelope.request_id or ""),
            "channel": str(envelope.channel or ""),
            "method": str(envelope.method or ""),
        }

    def _log_route(
        self,
        event: str,
        envelope: E2AEnvelope,
        runtime: AgentRuntime | None = None,
        *,
        level: int = logging.INFO,
        error: str = "",
    ) -> None:
        fields = self._envelope_log_fields(envelope)
        if runtime is not None:
            fields.update(self._runtime_log_fields(runtime))
            fields["user_id"] = fields["user_id"] or str(runtime.info.user_id or "")
            fields["session_id"] = fields["session_id"] or str(
                runtime.info.metadata.get("session_id") or ""
            )
            failure = runtime.info.failure
            if failure is not None:
                fields["failure_code"] = failure.code
                fields["attempts"] = failure.attempts
                fields["retryable"] = str(failure.retryable).lower()
        if error:
            fields["error"] = error
        log_agentos(logger, level, event, **fields)

    @property
    def auth_enabled(self) -> bool:
        return self._auth_client is not None

    async def refresh_access_token(self, refresh_token: str) -> str | None:
        """向 IAM 刷新 access token；供 web proxy 在 token 过期时调用。"""
        auth_client = self._auth_client
        refresh = (
            getattr(auth_client, "refresh_access_token", None)
            if auth_client is not None
            else None
        )
        if not callable(refresh):
            return None
        return await refresh(refresh_token)

    async def authenticate_http(
        self,
        *,
        path: str,
        headers: Mapping[str, str],
        remote: str = "",
        channel: str = "file-api",
        allow_query_token: bool = True,
    ) -> AuthResult:
        """IAM-verify an HTTP request token. Skips when ``auth_enabled`` is false.

        ``/file-api/download?token=`` carries a file-location token, not an IAM
        credential; callers must pass ``allow_query_token=False`` on that path.

        The decision itself lives in ``IamTokenAuthenticator``; this method only
        hands over the request facts and maps the gate decision back to the
        legacy ``AuthResult`` so every caller keeps the same shape.
        """
        token_path = path if allow_query_token else urllib.parse.urlparse(path).path
        request = GateRequest(
            entry=GateEntry.HTTP_REQUEST,
            channel=channel,
            path=token_path,
            headers=headers,
            remote=remote,
        )
        return (await self._gate.decide(request)).to_auth_result()


    def set_key_issuer(
        self,
        key_issuer: SshKeyIssuer | None,
        *,
        ephemeral_key_ttl_sec: float = 300.0,
    ) -> None:
        """Inject or clear the northbound SSH ephemeral key issuer."""
        self._key_issuer = key_issuer
        if key_issuer is None:
            self._ssh_key_ready.clear()
        else:
            self._ssh_key_ready.set()
        self._ephemeral_key_ttl_sec = float(ephemeral_key_ttl_sec)

    async def _on_channel_event(self, event: Any) -> None:
        """处理 Channel 连接事件：连接计数、延迟清理、Web/TUI 预热。"""
        user_id = str(getattr(event, "user_id", "") or "").strip()
        if not user_id:
            return
        event_type = str(getattr(event, "event_type", "") or "").strip()
        if event_type == "connected":
            self._agent_manager.increment_user_connections(user_id)
            # 取消可能挂起的延迟清理
            task = self._pending_cleanups.pop(user_id, None)
            if task is not None and not task.done():
                task.cancel()
            channel_type = str(getattr(event, "channel_type", "") or "").strip().lower()
            if channel_type in _CONNECT_WARMUP_CHANNELS:
                self._schedule_connect_warmup(
                    user_id,
                    trace_context=getattr(event, "trace_context", None),
                )
        elif event_type == "disconnected":
            count = self._agent_manager.decrement_user_connections(user_id)
            # 配置的超时清理时长为0或者负数时，不触发清理机制
            if count <= 0 and self._disconnect_cleanup_timeout_seconds > 0:
                # 连接数为 0：超时后尝试删除 jiuwenswarm agent
                with bind_request_trace(None):
                    task = asyncio.create_task(
                        self._delayed_cleanup(user_id),
                        name=f"agentos-delayed-cleanup-{user_id[:24]}",
                    )
                self._pending_cleanups[user_id] = task
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)

    async def _delayed_cleanup(self, user_id: str) -> None:
        """连接断开后，若用户仍无连接且 agent 真的空闲，删除其 jiuwenswarm agent。

        和 :meth:`_reap_idle_once` 走同一条 pop_if_idle 路径（READY、
        task_count==0、空闲超过宽限），避免在 in-flight 的 chat/SSH 还未释放时
        强制 kill。超时时长由 ``disconnect_cleanup_timeout_seconds`` 配置，<= 0
        表示关闭该路径。

        断连后先等 ``timeout``，再以固定间隔做有限次尝试，每次尝试都重新检查连接数与空闲状态。
        由于此流程涉及到的计时竞态条件过于复杂，暂时不做每个场景的精准处理。
        超限放弃后交回 600s idle reaper 兜底。
        """
        timeout = self._disconnect_cleanup_timeout_seconds
        try:
            await asyncio.sleep(timeout)
        except asyncio.CancelledError:
            return
        for attempt in range(1, _DISCONNECT_CLEANUP_MAX_ATTEMPTS + 1):
            # 二次检查：用户可能已重连（重连时上层也会 cancel 本任务）
            if self._agent_manager.get_user_connection_count(user_id) > 0:
                _trace_cleanup_skip("disconnect_cleanup", user_id, "still_online")
                return
            try:
                runtimes = await self._agent_manager.list_user_agents(user_id)
            except Exception:
                logger.exception(
                    "[AgentOSRouter] delayed cleanup list_user_agents failed: user=%s",
                    user_id,
                )
                return

            pending = False
            if not runtimes:
                _trace_cleanup_skip("disconnect_cleanup", user_id, "no_runtime")
            for runtime in runtimes:
                if runtime.info.agent_type != BUILTIN_AGENT_TYPE:
                    continue
                key_values: dict[str, Any] | None = None
                session_id = str(runtime.info.metadata.get("session_id") or "")
                sandbox_id = str(runtime.info.sandbox_id or "")
                if "session_id" in self._agent_manager.key_fields:
                    if session_id:
                        key_values = {"session_id": session_id}
                if runtime.task_count > 0:
                    _trace_cleanup_skip("disconnect_cleanup", user_id, "held", sandbox_id)
                    # in-flight 请求持有（chat.interrupt 延迟 cancel 等）：
                    # 等它 release 后再评估，本轮先标记继续重试。
                    pending = True
                    continue
                try:
                    # pop_if_idle 做最终守卫：task_count>0 / 非 READY / 空闲
                    # 不满宽限时返回 False，不会误杀活动中的 agent。
                    token = _cleanup_trigger.set(("disconnect_cleanup", True))
                    try:
                        deleted = await self.delete_agent(
                            user_id,
                            runtime.info.agent_type,
                            key_values=key_values,
                            idle_timeout_seconds=_DISCONNECT_CLEANUP_IDLE_GRACE_SECONDS,
                            reason=DELETE_REASON_DISCONNECT,
                        )
                    finally:
                        _cleanup_trigger.reset(token)
                except Exception:
                    logger.exception(
                        "[AgentOSRouter] delayed cleanup delete failed: "
                        "user=%s agent_type=%s sandbox_id=%s",
                        user_id,
                        runtime.info.agent_type,
                        sandbox_id,
                    )
                    pending = True
                    continue
                if deleted:
                    # Count only actual deletions: emitting at scheduling time
                    # would also count cleanups cancelled by a page refresh, and
                    # make this level incomparable with network_failure.
                    log_agentos(
                        logger,
                        logging.INFO,
                        "sandbox.cleanup.triggered",
                        user_id=user_id,
                        session_id=session_id,
                        sandbox_id=sandbox_id,
                        agent_type=runtime.info.agent_type,
                        instance=sandbox_id,
                        cleanup_level="delayed",
                    )
                    logger.info(
                        "[AgentOSRouter] delayed cleanup deleted agent: "
                        "user=%s session_id=%s sandbox_id=%s agent_type=%s",
                        user_id,
                        session_id,
                        sandbox_id,
                        runtime.info.agent_type,
                    )
                else:
                    # pop_if_idle 仍拒绝（busy / 非 READY / idle 不足）：重试。
                    pending = True

            if not pending:
                return
            if attempt >= _DISCONNECT_CLEANUP_MAX_ATTEMPTS:
                logger.warning(
                    "[AgentOSRouter] delayed cleanup retry budget exhausted: "
                    "user=%s attempts=%s",
                    user_id,
                    attempt,
                )
                return
            logger.info(
                "[AgentOSRouter] delayed cleanup retrying: user=%s attempt=%s wait_s=%s",
                user_id,
                attempt,
                _DISCONNECT_CLEANUP_RETRY_INTERVAL_SECONDS,
            )
            try:
                await asyncio.sleep(_DISCONNECT_CLEANUP_RETRY_INTERVAL_SECONDS)
            except asyncio.CancelledError:
                return

    def _schedule_connect_warmup(
        self, user_id: str, *, require_online: bool = False,
        trace_context: dict | None = None,
    ) -> None:
        """Fire-and-forget builtin sandbox + instance WS warmup for one user."""
        if self._closed or not self._connect_warmup_enabled:
            return
        if "session_id" in self._agent_manager.key_fields:
            logger.info(
                "[AgentOSRouter] skip connect warmup: session_id in "
                "agent_key_fields user=%s",
                user_id,
            )
            return
        existing = self._warmup_tasks.get(user_id)
        if existing is not None and not existing.done():
            log_agentos(
                logger,
                logging.WARNING,
                "warmup.skip.pending",
                user_id=user_id,
                task=existing.get_name(),
            )
            return
        task = asyncio.create_task(
            self._warmup_user_agent(
                user_id, require_online=require_online, trace_context=trace_context,
            ),
            name=f"agentos-connect-warmup-{user_id[:24]}",
        )
        self._warmup_tasks[user_id] = task
        self._background_tasks.add(task)

        def _on_done(done: asyncio.Task[None]) -> None:
            self._background_tasks.discard(done)
            if self._warmup_tasks.get(user_id) is done:
                self._warmup_tasks.pop(user_id, None)

        task.add_done_callback(_on_done)

    async def _warmup_user_agent(
        self, user_id: str, *, require_online: bool = False,
        trace_context: dict | None = None,
    ) -> None:
        if require_online and (
            self._closed
            or self._agent_manager.get_user_connection_count(user_id) <= 0
        ):
            return
        with trace_operation(
            "gw.connect.warmup", root=True, attributes={"source": "connect.warmup", "user_id": user_id},
            trace_context=trace_context or None,
        ) as operation:
            resolved_trace_id = ""
            if operation is not None and operation.trace_id:
                resolved_trace_id = str(UUID(hex=operation.trace_id))
            token = _ws_readiness_required.set(True)
            try:
                await self._warmup_user_agent_impl(user_id, trace_id=resolved_trace_id)
            finally:
                _ws_readiness_required.reset(token)

    async def _warmup_user_agent_impl(self, user_id: str, *, trace_id: str = "") -> None:
        """Create the builtin jiuwenswarm sandbox and open instance WS.

        Must not raise: handshake / connection.ack already succeeded. Chat
        still goes through get_or_create_agent, so a failed warmup only
        means the first request pays the cold-start cost.

        A thrown create is stored as FAILED and never auto-retried (anti
        double-create). Idle reaper / delayed cleanup only pop READY
        runtimes, so a leftover FAILED would make every later chat raise
        AgentCreateFailed until process restart. Drop only FAILED here so
        chat can cold-start; leave READY if create succeeded and only
        instance WS warmup failed.

        The whole warmup (create + instance WS) holds one task_count via
        acquire=True so the disconnect cleanup / idle reaper cannot delete
        the sandbox mid-warmup (create done but WS not yet established).
        Released at warmup terminal state; afterwards protection is the
        normal "connection online" semantics.
        """
        if self._closed:
            return
        agent_type = BUILTIN_AGENT_TYPE
        logger.info(
            "[AgentOSRouter] connect warmup start: user=%s agent_type=%s",
            user_id,
            agent_type,
        )
        try:
            runtime = await self._agent_manager.get_or_create_agent(
                user_id,
                agent_type,
                creator=self._create_agent,
                acquire=True,
                trace_id=trace_id or None,
            )
            try:
                client = await self._get_ws_client(runtime, trace_id=trace_id or None)
                if getattr(client, "server_ready", None) is False:
                    operation = current_request_trace()
                    if operation is not None and operation.method == "gw.connect.warmup":
                        operation.record_outcome("incomplete", reason="ws_readiness_unconfirmed")
            finally:
                # 预热终态（WS 就绪或失败）即释放：在途窗口 task_count>0
                # 保护实例不被断开清理误删；释放后保护职责交还给
                # “连接在线”语义（连接数>0 期间清理本就不触发）。
                await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)
        except Exception as exc:
            operation = current_request_trace()
            if operation is not None and operation.method == "gw.connect.warmup":
                outcome = "timeout" if isinstance(exc, (TimeoutError, AgentTimeoutError)) else "failed"
                operation.record_outcome(outcome, reason=type(exc).__name__)
            logger.warning(
                "[AgentOSRouter] connect warmup failed: user=%s agent_type=%s",
                user_id,
                agent_type,
                exc_info=True,
            )
            try:
                existing = await self._agent_manager.get_agent(user_id, agent_type)
                if existing is not None and existing.is_failed():
                    # This is the second way out of FAILED besides the idle
                    # reaper's pop_failed_if_expired. Without a duration here
                    # the "FAILED 存续时长" metric is unobservable for any
                    # sandbox dropped by warmup. Report before discarding so the
                    # value is never lost when the runtime goes away.
                    failed_for = max(
                        0.0, time.time() - float(existing.info.updated_at or 0.0),
                    )
                    log_agentos(
                        logger,
                        logging.INFO,
                        "agent.state.failed_duration",
                        user_id=user_id,
                        agent_type=agent_type,
                        sandbox_id=str(existing.info.sandbox_id or ""),
                        instance=str(existing.info.sandbox_id or ""),
                        seconds=round(failed_for, 3),
                        path="warmup_discard",
                    )
                    await self._agent_manager.discard_failed(
                        user_id, agent_type, expected_agent_id=existing.info.agent_id,
                    )
            except Exception:
                logger.debug(
                    "[AgentOSRouter] warmup cleanup delete failed: user=%s",
                    user_id,
                    exc_info=True,
                )
            return
        if self._closed:
            return
        logger.info(
            "[AgentOSRouter] connect warmup ready: user=%s agent_type=%s "
            "sandbox_id=%s",
            user_id,
            agent_type,
            runtime.info.sandbox_id,
        )

    def get_current_agent_type(self, user_id: str) -> str:
        """Return the user's current agent_type (default ``jiuwenswarm``)."""
        uid = str(user_id or "").strip()
        return self._current_agent_types.get(uid) or BUILTIN_AGENT_TYPE

    async def resolve_instance_id_for_files(
        self,
        *,
        user_id: str,
        agent_type: str | None = None,
        session_id: str = "",
        instance_id: str | None = None,
    ) -> str:
        """Resolve Environment instance id for container file upload/download."""
        resolved, _ = await self._resolve_file_runtime(
            user_id=user_id,
            agent_type=agent_type,
            session_id=session_id,
            instance_id=instance_id,
            acquire=False,
        )
        return resolved

    async def _resolve_file_runtime(
        self,
        *,
        user_id: str,
        agent_type: str | None = None,
        session_id: str = "",
        instance_id: str | None = None,
        acquire: bool = False,
    ) -> tuple[str, AgentRuntime | None]:
        """Return the instance ID and the runtime snapshot held by the caller."""
        explicit = str(instance_id or "").strip()
        if explicit:
            return explicit, None

        uid = str(user_id or "").strip()
        if not uid:
            raise AgentOSFileTransferError("user_id is required", code="BAD_REQUEST")

        try:
            normalized_type = AgentRuntime.normalize_agent_type(
                agent_type or self.get_current_agent_type(uid)
            )
        except ValueError as exc:
            raise AgentOSFileTransferError(str(exc), code="BAD_REQUEST") from exc

        key_values: dict[str, Any] | None = None
        if session_id and "session_id" in self._agent_manager.key_fields:
            key_values = {"session_id": session_id}

        # Builtin jiuwenswarm: same as chat.send — create sandbox then use instance files API.
        if self._uses_websocket(normalized_type):
            try:
                runtime = await self._agent_manager.get_or_create_agent(
                    uid,
                    normalized_type,
                    key_values=key_values,
                    creator=self._create_agent,
                    metadata={"session_id": session_id} if session_id else None,
                    acquire=acquire,
                )
            except AgentCreateFailed as exc:
                failure = exc.failure or classify_failure(exc)
                code, status_code = _file_failure_code(exc)
                if code is None:
                    code = failure.code
                    status_code = 503 if failure.retryable else 502
                raise AgentOSFileTransferError(
                    failure.message,
                    code=code,
                    status_code=status_code,
                ) from exc
            except AgentPreCreateError as exc:
                failure = classify_failure(exc)
                raise AgentOSFileTransferError(
                    failure.message,
                    code=failure.code,
                    status_code=503,
                ) from exc
            except (AgentCreatingTimeout, AgentDeleted) as exc:
                failure = classify_failure(exc)
                raise AgentOSFileTransferError(
                    failure.message,
                    code=failure.code,
                    status_code=503,
                ) from exc
            except ValueError as exc:
                raise AgentOSFileTransferError(str(exc), code="INTERNAL_ERROR") from exc
        else:
            # Third-party agents: resolve existing runtime only (no create here).
            # Still acquire when requested so idle reaper cannot reclaim mid-transfer.
            runtime = await self._agent_manager.get_agent(
                uid,
                normalized_type,
                key_values=key_values,
                acquire=acquire,
            )
            if runtime is None or not runtime.is_ready():
                raise AgentOSFileTransferError(
                    "instance not found or not running",
                    code="instance_not_found",
                )

        resolved = str(runtime.info.sandbox_id or "").strip()
        if not resolved:
            if acquire:
                await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)
            raise AgentOSFileTransferError(
                "agent has no environment instance_id",
                code="instance_not_found",
            )
        return resolved, runtime if acquire else None





    async def _managed_file_native(
        self, value, *, user_id: str, agent_type: str | None = None,
        session_id: str = "", instance_id: str | None = None,
        auth_headers: Mapping[str, str] | None = None,
    ):
        from agent_gateway.extensions_v2.business_models import FileEntries, FileRead, FileWritten, Rejected

        if value.target is not None:
            return Rejected("NOT_SUPPORTED", "managed file target selection is private")
        if value.operation not in {"upload", "download", "list"}:
            return Rejected("NOT_SUPPORTED", "unsupported managed file operation")
        current = value.options
        if not isinstance(current, Mapping):
            return Rejected("INVALID_ARGUMENT", "file options must be a mapping")
        if value.operation == "upload" and not isinstance(value.content, bytes):
            return Rejected("INVALID_ARGUMENT", "upload content must be bytes")
        if value.operation == "upload":
            normalized = normalize_agent_file_upload_path(
                value.path, dir_prefix=current.get("dir_prefix", ""), user_id=user_id,
            )
        else:
            normalized = normalize_agent_file_download_path(value.path)
        if value.operation == "download":
            offset = current.get("offset", 0)
            limit = current.get("limit", 65536)
            if not isinstance(offset, int) or not isinstance(limit, int):
                return Rejected("INVALID_ARGUMENT", "offset and limit must be integers")
            offset = max(offset, 0)
            limit = max(limit, 1)
        if value.operation == "list":
            depth = current.get("max_depth", 0)
            if not isinstance(depth, int):
                return Rejected("INVALID_ARGUMENT", "max_depth must be an integer")
            if depth < 0:
                raise AgentOSFileTransferError("max_depth must be >= 0", code="BAD_REQUEST")
        resolved, held = await self._resolve_file_runtime(
            user_id=user_id, agent_type=agent_type, session_id=session_id,
            instance_id=instance_id, acquire=True,
        )
        try:
            headers = build_auth_headers_from_mapping(auth_headers)
            if value.operation == "upload":
                payload = await self._backend.upload_agent_file(
                    resolved, normalized, value.content, auth_headers=headers,
                )
                return FileWritten(payload.get("path", normalized), payload)
            if value.operation == "download":
                chunk = await self._backend.download_agent_file(
                    resolved, normalized, offset=offset, limit=limit, auth_headers=headers,
                )
                return FileRead(chunk.data, {
                    "path": chunk.path, "offset": chunk.offset, "chunk_size": chunk.chunk_size,
                    "size": chunk.size, "content_type": chunk.content_type, "eof": chunk.eof,
                })
            entries = await self._backend.list_agent_files(
                resolved, normalized, recursive=bool(current.get("recursive", False)),
                max_depth=depth, auth_headers=headers,
            )
            return FileEntries(tuple(entries))
        except AgentFileError as exc:
            raise AgentOSFileTransferError(str(exc), code=exc.error_code) from exc
        finally:
            if held is not None:
                await self._agent_manager.release(held.key, expected_agent_id=held.info.agent_id)

    async def _managed_file_business(
        self, *, user_id: str, operation: str, path: str, content: bytes | None = None,
        options: Mapping[str, Any] | None = None, agent_type: str | None = None,
        session_id: str = "", instance_id: str | None = None,
        auth_headers: Mapping[str, str] | None = None,
    ) -> Any:
        from agent_gateway.extensions_v2.business_models import (
            BusinessContext, FileEntries, FileInput, FileRead, FileWritten, Rejected,
        )
        from agent_gateway.extensions_v2.business_runtime import invoke_business

        async def native(value):
            return await self._managed_file_native(
                value, user_id=user_id, agent_type=agent_type, session_id=session_id,
                instance_id=instance_id, auth_headers=auth_headers,
            )

        result = await invoke_business(
            "gateway.southbound_file",
            FileInput(
                BusinessContext(protocol="e2a", phase="southbound_file", principal_id=user_id,
                                session_id=session_id or None),
                operation, path, content, dict(options or {}),
            ),
            native,
        )
        if isinstance(result, Rejected):
            raise AgentOSFileTransferError(result.message, code=result.code)
        return result

    async def upload_container_file(
        self,
        *,
        user_id: str,
        path: str,
        content: bytes,
        dir_prefix: str = "",
        agent_type: str | None = None,
        session_id: str = "",
        instance_id: str | None = None,
        auth_headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Upload bytes into the user's agent container workspace.

        This client forwards bytes without a size cap. Gateway HTTP routes
        apply business upload admission; backend HTTP 413 is preserved as
        ``file_too_large``.
        """
        from agent_gateway.extensions_v2.business_models import FileWritten

        result = await self._managed_file_business(
            user_id=user_id, operation="upload", path=path, content=content,
            options={"dir_prefix": dir_prefix}, agent_type=agent_type, session_id=session_id,
            instance_id=instance_id, auth_headers=auth_headers,
        )
        if not isinstance(result, FileWritten):
            raise AgentOSFileTransferError("invalid upload result", code="INTERNAL_ERROR")
        if not isinstance(result.path, str) or not result.path:
            raise AgentOSFileTransferError("invalid upload result", code="INTERNAL_ERROR")
        metadata = result.metadata
        if not isinstance(metadata, Mapping) or not all(isinstance(key, str) for key in metadata):
            raise AgentOSFileTransferError("invalid upload metadata", code="INTERNAL_ERROR")
        try:
            payload = dict(metadata)
        except (TypeError, ValueError) as exc:
            raise AgentOSFileTransferError("invalid upload metadata", code="INTERNAL_ERROR") from exc
        # The authoritative written path wins over any metadata field of the same name.
        payload["path"] = result.path
        return payload


    async def download_container_file(
        self,
        *,
        user_id: str,
        path: str,
        offset: int = 0,
        limit: int = 65536,
        agent_type: str | None = None,
        session_id: str = "",
        instance_id: str | None = None,
        auth_headers: Mapping[str, str] | None = None,
    ) -> AgentFileDownloadChunk:
        """Download one chunk from the user's agent container."""
        from agent_gateway.extensions_v2.business_models import FileRead

        result = await self._managed_file_business(
            user_id=user_id, operation="download", path=path,
            options={"offset": offset, "limit": limit}, agent_type=agent_type, session_id=session_id,
            instance_id=instance_id, auth_headers=auth_headers,
        )
        if not isinstance(result, FileRead) or not isinstance(result.content, bytes):
            raise AgentOSFileTransferError("invalid download result", code="INTERNAL_ERROR")
        metadata = result.metadata
        if not isinstance(metadata, Mapping) or not all(isinstance(key, str) for key in metadata):
            raise AgentOSFileTransferError("invalid download metadata", code="INTERNAL_ERROR")
        try:
            return AgentFileDownloadChunk(data=result.content, **dict(metadata))
        except (TypeError, ValueError) as exc:
            raise AgentOSFileTransferError("invalid download metadata", code="INTERNAL_ERROR") from exc


    async def list_container_files(
        self,
        *,
        user_id: str,
        dir_path: str,
        recursive: bool = False,
        max_depth: int = 0,
        agent_type: str | None = None,
        session_id: str = "",
        instance_id: str | None = None,
        auth_headers: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """List files in a directory inside the user's agent container."""
        from agent_gateway.extensions_v2.business_models import FileEntries

        result = await self._managed_file_business(
            user_id=user_id, operation="list", path=dir_path,
            options={"recursive": recursive, "max_depth": max_depth},
            agent_type=agent_type, session_id=session_id, instance_id=instance_id,
            auth_headers=auth_headers,
        )
        if not isinstance(result, FileEntries):
            raise AgentOSFileTransferError("invalid list result", code="INTERNAL_ERROR")
        entries = result.entries
        if not isinstance(entries, (list, tuple)) or not all(
            isinstance(entry, Mapping) and all(isinstance(key, str) for key in entry)
            for entry in entries
        ):
            raise AgentOSFileTransferError("invalid list result", code="INTERNAL_ERROR")
        try:
            return [dict(entry) for entry in entries]
        except (TypeError, ValueError) as exc:
            raise AgentOSFileTransferError("invalid list result", code="INTERNAL_ERROR") from exc


    async def mkdir_container_dir(
        self,
        *,
        user_id: str,
        path: str,
        mode: str | None = None,
        recursive: bool = False,
        agent_type: str | None = None,
        session_id: str = "",
        instance_id: str | None = None,
        auth_headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Create a directory inside the user's agent container."""
        normalized_path = normalize_agent_file_download_path(path)
        if "\x00" in normalized_path:
            raise AgentOSFileTransferError("path must not contain NUL", code="BAD_REQUEST")
        resolved_instance_id, held_runtime = await self._resolve_file_runtime(
            user_id=user_id,
            agent_type=agent_type,
            session_id=session_id,
            instance_id=instance_id,
            acquire=True,
        )
        try:
            return await self._backend.mkdir_agent_dir(
                resolved_instance_id,
                normalized_path,
                mode=mode,
                recursive=bool(recursive),
                auth_headers=build_auth_headers_from_mapping(auth_headers),
            )
        except AgentFileError as exc:
            raise AgentOSFileTransferError(str(exc), code=exc.error_code) from exc
        finally:
            if held_runtime is not None:
                await self._agent_manager.release(held_runtime.key, expected_agent_id=held_runtime.info.agent_id)


    @staticmethod
    def _uses_websocket(agent_type: str) -> bool:
        """Builtin swarm requests use the AgentServer WebSocket connection."""
        return str(agent_type or "").strip().lower() == BUILTIN_AGENT_TYPE

    @property
    def max_instances_per_node(self) -> int:
        """单节点 agent 实例上限；0 = 不限制。创建前由生命周期逻辑读取。"""
        return self._max_instances_per_node

    @property
    def server_ready(self) -> bool:
        return self._server_ready and self._managed_control.server_ready

    async def connect(self, uri: str) -> None:
        await self._managed_control.connect(uri)
        self._closed = False
        self._server_ready = True
        self._ensure_idle_reaper_task()
        self._ensure_stale_cleanup_task()
        self._ensure_sandbox_probe_task()
        self._ensure_sandbox_inventory_task()
        for name, lifecycle in self._sandbox_lifecycles.items():
            self._schedule_retired_sandbox_cleanup(name, lifecycle)

    async def disconnect(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._server_ready = False
        await self._stop_idle_reaper_task()
        await self._stop_stale_cleanup_task()
        await self._stop_sandbox_probe_task()
        await self._stop_sandbox_inventory_task()
        # 取消所有挂起的延迟清理任务
        for task in self._pending_cleanups.values():
            if not task.done():
                task.cancel()
        self._pending_cleanups.clear()
        self._warmup_tasks.clear()
        for task in self._pre_reconnect_tasks.values():
            if not task.done():
                task.cancel()
        self._pre_reconnect_tasks.clear()
        for task in list(self._inflight_switches):
            if not task.done():
                task.cancel()
        await self._drain_background_tasks()
        if self._inflight_switches:
            await asyncio.gather(*list(self._inflight_switches), return_exceptions=True)
            self._inflight_switches.clear()
        # The client is no longer routable after disconnect; release per-user hints.
        self._current_agent_types.clear()
        await self._close_all_ws_clients()
        try:
            await self._managed_control.disconnect()
        finally:
            await self._registry.close()

    def set_or_update_server_config(
        self,
        *,
        config: dict[str, Any],
        env: dict[str, str] | None = None,
    ) -> None:
        if config:
            import copy
            self._channel_sync_generation += 1
            self._server_config = copy.deepcopy(config)
            self._last_channel_snapshot = {}
            # 全局配置变化后，已同步过的 sandbox 也必须重新收到 channel 快照。
            # 只清 _last_channel_snapshot 会让老 sandbox 因 synced 标记被跳过。
            self._channel_synced_sandboxes.clear()
            self._channel_sync_failures.clear()
        self._managed_control.set_or_update_server_config(config=config, env=env)

    def set_server_push_handler(
        self,
        handler: Callable[[dict[str, Any]], Awaitable[None]] | None,
    ) -> None:
        self._managed_control.set_server_push_handler(handler)
        self._ws_pool.set_push_handler(handler)

    async def resolve_web_endpoint(
        self,
        user_id: str,
        agent_type: str,
        protocol: str,
        *,
        acquire: bool = False,
        return_hold: bool = False,
        trace_id: str | None = None,
    ) -> str | tuple[str, Callable[[], Awaitable[None]]] | None:
        """Resolve the Environment frontend URL for an agent's Web UI.

        Reuses cached ``metadata.web_port`` and ``sandbox_id``. Missing READY
        runtime for a 3rd-agent creates the sandbox (single-flight). In-flight
        create raises :class:`AgentCreating` (proxy maps to 503 Retry-After).

        With ``acquire=True`` the runtime ``task_count`` is held so the idle
        reaper cannot delete the sandbox while HTTP/WS proxy is in flight.
        Callers must pair a non-``None`` return with :meth:`release_web_endpoint`.
        """
        uid = str(user_id or "").strip()
        if not uid:
            return None
        try:
            normalized = AgentRuntime.normalize_agent_type(agent_type)
        except ValueError:
            return None
        runtime = await self._agent_manager.get_agent(
            uid, normalized, acquire=acquire
        )
        # 仅当返回 endpoint 时，才把活动计数交给调用方；其余退出路径本次自行释放。
        held = bool(acquire and runtime is not None and runtime.is_ready())
        if runtime is None or not runtime.is_ready():
            if self._uses_websocket(normalized):
                return None
            try:
                runtime = await self._agent_manager.get_or_create_agent(
                    uid,
                    normalized,
                    creator=self._create_agent,
                    wait=False,
                    acquire=acquire,
                    trace_id=trace_id,
                )
                held = bool(acquire)
            except AgentRebuildPending:
                raise
            except AgentCreateFailed:
                raise
            except (
                AgentPreCreateError,
                AgentCreatingTimeout,
                AgentDeleted,
                AgentApiError,
                RegistryError,
            ) as exc:
                failure = classify_failure(exc)
                raise AgentCreateFailed(
                    format_failure(failure), failure=failure,
                ) from exc
            except ValueError:
                return None
        if runtime is None or not runtime.is_ready():
            await self._release_web_hold(runtime, held)
            return None
        sandbox_id = runtime.info.sandbox_id
        port = _web_port_from_runtime(runtime)
        if not sandbox_id or not port:
            await self._release_web_hold(runtime, held)
            return None
        # create 返回不代表端口就绪：按 sandbox_id 共享就绪结果，所有访问同一
        # 沙箱的请求都等到 running；确认后记入缓存，后续请求直接跳过。
        readiness_key = (sandbox_id, runtime.info.agent_id)
        if (
            not self._uses_websocket(normalized)
            and readiness_key not in self._web_ready_sandboxes
        ):
            try:
                await self._wait_environment_running(
                    sandbox_id,
                    user_id=uid,
                    session_id=str(runtime.info.metadata.get("session_id") or ""),
                    agent_type=normalized,
                    trace_id=trace_id or "",
                )
            except AgentApiError as exc:
                await self._cleanup_agent_on_instance_unavailable(runtime, exc=exc)
                await self._release_web_hold(runtime, held)
                return None
            except BaseException:
                await self._release_web_hold(runtime, held)
                raise
            if not await self._agent_manager.is_current(runtime):
                await self._release_web_hold(runtime, held)
                return None
            self._web_ready_sandboxes.add(readiness_key)
        if not await self._agent_manager.is_current(runtime):
            await self._release_web_hold(runtime, held)
            return None
        async def release_hold() -> None:
            await self._release_web_hold(runtime, held)

        protocol_name = str(protocol or "").strip().lower()
        if protocol_name == "http":
            endpoint = self._agent_http_url(sandbox_id, port)
            return (endpoint, release_hold) if return_hold else endpoint
        if protocol_name == "ws":
            endpoint = self._agent_web_ws_url(sandbox_id, port)
            return (endpoint, release_hold) if return_hold else endpoint
        await self._release_web_hold(runtime, held)
        return None

    async def _release_web_hold(
        self, runtime: AgentRuntime | None, held: bool
    ) -> None:
        """Release this call's activity hold when no endpoint is handed to the caller."""
        if held and runtime is not None:
            await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)

    async def release_web_endpoint(self, user_id: str, agent_type: str) -> None:
        """Drop one web-proxy task hold taken by ``resolve_web_endpoint``."""
        uid = str(user_id or "").strip()
        if not uid:
            return
        try:
            normalized = AgentRuntime.normalize_agent_type(agent_type)
        except ValueError:
            return
        runtime = await self._agent_manager.get_agent(uid, normalized)
        if runtime is None:
            return
        await self._agent_manager.release(runtime.key)

    def _agent_ws_url(self, instance_id: str, agent_port: int) -> str:
        return self._managed_control.ws_url(instance_id, agent_port)

    def _agent_http_url(self, instance_id: str, agent_port: int) -> str:
        return self._managed_control.http_url(instance_id, agent_port)

    def _agent_web_ws_url(self, instance_id: str, agent_port: int) -> str:
        return self._managed_control.web_ws_url(instance_id, agent_port)

    async def _connect_ws_until_ready(
        self,
        *,
        instance_id: str,
        agent_port: int,
        user_id: str = "",
        session_id: str = "",
        agent_type: str = "",
        trace_id: str = "",
    ) -> WebSocketAgentServerClient:
        uri = self._agent_ws_url(instance_id, agent_port)
        headers = self._managed_control.ws_headers(trace_id or None)
        return await self._ws_pool.connect_until_ready(
            uri, headers=headers,
            timeout=ws_connect_ready_timeout_seconds(),
            interval=ws_connect_retry_interval_seconds(),
            retryable=_is_ws_connect_retryable,
            on_connected=lambda client: self._register_ws_disconnect_handler(
                client, user_id=user_id, session_id=session_id,
                agent_type=agent_type, instance_id=instance_id,
            ),
            context=dict(user_id=user_id, session_id=session_id, sandbox_id=instance_id,
                         agent_type=agent_type, instance=instance_id, trace_id=extract_trace_id(headers)),
            strict_headers=self._strict_ws_headers,
            jitter=True,
        )

    async def _wait_environment_running(
        self,
        instance_id: str,
        *,
        user_id: str = "",
        session_id: str = "",
        agent_type: str = "",
        trace_id: str = "",
    ) -> dict[str, Any]:
        """GET /api/agent/:id until Environment reports ``status=running``.

        Create 端口探针成功后实例才 running；在此之前连 WS/SSH 会失败，
        且 node_ip / sandbox_ip 通常也尚未写入。返回最后一次 GET 的
        instance dict，供注册中心 placement PATCH 使用。
        Test doubles without ``wait_until_running`` fall back to one GET.
        """
        poll_trace_id = str(trace_id or "").strip() or current_trace_id()
        if not poll_trace_id:
            poll_trace_id = bind_southbound_trace_id()
        log_agentos(
            logger,
            logging.DEBUG,
            "agent.instance.wait_running",
            user_id=user_id,
            session_id=session_id,
            sandbox_id=instance_id,
            agent_type=agent_type,
            instance=instance_id,
            trace_id=poll_trace_id,
        )
        return await self._managed_control.wait_until_running(instance_id, trace_id=poll_trace_id)

    async def _consume_running_observation(
        self, info: AgentInfo, consumer: str, *, trace_id: str = "",
    ) -> dict[str, Any] | None:
        """Return one readiness observation for a sandbox generation.

        Only a registration observation may be reused by a later websocket
        consumer: registration PATCHes the registry placement from the returned
        instance dict, so it must always read fresh instance IPs instead of
        inheriting a websocket observation. Callers receive a copy, so the
        cached observation cannot be mutated. ``wait_until_running`` may resolve
        without an instance dict; that value is passed through unchanged.
        """
        instance_id = str(info.sandbox_id or "").strip()
        key = (instance_id, getattr(info, "agent_id", None))
        observations = getattr(self, "_running_observations", None)
        if observations is None:
            observations = self._running_observations = {}
        observation = observations.setdefault(key, _RunningObservation())
        async with observation.lock:
            reusable = (
                consumer == "websocket"
                and observation.info is not None
                and "websocket" not in observation.consumers
            )
            if not reusable:
                observation.info = None
                observation.consumers.clear()
                observation.info = await self._wait_environment_running(
                    instance_id,
                    user_id=str(info.user_id or ""),
                    session_id=str(info.metadata.get("session_id") or ""),
                    agent_type=str(info.agent_type or ""),
                    trace_id=trace_id,
                )
            observation.consumers.add(consumer)
            current = observation.info
            return dict(current) if isinstance(current, Mapping) else current

    async def _get_ws_client(
        self, runtime: AgentRuntime, *, trace_id: str | None = None,
    ) -> WebSocketAgentServerClient:
        """获取（或建立）到该 agent instance 的 WS 直连，不走 invoke 链路.

        create 后先 GET 等到 status=running（端口探针成功），再连 WS。
        冷启动代理仍可能 502：对可重试错误做就绪等待。
        同一 instance 的并发首连合并到一个 Future，避免多路同时打 502。
        """
        info = runtime.info
        instance_id = str(info.sandbox_id or "").strip()
        if not instance_id:
            raise ValueError(
                f"agent has no sandbox instance for ws connect: "
                f"user={info.user_id} agent_type={info.agent_type}"
            )
        raw_port = info.metadata.get("agent_port")
        try:
            agent_port = int(raw_port)
        except (TypeError, ValueError):
            raise ValueError(
                f"agent has no agent_port metadata for ws connect: "
                f"instance={instance_id} agent_type={info.agent_type}"
            ) from None

        started = time.monotonic()

        async def validate() -> None:
            if not await self._agent_manager.is_current(runtime):
                raise AgentDeleted("sandbox retired before connecting")

        async def connect(validate_attempt) -> WebSocketAgentServerClient:
            preparation = self._preparation_traces.get(instance_id)
            current = current_request_trace()
            owner = preparation.operation if preparation is not None else None
            is_owner = preparation is not None and preparation.owner_task is asyncio.current_task()
            if owner is not None and is_owner:
                scope = bind_request_trace(owner)
            elif owner is not None:
                scope = trace_operation("gw.agent.ws.prepare", links=[owner])
            else:
                scope = bind_request_trace(current) if current is not None else nullcontext()
            with scope:
                await self._consume_running_observation(info, "websocket", trace_id=trace_id or "")
                await validate_attempt()
                return await self._connect_ws_until_ready(
                    instance_id=instance_id,
                    agent_port=agent_port,
                    user_id=str(info.user_id or ""),
                    session_id=str(info.metadata.get("session_id") or ""),
                    agent_type=str(info.agent_type or ""),
                    trace_id=trace_id or "",
                )

        def on_failure(exc: BaseException) -> None:
            cancelled = isinstance(exc, asyncio.CancelledError)
            outcome = ("cancelled" if cancelled else
                       "timeout" if isinstance(exc, (TimeoutError, AgentTimeoutError)) else "failed")
            preparation = self._preparation_traces.get(instance_id)
            if preparation is not None and preparation.owner_task is asyncio.current_task():
                preparation.operation.record_outcome(outcome, reason="ws_cancelled" if cancelled else type(exc).__name__)
                self._preparation_ready(instance_id, confirmed=False)
            if preparation is not None and preparation.owner_task is not None and preparation.owner_task.done():
                self._preparation_owner_done(instance_id, preparation, preparation.owner_task)
            if cancelled:
                log_agentos(
                    logger, logging.WARNING, "agent.ws.leader.cancelled",
                    user_id=str(info.user_id or ""), session_id=str(info.metadata.get("session_id") or ""),
                    sandbox_id=instance_id, agent_type=str(info.agent_type or ""), instance=instance_id,
                    error=type(exc).__name__, latency_ms=int((time.monotonic() - started) * 1000),
                )

        client = await self._ws_pool.get(
            instance_id, validate=validate, connect=connect,
            retired_error=lambda: AgentDeleted("sandbox retired while connecting"),
            on_failure=on_failure,
        )
        self._observe_ws_ready(instance_id, client)
        return client

    async def _close_ws_client(self, instance_id: str | None) -> None:
        await self._ws_pool.close(instance_id)

    async def _close_all_ws_clients(self) -> None:
        await self._ws_pool.close_all()

    def _register_ws_disconnect_handler(
        self,
        client: Any,
        *,
        user_id: str,
        session_id: str,
        agent_type: str,
        instance_id: str,
    ) -> None:
        """注册南向实例 WS 断连通知；test double 无该接口时静默跳过。"""
        setter = getattr(client, "set_disconnect_handler", None)
        if not callable(setter):
            return

        async def _on_ws_closed(exc: BaseException) -> None:
            await self._handle_agent_ws_closed(client, user_id=user_id, session_id=session_id, agent_type=agent_type,
                                               instance_id=instance_id, reason=type(exc).__name__)

        setter(_on_ws_closed)

    async def _handle_agent_ws_closed(
        self,
        client: Any,
        *,
        user_id: str,
        session_id: str,
        agent_type: str,
        instance_id: str,
        reason: str,
    ) -> None:
        """南向实例 WS 断开：摘除死 client，在线时后台预重连，离线时排延迟清理。

        清理复用北向断连的 :meth:`_delayed_cleanup`（连接数复核 → task_count 复核 → pop_if_idle
        in-flight 请求持有 task_count 时会拒绝删除），不走 ``_cleanup_agent_on_network_failure``
        强制路径——WS开不代表沙箱有问题（Environment 代理抖动 / supervisor 拉起中），强制清理会误杀可恢复实例。
        """
        if self._closed:
            # 关停期：_close_all_ws_clients 走正常 disconnect()，不应有事件；
            # 即使有也不触发清理
            return
        # 摘除死 client：仅当缓存中仍是该 client（可能已被正常摘除或替换）。
        # 下个请求走 _get_ws_client 正常重建，避免误用死连接。
        await self._ws_pool.discard(instance_id, client)
        log_agentos(logger, logging.WARNING, "agent.ws.closed", user_id=user_id, session_id=session_id,
                    sandbox_id=instance_id, agent_type=agent_type, instance=instance_id, reason=reason)
        if self._agent_manager.get_user_connection_count(user_id) > 0:
            # 用户在线：后台提前重连，避免下一条消息承担冷启动延迟。必须放在
            # “延迟清理总开关”之前，关闭延迟清理的部署也要享受预重连。
            await self._schedule_pre_reconnect(
                user_id=user_id,
                session_id=session_id,
                agent_type=agent_type,
                instance_id=instance_id,
            )
            log_agentos(logger, logging.INFO, "agent.ws.cleanup.skip_online", user_id=user_id,
                        session_id=session_id, sandbox_id=instance_id, agent_type=agent_type, instance=instance_id)
            return
        if self._disconnect_cleanup_timeout_seconds <= 0:
            # 与北向断连同一开关：<=0 关闭延迟清理路径
            return
        existing = self._pending_cleanups.get(user_id)
        if existing is not None and not existing.done():
            return
        log_agentos(logger, logging.INFO, "agent.ws.cleanup.scheduled", user_id=user_id, session_id=session_id,
                    sandbox_id=instance_id, agent_type=agent_type, instance=instance_id,
                    wait_s=f"{self._disconnect_cleanup_timeout_seconds:.0f}s")
        with bind_request_trace(None):
            task = asyncio.create_task(
                self._delayed_cleanup(user_id),
                name=f"agentos-ws-closed-cleanup-{user_id[:24]}",
            )
        self._pending_cleanups[user_id] = task
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _agent_key_values(self, session_id: str) -> dict[str, str] | None:
        if "session_id" in self._agent_manager.key_fields and session_id:
            return {"session_id": session_id}
        return None

    async def _schedule_pre_reconnect(
        self,
        *,
        user_id: str,
        session_id: str,
        agent_type: str,
        instance_id: str,
    ) -> None:
        """Schedule one best-effort background reconnect for an online sandbox."""
        if self._closed or not instance_id or not self._uses_websocket(agent_type):
            return
        existing = self._pre_reconnect_tasks.get(instance_id)
        if existing is not None and not existing.done():
            return
        try:
            runtime = await self._agent_manager.get_agent(
                user_id, agent_type,
                key_values=self._agent_key_values(session_id),
            )
        except Exception as exc:  # noqa: BLE001 - scheduling must not affect disconnect handling
            log_agentos(
                logger,
                logging.WARNING,
                "agent.ws.pre_reconnect.schedule_fail",
                user_id=user_id,
                session_id=session_id,
                sandbox_id=instance_id,
                agent_type=agent_type,
                instance=instance_id,
                error=type(exc).__name__,
            )
            return
        if (
            runtime is None
            or not runtime.is_ready()
            or runtime.info.sandbox_id != instance_id
        ):
            return
        with bind_request_trace(None):
            task = asyncio.create_task(
                self._pre_reconnect_impl(
                    user_id=user_id,
                    session_id=session_id,
                    agent_type=agent_type,
                    instance_id=instance_id,
                    expected_agent_id=runtime.info.agent_id,
                ),
                name=f"agentos-pre-reconnect-{instance_id[:24]}",
            )
        self._pre_reconnect_tasks[instance_id] = task
        self._background_tasks.add(task)

        def _on_done(done: asyncio.Task[None]) -> None:
            self._background_tasks.discard(done)
            if self._pre_reconnect_tasks.get(instance_id) is done:
                self._pre_reconnect_tasks.pop(instance_id, None)

        task.add_done_callback(_on_done)
        log_agentos(
            logger,
            logging.INFO,
            "agent.ws.pre_reconnect.scheduled",
            user_id=user_id,
            session_id=session_id,
            sandbox_id=instance_id,
            agent_type=agent_type,
            instance=instance_id,
        )

    async def _pre_reconnect_impl(
        self,
        *,
        user_id: str,
        session_id: str,
        agent_type: str,
        instance_id: str,
        expected_agent_id: str,
    ) -> None:
        """Reconnect once after rechecking shutdown, online state and generation."""
        try:
            await asyncio.sleep(random.uniform(0.0, _PRE_RECONNECT_MAX_DELAY_SECONDS))
            async with self._pre_reconnect_semaphore:
                if self._closed:
                    return
                if self._agent_manager.get_user_connection_count(user_id) <= 0:
                    self._log_pre_reconnect_skip(
                        user_id, session_id, agent_type, instance_id, "user_offline",
                    )
                    return
                runtime = await self._agent_manager.get_agent(
                    user_id, agent_type,
                    key_values=self._agent_key_values(session_id),
                )
                if runtime is None or not runtime.is_ready():
                    self._log_pre_reconnect_skip(
                        user_id, session_id, agent_type, instance_id, "no_runtime",
                    )
                    return
                if (
                    runtime.info.agent_id != expected_agent_id
                    or runtime.info.sandbox_id != instance_id
                ):
                    self._log_pre_reconnect_skip(
                        user_id, session_id, agent_type, instance_id, "generation_changed",
                    )
                    return
                with unsampled_background_trace("gw.agent.ws.pre_reconnect"):
                    await self._get_ws_client(runtime)
            log_agentos(
                logger,
                logging.INFO,
                "agent.ws.pre_reconnect.ok",
                user_id=user_id,
                session_id=session_id,
                sandbox_id=instance_id,
                agent_type=agent_type,
                instance=instance_id,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - background recovery is best-effort only
            log_agentos(
                logger,
                logging.WARNING,
                "agent.ws.pre_reconnect.fail",
                user_id=user_id,
                session_id=session_id,
                sandbox_id=instance_id,
                agent_type=agent_type,
                instance=instance_id,
                error=type(exc).__name__,
            )

    @staticmethod
    def _log_pre_reconnect_skip(
        user_id: str,
        session_id: str,
        agent_type: str,
        instance_id: str,
        reason: str,
    ) -> None:
        log_agentos(
            logger,
            logging.INFO,
            "agent.ws.pre_reconnect.skip",
            user_id=user_id,
            session_id=session_id,
            sandbox_id=instance_id,
            agent_type=agent_type,
            instance=instance_id,
            reason=reason,
        )

    async def _resolve_business_target(self, envelope: E2AEnvelope) -> AgentRuntime:
        from agent_gateway.extensions_v2.business_models import (
            BusinessContext, CancelInput, Rejected, ResolvedTarget, TargetInput, TargetRef, TargetSpec,
        )
        from agent_gateway.extensions_v2.business_runtime import invoke_business

        value = TargetInput(
            context=BusinessContext(
                protocol=str(envelope.channel or "e2a"), phase="southbound_target",
                principal_id=self._extract_user_id(envelope),
                session_id=envelope.session_id or None,
            ),
            purpose=envelope.method,
            target=TargetSpec(transport="websocket"),
        )
        registry = {}
        selected = None

        async def native(current: TargetInput) -> ResolvedTarget | Rejected:
            spec = current.target
            if spec is not None and not isinstance(spec, TargetSpec):
                return Rejected("INVALID_ARGUMENT", "target specification must be a TargetSpec")
            if current.purpose != value.purpose or (
                spec is not None and (
                    spec.instance_id is not None or spec.service_url is not None
                    or spec.transport not in (None, "websocket")
                    or spec.credential_ref is not None or spec.attributes
                )
            ):
                return Rejected("NOT_SUPPORTED", "managed routing only supports its scoped websocket target")
            if not isinstance(current.create, bool):
                return Rejected("INVALID_ARGUMENT", "creation policy must be boolean")
            if current.create:
                runtime = await self._resolve_agent(envelope, acquire=True, ws_ready=True)
            else:
                runtime = await self._agent_manager.get_agent(
                    self._extract_user_id(envelope), self._extract_agent_type(envelope),
                    key_values=self._agent_key_values(envelope.session_id), acquire=True,
                )
            if runtime is None or not runtime.is_ready():
                # Neither resolver acquires a task for a runtime that is not
                # READY, so an unready snapshot must not be released here.
                return Rejected("NOT_FOUND", "no ready managed target exists")
            reference = TargetRef(uuid.uuid4().hex)
            description = TargetSpec(instance_id=runtime.info.sandbox_id, transport="websocket")
            registry[reference.token] = (runtime, description)
            return ResolvedTarget(description, reference)

        async def cancel_native(current):
            # The ops executor passes no timeout, so the AgentServer default applies.
            result, _ = await self._send_cancel_native(current, envelope)
            return result

        # ``gateway.southbound_file`` stays unbound on purpose: container file
        # access needs the HTTP route's upload admission and auth headers, which
        # this envelope-scoped boundary does not carry.
        try:
            result = await invoke_business(
                "gateway.southbound_target", value, native,
                operations={
                    "gateway.southbound_cancel": (CancelInput(value.context, source="managed_router"), cancel_native),
                },
            )
            if isinstance(result, Rejected):
                raise BusinessRejected(result.code, result.message)
            if not isinstance(result, ResolvedTarget) or not isinstance(result.reference, TargetRef):
                raise BusinessRejected("INVALID_ARGUMENT", "invalid managed target reference")
            bound = registry.get(result.reference.token)
            if bound is None:
                raise BusinessRejected("FORBIDDEN", "target reference is not bound to this invocation")
            if result.target != bound[1]:
                raise BusinessRejected("NOT_SUPPORTED", "unregistered managed target specification")
            selected = result.reference.token
            return bound[0]
        finally:
            for reference, (runtime, _) in registry.items():
                if reference != selected:
                    await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)
            registry.clear()

    async def _send_request_native(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> AgentResponse:
        # 3rdagent.list / 3rdagent.switch are handled by Gateway ThirdAgent
        # (TUI local_handler), not via E2A send_request.
        if self._is_ssh_relay_request(envelope):
            return await self._handle_ssh_relay(envelope)
        await self._inject_external_cli_agents(envelope)

        # chat.interrupt（含断连延迟 cancel）不得冷启动沙箱：没有就绪的
        # builtin 实例时直接视为成功 no-op，避免与断连清理竞态重建出孤儿沙箱。
        if self._is_cancel_method(envelope):
            return await self._send_cancel_business(envelope, timeout=timeout)
        elif self._is_connection_cleanup_method(envelope):
            # webui.connection.closed 只清理已有 AgentServer 进程内的连接级视图；
            # 没有 READY 实例时直接成功 no-op，不得为清理通知冷启动新沙箱。
            try:
                runtime = await self._agent_manager.get_agent(
                    self._extract_user_id(envelope),
                    self._extract_agent_type(envelope),
                    key_values=self._agent_key_values(envelope.session_id),
                    acquire=True,
                )
            except ValueError:
                return self._connection_closed_noop_response(envelope)
            if runtime is None or not runtime.is_ready():
                return self._connection_closed_noop_response(envelope)
        else:
            try:
                runtime = await self._resolve_business_target(envelope)
            except BusinessRejected as exc:
                self._log_route("route.error", envelope, level=logging.WARNING, error=str(exc))
                return self._routing_error_response(envelope, exc.message, code=exc.code)
            except AgentDeleted as exc:
                error = f"agent instance unavailable: {exc}"
                self._log_route("route.error", envelope, level=logging.WARNING, error=error)
                return self._routing_error_response(envelope, error)
            except (ValueError, AgentCreatingTimeout, AgentCreateFailed) as exc:
                self._log_route("route.error", envelope, level=logging.WARNING, error=str(exc))
                return self._routing_error_response(envelope, str(exc))
        try:
            runtime.attach_to_envelope(envelope)
            if not self._uses_websocket(runtime.info.agent_type):
                return self._routing_error_response(
                    envelope,
                    f"agent_type={runtime.info.agent_type} does not use websocket; "
                    "use 3rdagent.switch / SSH",
                )
            # create 后通过 ADX Ingress WS 代理直连 instance，不走 invoke。
            try:
                ws_client = await self._get_ws_client(runtime)
            except ValueError as exc:
                self._log_route(
                    "route.error",
                    envelope,
                    runtime,
                    level=logging.WARNING,
                    error=str(exc),
                )
                return self._routing_error_response(envelope, str(exc))
            except AgentDeleted as exc:
                error = f"agent instance unavailable: {exc}"
                self._log_route(
                    "route.error", envelope, runtime, level=logging.WARNING, error=error
                )
                return self._routing_error_response(envelope, error)
            except AgentApiError as exc:
                # wait_until_running 确认实例不存在/停止（管理面删除沙箱、实例残留
                # stopped 等）：不属于网络错误 token，但同为"沙箱不可用"的硬证据，
                # 走同款删除重建流程并打独立日志，避免 runtime 永久卡在死沙箱上。
                error = f"agent instance unavailable: {exc}"
                self._log_route(
                    "route.error", envelope, runtime, level=logging.WARNING, error=error
                )
                await self._cleanup_agent_on_instance_unavailable(runtime, exc=exc)
                return self._routing_error_response(envelope, error)
            except Exception as exc:
                if not _is_agent_network_error(exc):
                    raise
                error = f"agent server unreachable: {exc}"
                self._log_route(
                    "route.error", envelope, runtime, level=logging.WARNING, error=error
                )
                await self._cleanup_agent_on_network_failure(
                    runtime, reason=type(exc).__name__
                )
                return self._routing_error_response(envelope, error)
            if envelope.method != ReqMethod.JIUWENMATE_CHANNEL_CONFIG_SYNC.value:
                await self._sync_channel_config_for_runtime(runtime, ws_client)
            self._log_route("route.unary", envelope, runtime)
            try:
                return await ws_client.send_request(envelope, timeout=timeout)
            except Exception as exc:
                if not _is_agent_network_error(exc):
                    raise
                error = f"agent server request failed: {exc}"
                self._log_route(
                    "route.error", envelope, runtime, level=logging.WARNING, error=error
                )
                await self._cleanup_agent_on_network_failure(
                    runtime, reason=type(exc).__name__
                )
                return self._routing_error_response(envelope, error)
        finally:
            await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)

    async def _sync_channel_config_for_runtime(
        self,
        runtime: AgentRuntime,
        ws_client: WebSocketAgentServerClient,
    ) -> None:
        """Send the current channel snapshot once to a newly used builtin AS."""
        if runtime.info.agent_type != BUILTIN_AGENT_TYPE:
            return
        sandbox_id = str(runtime.info.sandbox_id or "").strip()
        if not sandbox_id or sandbox_id in self._channel_synced_sandboxes:
            return
        if self._channel_sync_failures.get(sandbox_id, 0) >= _CHANNEL_SYNC_FAILURE_LIMIT:
            return
        channels = merge_channel_snapshots(
            self._server_config.get("channels"),
            self._last_channel_snapshot,
        )
        if not channels:
            return

        generation = self._channel_sync_generation
        envelope = E2AEnvelope(
            request_id=uuid.uuid4().hex,
            channel="web",
            user_id=runtime.info.user_id,
            method=ReqMethod.JIUWENMATE_CHANNEL_CONFIG_SYNC.value,
            params={"channels": channels},
        )
        runtime.attach_to_envelope(envelope)
        try:
            response = await ws_client.send_request(envelope, timeout=5.0)
        except Exception as exc:  # noqa: BLE001 - retry on the next request
            if generation == self._channel_sync_generation:
                self._record_channel_sync_failure(sandbox_id)
            logger.warning(
                "[ChannelSync] initial sync failed user=%s: %s",
                runtime.info.user_id,
                type(exc).__name__,
            )
            return
        if not getattr(response, "ok", False):
            if generation == self._channel_sync_generation:
                self._record_channel_sync_failure(sandbox_id)
            logger.warning(
                "[ChannelSync] initial sync rejected user=%s",
                runtime.info.user_id,
            )
            return
        if generation != self._channel_sync_generation:
            return
        self._channel_sync_failures.pop(sandbox_id, None)
        self._channel_synced_sandboxes.add(sandbox_id)

    def _record_channel_sync_failure(self, sandbox_id: str) -> None:
        failures = self._channel_sync_failures.get(sandbox_id, 0) + 1
        self._channel_sync_failures[sandbox_id] = failures
        if failures == _CHANNEL_SYNC_FAILURE_LIMIT:
            logger.warning(
                "[ChannelSync] initial sync disabled after %d failures sandbox=%s",
                failures,
                sandbox_id,
            )

    async def update_channel_config(self, channels: dict[str, Any]) -> bool:
        return await self.sync_channel_config(channels)

    async def sync_channel_config(self, channels: Mapping[str, Any]) -> bool:
        """Push one global channel snapshot to every ready builtin AS."""
        if not isinstance(channels, Mapping) or not channels:
            return False
        changes = select_channel_snapshot(channels)
        if not changes:
            return False
        snapshot = merge_channel_snapshots(
            self._server_config.get("channels"),
            self._last_channel_snapshot,
            changes,
        )
        if not snapshot:
            return False
        generation = self._channel_sync_generation
        try:
            runtimes = await self._agent_manager.list_all_agents()
        except Exception:  # noqa: BLE001
            logger.warning("[ChannelSync] cannot enumerate AgentOS runtimes", exc_info=True)
            return False

        targets = [
            runtime for runtime in runtimes
            if runtime.is_ready() and runtime.info.agent_type == BUILTIN_AGENT_TYPE
        ]
        if not targets:
            if generation == self._channel_sync_generation:
                self._last_channel_snapshot = snapshot
                return True
            return False

        async def send_one(runtime: AgentRuntime) -> bool:
            envelope = E2AEnvelope(
                request_id=uuid.uuid4().hex,
                channel="web",
                user_id=runtime.info.user_id,
                method=ReqMethod.JIUWENMATE_CHANNEL_CONFIG_SYNC.value,
                params={"channels": changes},
            )
            runtime.attach_to_envelope(envelope)
            ws_client = await self._get_ws_client(runtime)
            response = await ws_client.send_request(envelope, timeout=5.0)
            if not getattr(response, "ok", False):
                logger.warning(
                    "[ChannelSync] AgentOS AS rejected channel snapshot user=%s",
                    runtime.info.user_id,
                )
                return False
            if generation == self._channel_sync_generation:
                sandbox_id = str(runtime.info.sandbox_id or "").strip()
                if sandbox_id:
                    self._channel_sync_failures.pop(sandbox_id, None)
                    self._channel_synced_sandboxes.add(sandbox_id)
            return True

        results = await asyncio.gather(
            *(send_one(runtime) for runtime in targets),
            return_exceptions=True,
        )
        if generation != self._channel_sync_generation:
            # 配置在 fanout 期间又被保存：让最新一代的 fanout 决定最终状态。
            return False
        failed = sum(result is not True for result in results)
        if failed:
            # 失败 target 不能继续保留“已同步”标记，否则后续请求不会重试。
            for runtime, result in zip(targets, results):
                if result is True:
                    continue
                sandbox_id = str(runtime.info.sandbox_id or "").strip()
                if sandbox_id:
                    self._channel_synced_sandboxes.discard(sandbox_id)
            logger.warning(
                "[ChannelSync] AgentOS fanout partial failure: %d/%d",
                failed, len(targets),
            )
        else:
            self._last_channel_snapshot = snapshot
        return failed == 0

    async def _send_request_stream_native(
        self, envelope: E2AEnvelope
    ) -> AsyncIterator[AgentResponseChunk]:
        await self._inject_external_cli_agents(envelope)
        try:
            runtime = await self._resolve_business_target(envelope)
        except BusinessRejected as exc:
            self._log_route("route.error", envelope, level=logging.WARNING, error=str(exc))
            yield self._routing_error_chunk(envelope, exc.message, code=exc.code)
            return
        except AgentDeleted as exc:
            error = f"agent instance unavailable: {exc}"
            self._log_route("route.error", envelope, level=logging.WARNING, error=error)
            yield self._routing_error_chunk(envelope, error)
            return
        except (ValueError, AgentCreatingTimeout, AgentCreateFailed) as exc:
            self._log_route("route.error", envelope, level=logging.WARNING, error=str(exc))
            yield self._routing_error_chunk(envelope, str(exc))
            return
        try:
            runtime.attach_to_envelope(envelope)
            if not self._uses_websocket(runtime.info.agent_type):
                yield self._routing_error_chunk(
                    envelope,
                    f"agent_type={runtime.info.agent_type} does not use websocket; "
                    "use 3rdagent.switch / SSH",
                )
                return
            # create 后通过 ADX Ingress WS 代理直连 instance，不走 invoke。
            try:
                ws_client = await self._get_ws_client(runtime)
            except ValueError as exc:
                self._log_route(
                    "route.error",
                    envelope,
                    runtime,
                    level=logging.WARNING,
                    error=str(exc),
                )
                yield self._routing_error_chunk(envelope, str(exc))
                return
            except AgentDeleted as exc:
                error = f"agent instance unavailable: {exc}"
                self._log_route(
                    "route.error", envelope, runtime, level=logging.WARNING, error=error
                )
                yield self._routing_error_chunk(envelope, error)
                return
            except AgentApiError as exc:
                # wait_until_running 确认实例不存在/停止：同 send_request 分支，
                # 走删除重建流程并打独立日志，避免 runtime 永久卡在死沙箱上。
                error = f"agent instance unavailable: {exc}"
                self._log_route(
                    "route.error", envelope, runtime, level=logging.WARNING, error=error
                )
                await self._cleanup_agent_on_instance_unavailable(runtime, exc=exc)
                yield self._routing_error_chunk(envelope, error)
                return
            except Exception as exc:
                if not _is_agent_network_error(exc):
                    raise
                error = f"agent server unreachable: {exc}"
                self._log_route(
                    "route.error", envelope, runtime, level=logging.WARNING, error=error
                )
                await self._cleanup_agent_on_network_failure(
                    runtime, reason=type(exc).__name__
                )
                yield self._routing_error_chunk(envelope, error)
                return
            if envelope.method != ReqMethod.JIUWENMATE_CHANNEL_CONFIG_SYNC.value:
                await self._sync_channel_config_for_runtime(runtime, ws_client)
            self._log_route("route.stream", envelope, runtime)
            try:
                async with aclosing(ws_client.send_request_stream(envelope)) as stream:
                    async for chunk in stream:
                        yield chunk
            except Exception as exc:
                if not _is_agent_network_error(exc):
                    raise
                error = f"agent server request failed: {exc}"
                self._log_route(
                    "route.error", envelope, runtime, level=logging.WARNING, error=error
                )
                await self._cleanup_agent_on_network_failure(
                    runtime, reason=type(exc).__name__
                )
                yield self._routing_error_chunk(envelope, error)
                return
        finally:
            await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)

    # ---------- external_cli_agents injection for team chat send ----------

    async def _inject_external_cli_agents(self, envelope: E2AEnvelope) -> None:
        """Inject ``external_cli_agents`` into params for team chat send.

        When the request is a team-mode chat send, fetches registered
        3rd-party agents from the registry and constructs
        ``external_cli_agents`` with SSH transport info for each, so the
        builtin agent (inside the container) can SSH into each 3rd-party
        agent through the gateway's northbound SSH channel.
        """
        if not _is_team_mode(envelope.params):
            return
        user_id = str(envelope.user_id or "").strip()
        if not user_id:
            return
        ssh_fields = self._ssh_endpoint_fields()
        if ssh_fields is None:
            logger.warning(
                "[AgentOSRouter] skip external_cli_agents: ssh endpoint unavailable"
            )
            return
        try:
            images = await self._registry.list_user_images(user_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[AgentOSRouter] list_user_images failed: %s", exc)
            return
        key_file = self._resolve_ssh_key_file(user_id)
        agents: list[dict[str, Any]] = []
        for image in images:
            agent_type = str(
                (image.metadata or {}).get("agent_type") or image.image_name or ""
            ).strip()
            if not agent_type or not is_third_party_agent_type(agent_type):
                continue
            agents.append(
                {
                    "cli_agent": agent_type,
                    "ssh_transport": {
                        "host": ssh_fields["ssh_ip"],
                        "port": ssh_fields["ssh_port"],
                        "username": user_id,
                        "agent": False,
                        "key_file": key_file,
                        "disable_host_key_check": False,
                        "use_exec": False
                    },
                }
            )
        if agents:
            params = envelope.params if isinstance(envelope.params, dict) else {}
            params["external_cli_agents"] = agents
            logger.info(
                "[AgentOSRouter] injected external_cli_agents: user=%s count=%d",
                user_id,
                len(agents),
            )

    def _resolve_ssh_key_file(self, user_id: str) -> str:
        """Resolve the SSH key file path for external_cli_agents."""
        keys_dir_template = DEFAULT_CLIENT_KEYS_DIR
        if self._ssh_relay is not None:
            keys_dir_template = self._ssh_relay.client_keys_dir
        keys_dir = resolve_client_keys_dir(keys_dir_template, user_id)
        return str(keys_dir / "id_ed25519")

    async def thirdagent_list(
        self,
        *,
        user_id: str,
        current_agent_type: str = "",
        access_mode: str = "",
    ) -> dict[str, Any]:
        """Handle ``3rdagent.list``: list switchable third-party agent images.

        Each agent includes ``cmd``. TUI requests pass ``access_mode="tui"``
        so ``cmd`` is taken from the registry row whose ``name`` is ``tui``.
        """
        uid = str(user_id or "").strip()
        if not uid:
            return {
                "ok": False,
                "error": "user_id is required for AgentOS routing",
                "code": "BAD_REQUEST",
            }
        mode = str(access_mode or "").strip()
        images = await self._registry.list_user_images(uid)
        agents: list[dict[str, Any]] = []
        for image in images:
            meta = dict(image.metadata or {})
            name = str(meta.get("name") or image.image_name or "").strip()
            agent_type = str(meta.get("agent_type") or name).strip()
            if not agent_type:
                continue
            agents.append(
                {
                    "agent_type": agent_type,
                    "cmd": cmd_for_access_mode(meta.get("access_mode"), mode),
                    # Gateway northbound port (registry access_mode web_svc_port).
                    "port": _web_svc_port(meta),
                }
            )
        current = (
            str(current_agent_type or "").strip()
            or self.get_current_agent_type(uid)
        )
        return {
            "ok": True,
            "payload": {
                "agents": agents,
                "current_agent_type": current,
            },
        }

    def _ssh_endpoint_fields(self) -> dict[str, Any] | None:
        """Northbound ``channels.ssh`` listen ip/port, or None if unavailable."""
        endpoint = self._ssh_channel_endpoint
        if endpoint is None:
            return None
        ip = str(endpoint.ip or "").strip()
        port = int(endpoint.port or 0)
        if not ip or port <= 0:
            return None
        return {"ssh_ip": ip, "ssh_port": port}

    @staticmethod
    def _missing_ssh_endpoint_error() -> dict[str, Any]:
        return {
            "ok": False,
            "error": (
                "ssh channel endpoint is unavailable: enable channels.ssh "
                "and set listen_host / listen_port"
            ),
            "code": "SSH_ENDPOINT_UNAVAILABLE",
        }

    async def thirdagent_switch(
        self,
        *,
        user_id: str,
        agent_type: str,
        session_id: str = "",
    ) -> dict[str, Any]:
        """Handle ``3rdagent.switch``: ensure agent exists without forwarding chat.

        Success payload includes northbound SSH channel ``ssh_ip``/``ssh_port``
        (``channels.ssh.listen_host`` / ``listen_port``). Missing values fail.
        """
        uid = str(user_id or "").strip()
        if not uid:
            return {
                "ok": False,
                "error": "user_id is required for AgentOS routing",
                "code": "BAD_REQUEST",
            }
        try:
            normalized = AgentRuntime.normalize_agent_type(agent_type)
        except ValueError as exc:
            return {
                "ok": False,
                "error": str(exc),
                "code": "UNSUPPORTED_AGENT_TYPE",
            }
        # Fail fast before create when northbound SSH channel is not configured.
        ssh_fields = self._ssh_endpoint_fields()
        if ssh_fields is None:
            return self._missing_ssh_endpoint_error()
        # Web/TUI can accept requests before background SSH setup finishes.
        # Authenticated switches must not succeed without a usable key.
        if self._ssh_channel_endpoint.auth_enabled and self._key_issuer is None:
            try:
                await asyncio.wait_for(
                    self._ssh_key_ready.wait(), timeout=self._ssh_key_ready_timeout
                )
            except asyncio.TimeoutError:
                return {
                    "ok": False,
                    "error": "SSH key issuer is not ready",
                    "code": "SSH_NOT_READY",
                }
            if self._key_issuer is None:
                return {
                    "ok": False,
                    "error": "SSH key issuer was cleared during channel reconfiguration",
                    "code": "SSH_NOT_READY",
                }
        # Fail fast before create: without the key the client cannot pass
        # SSH public-key auth, so a "successful" switch would be unusable.
        try:
            key_fields = self._ephemeral_ssh_key_fields(
                user_id=uid,
                session_id=session_id,
            )
        except EphemeralKeyIssueError as exc:
            return {
                "ok": False,
                "error": str(exc),
                "code": "SSH_KEY_ISSUE_FAILED",
            }
        # Builtin swarm: no registry / create_sandbox; mark current type only.
        if self._uses_websocket(normalized):
            if self._closed:
                return {
                    "ok": False,
                    "error": "router client is closed",
                    "code": "SERVICE_UNAVAILABLE",
                }
            if normalized == BUILTIN_AGENT_TYPE:
                self._current_agent_types.pop(uid, None)
            else:
                self._current_agent_types[uid] = normalized
            payload = {
                "agent_id": "",
                "agent_type": normalized,
                "sandbox_id": "",
                "status": AgentStatus.READY.value,
                **ssh_fields,
                **key_fields,
            }
            return {"ok": True, "payload": payload}
        current_task = asyncio.current_task()
        if current_task is not None:
            self._inflight_switches.add(current_task)
        try:
            return await self._thirdagent_switch_external(
                uid=uid,
                normalized=normalized,
                session_id=session_id,
                ssh_fields=ssh_fields,
                key_fields=key_fields,
            )
        finally:
            if current_task is not None:
                self._inflight_switches.discard(current_task)

    async def _thirdagent_switch_external(
        self,
        *,
        uid: str,
        normalized: str,
        session_id: str,
        ssh_fields: dict[str, Any],
        key_fields: dict[str, Any],
    ) -> dict[str, Any]:
        if self._closed:
            return {
                "ok": False,
                "error": "router client is closed",
                "code": "SERVICE_UNAVAILABLE",
            }
        try:
            runtime = await self._agent_manager.get_or_create_agent(
                uid,
                normalized,
                key_values={"session_id": session_id} if session_id else None,
                creator=self._create_agent,
                metadata={"session_id": session_id} if session_id else None,
            )
        except AgentImageNotFound as exc:
            return {"ok": False, "error": exc.message, "code": exc.code}
        except (ValueError, AgentCreatingTimeout, AgentCreateFailed) as exc:
            return {
                "ok": False,
                "error": str(exc),
                "code": "INTERNAL_ERROR",
            }
        info = runtime.info
        status = info.status.value if hasattr(info.status, "value") else str(info.status)
        instance_id = str(info.sandbox_id or "").strip()
        ssh_relay = self._ssh_relay
        if ssh_relay is not None:
            if not instance_id:
                return {
                    "ok": False,
                    "error": f"agent has no environment instance_id: user={uid}",
                    "code": "INTERNAL_ERROR",
                }
            try:
                # create 返回不代表端口探针已成功；先等 GET status=running，
                # 再探测南向 SSH，避免 sshd 未听端口时立刻掐连接。
                await self._wait_environment_running(
                    instance_id,
                    user_id=uid,
                    session_id=session_id,
                    agent_type=normalized,
                )
            except AgentApiError as exc:
                # wait_until_running 确认实例不存在/停止：强制清残留 runtime，
                # 下次 switch 才能重建。sshd 未就绪仍走下面保守分支。
                log_agentos(
                    logger,
                    logging.WARNING,
                    "ssh.south.not_ready",
                    user_id=uid,
                    session_id=session_id,
                    sandbox_id=instance_id,
                    instance=instance_id,
                    error=type(exc).__name__,
                    unreachable="true",
                )
                await self._cleanup_agent_on_instance_unavailable(runtime, exc=exc)
                return {
                    "ok": False,
                    "error": f"sandbox sshd not ready: {exc}",
                    "code": "SSH_NOT_READY",
                }
            try:
                await ssh_relay.wait_until_ready(instance_id, user_id=uid)
            except Exception as exc:
                log_agentos(
                    logger,
                    logging.WARNING,
                    "ssh.south.not_ready",
                    user_id=uid,
                    session_id=session_id,
                    sandbox_id=instance_id,
                    instance=instance_id,
                    error=type(exc).__name__,
                    unreachable=str(_is_ssh_connect_retryable(exc)).lower(),
                )
                return {
                    "ok": False,
                    "error": f"sandbox sshd not ready: {exc}",
                    "code": "SSH_NOT_READY",
                }
        if self._closed:
            return {
                "ok": False,
                "error": "router client is closed",
                "code": "SERVICE_UNAVAILABLE",
            }
        # 记录用户当前 agent_type，后续 SSH 接入默认跟随
        self._current_agent_types[uid] = normalized
        payload = {
            "agent_id": info.agent_id,
            "agent_type": info.agent_type,
            "sandbox_id": info.sandbox_id,
            "status": status,
            **ssh_fields,
            **key_fields,
        }
        return {"ok": True, "payload": payload}

    def _ephemeral_ssh_key_fields(
        self,
        *,
        user_id: str,
        session_id: str,
    ) -> dict[str, Any]:
        """Mint ``ssh_private_key`` when an issuer is configured.

        Returns an empty mapping when no issuer is injected (auth disabled).
        Raises :class:`EphemeralKeyIssueError` when issuance is expected but
        does not yield a usable key.
        """
        issuer = self._key_issuer
        if issuer is None:
            return {}
        try:
            private_key = issuer.issue_ephemeral_key(
                user_id=user_id,
                username=user_id,
                session_id=str(session_id or ""),
                ttl_sec=self._ephemeral_key_ttl_sec,
            )
        except Exception as exc:
            logger.error(
                "[AgentOSRouter] failed to issue ephemeral SSH key: user=%s error=%s",
                user_id,
                exc,
            )
            raise EphemeralKeyIssueError(
                f"failed to issue ephemeral SSH key: {exc}"
            ) from exc
        if not private_key:
            logger.error(
                "[AgentOSRouter] ephemeral SSH key issuer returned an empty key: user=%s",
                user_id,
            )
            raise EphemeralKeyIssueError("ephemeral SSH key issuer returned an empty key")
        return {"ssh_private_key": private_key}

    async def shutdown(self) -> None:
        try:
            await self.disconnect()
        finally:
            auth_client = self._auth_client
            close = getattr(auth_client, "aclose", None)
            if callable(close):
                await close()

    # ---------- SSH relay (northbound SshChannel -> Environment instance) ----------

    @staticmethod
    def _is_ssh_relay_request(envelope: E2AEnvelope) -> bool:
        return str(envelope.method or "") == ReqMethod.SSH_RELAY.value

    async def _handle_ssh_relay(self, envelope: E2AEnvelope) -> AgentResponse:
        """Start the southbound SSH relay for an ``ssh.relay`` request.

        Agent resolution (Environment instance creation) and the PTY relay run
        in a background task so the gateway forward loop is not blocked for
        the whole SSH session; the northbound channel waits on the relay
        session ``done`` event instead of this response.
        """
        session_id = str(envelope.session_id or "")
        params = envelope.params if isinstance(envelope.params, dict) else {}
        # Live SshRelaySession handed over in-process by the northbound
        # SshChannel; pop it so it never leaks into serialization/logging.
        relay_session = params.pop("relay_session", None)
        if relay_session is None:
            return self._routing_error_response(
                envelope, f"ssh relay session not found in params: {session_id}"
            )
        if self._ssh_relay is None:
            msg = "ssh relay is not configured for AgentOS router"
            relay_session.exit_code = 1
            relay_session.done.set()
            return self._routing_error_response(envelope, msg)

        trace_id = current_trace_id()
        task = asyncio.create_task(
            self._run_ssh_relay(envelope, relay_session, trace_id=trace_id),
            name=f"agentos-ssh-relay-{session_id[:24]}",
        )
        relay_session.relay_task = task
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return AgentResponse(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or ""),
            ok=True,
            payload={"method": ReqMethod.SSH_RELAY.value, "status": "relay_started"},
        )

    async def _run_ssh_relay(
        self, envelope: E2AEnvelope, relay_session: Any, *, trace_id: str = "",
    ) -> None:
        ssh_relay = self._ssh_relay
        if ssh_relay is None:
            # _handle_ssh_relay already guards this; keep a safe fallback.
            relay_session.exit_code = 1
            relay_session.done.set()
            return
        self._apply_current_agent_type_for_ssh(envelope)
        try:
            agent_type = self._extract_agent_type(envelope)
            if self._uses_websocket(agent_type):
                ssh_relay.fail_session(
                    relay_session,
                    "builtin agent_type has no AgentOS sandbox for SSH; run "
                    "3rdagent.switch first or provide a remote command so "
                    "agent_type can be derived from its first token",
                )
                return
            runtime = await self._resolve_agent(
                envelope, acquire=True, trace_id=trace_id or None,
            )
        except (ValueError, AgentCreatingTimeout, AgentCreateFailed, AgentDeleted) as exc:
            log_agentos(
                logger,
                logging.WARNING,
                "ssh.relay.fail",
                user_id=str(envelope.user_id or ""),
                session_id=str(relay_session.session_id or ""),
                request_id=str(envelope.request_id or ""),
                channel="ssh",
                error=str(exc),
            )
            ssh_relay.fail_session(
                relay_session, f"agent resolve failed: {exc}"
            )
            return
        except Exception as exc:  # noqa: BLE001 - creation errors must release the client
            logger.exception(
                format_agentos(
                    "ssh.relay.fail",
                    user_id=str(envelope.user_id or ""),
                    session_id=str(relay_session.session_id or ""),
                    request_id=str(envelope.request_id or ""),
                    agent_type=str(envelope.params.get("agent_type") or "")
                    if isinstance(envelope.params, dict)
                    else "",
                    error=type(exc).__name__,
                    channel="ssh",
                ),
            )
            ssh_relay.fail_session(
                relay_session, f"agent creation failed: {exc}"
            )
            return

        # Hold the task count for the whole SSH session so the idle reaper
        # never reclaims a sandbox with a live (even silent) SSH connection.
        try:
            instance_id = str(runtime.info.sandbox_id or "").strip()
            if not instance_id:
                ssh_relay.fail_session(
                    relay_session,
                    f"agent has no environment instance_id: user={runtime.info.user_id}",
                )
                return

            runtime.attach_to_envelope(envelope)
            log_agentos(
                logger,
                logging.INFO,
                "ssh.relay.start",
                user_id=runtime.info.user_id,
                session_id=str(relay_session.session_id or ""),
                request_id=str(envelope.request_id or ""),
                sandbox_id=instance_id,
                agent_type=runtime.info.agent_type,
                instance=instance_id,
                channel="ssh",
            )
            await ssh_relay.run(
                relay_session,
                instance_id,
                user_id=runtime.info.user_id,
            )
        except SshSouthConnectError as exc:
            original = exc.original
            if _is_ssh_connect_retryable(original):
                await self._cleanup_agent_on_network_failure(
                    runtime,
                    reason=f"ssh_south_unreachable:{type(original).__name__}",
                )
            else:
                log_agentos(
                    logger,
                    logging.WARNING,
                    "ssh.south.cleanup_skip",
                    user_id=runtime.info.user_id,
                    session_id=str(relay_session.session_id or ""),
                    sandbox_id=instance_id,
                    agent_type=runtime.info.agent_type,
                    instance=instance_id,
                    error=type(original).__name__,
                    reason="non-network connect failure (auth/key/config)",
                    channel="ssh",
                )
        finally:
            # shield：北向 cancel 已注入时，release 仍须执行，否则 task_count 残留。
            # CancelledError 由 shield 在内层完成后自行向外传播，不必再捕获重抛。
            await asyncio.shield(self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id))

    def _apply_current_agent_type_for_ssh(self, envelope: E2AEnvelope) -> None:
        """SSH 接入跟随用户当前 agent_type（由 3rdagent.switch 记录）。

        未 switch / 仍为内置 ``jiuwenswarm`` 时，取 SSH 远程指令首词作为
        agent_type。
        """
        params = envelope.params if isinstance(envelope.params, dict) else {}
        if str(params.get("agent_type") or "").strip():
            return
        user_id = str(envelope.user_id or "").strip()
        current = self.get_current_agent_type(user_id)
        if self._uses_websocket(current):
            command = str(params.get("command") or "").strip()
            if not command:
                ctx = envelope.channel_context
                if isinstance(ctx, dict):
                    command = str(ctx.get("command") or "").strip()
            token = command.split(maxsplit=1)[0].lower() if command else ""
            current = token or BUILTIN_AGENT_TYPE
        params = dict(params)
        params["agent_type"] = current
        envelope.params = params
        logger.info(
            "[AgentOS] ssh.relay.agent_type user_id=%s agent_type=%s",
            user_id,
            current,
        )

    async def _drain_background_tasks(self) -> None:
        tasks = list(self._background_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._background_tasks.clear()
        for instance_id in list(self._preparation_traces):
            self._preparation_fail(instance_id, "incomplete", "router_shutdown")

    async def _resolve_agent(
        self,
        envelope: E2AEnvelope,
        *,
        acquire: bool = False,
        ws_ready: bool = False,
        trace_id: str | None = None,
    ) -> AgentRuntime:
        user_id = self._extract_user_id(envelope)
        agent_type = self._extract_agent_type(envelope)
        token = _ws_readiness_required.set(ws_ready and self._uses_websocket(agent_type))
        try:
            return await self._agent_manager.get_or_create_agent(
                user_id,
                agent_type,
                key_values={"session_id": envelope.session_id},
                creator=self._create_agent,
                metadata={"session_id": envelope.session_id},
                acquire=acquire,
                trace_id=trace_id,
            )
        finally:
            _ws_readiness_required.reset(token)

    # ---------- idle sandbox reclamation ----------

    def apply_remote_overrides(self, overrides: Mapping[str, Any]) -> None:
        """Apply remotely-managed fields to the running process.

        Narrow interface, no reconnect. Handles the management-plane
        ``agent_sandbox`` and ``tool_sandbox`` settings, which are otherwise
        frozen at construction.

        The management plane outranks env here; env only seeds startup.
        A remote document that omits a field leaves the current value untouched
        -- it must not fall back to env/yaml, so deleting the field does not
        roll anything back.

        Agent Sandbox idle timeout starts/stops the reaper. Agent Sandbox CPU/
        memory affect future Agent Sandbox creates. Tool Sandbox values are
        passed to newly created AgentServer instances; Gateway does not create
        the Tool Sandbox itself.
        """
        agent_sandbox = read_mapping_path(overrides, "agent_sandbox")
        self._apply_idle_timeout(
            read_optional_float(agent_sandbox, "idle_timeout")
        )
        self._apply_agent_sandbox_resources(
            cpu=read_optional_int(agent_sandbox, "cpu"),
            memory=read_optional_int(agent_sandbox, "memory"),
        )
        tool_sandbox = read_mapping_path(overrides, "tool_sandbox")
        self._apply_tool_sandbox_config(
            idle_timeout=read_optional_int(tool_sandbox, "idle_timeout"),
            cpu=read_optional_int(tool_sandbox, "cpu"),
            memory=read_optional_int(tool_sandbox, "memory"),
        )

    def _apply_idle_timeout(self, new_timeout: float | None) -> None:
        if new_timeout is None:
            # Field not pushed (or deleted): keep the current value.
            return

        previous = self._sandbox_idle_timeout_seconds
        if new_timeout == previous:
            return

        self._sandbox_idle_timeout_seconds = new_timeout
        log_agentos(
            logger,
            logging.INFO,
            "config.sandbox_idle_timeout.update",
            previous=previous,
            current=new_timeout,
        )

        if new_timeout > 0 and previous <= 0:
            # Transitioning from disabled to enabled: start the reaper. The
            # loop also reclaims stale FAILED runtimes, so a non-positive
            # timeout must not cancel it. A sync config context may have no
            # running loop; connect() starts the task in that case.
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                logger.debug("idle reaper start deferred: no running event loop")
            else:
                self._ensure_idle_reaper_task()

    def _apply_agent_sandbox_resources(
        self,
        *,
        cpu: int | None,
        memory: int | None,
    ) -> None:
        """Update builtin Agent Sandbox CPU/memory for future creates only."""
        if cpu is not None and cpu != self._agent_sandbox_cpu:
            previous_cpu = self._agent_sandbox_cpu
            self._agent_sandbox_cpu = cpu
            log_agentos(
                logger,
                logging.INFO,
                "config.agent_sandbox.cpu.update",
                previous=previous_cpu,
                current=cpu,
            )
        if memory is not None and memory != self._agent_sandbox_memory:
            previous_memory = self._agent_sandbox_memory
            self._agent_sandbox_memory = memory
            log_agentos(
                logger,
                logging.INFO,
                "config.agent_sandbox.memory.update",
                previous=previous_memory,
                current=memory,
            )

    def _apply_tool_sandbox_config(
        self,
        *,
        idle_timeout: int | None,
        cpu: int | None,
        memory: int | None,
    ) -> None:
        """Update Tool Sandbox settings for future AgentServer instances."""
        if (
            idle_timeout is not None
            and idle_timeout != self._tool_sandbox_idle_timeout_seconds
        ):
            previous_idle = self._tool_sandbox_idle_timeout_seconds
            self._tool_sandbox_idle_timeout_seconds = idle_timeout
            log_agentos(
                logger,
                logging.INFO,
                "config.tool_sandbox.idle_timeout.update",
                previous=previous_idle,
                current=idle_timeout,
            )
        if cpu is not None and cpu != self._tool_sandbox_cpu:
            previous_cpu = self._tool_sandbox_cpu
            self._tool_sandbox_cpu = cpu
            log_agentos(
                logger,
                logging.INFO,
                "config.tool_sandbox.cpu.update",
                previous=previous_cpu,
                current=cpu,
            )
        if memory is not None and memory != self._tool_sandbox_memory:
            previous_memory = self._tool_sandbox_memory
            self._tool_sandbox_memory = memory
            log_agentos(
                logger,
                logging.INFO,
                "config.tool_sandbox.memory.update",
                previous=previous_memory,
                current=memory,
            )

    def _tool_sandbox_env(self) -> dict[str, str]:
        """Tool Sandbox settings carried into a new AgentServer instance.

        Gateway only forwards these values. The AgentServer/tool provider owns
        how (and whether) they are used to create the Tool Sandbox.
        """
        return {
            TOOL_SANDBOX_IDLE_TIMEOUT_ENV: str(
                self._tool_sandbox_idle_timeout_seconds
            ),
            TOOL_SANDBOX_CPU_ENV: str(self._tool_sandbox_cpu),
            TOOL_SANDBOX_MEMORY_ENV: str(self._tool_sandbox_memory),
        }

    def _idle_reaper_enabled(self) -> bool:
        return self._sandbox_idle_timeout_seconds > 0

    def _ensure_idle_reaper_task(self) -> None:
        # The loop also reclaims stale FAILED runtimes, so it must keep running
        # even when idle reclamation is disabled.
        if self._closed:
            return
        if self._idle_reaper_task is not None and not self._idle_reaper_task.done():
            return
        with bind_request_trace(None):
            self._idle_reaper_task = asyncio.create_task(
                self._idle_reaper_loop(),
                name="agentos-sandbox-idle-reaper",
            )

    async def _stop_idle_reaper_task(self) -> None:
        task = self._idle_reaper_task
        self._idle_reaper_task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def _ensure_sandbox_probe_task(self) -> None:
        if self._closed:
            return
        if self._sandbox_probe_task is not None and not self._sandbox_probe_task.done():
            return
        with bind_request_trace(None):
            self._sandbox_probe_task = asyncio.create_task(
                self._sandbox_probe_loop(),
                name="agentos-sandbox-probe",
            )

    async def _stop_sandbox_probe_task(self) -> None:
        task = self._sandbox_probe_task
        self._sandbox_probe_task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def _ensure_sandbox_inventory_task(self) -> None:
        if self._closed:
            return
        if self._sandbox_inventory_task is not None and not self._sandbox_inventory_task.done():
            return
        with bind_request_trace(None):
            self._sandbox_inventory_task = asyncio.create_task(
                self._sandbox_observability_loop(),
                name="agentos-sandbox-inventory",
            )

    async def _stop_sandbox_inventory_task(self) -> None:
        task = self._sandbox_inventory_task
        self._sandbox_inventory_task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _live_sandbox_counts(self) -> dict[str, int]:
        """Count live sandboxes by state. Read-only: never touches the idle clock.

        ``list_all_agents`` returns detached snapshots, so this cannot influence
        idle reclamation (which keys off READY + task_count==0 + staleness).

        Orphans are NOT counted here: their runtimes were popped before the
        delete was attempted, so they are absent from ``_runtimes``. See
        :meth:`_orphan_sandbox_details` for the leaked ones.
        """
        counts = {"ready": 0, "creating": 0, "failed": 0, "total": 0}
        for runtime in await self._agent_manager.list_all_agents():
            counts["total"] += 1
            if runtime.is_ready():
                counts["ready"] += 1
            elif runtime.is_creating():
                counts["creating"] += 1
            elif runtime.is_failed():
                counts["failed"] += 1
        return counts

    def _orphan_lifecycles(self) -> list[_SandboxLifecycle]:
        """Lifecycles still holding an orphan: delete retries exhausted.

        Single source of truth for "is this an orphan" -- reporting and retry
        must agree, or the inventory would list sandboxes nothing retries.
        """
        return [
            lifecycle
            for lifecycle in self._sandbox_lifecycles.values()
            if lifecycle.retired_exhausted and lifecycle.retired_instance
        ]

    def _orphan_sandbox_details(self) -> list[dict[str, Any]]:
        """Describe sandboxes Gateway gave up deleting but that may still exist.

        An orphan is a retired sandbox whose delete retries were exhausted. It
        may still hold platform resources, so the leak age must stay observable
        for as long as it exists, not only at the moment it was detected.

        These are NOT counted by :meth:`_live_sandbox_counts`: an orphan has no
        runtime left in ``_runtimes``, only a lifecycle still holding its ID.
        """
        now = time.time()
        orphans: list[dict[str, Any]] = []
        for lifecycle in self._orphan_lifecycles():
            detected_at = float(lifecycle.orphan_detected_at or 0.0)
            orphans.append({
                "sandbox_id": lifecycle.retired_instance,
                # Time since this sandbox was detected as an orphan, not since
                # it started leaking: the real leak age additionally includes
                # the detect latency (up to the 10 minute delete budget).
                "age_since_detected_s": (
                    round(max(0.0, now - detected_at), 3) if detected_at > 0 else 0.0
                ),
                "retry_rounds": int(getattr(lifecycle, "orphan_retry_rounds", 0) or 0),
            })
        return orphans

    async def _retry_orphan_deletes_once(self, deadline: float) -> int:
        """Retry deleting orphans until ``deadline``; return how many were tried.

        An orphan is only given up after the delete budget is exhausted, which
        in practice means the platform was unreachable. The fence it leaves
        behind blocks every later create for that user, so a cheap periodic
        retry is what lets them recover once the platform does.

        Never stops retrying an orphan: the cost of one more request is far
        below the cost of a permanently wedged user. ``deadline`` only bounds
        one pass so a platform-side pile-up cannot stretch the loop past its
        interval; whatever is left is picked up by the next pass.
        """
        loop = asyncio.get_running_loop()
        attempted = 0
        for lifecycle in self._orphan_lifecycles():
            if loop.time() >= deadline:
                break
            if self._closed or not lifecycle.retired_instance:
                continue
            rounds = int(getattr(lifecycle, "orphan_retry_rounds", 0) or 0) + 1
            lifecycle.orphan_retry_rounds = rounds
            attempted += 1
            try:
                # Ask before deleting: the platform may already have removed
                # the sandbox, and an explicit absence is the one result that
                # clears the fence without another delete request.
                if await self._observe_retired_sandbox(lifecycle, allow_retry=False):
                    continue
                await self._request_sandbox_delete(lifecycle)
            except Exception:  # noqa: BLE001 - one bad orphan must not stop the pass
                logger.exception(
                    "Orphan sandbox delete retry failed: instance_id=%s round=%s",
                    lifecycle.retired_instance, rounds,
                )
        return attempted

    async def _sandbox_observability_loop(self) -> None:
        """Report sandbox inventory and orphans when they change, plus one baseline.

        Stable runs stay silent so the report does not become log noise; the
        baseline line makes the timeline reconstructible even when the first
        change happens long after startup.
        """
        previous: dict[str, int] | None = None
        previous_orphans: set[str] | None = None
        orphan_pass_count = 0
        while not self._closed:
            try:
                counts = await self._live_sandbox_counts()
                orphans = self._orphan_sandbox_details()
                # Retrying before reporting means the inventory reflects the
                # pass's outcome: an orphan this pass finally deleted no longer
                # shows up as still leaking.
                if orphans:
                    loop = asyncio.get_running_loop()
                    await self._retry_orphan_deletes_once(
                        loop.time() + _ORPHAN_DELETE_RETRY_BUDGET_SECONDS
                    )
                    orphans = self._orphan_sandbox_details()
            except Exception:  # noqa: BLE001 - one bad pass must not kill the loop
                logger.exception("[AgentOS] sandbox inventory pass failed")
                await asyncio.sleep(_SANDBOX_INVENTORY_INTERVAL_SECONDS)
                continue
            if counts != previous:
                log_agentos(
                    logger,
                    logging.INFO,
                    "sandbox.inventory",
                    ready=counts["ready"],
                    creating=counts["creating"],
                    failed=counts["failed"],
                    total=counts["total"],
                )
                previous = counts
            # Orphans are reported separately: they do not appear in the
            # inventory counts (the runtime is already gone), yet they may
            # still occupy platform resources.
            orphan_ids = {str(o["sandbox_id"]) for o in orphans}
            # Compare identities, not counts: one orphan disappearing while
            # another appears leaves the count unchanged, and a count-only
            # check would silently drop the new orphan from the logs.
            changed = orphan_ids != previous_orphans
            # A steady orphan set would otherwise never be reported again and
            # its age would stay frozen at the value from when it appeared, so
            # re-report at a low rate while orphans exist.
            periodic = bool(orphan_ids) and orphan_pass_count % _ORPHAN_REPORT_EVERY_PASSES == 0
            orphan_pass_count += 1
            if changed or periodic:
                known = previous_orphans or set()
                # Past the threshold the cleanup path is no longer the
                # bottleneck: deletes only succeed once the platform itself
                # recovers, so say so instead of implying Gateway can fix it.
                escalated = len(orphans) > _ORPHAN_ESCALATION_THRESHOLD
                if escalated:
                    level = logging.ERROR
                elif changed and orphans:
                    level = logging.WARNING
                else:
                    level = logging.INFO
                log_agentos(
                    logger,
                    level,
                    "sandbox.orphan.inventory",
                    count=len(orphans),
                    sandbox_ids=",".join(sorted(orphan_ids)),
                    max_age_since_detected_s=max(
                        (o["age_since_detected_s"] for o in orphans), default=0.0,
                    ),
                    max_retry_rounds=max(
                        (o["retry_rounds"] for o in orphans), default=0,
                    ),
                    escalated=escalated,
                    added=",".join(sorted(orphan_ids - known)),
                    removed=",".join(sorted(known - orphan_ids)),
                )
                previous_orphans = orphan_ids
            await asyncio.sleep(_SANDBOX_INVENTORY_INTERVAL_SECONDS)

    async def _sandbox_probe_loop(self) -> None:
        while not self._closed:
            await asyncio.sleep(_SANDBOX_PROBE_INTERVAL_SECONDS)
            if self._closed:
                return
            try:
                cleaned = await self._probe_ready_sandboxes_once()
            except Exception:  # noqa: BLE001 - one bad pass must not kill the loop
                logger.exception("[AgentOS] sandbox probe pass failed")
                continue
            if cleaned:
                log_agentos(
                    logger,
                    logging.INFO,
                    "sandbox.probe.cleanup",
                    cleaned=cleaned,
                )

    async def _probe_ready_sandboxes_once(self) -> int:
        """Probe online users' idle READY sandboxes; reclaim only explicit terminal states."""
        if self._closed:
            return 0
        runtimes = await self._agent_manager.list_all_agents()
        candidates = [
            runtime for runtime in runtimes
            if runtime.is_ready()
            and runtime.task_count == 0
            and str(runtime.info.sandbox_id or "").strip()
            and self._agent_manager.get_user_connection_count(runtime.info.user_id) > 0
        ]
        if not candidates:
            return 0
        sem = asyncio.Semaphore(_SANDBOX_PROBE_CONCURRENCY)
        results = await asyncio.gather(
            *(self._probe_one(runtime, sem) for runtime in candidates),
            return_exceptions=True,
        )
        # Probes are unsampled. Keep one diagnostic per failed pass, even
        # during an outage affecting every instance on the appliance.
        failures = [result for result in results if isinstance(result, Exception)]
        if failures:
            log_agentos(
                logger, logging.WARNING, "sandbox.probe.query_failed",
                candidates=len(candidates), failed=len(failures),
                timeouts=sum(isinstance(exc, (AgentTimeoutError, TimeoutError)) for exc in failures),
            )
        return sum(1 for result in results if result is True)

    async def _probe_one(self, runtime: AgentRuntime, sem: asyncio.Semaphore) -> bool:
        async with sem:
            info = runtime.info
            sandbox_id = str(info.sandbox_id or "").strip()
            if (
                self._closed
                or not sandbox_id
                or self._agent_manager.get_user_connection_count(info.user_id) <= 0
            ):
                return False
            try:
                async with asyncio.timeout(_SANDBOX_PROBE_QUERY_TIMEOUT_SECONDS):
                    with unsampled_background_trace("gw.agent.sandbox.probe"):
                        view = await self._managed_control.query(sandbox_id)
            except AgentNotFoundError:
                reason = "not_found"
            except (AgentApiError, TimeoutError):
                raise  # Count at the pass boundary. An uncertain state never triggers cleanup.
            except Exception:  # noqa: BLE001 - probe is best-effort
                logger.debug(
                    "[AgentOS] sandbox probe query failed: user_id=%s sandbox_id=%s",
                    info.user_id,
                    sandbox_id,
                    exc_info=True,
                )
                raise
            else:
                if not isinstance(view, dict):
                    return False
                status = str(view.get("status") or "").strip().lower()
                if status not in _SANDBOX_UNAVAILABLE_STATUSES:
                    return False
                reason = f"status={status}"

            log_agentos(
                logger,
                logging.WARNING,
                "sandbox.probe.unavailable",
                user_id=info.user_id,
                session_id=str(info.metadata.get("session_id") or ""),
                agent_type=info.agent_type,
                sandbox_id=sandbox_id,
                reason=reason,
            )
            key_values: dict[str, Any] | None = None
            session_id = str(info.metadata.get("session_id") or "")
            if "session_id" in self._agent_manager.key_fields and session_id:
                key_values = {"session_id": session_id}
            token = _cleanup_trigger.set(("sandbox_probe", True))
            try:
                deleted = await self.delete_agent(
                    info.user_id,
                    info.agent_type,
                    key_values=key_values,
                    idle_timeout_seconds=_DISCONNECT_CLEANUP_IDLE_GRACE_SECONDS,
                    expected_agent_id=info.agent_id,
                    reason=DELETE_REASON_INSTANCE_UNAVAILABLE,
                )
            except Exception:  # noqa: BLE001 - probe is best-effort
                logger.exception(
                    "[AgentOS] sandbox probe cleanup failed: user_id=%s sandbox_id=%s",
                    info.user_id,
                    sandbox_id,
                )
                return False
            finally:
                _cleanup_trigger.reset(token)

            if deleted and info.agent_type == BUILTIN_AGENT_TYPE:
                try:
                    self._schedule_connect_warmup(
                        info.user_id, require_online=True,
                    )
                except Exception:  # noqa: BLE001 - probe is best-effort
                    logger.exception(
                        "[AgentOS] sandbox probe warmup failed: user_id=%s",
                        info.user_id,
                    )
            return deleted

    def _ensure_stale_cleanup_task(self) -> None:
        if self._closed or not getattr(self._registry, "enabled", False):
            return
        if self._stale_cleanup_task is not None and not self._stale_cleanup_task.done():
            return
        with bind_request_trace(None):
            self._stale_cleanup_task = asyncio.create_task(
                self._startup_cleanup_sandboxes(),
                name="agentos-startup-sandbox-cleanup",
            )

    async def _stop_stale_cleanup_task(self) -> None:
        task = self._stale_cleanup_task
        self._stale_cleanup_task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _startup_cleanup_sandboxes(self) -> None:
        try:
            await cleanup_stale_sandboxes(
                control=self._managed_control,
                registry=self._registry,
                agent_manager=self._agent_manager,
                is_closed=lambda: self._closed,
                sandbox_guard=self._startup_sandbox_guard,
            )
        except Exception:  # noqa: BLE001 - startup cleanup must not take down connect()
            logger.exception("[AgentOSRouter] startup sandbox cleanup failed")

    async def _idle_reaper_loop(self) -> None:
        while not self._closed:
            await asyncio.sleep(self._sandbox_idle_check_interval_seconds)
            try:
                await self._reap_idle_once()
            except Exception:  # noqa: BLE001 - one bad pass must not kill the loop
                logger.exception("[AgentOSRouter] idle sandbox reap pass failed")

    async def _reap_idle_once(self) -> int:
        """Reclaim stale FAILED runtimes, then idle READY agents.

        FAILED reclaim is a recovery mechanism and runs even when idle
        reclamation is disabled. The idle part delegates to
        :meth:`delete_agent` with ``idle_timeout_seconds`` so the same sandbox
        + registry cleanup path is used; ``pop_if_idle`` inside ``delete_agent``
        re-checks READY / ``task_count == 0`` / staleness under the manager
        lock, so a concurrent acquire can never lose its sandbox.
        """
        reaped_failed = await self._reap_stale_failed_once()
        reaped = reaped_failed
        # 补登与空闲回收共用一次巡检：两者都是「之前没做成的清理动作」，
        # 都不需要单独的定时器。放在 idle 开关之前，因为登记缺口与空闲回收
        # 是否启用无关 —— 未登记的沙箱重启后同样会成为平台孤儿。
        await self._retry_pending_registers_once()
        if not self._idle_reaper_enabled():
            self._report_idle_reaper(reaped_failed, 0)
            return reaped
        reaped_idle = 0
        for key in await self._agent_manager.list_keys():
            values = dict(zip(self._agent_manager.key_fields, key, strict=False))
            user_id = str(values.pop("user_id", "") or "").strip()
            agent_type = str(values.pop("agent_type", "") or "").strip()
            if not user_id or not agent_type:
                continue
            try:
                token = _cleanup_trigger.set(("idle_reaper", True))
                try:
                    deleted = await self.delete_agent(
                        user_id,
                        agent_type,
                        key_values=values or None,
                        idle_timeout_seconds=self._sandbox_idle_timeout_seconds,
                        reason=DELETE_REASON_IDLE,
                    )
                finally:
                    _cleanup_trigger.reset(token)
            except Exception:  # noqa: BLE001 - keep reaping other agents
                logger.exception(
                    "[AgentOS] sandbox.reclaim.fail user_id=%s agent_type=%s",
                    user_id,
                    agent_type,
                )
                continue
            if deleted:
                reaped += 1
                reaped_idle += 1
        self._report_idle_reaper(reaped_failed, reaped_idle)
        return reaped

    async def _retry_pending_registers_once(self) -> int:
        """Retry registry registration for sandboxes whose first attempt gave up.

        Registration runs in the background after the sandbox is ready, so a
        registry outage only costs bookkeeping -- but an unregistered sandbox
        becomes a platform orphan after a Gateway restart, because startup
        cleanup trusts the registry alone.

        No cap on retries: one registry write is far cheaper than a leaked
        sandbox, and ``_call_registry_with_backoff`` already skips entries whose
        runtime was deleted or superseded (``skipped_deleted``).
        """
        # getattr 兜底：部分测试用 object.__new__ 绕过构造函数，没有该字段。
        pending = getattr(self, "_pending_registers", None)
        if not pending:
            return 0
        succeeded = 0
        for name, agent_info in list(pending.items()):
            observation: dict[str, bool] = {}
            try:
                ok = await self._call_registry_with_backoff(
                    "registry.register",
                    lambda info=agent_info: self._registry.register_agent(info),
                    agent_info=agent_info,
                    observation=observation,
                )
            except Exception:  # noqa: BLE001 - one bad entry must not stop the pass
                logger.exception("[AgentOS] pending register retry failed: name=%s", name)
                continue
            if ok:
                succeeded += 1
            if ok or observation.get("skipped_deleted"):
                # 成功补登，或 runtime 已删/已换代（旧沙箱不该再写回注册中心）
                pending.pop(name, None)
        if succeeded or pending:
            log_agentos(
                logger, logging.INFO, "sandbox.register.retry",
                succeeded=succeeded, remaining=len(pending),
            )
        return succeeded

    def _report_idle_reaper(self, reaped_failed: int, reaped_idle: int) -> None:
        """Emit the cleanup trigger event once, after both reclaim passes ran.

        FAILED 超龄回收与空闲回收是两个不同的触发源，必须分别计数：早期版本
        只在 FAILED 回收后发事件，导致真正的空闲回收（最常见路径）完全不产生
        事件，且 ``reaped`` 与 ``cleanup_level`` 语义不符。
        """
        if reaped_failed <= 0 and reaped_idle <= 0:
            return
        log_agentos(
            logger,
            logging.INFO,
            "sandbox.cleanup.triggered",
            cleanup_level="idle_reaper",
            reaped_failed=reaped_failed,
            reaped_idle=reaped_idle,
            reaped=reaped_failed + reaped_idle,
        )

    async def _reap_stale_failed_once(self) -> int:
        """Remove FAILED runtimes older than the reclaim threshold.

        A FAILED runtime may still own a provisioned sandbox (create succeeded
        but publication failed). That sandbox is retired before the runtime is
        removed. An unfinished create is left in place so the next request can
        resume it. No automatic rebuild: the user's next request creates a
        fresh runtime and sandbox.
        """
        if getattr(self, "_closed", False):
            return 0
        reclaimed = 0
        stale = await self._agent_manager.list_failed_agents(
            _FAILED_RUNTIME_RECLAIM_SECONDS,
        )
        for runtime in stale:
            key = runtime.key
            values = dict(zip(self._agent_manager.key_fields, key, strict=False))
            user_id = str(values.pop("user_id", "") or "").strip()
            agent_type = str(values.pop("agent_type", "") or "").strip()
            if not user_id or not agent_type:
                continue
            try:
                async with self._sandbox_lifecycle(sandbox_name(user_id, agent_type)) as lifecycle:
                    current = await self._agent_manager.get_agent(
                        user_id, agent_type, key_values=values or None,
                    )
                    if (
                        current is None
                        or not current.is_failed()
                        or current.info.agent_id != runtime.info.agent_id
                        or current.task_count > 0
                    ):
                        continue
                    target_instance = lifecycle.provisioned_instance
                    attempt_pending = lifecycle.attempt is not None
                    if (
                        target_instance
                        and not attempt_pending
                        and lifecycle.retired_instance
                    ):
                        # Defer popping while the retirement loop still owns
                        # retired_instance; otherwise provisioned_instance would
                        # lose its only reaper. Retry after retirement clears.
                        continue
                    deleted_sandbox = False
                    if (
                        target_instance
                        and not attempt_pending
                        and not await self._provisioned_instance_in_use(lifecycle, current)
                    ):
                        retired = current.info.copy()
                        retired.sandbox_id = target_instance
                        retired.updated_at = time.time()
                        await self._retire_sandbox(
                            lifecycle, retired, best_effort_registry=True,
                        )
                        deleted_sandbox = True
                    popped = await self._agent_manager.pop_failed_if_expired(
                        key,
                        _FAILED_RUNTIME_RECLAIM_SECONDS,
                        expected_agent_id=current.info.agent_id,
                    )
                    if popped is None:
                        continue
                    reclaimed += 1
                    failed_age = max(
                        0.0, time.time() - float(runtime.info.updated_at or 0.0),
                    )
                    log_agentos(
                        logger,
                        logging.INFO,
                        "sandbox.failed.reclaim",
                        user_id=user_id,
                        agent_type=agent_type,
                        sandbox_id=str(runtime.info.sandbox_id or ""),
                        instance=target_instance,
                        failed_age_s=f"{failed_age:.0f}s",
                        deleted_sandbox=deleted_sandbox,
                        attempt_pending=attempt_pending,
                    )
            except Exception:  # noqa: BLE001 - keep reaping other runtimes
                logger.exception(
                    "[AgentOS] sandbox.failed.reclaim.fail user_id=%s agent_type=%s",
                    user_id,
                    agent_type,
                )
                continue
        return reclaimed

    async def _provisioned_instance_in_use(
        self,
        lifecycle: _SandboxLifecycle,
        failed: AgentRuntime,
    ) -> bool:
        """Return whether a provisioned sandbox may still be used by another runtime."""
        instance_id = lifecycle.provisioned_instance
        if not instance_id:
            return True
        for runtime in await self._agent_manager.list_all_agents():
            if runtime.info.agent_id == failed.info.agent_id:
                continue
            if (
                runtime.info.user_id != failed.info.user_id
                or runtime.info.agent_type != failed.info.agent_type
            ):
                continue
            if runtime.is_creating():
                # A creator may resume/reuse this lifecycle; be conservative.
                return True
            if runtime.is_ready() and runtime.info.sandbox_id == instance_id:
                return True
        return False

    @asynccontextmanager
    async def _sandbox_lifecycle(self, name: str) -> AsyncIterator[_SandboxLifecycle]:
        # Lock by logical sandbox identity across all sessions and generations.
        lifecycle = self._sandbox_lifecycles.get(name)
        if lifecycle is None:
            lifecycle = _SandboxLifecycle(name=name)
            self._sandbox_lifecycles[name] = lifecycle
        lifecycle.users += 1
        try:
            async with lifecycle.lock:
                yield lifecycle
        finally:
            lifecycle.users -= 1
            if not (lifecycle.users or lifecycle.retired_instance or lifecycle.attempt or lifecycle.provisioned_instance):
                del self._sandbox_lifecycles[name]
            else:
                self._schedule_retired_sandbox_cleanup(name, lifecycle)

    def _fence_retired_instance(
        self, lifecycle: _SandboxLifecycle, instance_id: str,
    ) -> None:
        self._clear_retired_instance(lifecycle)
        lifecycle.retired_instance = instance_id
        lifecycle.retired_started_at = asyncio.get_running_loop().time()

    def _clear_retired_instance(self, lifecycle: _SandboxLifecycle) -> None:
        lifecycle.retired_instance = ""
        lifecycle.retired_started_at = 0.0
        lifecycle.retired_cleanup_rounds = 0
        lifecycle.retired_delete_attempts = 0
        lifecycle.retired_exhausted = False
        lifecycle.orphan_detected_at = 0.0
        lifecycle.retired_last_error = ""
        lifecycle.delete_retry_at = None

    def _retirement_exhausted(self, lifecycle: _SandboxLifecycle) -> bool:
        if lifecycle.retired_exhausted:
            return True
        if not lifecycle.retired_instance:
            return False
        now = asyncio.get_running_loop().time()
        if lifecycle.retired_started_at <= 0:
            lifecycle.retired_started_at = now
        return (
            lifecycle.retired_cleanup_rounds >= _RETIRED_SANDBOX_MAX_CLEANUP_ROUNDS
            or now - lifecycle.retired_started_at >= _RETIRED_SANDBOX_BUDGET_SECONDS
        )

    def _mark_retired_exhausted(self, lifecycle: _SandboxLifecycle) -> None:
        if lifecycle.retired_exhausted:
            return
        now = asyncio.get_running_loop().time()
        lifecycle.retired_exhausted = True
        lifecycle.delete_retry_at = None
        lifecycle.orphan_detected_at = time.time()
        log_agentos(
            logger,
            logging.ERROR,
            "sandbox.retire.exhausted",
            name=lifecycle.name,
            instance=lifecycle.retired_instance,
            attempts=lifecycle.retired_delete_attempts,
            age_s=f"{max(0.0, now - lifecycle.retired_started_at):.0f}",
            error=lifecycle.retired_last_error or "sandbox still exists",
        )
        log_agentos(
            logger,
            logging.WARNING,
            "sandbox.orphan.detected",
            name=lifecycle.name,
            sandbox_id=str(lifecycle.retired_instance or ""),
            instance=str(lifecycle.retired_instance or ""),
            attempts=lifecycle.retired_delete_attempts,
            detect_latency_s=round(max(0.0, now - lifecycle.retired_started_at), 3),
            error=lifecycle.retired_last_error or "sandbox still exists",
        )

    def _retirement_message(self, lifecycle: _SandboxLifecycle) -> str:
        age_s = max(0.0, asyncio.get_running_loop().time() - lifecycle.retired_started_at)
        detail = lifecycle.retired_last_error or "sandbox still exists"
        return (
            "AGENT_CLEANUP_EXHAUSTED: retired sandbox cleanup exhausted "
            f"for {lifecycle.name or 'unknown'}: instance={lifecycle.retired_instance}, "
            f"attempts={lifecycle.retired_delete_attempts}, "
            f"age={age_s:.0f}s, last_error={detail}"
        )

    def _schedule_retired_sandbox_cleanup(self, name: str, lifecycle: _SandboxLifecycle) -> None:
        if (
            self._closed or lifecycle.retired_exhausted
            or not lifecycle.retired_instance or lifecycle.delete_retry_at is None
            or (lifecycle.retirement_task is not None and not lifecycle.retirement_task.done())
        ):
            return
        with bind_request_trace(None), bind_cleanup_trace(None):
            task = asyncio.create_task(
                self._retry_retired_sandbox_cleanup(name, lifecycle),
                name="agentos-retired-sandbox-cleanup",
            )
        lifecycle.retirement_task = task
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _retry_retired_sandbox_cleanup(self, name: str, lifecycle: _SandboxLifecycle) -> None:
        delay = max(1.0, self._probe_settings.wait_running_interval_seconds)
        while not self._closed:
            await asyncio.sleep(delay)
            if self._sandbox_lifecycles.get(name) is not lifecycle:
                return
            async with self._sandbox_lifecycle(name):
                if (
                    lifecycle.retired_exhausted
                    or not lifecycle.retired_instance
                    or lifecycle.delete_retry_at is None
                ):
                    return
                lifecycle.retired_cleanup_rounds += 1
                try:
                    async with asyncio.timeout(self._probe_settings.wait_running_timeout_seconds):
                        if await self._observe_retired_sandbox(lifecycle):
                            if lifecycle.attempt is None:
                                self._clear_retired_instance(lifecycle)
                            return
                except (AgentRebuildPending, TimeoutError):
                    pass
                except Exception as exc:  # noqa: BLE001 - keep the retirement for the next pass
                    lifecycle.retired_last_error = f"{type(exc).__name__}: {exc}"
                    if (
                        lifecycle.retired_cleanup_rounds == 1
                        or lifecycle.retired_cleanup_rounds % _RETIRED_SANDBOX_LOG_EVERY == 0
                    ):
                        logger.exception(
                            "Retired sandbox cleanup failed: name=%s instance_id=%s round=%s",
                            lifecycle.name,
                            lifecycle.retired_instance,
                            lifecycle.retired_cleanup_rounds,
                        )
                if lifecycle.retired_exhausted:
                    return
                if self._retirement_exhausted(lifecycle):
                    self._mark_retired_exhausted(lifecycle)
                    return
            delay = max(delay, min(30.0, delay * 2))

    @asynccontextmanager
    async def _startup_sandbox_guard(
        self, record: InstanceRecord,
    ) -> AsyncIterator[Callable[[], Awaitable[bool]] | None]:
        if not record.user or not record.framework:
            yield None
            return
        instance_id = str(record.instance_id or "").strip()
        async with self._sandbox_lifecycle(sandbox_name(record.user, record.framework)) as lifecycle:
            async def retire() -> bool:
                if (
                    lifecycle.attempt is not None or lifecycle.retired_instance
                    or lifecycle.provisioned_instance == instance_id
                ):
                    return False
                self._fence_retired_instance(lifecycle, instance_id)
                await self._delete_retired_sandbox(lifecycle)
                return True

            yield retire

    async def _wait_for_retired_sandbox(self, lifecycle: _SandboxLifecycle, deadline: float) -> None:
        if lifecycle.retired_exhausted:
            if await self._observe_retired_sandbox(lifecycle, allow_retry=False):
                return
            lifecycle.attempt = None
            raise AgentSandboxCleanupExhausted(self._retirement_message(lifecycle))
        loop = asyncio.get_running_loop()
        retries = 0
        try:
            async with asyncio.timeout_at(deadline):
                while True:
                    retry_at = lifecycle.delete_retry_at
                    if await self._observe_retired_sandbox(lifecycle, allow_retry=retries < 3):
                        return
                    if lifecycle.retired_exhausted:
                        lifecycle.attempt = None
                        raise AgentSandboxCleanupExhausted(self._retirement_message(lifecycle))
                    if lifecycle.delete_retry_at != retry_at:
                        retries += 1
                    await asyncio.sleep(min(
                        max(0.1, self._probe_settings.wait_running_interval_seconds),
                        max(0.0, deadline - loop.time()),
                    ))
        except TimeoutError as exc:
            raise AgentRebuildPending("AGENT_REBUILD_PENDING: waiting for the old sandbox") from exc

    async def _observe_retired_sandbox(
        self, lifecycle: _SandboxLifecycle, *, allow_retry: bool = True,
    ) -> bool:
        """Return true only for an explicit absence; retry only after a positive observation."""
        try:
            await self._managed_control.query(lifecycle.retired_instance)
        except AgentNotFoundError:
            # Keep retired_instance for the caller's generation check: a
            # replacement must not publish the just-retired ID.
            retired_instance = lifecycle.retired_instance
            self._clear_retired_instance(lifecycle)
            lifecycle.retired_instance = retired_instance
            lifecycle.retired_started_at = asyncio.get_running_loop().time()
            return True
        except AgentApiError as exc:
            lifecycle.retired_last_error = f"{type(exc).__name__}: {exc}"
            if self._retirement_exhausted(lifecycle):
                self._mark_retired_exhausted(lifecycle)
            return False
        retry_at = lifecycle.delete_retry_at
        if allow_retry and retry_at is not None and asyncio.get_running_loop().time() >= retry_at:
            if await self._request_sandbox_delete(lifecycle):
                if self._retirement_exhausted(lifecycle):
                    self._mark_retired_exhausted(lifecycle)
                    return False
                raise AgentRebuildPending("AGENT_REBUILD_PENDING: old sandbox deletion was rejected")
        if self._retirement_exhausted(lifecycle):
            self._mark_retired_exhausted(lifecycle)
        return False

    async def _replay_or_fail_uncertain_create(
        self,
        lifecycle: _SandboxLifecycle,
        attempt: _SandboxAttempt,
        exc: Exception,
    ) -> None:
        """Replay an uncertain create with the same name, up to a hard limit.

        The same name cannot create a second sandbox, but a deterministic 5xx
        would otherwise replay forever and never let the runtime reach FAILED.
        """
        attempt.uncertain_attempts += 1
        if attempt.uncertain_attempts < _MAX_UNCERTAIN_CREATE_ATTEMPTS:
            lifecycle.attempt = attempt
            raise AgentRebuildPending(
                "AGENT_REBUILD_PENDING: the create result is unknown",
                resume_same_attempt=True,
            ) from exc

        self._fence_retired_instance(lifecycle, attempt.deterministic_id)
        lifecycle.attempt = None
        await self._request_sandbox_delete(lifecycle)
        classified = classify_failure(
            exc, attempts=attempt.uncertain_attempts, stage="create",
        )
        failure = AgentFailure(
            code="SANDBOX_CREATE_UNCERTAIN",
            message=(
                "sandbox create stayed uncertain after "
                f"{attempt.uncertain_attempts} attempts: {classified.message}"
            ),
            occurred_at=classified.occurred_at,
            attempts=attempt.uncertain_attempts,
            stage="create",
            retryable=True,
        )
        raise AgentCreateFailed(
            format_failure(failure),
            failure=failure,
        ) from exc

    async def _post_sandbox_attempt(
        self, lifecycle: _SandboxLifecycle, attempt: _SandboxAttempt, deadline: float,
        *, trace_id: str | None = None,
    ) -> None:
        try:
            async with asyncio.timeout_at(deadline):
                attempt.sandbox = await attempt.create(trace_id)
        except (TimeoutError, AgentTimeoutError, AgentCreateUncertainError) as exc:
            await self._replay_or_fail_uncertain_create(lifecycle, attempt, exc)
        except AgentRequestNotSentError as exc:
            lifecycle.attempt = attempt
            raise AgentRebuildPending(
                "AGENT_REBUILD_PENDING: create request was not sent",
                resume_same_attempt=True,
            ) from exc
        except AgentGenerationMismatchError as exc:
            # A replay may find a name owned by another generation.
            lifecycle.attempt = None
            raise AgentRebuildPending("AGENT_REBUILD_PENDING: the sandbox generation did not match") from exc
        except (ValueError, AgentApiError) as exc:
            status = getattr(exc, "status_code", None)
            if isinstance(exc, AgentApiError) and status == 429:
                # 429 未创建新沙箱，但上一次结果不确定的 POST 可能已经建好实例。
                # 保留 attempt 供当前请求自动续建；预算耗尽后由后续请求继续。
                raise AgentRebuildPending(
                    "AGENT_REBUILD_PENDING: replacement creation was rate limited",
                    resume_same_attempt=True,
                ) from exc
            if isinstance(exc, AgentApiError) and (
                status == 408 or (isinstance(status, int) and status >= 500)
            ):
                # 408/5xx 的结果不确定：保留 attempt，优先在当前请求内续建。
                await self._replay_or_fail_uncertain_create(lifecycle, attempt, exc)
            # Retire this name so the next request starts a new generation instead of replaying a refused create.
            self._fence_retired_instance(lifecycle, attempt.deterministic_id)
            lifecycle.attempt = None
            await self._request_sandbox_delete(lifecycle)
            raise AgentRebuildPending("AGENT_REBUILD_PENDING: replacement creation was rejected") from exc

    async def _provision_sandbox(
        self,
        lifecycle: _SandboxLifecycle,
        attempt: _SandboxAttempt,
        deadline: float,
        *,
        trace_id: str | None = None,
    ) -> SandboxInfo:
        if not lifecycle.retired_instance and lifecycle.attempt is None:
            try:
                # The initial create keeps the backend's own timeout. The shared
                # resume budget starts constraining work only after an attempt
                # exists, so wait_running settings cannot cancel a slow create.
                return await attempt.create(trace_id)
            except AgentRequestNotSentError as exc:
                lifecycle.attempt = attempt
                raise AgentRebuildPending(
                    "AGENT_REBUILD_PENDING: create request was not sent",
                    resume_same_attempt=True,
                ) from exc
            except (AgentTimeoutError, AgentCreateUncertainError) as exc:
                # Keep this attempt so later callers replay the same name
                # instead of minting a generation that could orphan this POST.
                await self._replay_or_fail_uncertain_create(lifecycle, attempt, exc)
            except asyncio.CancelledError:
                lifecycle.attempt = attempt
                raise
            except AgentApiError as exc:
                # 429 is an explicit rejection: no sandbox was created by this
                # attempt. Treat it as a retryable pre-create failure instead of
                # caching a permanent FAILED runtime. Other 4xx may be
                # deterministic (bad runtime_spec etc.) and keep the old path.
                status = getattr(exc, "status_code", None)
                if status == 429:
                    raise AgentPreCreateError(
                        "AGENT_PRE_CREATE_RETRYABLE: sandbox create was rate "
                        f"limited: {exc}"
                    ) from exc
                if status == 408 or (isinstance(status, int) and status >= 500):
                    # 408/5xx 的结果不确定：保留 attempt，优先在当前请求内续建。
                    await self._replay_or_fail_uncertain_create(lifecycle, attempt, exc)
                raise

        lifecycle.attempt = attempt
        if attempt.sandbox is None:
            if lifecycle.retired_instance:
                await self._wait_for_retired_sandbox(lifecycle, deadline)
            # Environment derives the instance ID from the name and returns the existing instance
            # on a repeated create (AGENT_REUSE_EXISTING_INSTANCE), so a replay cannot start a second one.
            await self._post_sandbox_attempt(lifecycle, attempt, deadline, trace_id=trace_id)
        sandbox = attempt.sandbox
        if sandbox.sandbox_id == lifecycle.retired_instance:
            # A delayed DELETE still targets this ID even if its marker
            # changed. Never publish it as a replacement.
            raise AgentRebuildPending("AGENT_REBUILD_PENDING: replacement reused the retired sandbox ID")
        try:
            await self._managed_control.verify_generation(
                sandbox, generation=attempt.generation, deadline=deadline, trace_id=trace_id,
            )
        except AgentGenerationMismatchError as exc:
            # Each generation has its own name. A mismatch cannot establish
            # ownership of the instance or justify deleting it.
            raise AgentRebuildPending("AGENT_REBUILD_PENDING: the sandbox generation did not match") from exc
        except AgentFailedError as exc:
            self._fence_retired_instance(lifecycle, sandbox.sandbox_id)
            lifecycle.attempt = None
            await self._request_sandbox_delete(lifecycle)
            raise AgentRebuildPending("AGENT_REBUILD_PENDING: replacement sandbox failed to start") from exc
        except AgentNotVisibleError as exc:
            resume_same_attempt = sandbox.sandbox_id == attempt.deterministic_id
            if resume_same_attempt:
                # Retry the same physical name after the acknowledged instance
                # becomes visible; never mint another generation for this state.
                attempt.sandbox = None
            raise AgentRebuildPending(
                "AGENT_REBUILD_PENDING: replacement sandbox is not visible yet",
                resume_same_attempt=resume_same_attempt,
            ) from exc
        except AgentApiError as exc:
            # Keep the candidate so the next caller can resume polling it.
            raise AgentRebuildPending(
                "AGENT_REBUILD_PENDING: replacement sandbox is not verified yet",
                resume_same_attempt=True,
            ) from exc
        self._clear_retired_instance(lifecycle)
        lifecycle.attempt = None
        return sandbox

    async def _provision_sandbox_with_auto_resume(
        self,
        lifecycle: _SandboxLifecycle,
        attempt: _SandboxAttempt,
        *,
        agent_info: AgentInfo,
        operation: TraceOperation | None,
        trace_id: str | None = None,
    ) -> SandboxInfo:
        """Resume a safe attempt inside the current request and one shared budget."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._probe_settings.wait_running_timeout_seconds
        auto_attempt = 0
        backoff = _AUTO_RESUME_INITIAL_BACKOFF_SECONDS
        while True:
            try:
                sandbox = await self._provision_sandbox(lifecycle, attempt, deadline, trace_id=trace_id)
            except AgentRebuildPending as exc:
                if not exc.resume_same_attempt or lifecycle.attempt is not attempt:
                    raise
                remaining = deadline - loop.time()
                reason = ""
                delay = 0.0
                if auto_attempt >= _AUTO_RESUME_MAX_RETRIES:
                    reason = "retry_limit"
                elif remaining <= 0:
                    reason = "deadline"
                else:
                    delay = min(jittered_delay(backoff), remaining)
                    if delay >= remaining:
                        reason = "deadline"
                if reason:
                    log_agentos(
                        logger,
                        logging.WARNING,
                        "sandbox.create.resume.exhausted",
                        user_id=agent_info.user_id,
                        session_id=str(agent_info.metadata.get("session_id") or ""),
                        agent_type=agent_info.agent_type,
                        instance=attempt.deterministic_id,
                        attempt=auto_attempt,
                        uncertain_attempts=attempt.uncertain_attempts,
                        remaining_s=f"{max(0.0, remaining):.3f}",
                        reason=reason,
                        error=str(exc),
                    )
                    if operation is not None:
                        operation.event(
                            "agent.create.resume.exhausted",
                            {"attempt": auto_attempt, "reason": reason},
                        )
                    raise
                auto_attempt += 1
                log_agentos(
                    logger,
                    logging.INFO,
                    "sandbox.create.resume.scheduled",
                    user_id=agent_info.user_id,
                    session_id=str(agent_info.metadata.get("session_id") or ""),
                    agent_type=agent_info.agent_type,
                    instance=attempt.deterministic_id,
                    attempt=auto_attempt,
                    uncertain_attempts=attempt.uncertain_attempts,
                    delay_s=f"{delay:.3f}",
                    remaining_s=f"{remaining:.3f}",
                    error=str(exc),
                )
                if operation is not None:
                    operation.event(
                        "agent.create.resume",
                        {
                            "attempt": auto_attempt,
                            "instance_id": attempt.deterministic_id,
                        },
                    )
                await asyncio.sleep(delay)
                backoff = min(backoff * 2, _AUTO_RESUME_MAX_BACKOFF_SECONDS)
                continue
            if auto_attempt:
                log_agentos(
                    logger,
                    logging.INFO,
                    "sandbox.create.resume.succeeded",
                    user_id=agent_info.user_id,
                    session_id=str(agent_info.metadata.get("session_id") or ""),
                    agent_type=agent_info.agent_type,
                    instance=attempt.deterministic_id,
                    attempt=auto_attempt,
                    uncertain_attempts=attempt.uncertain_attempts,
                )
            return sandbox

    def _sandbox_physical_name(self, agent_info: AgentInfo) -> str:
        return f"gateway-{agent_info.agent_id}"

    async def _create_agent(self, agent_info: AgentInfo) -> AgentInfo:
        trace_id = str(agent_info.metadata.get("trace_id") or "").strip()
        operation = start_gateway_trace(
            "gw.agent.create",
            attributes={"agent_type": agent_info.agent_type, "user_id": agent_info.user_id},
            trace_context={"x-trace-id": trace_id} if trace_id else None,
        )
        if operation is None:
            return await self._create_agent_impl(agent_info, None, trace_id)
        try:
            with bind_request_trace(operation):
                return await self._create_agent_impl(agent_info, operation, trace_id)
        except asyncio.CancelledError:
            if operation is not None:
                operation.finish("cancelled", reason="create_cancelled")
            raise
        except BaseException as exc:
            if operation is not None:
                outcome = "timeout" if isinstance(exc, (TimeoutError, AgentTimeoutError)) else "failed"
                operation.finish(outcome, reason=type(exc).__name__)
            raise

    async def _create_agent_impl(
        self, agent_info: AgentInfo, operation: TraceOperation | None, trace_id: str = "",
    ) -> AgentInfo:
        try:
            workspace = resolve_agent_workspace(
                agent_info.user_id,
                workspace_root=self._workspace_root,
            )
        except ValueError as exc:
            # workspace 校验失败发生在 create_sandbox 之前，属于可重试的
            # pre-create 错误，避免被缓存为永久 FAILED。
            raise AgentPreCreateError(str(exc)) from exc
        # runtime_spec 获取方式因 agent_type 而异
        web_port = None
        env_vars: dict[str, str] | None = None
        web_port: int | None = None
        if agent_info.agent_type == BUILTIN_AGENT_TYPE:
            # jiuwenswarm: 不从注册中心获取镜像信息，使用内置 runtime_spec
            port = 18092
            runtime_spec: dict[str, Any] = {
                "sandbox_type": "supervisor",
                "runtime": "python3.11",
                "rootfs": {
                    "imageurl": f"{BUILTIN_AGENT_TYPE}-agent-runtime:latest",
                    "user": "agentos",
                },
                "cmds": [["sh", "-c", f"exec jiuwenswarm-agentserver --port {port}"]],
                "probes": self._probe_settings.tcp_probes(port, with_liveness=True),
                "cpu": self._agent_sandbox_cpu,
                "memory": self._agent_sandbox_memory,
            }
            # 不注入 AGENT_SERVER_HOST: 留空让沙箱内 agentserver 自行检测沙箱本地
            # 非 loopback IP(ISOLATED 模式 bind veth 地址,外部可达;见
            # app_agentserver._resolve_bind_host)。单机版默认仍 127.0.0.1。
            # AgentServer 目前只认 JIUWENSWARM_* 旧名，注入时保持旧名。
            env_vars = {
                USER_DIRECTORY_ENV_KEY: workspace,
                "JIUWENSWARM_RUNTIME_PROFILE": "agentos",
                **self._tool_sandbox_env(),
            }
            import json

            from agent_gateway.runtime.cron.factory import load_cron_store_settings

            endpoints = load_cron_store_settings(self._server_config).endpoints
            if endpoints:
                env_vars["JIUWENBOX_ETCD_ENDPOINTS"] = ",".join(endpoints)
            graph_config = self._server_config.get("code_graph")
            if isinstance(graph_config, dict):
                env_vars["JIUWENSWARM_AGENTOS_CODE_GRAPH_CONFIG"] = json.dumps(graph_config)
            sandbox_config = self._server_config.get("sandbox")
            if isinstance(sandbox_config, dict):
                # Deployment defaults only: do not broadcast local host paths,
                # file lists, credentials or Environment resource knobs to users.
                deployment = _pick_keys(sandbox_config, (
                    "type", "enabled", "startup_mode", "url", "template_name",
                    "user", "group",
                ))
                if sandbox_config.get("type") == "adx-environment":
                    # Static tool settings are persisted by deployment. Only
                    # select the managed dynamic-connectivity path in Runtime.
                    deployment = {"type": "adx-environment"}
                conch = sandbox_config.get("conch") if sandbox_config.get("type") != "adx-environment" else None
                if isinstance(conch, dict):
                    deployment["conch"] = _pick_keys(conch, (
                        "vcpu_num", "vcpu_max", "ram_mb", "network",
                    ))
                env_vars["JIUWENSWARM_AGENTOS_SANDBOX_CONFIG"] = json.dumps(deployment)
                sdk_config = str(sandbox_config.get("conch_sdk_config") or "").strip()
                if sdk_config and sandbox_config.get("type") != "adx-environment":
                    env_vars["CONCH_SDK_CONFIG"] = sdk_config
            # create 后 Gateway 通过 frontend WS 代理直连该端口（不走 invoke）。
            extra_metadata: dict[str, Any] = {"agent_port": port}
        else:
            try:
                image_info = await self._registry.get_image_info(agent_info.agent_type)
            except RegistryError as exc:
                if isinstance(exc, RegistryNotFoundError) and exc.is_missing_image(
                    agent_info.agent_type
                ):
                    raise AgentImageNotFound(agent_info.agent_type) from exc
                # Image lookup happens before any create request. It has no
                # side effects, so a transient registry failure must not be
                # cached as a permanent FAILED runtime.
                raise AgentPreCreateError(
                    "AGENT_PRE_CREATE_RETRYABLE: image lookup failed for "
                    f"agent_type={agent_info.agent_type}: {exc}"
                ) from exc
            runtime_spec = _with_web_access_cmds(
                _with_default_third_agent_probes(
                    build_inline_runtime_spec(image_info),
                    ssh_port=_third_agent_probe_port(
                        self._ssh_relay,
                        image_metadata=image_info.metadata,
                    ),
                    probe_settings=self._probe_settings,
                ),
                image_metadata=image_info.metadata,
            )
            web_port = _resolve_agent_web_port(
                image_metadata=image_info.metadata,
            )
            env_raw = image_info.metadata.get("env_vars")
            env_vars = (
                {str(k): str(v) for k, v in dict(env_raw).items()}
                if isinstance(env_raw, dict) and env_raw
                else None
            )
            extra_metadata = {"image_info": dict(image_info.metadata)}
            if web_port is not None:
                extra_metadata["web_port"] = web_port
            # 3rdagent：registry 未带 probes 时补 startup+liveness TCP。
            # 有 access_mode.web 用 web port，否则 SSH（gateway.agentos.ssh.port，
            # 默认 2222）。未改探针配置时 delay=2/failure=8；yaml /
            # AGENTOS_PROBE_* 有改动时与 builtin 共用配置。已有 probes 原样透传。

        started = time.monotonic()

        logical_name = sandbox_name(agent_info.user_id, agent_info.agent_type)
        # The frontend resolves DELETE by ID at execution time. A new
        # generation must never reuse the ID addressed by a previous DELETE.
        generation = agent_info.agent_id
        physical_name = self._sandbox_physical_name(agent_info)
        namespace = self._managed_control.agent_namespace
        # Freeze the create payload once per attempt: a replay of an unknown
        # create must not change the spec (ADX rejects a changed digest) and
        # the sandbox inherits the trace of the request that started it.
        create_env_vars = {
            **(env_vars or {}),
            AGENT_GENERATION_ENV: generation,
            **current_trace_env(),
        }

        # The saved attempt can outlive its caller. Only the body is frozen:
        # every HTTP exchange belongs to the request executing the attempt.
        async def _create_sandbox_once(request_trace_id: str | None) -> SandboxInfo:
            request = SandboxCreateRequest(
                namespace=namespace,
                name=physical_name,
                workspace=workspace,
                runtime_spec=runtime_spec,
                env_vars=create_env_vars,
                builtin=agent_info.agent_type == BUILTIN_AGENT_TYPE,
                web_port=web_port,
                trace_id=request_trace_id,
            )
            if not lifecycle.retired_instance and lifecycle.attempt is None:
                existing = await self._managed_control.find_reusable(
                    request, registry=self._registry, user=agent_info.user_id,
                    framework=agent_info.agent_type, logical_name=logical_name,
                )
                if existing is not None:
                    return existing
            return await self._managed_control.create(request)

        try:
            async with self._sandbox_lifecycle(logical_name) as lifecycle:
                candidate = lifecycle.shared_sandbox
                previous_sandbox = lifecycle.attempt.sandbox if lifecycle.attempt else candidate
                reusable = False
                if (candidate is not None
                        and lifecycle.provisioned_instance == candidate.sandbox_id
                        and not lifecycle.retired_instance and lifecycle.attempt is None):
                    runtimes = await self._agent_manager.list_user_agents(agent_info.user_id)
                    reusable = any(
                        sandbox_name(runtime.info.user_id, runtime.info.agent_type) == logical_name
                        and (
                            (runtime.is_ready() and runtime.info.sandbox_id == candidate.sandbox_id)
                            or (runtime.is_creating()
                                and runtime.info.agent_id == lifecycle.shared_sandbox_owner)
                        )
                        for runtime in runtimes
                    )
                if reusable:
                    sandbox = candidate
                else:
                    attempt = lifecycle.attempt or _SandboxAttempt(
                        generation, deterministic_agent_instance_id(namespace, physical_name), _create_sandbox_once,
                    )
                    sandbox = await self._provision_sandbox_with_auto_resume(
                        lifecycle, attempt, agent_info=agent_info, operation=operation, trace_id=trace_id or None,
                    )
                    lifecycle.shared_sandbox = sandbox if sandbox.sandbox_id == attempt.deterministic_id else None
                    lifecycle.shared_sandbox_owner = agent_info.agent_id if lifecycle.shared_sandbox else ""
                # Protect the result before AgentManager publishes it as READY.
                lifecycle.provisioned_instance = sandbox.sandbox_id
        except asyncio.CancelledError as exc:
            raise AgentCreateInterrupted from exc
        latency_ms = max(0, int((time.monotonic() - started) * 1000))
        instance_id = sandbox.sandbox_id
        agent_info.sandbox_id = instance_id
        session_id = str(agent_info.metadata.get("session_id") or "")
        agent_info.metadata.update(
            {
                "instance_id": instance_id,
                "workspace": workspace,
                "runtime_spec": dict(runtime_spec),
                **extra_metadata,
                "sandbox": dict(sandbox.metadata),
            }
        )
        agent_info.status = AgentStatus.READY
        # When only readiness was resumed, the stored sandbox metadata still
        # identifies the original creator, not the caller completing this step.
        completion_trace_id = trace_id or current_trace_id()
        if not completion_trace_id and sandbox is not previous_sandbox:
            completion_trace_id = str(sandbox.metadata.get("trace_id") or "")
        log_agentos(
            logger,
            logging.INFO,
            "sandbox.create.ok",
            user_id=agent_info.user_id,
            session_id=session_id,
            sandbox_id=instance_id,
            agent_type=agent_info.agent_type,
            instance=instance_id,
            latency_ms=latency_ms,
            trace_id=completion_trace_id,
            # Resources actually sent in runtime_spec (builtin: env/etcd; 3rd: registry).
            cpu=runtime_spec.get("cpu"),
            memory=runtime_spec.get("memory"),
        )

        preparation = None
        if operation is not None:
            owner_task = asyncio.current_task()
            preparation = _PreparationTrace(operation, _ws_readiness_required.get(), owner_task)
            self._preparation_traces[instance_id] = preparation
            if preparation.ws_required and owner_task is not None:
                owner_task.add_done_callback(
                    lambda done: self._preparation_owner_done(instance_id, preparation, done),
                )
        task = asyncio.create_task(
            self._register_agent_traced(agent_info.copy(), preparation),
            name=f"agentos-register-{agent_info.agent_id[:12]}",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return agent_info

    def _runtime_key_values(self, runtime: AgentRuntime) -> dict[str, Any]:
        """Extra key fields for one runtime, kept inside the managed layer."""
        return {
            name: value
            for name, value in zip(self._agent_manager.key_fields, runtime.key, strict=False)
            if name not in ("user_id", "agent_type")
        }

    async def stop_instance(
        self,
        user_id: str,
        agent_type: str,
        instance_id: str,
        *,
        reason: str = DELETE_REASON_EXPLICIT,
    ) -> bool:
        """Stop the local runtime that owns *instance_id*.

        A matching runtime may still be recovering an existing sandbox. The
        manager waits for that creation to settle, then compares the published
        sandbox ID before deleting: a restore of the deleted sandbox is stopped,
        while a replacement sandbox with another ID is preserved. The shared
        retirement path performs the actual sandbox cleanup and registry
        unregister with CAS protection.
        """
        target = str(instance_id or "").strip()
        uid = str(user_id or "").strip()
        normalized_type = str(agent_type or "").strip()
        if not target or not uid or not normalized_type:
            return False
        waited_agent_ids: set[str] = set()
        while True:
            runtimes = await self._agent_manager.list_user_agents(uid)
            matching = [rt for rt in runtimes if rt.info.agent_type == normalized_type]
            for runtime in matching:
                if not runtime.is_ready():
                    continue
                if str(runtime.info.sandbox_id or "") != target:
                    continue
                key_values = self._runtime_key_values(runtime)
                if await self.delete_agent(
                    uid,
                    normalized_type,
                    key_values=key_values or None,
                    expected_agent_id=runtime.info.agent_id,
                    reason=reason,
                ):
                    return True
            pending = [
                rt for rt in matching
                if rt.is_creating() and rt.info.agent_id not in waited_agent_ids
            ]
            if not pending:
                return False
            for runtime in pending:
                waited_agent_ids.add(runtime.info.agent_id)
                key_values = self._runtime_key_values(runtime)
                await self._agent_manager.wait_for_creation(
                    uid,
                    normalized_type,
                    expected_agent_id=runtime.info.agent_id,
                    key_values=key_values or None,
                )

    async def stop_user_instances(
        self,
        user_id: str,
        *,
        reason: str = DELETE_REASON_EXPLICIT,
    ) -> bool:
        """Stop every local managed runtime of *user_id* across agent types."""
        uid = str(user_id or "").strip()
        if not uid:
            return False
        stopped = False
        waited_agent_ids: set[str] = set()
        attempted_agent_ids: set[str] = set()
        while True:
            runtimes = await self._agent_manager.list_user_agents(uid)
            ready = [
                rt for rt in runtimes
                if rt.is_ready() and rt.info.agent_id not in attempted_agent_ids
            ]
            if ready:
                for runtime in ready:
                    attempted_agent_ids.add(runtime.info.agent_id)
                    key_values = self._runtime_key_values(runtime)
                    if await self.delete_agent(
                        uid,
                        runtime.info.agent_type,
                        key_values=key_values or None,
                        expected_agent_id=runtime.info.agent_id,
                        reason=reason,
                    ):
                        stopped = True
                continue
            pending = [
                rt for rt in runtimes
                if rt.is_creating() and rt.info.agent_id not in waited_agent_ids
            ]
            if not pending:
                return stopped
            for runtime in pending:
                waited_agent_ids.add(runtime.info.agent_id)
                key_values = self._runtime_key_values(runtime)
                await self._agent_manager.wait_for_creation(
                    uid,
                    runtime.info.agent_type,
                    expected_agent_id=runtime.info.agent_id,
                    key_values=key_values or None,
                )

    async def delete_agent(
        self,
        user_id: str,
        agent_type: str,
        *,
        key_values: dict[str, Any] | None = None,
        idle_timeout_seconds: float | None = None,
        expected_agent_id: str | None = None,
        reason: str = DELETE_REASON_EXPLICIT,
    ) -> bool:
        if _cleanup_nested_delete.get() and current_cleanup_trace() is not None:
            return await self._delete_agent_impl(
                user_id, agent_type, key_values=key_values, idle_timeout_seconds=idle_timeout_seconds,
                expected_agent_id=expected_agent_id, reason=reason,
            )
        _, root = _cleanup_trigger.get()
        if reason == DELETE_REASON_IDLE and root and idle_timeout_seconds is not None:
            return await self._delete_idle_agent(
                user_id, agent_type, key_values=dict(key_values or {}),
                idle_timeout_seconds=float(idle_timeout_seconds),
                expected_agent_id=expected_agent_id,
                trace_on_pop=True, reason=reason,
            )
        with trace_operation(
            "gw.agent.delete",
            attributes={"source": reason, "trigger": reason, "user_id": user_id, "agent_type": agent_type},
            root=root,
        ) as operation:
            with bind_cleanup_trace(operation):
                return await self._delete_agent_impl(
                    user_id, agent_type, key_values=key_values, idle_timeout_seconds=idle_timeout_seconds,
                    expected_agent_id=expected_agent_id, reason=reason,
                )

    async def _delete_agent_impl(
        self,
        user_id: str,
        agent_type: str,
        *,
        key_values: dict[str, Any] | None = None,
        idle_timeout_seconds: float | None = None,
        expected_agent_id: str | None = None,
        reason: str = DELETE_REASON_EXPLICIT,
    ) -> bool:
        """Delete agent mapping, release its Environment sandbox, unregister registry.

        When ``idle_timeout_seconds`` is set, only delete a READY agent that is
        unheld (``task_count == 0``) and idle beyond the timeout. Returns whether
        an agent was deleted.
        """
        resolved_key_values = dict(key_values or {})
        if idle_timeout_seconds is not None:
            return await self._delete_idle_agent(
                user_id,
                agent_type,
                key_values=resolved_key_values,
                idle_timeout_seconds=float(idle_timeout_seconds),
                expected_agent_id=expected_agent_id,
                reason=reason,
            )

        target_agent_id = expected_agent_id
        while True:
            async with self._sandbox_lifecycle(sandbox_name(user_id, agent_type)) as lifecycle:
                current = await self._agent_manager.get_agent(
                    user_id, agent_type, key_values=resolved_key_values or None,
                )
                if current is None or (target_agent_id and current.info.agent_id != target_agent_id):
                    _cleanup_step("runtime", "skipped", "no_runtime" if current is None else "replaced")
                    return False
                target_agent_id = current.info.agent_id
                if not current.is_creating():
                    runtime = await self._agent_manager.pop_agent(
                        user_id, agent_type, key_values=resolved_key_values or None,
                        expected_agent_id=target_agent_id,
                        include_shared_sandbox=True,
                        reason=reason,
                    )
                    if runtime is None:
                        _cleanup_step("runtime", "skipped", "replaced")
                        return False
                    _cleanup_identity(runtime.info)
                    _cleanup_step("runtime", "success", "removed")
                    await self._retire_sandbox(lifecycle, runtime.info)
                    await self._evict_current_agent_type_if_unused(
                        user_id, agent_type
                    )
                    return True
            # The creator may need this lifecycle lock to finish. Never wait for
            # its settled signal while holding that lock.
            if not await self._agent_manager.wait_for_creation(
                user_id, agent_type, expected_agent_id=target_agent_id,
                key_values=resolved_key_values or None,
            ):
                _cleanup_step("runtime", "skipped", "creating")
                return False

    async def _delete_idle_agent(
        self,
        user_id: str,
        agent_type: str,
        *,
        key_values: dict[str, Any],
        idle_timeout_seconds: float,
        expected_agent_id: str | None = None,
        trace_on_pop: bool = False,
        reason: str = DELETE_REASON_IDLE,
    ) -> bool:
        """Atomically pop an idle agent then run shared delete cleanup."""
        key = AgentRuntime.build_key(
            self._agent_manager.key_fields,
            user_id=user_id,
            agent_type=agent_type,
            key_values=key_values or None,
        )
        async with self._sandbox_lifecycle(sandbox_name(user_id, agent_type)) as lifecycle:
            runtime = await self._agent_manager.pop_if_idle(
                key,
                idle_timeout_seconds,
                expected_agent_id=expected_agent_id,
                include_shared_sandbox=True,
                reason=reason,
            )
            if runtime is None:
                if not trace_on_pop:
                    _cleanup_step("runtime", "skipped", "not_idle")
                return False
            agent_info = runtime.info
            scope = trace_operation("gw.agent.delete", root=True, attributes={
                "source": reason, "trigger": reason,
                "user_id": agent_info.user_id, "agent_type": agent_info.agent_type,
            }) if trace_on_pop else nullcontext(current_cleanup_trace())
            with scope as operation, bind_cleanup_trace(operation):
                _cleanup_identity(agent_info)
                _cleanup_step("runtime", "success", "popped")
                log_agentos(
                    logger,
                    logging.INFO,
                    "sandbox.reclaim",
                    user_id=agent_info.user_id,
                    session_id=str(agent_info.metadata.get("session_id") or ""),
                    sandbox_id=str(agent_info.sandbox_id or ""),
                    agent_type=agent_info.agent_type,
                    instance=str(agent_info.sandbox_id or ""),
                    idle_timeout=f"{idle_timeout_seconds:.0f}s",
                )
                await self._retire_sandbox(lifecycle, agent_info, best_effort_registry=True)
                await self._evict_current_agent_type_if_unused(
                    agent_info.user_id, agent_info.agent_type
                )
                return True

    async def _evict_current_agent_type_if_unused(
        self, user_id: str, agent_type: str
    ) -> None:
        """Drop cached current agent_type once that user's offline runtime is gone."""
        uid = str(user_id or "").strip()
        if not uid or self._current_agent_types.get(uid) != agent_type:
            return
        if self._agent_manager.get_user_connection_count(uid) > 0:
            return
        remaining = await self._agent_manager.list_user_agents(uid)
        if any(rt.info.agent_type == agent_type for rt in remaining):
            return
        self._current_agent_types.pop(uid, None)

    async def _cleanup_agent_on_network_failure(
        self,
        runtime: AgentRuntime,
        *,
        reason: str,
    ) -> None:
        """AgentServer 网络层错误后的强制清理。

        instance 已不可达（连接重试耗尽 / 请求超时 / 连接断开）时复用
        :meth:`delete_agent` 的强制删除路径（不检查 task_count / idle）：
        关闭 WS 直连 → 删除 Environment 沙箱 → 移除内存 runtime → 注销注册中心
        instance 条目。后续请求会触发重新建沙箱，避免死沙箱与僵尸注册条目。

        清理在独立后台任务中执行，并用 :func:`asyncio.shield` 与调用方取消
        解耦：北向 SSH 会话关闭会 cancel relay 任务，但不能打断删沙箱 /
        去 runtime / 注销，否则下次 switch 会复用死 runtime 导致自愈失败。
        """
        info = runtime.info
        session_id = str(info.metadata.get("session_id") or "")
        sandbox_id = str(info.sandbox_id or "")
        logger.warning(
            "[AgentOSRouter] sandbox cleanup on network failure: "
            "user_id=%s session_id=%s sandbox_id=%s agent_type=%s reason=%s",
            info.user_id,
            session_id,
            sandbox_id,
            info.agent_type,
            reason,
        )
        task = asyncio.create_task(
            self._run_network_failure_delete(runtime, reason=reason),
            name=f"agentos-netfail-cleanup-{info.user_id[:24]}",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            log_agentos(
                logger,
                logging.INFO,
                "sandbox.cleanup.detached",
                user_id=info.user_id,
                session_id=session_id,
                sandbox_id=sandbox_id,
                agent_type=info.agent_type,
                instance=sandbox_id,
                reason=reason,
            )
            raise

    async def _run_network_failure_delete(self, runtime: AgentRuntime, *, reason: str = "network_failure") -> None:
        """Force-delete the agent; isolated so relay cancel cannot abort it."""
        info = runtime.info
        if await self._managed_control.retain_after_disconnect(
            info.sandbox_id, info.metadata.get("runtime_spec") or {}, builtin=info.agent_type == BUILTIN_AGENT_TYPE,
        ):
            # Not counted as a cleanup, but must stay visible: this is the half of
            # the network-jitter signal where the platform kept the sandbox, and
            # without it consumers would read network_failure as "all failures".
            log_agentos(
                logger,
                logging.INFO,
                "sandbox.cleanup.retained",
                user_id=info.user_id,
                sandbox_id=str(info.sandbox_id or ""),
                agent_type=info.agent_type,
                instance=str(info.sandbox_id or ""),
                reason=reason,
            )
            if await self._agent_manager.is_current(runtime):
                await self._close_ws_client(info.sandbox_id)
            return
        session_id = str(info.metadata.get("session_id") or "")
        key_values: dict[str, Any] | None = None
        if "session_id" in self._agent_manager.key_fields and session_id:
            key_values = {"session_id": session_id}
        deleted = False
        try:
            delete_reason = (
                DELETE_REASON_INSTANCE_UNAVAILABLE
                if reason.startswith("instance_unavailable:")
                else DELETE_REASON_NETWORK_FAILURE
            )
            token = _cleanup_trigger.set((delete_reason, False))
            try:
                deleted = await self.delete_agent(
                    info.user_id,
                    info.agent_type,
                    key_values=key_values,
                    expected_agent_id=info.agent_id,
                    reason=delete_reason,
                )
            finally:
                _cleanup_trigger.reset(token)
        except Exception:  # noqa: BLE001 - cleanup must not mask the route error
            logger.exception(
                "[AgentOSRouter] network-failure cleanup failed: "
                "user_id=%s agent_type=%s sandbox_id=%s",
                info.user_id,
                info.agent_type,
                str(info.sandbox_id or ""),
            )

        if deleted:
            # Count only actual deletions, matching the delayed level: a sandbox
            # kept by retain_after_disconnect, or a delete_agent that returned
            # False, must not inflate the cleanup count.
            log_agentos(
                logger,
                logging.INFO,
                "sandbox.cleanup.triggered",
                user_id=info.user_id,
                session_id=session_id,
                sandbox_id=str(info.sandbox_id or ""),
                agent_type=info.agent_type,
                instance=str(info.sandbox_id or ""),
                cleanup_level="network_failure",
                reason=reason,
            )

        # 故障强删成功后，在线用户直接后台预热，避免下一条消息再等冷启动。
        if (
            deleted
            and info.agent_type == BUILTIN_AGENT_TYPE
            and self._agent_manager.get_user_connection_count(info.user_id) > 0
        ):
            try:
                log_agentos(
                    logger,
                    logging.INFO,
                    "sandbox.warmup.after_failure",
                    user_id=info.user_id,
                    session_id=session_id,
                    agent_type=info.agent_type,
                    sandbox_id=str(info.sandbox_id or ""),
                    reason=reason,
                )
                self._schedule_connect_warmup(
                    info.user_id, require_online=True,
                )
            except Exception:  # noqa: BLE001 - cleanup must not mask the route error
                logger.exception(
                    "[AgentOSRouter] failure warmup scheduling failed: "
                    "user_id=%s agent_type=%s",
                    info.user_id,
                    info.agent_type,
                )

    async def _cleanup_agent_after_create_not_running(
        self,
        agent_info: AgentInfo,
        *,
        exc: BaseException,
    ) -> None:
        with trace_operation(
            "gw.agent.delete",
            attributes={"source": "create_not_running", "trigger": "create_not_running", "user_id": agent_info.user_id,
                        "agent_type": agent_info.agent_type, "instance_id": str(agent_info.sandbox_id or "")},
        ) as operation:
            with bind_cleanup_trace(operation):
                token = _cleanup_nested_delete.set(True)
                try:
                    await self._cleanup_agent_after_create_not_running_impl(agent_info, exc=exc)
                finally:
                    _cleanup_nested_delete.reset(token)

    async def _cleanup_agent_after_create_not_running_impl(
        self,
        agent_info: AgentInfo,
        *,
        exc: BaseException,
    ) -> None:
        """create 已成功但一直未 running：删沙箱并注销注册中心占位行。

        登记发生在 wait 之前。探针超时 / failed 时若只打日志，Environment 实例和
        ``POST /api/instances`` 写入的条目都会留下。与请求路径
        :meth:`_cleanup_agent_on_instance_unavailable` 共用 :meth:`delete_agent`；
        runtime 若已被并发 cleanup 摘掉，仍补一次 unregister（幂等）。
        """
        session_id = str(agent_info.metadata.get("session_id") or "")
        sandbox_id = str(agent_info.sandbox_id or "")
        log_agentos(
            logger,
            logging.WARNING,
            "sandbox.cleanup.not_running",
            user_id=agent_info.user_id,
            session_id=session_id,
            sandbox_id=sandbox_id,
            agent_type=agent_info.agent_type,
            instance=sandbox_id,
            reason=type(exc).__name__,
        )
        key_values: dict[str, Any] | None = None
        if "session_id" in self._agent_manager.key_fields and session_id:
            key_values = {"session_id": session_id}
        try:
            if await self.delete_agent(
                agent_info.user_id,
                agent_info.agent_type,
                key_values=key_values,
                expected_agent_id=agent_info.agent_id,
                reason=DELETE_REASON_CREATE_NOT_RUNNING,
            ):
                return
        except Exception as cleanup_exc:  # noqa: BLE001 - background register must not raise
            _cleanup_step("delete", "failed", type(cleanup_exc).__name__)
            logger.exception(
                "[AgentOSRouter] not-running cleanup failed: "
                "user_id=%s agent_type=%s sandbox_id=%s",
                agent_info.user_id,
                agent_info.agent_type,
                sandbox_id,
            )

        # A delayed unregister uses the same service ID as the replacement.
        # Keep the check and unregister under the same lock as new registration.
        async with self._sandbox_lifecycle(sandbox_name(agent_info.user_id, agent_info.agent_type)) as lifecycle:
            if lifecycle.attempt is not None or await self._agent_manager.get_agent(
                agent_info.user_id, agent_info.agent_type, key_values=key_values,
            ) is not None:
                return
            try:
                await self._unregister_agent(agent_info)
            except Exception as cleanup_exc:
                _cleanup_step("registry", "failed", type(cleanup_exc).__name__)
                logger.exception("Registry unregister failed: agent_id=%s", agent_info.agent_id)

    async def _cleanup_agent_on_instance_unavailable(
        self,
        runtime: AgentRuntime,
        *,
        exc: BaseException,
    ) -> None:
        """wait_until_running 确认实例不可用（不存在/停止）时的强制清理。

        与 :meth:`_cleanup_agent_on_network_failure` 同一删除重建流程（关闭
        WS → 删除沙箱 → 移除 runtime → 注销注册中心），但记录独立日志事件
        ``sandbox.cleanup.instance_unavailable``，便于与普通网络错误区分触发源。
        """
        info = runtime.info
        session_id = str(info.metadata.get("session_id") or "")
        sandbox_id = str(info.sandbox_id or "")
        log_agentos(
            logger,
            logging.WARNING,
            "sandbox.cleanup.instance_unavailable",
            user_id=info.user_id,
            session_id=session_id,
            sandbox_id=sandbox_id,
            agent_type=info.agent_type,
            instance=sandbox_id,
            reason=type(exc).__name__,
        )
        await self._cleanup_agent_on_network_failure(
            runtime, reason=f"instance_unavailable:{type(exc).__name__}"
        )

    async def _delete_retired_sandbox(self, lifecycle: _SandboxLifecycle) -> None:
        # The frontend may ACK before its background kill runs, or lose its
        # response after accepting the request. In both cases give that kill
        # time to complete before a positive observation can trigger a retry.
        lifecycle.retired_delete_attempts += 1
        # This runs inside an unbounded retry loop, so log sparsely like the
        # neighbouring cleanup paths do (see _RETIRED_SANDBOX_LOG_EVERY usage);
        # an unconditional INFO here floods logs for a stuck sandbox.
        if (
            lifecycle.retired_delete_attempts == 1
            or lifecycle.retired_delete_attempts % _RETIRED_SANDBOX_LOG_EVERY == 0
        ):
            log_agentos(
                logger,
                logging.INFO,
                "sandbox.delete.retry",
                sandbox_id=str(lifecycle.retired_instance or ""),
                instance=str(lifecycle.retired_instance or ""),
                attempt=lifecycle.retired_delete_attempts,
            )
        else:
            log_agentos(
                logger,
                logging.DEBUG,
                "sandbox.delete.retry",
                sandbox_id=str(lifecycle.retired_instance or ""),
                instance=str(lifecycle.retired_instance or ""),
                attempt=lifecycle.retired_delete_attempts,
            )
        retry_delay = max(1.0, self._probe_settings.wait_running_interval_seconds)
        try:
            async with asyncio.timeout(self._probe_settings.wait_running_timeout_seconds):
                await self._managed_control.delete(lifecycle.retired_instance)
            lifecycle.retired_last_error = ""
            # Terminal success summary: the per-attempt logs are sparse, so the
            # total retry count would otherwise be unrecoverable at INFO level.
            log_agentos(
                logger,
                logging.INFO,
                "sandbox.delete.done",
                sandbox_id=str(lifecycle.retired_instance or ""),
                instance=str(lifecycle.retired_instance or ""),
                attempts=lifecycle.retired_delete_attempts,
            )
        except (AgentRequestNotSentError, AgentDeleteRejectedError) as exc:
            lifecycle.retired_last_error = f"{type(exc).__name__}: {exc}"
            retry_delay = max(0.01, self._probe_settings.wait_running_interval_seconds)
            raise
        except Exception as exc:
            lifecycle.retired_last_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            lifecycle.delete_retry_at = asyncio.get_running_loop().time() + retry_delay

    async def _request_sandbox_delete(self, lifecycle: _SandboxLifecycle) -> bool:
        """Request deletion and return whether the frontend definitely rejected it."""
        try:
            await self._delete_retired_sandbox(lifecycle)
            if get_cleanup_result("frontend.delete") is None:
                _cleanup_step("frontend", "incomplete", "result_unconfirmed")
        except Exception as exc:
            _cleanup_step("frontend", "failed", type(exc).__name__)
            attempt = lifecycle.retired_delete_attempts
            if attempt == 1 or attempt % _RETIRED_SANDBOX_LOG_EVERY == 0:
                logger.exception(
                    "Environment sandbox delete failed: name=%s instance=%s attempt=%s",
                    lifecycle.name,
                    lifecycle.retired_instance,
                    attempt,
                )
            else:
                logger.debug(
                    "Environment sandbox delete failed: name=%s instance=%s attempt=%s: %s",
                    lifecycle.name,
                    lifecycle.retired_instance,
                    attempt,
                    exc,
                )
            return isinstance(exc, (AgentRequestNotSentError, AgentDeleteRejectedError))
        return False

    async def _retire_sandbox(
        self, lifecycle: _SandboxLifecycle, agent_info: AgentInfo, *, best_effort_registry: bool = False,
    ) -> None:
        """Fence the old runtime until a replacement can be verified."""
        instance_id = str(agent_info.sandbox_id or "")
        if instance_id:
            if lifecycle.provisioned_instance == instance_id:
                lifecycle.provisioned_instance = ""
                lifecycle.shared_sandbox = None
                lifecycle.shared_sandbox_owner = ""
            self._fence_retired_instance(lifecycle, instance_id)
            lifecycle.attempt = None
        # A reconnect may cancel delayed cleanup after the runtime was popped.
        # Finish the retirement before releasing the per-name lock.
        cleanup = asyncio.create_task(self._finish_sandbox_retirement(lifecycle, agent_info, best_effort_registry))
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await asyncio.gather(cleanup, return_exceptions=True)
            raise

    async def _finish_sandbox_retirement(
        self, lifecycle: _SandboxLifecycle, agent_info: AgentInfo, best_effort_registry: bool,
    ) -> None:
        instance_id = str(agent_info.sandbox_id or "")
        self._running_observations.pop((instance_id, getattr(agent_info, "agent_id", None)), None)
        self._web_ready_sandboxes = {
            key for key in self._web_ready_sandboxes if key[0] != instance_id
        }
        if instance_id:
            self._channel_synced_sandboxes.discard(instance_id)
            self._channel_sync_failures.pop(instance_id, None)
        await self._close_ws_client(agent_info.sandbox_id)
        if instance_id:
            await self._request_sandbox_delete(lifecycle)
        else:
            _cleanup_step("frontend", "skipped", "no_instance")
        try:
            await self._unregister_agent_with_retry(agent_info)
        except Exception as exc:
            _cleanup_step("registry", "failed", type(exc).__name__)
            if not best_effort_registry:
                raise
            logger.exception("Registry unregister failed: agent_id=%s", agent_info.agent_id)

    async def _unregister_agent(self, agent_info: AgentInfo) -> None:
        await self._registry.unregister_agent(
            agent_info.agent_id,
            user_id=agent_info.user_id,
            agent_type=agent_info.agent_type,
            expected_instance_id=str(agent_info.sandbox_id or ""),
        )
        if get_cleanup_result("registry.unregister") is None:
            _cleanup_step("registry", "incomplete", "result_unconfirmed")

    async def _unregister_agent_with_retry(self, agent_info: AgentInfo) -> None:
        """Retry registry unregister with the original service_id/instance_id.

        The runtime has already been popped before retirement runs, so retrying
        through the outer deletion handler cannot find it again. Keep the
        identity here and retry the CAS unregister directly, then alarm when
        the bounded budget is exhausted.
        """
        last_error: BaseException | None = None
        service_id = instance_service_id(agent_info.user_id, agent_info.agent_type)
        sandbox_id = str(agent_info.sandbox_id or "")
        for attempt in range(1, _REGISTRY_UNREGISTER_MAX_ATTEMPTS + 1):
            try:
                await self._unregister_agent(agent_info)
                if attempt > 1:
                    log_agentos(
                        logger,
                        logging.INFO,
                        "sandbox.retire.registry.ok",
                        user_id=agent_info.user_id,
                        session_id=str(agent_info.metadata.get("session_id") or ""),
                        sandbox_id=sandbox_id,
                        agent_type=agent_info.agent_type,
                        instance=sandbox_id,
                        service_id=service_id,
                        attempts=attempt,
                    )
                return
            except asyncio.CancelledError:
                raise
            except RegistryValidationError:
                raise
            except Exception as exc:  # noqa: BLE001 - retried below, then reported
                last_error = exc
                _cleanup_step("registry", "failed", type(exc).__name__)
                if attempt >= _REGISTRY_UNREGISTER_MAX_ATTEMPTS:
                    break
                delay = compute_backoff_delay(
                    attempt,
                    initial_delay=_REGISTRY_UNREGISTER_RETRY_INITIAL_SECONDS,
                    multiplier=_REGISTRY_BACKOFF_MULTIPLIER,
                    max_delay=_REGISTRY_UNREGISTER_RETRY_MAX_SECONDS,
                )
                log_agentos(
                    logger,
                    logging.WARNING,
                    "sandbox.retire.registry.retry",
                    user_id=agent_info.user_id,
                    session_id=str(agent_info.metadata.get("session_id") or ""),
                    sandbox_id=sandbox_id,
                    agent_type=agent_info.agent_type,
                    instance=sandbox_id,
                    service_id=service_id,
                    attempt=attempt,
                    error=type(exc).__name__,
                    sleep=f"{delay:.1f}s",
                )
                await asyncio.sleep(delay)
        log_agentos(
            logger,
            logging.ERROR,
            "sandbox.retire.registry_exhausted",
            user_id=agent_info.user_id,
            session_id=str(agent_info.metadata.get("session_id") or ""),
            sandbox_id=sandbox_id,
            agent_type=agent_info.agent_type,
            instance=sandbox_id,
            service_id=service_id,
            attempts=_REGISTRY_UNREGISTER_MAX_ATTEMPTS,
            error=type(last_error).__name__ if last_error is not None else "unknown",
        )
        if last_error is not None:
            raise last_error

    async def _call_registry_with_backoff(
        self,
        event: str,
        operation: Callable[[], Awaitable[Any]],
        *,
        agent_info: AgentInfo,
        ok_fields: dict[str, Any] | None = None,
        observation: dict[str, bool] | None = None,
    ) -> bool:
        """注册中心写操作 + 指数退避重试。

        - ``RegistryConnectionError``（网络抖动 / 临时不可用 / 超时）及其它
          5xx ``RegistryHTTPError``：按指数退避（初始 1s、倍率 2、上限 30s）
          重试，直至成功或 agent 已被删除；一旦退避达到封顶 30s（注册中心在
          本轮请求周期内持续不可恢复）则记 error 后放弃本轮；
        - ``RegistryConflictError``（409）：``instance_service_id`` 为幂等
          upsert，409 通常为并发写冲突，立即重试一次以最新数据覆盖；
        - ``RegistryValidationError`` / ``RegistryNotFoundError``：语义错误，
          快速失败不重试。

        每次尝试前确认内存 runtime 仍存在：网络失败清理可能已删除该 agent，
        此时终止重试，避免把已清理的实例写回注册中心。
        """
        user_id = agent_info.user_id
        agent_type = agent_info.agent_type
        sandbox_id = str(agent_info.sandbox_id or "")
        session_id = str(agent_info.metadata.get("session_id") or "")
        key_values: dict[str, Any] | None = None
        if "session_id" in self._agent_manager.key_fields and session_id:
            key_values = {"session_id": session_id}
        fields = {
            "user_id": user_id,
            "session_id": session_id,
            "sandbox_id": sandbox_id,
            "agent_type": agent_type,
            "instance": sandbox_id,
        }
        attempt = 0
        conflict_retried = False
        while True:
            attempt += 1
            try:
                async with self._sandbox_lifecycle(sandbox_name(user_id, agent_type)):
                    live = await self._agent_manager.get_agent(
                        user_id, agent_type, key_values=key_values,
                    )
                    if live is None or live.info.agent_id != agent_info.agent_id:
                        if observation is not None:
                            observation["skipped_deleted"] = True
                        log_agentos(logger, logging.INFO, f"{event}.skip_deleted", **fields)
                        return False
                    await operation()
            except RegistryConflictError as exc:
                if conflict_retried:
                    log_agentos(
                        logger,
                        logging.WARNING,
                        f"{event}.fail",
                        error=str(exc),
                        reason="conflict_persisted",
                        **fields,
                    )
                    return False
                conflict_retried = True
                log_agentos(
                    logger,
                    logging.WARNING,
                    f"{event}.retry",
                    attempt=attempt,
                    error="conflict",
                    **fields,
                )
                continue
            except (RegistryValidationError, RegistryNotFoundError) as exc:
                log_agentos(
                    logger,
                    logging.WARNING,
                    f"{event}.fail",
                    error=str(exc),
                    reason="non_retryable",
                    **fields,
                )
                return False
            except RegistryError as exc:
                delay = compute_backoff_delay(
                    attempt,
                    initial_delay=_REGISTRY_BACKOFF_INITIAL_SECONDS,
                    multiplier=_REGISTRY_BACKOFF_MULTIPLIER,
                    max_delay=_REGISTRY_BACKOFF_MAX_SECONDS,
                )
                if delay >= _REGISTRY_BACKOFF_MAX_SECONDS:
                    # 退避已达到封顶 30s：注册中心在本轮请求周期内持续不可恢复，
                    # 不再继续尝试，记 error 后放弃本轮注册/更新。
                    log_agentos(
                        logger,
                        logging.ERROR,
                        f"{event}.unrecoverable",
                        attempt=attempt,
                        error=type(exc).__name__,
                        sleep=f"{delay:.1f}s",
                        **fields,
                    )
                    return False
                log_agentos(
                    logger,
                    logging.WARNING,
                    f"{event}.retry",
                    attempt=attempt,
                    error=type(exc).__name__,
                    sleep=f"{delay:.1f}s",
                    **fields,
                )
                await asyncio.sleep(delay)
                continue
            log_agentos(
                logger,
                logging.INFO,
                f"{event}.ok",
                attempt=attempt,
                **{**fields, **(ok_fields or {})},
            )
            return True

    def _preparation_fail(self, instance_id: str, outcome: str, reason: str) -> None:
        preparation = self._preparation_traces.pop(instance_id, None)
        if preparation is not None:
            preparation.operation.finish(outcome, reason=reason)

    def _preparation_owner_done(
        self, instance_id: str, preparation: _PreparationTrace, task: asyncio.Task[Any],
    ) -> None:
        if (
            self._preparation_traces.get(instance_id) is preparation
            and not preparation.ready
            and not self._ws_pool.is_connecting(instance_id)
        ):
            outcome = "cancelled" if task.cancelled() else "incomplete"
            preparation.operation.record_outcome(outcome, reason="ws_readiness_unconfirmed")
            self._preparation_ready(instance_id, confirmed=False)

    def _observe_ws_ready(self, instance_id: str, client: WebSocketAgentServerClient) -> None:
        confirmed = getattr(client, "server_ready", None) is not False
        if not confirmed:
            preparation = self._preparation_traces.get(instance_id)
            if preparation is not None:
                preparation.operation.record_outcome("incomplete", reason="ws_readiness_unconfirmed")
        self._preparation_ready(instance_id, confirmed=confirmed)

    def _preparation_ready(self, instance_id: str, *, confirmed: bool = True) -> None:
        preparation = self._preparation_traces.get(instance_id)
        if preparation is not None:
            preparation.ready = True
            if confirmed:
                preparation.operation.event("agent.ready")
            if preparation.registered:
                self._preparation_fail(instance_id, "success", "")

    async def _register_agent_traced(
        self, agent_info: AgentInfo, preparation: _PreparationTrace | None,
    ) -> None:
        operation = preparation.operation if preparation is not None else None
        if operation is None:
            await self._register_agent(agent_info)
            return
        instance_id = str(agent_info.sandbox_id or "")
        try:
            with bind_request_trace(operation):
                await self._register_agent(agent_info, operation)
        except asyncio.CancelledError:
            if operation is not None:
                operation.record_outcome("cancelled", reason="registration_cancelled")
            raise
        except BaseException as exc:
            if operation is not None:
                operation.record_outcome("failed", reason=type(exc).__name__)
            raise
        finally:
            if operation is not None and preparation is not None:
                preparation.registered = True
                if not preparation.ws_required:
                    self._preparation_ready(instance_id, confirmed=operation.outcome == "success")
                elif preparation.ready:
                    self._preparation_fail(instance_id, "success", "")

    async def _register_agent(
        self, agent_info: AgentInfo, operation: TraceOperation | None = None,
    ) -> None:
        # 网络失败清理（delete_agent 强制路径）可能先于本后台任务执行：注册前
        # 确认内存 runtime 仍存在（强制删除会 pop 掉 runtime），避免清理注销后
        # 又把僵尸 instance 条目写回注册中心。
        try:
            observation: dict[str, bool] = {}
            if not await self._call_registry_with_backoff(
                "registry.register",
                lambda: self._registry.register_agent(agent_info),
                agent_info=agent_info,
                observation=observation,
            ):
                if operation is not None:
                    if observation.get("skipped_deleted"):
                        operation.record_outcome("incomplete", reason="registry_skipped_deleted")
                    else:
                        operation.record_outcome("failed", reason="registry_post_failed")
                # 只在「注册中心写不进去」时补登：skipped_deleted 说明 runtime
                # 已删或已换代，补登会把已退役的实例写回注册中心。
                if not observation.get("skipped_deleted"):
                    name = sandbox_name(agent_info.user_id, agent_info.agent_type)
                    self._pending_registers[name] = agent_info
                    log_agentos(
                        logger, logging.WARNING, "sandbox.register.pending",
                        user_id=agent_info.user_id, agent_type=agent_info.agent_type,
                        instance=str(agent_info.sandbox_id or ""),
                    )
                return

            # create 返回时沙箱通常还在探针中：address 与 node 都留空。
            # 等到 status=running 后再读 node_ip / sandbox_ip（含 jiuwenbox
            # ip_address），PATCH 注册中心 placement，供调度/路由使用。
            # 一直到不了 running（超时 / failed）时删沙箱并注销刚才写入的登记，
            # 避免 CREATING 实例和占位 registry 行一直留着（cron 无用户断连回收）。
            sandbox_id = str(agent_info.sandbox_id or "").strip()
            trace_id = str(agent_info.metadata.get("trace_id") or "").strip()
            try:
                if _ws_readiness_required.get():
                    instance_info = await self._consume_running_observation(
                        agent_info, "registration", trace_id=trace_id,
                    )
                else:
                    instance_info = await self._wait_environment_running(
                        sandbox_id,
                        user_id=str(agent_info.user_id or ""),
                        session_id=str(agent_info.metadata.get("session_id") or ""),
                        agent_type=str(agent_info.agent_type or ""),
                        trace_id=trace_id,
                    )
            except AgentApiError as exc:
                if operation is not None:
                    outcome = "timeout" if isinstance(exc, AgentTimeoutError) else "failed"
                    operation.record_outcome(outcome, reason=type(exc).__name__)
                await self._cleanup_agent_after_create_not_running(
                    agent_info, exc=exc
                )
                return
            node_ip, sandbox_ip = _extract_placement_ips(instance_info)
            if not (node_ip or sandbox_ip):
                if operation is not None:
                    operation.record_outcome("incomplete", reason="placement_missing")
                log_agentos(
                    logger,
                    logging.WARNING,
                    "registry.instance.skip_no_ip",
                    user_id=agent_info.user_id,
                    session_id=str(agent_info.metadata.get("session_id") or ""),
                    sandbox_id=sandbox_id,
                    agent_type=agent_info.agent_type,
                    instance=sandbox_id,
                )
                return
            service_id = instance_service_id(
                agent_info.user_id, agent_info.agent_type
            )
            observation.clear()
            updated = await self._call_registry_with_backoff(
                "registry.instance",
                lambda: self._registry.update_instance(
                    service_id,
                    node=node_ip or None,
                    address=sandbox_ip or None,
                    instance_id=str(agent_info.sandbox_id or "").strip() or None,
                ),
                agent_info=agent_info,
                observation=observation,
                ok_fields={
                    "service_id": service_id,
                    "node": node_ip,
                    "address": sandbox_ip,
                    "instance_id": str(agent_info.sandbox_id or ""),
                },
            )
            if not updated and operation is not None:
                if observation.get("skipped_deleted"):
                    operation.record_outcome("incomplete", reason="registry_skipped_deleted")
                else:
                    operation.record_outcome("failed", reason="registry_patch_failed")
        except Exception as exc:
            if operation is not None:
                operation.record_outcome("failed", reason=type(exc).__name__)
            logger.exception(
                format_agentos(
                    "registry.instance.fail",
                    user_id=agent_info.user_id,
                    session_id=str(agent_info.metadata.get("session_id") or ""),
                    sandbox_id=str(agent_info.sandbox_id or ""),
                    agent_type=agent_info.agent_type,
                    instance=str(agent_info.sandbox_id or ""),
                    error="update_failed",
                ),
                extra=agentos_extra(
                    session_id=str(agent_info.metadata.get("session_id") or ""),
                    sandbox_id=str(agent_info.sandbox_id or ""),
                ),
            )

    @staticmethod
    def _extract_user_id(envelope: E2AEnvelope) -> str:
        user_id = str(envelope.user_id or "").strip()
        if not user_id:
            raise ValueError("user_id is required for AgentOS routing")
        return user_id

    @staticmethod
    def _extract_agent_type(envelope: E2AEnvelope) -> str:
        params = envelope.params if isinstance(envelope.params, Mapping) else {}
        raw = params.get("agent_type")
        if raw is None:
            channel_context = envelope.channel_context if isinstance(envelope.channel_context, Mapping) else {}
            raw = channel_context.get("agent_type")
        try:
            return AgentRuntime.normalize_agent_type(raw)
        except ValueError as exc:
            raise UnsupportedAgentType(str(exc)) from exc

    async def _send_cancel_native(self, value, envelope: E2AEnvelope, *, timeout: float | None = None):
        """Run one managed cancellation against the user's ready sandbox.

        ``value.source`` and ``value.request_id`` stay advisory: the wire
        request keeps the envelope identity, so the response keeps the
        envelope ``request_id``. The ops executor in ``_resolve_business_target``
        calls this without a timeout, so the AgentServer default applies there.
        """
        from copy import deepcopy
        from dataclasses import replace
        from agent_gateway.extensions_v2.business_models import AlreadyTerminal, Cancelled, CancelNotFound, Rejected

        source_params = dict(envelope.params) if isinstance(envelope.params, Mapping) else {}
        initial_run_id = source_params.get("run_id")
        initial_reason = str(source_params.get("reason") or "")
        if value.run_id != initial_run_id or value.reason != initial_reason:
            # Only rewritten values are validated; untouched wire params keep
            # the pre-event pass-through.
            if value.run_id != initial_run_id and value.run_id is not None and not isinstance(value.run_id, str):
                return Rejected("INVALID_ARGUMENT", "cancel run_id must be text"), None
            if value.reason != initial_reason and not isinstance(value.reason, str):
                return Rejected("INVALID_ARGUMENT", "cancel reason must be text"), None
            params = deepcopy(source_params)
            if value.run_id != initial_run_id:
                if value.run_id is not None:
                    params["run_id"] = value.run_id
                else:
                    params.pop("run_id", None)
            if value.reason != initial_reason:
                params["reason"] = value.reason
            # The pinned context cannot change the session, so the envelope
            # session and its params are not rewritten here.
            current = replace(envelope, method=ReqMethod.CHAT_CANCEL.value, params=params)
        else:
            current = replace(envelope, method=ReqMethod.CHAT_CANCEL.value)
        runtime = await self._agent_manager.get_agent(
            self._extract_user_id(current), self._extract_agent_type(current),
            key_values={"session_id": current.session_id}, acquire=True,
        )
        if runtime is None:
            return CancelNotFound(value.run_id), None
        if not runtime.is_ready():
            # get_agent only acquires a READY runtime, so an unready snapshot
            # holds no task to release; the run is unavailable, not terminal.
            return Rejected(_CANCEL_UNAVAILABLE_CODE, "agent instance is not ready"), None
        try:
            runtime.attach_to_envelope(current)
            if not self._uses_websocket(runtime.info.agent_type):
                return Rejected(
                    "NOT_SUPPORTED",
                    f"agent_type={runtime.info.agent_type} does not use websocket; "
                    "use 3rdagent.switch / SSH",
                ), None
            try:
                ws_client = await self._get_ws_client(runtime)
            except ValueError as exc:
                self._log_route("route.error", current, runtime, level=logging.WARNING, error=str(exc))
                return Rejected("CANCEL_FAILED", str(exc)), None
            except AgentDeleted as exc:
                error = f"agent instance unavailable: {exc}"
                self._log_route("route.error", current, runtime, level=logging.WARNING, error=error)
                return Rejected("CANCEL_FAILED", error), None
            except AgentApiError as exc:
                error = f"agent instance unavailable: {exc}"
                self._log_route("route.error", current, runtime, level=logging.WARNING, error=error)
                await self._cleanup_agent_on_instance_unavailable(runtime, exc=exc)
                return Rejected("CANCEL_FAILED", error), None
            except Exception as exc:
                if not _is_agent_network_error(exc):
                    raise
                error = f"agent server unreachable: {exc}"
                self._log_route("route.error", current, runtime, level=logging.WARNING, error=error)
                await self._cleanup_agent_on_network_failure(runtime, reason=type(exc).__name__)
                return Rejected("CANCEL_FAILED", error), None
            await self._sync_channel_config_for_runtime(runtime, ws_client)
            self._log_route("route.unary", current, runtime)
            try:
                response = await ws_client.send_request(current, timeout=timeout)
            except Exception as exc:
                if not _is_agent_network_error(exc):
                    self._log_route("route.error", current, runtime, level=logging.WARNING, error=str(exc))
                    raise
                error = f"agent server request failed: {exc}"
                self._log_route("route.error", current, runtime, level=logging.WARNING, error=error)
                await self._cleanup_agent_on_network_failure(runtime, reason=type(exc).__name__)
                return Rejected("CANCEL_FAILED", error), None
            payload = response.payload if isinstance(response.payload, dict) else {}
            if not response.ok or payload.get("success") is False:
                return Rejected(str(payload.get("code") or "CANCEL_REJECTED"),
                                str(payload.get("error") or "cancel rejected")), response
            if payload.get("already_terminal"):
                return AlreadyTerminal(value.run_id), response
            if payload.get("not_found"):
                return CancelNotFound(value.run_id), response
            return Cancelled(({"session_id": current.session_id, "run_id": value.run_id},)), response
        finally:
            await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)

    async def _send_cancel_business(self, envelope: E2AEnvelope, *, timeout: float | None = None) -> AgentResponse:
        from agent_gateway.extensions_v2.business_models import (
            AlreadyTerminal, BusinessContext, CancelInput, Cancelled, CancelNotFound, Rejected,
        )
        from agent_gateway.extensions_v2.business_runtime import invoke_business

        response = None
        native_result = None
        native_called = False
        native_error: BaseException | None = None

        async def native(value):
            nonlocal response, native_result, native_called, native_error
            if native_called:
                # ``ops.gateway.cancel`` bypasses the runtime result cache, so a
                # second native call would send a second cancel to AgentServer
                # and release the acquired runtime twice.
                if native_error is not None:
                    raise native_error
                return native_result
            native_called = True
            try:
                native_result, response = await self._send_cancel_native(value, envelope, timeout=timeout)
            except BaseException as exc:
                native_error = exc
                raise
            native_error = None
            return native_result

        source_params = dict(envelope.params) if isinstance(envelope.params, Mapping) else {}
        value = CancelInput(
            BusinessContext(
                protocol="e2a", phase="southbound_cancel",
                principal_id=str(envelope.user_id or "").strip() or None,
                session_id=envelope.session_id,
                attributes={key: source_params[key] for key in _CANCEL_OPERATION_PARAMS if key in source_params},
            ),
            source="managed_router", run_id=source_params.get("run_id"),
            request_id=str(envelope.request_id or ""), reason=str(source_params.get("reason") or ""),
        )
        if self._is_cancel_intent(envelope):
            result = await invoke_business("gateway.southbound_cancel", value, native)
        else:
            # Pause, resume, supplement and organization stop reuse
            # chat.interrupt with their own operation params: they never
            # become a cancel event and keep the plain native path.
            result = await native(value)
        if response is not None:
            # The cancel already reached AgentServer: a handler that returns
            # after next_handler must not turn an applied cancel into a
            # "not cancelled" answer.
            return response
        reply = self._cancel_noop_response(envelope)
        if isinstance(result, Rejected):
            if result is native_result:
                if result.code == _CANCEL_UNAVAILABLE_CODE:
                    # An unready instance holds no request to send: keep the
                    # original no-op answer instead of claiming a terminal run.
                    return reply
                return self._routing_error_response(envelope, result.message)
            return AgentResponse(request_id=str(envelope.request_id or ""), channel_id=str(envelope.channel or ""),
                                 ok=False, payload={"code": result.code, "error": result.message})
        if result is native_result:
            # 没有就绪实例：原生取消没有可发出的请求，保持原有的 no-op 成功响应，
            # 不额外通告 not_found。
            return reply
        if isinstance(result, AlreadyTerminal):
            reply.payload["already_terminal"] = True
        elif isinstance(result, CancelNotFound):
            reply.payload["not_found"] = True
        elif isinstance(result, Cancelled):
            targets = result.targets
            if not isinstance(targets, (list, tuple)) or not all(
                isinstance(target, Mapping) for target in targets
            ):
                return AgentResponse(request_id=str(envelope.request_id or ""),
                                     channel_id=str(envelope.channel or ""), ok=False,
                                     payload={"code": "INVALID_ARGUMENT", "error": "invalid cancel targets"})
            reply.payload["cancelled_runs"] = [dict(target) for target in targets]
        return reply

    @staticmethod
    def _is_cancel_method(envelope: E2AEnvelope) -> bool:
        return str(envelope.method or "") == ReqMethod.CHAT_CANCEL.value

    @staticmethod
    def _is_cancel_intent(envelope: E2AEnvelope) -> bool:
        """Only a plain cancel request may enter ``gateway.southbound_cancel``.

        Pause, resume, supplement and organization stop reuse the same
        chat.interrupt protocol and keep their own operation params.
        """
        params = envelope.params if isinstance(envelope.params, Mapping) else {}
        if params.get("organization_owner_stop") is True or params.get("organization_stop") is True:
            return False
        intent = params.get("intent")
        if intent is None:
            return True
        return isinstance(intent, str) and intent.strip().lower() == "cancel"

    @staticmethod
    def _is_connection_cleanup_method(envelope: E2AEnvelope) -> bool:
        return str(envelope.method or "") == ReqMethod.WEBUI_CONNECTION_CLOSED.value

    @staticmethod
    def _connection_closed_noop_response(envelope: E2AEnvelope) -> AgentResponse:
        return AgentResponse(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or ""),
            ok=True,
            payload={"status": "closed"},
        )

    @staticmethod
    def _cancel_noop_response(envelope: E2AEnvelope) -> AgentResponse:
        return AgentResponse(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or ""),
            ok=True,
            payload={
                "event_type": "chat.interrupt_result",
                "success": True,
                "session_id": str(envelope.session_id or ""),
            },
        )

    @staticmethod
    def _routing_error_response(
        envelope: E2AEnvelope,
        message: str,
        *,
        code: str | None = None,
    ) -> AgentResponse:
        payload: dict[str, Any] = {"error": message}
        if code:
            payload["code"] = code
        return AgentResponse(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or ""),
            ok=False,
            payload=payload,
        )

    @staticmethod
    def _routing_error_chunk(
        envelope: E2AEnvelope,
        message: str,
        *,
        code: str | None = None,
    ) -> AgentResponseChunk:
        payload: dict[str, Any] = {"error": message}
        if code:
            payload["code"] = code
        return AgentResponseChunk(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or ""),
            payload=payload,
            is_complete=True,
        )


class AgentOSRouterClient(ManagedRouter):
    """AgentOS compatibility entry point for the shared managed router."""

    agent_client_mode = "agentos_router"

    def __init__(self, backend: AdxControlClient, registry: RegistryClient,
                 agent_manager: AgentManager, *args, **kwargs) -> None:
        from agent_gateway.extensions.adx.control_adapter import AdxControl

        super().__init__(AdxControl(backend), registry, agent_manager, *args, **kwargs)
