# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版默认 service_id / agent_id / workspace_key 拼接（与旧 RuntimeManagement 路由策略一致）。"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# 最终 ID 的形态：32 位十六进制（仅用于信封显式提供的顶层字段）。
_FINAL_ID_PATTERN = re.compile(r"^[0-9a-fA-F]{32}$")


def is_final_invoke_id(value: str) -> bool:
    """``value`` 是否已经是最终 ID（32 位 hex），不再需要哈希。"""
    return bool(_FINAL_ID_PATTERN.match(str(value or "").strip()))


def _default_invoke_ids(group_id: str, bot_id: str, user_id: str) -> tuple[str, str]:
    """企业策略未配置 service_id/agent_id 时的默认拼接。

    无分隔符拼接与旧 RuntimeManagement 路由策略逐字一致（parity 是本仓
    拆分原则）：已知 (group=a, bot=bc) 与 (group=ab, bot=c) 会拼出相同
    service_id——改用分隔符会变更 MD5 后的存量逻辑 ID、老 Agent 工作区
    失联，故保留现状；新部署请在企业策略里显式配置 service_id/agent_id。
    """
    default_service_id = f"{group_id}{bot_id}"
    default_agent_id = f"{group_id}{bot_id}{user_id}"
    # 每请求都走这里：租户三元组与逻辑 ID 属高频调试信息，INFO 级噪声过大。
    logger.debug(
        "user_id=%s, group_id=%s, bot_id=%s, default_service_id=%s, default_agent_id=%s",
        user_id,
        group_id,
        bot_id,
        default_service_id,
        default_agent_id,
    )
    return default_service_id, default_agent_id


def _default_workspace_key(group_id: str, bot_id: str, user_id: str) -> str:
    """未配置 workspace_key 时默认 ``{group}{bot}{user}``。

    与 :func:`_default_invoke_ids` 同样无分隔符（碰撞风险与兼容约束见彼处
    注释）；仅 strip 边缘空白，不重排。
    """
    return f"{group_id}{bot_id}{user_id}".strip()


def _md5_invoke_id(value: str, *, explicit: bool = True) -> str:
    """逻辑 ID → MD5 32 位 hex；已经是最终 ID 的原样返回。

    幂等是关键：``apply_invoke_ids_to_envelope`` 可能对同一信封执行多次
    （重试、重放、多跳转发），若无条件哈希，第二次就会把上一次的结果
    再哈希一遍，租户/工作区命名空间静默错位且不可逆。
    """
    text = str(value or "").strip()
    if explicit and is_final_invoke_id(text):
        return text
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def coalesce_invoke_ids(
    *,
    group_id: str = "",
    bot_id: str = "",
    user_id: str = "",
    service_id: str | None = None,
    agent_id: str | None = None,
    workspace_key: str | None = None,
) -> tuple[str, str, str]:
    """已有非空 id 原样保留；缺失时用路由三元组拼默认逻辑字符串（尚未 MD5）。

    ``agent_id`` 只认信封顶层，不再从 ``agent_ref`` 推导，故此处只需空串判断。
    入参格式由调用方保证，本函数不做 strip / 类型规整。
    """
    if group_id and bot_id and user_id:
        if not service_id or not agent_id:
            default_service_id, default_agent_id = _default_invoke_ids(
                group_id, bot_id, user_id
            )
            if not service_id:
                service_id = default_service_id
            if not agent_id:
                agent_id = default_agent_id
        if not workspace_key:
            workspace_key = _default_workspace_key(group_id, bot_id, user_id)
    else:
        logger.warning(
            "[invoke_ids] routing triple incomplete (group=%r bot=%r user=%r): "
            "falling back to shared default ids — requests without identity will "
            "share the same default workspace on the Agent side",
            group_id,
            bot_id,
            user_id,
        )

    return (
        service_id or "default_service_id",
        agent_id or "default_agent_id",
        workspace_key or "default_workspace_key",
    )


def _nonempty_id(value: Any) -> str | None:
    """空串、纯空白不当成显式身份。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def promote_params_invoke_ids(envelope: Any) -> None:
    """把 HTTP 请求体里的 service_id / agent_id 升到信封顶层。

    聊天接口把这两个字段留在 ``params``。身份派生只读信封顶层，顶层空着就会
    退回 ``group+bot`` / ``group+bot+user``。已有非空顶层不覆盖，因此第二次
    处理已经哈希过的信封时不会被 params 里的明文再次改写。
    ``workspace_key`` 不从 params 提升，两边都按默认规则算工作区。
    """
    params = getattr(envelope, "params", None)
    if not isinstance(params, dict):
        return
    for key in ("service_id", "agent_id"):
        if _nonempty_id(getattr(envelope, key, None)):
            continue
        explicit = _nonempty_id(params.get(key))
        if explicit:
            setattr(envelope, key, explicit)


def routing_triple_from_envelope(envelope: Any) -> tuple[str, str, str]:
    """只从权威源取 ``(group_id, bot_id, user_id)``。

    权威：``channel_context`` 上的顶层 ``user_id`` + ``routing``（见
    :func:`web_routing_identity`）；``envelope.user_id`` 为同字段协议镜像。
    """
    from agent_gateway.common.request_identity import web_routing_identity

    ctx = (
        envelope.channel_context
        if isinstance(getattr(envelope, "channel_context", None), dict)
        else None
    )
    identity = web_routing_identity(ctx)
    group_id = str(identity.get("group_id") or "").strip()
    bot_id = str(identity.get("bot_id") or "").strip()
    user_id = str(
        identity.get("user_id") or getattr(envelope, "user_id", None) or ""
    ).strip()
    return group_id, bot_id, user_id


def apply_invoke_ids_to_envelope(envelope: Any) -> Any:
    """补齐并 MD5 化信封顶层 ``service_id`` / ``agent_id`` / ``workspace_key``。

    非空顶层字段优先；空串视为未配置，改用权威 routing 三元组拼默认值。
    HTTP ``params`` 里的显式 ``service_id`` / ``agent_id`` 先升到顶层再参与派生。
    """
    promote_params_invoke_ids(envelope)
    group_id, bot_id, user_id = routing_triple_from_envelope(envelope)

    service_id, agent_id, workspace_key = coalesce_invoke_ids(
        group_id=group_id,
        bot_id=bot_id,
        user_id=user_id,
        service_id=getattr(envelope, "service_id", None),
        agent_id=getattr(envelope, "agent_id", None),
        workspace_key=getattr(envelope, "workspace_key", None),
    )
    hashed_service_id = _md5_invoke_id(service_id, explicit=bool(getattr(envelope, "service_id", None)))
    hashed_agent_id = _md5_invoke_id(agent_id, explicit=bool(getattr(envelope, "agent_id", None)))
    hashed_workspace_key = _md5_invoke_id(workspace_key, explicit=bool(getattr(envelope, "workspace_key", None)))

    logger.debug(
        "[invoke_ids] envelope tenant ids: "
        "group=%s bot=%s user=%s logical=(%s,%s,%s) hashed=(%s,%s,%s)",
        group_id,
        bot_id,
        user_id,
        service_id,
        agent_id,
        workspace_key,
        hashed_service_id,
        hashed_agent_id,
        hashed_workspace_key,
    )

    envelope.service_id = hashed_service_id
    envelope.agent_id = hashed_agent_id
    envelope.workspace_key = hashed_workspace_key
    return envelope
