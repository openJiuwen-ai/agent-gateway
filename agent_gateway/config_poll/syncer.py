# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import logging

from agent_gateway.config.cluster_identity import ClusterIdentity, peek_cluster_identity
from agent_gateway.storage.revision import POLL_REVISION_TABLES

from .appliers import TABLE_APPLIERS, TableApplyContext, local_overlay_state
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
        self._last_identity: ClusterIdentity | None = None
        self._last_overlays: dict[str, tuple[int, bool]] = {}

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
        identity = peek_cluster_identity() if table == "cluster_identity" else None
        before = local_overlay_state(table)
        rows = await list_table_records(table)
        if identity is not None and identity is not peek_cluster_identity():
            # 读库期间已发布新身份；丢弃本次结果，下轮重新核对。
            return
        if before is not None and before != local_overlay_state(table):
            # 本机在读库期间已应用新配置，不能用迟到的结果覆盖它。
            return

        current = row_snapshot(table, rows)
        previous = self._last_rows.get(table, {})
        # 身份还可能由冷加载、点查或管理面更新，单看行版本不足以跳过。
        if current == previous and (identity is None or identity is self._last_identity):
            if before is None or before == self._last_overlays.get(table):
                return
            # 首次空表也可能需要撤销冷加载的配置。
            _, has_overlay = before
            if not current and not has_overlay:
                return

        removed_channel_ids = frozenset()
        if table == "channel_config":
            removed_channel_ids = frozenset(previous.keys()) - frozenset(current.keys())

        ctx = TableApplyContext(rows=rows, removed_channel_ids=removed_channel_ids)
        await apply_fn(ctx)
        # 仅在 apply 成功后更新快照，避免读成功但 apply 失败后反复空转
        if before is not None:
            applied = local_overlay_state(table)
            if applied is not None:
                self._last_overlays[table] = applied
        self._last_rows[table] = current
        if identity is not None:
            self._last_identity = peek_cluster_identity()

        logger.info(
            "[ConfigPoll] table synced table=%s rows=%d removed=%d",
            table,
            len(current),
            len(removed_channel_ids),
        )
