# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Per-request Agent resource admission, independent of Runtime pool routing.

一期授权分层（#284 U4）：判定在 ``AgentAdmissionAuthorizer.evaluate`` 里完成，返回
``AuthorizationDecision``；``authorize_agent`` 是既有调用点的适配器，把结论映射回原来的
三元组返回值或 ``FatalRouteError``，调用方和异常语义都不变。

``NOT_APPLICABLE`` 把过去都记作 ``return None`` 的四种情况分开：个人版、无方法、方法不在
范围、非聊天方法缺身份。``DENY`` 的 ``legacy`` 是调用点沿用的 (错误消息, 错误码)。

组织归属：企业版用户面的入口把认证得出的组织列表放在信封的 ``channel_context`` 里
（``user_groups``）。带了这个列表的请求，``group_id`` 必须属于其中，否则拒绝；规则与
user-backend 相同。不带列表的请求不做这项核对。
"""
import logging
from datetime import datetime, timezone
from e2a.models import E2AEnvelope

from agent_gateway.extensions.auth.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Authorizer,
    Outcome,
)
from agent_gateway.common.request_identity import USER_GROUPS_METADATA_KEY
from agent_gateway.extensions.auth.identity import IdentityContract, IdentitySource
from agent_gateway.extensions.runtime_management_extension.invoke_ids import (
    routing_triple_from_envelope,
)
from agent_gateway.southbound.control.runtime import (
    AgentAdmissionError,
    FatalRouteError,
)

logger = logging.getLogger(__name__)
_enterprise_absent_logged = False

# 发起/继续 Agent 执行的对话入口：这些会产生新的执行，资源过期后必须拒绝。
CHAT_METHODS = frozenset({
    "chat.send", "chat.resume", "chat.user_answer", "chat.swarmflow_reply",
})

# 只读入口：不产生新执行、不修改会话内容。
# 资源过期、被删或禁用后仍放行——用户对自己历史对话的读取权不随 bot
# 授权消失而消失；会话归属仍由下游 AgentServer 校验。
# 注意：rename/fork/switch 等会改会话状态、且依赖活 Agent 的**不在此列**。
READ_ONLY_METHODS = frozenset({
    "history.get",
    "history.list_turns",
    "session.list",
    "session.get_metadata",
    "session.archived.list",
    "team.history.get",
    "team.snapshot",
})

# 会话打扫：Agent 资源没了或过期后仍允许删除自己的旧会话，避免孤儿会话。
# 不包含 archive/fork/rename——那些仍要求资源可用。
SESSION_CLEANUP_METHODS = frozenset({
    "session.delete",
})

# 按业务前缀划定资源准入范围，未显式分类的方法默认按写操作处理。
_RESOURCE_METHOD_PREFIXES = ("session.", "chat.", "history.", "command.", "team.", "assets.publish.")

AGENT_RESOURCE = "agent"
_DENIED = ("Agent access denied", "FORBIDDEN")
# 聊天入口必须齐全的三个路由身份；matches() 的变量也是这三个键。
_ROUTING_KEYS = ("group_id", "bot_id", "user_id")


def _method_allowed_without_live_agent(method: str) -> bool:
    """资源缺失/禁用/过期时仍可走的入口：只读查看 + 删会话打扫。"""
    return method in READ_ONLY_METHODS or method in SESSION_CLEANUP_METHODS


def _identity_in_scope(matches, row: dict, identity: dict) -> bool:
    try:
        return bool(matches(row.get("match_expr"), identity))
    except (ValueError, TypeError, AttributeError):
        return False


def _enterprise_checkers():
    """Load enterprise admission dependencies; missing modules deny execution.

    Only ModuleNotFoundError is translated here. Other import failures still
    propagate instead of silently disabling admission.
    """
    global _enterprise_absent_logged
    try:
        from agent_gateway.config.enterprise.access import (
            get_enterprise_record_repository,
        )
        from agent_gateway.config.enterprise.expressions import matches
    except ModuleNotFoundError as exc:
        if not _enterprise_absent_logged:
            _enterprise_absent_logged = True
            logger.error(
                "[RuntimeManagement] 企业准入模块缺失，拒绝 Agent 执行: %s",
                exc,
            )
        raise FatalRouteError(
            "Agent admission dependencies are unavailable", code="SERVICE_UNAVAILABLE",
        ) from exc
    return get_enterprise_record_repository, matches


class AgentAdmissionAuthorizer:
    """企业 Runtime 的 Agent 资源准入。每次判定查一次仓储，不做跨请求缓存。"""

    name = "runtime.agent_admission"

    async def evaluate(self, request: AuthorizationRequest) -> AuthorizationDecision:
        # 版本守卫与 pod_rest_map / pod_http_client 同款：企业资源仓储仅在
        # is_enterprise() 时装配（storage_assembly.setup），个人版 runtime 模式
        # 不做企业准入，聊天请求直接放行——不是 ImportError 可判定的场景。
        from agent_gateway.enterprise.edition import is_enterprise

        decision = await self._evaluate(request, is_enterprise())
        self._log(decision, request)
        return decision

    async def _evaluate(
        self, request: AuthorizationRequest, enterprise: bool
    ) -> AuthorizationDecision:
        if not enterprise:
            return AuthorizationDecision.not_applicable("personal_edition")
        method = request.operation
        # E2AEnvelope.method 的协议类型为 str | None；无方法的信封不做资源准入。
        if not method:
            return AuthorizationDecision.not_applicable("method_missing")
        if not method.startswith(_RESOURCE_METHOD_PREFIXES):
            return AuthorizationDecision.not_applicable("method_out_of_scope")
        identity: dict[str, str] = dict(request.scope)
        # 聊天入口必须三身份齐全；非聊天入口可能只有团队/用户上下文，
        # 无完整 bot 路由时保持原行为，由 Agent 校验会话/团队访问权。
        # 业务 params 不用于补齐可信身份，也不据其执行 bot 资源准入。
        # 按三个路由键逐个判断：调用方少传键时与传空值同样处理，不会在取键时抛 KeyError。
        if not all(identity.get(key) for key in _ROUTING_KEYS):
            if method not in CHAT_METHODS:
                return AuthorizationDecision.not_applicable("identity_incomplete")
            return AuthorizationDecision.deny(
                "identity_required", ("Agent routing identity is required", "FORBIDDEN")
            )
        # 组织归属：入口带上了认证得出的组织列表时，路由里的组织必须是其中之一。
        groups = (request.principal.extensions or {}).get("groups") if request.principal else None
        if groups is not None and identity["group_id"] not in groups:
            return AuthorizationDecision.deny("group_not_member", _DENIED)
        try:
            get_enterprise_record_repository, matches = _enterprise_checkers()
        except FatalRouteError as exc:
            return AuthorizationDecision.deny("dependencies_unavailable", (str(exc), exc.code))
        repo = get_enterprise_record_repository("instance_agent_resource")
        if repo is None:
            logger.error(
                "[RuntimeManagement] instance_agent_resource repository unavailable; "
                "Agent admission denied"
            )
            return AuthorizationDecision.deny(
                "repository_unavailable",
                ("Agent admission repository is unavailable", "SERVICE_UNAVAILABLE"),
            )
        # Do not cache admission: revocation and expiry apply to the next request.
        bot_id = identity["bot_id"]
        row = await repo.get(resource_id=bot_id)
        # PostgreSQL 读回 bool，MySQL 布尔编解码器读回 1/0。
        enabled = row.get("enabled") if row is not None else None
        if enabled not in (1, True, "1"):
            # 不存在或被主动禁用：不能再聊/改会话，但允许只读与删会话打扫。
            # 资源行还在时仍校验 match_expr，防止跨用户用别人的 bot_id 偷看或乱删。
            # 资源已删（无行）时无法做 match，放行后由 AgentServer 校验会话归属。
            if not _method_allowed_without_live_agent(method):
                return AuthorizationDecision.deny("agent_disabled_or_missing", _DENIED)
            if row is not None and not _identity_in_scope(matches, row, identity):
                return AuthorizationDecision.deny("rule_not_matched", _DENIED)
            return AuthorizationDecision.allow(
                "method_without_live_agent",
                payload=(identity["group_id"], bot_id, identity["user_id"]),
            )

        expired = False
        try:
            expiry = row.get("expires_at")
            if isinstance(expiry, str):
                expiry = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
            if expiry is not None and expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            expired = expiry is not None and expiry <= datetime.now(timezone.utc)
        except (ValueError, TypeError, AttributeError):
            # 过期时间读不出来时按「不可用」处理，不放行。
            return AuthorizationDecision.deny("expiry_unreadable", _DENIED)

        if not _identity_in_scope(matches, row, identity):
            return AuthorizationDecision.deny("rule_not_matched", _DENIED)

        if expired and not _method_allowed_without_live_agent(method):
            return AuthorizationDecision.deny("expired_write_method", _DENIED)
        return AuthorizationDecision.allow(
            "active", payload=(identity["group_id"], bot_id, identity["user_id"])
        )

    @staticmethod
    def _log(decision: AuthorizationDecision, request: AuthorizationRequest) -> None:
        outcome = decision.outcome.value
        level = logging.DEBUG if outcome in ("allow", "not_applicable") else logging.WARNING
        logger.log(
            level,
            "[RuntimeManagement] agent_admission outcome=%s reason=%s method=%s bot_id=%s",
            outcome,
            decision.reason,
            request.operation,
            request.scope.get("bot_id", ""),
        )


def _authenticated_groups(envelope: E2AEnvelope) -> dict[str, str] | None:
    """入口随信封带来的组织列表；没有、或不是映射时返回 None。"""
    context = getattr(envelope, "channel_context", None)
    if not isinstance(context, dict):
        return None
    groups = context.get(USER_GROUPS_METADATA_KEY)
    return dict(groups) if isinstance(groups, dict) else None


def _request_from_envelope(envelope: E2AEnvelope) -> AuthorizationRequest:
    group_id, bot_id, user_id = routing_triple_from_envelope(envelope)
    method = envelope.method
    groups = _authenticated_groups(envelope)
    # 用户取信封里的路由身份：企业版用户面的入口已经用认证结果得出它。
    return AuthorizationRequest(
        principal=IdentityContract(
            user_id=user_id or None,
            scope={"group_id": group_id, "bot_id": bot_id},
            identity_source=IdentitySource.UPSTREAM_DECLARED if user_id else None,
            extensions={"groups": groups} if groups is not None else {},
        ),
        operation=method or "",
        resource=(AGENT_RESOURCE, bot_id),
        # matches() 的变量就是这三个键，与归一前传给它的 identity 相同。
        scope={"group_id": group_id, "bot_id": bot_id, "user_id": user_id},
    )


async def evaluate_agent_admission(envelope: E2AEnvelope) -> AuthorizationDecision:
    """既有时序的判定入口：按信封构造授权请求，交 ``AgentAdmissionAuthorizer`` 判定。"""
    authorizer: Authorizer = AgentAdmissionAuthorizer()
    return await authorizer.evaluate(_request_from_envelope(envelope))


def legacy_result(decision: AuthorizationDecision) -> tuple[str, str, str] | None:
    """把授权结论映射回 ``authorize_agent`` 原来的返回值或异常。"""
    if decision.outcome is Outcome.ALLOW:
        return decision.payload
    if decision.outcome is Outcome.NOT_APPLICABLE:
        return None
    message, code = decision.legacy or _DENIED
    raise FatalRouteError(message, code=code)


async def authorize_agent(envelope: E2AEnvelope) -> tuple[str, str, str] | None:
    """既有调用点的适配器：委托路由器的两处 ``_authorize(envelope)`` 仍然只拿三元组或异常。"""
    try:
        return legacy_result(await evaluate_agent_admission(envelope))
    except Exception as exc:
        # Only AG-UI needs proof that no dispatch occurred to release a pending run.
        if getattr(envelope, "channel", None) != "ag-ui":
            raise
        if isinstance(exc, FatalRouteError):
            raise AgentAdmissionError(str(exc), code=exc.code) from None
        logger.warning("Agent admission unavailable error=%s", type(exc).__name__)
        raise AgentAdmissionError("Agent admission unavailable", code="SERVICE_UNAVAILABLE") from None


__all__ = [
    "AGENT_RESOURCE",
    "CHAT_METHODS",
    "READ_ONLY_METHODS",
    "SESSION_CLEANUP_METHODS",
    "AgentAdmissionAuthorizer",
    "authorize_agent",
    "evaluate_agent_admission",
    "legacy_result",
    "FatalRouteError",
]
