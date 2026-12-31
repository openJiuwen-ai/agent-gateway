from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from functools import wraps
from typing import Any, ClassVar

from zoneinfo import ZoneInfo

from agent_gateway.common.scheduled_task_policy import is_scheduled_task_supported
from agent_gateway.common.work_mode import (
    DEFAULT_PROJECT_ID_CODE,
    DEFAULT_PROJECT_ID_WORK,
    DEFAULT_TUI_WORK_MODE,
    DEFAULT_WEB_WORK_MODE,
    EXECUTION_WORK_MODES,
    is_default_project_id,
    resolve_default_project_id,
)
from agent_gateway.auth.credential_access import CredentialAccess
from agent_gateway.enterprise import is_enterprise
from agent_gateway.cron.proactive_cron_sync import PROACTIVE_JOB_ID
from agent_gateway.cron.scheduler import CronSchedulerService, _cron_next_push_dt
from agent_gateway.cron.domain.cron_expr import (
    clamp_wake_offset_for_delay_seconds,
    normalize_cron_expr,
)
from agent_gateway.cron.domain.cron_job_mutations import (
    require_cron_enabled_bool,
    strip_sticky_identity_fields,
)
from agent_gateway.cron.domain.models import (
    CRON_JOB_DESCRIPTION_MAX_LENGTH,
    CRON_JOB_NAME_MAX_LENGTH,
    CRON_MODEL_SOURCE_CONFIG,
    CRON_MODEL_SOURCE_LOGIN,
    CronJob,
    CronTargetChannel,
    cron_job_metadata,
    is_valid_target_channel_id,
    normalize_cron_job_mcp,
    normalize_cron_job_mode,
    normalize_tenant_id,
    normalize_target_channel_id,
)
from agent_gateway.cron.model_adapter import resolve_cron_model
from agent_gateway.cron.storage.store_base import CronJobStoreBackend
from agent_gateway.runtime.work_mode import resolve_request_work_mode
from agent_gateway.telemetry import unsampled_background_trace

logger = logging.getLogger(__name__)

# 列表/调度等批量路径查询"项目准入"闸门时的最大并发数。
_GATE_QUERY_CONCURRENCY = 8

# 与 AgentServer 的定时任务绑定规则一致，显式默认编号优先于提交的工作模式。
_DEFAULT_PROJECT_MODES = {
    DEFAULT_PROJECT_ID_WORK: DEFAULT_WEB_WORK_MODE,
    DEFAULT_PROJECT_ID_CODE: DEFAULT_TUI_WORK_MODE,
}


def _resolve_default_cron_patch(patch: dict[str, Any], existing_mode: str) -> tuple[str, str]:
    """校验本地更新，清空绑定且未指定模式时沿用原任务模式。"""
    project_id = patch.get("project_id")
    project_dir = patch.get("project_dir")
    if any(value is not None and not isinstance(value, str) for value in (project_id, project_dir)):
        raise ValueError("project_id and project_dir must be strings or null")
    project_id = (project_id or "").strip()
    if not is_default_project_id(project_id) or (project_dir or "").strip():
        raise ValueError("cron project binding must be resolved by the target AgentServer")

    raw_mode = patch.get("work_mode")
    if raw_mode is None or (isinstance(raw_mode, str) and not raw_mode.strip()):
        raw_mode = existing_mode
    mode, error = resolve_request_work_mode({"work_mode": raw_mode}, "web")
    if error or mode not in EXECUTION_WORK_MODES:
        raise ValueError(f"invalid cron work_mode: {raw_mode!r}")
    return project_id or resolve_default_project_id(mode), mode


def _login_credential_ref_from_session(auth_session: str) -> str:
    """从服务端登录会话取华为账号身份，派生登录免费模型的凭据句柄绑定。

    项目自身的路由 user_id（Web URL/localStorage）与华为账号登录是两套独立
    用户体系，登录凭据按华为账号 openid 登记、两者没有映射——绑定只能来自
    创建请求连接上的登录会话（``_auth_session``，由 web handler 注入）。
    没有可用会话时明确拒绝，不留一个到点必失败的任务。
    """
    from agent_gateway.auth.login_credentials import credential_ref_for_user
    from agent_gateway.auth.service import ModelAuthRequired, live_session

    try:
        session = live_session(auth_session or None, allow_refresh=False)
    except ModelAuthRequired as exc:
        if exc.reason == "login_unavailable":
            raise ValueError("登录凭据正在续期或登录服务暂时不可用，请稍后重试") from exc
        raise ValueError(
            "该模型需要登录华为账号后使用（未登录或登录已过期），请登录后重试"
        ) from exc
    return credential_ref_for_user(session.user_id)


def _resolve_cron_model(
    raw: Any, zen_entries: list[dict[str, Any]] | None
) -> tuple[str | None, str]:
    """解析 cron 模型名；AgentOS 的模型配置在用户沙箱侧，本进程按沙箱已校验的名字原样接受。"""
    from agent_gateway.common.agentos_runtime import is_agentos_runtime

    if is_agentos_runtime():
        logger.info("[cron] accept agent-validated model %r", raw)
        return str(raw or "").strip() or None, CRON_MODEL_SOURCE_CONFIG
    return resolve_cron_model(raw, zen_entries=zen_entries)


def _is_proactive_tick(job: Any) -> bool:
    """proactive.tick 是由设置开关自动维护的内部模式。"""
    return str(getattr(job, "mode", "") or "").strip().lower() == "proactive.tick"


def _required_enterprise_tenant_id(raw: Any) -> str:
    """企业版创建时三个身份必须都有内容，空白不补成 default。"""
    if isinstance(raw, str):
        text = raw.strip()
        if text:
            return text
    raise ValueError("enterprise cron requires group_id, bot_id and user_id")


def _require_cron_job_name(raw: Any) -> str:
    """Require cron ``name`` to already be a JSON/Python string.

    Callers historically did ``str(params.get("name") or "").strip()``, which
    silently persisted JSON numbers like ``1`` as ``"1"``. Reject non-strings
    with ``ValueError`` (mapped to BAD_REQUEST / HTTP 400) instead.
    """
    if not isinstance(raw, str):
        raise ValueError("name must be a string")
    name = raw.strip()
    if not name:
        raise ValueError("name is required")
    if len(name) > CRON_JOB_NAME_MAX_LENGTH:
        raise ValueError(
            f"name must be at most {CRON_JOB_NAME_MAX_LENGTH} characters"
        )
    return name


def _require_enterprise_cron_identity(
    group_id: Any,
    bot_id: Any,
    user_id: Any,
) -> tuple[str, str, str]:
    """企业版查改删列开关等路径：三元身份缺一即 ``ValueError``（对外 400）。"""
    return (
        _required_enterprise_tenant_id(group_id),
        _required_enterprise_tenant_id(bot_id),
        _required_enterprise_tenant_id(user_id),
    )


def _serialize_mutation(method):
    """Keep project fencing/cleanup and cron creation in one admission order."""

    @wraps(method)
    async def serialized(self, *args, **kwargs):
        await self._wait_for_startup()
        async with self.mutation_lock:
            return await method(self, *args, **kwargs)

    return serialized


class CronController:
    """High-level cron API used by WebChannel handlers. Singleton."""

    _instance: ClassVar[CronController | None] = None

    def __init__(self, *, store: CronJobStoreBackend, scheduler: CronSchedulerService) -> None:
        self._store = store
        self._scheduler = scheduler
        if not hasattr(scheduler, "_lifecycle_mutation_lock"):
            scheduler._lifecycle_mutation_lock = asyncio.Lock()
        self.mutation_lock = scheduler._lifecycle_mutation_lock
        self._target_channel: CronTargetChannel | None = None
        self._agent_client: Any = None
        self._startup_waiter = None
        self._credential_access: CredentialAccess | None = None
        # 准入闸门是跨进程 RPC,列表时按项目去重后并发查询,这里限制并发上限,
        # 避免任务/项目很多时一次性打出上百个请求。
        self._gate_concurrency = asyncio.Semaphore(_GATE_QUERY_CONCURRENCY)

    def bind_startup_waiter(self, waiter) -> None:
        self._startup_waiter = waiter

    async def _wait_for_startup(self) -> None:
        waiter = getattr(self, "_startup_waiter", None)
        if waiter is not None:
            await waiter()

    @_serialize_mutation
    async def reconcile_owner(self, username: str, iam_id: str) -> None:
        """Finish the AgentOS account switch before admitting Web/TUI requests."""
        from agent_gateway.cron.storage.etcd_store import EtcdCronJobStore

        if not isinstance(self._store, EtcdCronJobStore):
            raise RuntimeError("Cron owner reconciliation requires the shared etcd store")
        if await self._store.reconcile_owner(username, iam_id):
            # reload also discards queued pushes and cancels runs of deleted jobs.
            # Other replicas receive the same deletes via the existing etcd watch.
            await self._scheduler.reload()

    async def owner_matches(self, username: str, iam_id: str) -> bool:
        check = getattr(self._store, "owner_matches", None)
        return await check(username, iam_id) if callable(check) else True

    async def _gate_allowed(
        self,
        project_id: str | None,
        user_id: str | None,
        group_id: str | None = None,
        bot_id: str | None = None,
    ) -> bool:
        async with self._gate_concurrency:
            return await self._scheduler.project_execution_allowed(
                project_id, user_id, group_id, bot_id
            )

    @property
    def store(self) -> CronJobStoreBackend:
        """The underlying cron job store."""
        return self._store

    @property
    def scheduler(self) -> CronSchedulerService:
        """The underlying cron scheduler service."""
        return self._scheduler

    def is_session_processing(self, session_id: str, user_id: str | None = None) -> bool:
        """Return active cron execution state scoped to the session's owner."""
        return self._scheduler.is_session_processing(session_id, user_id=user_id)

    async def finish_cancelled_session_runs(self, session_id: str, user_id: str | None = None) -> int:
        """Release this owner's cron waiters after confirmed backend cancellation."""
        return await self._scheduler.finish_cancelled_session_runs(session_id, user_id=user_id)

    def set_target_channel(self, channel: CronTargetChannel) -> None:
        self._target_channel = channel

    def bind_agent_client(self, agent_client: Any) -> None:
        """Keep the Gateway client used to read AgentServer's Zen cache."""
        self._agent_client = agent_client

    def set_credential_access(self, access: CredentialAccess) -> None:
        self._credential_access = access

    async def _credential_ref_for_login_model(self, auth_session: str) -> str:
        access = self._credential_access
        if access is None:
            return _login_credential_ref_from_session(auth_session)
        credential_ref = await access.credential_ref_for_login_session(auth_session or None)
        credential_ref = str(credential_ref or "").strip()
        if not credential_ref:
            raise ValueError(
                "该模型需要登录华为账号后使用（未登录或登录已过期），请登录后重试"
            )
        return credential_ref

    async def _zen_entries(self) -> list[dict[str, Any]]:
        client = self._agent_client
        if client is None:
            return []
        from agent_gateway.zen_query import fetch_zen_free_model_rows

        return await fetch_zen_free_model_rows(client)

    async def _remote_model_rows(
        self,
        auth_session: str | None = None,
        *,
        user_id: str | None = None,
        group_id: str = "",
        bot_id: str = "",
    ) -> list[dict[str, Any]] | None:
        client = self._agent_client
        if client is None:
            return None
        from agent_gateway.common.model_errors import (
            MODEL_RUNTIME_UNAVAILABLE,
            ModelSelectionError,
        )
        from agent_gateway.common.remote_model_catalog import fetch_agent_model_rows
        from agent_gateway.common.request_identity import (
            apply_routing_metadata,
            normalize_routing_identity,
        )

        identity = normalize_routing_identity(
            {
                "user_id": user_id or "",
                "group_id": group_id,
                "bot_id": bot_id,
            }
        )
        rows = await fetch_agent_model_rows(
            agent_client=client,
            auth_session=auth_session,
            user_id=user_id,
            metadata=apply_routing_metadata(None, identity),
        )
        if rows is None:
            raise ModelSelectionError(
                MODEL_RUNTIME_UNAVAILABLE,
                "Cannot validate the model because AgentServer models.list is unavailable",
            )
        return rows

    @classmethod
    def get_instance(
        cls,
        *,
        store: CronJobStoreBackend | None = None,
        scheduler: CronSchedulerService | None = None,
    ) -> CronController:
        """Return the singleton instance.

        On first call, store and scheduler are required to create the instance.
        On subsequent calls, both can be omitted to get the existing instance.

        Args:
            store: Required only on first call.
            scheduler: Required only on first call.

        Returns:
            The singleton CronController.

        Raises:
            RuntimeError: If instance not yet initialized and store/scheduler not provided.
        """
        if cls._instance is not None:
            return cls._instance
        if store is None or scheduler is None:
            raise RuntimeError(
                "CronController not initialized. Call get_instance(store=..., scheduler=...) first."
            )
        cls._instance = cls(store=store, scheduler=scheduler)
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Reset the singleton. For testing only."""
        cls._instance = None

    @staticmethod
    def _validate_schedule(*, cron_expr: str, timezone: str) -> None:
        tz = ZoneInfo(timezone)
        base = datetime.now(tz=tz)
        _ = _cron_next_push_dt(cron_expr, base)

    @staticmethod
    def _clamp_wake_offset_for_upcoming_run(
        wake_offset_seconds: Any,
        *,
        cron_expr: str,
        timezone: str,
    ) -> int:
        """任务创建和更新时：提前量wake_offset_seconds不能超过离下次触发还剩的秒数。"""
        try:
            tz = ZoneInfo(timezone)
            now = datetime.now(tz=tz)
            push_dt = _cron_next_push_dt(cron_expr, now)
            delay = float(push_dt.timestamp() - now.timestamp())
            clamped = clamp_wake_offset_for_delay_seconds(wake_offset_seconds, delay)
            if wake_offset_seconds is not None:
                try:
                    before: Any = int(wake_offset_seconds)
                except (TypeError, ValueError):
                    before = wake_offset_seconds
            else:
                before = None
            if before != clamped:
                logger.info(
                    "[Cron] clamp wake_offset for upcoming run delay≈%.1fs: %s -> %s",
                    delay,
                    before,
                    clamped,
                )
            return clamped
        except Exception as exc:  # noqa: BLE001
            logger.debug("[Cron] skip wake_offset clamp: %s", exc)
            if wake_offset_seconds is None:
                return 0
            try:
                return max(0, int(wake_offset_seconds))
            except (TypeError, ValueError):
                return 0

    _DESCRIPTION_TIME_KEYWORDS = (
        "每天",
        "每周",
        "每月",
        "上午",
        "下午",
        "早上",
        "晚上",
        "凌晨",
    )

    def _normalize_targets(self, raw: Any) -> str:
        """将 targets 规范为 CronTargetChannel 枚举值。"""
        raw_s = str(raw or "").strip()
        if self._target_channel is None and not raw_s:
            raise ValueError("targets is required when target_channel is not set")
        if not raw_s:
            target = normalize_target_channel_id(self._target_channel.value)
        else:
            if not is_valid_target_channel_id(raw_s):
                raise ValueError(
                    "targets must be one of tui/web/feishu/dingtalk/whatsapp/wecom/wechat"
                    " or feishu_enterprise:<app_id>"
                )
            target = normalize_target_channel_id(raw_s)
        if not is_scheduled_task_supported(target):
            raise ValueError(f"targets does not support scheduled tasks: {target}")
        return target

    @classmethod
    def _normalize_description(cls, description: str, name: str) -> str:
        """若 description 含时间/频率用语且 name 为纯任务，则只保留任务内容（用 name）。"""
        description = (description or "").strip()
        name = (name or "").strip()
        if not name:
            return description
        if not any(kw in description for kw in cls._DESCRIPTION_TIME_KEYWORDS):
            return description
        if name in description or description.endswith(name):
            return name
        return description

    @staticmethod
    def _routing_session_id(targets: str, raw: Any) -> str | None:
        """Accept session_id for all channels; feishu_enterprise requires SessionMap format."""
        targets_s = str(targets or "").strip()
        raw_s = str(raw or "").strip() if isinstance(raw, str) else ""
        if not raw_s:
            return None
        if targets_s.startswith("feishu_enterprise:"):
            if "::" not in raw_s:
                return None
            parts = raw_s.split("::")
            if len(parts) < 3 or parts[0] != "feishu":
                return None
            return raw_s
        return raw_s

    @staticmethod
    def _normalize_project_filter(project_id: Any) -> str:
        """把项目编号归一到落库口径：空串即默认项目 ``default``。

        写侧入口会把未选项目物化为 ``default``/``default_code``；读侧若仍按空串
        精确比对，create 成功后紧随的 get/run_now/delete 都会因
        ``"" != "default"`` 判成 NOT_FOUND。双方都归一，同时兼容 #5713 之前
        落库为空串的存量任务。
        """
        text = str(project_id or "").strip()
        return text or DEFAULT_PROJECT_ID_WORK

    @staticmethod
    def _matches_list_filter(
        job: Any,
        *,
        project_id: str | None,
        user_id: str | None,
        group_id: str | None,
        bot_id: str | None,
        personal_app_ids: set[str] | None = None,
    ) -> bool:
        """用户、群、机器人都要比。项目编号可以不比。

        身份空串就是空串，不收成 ``default``（个人版与旧数据一致）。
        ``user_id is None`` 仅表示不按用户筛（内部全量列表）；空串仍严格匹配空用户。
        ``project_id is None`` 表示不按项目筛，定时任务总表和侧边栏要看到每个项目下的任务。
        空字符串与 ``default`` 都表示默认项目（读侧统一归一到 ``default``）。
        """
        if project_id is not None:
            current_project = CronController._normalize_project_filter(
                getattr(job, "project_id", "")
            )
            wanted_project = CronController._normalize_project_filter(project_id)
            if current_project != wanted_project:
                return False
        if personal_app_ids and (
            not user_id
            or normalize_tenant_id(getattr(job, "user_id", None)) == normalize_tenant_id(user_id)
        ):
            source_id = normalize_tenant_id(getattr(job, "bot_id", None)) or normalize_tenant_id(
                getattr(job, "app_id", None)
            )
            if source_id in personal_app_ids:
                return True
        return CronController._matches_tenant(
            job, user_id=user_id, group_id=group_id, bot_id=bot_id
        )

    @staticmethod
    def _matches_tenant(
        job: Any,
        *,
        user_id: str | None,
        group_id: str | None,
        bot_id: str | None,
    ) -> bool:
        """用户、群、机器人都要对上。空串对空串；``None`` 表示这一维不筛。"""
        if user_id is not None:
            if normalize_tenant_id(getattr(job, "user_id", "")) != normalize_tenant_id(
                user_id
            ):
                return False
        if group_id is not None:
            if normalize_tenant_id(getattr(job, "group_id", "")) != normalize_tenant_id(
                group_id
            ):
                return False
        if bot_id is not None:
            if normalize_tenant_id(getattr(job, "bot_id", "")) != normalize_tenant_id(
                bot_id
            ):
                return False
        return True

    @staticmethod
    def _owns_job(job: Any, *, user_id: str, group_id: str, bot_id: str) -> bool:
        """改、删、预览前核对三个身份。

        个人版没填保持空串再比。企业版缺一个直接 ``ValueError``（不补 ``default``、
        也不伪装成「找不到」）；三元齐全但对不上才返回 False。
        """
        if is_enterprise():
            wanted_group, wanted_bot, wanted_user = _require_enterprise_cron_identity(
                group_id, bot_id, user_id
            )
            if str(getattr(job, "group_id", "") or "").strip() != wanted_group:
                return False
            if str(getattr(job, "bot_id", "") or "").strip() != wanted_bot:
                return False
            if str(getattr(job, "user_id", "") or "").strip() != wanted_user:
                return False
            return True
        return CronController._matches_tenant(
            job, user_id=user_id, group_id=group_id, bot_id=bot_id
        )

    async def jobs_of_user(self, user_id: str) -> list[Any]:
        """某个用户的全部任务，不核对归属，也不做项目准入。

        供系统清理使用，例如账户被删除后清理它留下的任务；业务查询请用
        ``list_jobs``。身份为空时返回空列表，不会列出“没有身份”的任务。

        存储读不到时抛出异常，不返回空列表：etcd 存储和文件存储普通的
        ``list_jobs`` 在读失败时也返回空列表，调用方会把“读失败”当成
        “该用户没有任务”，清理就此结束。etcd 存储只把 etcd 不可达报成错误，
        单条损坏的记录照旧跳过。
        """
        wanted = normalize_tenant_id(user_id)
        if not wanted:
            return []
        list_unless_unreadable = getattr(self._store, "list_jobs_read_failure_safe", None)
        if callable(list_unless_unreadable):
            jobs = await list_unless_unreadable()
        else:
            jobs = await self._store.list_jobs(strict=True)
        return [
            job for job in jobs
            if normalize_tenant_id(getattr(job, "user_id", None)) == wanted
        ]

    async def list_jobs(
        self,
        *,
        project_id: str | None = None,
        user_id: str | None = "",
        group_id: str | None = "",
        bot_id: str | None = "",
        personal_app_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """按用户、群、机器人筛选。项目编号可以再收窄。

        个人版：身份空串就是空串，不收成 ``default``。默认 ``user_id=""``（严格匹配空用户）。
        显式 ``user_id=None`` 才跳过用户维。本机个人版 Web 可额外查询服务端选定的个人 IM 应用任务。
        企业版：``group_id`` / ``bot_id`` / ``user_id`` 缺一即 ``ValueError``（对外 400），
        避免漏传身份被当成「空列表成功」。
        ``project_id`` 不传表示这个人的全部项目；传空字符串才只要默认项目。
        筛完后再问项目准入：项目已被隐藏或暂时不能执行的任务不出现在列表里。
        同一个项目、同一个用户只问一次。
        """
        if is_enterprise():
            _require_enterprise_cron_identity(group_id, bot_id, user_id)
        jobs = []
        for job in await self._store.list_jobs():
            if self._matches_list_filter(
                job,
                project_id=project_id,
                user_id=user_id,
                group_id=group_id,
                bot_id=bot_id,
                personal_app_ids=personal_app_ids,
            ):
                jobs.append(job)
        # project_execution_allowed 是一次跨进程询问。同项目同用户共享一次判定，
        # 去重后并发查询，避免一次列表变成逐任务串行往返。
        keys = list(dict.fromkeys(
            (job.project_id, job.user_id, job.group_id, job.bot_id) for job in jobs
        ))
        if not keys:
            return []
        with unsampled_background_trace("gw.cron.list", channel="__cron__"):
            verdicts = await asyncio.gather(
                *(self._gate_allowed(pid, uid, group_id, bot_id) for pid, uid, group_id, bot_id in keys)
            )
        allowed = dict(zip(keys, verdicts))
        # 仅企业版：HTTP 无常驻 WS，list 挂 active_session_id 供前端订 live。
        # 个人版仍走 WebSocket 推送，不挂这个字段。
        active: dict[str, str] = {}
        if is_enterprise():
            try:
                active = await self._scheduler.collect_active_exec_sessions()
            except Exception:  # noqa: BLE001
                active = {}
        out: list[dict] = []
        for job in jobs:
            if not allowed[(job.project_id, job.user_id, job.group_id, job.bot_id)]:
                continue
            item = job.to_dict()
            sid = str(active.get(job.id) or "").strip()
            if sid:
                item["active_session_id"] = sid
            out.append(item)
        return out

    @_serialize_mutation
    async def hide_project_jobs(self, project_id: str, *, commit=None) -> dict:
        """项目移除(隐藏)时停止其下全部定时任务:停用 + 取消在途执行。

        不按 user_id 过滤:项目不是用户私有资源,「项目隐藏 ⇒ 其下任务全部
        停用」是不变量。若按操作者过滤,其他属主的任务会保持 enabled,项目
        恢复后直接回到触发状态,违背「恢复后默认停止」。任务记录原样保留,
        恢复项目后默认保持停用,由用户手动重新启用。

        返回的 stopped_cron_jobs 是项目下任务总数(含移除前已停用的),
        并非本次实际停用的数量。
        """
        # Keep admission closed until the AgentServer commits hidden=True.
        self._scheduler.close_project_admission(project_id)
        enabled_job_ids: list[str] = []
        commit_started = False
        removed = False
        try:
            jobs = [job for job in await self._store.list_jobs() if job.project_id == project_id]
            enabled_job_ids = [job.id for job in jobs if job.enabled]
            disable = getattr(self._store, "disable_project_jobs", None)
            if callable(disable):
                await disable(project_id)
            else:
                for job in jobs:
                    if job.enabled:
                        await self._store.update_job(job.id, {"enabled": False})
            await self._scheduler.reload()
            await self._scheduler.stop_project_runs(project_id)
            if commit is not None:
                commit_started = True
                await commit()
                removed = True
            return {"stopped_cron_jobs": len(jobs)}
        except (Exception, asyncio.CancelledError) as exc:
            # Once the remote commit starts, cancellation cannot tell us whether
            # the project was hidden. Do not reactivate jobs on an unknown outcome.
            if isinstance(exc, asyncio.CancelledError) and commit_started:
                logging.getLogger(__name__).warning(
                    "Project %s hide cancelled during remote commit; outcome unknown, jobs remain disabled",
                    project_id,
                )
                raise
            # A rejected AgentServer commit must not leave visible-project jobs
            # disabled. Restore only jobs that were enabled before this attempt.
            async def restore_jobs():
                for job_id in enabled_job_ids:
                    await self._store.update_job(job_id, {"enabled": True})
                if enabled_job_ids:
                    await self._scheduler.reload()

            restoration = asyncio.create_task(restore_jobs())
            cancelled = exc if isinstance(exc, asyncio.CancelledError) else None
            try:
                while not restoration.done():
                    try:
                        await asyncio.shield(restoration)
                    except asyncio.CancelledError as interrupted:
                        cancelled = interrupted
                restoration.result()
            except Exception:
                logging.getLogger(__name__).exception(
                    "failed to restore cron jobs after project remove failure: %s",
                    project_id,
                )
                if cancelled is not None:
                    raise cancelled
                raise
            if cancelled is not None:
                raise cancelled
            raise
        finally:
            self._scheduler.reopen_project_admission(project_id, removed=removed)

    async def get_job(
        self,
        job_id: str,
        *,
        project_id: str | None = "",
        user_id: str | None = "",
        group_id: str | None = "",
        bot_id: str | None = "",
    ) -> dict[str, Any] | None:
        """按编号取出一条任务，再用和列表相同的条件核对。

        个人版：身份空串就是空串，不收成 ``default``。项目编号不传（这个函数的默认值）或传空字符串，
        都表示只要默认项目。传 ``None`` 表示不按项目筛，网页上的立即执行、编辑、删除走这条。
        企业版：三元身份缺一即 ``ValueError``（对外 400）；齐全但对不上就当没有这条任务。
        这里不查项目现在能不能跑。
        """
        if is_enterprise():
            _require_enterprise_cron_identity(group_id, bot_id, user_id)
        job = await self._store.get_job(job_id)
        if job is None:
            return None
        if not self._matches_list_filter(
            job,
            project_id=project_id,
            user_id=user_id,
            group_id=group_id,
            bot_id=bot_id,
        ):
            return None
        return job.to_dict()

    @staticmethod
    async def job_metadata() -> dict[str, Any]:
        """Return cron job client metadata, including advisory ``max_jobs_per_user``.

        The quota is for Web CronPanel soft limits on **enterprise** only.
        Personal edition, and enterprise clusters without a managed cron_policy
        row, omit the field (unlimited). This controller does not reject
        create/enable when the count exceeds the limit (chat/TUI remain
        unrestricted by design).
        """
        from agent_gateway.cron.policy import resolve_max_jobs_per_user

        limit = await resolve_max_jobs_per_user()
        if limit is None:
            meta = cron_job_metadata()
            meta.pop("max_jobs_per_user", None)
            return meta
        return cron_job_metadata(max_jobs_per_user=limit)

    @_serialize_mutation
    async def create_job(
        self,
        params: dict[str, Any],
        *,
        internal_proactive_sync: bool = False,
    ) -> dict[str, Any]:
        values = await self._prepare_create(
            params, internal_proactive_sync=internal_proactive_sync
        )
        job = await self._store.create_job(**values)
        return await self._reload_and_export(job)

    async def _prepare_create(
        self,
        params: dict[str, Any],
        *,
        internal_proactive_sync: bool = False,
    ) -> dict[str, Any]:
        # ``internal_proactive_sync`` is a Python-level keyword set only by
        # proactive_cron_sync. It deliberately does not live in ``params``:
        # every key in ``params`` can be supplied by a web/tui client (#5853).
        # This marker is set only by the AgentServer-to-Gateway path after the
        # project has been resolved against the user's AgentServer directory.
        # Do not persist it with the job payload.
        params = dict(params or {})
        allow_unresolved_project_id = bool(
            params.pop("_agentos_project_binding_verified", False)
        )
        # 登录会话 id：web handler 从创建连接上注入的服务端专有键（客户端传的
        # 会被无条件覆盖），仅用于登录免费模型的凭据绑定捕获，不落任务数据。
        auth_session = str(params.pop("_auth_session", "") or "").strip()
        enterprise = is_enterprise()
        name = _require_cron_job_name(params.get("name"))
        cron_expr = normalize_cron_expr(str(params.get("cron_expr") or "").strip())
        timezone = (
            str(params.get("timezone") or "Asia/Shanghai").strip() or "Asia/Shanghai"
        )
        if "enabled" in params:
            enabled = require_cron_enabled_bool(params.get("enabled"))
        else:
            enabled = True
        description = str(params.get("description") or "")
        wake_offset_seconds = params.get("wake_offset_seconds", None)
        raw_targets = params.get("targets")
        mode = params.get("mode")
        if mode is not None and str(mode).strip():
            mode = normalize_cron_job_mode(mode)
        else:
            mode = None
        # proactive.tick 是主动推荐开关自动维护的内部模式（proactive_cron_sync
        # 以固定 id 注册）：用户路径创建同模式任务会被后端 mode 保护拒绝启停/
        # 删除，而前端只按固定 id 识别系统任务，导致任务永远停不掉（#5128）。
        # 豁免不能依赖客户端可控的 params.id：用户路径携带固定 id 会整体顶替
        # 内置任务（#5853），因此只认内部 sync 传入的关键字参数。
        requested_id = str(params.get("id") or "").strip()
        if not internal_proactive_sync:
            if mode == "proactive.tick":
                raise ValueError(
                    "proactive.tick 是系统内部模式，由设置→主动推荐开关自动维护，不能手动创建"
                )
            if requested_id == PROACTIVE_JOB_ID:
                raise ValueError(
                    f"{PROACTIVE_JOB_ID} 是系统内置主动推荐任务的保留 id，不能手动创建"
                )
        if enterprise:
            group_id = _required_enterprise_tenant_id(params.get("group_id"))
            bot_id = _required_enterprise_tenant_id(params.get("bot_id"))
            user_id = _required_enterprise_tenant_id(params.get("user_id"))
        else:
            group_id = normalize_tenant_id(params.get("group_id"))
            bot_id = normalize_tenant_id(params.get("bot_id"))
            user_id = normalize_tenant_id(params.get("user_id"))
        model_name, model_selection, credential_ref = await self._prepare_create_model(
            params,
            enterprise=enterprise,
            auth_session=auth_session,
            user_id=user_id,
            group_id=group_id,
            bot_id=bot_id,
        )
        # mcp：会话级 MCP 选择，随 job 落库；调度执行时注入 chat.send 的
        # ``mcp`` 字段走 AgentServer 的 reconcile_session_mcp。只做类型
        # 规范化（strip/去空/去重），不校验存在性（断连后 job 应降级运行）。
        # 企业版与个人版同样落库，保证定时任务执行会话能挂上创建时选中的连接器。
        mcp = normalize_cron_job_mcp(params.get("mcp"))

        targets = self._normalize_targets(raw_targets)

        self._validate_schedule(cron_expr=cron_expr, timezone=timezone)
        description = self._normalize_description(description, name)
        wake_offset_seconds = self._clamp_wake_offset_for_upcoming_run(
            wake_offset_seconds,
            cron_expr=cron_expr,
            timezone=timezone,
        )

        routing_sid = self._routing_session_id(targets, params.get("session_id"))
        chat_type = params.get("chat_type")
        delete_after_run = params.get("delete_after_run")
        timeout_seconds = params.get("timeout_seconds")
        # work_mode 解析(严格校验:非法值由 resolve_request_work_mode 返回 BAD_REQUEST);
        # 默认值按 controller 目标通道推断(tui→code,web/未设置→work)
        default_channel = (
            self._target_channel.value if self._target_channel is not None else "web"
        )
        work_mode, mode_err = resolve_request_work_mode(params, default_channel)
        if mode_err is not None:
            raise ValueError(f"invalid work_mode: {params.get('work_mode')!r}")
        # 真实项目和非空目录由目标 AgentServer 解析，默认项目由 Gateway 本地确定。
        raw_project_id = str(params.get("project_id") or "").strip()
        project_dir_raw = params.get("project_dir")
        project_dir_val = (
            str(project_dir_raw).strip()
            if isinstance(project_dir_raw, str) and project_dir_raw.strip()
            else ""
        )
        needs_agentos_resolution = bool(project_dir_val) or not is_default_project_id(raw_project_id)
        if needs_agentos_resolution and not allow_unresolved_project_id:
            raise ValueError(
                "cron project binding must be resolved by the target AgentServer"
            )
        if work_mode not in EXECUTION_WORK_MODES:
            raise ValueError(f"cron is not supported for work_mode: {work_mode!r}")
        work_mode = _DEFAULT_PROJECT_MODES.get(raw_project_id, work_mode)
        resolved_project_id = raw_project_id or resolve_default_project_id(work_mode)
        app_id = str(params.get("app_id") or "").strip()
        if not await self._scheduler.project_execution_allowed(
            resolved_project_id, user_id, group_id, bot_id
        ):
            raise ValueError("OPERATION_IN_PROGRESS: project execution is blocked")
        stored_wake_offset = (
            int(wake_offset_seconds) if wake_offset_seconds is not None else None
        )
        return {
            "job_id": str(params.get("id") or "").strip() or None,
            "name": name,
            "cron_expr": cron_expr,
            "timezone": timezone,
            "enabled": enabled,
            "wake_offset_seconds": stored_wake_offset,
            "description": description,
            "targets": targets,
            "session_id": routing_sid,
            "chat_type": chat_type,
            "mode": mode,
            "delete_after_run": delete_after_run,
            "timeout_seconds": timeout_seconds,
            "project_id": resolved_project_id,
            "model_name": model_name,
            "model_selection": model_selection,
            "mcp": mcp,
            "app_id": app_id,
            "work_mode": work_mode,
            "user_id": user_id,
            "group_id": group_id,
            "bot_id": bot_id,
            "credential_ref": credential_ref,
        }

    async def _prepare_create_model(
        self,
        params: dict[str, Any],
        *,
        enterprise: bool,
        auth_session: str,
        user_id: str,
        group_id: str,
        bot_id: str,
    ) -> tuple[str | None, Any, str]:
        """解析创建时的模型与 model_selection，并返回登录模型凭据句柄。"""
        if enterprise:
            from agent_gateway.cron.enterprise_model import (
                resolve_enterprise_cron_model,
            )

            # 企业版核对当前身份在企业库里的对话模型，不读本机 config 占位名。
            model_name = await resolve_enterprise_cron_model(
                params.get("model_name"),
                group_id=group_id,
                bot_id=bot_id,
                user_id=user_id,
            )
            model_selection = None
            credential_ref = ""
        else:
            remote_model_rows = None
            if (
                params.get("model_name") is not None
                or params.get("model_selection") is not None
            ):
                remote_model_rows = await self._remote_model_rows(
                    auth_session,
                    user_id=user_id,
                    group_id=group_id,
                    bot_id=bot_id,
                )
            if remote_model_rows is not None:
                from agent_gateway.common.remote_model_catalog import (
                    resolve_remote_cron_model,
                )

                model_name, model_source = resolve_remote_cron_model(
                    params.get("model_name"), remote_model_rows
                )
            else:
                model_name, model_source = _resolve_cron_model(
                    params.get("model_name"), await self._zen_entries()
                )
            model_selection = params.get("model_selection")
            if model_selection is not None:
                from agent_gateway.common.model_selection import ModelSelection
                from agent_gateway.common.model_routing_registry import ModelSelectionResolver
                selection = ModelSelection.model_validate(model_selection)
                if selection.type != "model":
                    raise ValueError("Scheduled tasks only support a single model")
                if remote_model_rows is not None:
                    from agent_gateway.common.remote_model_catalog import (
                        RemoteModelCatalog,
                    )

                    catalog = RemoteModelCatalog(remote_model_rows)
                else:
                    catalog = None
                ModelSelectionResolver(catalog=catalog).resolve(selection)
                model_selection = selection.model_dump()
            # 登录免费模型：把创建连接上的华为账号绑定到任务（凭据句柄）。路由
            # user_id 与登录账号是两套独立体系，不能互相推导；没有可用登录会话就
            # 明确拒绝（400），不留一个到点必失败的任务。自配模型（即使与登录模型
            # 同名）不绑定，执行侧凭据注入只认绑定，不会误切到登录模型计费。
            credential_ref = (
                await self._credential_ref_for_login_model(auth_session)
                if model_source == CRON_MODEL_SOURCE_LOGIN
                else ""
            )
        return model_name, model_selection, credential_ref

    @_serialize_mutation
    async def update_job(
        self,
        job_id: str,
        patch: dict[str, Any],
        *,
        user_id: str = "",
        group_id: str = "",
        bot_id: str = "",
    ) -> dict[str, Any]:
        changes = await self._prepare_update(
            job_id, patch, user_id=user_id, group_id=group_id, bot_id=bot_id
        )
        job = await self._store.update_job(job_id, changes)
        return await self._reload_and_export(job)

    async def _reload_and_export(self, job: CronJob) -> dict[str, Any]:
        """写入成功后统一重载并导出；重载异常原样上抛，store 已提交不回滚，下次 reload 自愈。"""
        await self._scheduler.reload()
        return job.to_dict()

    async def _prepare_update(
        self,
        job_id: str,
        patch: dict[str, Any],
        *,
        user_id: str = "",
        group_id: str = "",
        bot_id: str = "",
    ) -> dict[str, Any]:
        patch = dict(patch or {})
        binding_verified = bool(patch.pop("_agentos_project_binding_verified", False))
        # 登录会话 id（服务端专有键，见 create_job）——改选登录模型时重绑凭据。
        auth_session = str(patch.pop("_auth_session", "") or "").strip()
        # 身份只从函数参数核对，补丁改不了创建时定死的身份。
        patch = strip_sticky_identity_fields(patch)
        patch.pop("service_id", None)
        patch.pop("agent_id", None)
        patch = {
            key: value
            for key, value in patch.items()
            if not str(key).startswith("_")
        }
        existing = await self._store.get_job(job_id)
        if existing is None or not self._owns_job(
            existing, user_id=user_id, group_id=group_id, bot_id=bot_id
        ):
            raise KeyError("job not found")
        if (
            _is_proactive_tick(existing)
            and "enabled" in patch
            and bool(patch["enabled"]) != bool(existing.enabled)
        ):
            # enabled 由 config 的 proactive_recommendation.enabled 驱动；仅拒绝
            # 实际改变开关状态的 patch。全量回显（值与当前一致）放行，由 store
            # 白名单静默丢弃 enabled，只应用 cron_expr/timezone 等调度字段。
            raise ValueError(
                "主动推荐定时任务由设置→主动推荐开关控制，不能手动启停；请到设置→主动推荐操作。"
            )
        enterprise = is_enterprise()
        remote_model_rows = None
        if not enterprise and ("model_name" in patch or "model_selection" in patch):
            remote_model_rows = await self._remote_model_rows(
                auth_session,
                user_id=user_id,
                group_id=group_id,
                bot_id=bot_id,
            )
        if "mode" in patch:
            patch["mode"] = normalize_cron_job_mode(patch.get("mode"))
            # 同 create_job：内部模式只随 proactive_cron_sync 注册，不允许把
            # 既有任务改写成 proactive.tick（#5128）。
            if patch["mode"] == "proactive.tick":
                raise ValueError(
                    "proactive.tick 是系统内部模式，由设置→主动推荐开关自动维护，不能手动修改"
                )
        await self._apply_update_model_patch(
            patch,
            enterprise=enterprise,
            remote_model_rows=remote_model_rows,
            auth_session=auth_session,
            user_id=user_id,
            group_id=group_id,
            bot_id=bot_id,
            existing=existing,
        )
        if "mcp" in patch:
            # 显式传 null/[] 归 None（清除选择，执行时回到全局默认集）。
            # 企业版与个人版同样保留会话级 MCP 选择。
            patch["mcp"] = normalize_cron_job_mcp(patch.get("mcp"))
        if "targets" in patch:
            patch["targets"] = self._normalize_targets(patch["targets"])
        if "cron_expr" in patch:
            patch["cron_expr"] = normalize_cron_expr(str(patch["cron_expr"]).strip())
        if "cron_expr" in patch or "timezone" in patch:
            cron_expr = str(patch.get("cron_expr") or existing.cron_expr).strip()
            timezone = str(patch.get("timezone") or existing.timezone).strip()
            self._validate_schedule(cron_expr=cron_expr, timezone=timezone)
        if any(
            key in patch for key in ("wake_offset_seconds", "cron_expr", "timezone")
        ):
            upcoming_expr = str(patch.get("cron_expr") or existing.cron_expr).strip()
            upcoming_tz = str(patch.get("timezone") or existing.timezone).strip()
            current_offset = (
                patch["wake_offset_seconds"]
                if "wake_offset_seconds" in patch
                else getattr(existing, "wake_offset_seconds", 0)
            )
            patch["wake_offset_seconds"] = self._clamp_wake_offset_for_upcoming_run(
                current_offset,
                cron_expr=upcoming_expr,
                timezone=upcoming_tz or "Asia/Shanghai",
            )
        if "name" in patch:
            patch["name"] = _require_cron_job_name(patch.get("name"))
        if "description" in patch:
            name = (
                patch["name"]
                if "name" in patch
                else str(existing.name or "").strip()
            )
            patch["description"] = self._normalize_description(
                str(patch.get("description") or ""), name
            )

        work_mode = existing.work_mode or DEFAULT_WEB_WORK_MODE
        if binding_verified:
            resolved_mode = str(patch.get("work_mode") or "").strip()
            if resolved_mode in EXECUTION_WORK_MODES:
                work_mode = resolved_mode
        elif "project_id" in patch or "project_dir" in patch:
            patch["project_id"], work_mode = _resolve_default_cron_patch(patch, work_mode)
            patch.pop("project_dir", None)
        elif "work_mode" in patch:
            raise ValueError("work_mode patch requires project re-resolution via target AgentServer")
        project_id = str(patch.get("project_id") or "").strip()
        patch["work_mode"] = _DEFAULT_PROJECT_MODES.get(project_id, work_mode)

        final_targets = str(patch.get("targets") or existing.targets).strip()
        if "session_id" in patch:
            patch["session_id"] = self._routing_session_id(
                final_targets, patch.get("session_id")
            )
        elif "targets" in patch:
            patch["session_id"] = self._routing_session_id(
                final_targets, existing.session_id
            )

        if patch.get("enabled") or any(
            key in patch for key in ("project_id", "project_dir")
        ):
            if not await self._scheduler.project_execution_allowed(
                patch.get("project_id", existing.project_id),
                user_id or getattr(existing, "user_id", "") or "",
                group_id or getattr(existing, "group_id", "") or "",
                bot_id or getattr(existing, "bot_id", "") or "",
            ):
                raise ValueError("OPERATION_IN_PROGRESS: project execution is blocked")
        return patch

    async def _apply_update_model_patch(
        self,
        patch: dict[str, Any],
        *,
        enterprise: bool,
        remote_model_rows: Any,
        auth_session: str,
        user_id: str,
        group_id: str,
        bot_id: str,
        existing: Any,
    ) -> None:
        """按原顺序就地处理更新 patch 的模型名、绑定与远端 selection 校验。"""
        if enterprise:
            from agent_gateway.cron.enterprise_model import (
                resolve_enterprise_cron_model,
            )

            patch.pop("credential_ref", None)
            patch.pop("model_selection", None)
            if "model_name" in patch:
                patch["model_name"] = await resolve_enterprise_cron_model(
                    patch.get("model_name"),
                    group_id=str(group_id or existing.group_id or ""),
                    bot_id=str(bot_id or existing.bot_id or ""),
                    user_id=str(user_id or existing.user_id or ""),
                )
        elif "model_name" in patch:
            if remote_model_rows is not None:
                from agent_gateway.common.remote_model_catalog import (
                    resolve_remote_cron_model,
                )

                canonical, model_source = resolve_remote_cron_model(
                    patch.get("model_name"), remote_model_rows
                )
            else:
                canonical, model_source = _resolve_cron_model(
                    patch.get("model_name"), await self._zen_entries()
                )
            patch["model_name"] = canonical
            # 模型来源变化时同步重算绑定：改选登录模型 → 绑定当前连接的华为
            # 账号；换回自配模型/清除模型 → 解绑，否则执行侧仍会注入登录凭据，
            # 同名自配模型会被切到登录模型计费。
            if model_source == CRON_MODEL_SOURCE_LOGIN:
                patch["credential_ref"] = await self._credential_ref_for_login_model(
                    auth_session
                )
            else:
                patch["credential_ref"] = ""
        if not enterprise and "model_selection" in patch and remote_model_rows is not None:
            raw_selection = patch.get("model_selection")
            if raw_selection is not None:
                from agent_gateway.common.model_routing_registry import (
                    ModelSelectionResolver,
                )
                from agent_gateway.common.model_selection import ModelSelection
                from agent_gateway.common.remote_model_catalog import (
                    RemoteModelCatalog,
                )

                selection = ModelSelection.model_validate(raw_selection)
                if selection.type != "model":
                    raise ValueError("Scheduled tasks only support a single model")
                ModelSelectionResolver(
                    catalog=RemoteModelCatalog(remote_model_rows)
                ).resolve(selection)
                patch["_model_selection_remote_validated"] = True

    async def delete_job(
        self,
        job_id: str,
        *,
        force: bool = False,
        delete_sessions: bool = True,
        user_id: str = "",
        group_id: str = "",
        bot_id: str = "",
        skip_ownership: bool = False,
    ) -> bool:
        await self._wait_for_startup()
        existing = await self._store.get_job(job_id)
        if existing is None:
            return False
        if not skip_ownership and not self._owns_job(
            existing, user_id=user_id, group_id=group_id, bot_id=bot_id
        ):
            return False
        if not is_enterprise():
            # proactive.tick 由设置开关自动创建/删除；手动删除在 controller 显式
            # 拒绝，force=True 仅保留给 proactive_cron_sync 的自动同步路径。
            if not force and _is_proactive_tick(existing):
                raise ValueError(
                    "主动推荐定时任务由设置→主动推荐开关控制，不能删除；请到设置关闭开关。"
                )
        if delete_sessions:
            if existing.enabled:
                await self._store.update_job(job_id, {"enabled": False})
                await self._scheduler.reload()
            await self._scheduler.stop_job_runs(job_id)
            await self._scheduler.delete_cron_sessions(
                job_id,
                existing.user_id,
                group_id=str(getattr(existing, "group_id", "") or "").strip(),
                bot_id=str(getattr(existing, "bot_id", "") or "").strip(),
            )
        deleted = await self._store.delete_job(job_id, force=force)
        if deleted:
            await self._scheduler.reload()
        return deleted

    async def purge_job(self, job_id: str) -> bool:
        """删除一个任务，连同它正在执行的任务和会话；哪个版本都这样做。

        供系统清理使用，例如账户被删除后清理它留下的任务。与 ``delete_job``
        不同：不核对三个身份，也不保留“主动推荐”任务（那是为还能修改设置的
        用户保留的）。``delete_job`` 在 ``delete_sessions=True`` 时同样会停止
        正在执行的任务并删除会话。返回 ``False`` 表示存储里已经没有这个任务，
        或者存储读不到它。
        """
        await self._wait_for_startup()
        existing = await self._store.get_job(job_id)
        if existing is None:
            return False
        if existing.enabled:
            await self._store.update_job(job_id, {"enabled": False})
            await self._scheduler.reload()
        await self._scheduler.stop_job_runs(job_id)
        await self._scheduler.delete_cron_sessions(job_id, existing.user_id)
        deleted = await self._store.delete_job(job_id, force=True)
        if deleted:
            await self._scheduler.reload()
        return deleted

    async def toggle_job(
        self,
        job_id: str,
        enabled: bool,
        *,
        user_id: str = "",
        group_id: str = "",
        bot_id: str = "",
    ) -> dict[str, Any]:
        """开关走修改。打开时的项目闸门和三个身份核对都在 ``update_job`` 里。"""
        return await self.update_job(
            job_id,
            {"enabled": bool(enabled)},
            user_id=user_id,
            group_id=group_id,
            bot_id=bot_id,
        )

    async def preview_job(
        self,
        job_id: str,
        count: int = 5,
        *,
        user_id: str = "",
        group_id: str = "",
        bot_id: str = "",
    ) -> list[dict[str, Any]]:
        job = await self._store.get_job(job_id)
        if job is None or not self._owns_job(
            job, user_id=user_id, group_id=group_id, bot_id=bot_id
        ):
            raise KeyError("job not found")
        max_count = 1 if job.delete_after_run else 50
        count = max(1, min(int(count), max_count))

        tz = ZoneInfo(job.timezone)
        base = datetime.now(tz=tz)
        out: list[dict[str, Any]] = []
        push_dt = base
        for _ in range(count):
            try:
                push_dt = _cron_next_push_dt(job.cron_expr, push_dt)
            except Exception as exc:  # noqa: BLE001
                _msg = str(exc)
                if "CroniterBadDateError" in _msg or "failed to find next date" in _msg:
                    break
                raise
            if out and push_dt.isoformat() == out[-1]["push_at"]:
                break
            wake_dt = push_dt - timedelta(
                seconds=max(0, int(job.wake_offset_seconds or 0))
            )
            out.append({"wake_at": wake_dt.isoformat(), "push_at": push_dt.isoformat()})
        return out

    async def run_now(
        self,
        job_id: str,
        *,
        user_id: str = "",
        group_id: str = "",
        bot_id: str = "",
    ) -> str:
        """立刻跑一次。个人版和企业版都先核对用户、群、机器人。

        个人版：没传的按空串（严格匹配空身份，不收成 ``default``）。
        企业版：三元身份缺一即 ``ValueError``（对外 400）。
        任务不存在，或身份对不上，都当作找不到。
        通过之后才交给调度器。这里不查项目编号。
        """
        if is_enterprise():
            _require_enterprise_cron_identity(group_id, bot_id, user_id)
        await self._wait_for_startup()
        job = await self._store.get_job(job_id)
        if job is None or not self._matches_tenant(
            job, user_id=user_id, group_id=group_id, bot_id=bot_id
        ):
            raise KeyError("job not found")
        return await self._scheduler.trigger_run_now(job_id)

    async def run_now_info(self, job_id: str) -> dict[str, Any]:
        await self._wait_for_startup()
        return await self._scheduler.trigger_run_now_info(job_id)

    def mark_permission_resume_succeeded(self, session_id: str) -> None:
        """人在定时任务会话里点完允许、这一轮也写完了：把「还在等」的记号抹掉。"""
        self._scheduler.mark_permission_resume_succeeded(session_id)
