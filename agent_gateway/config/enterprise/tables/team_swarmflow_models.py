# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Team swarmflow policy tables in the Gateway enterprise database.

One row per pushed policy; the receiving gateway is the cluster boundary, so
there is no ``cluster_id`` column here (the manager side keeps it). The
``swarmflow`` column carries the whole policy payload as JSON with keys
``allowed`` / ``default_enabled`` / ``max_workflows`` / ``agents_per_run`` /
``max_agents_total`` / ``swarmflow_budget``.
"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
)

TEAM_SWARMFLOW_POLICY_TABLE_DEF = TableDefinition(
    table_name="team_swarmflow_policy",
    columns=[
        ColumnDefinition("policy_id", "string", length=64, primary_key=True, nullable=False),
        ColumnDefinition("policy_name", "string", length=128, nullable=False, default=""),
        ColumnDefinition("policy_desc", "string", length=512, nullable=True),
        ColumnDefinition("match_expr", "json", nullable=True),
        ColumnDefinition("priority", "integer", nullable=False, default=0),
        ColumnDefinition("swarmflow", "json", nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("source", "string", length=32, nullable=False, default="manual"),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ],
    indexes=[
        IndexDefinition(["enabled", "priority"], name="idx_team_swarmflow_policy_pri"),
    ],
)

TEAM_SWARMFLOW_TABLES: tuple[TableDefinition, ...] = (
    TEAM_SWARMFLOW_POLICY_TABLE_DEF,
)
