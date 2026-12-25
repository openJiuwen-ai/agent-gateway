# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Team quota tables in the Gateway MySQL database.

``team_quota_org_account`` is only the mutex row for an organization's team
count. Occupancy stays in ``team_quota_lease``.
"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
    with_reserve_columns,
)

from .columns import id_column

TEAM_QUOTA_POLICY_TABLE_DEF = TableDefinition(
    table_name="team_quota_policy",
    columns=with_reserve_columns([
        ColumnDefinition("policy_id", "string", length=64, primary_key=True, nullable=False),
        ColumnDefinition("policy_name", "string", length=128, nullable=False, default=""),
        ColumnDefinition("policy_desc", "string", length=512, nullable=True),
        ColumnDefinition("match_expr", "json", nullable=True),
        ColumnDefinition("priority", "integer", nullable=False, default=0),
        # INT32_MAX = unlimited (D-20261225-1743-team-quota-int32max); legacy 0
        # rows are normalized at read time, new rows are written normalized.
        ColumnDefinition("max_teams_per_user", "integer", nullable=False, default=2147483647),
        ColumnDefinition("max_teammates_per_team", "integer", nullable=False, default=2147483647),
        ColumnDefinition("max_teams_per_org", "integer", nullable=False, default=2147483647),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("source", "string", length=32, nullable=False, default="manual"),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ]),
    indexes=[
        IndexDefinition(["enabled", "priority"], name="idx_team_quota_policy_pri"),
    ],
)

TEAM_QUOTA_ACCOUNT_TABLE_DEF = TableDefinition(
    table_name="team_quota_account",
    columns=[
        id_column(),
        ColumnDefinition("user_id", "string", length=64, nullable=False, default=""),
        ColumnDefinition("group_id", "string", length=64, nullable=False, default=""),
        ColumnDefinition("bot_id", "string", length=256, nullable=False, default=""),
        ColumnDefinition("created_at", "double", nullable=False),
        ColumnDefinition("updated_at", "double", nullable=False),
    ],
    indexes=[
        IndexDefinition(
            ["user_id", "group_id", "bot_id"],
            unique=True,
            name="uq_team_quota_account_owner",
        ),
    ],
)

TEAM_QUOTA_ORG_ACCOUNT_TABLE_DEF = TableDefinition(
    table_name="team_quota_org_account",
    columns=[
        ColumnDefinition("group_id", "string", length=64, primary_key=True, nullable=False),
        ColumnDefinition("created_at", "double", nullable=False),
        ColumnDefinition("updated_at", "double", nullable=False),
    ],
)

TEAM_QUOTA_LEASE_TABLE_DEF = TableDefinition(
    table_name="team_quota_lease",
    columns=[
        ColumnDefinition("lease_id", "string", length=64, primary_key=True, nullable=False),
        ColumnDefinition("kind", "string", length=32, nullable=False),
        ColumnDefinition("idempotency_key", "string", length=128, nullable=False),
        ColumnDefinition("user_id", "string", length=64, nullable=False, default=""),
        ColumnDefinition("group_id", "string", length=64, nullable=False, default=""),
        ColumnDefinition("bot_id", "string", length=256, nullable=False, default=""),
        ColumnDefinition("team_id", "string", length=64, nullable=False, default=""),
        ColumnDefinition("member_name", "string", length=128, nullable=False, default=""),
        ColumnDefinition("status", "string", length=16, nullable=False),
        ColumnDefinition("expires_at", "double", nullable=True),
        ColumnDefinition("created_at", "double", nullable=False),
        ColumnDefinition("updated_at", "double", nullable=False),
    ],
    indexes=[
        IndexDefinition(
            ["kind", "idempotency_key"],
            unique=True,
            name="uq_team_quota_lease_idemp",
        ),
        IndexDefinition(
            ["kind", "user_id", "group_id", "bot_id", "status"],
            name="idx_team_quota_lease_owner",
        ),
        IndexDefinition(["kind", "team_id", "status"], name="idx_team_quota_lease_team"),
        IndexDefinition(["kind", "group_id", "status"], name="idx_team_quota_lease_org"),
    ],
)

TEAM_QUOTA_TABLES: tuple[TableDefinition, ...] = (
    TEAM_QUOTA_POLICY_TABLE_DEF,
    TEAM_QUOTA_ACCOUNT_TABLE_DEF,
    TEAM_QUOTA_ORG_ACCOUNT_TABLE_DEF,
    TEAM_QUOTA_LEASE_TABLE_DEF,
)
