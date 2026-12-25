# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import logging

from agent_gateway.storage.revision import POLL_REVISION_TABLES

from .appliers import TABLE_APPLIERS, TableApplyContext
from .db import ConfigPollReadError, list_table_records, row_snapshot

logger = logging.getLogger(__name__)

# 按处理器注册顺序轮询；存储层只约束哪些表支持版本检测。
POLL_TABLES = tuple(TABLE_APPLIERS)
if frozenset(POLL_TABLES) != POLL_REVISION_TABLES:
    raise RuntimeError(
        f"[ConfigPoll] TABLE_APPLIERS keys {sorted(TABLE_APPLIERS)} "
        f"!= POLL_REVISION_TABLES {sorted(POLL_REVISION_TABLES)}"
    )


class ConfigPollSyncer:
    """按行拉取全表，用 ``row_key -> id:revision`` 判断行更新或行删除。"""

    def __init__(self) -> None:
        self._last_rows: dict[str, dict[str, str]] = {}

    async def run_once(self) -> None:
        for table in POLL_TABLES:
            apply_fn = TABLE_APPLIERS.get(table)
            if apply_fn is None:
                logger.warning("[ConfigPoll] no applier registered for table=%s", table)
                continue
            try:
                await self._sync_table(table, apply_fn)
            except ConfigPollReadError:
                # 读失败：保留 previous，不 apply 空列表
                continue
            except Exception:  # noqa: BLE001
                logger.exception("[ConfigPoll] sync failed table=%s", table)
        # 用户习惯表禁止全表 poll：淘汰本机懒缓存后仅点查仍在缓存中的 user_id
        try:
            from agent_gateway.config.user_preference import get_user_preference_service

            await get_user_preference_service().poll_refresh_cached()
        except Exception:  # noqa: BLE001
            logger.exception("[ConfigPoll] user_preference cache refresh failed")

    async def _sync_table(self, table: str, apply_fn) -> None:
        rows = await list_table_records(table)
        current = row_snapshot(table, rows)
        previous = self._last_rows.get(table, {})
        if current == previous:
            return

        removed_channel_ids = frozenset()
        if table == "channel_config":
            removed_channel_ids = frozenset(previous.keys()) - frozenset(current.keys())

        ctx = TableApplyContext(rows=rows, removed_channel_ids=removed_channel_ids)
        await apply_fn(ctx)
        # 仅在 apply 成功后更新快照，避免读成功但 apply 失败后反复空转
        self._last_rows[table] = current

        logger.info(
            "[ConfigPoll] table synced table=%s rows=%d removed=%d",
            table,
            len(current),
            len(removed_channel_ids),
        )
