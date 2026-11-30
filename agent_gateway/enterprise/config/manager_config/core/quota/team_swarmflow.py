# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""团队 swarmflow 策略投影：管理面推送的 upsert / 删除。

集群级 swarmflow 门禁与预算策略存在共享库 ``team_swarmflow_policy`` 表；
解析（match_expr 命中、priority 仲裁）在 ``agent_gateway.enterprise.team
.swarmflow_policy``，由 AgentServer 进程内消费。本模块只负责接收管理面
推送并落库，不依赖 AgentServer 代码。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from sqlalchemy import text

from agent_gateway.common.match_expr import coerce_match_expr
from agent_gateway.config.enterprise.expressions import validate_match_expr
from agent_gateway.enterprise.db.team_store_actor import (
    get_team_store_actor,
    policy_enabled_value,
    run_tx,
    upsert_swarmflow_policy_sql,
    use_shared_team_store,
)

from ...schemas.quota_schemas import TeamSwarmflowPolicyUpsertRequest

_POLICY_TABLE = "team_swarmflow_policy"

_DELETE_POLICY_SQL = text("DELETE FROM team_swarmflow_policy WHERE policy_id = :pid")

logger = logging.getLogger(__name__)


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _require_mysql() -> Any:
    if not use_shared_team_store():
        raise RuntimeError("team swarmflow management requires the enterprise database")
    return get_team_store_actor()


def _utc_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


class TeamSwarmflowPolicyService:
    """团队 swarmflow 策略投影（接收管理面推送）。"""

    async def upsert(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("team swarmflow policy upsert requires an object")
        req = TeamSwarmflowPolicyUpsertRequest.model_validate(body)
        expr = req.match_expr if req.match_expr is not None else []
        validate_match_expr(expr)
        swarmflow = req.swarmflow.model_dump() if req.swarmflow is not None else None
        actor = _require_mysql()
        now_mysql = _utc_text()
        row = {
            "policy_id": req.policy_id,
            "policy_name": req.policy_name,
            "policy_desc": req.policy_desc,
            "match_expr": json.dumps(expr, ensure_ascii=False),
            "priority": int(req.priority),
            "swarmflow": json.dumps(swarmflow, ensure_ascii=False) if swarmflow else None,
            "enabled": policy_enabled_value(req.enabled),
            "source": req.source,
            "data": None,
            "created_at": now_mysql,
            "created_by": None,
            "updated_at": now_mysql,
            "updated_by": None,
        }

        async def _op() -> None:
            async def _tx(conn: Any) -> None:
                await conn.execute(text(upsert_swarmflow_policy_sql()), row)

            await run_tx(actor.handler, _tx)

        actor.call(_op)
        logger.info(
            "[TeamSwarmflow] policy upserted: policy_id=%s priority=%s enabled=%s keys=%s",
            _clean(req.policy_id),
            req.priority,
            req.enabled,
            sorted(swarmflow) if swarmflow else [],
        )
        return {
            "policy_id": req.policy_id,
            "policy_name": req.policy_name,
            "match_expr": expr,
            "priority": int(req.priority),
            "swarmflow": swarmflow,
            "enabled": bool(req.enabled),
        }

    async def delete(self, policy_id: str) -> None:
        pid = _clean(policy_id)
        if not pid:
            raise ValueError("policy_id is required")
        actor = _require_mysql()

        async def _op() -> None:
            async def _tx(conn: Any) -> None:
                await conn.execute(_DELETE_POLICY_SQL, {"pid": pid})

            await run_tx(actor.handler, _tx)

        actor.call(_op)


__all__ = ["TeamSwarmflowPolicyService"]
