# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""配额同步 API（工作区配额策略投影 / 用量只读）。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from agent_gateway.common.protocol_methods import ReqMethod
from agent_gateway.southbound.client import broadcast_agent_request

from ..core.quota import (
    TeamQuotaPolicyService,
    TeamSwarmflowPolicyService,
    WorkspaceQuotaGrantService,
    WorkspaceQuotaPolicyService,
    WorkspaceQuotaUsageService,
)
from ..schemas.common_schemas import ResponseModel
from ..schemas.quota_schemas import (
    GrantUpsertRequest,
    PolicyUpsertRequest,
    TeamQuotaPolicyUpsertRequest,
    TeamQuotaUserStopRequest,
    TeamSwarmflowPolicyUpsertRequest,
)
from ..schemas.sync_schemas import make_sync_body
from .deps import (
    SyncContext,
    VerifySyncEnvelopeOnly,
    sync_write_data,
    verify_sync,
)

logger = logging.getLogger(__name__)

quota_router = APIRouter()

_NOTIFY_TIMEOUT_SECONDS = 5.0
_NOTIFY_ATTEMPTS = 3
_NOTIFY_RETRY_DELAYS = (0.2, 0.5)
_REFRESH_METHOD = ReqMethod.WORKSPACE_QUOTA_POLICY_REFRESH.value
_NOTIFY_TASKS: set[asyncio.Task[None]] = set()


def _channel_agent_client(request: Request | None) -> Any:
    if request is None:
        return None
    channel = getattr(request.app.state, "manager_agent_channel", None)
    client = getattr(channel, "agent_client", None)
    if callable(client):
        try:
            client = client()
        except Exception:  # noqa: BLE001
            logger.debug("[workspace.quota] resolve agent_client failed", exc_info=True)
            return None
    return client


def _refresh_result_ok(result: Any) -> tuple[bool, str]:
    if not getattr(result, "ok", False):
        error = getattr(result, "error", None)
        response = getattr(result, "response", None)
        payload = getattr(response, "payload", None) if response is not None else None
        if isinstance(payload, dict):
            return False, (
                f"ok={getattr(response, 'ok', None)!r} "
                f"code={payload.get('code')!r} error={payload.get('error')!r}"
            )
        return False, str(error or "broadcast failed")
    response = getattr(result, "response", None)
    payload = getattr(response, "payload", None) if response is not None else None
    if not isinstance(payload, dict) or payload.get("refreshed") is not True:
        refreshed = payload.get("refreshed") if isinstance(payload, dict) else None
        return False, f"refreshed={refreshed!r}"
    return True, ""


def _log_notify_exhausted(last_failures: dict[str, str]) -> None:
    for target, reason in last_failures.items():
        logger.error(
            "[workspace.quota] policy cache refresh exhausted target=%s attempts=%s error=%s",
            target,
            _NOTIFY_ATTEMPTS,
            reason,
        )
    logger.error(
        "[workspace.quota] policy cache refresh incomplete failed_bases=%s",
        sorted(last_failures),
    )


def _evaluate_refresh_round(
    results: list[Any],
    *,
    pending: set[str] | None,
    attempt: int,
) -> dict[str, str]:
    failed: dict[str, str] = {}
    seen: set[str] = set()
    for result in results:
        target = str(getattr(result, "target", "") or "unknown")
        seen.add(target)
        if pending is not None and target not in pending:
            logger.info(
                "[workspace.quota] skip new policy cache refresh target during retry "
                "target=%s attempt=%s",
                target,
                attempt,
            )
            continue
        ok, reason = _refresh_result_ok(result)
        if ok:
            logger.info(
                "[workspace.quota] policy cache refresh notified target=%s attempt=%s",
                target,
                attempt,
            )
            continue
        failed[target] = reason
        logger.warning(
            "[workspace.quota] policy cache refresh failed target=%s attempt=%s/%s error=%s",
            target,
            attempt,
            _NOTIFY_ATTEMPTS,
            reason,
        )
    if pending is not None:
        for missing in sorted(pending - seen):
            failed[missing] = "target absent from broadcast"
            logger.warning(
                "[workspace.quota] policy cache refresh target missing "
                "target=%s attempt=%s/%s",
                missing,
                attempt,
                _NOTIFY_ATTEMPTS,
            )
    return failed


async def _notify_refresh_attempts(
    client: Any,
    *,
    start_attempt: int,
    pending: set[str] | None,
    last_failures: dict[str, str],
    max_attempt: int,
) -> dict[str, str]:
    """执行指定次数的刷新广播。返回仍失败的目标；空 dict 表示已全部成功。"""
    from e2a.models import E2AEnvelope

    current_pending = pending
    current_failures = dict(last_failures)
    for attempt in range(start_attempt, max_attempt + 1):
        envelope = E2AEnvelope(
            request_id=f"quota-refresh-{uuid.uuid4().hex[:12]}",
            channel="gateway",
            method=_REFRESH_METHOD,
            params={},
        )
        try:
            results = await broadcast_agent_request(
                client,
                envelope,
                timeout=_NOTIFY_TIMEOUT_SECONDS,
            )
        except Exception:  # noqa: BLE001
            logger.error(
                "[workspace.quota] broadcast policy cache refresh failed; "
                "policy cache was not refreshed, Agent will reload from DB later",
                exc_info=True,
            )
            raise
        if not results:
            if current_pending:
                failed = {
                    target: "target absent from broadcast" for target in current_pending
                }
                logger.warning(
                    "[workspace.quota] policy cache refresh retry found no targets "
                    "attempt=%s/%s missing=%s",
                    attempt,
                    _NOTIFY_ATTEMPTS,
                    sorted(current_pending),
                )
            else:
                logger.error(
                    "[workspace.quota] no online AgentServer for policy cache refresh; "
                    "Gateway policy is saved, Pod will reload from DB after it starts"
                )
                return {}
        else:
            failed = _evaluate_refresh_round(
                results, pending=current_pending, attempt=attempt,
            )
        if not failed:
            return {}
        current_failures = failed
        current_pending = set(failed)
        if attempt < max_attempt:
            delay = _NOTIFY_RETRY_DELAYS[min(attempt - 1, len(_NOTIFY_RETRY_DELAYS) - 1)]
            await asyncio.sleep(delay)

    if max_attempt >= _NOTIFY_ATTEMPTS:
        _log_notify_exhausted(current_failures)
    return current_failures


def _schedule_notify_retries(
    client: Any,
    *,
    pending: set[str],
    last_failures: dict[str, str],
) -> None:
    async def _retry() -> None:
        try:
            delay = _NOTIFY_RETRY_DELAYS[0]
            await asyncio.sleep(delay)
            await _notify_refresh_attempts(
                client,
                start_attempt=2,
                pending=pending,
                last_failures=last_failures,
                max_attempt=_NOTIFY_ATTEMPTS,
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "[workspace.quota] background policy cache refresh retry failed",
                exc_info=True,
            )

    task = asyncio.create_task(_retry(), name="workspace-quota-policy-refresh-retry")
    _NOTIFY_TASKS.add(task)
    task.add_done_callback(_NOTIFY_TASKS.discard)


async def notify_workspace_quota_policy_refresh(
    request: Request | None = None,
    *,
    background_retries: bool = False,
) -> None:
    """尽力通知所有已知 AgentServer 强制重载配额策略缓存。失败不影响投影结果。

    ``background_retries=True`` 时只等待首轮广播，失败目标的重试转到后台，
    避免管理面写接口被完整重试窗口堵住。
    """
    try:
        client = _channel_agent_client(request)
        if client is None:
            logger.error(
                "[workspace.quota] no online AgentServer for policy cache refresh; "
                "Gateway policy is saved, Pod will reload from DB after it starts"
            )
            return

        if background_retries:
            failed = await _notify_refresh_attempts(
                client,
                start_attempt=1,
                pending=None,
                last_failures={},
                max_attempt=1,
            )
            if failed:
                _schedule_notify_retries(
                    client, pending=set(failed), last_failures=failed,
                )
            return

        await _notify_refresh_attempts(
            client,
            start_attempt=1,
            pending=None,
            last_failures={},
            max_attempt=_NOTIFY_ATTEMPTS,
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "[workspace.quota] notify AgentServer policy cache refresh failed",
            exc_info=True,
        )


PolicySyncBody = make_sync_body("PolicySyncBody", PolicyUpsertRequest)


@quota_router.put("/workspace-quota/policies", response_model=ResponseModel)
async def upsert_workspace_quota_policy(
    request: Request,
    sync: Annotated[SyncContext, Depends(verify_sync(PolicySyncBody))],
):
    """工作区配额策略投影。管理面不直接调用。"""
    try:
        await WorkspaceQuotaPolicyService().upsert(sync.business)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await notify_workspace_quota_policy_refresh(request, background_retries=True)
    return ResponseModel(code=200, message="success", data=sync_write_data(sync, None))


@quota_router.delete(
    "/workspace-quota/policies/{policy_id}", response_model=ResponseModel
)
async def delete_workspace_quota_policy(
    policy_id: str,
    request: Request,
    sync: VerifySyncEnvelopeOnly,
):
    try:
        await WorkspaceQuotaPolicyService().delete(policy_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await notify_workspace_quota_policy_refresh(request, background_retries=True)
    return ResponseModel(code=200, message="success", data=sync_write_data(sync, None))


GrantSyncBody = make_sync_body("GrantSyncBody", GrantUpsertRequest)


@quota_router.put("/workspace-quota/grants", response_model=ResponseModel)
async def upsert_workspace_quota_grant(
    request: Request,
    sync: Annotated[SyncContext, Depends(verify_sync(GrantSyncBody))],
):
    """工作区配额授权投影。管理面不直接调用。"""
    try:
        await WorkspaceQuotaGrantService().upsert(sync.business)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await notify_workspace_quota_policy_refresh(request, background_retries=True)
    return ResponseModel(code=200, message="success", data=sync_write_data(sync, None))


@quota_router.delete(
    "/workspace-quota/grants/{grant_id}", response_model=ResponseModel
)
async def delete_workspace_quota_grant(
    grant_id: str,
    request: Request,
    sync: VerifySyncEnvelopeOnly,
):
    try:
        await WorkspaceQuotaGrantService().delete(grant_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await notify_workspace_quota_policy_refresh(request, background_retries=True)
    return ResponseModel(code=200, message="success", data=sync_write_data(sync, None))


@quota_router.get("/workspace-quota/usage", response_model=ResponseModel)
async def list_workspace_quota_usage(
    user_id: Annotated[str | None, Query(max_length=64)] = None,
    group_id: Annotated[str | None, Query(max_length=64)] = None,
    bot_id: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    """本集群用量缓存只读。Manager ``gateway_request`` 调用；不访问 Agent。"""
    try:
        data = await WorkspaceQuotaUsageService().list_usage(
            user_id=user_id,
            group_id=group_id,
            bot_id=bot_id,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


TeamQuotaSyncBody = make_sync_body("TeamQuotaSyncBody", TeamQuotaPolicyUpsertRequest)


@quota_router.put("/team-quota/policies", response_model=ResponseModel)
async def upsert_team_quota_policy(
    sync: Annotated[SyncContext, Depends(verify_sync(TeamQuotaSyncBody))],
):
    """团队配额策略投影。管理面不直接写 AgentServer。"""
    try:
        req = TeamQuotaPolicyUpsertRequest.model_validate(sync.business)
        row = await TeamQuotaPolicyService().upsert(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=sync_write_data(sync, row))


@quota_router.delete(
    "/team-quota/policies/{policy_id}", response_model=ResponseModel
)
async def delete_team_quota_policy(
    policy_id: str,
    sync: VerifySyncEnvelopeOnly,
):
    try:
        await TeamQuotaPolicyService().delete(policy_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=sync_write_data(sync, None))


@quota_router.post("/team-quota/orgs/{group_id}/stop", response_model=ResponseModel)
async def stop_org_teams(group_id: str, sync: VerifySyncEnvelopeOnly):
    """删除组织后级联停止该组织下的存活团队并释放配额。"""
    from agent_gateway.enterprise.team.org_cleanup import stop_teams_for_org

    try:
        stopped = await stop_teams_for_org(group_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return ResponseModel(
        code=200,
        message="success",
        data=sync_write_data(sync, {"group_id": group_id, "stopped": stopped}),
    )


TeamQuotaUserStopSyncBody = make_sync_body(
    "TeamQuotaUserStopSyncBody", TeamQuotaUserStopRequest
)


@quota_router.post("/team-quota/users/{user_id}/stop", response_model=ResponseModel)
async def stop_user_teams(
    user_id: str,
    sync: Annotated[SyncContext, Depends(verify_sync(TeamQuotaUserStopSyncBody))],
):
    """用户被删除/移出组织后，停掉其不再归属当前组织的团队并释放配额。"""
    from agent_gateway.enterprise.team.org_cleanup import stop_teams_for_user

    req = TeamQuotaUserStopRequest.model_validate(sync.business)
    try:
        stopped = await stop_teams_for_user(user_id, req.keep_group_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return ResponseModel(
        code=200,
        message="success",
        data=sync_write_data(sync, {"user_id": user_id, "stopped": stopped}),
    )


@quota_router.get("/team-quota/usage", response_model=ResponseModel)
async def list_team_quota_usage():
    """本集群团队占用。含按组织汇总的 ``orgs``。"""
    try:
        data = await TeamQuotaPolicyService().list_usage()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


TeamSwarmflowSyncBody = make_sync_body(
    "TeamSwarmflowSyncBody", TeamSwarmflowPolicyUpsertRequest
)


@quota_router.put("/team-swarmflow/policies", response_model=ResponseModel)
async def upsert_team_swarmflow_policy(
    sync: Annotated[SyncContext, Depends(verify_sync(TeamSwarmflowSyncBody))],
):
    """团队 swarmflow 策略投影。管理面推送；解析由 AgentServer 进程内完成。"""
    try:
        req = TeamSwarmflowPolicyUpsertRequest.model_validate(sync.business)
        row = await TeamSwarmflowPolicyService().upsert(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=sync_write_data(sync, row))


@quota_router.delete(
    "/team-swarmflow/policies/{policy_id}", response_model=ResponseModel
)
async def delete_team_swarmflow_policy(
    policy_id: str,
    sync: VerifySyncEnvelopeOnly,
):
    try:
        await TeamSwarmflowPolicyService().delete(policy_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=sync_write_data(sync, None))
