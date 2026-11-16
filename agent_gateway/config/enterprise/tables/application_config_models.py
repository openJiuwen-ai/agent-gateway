# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
    with_reserve_columns,
)

from agent_gateway.storage.revision import POLL_REVISION_TABLES as POLL_REVISION_TABLES

CHANNEL_CONFIG_TABLE_DEF = TableDefinition(
    table_name="channel_config",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        # 业务主键；与 DbRowChannelCodec / config_poll.row_key 对齐
        ColumnDefinition("channel_id", "string", length=128, nullable=False),
        ColumnDefinition("channel_name", "string", length=128, nullable=False),
        ColumnDefinition("channel_type", "string", length=64, nullable=False),
        ColumnDefinition(
            "bot_id",
            "string",
            length=128,
            nullable=False,
            default="",
        ),
        # ChannelManager 使用的 body（enabled / apps / send_file_allowed 等）
        ColumnDefinition("config", "json", nullable=False),
        ColumnDefinition(
            "status",
            "string",
            length=32,
            nullable=False,
            default="active",
        ),
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["channel_id"], unique=True),
    ],
)

LOG_MASKING_RULE_TABLE_DEF = TableDefinition(
    table_name="log_masking_rule",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("rule_id", "string", length=64, nullable=False),
        ColumnDefinition("rule_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("pattern", "string", length=512, nullable=False),
        ColumnDefinition(
            "replacement",
            "string",
            length=64,
            nullable=False,
            default="******",
        ),
        ColumnDefinition("priority", "integer", nullable=False),
        ColumnDefinition(
            "with_fingerprint",
            "boolean",
            nullable=False,
            default=False,
        ),
        ColumnDefinition("source", "string", length=16, nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["rule_id"], unique=True),
    ],
)

LOGGING_CONFIG_TABLE_DEF = TableDefinition(
    table_name="logging_config",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("level", "string", length=16, nullable=False, default="INFO"),
        ColumnDefinition("console_level", "string", length=16, nullable=True),
        ColumnDefinition("gateway", "string", length=16, nullable=True),
        ColumnDefinition("channel", "string", length=16, nullable=True),
        ColumnDefinition("agent_server", "string", length=16, nullable=True),
        ColumnDefinition("full", "string", length=16, nullable=True),
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[],
)

TASK_MEMORY_CONFIG_TABLE_DEF = TableDefinition(
    table_name="task_memory_config",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("enabled", "boolean", nullable=False, default=False),
        ColumnDefinition("llm_model", "string", length=256, nullable=True),
        ColumnDefinition("embedding_model", "string", length=256, nullable=True),
        ColumnDefinition("api_key", "string", length=512, nullable=True),
        ColumnDefinition("api_base", "string", length=1024, nullable=True),
        ColumnDefinition("retrieval_algo", "string", length=64, nullable=True),
        ColumnDefinition("summary_algo", "string", length=64, nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[],
)

MEMORY_CONFIG_TABLE_DEF = TableDefinition(
    table_name="memory_config",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("body", "json", nullable=True),
        ColumnDefinition("source", "string", length=16, nullable=False, default="manager"),
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[],
)

CLUSTER_IDENTITY_TABLE_DEF = TableDefinition(
    table_name="cluster_identity",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        # 一库一行：本 Gateway 库即一个集群，不再另加实例隔离列。
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("cluster_name", "string", length=128, nullable=False, default=""),
        ColumnDefinition("namespace", "string", length=64, nullable=False, default="default"),
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[],
)

# A2UI 配置表：管理面按 agent_template 下发；对应本地 config.yaml 顶层 a2ui 段。
# 不含 non_web_fallback_enabled（该字段已废弃，仅 yaml 兼容保留）。
A2UI_CONFIG_TABLE_DEF = TableDefinition(
    table_name="a2ui_config",
    columns=[
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition(
            "agent_template_id",
            "string",
            length=100,
            nullable=False,
        ),
        # 对应 config.yaml: a2ui.enabled
        ColumnDefinition(
            "enabled",
            "boolean",
            nullable=False,
            default=False,
        ),
        # 对应 config.yaml: a2ui.protocol_version；当前仅允许 0.8
        ColumnDefinition(
            "protocol_version",
            "string",
            length=16,
            nullable=False,
            default="0.8",
        ),
        # 对应 config.yaml: a2ui.stream_validation_enabled
        ColumnDefinition(
            "stream_validation_enabled",
            "boolean",
            nullable=False,
            default=True,
        ),
        # 对应 config.yaml: a2ui.dev_smoke_tools_enabled
        ColumnDefinition(
            "dev_smoke_tools_enabled",
            "boolean",
            nullable=False,
            default=False,
        ),
        # 预留扩展：后续 a2ui 字段可先塞进 data，再按需升列
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ],
    indexes=[
        IndexDefinition(["agent_template_id"], unique=True),
    ],
)

CRON_POLICY_TABLE_DEF = TableDefinition(
    table_name="cron_policy",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        # 界面允许同时处于运行中的定时任务数。0 表示不能再从界面启用新任务。
        ColumnDefinition("max_jobs_per_user", "integer", nullable=False, default=5),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[],
)

AUDIT_LOG_CONFIG_TABLE_DEF = TableDefinition(
    table_name="audit_log_config",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("schema_version", "string", length=32, nullable=False, default="1.0.0"),
        ColumnDefinition("otel_enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("otel_endpoint", "string", length=512, nullable=True),
        ColumnDefinition("otel_protocol", "string", length=16, nullable=False, default="grpc"),
        ColumnDefinition("data_center", "string", length=32, nullable=False, default="N"),
        ColumnDefinition("system_code", "string", length=64, nullable=False, default="-"),
        ColumnDefinition("node", "string", length=128, nullable=True),
        ColumnDefinition("ntp_servers", "json", nullable=False),
        ColumnDefinition(
            "ntp_sync_interval",
            "string",
            length=32,
            nullable=False,
            default="300s",
        ),
        ColumnDefinition("ntp_max_offset_ms", "integer", nullable=False, default=500),
        ColumnDefinition("ntp_failover", "boolean", nullable=False, default=True),
        ColumnDefinition("body", "json", nullable=False),
        ColumnDefinition("source", "string", length=16, nullable=False, default="manager"),
        # 变更号：更新时由数据库自增，config_poll 用来发现这一行变过。
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[],
)

USER_PREFERENCE_TABLE_DEF = TableDefinition(
    table_name="user_preference",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("user_id", "string", length=256, nullable=False),
        ColumnDefinition(
            "preferred_language",
            "string",
            length=16,
            nullable=False,
            default="en",
        ),
        # 扩展袋：语言权威在 preferred_language；extras 预留后续用户习惯字段。
        ColumnDefinition("extras", "json", nullable=True),
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["user_id"], unique=True),
    ],
)
