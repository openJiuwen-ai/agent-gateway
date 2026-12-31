# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""企业版 Gateway 本地库表初始化。

表结构演进冻结：禁止改已有列/索引/约束，不提供版本升级兼容迁移；
后续只允许启用 ``reserve*`` 或新增整表（含 Team 库表同策）。

文档同步（强制）：启用预留字段、新增表或改本包 ``TableDefinition`` / 本文件时，
必须同步更新 **agent-runtime** 仓权威文档
``docs/jiuwenswarm-ee/zh/开发文档/设计文档/企业版数据库表结构.md``
（版本记录 + 对应表字段表「使用说明」；``reserve*`` 未启用写「未使用」）。
"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.db.table_def import TableDefinition
from openjiuwen_runtime.foundation.log import get_logger

from .a2a_models import (
    A2A_OUTBOUND_DISPATCH_TABLE_DEF,
    A2A_OUTBOUND_RUNTIME_STATE_TABLE_DEF,
    A2A_OUTBOUND_USER_STATE_TABLE_DEF,
)
from .a4p_cron_intent_token_models import A4P_CRON_INTENT_TOKEN_TABLE_DEF
from .ag_ui_models import AG_UI_TABLE_DEFINITIONS
from .application_config_models import (
    AUDIT_LOG_CONFIG_TABLE_DEF,
    CHANNEL_CONFIG_TABLE_DEF,
    CLUSTER_IDENTITY_TABLE_DEF,
    CONTENT_MASKING_CONFIG_TABLE_DEF,
    CRON_POLICY_TABLE_DEF,
    LOG_MASKING_RULE_TABLE_DEF,
    LOGGING_CONFIG_TABLE_DEF,
    MEMORY_CONFIG_TABLE_DEF,
    TASK_MEMORY_CONFIG_TABLE_DEF,
    USER_PREFERENCE_TABLE_DEF,
    MODEL_RESPONSE_LANGUAGE_TABLE_DEF,
)
from .cron_job_models import CRON_JOB_TABLE_DEF
from .instance_resource_models import INSTANCE_AGENT_RESOURCE_TABLE_DEF
from .key_models import (
    GATEWAY_ENC_KEYPAIR_TABLE_DEF,
    GATEWAY_SIGN_KEYPAIR_TABLE_DEF,
    MANAGER_SIGN_PUBKEY_TABLE_DEF,
)
from .quota_models import QUOTA_TABLE_DEFINITIONS
from .session_map_models import SESSION_MAP_TABLE_DEF
from .template_models import (
    A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF,
    A2A_OUTBOUND_TEMPLATE_TABLE_DEF,
    ADVANCED_CONFIG_TEMPLATE_TABLE_DEF,
    A2UI_TEMPLATE_TABLE_DEF,
    AGENT_TEMPLATE_TABLE_DEF,
    EMBEDDING_TEMPLATE_TABLE_DEF,
    EXTENSION_CONFIG_TEMPLATE_TABLE_DEF,
    MCP_TEMPLATE_TABLE_DEF,
    SOURCE_CONFIG_TEMPLATE_TABLE_DEF,
    MODEL_TEMPLATE_TABLE_DEF,
    PERMISSIONS_TEMPLATE_TABLE_DEF,
    EXECUTION_GUARD_TEMPLATE_TABLE_DEF,
    RECOMMENDATION_TEMPLATE_TABLE_DEF,
    REACT_TEMPLATE_TABLE_DEF,
    SKILL_PREBUILT_TEMPLATE_TABLE_DEF,
    EXPERT_PACKAGE_TEMPLATE_TABLE_DEF,
)

# Team control and quota tables are created by TeamStoreActor.start().
# Initializing them here as well takes a metadata lock while a chat
# pre-reserve transaction is open on the same tables.
ALL_TABLE_DEFINITIONS: tuple[TableDefinition, ...] = (
    GATEWAY_ENC_KEYPAIR_TABLE_DEF,
    GATEWAY_SIGN_KEYPAIR_TABLE_DEF,
    MANAGER_SIGN_PUBKEY_TABLE_DEF,
    MODEL_TEMPLATE_TABLE_DEF,
    EMBEDDING_TEMPLATE_TABLE_DEF,
    EXTENSION_CONFIG_TEMPLATE_TABLE_DEF,
    SKILL_PREBUILT_TEMPLATE_TABLE_DEF,
    EXPERT_PACKAGE_TEMPLATE_TABLE_DEF,
    MCP_TEMPLATE_TABLE_DEF,
    SOURCE_CONFIG_TEMPLATE_TABLE_DEF,
    PERMISSIONS_TEMPLATE_TABLE_DEF,
    EXECUTION_GUARD_TEMPLATE_TABLE_DEF,
    ADVANCED_CONFIG_TEMPLATE_TABLE_DEF,
    A2UI_TEMPLATE_TABLE_DEF,
    RECOMMENDATION_TEMPLATE_TABLE_DEF,
    REACT_TEMPLATE_TABLE_DEF,
    AGENT_TEMPLATE_TABLE_DEF,
    A2A_OUTBOUND_TEMPLATE_TABLE_DEF,
    A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF,
    A2A_OUTBOUND_USER_STATE_TABLE_DEF,
    A2A_OUTBOUND_RUNTIME_STATE_TABLE_DEF,
    A2A_OUTBOUND_DISPATCH_TABLE_DEF,
    INSTANCE_AGENT_RESOURCE_TABLE_DEF,
    CHANNEL_CONFIG_TABLE_DEF,
    LOG_MASKING_RULE_TABLE_DEF,
    LOGGING_CONFIG_TABLE_DEF,
    CONTENT_MASKING_CONFIG_TABLE_DEF,
    TASK_MEMORY_CONFIG_TABLE_DEF,
    MEMORY_CONFIG_TABLE_DEF,
    AUDIT_LOG_CONFIG_TABLE_DEF,
    USER_PREFERENCE_TABLE_DEF,
    MODEL_RESPONSE_LANGUAGE_TABLE_DEF,
    CLUSTER_IDENTITY_TABLE_DEF,
    CRON_POLICY_TABLE_DEF,
    *QUOTA_TABLE_DEFINITIONS,
    CRON_JOB_TABLE_DEF,
    A4P_CRON_INTENT_TOKEN_TABLE_DEF,
    SESSION_MAP_TABLE_DEF,
    *AG_UI_TABLE_DEFINITIONS,
)

logger = get_logger(__name__)


async def init_all_tables(handler: DBHandler) -> None:
    """对已连接的 ``handler`` 依次 ``init_table``，幂等（表已存在则跳过创建逻辑）。"""
    for table_def in ALL_TABLE_DEFINITIONS:
        await handler.init_table(table_def)
    from .quota_grant_migrate import migrate_approval_policies_to_grants

    try:
        await migrate_approval_policies_to_grants(handler)
    except Exception:
        logger.warning(
            "workspace quota grant migration failed after table init; continuing",
            exc_info=True,
        )
