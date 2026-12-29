# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class LoggingConfigUpsertRequest(BaseModel):
    """对齐 logging_config：``level`` NOT NULL；其余 level 列可空。"""

    level: str = Field(default="INFO", min_length=1, max_length=16)
    console_level: str | None = Field(default=None, max_length=16)
    gateway: str | None = Field(default=None, max_length=16)
    channel: str | None = Field(default=None, max_length=16)
    agent_server: str | None = Field(default=None, max_length=16)
    full: str | None = Field(default=None, max_length=16)
    # openjiuwen core 根级别。省略则不改库内值；不参与 Gateway 文件日志热更新。
    harness: str | None = Field(default=None, max_length=16)


class ClusterIdentityUpsertRequest(BaseModel):
    """对齐 cluster_identity：一库一行，字段来自管理面 instance_info。"""

    cluster_id: str = Field(..., min_length=1, max_length=64)
    cluster_name: str = Field(default="", max_length=128)
    namespace: str = Field(default="default", max_length=64)
    # 未传则不改库内 data；显式 null 清空。
    data: dict[str, Any] | None = Field(default=None)


class CronPolicyUpsertRequest(BaseModel):
    """对齐 cron_policy：界面同时运行中的定时任务上限。0 表示不能再从界面启用。"""

    max_jobs_per_user: int = Field(..., ge=0)


class ModelResponseLanguageDefaultUpsertRequest(BaseModel):
    """集群默认模型回复语言：写入 Gateway ``__default__`` 行。"""

    model_response_language: Literal["auto", "zh", "en"] = Field(...)


class UserPreferenceDefaultUpsertRequest(BaseModel):
    """集群默认语言：写入 Gateway ``user_preference`` 的 ``__default__`` 行。"""

    preferred_language: Literal["zh", "en"] = Field(...)
    # 未传=不覆盖库内 extras；显式 null=清空；对象=覆盖（exclude_unset 区分）。
    extras: dict[str, Any] | None = Field(default=None)


class TaskMemoryUpsertRequest(BaseModel):
    """对齐 task_memory_config：仅 ``enabled`` NOT NULL；模型/密钥等列可空。"""

    enabled: bool = Field(default=False)
    llm_model: str | None = Field(default=None, max_length=256)
    embedding_model: str | None = Field(default=None, max_length=256)
    api_key: str | None = Field(default=None, max_length=512)
    api_base: str | None = Field(default=None, max_length=1024)
    retrieval_algo: str | None = Field(default=None, max_length=64)
    summary_algo: str | None = Field(default=None, max_length=64)


class MemoryConfigUpsertRequest(BaseModel):
    """对齐 memory_config upsert：接口要求 body；落库 body 可空由服务层处理。"""

    body: dict[str, Any] = Field(
        ...,
        description=(
            "memory 段配置，结构与 config.yaml::memory 一致"
            "（mode/engine/forbidden_memory_definition/external）"
        ),
    )


class ContentMaskingRule(BaseModel):
    """网页出站脱敏规则：与个人版 ``sensitive_mask.rules`` 同构。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    title: str = Field(..., min_length=1, max_length=64)
    pattern: str = Field(..., min_length=1, max_length=256)


class ContentMaskingConfigUpsertRequest(BaseModel):
    """整段内容脱敏配置（单文档）；PUT 即全量替换，DELETE 回退 config.yaml。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    enabled: bool
    rules: list[ContentMaskingRule] = Field(..., max_length=32)


class LogMaskingRuleCreateRequest(BaseModel):
    """创建日志脱敏规则（对齐 log_masking_rule / Manager ``LogMaskingRuleCreateBody``）。"""

    model_config = ConfigDict(str_strip_whitespace=True)

    rule_id: str = Field(..., min_length=1, max_length=64)
    rule_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    pattern: str = Field(..., min_length=1, max_length=512)
    # 可省略/null：服务层 normalize_replacement → 默认 ******
    replacement: str | None = Field(default=None, max_length=64)
    priority: int = 0
    with_fingerprint: bool = False
    source: Literal["builtin", "custom"] = Field(default="custom")
    enabled: bool = True
    data: dict[str, Any] | None = None


class LogMaskingRuleReplaceRequest(BaseModel):
    """全量替换本集群日志脱敏规则。"""

    rules: list[LogMaskingRuleCreateRequest] = Field(..., max_length=256)


class LogMaskingRuleUpdateRequest(BaseModel):
    """PATCH：未传=不更新；NOT NULL 列用 ``T = Field(default=None)`` 拒绝显式 null。"""

    model_config = ConfigDict(str_strip_whitespace=True)

    rule_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    pattern: str = Field(default=None, min_length=1, max_length=512)
    # 可省略；显式 null 仍交给 normalize_replacement 回落到默认值
    replacement: str | None = Field(default=None, max_length=64)
    priority: int = Field(default=None)
    with_fingerprint: bool = Field(default=None)
    source: Literal["builtin", "custom"] = Field(default=None)
    enabled: bool = Field(default=None)
    data: dict[str, Any] | None = None


class InstanceDataLifecycleRequest(BaseModel):
    """实例数据生命周期（默认 purge）。

    ``op=purge`` 会清空本 Gateway 库内全部实例级数据（不可逆；每网关独立 DB）。
    """

    op: str = Field(default="purge", max_length=32)


class AuditLogUpsertRequest(BaseModel):
    """对齐 Manager push：扁平列 + 权威 ``body``（§5.2）。"""

    model_config = ConfigDict(extra="ignore")

    schema_version: str | None = Field(default=None, max_length=32)
    otel_enabled: bool | None = None
    otel_endpoint: str | None = Field(default=None, max_length=512)
    otel_protocol: str | None = Field(default=None, max_length=16)
    data_center: str | None = Field(default=None, max_length=32)
    system_code: str | None = Field(default=None, max_length=64)
    node: str | None = Field(default=None, max_length=128)
    ntp_servers: list[Any] | None = None
    ntp_sync_interval: str | None = Field(default=None, max_length=32)
    ntp_max_offset_ms: int | None = None
    ntp_failover: bool | None = None
    body: dict[str, Any] = Field(..., description="完整可下发 audit-log payload")
    source: str | None = Field(default="manager", max_length=16)
    revision: int | None = Field(default=1)
