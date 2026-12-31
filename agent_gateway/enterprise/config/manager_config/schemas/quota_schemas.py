# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""配额 API 请求 Schema。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_gateway.enterprise.team_quota_selection import INT32_MAX

# 与 Manager 侧 INT32 边界对齐：priority 列为 MySQL INT。
# 管理员策略 priority 须 >= 0；超大值落库会触发 MySQL 1264 Out of range，
# 需在 Schema 层提前拦截（issue #200）。
# INT32_MAX 以 enterprise.team_quota_selection 为权威定义（团队配额三参数与 priority
# 共用同一 INT 上界），本模块直接复用，不再各自维护一份常量。
INT32_MIN = -2_147_483_648


class PolicyUpsertRequest(BaseModel):
    """工作区配额策略按 policy_id 全量 upsert。未传的可选字段使用缺省。

    不含 cluster_id：一套 Gateway 对应一个集群。
    """

    model_config = ConfigDict(extra="forbid")

    policy_id: str = Field(min_length=1, max_length=64)
    policy_name: str = Field(min_length=1, max_length=128)
    policy_desc: str | None = Field(default=None, max_length=512)
    match_expr: Any = None
    priority: int = Field(ge=0, le=INT32_MAX)
    # -1=无限制；0=零配额；>0=正常限额
    limit_bytes: int = Field(ge=-1)
    soft_percent: int = Field(ge=0, le=100, default=80)
    hard_percent: int = Field(ge=0, le=100, default=100)
    source: str = Field(default="manual", max_length=32)
    source_order_num: str | None = Field(default=None, max_length=64)
    enabled: bool

    @model_validator(mode="after")
    def _percents(self) -> PolicyUpsertRequest:
        if self.hard_percent <= self.soft_percent:
            raise ValueError("hard_percent must be greater than soft_percent")
        return self

    @model_validator(mode="after")
    def _normalize_name_desc(self) -> PolicyUpsertRequest:
        name = self.policy_name.strip()
        if not name:
            raise ValueError("policy_name is required")
        self.policy_name = name
        desc = (self.policy_desc or "").strip()
        self.policy_desc = desc or None
        return self

    @model_validator(mode="after")
    def _normalize_source(self) -> PolicyUpsertRequest:
        raw = (self.source or "").strip().lower() or "manual"
        if raw != "manual":
            raise ValueError("source must be manual")
        self.source = "manual"
        self.source_order_num = None
        return self


class GrantUpsertRequest(BaseModel):
    """工作区配额授权按 grant_id 全量 upsert。不含 cluster_id。"""

    model_config = ConfigDict(extra="forbid")

    grant_id: str = Field(min_length=1, max_length=64)
    user_id: str = Field(min_length=1, max_length=64)
    group_id: str = Field(default="", max_length=64)
    bot_id: str = Field(min_length=1, max_length=64)
    limit_bytes: int = Field(ge=-1)
    soft_percent: int = Field(ge=0, le=100, default=80)
    hard_percent: int = Field(ge=0, le=100, default=100)
    source_order_num: str = Field(min_length=1, max_length=64)
    enabled: bool

    @model_validator(mode="after")
    def _percents(self) -> GrantUpsertRequest:
        if self.hard_percent <= self.soft_percent:
            raise ValueError("hard_percent must be greater than soft_percent")
        return self

    @model_validator(mode="after")
    def _normalize_ids(self) -> GrantUpsertRequest:
        self.grant_id = self.grant_id.strip()
        self.user_id = self.user_id.strip()
        self.group_id = (self.group_id or "").strip()
        self.bot_id = self.bot_id.strip()
        self.source_order_num = self.source_order_num.strip()
        if not self.grant_id or not self.user_id or not self.bot_id or not self.source_order_num:
            raise ValueError("grant_id, user_id, bot_id and source_order_num are required")
        return self


class TeamQuotaPolicyUpsertRequest(BaseModel):
    """团队配额策略投影。

    ``max_teams_per_user`` / ``max_teammates_per_team`` 取值
    [1, INT32_MAX]（0 不再是「不限制」别名，直接校验拒绝）；
    ``max_teams_per_org`` 取值 [0, INT32_MAX]，0 是旧版「不限制」写法，
    经 ``_normalize_limits`` 归一为 INT32_MAX，落库值域恒为 [1, INT32_MAX]。
    """

    model_config = ConfigDict(extra="ignore")

    policy_id: str = Field(min_length=1, max_length=64)
    policy_name: str = Field(default="team-quota", min_length=1, max_length=128)
    policy_desc: str | None = Field(default=None, max_length=512)
    match_expr: Any = None
    priority: int = Field(default=0, ge=INT32_MIN, le=INT32_MAX)
    max_teams_per_user: int = Field(default=INT32_MAX, ge=1, le=INT32_MAX)
    max_teammates_per_team: int = Field(default=INT32_MAX, ge=1, le=INT32_MAX)
    max_teams_per_org: int = Field(default=INT32_MAX, ge=0, le=INT32_MAX)
    source: str = Field(default="manual", max_length=32)
    enabled: bool = True

    @model_validator(mode="after")
    def _normalize_limits(self) -> "TeamQuotaPolicyUpsertRequest":
        # Write-time normalization (INV-2, D-20261225-1743-team-quota-int32max):
        # X/Y accept [1, INT32_MAX] only (0 is rejected by field validation);
        # legacy Z=0 ("unlimited") is stored as INT32_MAX so every stored row
        # is in [1, INT32_MAX] and readers never see a 0 limit.
        if self.max_teams_per_org == 0:
            self.max_teams_per_org = INT32_MAX
        return self


class TeamSwarmflowConfigPayload(BaseModel):
    """swarmflow 策略载荷（JSON 列），键白名单与取值边界与 jiuwenswarm 侧归一化对齐。"""

    model_config = ConfigDict(extra="forbid")

    allowed: bool = True
    default_enabled: bool = False
    max_workflows: int = Field(default=16, ge=1, le=10_000)
    agents_per_run: int | None = Field(default=None, ge=1, le=10_000)
    max_agents_total: int | None = Field(default=None, ge=1, le=100_000)
    swarmflow_budget: int | None = Field(default=None, ge=1, le=10_000_000)


class TeamSwarmflowPolicyUpsertRequest(BaseModel):
    """团队 swarmflow 策略投影。``match_expr`` 为空表示集群默认。"""

    model_config = ConfigDict(extra="ignore")

    policy_id: str = Field(min_length=1, max_length=64)
    policy_name: str = Field(default="team-swarmflow", min_length=1, max_length=128)
    policy_desc: str | None = Field(default=None, max_length=512)
    match_expr: Any = None
    priority: int = Field(default=0, ge=INT32_MIN, le=INT32_MAX)
    swarmflow: TeamSwarmflowConfigPayload | None = None
    source: str = Field(default="manual", max_length=32)
    enabled: bool = True


class UsageListQuery(BaseModel):
    """本集群用量缓存查询（只读，不访问 Agent）。"""

    user_id: str | None = Field(default=None, max_length=64)
    group_id: str | None = Field(
        default=None,
        max_length=64,
        description="有则过滤；无组织行传空串",
    )
    bot_id: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=20, ge=1, le=100)


class TeamQuotaUserStopRequest(BaseModel):
    """用户级级联停机：保留这些组织，其余组织下该用户的团队都停掉。

    ``keep_group_ids`` 必须显式传入：删除用户时传 ``[]``。缺字段应被 422 拦下，
    避免把"调用方漏传"误当成"用户已无任何组织"而停掉该用户的全部团队。
    """

    model_config = ConfigDict(extra="forbid")

    keep_group_ids: list[str] = Field(
        description="用户当前仍归属的组织；删除用户时显式传空列表 []"
    )
