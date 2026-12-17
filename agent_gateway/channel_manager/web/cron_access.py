# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""M4 Web cron 归属检查：按用户、群、机器人取出一条任务并核对归属，返回授权结论。

判定逻辑从 ``app_web_handlers._get_owned_cron_job`` 原样迁入。调用点把 ``DENY`` 映射回原来的
``None``：任务不存在和不是本人的，对外仍是同一个答案。

- 用户以这次连接为准，不采用请求参数里自报的用户。
- 请求里写了 ``project_id``（含空串）才按那一个项目核对；没写就不按项目筛。
- ``cc.get_job`` 之后再核对一次任务上的用户，是为了即使控制器忽略筛选参数，
  也不能让别的用户改这条任务。没登录时用户为空，不核对该项。
"""

from __future__ import annotations

import logging
from typing import Any

from agent_gateway.extensions.auth.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Authorizer,
    Outcome,
)
from agent_gateway.extensions.auth.identity import IdentityContract, IdentitySource

logger = logging.getLogger(__name__)

CRON_JOB_RESOURCE = "cron_job"
OWNED_OPERATION = "cron.job.owned"


class CronOwnershipChecker:
    """``name="web.cron_ownership"``。每次构造绑定一个控制器；判定不缓存。"""

    name = "web.cron_ownership"

    def __init__(self, cc: Any) -> None:
        self._cc = cc

    async def evaluate(self, request: AuthorizationRequest) -> AuthorizationDecision:
        job_id = request.resource[1]
        scope = request.scope
        job = await self._cc.get_job(
            job_id,
            project_id=(
                str(scope.get("project_id") or "") if "project_id" in scope else None
            ),
            user_id=str(scope.get("user_id") or ""),
            group_id=str(scope.get("group_id") or ""),
            bot_id=str(scope.get("bot_id") or ""),
        )
        if job is None:
            decision = AuthorizationDecision.deny("not_found")
        else:
            # 没登录时主体没有 user_id（None），按空串处理，不核对任务上的用户。
            owner = str(
                (request.principal.user_id if request.principal is not None else "") or ""
            ).strip()
            owner_field = (
                job.get("user_id", "")
                if isinstance(job, dict)
                else getattr(job, "user_id", "")
            )
            if owner and str(owner_field or "").strip() != owner:
                decision = AuthorizationDecision.deny("not_owned")
            else:
                decision = AuthorizationDecision.allow("owned", payload=job)
        level = logging.WARNING if decision.reason == "not_owned" else logging.DEBUG
        logger.log(
            level,
            "[WebCron] ownership outcome=%s reason=%s method=%s job_id=%s",
            decision.outcome.value,
            decision.reason,
            request.operation,
            job_id,
        )
        return decision


def ownership_request(
    *,
    job_id: str,
    operation: str,
    owner: str,
    tenant_ids: dict[str, str],
    project_id: str | None,
) -> AuthorizationRequest:
    """调用点把连接身份与路由身份装进授权请求。

    ``project_id`` 为 None 表示请求里没写这个键，不按项目筛；写了（含空串）就放进作用域，
    由控制器按那一个项目核对。
    """
    scope = {
        "user_id": str(tenant_ids.get("user_id") or ""),
        "group_id": str(tenant_ids.get("group_id") or ""),
        "bot_id": str(tenant_ids.get("bot_id") or ""),
    }
    if project_id is not None:
        scope["project_id"] = str(project_id or "")
    return AuthorizationRequest(
        principal=IdentityContract(
            user_id=owner or None,
            scope={"group_id": scope["group_id"], "bot_id": scope["bot_id"]},
            identity_source=IdentitySource.UPSTREAM_DECLARED if owner else None,
        ),
        operation=operation,
        resource=(CRON_JOB_RESOURCE, job_id),
        scope=scope,
    )


def owned_job_or_none(decision: AuthorizationDecision) -> Any:
    """把结论映射回 ``_get_owned_cron_job`` 原来的返回：放行给任务记录，其余给 None。"""
    if decision.outcome is Outcome.ALLOW:
        return decision.payload
    return None


async def evaluate_ownership(
    cc: Any,
    request: AuthorizationRequest,
) -> AuthorizationDecision:
    authorizer: Authorizer = CronOwnershipChecker(cc)
    return await authorizer.evaluate(request)
