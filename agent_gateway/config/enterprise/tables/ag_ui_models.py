# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AG-UI execution claims and durable run reservations.

If a claim commits but both the reply and the ownership check fail, its
active_request_id survives a Gateway restart. claimed_at is diagnostic only.
"""

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
    with_reserve_columns,
)

AG_UI_THREADS_TABLE_DEF = TableDefinition(
    table_name="ag_ui_threads",
    columns=with_reserve_columns([
        ColumnDefinition("thread_key", "string", length=64, primary_key=True, nullable=False),
        ColumnDefinition("key_json", "longtext", nullable=False),
        ColumnDefinition("snapshot_json", "longtext", nullable=False),
        ColumnDefinition("active_request_id", "string", length=64, nullable=True),
        ColumnDefinition("revision", "bigint", nullable=False),
        ColumnDefinition("claimed_at", "datetime", nullable=True),
        ColumnDefinition("owner_pod", "string", length=256, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
)

AG_UI_RUNS_TABLE_DEF = TableDefinition(
    table_name="ag_ui_runs",
    columns=with_reserve_columns([
        ColumnDefinition("run_key", "string", length=64, primary_key=True, nullable=False),
        ColumnDefinition("thread_key", "string", length=64, nullable=False),
        ColumnDefinition("run_id_json", "longtext", nullable=False),
        ColumnDefinition("request_id", "string", length=64, nullable=False),
        ColumnDefinition("created_at", "datetime", nullable=False),
    ]),
    indexes=[IndexDefinition(["thread_key"])],
)

AG_UI_TABLE_DEFINITIONS = (AG_UI_THREADS_TABLE_DEF, AG_UI_RUNS_TABLE_DEF)
