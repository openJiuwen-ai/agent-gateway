# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""模板表：model_template、embedding_template、extension_config_template、
skill_prebuilt_template、expert_package_template、mcp_template、permissions_template、
execution_guard_template、advanced_config_template、a2ui_template、
recommendation_template（与企业级数据模型对齐）。
"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
    with_reserve_columns,
)

MODEL_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="model_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("model_type", "json", nullable=False),
        ColumnDefinition("model_tags", "json", nullable=True),
        ColumnDefinition("api_base", "string", length=512, nullable=False),
        ColumnDefinition("api_key", "string", length=4096, nullable=False),
        ColumnDefinition("model_id", "string", length=128, nullable=False),
        ColumnDefinition("model_provider", "string", length=64, nullable=False),
        ColumnDefinition("parameters", "json", nullable=True),
        ColumnDefinition("timeout", "integer", nullable=False, default=60),
        ColumnDefinition("retry_count", "integer", nullable=False, default=3),
        ColumnDefinition("verify_ssl", "boolean", nullable=False, default=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

EMBEDDING_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="embedding_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("embed_tags", "json", nullable=True),
        ColumnDefinition("api_base", "string", length=512, nullable=False),
        ColumnDefinition("api_key", "string", length=4096, nullable=False),
        ColumnDefinition("model_id", "string", length=128, nullable=False),
        ColumnDefinition("model_provider", "string", length=64, nullable=False),
        ColumnDefinition("parameters", "json", nullable=True),
        ColumnDefinition("client_config", "json", nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

EXTENSION_CONFIG_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="extension_config_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("component", "string", length=32, nullable=False),
        ColumnDefinition("hook_type", "string", length=32, nullable=False),
        ColumnDefinition("hook_config", "json", nullable=False),
        ColumnDefinition("custom_config", "json", nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

SKILL_PREBUILT_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="skill_prebuilt_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("skill_id", "string", length=512, nullable=False),
        ColumnDefinition("package_url", "string", length=2048, nullable=True),
        ColumnDefinition("source_id", "string", length=64, nullable=True),
        ColumnDefinition("version_id", "string", length=128, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

EXPERT_PACKAGE_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="expert_package_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("packages", "json", nullable=False),
        # Swarmflow 企业策略（企业最小接入设计方案 §4.2）：JSON 对象。
        # 缺省/null 表示未配置，运行时沿用引擎默认。键：allowed / default_enabled /
        # max_workflows / agents_per_run / max_agents_total / swarmflow_budget。
        ColumnDefinition("swarmflow", "json", nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

MCP_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="mcp_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("mcp_entry", "json", nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)


SOURCE_CONFIG_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="source_config_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("kind", "string", length=32, nullable=False),
        ColumnDefinition("source_entry", "json", nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
        IndexDefinition(["kind"]),
    ],
)


PERMISSIONS_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="permissions_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("body", "json", nullable=False),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

EXECUTION_GUARD_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="execution_guard_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("body", "json", nullable=False),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

# 高级配置模板：四布尔列 + data 预留；经 agent_template.template_ref.advanced_config 引用。
ADVANCED_CONFIG_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="advanced_config_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition(
            "progressive_tool_enabled",
            "boolean",
            nullable=False,
            default=True,
        ),
        ColumnDefinition(
            "progressive_tool_optimize",
            "boolean",
            nullable=False,
            default=False,
        ),
        ColumnDefinition("a4p_enabled", "boolean", nullable=False, default=False),
        ColumnDefinition(
            "enable_kv_cache_affinity",
            "boolean",
            nullable=False,
            default=False,
        ),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

# 推荐模板：经 agent_template.template_ref.recommendation 引用。
# enabled 表示这份配方是否启用；topic_enabled / prompt_enabled 对应运行时推荐开关。
RECOMMENDATION_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="recommendation_template",
    columns=[
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("topic_enabled", "boolean", nullable=False, default=False),
        ColumnDefinition("prompt_enabled", "boolean", nullable=False, default=True),
        ColumnDefinition(
            "model",
            "string",
            length=128,
            nullable=False,
            default="",
        ),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ],
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

# A2UI 模板：经 agent_template.template_ref.a2ui 引用。
# enabled 表示这份配方是否启用；a2ui_enabled 才对应 config.yaml 的 a2ui.enabled。
# 两者分开，避免「关掉界面开关」把整行从槽位查询里滤掉。
A2UI_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="a2ui_template",
    columns=[
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("a2ui_enabled", "boolean", nullable=False, default=False),
        ColumnDefinition(
            "protocol_version",
            "string",
            length=16,
            nullable=False,
            default="0.8",
        ),
        ColumnDefinition(
            "stream_validation_enabled",
            "boolean",
            nullable=False,
            default=True,
        ),
        ColumnDefinition(
            "dev_smoke_tools_enabled",
            "boolean",
            nullable=False,
            default=False,
        ),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ],
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

AGENT_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="agent_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("agent_tags", "json", nullable=True),
        ColumnDefinition("template_ref", "json", nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

A2A_OUTBOUND_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="a2a_outbound_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("a2a_tags", "json", nullable=True),
        ColumnDefinition("source_url", "string", length=2048, nullable=False),
        ColumnDefinition("card_path", "string", length=512, nullable=False),
        ColumnDefinition("agent_card", "json", nullable=False),
        ColumnDefinition("card_fingerprint", "string", length=128, nullable=False),
        ColumnDefinition("card_revision", "integer", nullable=False),
        ColumnDefinition("selected_interface", "json", nullable=False),
        ColumnDefinition("credential_ref", "string", length=512, nullable=True),
        ColumnDefinition("connect_timeout_seconds", "float", nullable=False),
        ColumnDefinition("sync_wait_seconds", "float", nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[IndexDefinition(["template_id"], unique=True)],
)

A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="a2a_access_policy_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("policy_id", "string", length=100, nullable=False),
        ColumnDefinition("policy_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("mode", "string", length=16, nullable=False),
        ColumnDefinition("member_template_ids", "json", nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("revision", "integer", nullable=False),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[IndexDefinition(["policy_id"], unique=True)],
)

# React 运行策略模板：react 配置整段存 data JSON（不再拆列）。
REACT_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="react_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[IndexDefinition(["template_id"], unique=True)],
)
