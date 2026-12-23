# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版专家包上传窄门禁：只处理 ``assets.stage_url`` 与 ``assets.import``。

非企业版直接放行。``kind`` 缺失或不在专家/专家团范围内时直接拒绝，不查
管理面。开关查询失败关闭。HTTP 与 WS 共用同一入口。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

STAGE_URL_METHOD = "assets.stage_url"
IMPORT_METHOD = "assets.import"
GUARDED_METHODS = frozenset({STAGE_URL_METHOD, IMPORT_METHOD})

UPLOAD_DISABLED = "ASSET_UPLOAD_DISABLED"
UPLOAD_UNAUTHORIZED = "ASSET_UPLOAD_UNAUTHORIZED"
UPLOAD_FORBIDDEN = "ASSET_UPLOAD_FORBIDDEN"
UPLOAD_POLICY_UNAVAILABLE = "ASSET_UPLOAD_POLICY_UNAVAILABLE"
KIND_REQUIRED = "ASSET_KIND_REQUIRED"
KIND_NOT_ALLOWED = "ASSET_KIND_NOT_ALLOWED"

_ALLOWED_KINDS = frozenset({"agent_template", "agent_group"})
_KIND_ALIASES = {
    "agent_templates": "agent_template",
    "agent-template": "agent_template",
    "agent_groups": "agent_group",
    "agent-group": "agent_group",
}

_POLICY_CODE_MAP = {
    "SKILL_UPLOAD_UNAUTHORIZED": UPLOAD_UNAUTHORIZED,
    "SKILL_UPLOAD_FORBIDDEN": UPLOAD_FORBIDDEN,
    "SKILL_UPLOAD_POLICY_UNAVAILABLE": UPLOAD_POLICY_UNAVAILABLE,
}


def _normalize_kind(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    key = raw.strip().lower()
    return _KIND_ALIASES.get(key, key)


async def enterprise_expert_upload_denial(
    *,
    method: str,
    params: dict[str, Any],
    authorization: str | None,
    cluster_id: str | None,
    agent_template_id: str | None = None,
) -> tuple[str, str] | None:
    """返回 ``(message, code)`` 表示拒绝；``None`` 表示放行。"""
    from agent_gateway.enterprise import is_enterprise

    if not is_enterprise():
        return None
    if method not in GUARDED_METHODS:
        return None
    if method == IMPORT_METHOD:
        raw_kind = params.get("kind") if isinstance(params, dict) else None
        if raw_kind is None or (isinstance(raw_kind, str) and not raw_kind.strip()):
            return ("enterprise assets.import requires kind", KIND_REQUIRED)
        kind = _normalize_kind(raw_kind)
        if kind not in _ALLOWED_KINDS:
            return (
                "enterprise assets.import only allows agent_template or agent_group",
                KIND_NOT_ALLOWED,
            )

    from agent_gateway.enterprise.capabilities.skill_upload.policy import (
        SkillUploadPolicyError,
        query_agent_context_flag,
    )

    token = str(authorization or "").strip()
    cluster = str(cluster_id or "").strip()
    template = str(agent_template_id or "").strip()
    if not token.lower().startswith("bearer ") or not cluster or not template:
        return (
            "expert upload policy cannot be verified: missing credentials or context",
            UPLOAD_POLICY_UNAVAILABLE,
        )
    try:
        allowed = await query_agent_context_flag(
            authorization=token,
            cluster_id=cluster,
            agent_template_id=template,
            field="allow_local_expert_upload",
        )
    except SkillUploadPolicyError as exc:
        return (exc.message, _POLICY_CODE_MAP.get(exc.code, UPLOAD_POLICY_UNAVAILABLE))
    except Exception as exc:  # noqa: BLE001
        logger.exception("[ExpertUpload] policy query failed: %s", exc)
        return ("expert upload policy is unavailable", UPLOAD_POLICY_UNAVAILABLE)
    if not allowed:
        return (
            "local expert upload is not enabled for this Agent template",
            UPLOAD_DISABLED,
        )
    return None
