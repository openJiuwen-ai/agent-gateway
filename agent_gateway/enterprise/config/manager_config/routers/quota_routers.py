# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""配额同步 API（工作区配额策略投影 / 用量只读）。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from ..core.quota import (
    TeamQuotaPolicyService,
    TeamSwarmflowPolicyService,
    WorkspaceQuotaPolicyService,
    WorkspaceQuotaUsageService,
)
from ..schemas.common_schemas import ResponseModel
from ..schemas.quota_schemas import (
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

quota_router = APIRouter()

PolicySyncBody = make_sync_body("PolicySyncBody", PolicyUpsertRequest)


@quota_router.put("/workspace-quota/policies", response_model=ResponseModel)
async def upsert_workspace_quota_policy(
    sync: Annotated[SyncContext, Depends(verify_sync(PolicySyncBody))],
):
    """工作区配额策略投影。管理面不直接调用。"""
    try:
        await WorkspaceQuotaPolicyService().upsert(sync.business)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=sync_write_data(sync, None))


@quota_router.delete(
    "/workspace-quota/policies/{policy_id}", response_model=ResponseModel
)
async def delete_workspace_quota_policy(
    policy_id: str,
    sync: VerifySyncEnvelopeOnly,
):
    try:
        await WorkspaceQuotaPolicyService().delete(policy_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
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
