# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""企业级 A4P 定时任务凭证表 ``a4p_cron_intent_token``（按 job_id 唯一）。"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
    with_reserve_columns,
)

A4P_CRON_INTENT_TOKEN_TABLE_DEF = TableDefinition(
    table_name="a4p_cron_intent_token",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("job_id", "string", length=64, nullable=False),
        ColumnDefinition("token_json", "json", nullable=False),
        ColumnDefinition("expire_at", "datetime", nullable=False),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["job_id"], unique=True),
    ],
)

__all__ = ("A4P_CRON_INTENT_TOKEN_TABLE_DEF",)
