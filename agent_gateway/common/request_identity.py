# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Transport-level Web request identity helpers.

分层约定（企业版与个人版共用同一结构，按字段必填性区分）：

1. **Wire**（浏览器 → Gateway，非权威）
   - WS query：``user_id`` / ``group_id`` / ``bot_id`` / ``gateway_id``
   - HTTP 头：``X-User-Id`` / ``X-Group-Id`` / ``X-Bot-Id`` / ``X-Gateway-Id``

2. **进站后权威落点**

   - ``metadata["user_id"]``（顶层）—— 谁在说话；并镜像到
     ``Message.user_id`` / ``E2AEnvelope.user_id``
   - ``metadata["routing"] = {group_id, bot_id, gateway_id}``—— 路由维
     （E2A 上对应 ``channel_context.routing``）
   - ``metadata["agent_identity"] = {agent_name, agent_id, runtime_template_id,
     agent_template_id}``—— 平台展示身份（无业务路由含义，仅用于工作区落盘），
     仅企业版入口采信并透传，个人版不写入；其中 ``agent_template_id`` 同时由
     技能上传门禁回查 Manager 校验

   Gateway 入口统一经 :func:`build_message_metadata` 写一次；下游用
   :func:`web_routing_identity` 一次读全（含顶层 ``user_id``）。展示身份由
   :func:`normalize_agent_identity` 归一后随同一次投影写入，AgentServer 用
   :func:`read_agent_identity` 读取。

3. **不要**：把身份写入业务 ``params``；不要把 ``group_id``/``bot_id``/``gateway_id``
   摊到 metadata 顶层；不要把 ``user_id`` 放进 ``routing``。

4. **入口来源与必填性（声明，不收紧）**
   - Web WS：握手 ``verified_user_id`` > query ``user_id`` > ``X-User-Id``；
     group/bot/gateway 取 query；企业缺 ``bot_id`` 只告警。
   - 企业 HTTP：门禁 ``trust_client_identity_headers`` 通过后的头；未通过时身份为空。
   - TUI：握手缓存 + 头，不经信任开关（已知差异，见 ``protocol_runtime``）。
   - ACP：无主体身份，``metadata`` 只有 ``acp``（当前契约，不得补空身份键）。
   ``auth_session`` 只用于凭据检索：``X-Auth-Session`` 头 > cookie
   ``jiuwenswarm_auth`` > WS query ``auth_session``。它是客户端携带的凭据定位符，
   不参与身份推导。HTTP 入口只在门禁给出主体身份时才采信（主体为空按缺失处理，
   写空串），避免匿名请求凭一个泄露的会话 id 就能让 Gateway 用别人的模型凭据
   发起调用；WS 沿用握手既有口径。

实现已收口到 ``e2a.identity``（gateway 与 AgentServer 共用的
唯一来源）；本模块只 re-export 并保留 gateway 本地 handler 的
``merge_routing_into_params`` 适配。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from e2a.identity import (
    ROUTING_METADATA_KEY,
    USER_ID_FIELD,
    WEB_IDENTITY_FIELDS,
    WEB_ROUTING_ID_FIELDS,
    apply_routing_metadata,
    normalize_routing_identity,
    web_routing_identity,
)

AGENT_IDENTITY_METADATA_KEY = "agent_identity"
AUTH_SESSION_METADATA_KEY = "auth_session"
#: 登录会话的 cookie 名；与 ``/api/v1/auth/*`` 的会话 cookie 同一来源。
AUTH_SESSION_COOKIE = "jiuwenswarm_auth"
# 认证得出的组织列表在 metadata 里的键名（E2A 上对应 ``channel_context`` 的同名键）。
# 企业版用户面的入口写入，Agent 准入读取并核对 ``group_id`` 是否属于其中。
# 值由 Gateway 按认证结果写入，不采信客户端提供的同名键。
USER_GROUPS_METADATA_KEY = "user_groups"

logger = logging.getLogger(__name__)
# 平台展示身份（由 Manager 计算），只在 metadata.agent_identity 内成组出现。
# 其中 agent_template_id 亦供技能上传门禁使用。
AGENT_IDENTITY_FIELDS = (
    "agent_name",
    "agent_id",
    "runtime_template_id",
    "agent_template_id",
)


def _identity_value(value: Any) -> str | None:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _pick_field(mapping: Mapping[str, Any], field: str) -> str | None:
    return _identity_value(mapping.get(field))


def normalize_agent_identity(
    *sources: Mapping[str, Any] | None,
) -> dict[str, str]:
    """从若干 mapping 归一化平台展示身份（先出现的非空值为准）。

    与路由身份不同，这里没有必填项：旧 Manager 可能只返回 ``agent_name``。
    是否足以落盘由调用方按 ``agent_name`` + ``agent_id`` 判断；整体缺失时
    返回空 dict，由上传门禁按“无法确认”处理。
    """
    identity: dict[str, str] = {}
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for field in AGENT_IDENTITY_FIELDS:
            if field in identity:
                continue
            value = _pick_field(source, field)
            if value:
                identity[field] = value
    return identity


def normalize_agent_identity_query(
    query: Mapping[str, Any] | None,
) -> dict[str, str]:
    """归一化 WS 握手 query 中的展示身份。

    Query 的展示 id 键是 ``agent_identity_id``，避免与路由层的 ``agent_id``
    （模式内 Agent id）冲突；这里映射回统一的 ``agent_id`` 字段。
    """
    if not isinstance(query, Mapping):
        return {}
    return normalize_agent_identity(
        {
            "agent_name": query.get("agent_name"),
            "agent_id": query.get("agent_identity_id"),
            "runtime_template_id": query.get("runtime_template_id"),
            "agent_template_id": query.get("agent_template_id"),
        }
    )


def apply_agent_identity_metadata(
    metadata: Mapping[str, Any] | None,
    identity: Mapping[str, str] | None,
) -> dict[str, Any]:
    """把平台展示身份写入 ``metadata.agent_identity``（空身份则移除）。"""
    meta = dict(metadata or {})
    cleaned = normalize_agent_identity(identity)
    if cleaned:
        meta[AGENT_IDENTITY_METADATA_KEY] = cleaned
    else:
        meta.pop(AGENT_IDENTITY_METADATA_KEY, None)
    return meta


def build_message_metadata(
    *,
    user_id: str | None = None,
    routing: Mapping[str, Any] | None = None,
    agent_identity: Mapping[str, Any] | None = None,
    auth_session: str | None = None,
    include_user_id: bool = False,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """身份 → ``Message.metadata`` 的唯一投影出口（纯函数）。

    输入必须是**已判定**的身份事实：本函数不读 ws、不读配置、不做信任判断。
    ``routing`` 可同时携带 ``user_id`` 与路由维度，与
    :func:`normalize_routing_identity` 同源；``user_id`` 参数只在该映射缺失时补位。
    ``extra`` 放入口专属键（``query`` / ``method`` / ``ws_id`` / ``transport`` /
    ``cwd`` / ``project_dir`` / ``git_branch`` / ``client_timeout_ms`` / ``acp``）。

    ``auth_session`` 为 ``None`` 表示该入口没有登录会话语义（如 ACP），此时不写键；
    传空串则按 WS 既有行为保留 ``auth_session=""``。

    无身份输入保持原形状：不补空的 ``user_id`` / ``routing`` / ``agent_identity``。
    Web WS 例外：历史基线固定带顶层 ``user_id`` 键（无主体时为 ``None``），
    由 ``include_user_id=True`` 保留；其他入口不得开启。
    """
    identity = normalize_routing_identity(routing)
    if not identity.get(USER_ID_FIELD):
        explicit_user_id = _identity_value(user_id)
        if explicit_user_id:
            identity[USER_ID_FIELD] = explicit_user_id
    meta = apply_routing_metadata(dict(extra or {}), identity)
    if include_user_id and USER_ID_FIELD not in meta:
        meta[USER_ID_FIELD] = None
    if auth_session is not None:
        meta[AUTH_SESSION_METADATA_KEY] = str(auth_session)
    return apply_agent_identity_metadata(meta, agent_identity)


def _decode_header_part(part: Any) -> str:
    if isinstance(part, bytes):
        return part.decode("latin-1")
    return str(part)


def _scan_header_values(headers: Any, name: str, *, first_only: bool = False) -> list[str]:
    """不分大小写扫描指定请求头的非空文本值。"""
    if headers is None or not name:
        return []
    wanted = name.lower()
    raw_items = getattr(headers, "raw_items", None)
    if callable(raw_items):
        try:
            out: list[str] = []
            for key, value in raw_items():
                if _decode_header_part(key).lower() != wanted:
                    continue
                text = _decode_header_part(value).strip()
                if text:
                    if first_only:
                        return [text]
                    out.append(text)
            return out
        except Exception:
            logger.debug("[RequestIdentity] 读取请求头失败: header=%s", name, exc_info=True)
            return []
    items = getattr(headers, "items", None)
    if callable(items):
        try:
            out = []
            for key, value in items():
                if _decode_header_part(key).lower() != wanted:
                    continue
                text = _decode_header_part(value).strip()
                if text:
                    if first_only:
                        return [text]
                    out.append(text)
            return out
        except Exception:
            # 保留现场：连接没挂上登录凭据时，需要能看出是头容器读取失败而不是确实缺失。
            logger.debug("[RequestIdentity] 读取请求头失败: header=%s", name, exc_info=True)
            return []
    get = getattr(headers, "get", None)
    if callable(get):
        try:
            value = get(name)
            if value is None:
                value = get(wanted)
            text = _decode_header_part(value).strip() if value is not None else ""
            return [text] if text else []
        except Exception:
            logger.debug("[RequestIdentity] 读取请求头失败: header=%s", name, exc_info=True)
            return []
    return []


def _iter_header_values(headers: Any, name: str) -> list[str]:
    """不分大小写收集指定请求头的所有非空文本值。"""
    return _scan_header_values(headers, name)


def read_header_value(headers: Any, name: str) -> str:
    """不分大小写读取一个头；缺失或容器不可迭代时给空串。"""
    values = _scan_header_values(headers, name, first_only=True)
    return values[0] if values else ""


_header_value = read_header_value


def strip_optional_quotes(value: str) -> str:
    """仅剥离首尾成对的双引号；内部引号原样保留。"""
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value


def parse_cookie_value(raw_cookie: str, cookie_name: str) -> str:
    """从 ``Cookie`` 头文本中按名提取非空值，并仅剥离首尾成对双引号。"""
    if not raw_cookie or not cookie_name:
        return ""
    for part in raw_cookie.split(";"):
        name, _, value = part.strip().partition("=")
        if name != cookie_name:
            continue
        cleaned = strip_optional_quotes(value.strip())
        if cleaned:
            return cleaned
    return ""


def read_cookie_value(headers: Any, cookie_name: str) -> str:
    """不分大小写读取 ``Cookie`` 头并提取指定 cookie 的非空值。"""
    for raw_cookie in _iter_header_values(headers, "cookie"):
        value = parse_cookie_value(raw_cookie, cookie_name)
        if value:
            return value
    return ""


def resolve_auth_session(
    headers: Any,
    query: Mapping[str, Any] | None = None,
) -> str:
    """解析登录会话 id：``X-Auth-Session`` 头 > cookie > WS query ``auth_session``。

    与 WS 握手既有取值规则一致；只作凭据检索，不参与身份推导。取不到给空串。
    """
    header_value = read_header_value(headers, "x-auth-session")
    if header_value:
        return header_value
    cookie_value = read_cookie_value(headers, AUTH_SESSION_COOKIE)
    if cookie_value:
        return cookie_value
    if not isinstance(query, Mapping):
        return ""
    values = query.get(AUTH_SESSION_METADATA_KEY)
    if isinstance(values, (list, tuple)):
        values = values[0] if values else None
    return str(values or "").strip()


def read_agent_identity(metadata: Mapping[str, Any] | None) -> dict[str, str]:
    """读取 ``metadata.agent_identity``；缺失或结构不符时返回空 dict。"""
    if not isinstance(metadata, Mapping):
        return {}
    raw = metadata.get(AGENT_IDENTITY_METADATA_KEY)
    if not isinstance(raw, Mapping):
        return {}
    return normalize_agent_identity(raw)


def merge_routing_into_params(
    params: Mapping[str, Any] | None,
    metadata: Mapping[str, Any] | None,
    *,
    override: bool = True,
) -> dict[str, Any]:
    """仅用于 Gateway **本地** handler：handler 签名只有 params。"""
    result = dict(params or {})
    for field, value in web_routing_identity(metadata).items():
        if override or field not in result:
            result[field] = value
    return result


__all__ = (
    "AGENT_IDENTITY_FIELDS",
    "AGENT_IDENTITY_METADATA_KEY",
    "AUTH_SESSION_COOKIE",
    "AUTH_SESSION_METADATA_KEY",
    "ROUTING_METADATA_KEY",
    "USER_GROUPS_METADATA_KEY",
    "USER_ID_FIELD",
    "WEB_IDENTITY_FIELDS",
    "WEB_ROUTING_ID_FIELDS",
    "apply_agent_identity_metadata",
    "apply_routing_metadata",
    "build_message_metadata",
    "merge_routing_into_params",
    "normalize_agent_identity",
    "normalize_agent_identity_query",
    "normalize_routing_identity",
    "parse_cookie_value",
    "read_agent_identity",
    "read_cookie_value",
    "read_header_value",
    "resolve_auth_session",
    "strip_optional_quotes",
    "web_routing_identity",
)
