# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared helpers for ranking and classifying enterprise match policies."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from agent_gateway.common.match_expr import coerce_match_expr


def updated_at_rank(raw: Any) -> str:
    """Normalize ``updated_at`` so a later save sorts after an earlier one."""
    if raw is None or raw == "":
        return ""
    if isinstance(raw, datetime):
        return raw.strftime("%Y-%m-%d %H:%M:%S.%f")
    return str(raw).strip().replace("T", " ").replace("Z", "")


def policy_rank(row: dict[str, Any]) -> tuple[int, str]:
    """Rank policies by priority, then by the latest ``updated_at``."""
    return (int(row.get("priority") or 0), updated_at_rank(row.get("updated_at")))


def is_unconditional_match(expr: Any) -> bool:
    """Return whether a persisted match expression has no conditions."""
    canon = coerce_match_expr(expr)
    if canon in (None, [], ""):
        return True
    if isinstance(canon, str):
        return not any(marker in canon for marker in ("==", "!=", " in "))
    return False


def match_expr_text(expr: Any) -> str:
    """Flatten a persisted match expression for keyword inspection."""
    canon = coerce_match_expr(expr)
    if canon in (None, [], ""):
        return ""
    if isinstance(canon, list):
        return "\n".join(str(item) for item in canon)
    return str(canon)


def is_org_policy(expr: Any) -> bool:
    """Return whether an expression can apply at organization scope."""
    blob = match_expr_text(expr)
    return "user_id" not in blob and "bot_id" not in blob


def expr_mentions_bot(expr: Any) -> bool:
    """Return whether an expression references the agent-scoped ``bot_id``."""
    return "bot_id" in match_expr_text(expr)


__all__ = [
    "expr_mentions_bot",
    "is_org_policy",
    "is_unconditional_match",
    "match_expr_text",
    "policy_rank",
    "updated_at_rank",
]
