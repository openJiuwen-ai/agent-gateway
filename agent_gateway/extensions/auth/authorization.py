# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""U4 授权接口：判断主体能否对目标资源执行本次操作。

认证通过、作用域已解析，都不代表操作已获授权。这些结构是 Gateway 内部契约，
不是协议字段，不追加配置，也不直接接受客户端构造。

结果解释：
- ``ALLOW`` 只代表当前检查通过，不跳过后续业务检查。
- ``DENY`` 沿用该入口原有的拒绝行为；``legacy`` 是调用点沿用的 (错误消息, 错误码)。
- ``NOT_APPLICABLE`` 表示当前检查未覆盖，回到原业务路径并保留其检查，不等于放行。
- ``ERROR`` 沿用原有依赖故障语义，不转换成放行，也不一律改成 403。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping, Protocol

from agent_gateway.extensions.auth.identity import IdentityContract


class Outcome(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    NOT_APPLICABLE = "not_applicable"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """一次授权请求：主体、操作、资源和作用域都由服务端入口选定。

    客户端可以指定 ``job_id`` 这类目标，但不能用业务参数替换已绑定的主体。
    """

    principal: IdentityContract | None = None
    operation: str = ""  # 服务端已分发的方法，如 chat.send / cron.job.update
    resource: tuple[str, str] = ("", "")  # (类型, 目标标识)，如 ("agent", bot_id)
    scope: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AuthorizationDecision:
    """授权结论。``payload`` 承载领域自己的结果（已检查的三元组、任务记录）。"""

    outcome: Outcome
    reason: str = ""  # 稳定的内部原因；对外状态由原调用点映射
    legacy: tuple[str, str] | None = None  # 沿用的 (错误消息, 错误码)
    payload: Any = None

    @classmethod
    def allow(cls, reason: str = "", payload: Any = None) -> AuthorizationDecision:
        return cls(outcome=Outcome.ALLOW, reason=reason, payload=payload)

    @classmethod
    def deny(
        cls, reason: str, legacy: tuple[str, str] | None = None
    ) -> AuthorizationDecision:
        return cls(outcome=Outcome.DENY, reason=reason, legacy=legacy)

    @classmethod
    def not_applicable(cls, reason: str) -> AuthorizationDecision:
        return cls(outcome=Outcome.NOT_APPLICABLE, reason=reason)

    @classmethod
    def error(
        cls, reason: str, legacy: tuple[str, str] | None = None
    ) -> AuthorizationDecision:
        return cls(outcome=Outcome.ERROR, reason=reason, legacy=legacy)

    @property
    def allowed(self) -> bool:
        return self.outcome is Outcome.ALLOW


class Authorizer(Protocol):
    """授权适配器：复用原检查的查询与判定，不为统一接口再查一次库。"""

    name: str

    async def evaluate(self, request: AuthorizationRequest) -> AuthorizationDecision: ...
