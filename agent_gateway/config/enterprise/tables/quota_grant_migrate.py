# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Move leftover approval-sourced workspace quota policies into the grant table."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.log import get_logger

from .quota_models import (
    WORKSPACE_QUOTA_GRANT_TABLE_DEF,
    WORKSPACE_QUOTA_POLICY_TABLE_DEF,
)

logger = get_logger(__name__)

_POLICY_TABLE = WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name
_GRANT_TABLE = WORKSPACE_QUOTA_GRANT_TABLE_DEF.table_name
_PAGE = 500
_PERSONAL_EXPR = re.compile(
    r"^user_id == '((?:\\'|[^'])*)' and "
    r"group_id == '((?:\\'|[^'])*)' and "
    r"bot_id == '((?:\\'|[^'])*)'$"
)


def _g(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _int_or_default(row: Any, name: str, default: int) -> int:
    value = _g(row, name)
    if value is None:
        return default
    return int(value)


def _unescape_expr_value(value: str) -> str:
    return value.replace("\\'", "'")


def parse_personal_match_expr(expr: Any) -> tuple[str, str, str] | None:
    raw = expr
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith('"') or text.startswith("["):
            try:
                decoded = json.loads(text)
            except json.JSONDecodeError:
                decoded = text
            raw = decoded
    if isinstance(raw, list):
        if len(raw) != 1:
            return None
        raw = raw[0]
    text = str(raw or "").strip()
    matched = _PERSONAL_EXPR.match(text)
    if matched is None:
        return None
    return (
        _unescape_expr_value(matched.group(1)),
        _unescape_expr_value(matched.group(2)),
        _unescape_expr_value(matched.group(3)),
    )


async def _list_all_rows(
    handler: DBHandler,
    table: str,
    *,
    order_by: list[tuple[str, bool]],
) -> list[Any]:
    rows: list[Any] = []
    offset = 0
    while True:
        batch = await handler.list_records(
            table, {}, limit=_PAGE, offset=offset, order_by=order_by,
        )
        rows.extend(batch)
        if len(batch) < _PAGE:
            return rows
        offset += _PAGE


def _is_leftover_approval(row: Any) -> bool:
    source = str(_g(row, "source") or "").strip().lower()
    order_num = str(_g(row, "source_order_num") or "").strip()
    return source == "approval" or bool(order_num)


def _grant_indexes(rows: list[Any]) -> tuple[set[str], set[tuple[str, str, str]]]:
    grant_ids: set[str] = set()
    triples: set[tuple[str, str, str]] = set()
    for row in rows:
        grant_id = str(_g(row, "grant_id") or "").strip()
        if grant_id:
            grant_ids.add(grant_id)
        triples.add((
            str(_g(row, "user_id") or ""),
            str(_g(row, "group_id") or ""),
            str(_g(row, "bot_id") or ""),
        ))
    return grant_ids, triples


async def _migrate_one_row(
    handler: DBHandler,
    row: Any,
    *,
    grant_ids: set[str],
    triples: set[tuple[str, str, str]],
) -> bool:
    if not _is_leftover_approval(row):
        return False
    triple = parse_personal_match_expr(_g(row, "match_expr"))
    if triple is None:
        logger.warning(
            "skip grant migration policy_id=%s: match_expr is not a personal triple",
            _g(row, "policy_id"),
        )
        return False
    user_id, group_id, bot_id = triple
    grant_id = str(_g(row, "policy_id") or "").strip()
    if not grant_id:
        return False
    order_num = str(_g(row, "source_order_num") or "").strip()
    if grant_id not in grant_ids and (user_id, group_id, bot_id) not in triples:
        now = datetime.now(timezone.utc)
        await handler.create(
            _GRANT_TABLE,
            {
                "grant_id": grant_id,
                "user_id": user_id,
                "group_id": group_id,
                "bot_id": bot_id,
                "limit_bytes": _int_or_default(row, "limit_bytes", 0),
                "soft_percent": _int_or_default(row, "soft_percent", 80),
                "hard_percent": _int_or_default(row, "hard_percent", 100),
                "source_order_num": order_num or grant_id,
                "enabled": bool(_g(row, "enabled", True)),
                "created_at": _g(row, "created_at") or now,
                "created_by": _g(row, "created_by"),
                "updated_at": _g(row, "updated_at") or now,
                "updated_by": _g(row, "updated_by"),
            },
        )
        grant_ids.add(grant_id)
        triples.add((user_id, group_id, bot_id))
    await handler.delete(_POLICY_TABLE, {"policy_id": grant_id})
    return True


async def migrate_approval_policies_to_grants(handler: DBHandler) -> int:
    try:
        policy_rows = await _list_all_rows(
            handler, _POLICY_TABLE, order_by=[("id", True)],
        )
        leftovers = [row for row in policy_rows if _is_leftover_approval(row)]
        if not leftovers:
            return 0
        grant_ids, triples = _grant_indexes(
            await _list_all_rows(handler, _GRANT_TABLE, order_by=[("id", True)]),
        )
    except Exception:
        logger.warning(
            "workspace quota grant migration skipped: failed to list quota rows",
            exc_info=True,
        )
        return 0

    moved = 0
    for row in leftovers:
        try:
            if await _migrate_one_row(
                handler, row, grant_ids=grant_ids, triples=triples,
            ):
                moved += 1
        except Exception:
            logger.warning(
                "skip grant migration policy_id=%s",
                _g(row, "policy_id"),
                exc_info=True,
            )
    if moved:
        logger.info("migrated %s approval quota policies into workspace_quota_grant", moved)
    return moved
