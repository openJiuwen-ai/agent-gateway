# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版 Web 斜杠命令门禁：按 Agent 模板勾选配置放行 command.compact*、command.mcp 与 plan 模式。

只在企业版 Web 入口（invoke.dispatch_web_request，HTTP/WS 共用）生效；个人版、
TUI/ACP 与 Gateway 内部调用不受影响。身份只读进站 metadata 投影中的路由身份，
不重读原始请求头；执行门禁与命令目录过滤共用同一份身份判定，不读客户端 params，
也不把客户端可改写的 agent_template_id 当作授权依据（仅用于下游展示透传）。
识别不到 Agent 或配置读取失败一律按全部未勾选处理（失败关闭）。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)

# method → 配置里的命令名。compact 按命令整体勾选；mcp 在执行门禁里按 action 逐个判断。
_GUARDED_METHOD_COMMANDS = {
    "command.compact": "compact",
    "command.compact.status": "compact",
    "command.mcp": "mcp",
}

# 携带 plan wire mode 的 Web 入口方法：plan 没有独立 RPC，模板未勾选 plan 时
# 必须在服务端按 chat.send / session.create 携带的 mode 拒绝，不能只靠前端目录隐藏。
_PLAN_MODE_METHODS = frozenset({"chat.send", "session.create"})


def _is_plan_mode_request(value: Any) -> bool:
    """判断请求 mode 是否指向 plan（兼容新三段命名与历史别名）。"""
    from agent_gateway.common.mode_matrix import DEPRECATION_MAP, MODE_ALIASES, PLAN_CANONICAL_MODES

    raw = str(value or "").strip().lower()
    if not raw:
        return False
    canonical = MODE_ALIASES.get(raw, raw)
    canonical = DEPRECATION_MAP.get(canonical, canonical)
    return canonical in PLAN_CANONICAL_MODES


# 有 Web 执行入口定义的命令及其可勾选参数。
# 命令目录过滤与执行门禁共用这一份定义，配置里多出的命令/参数忽略。
# plan 无参数：前端本地翻转计划开关后经 chat.send / session.create 携带 plan mode，
# 目录按模板勾选过滤，执行门禁在同一模板配置上校验 plan 是否勾选。
WEB_COMMAND_ARGS: dict[str, tuple[str, ...]] = {"compact": (), "mcp": ("list", "show"), "plan": ()}


def _parse_slash_commands(data: Any) -> dict[str, list[str]]:
    """模板 data.slash_commands → {命令: 已勾选参数}；缺失/非法按全部未勾选。"""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return {}
    if not isinstance(data, Mapping):
        return {}
    raw = data.get("slash_commands")
    if not isinstance(raw, Mapping):
        return {}
    checked: dict[str, list[str]] = {}
    for name, args in raw.items():
        if not isinstance(name, str) or not name.strip():
            continue
        if isinstance(args, (list, tuple)) and all(isinstance(arg, str) for arg in args):
            checked[name.strip()] = [arg for arg in args if arg.strip()]
    return checked


async def read_slash_command_config(
    *,
    bot_id: str | None,
    match_identity: Mapping[str, Any] | None = None,
) -> dict[str, list[str]] | None:
    """按 bot_id 解析当前 Agent 的模板勾选配置；识别不到 Agent 或读取失败返回 None。

    只按服务端实例资源解析：bot_id(resource_id) → 实例行 ref_template_id → 模板行。
    必须满足实例行 ``match_expr``（与 Runtime 的 Agent 准入规则一致；未提供身份按空
    身份核对），否则按无法识别 Agent 失败关闭。客户端传入的 agent_template_id 不参与
    授权判定。复用企业配置行级缓存（TTL 600s）。
    """
    from agent_gateway.config.enterprise.expressions import matches
    from agent_gateway.enterprise.config.effective.loader import (
        fetch_agent_template_row,
        fetch_instance_agent_resource,
    )

    resource_id = str(bot_id or "").strip()
    if not resource_id:
        return None
    try:
        resource_row = await fetch_instance_agent_resource(resource_id)
        if resource_row is None:
            return None
        if not _identity_in_scope(matches, resource_row, match_identity or {}):
            logger.warning(
                "[SlashCommand] bot resource not in caller scope: resource_id=%s",
                resource_id,
            )
            return None
        template_id = str(resource_row.get("ref_template_id") or "").strip()
        if not template_id:
            return None
        template_row = await fetch_agent_template_row(template_id)
    except Exception as exc:  # noqa: BLE001 — 配置读取失败按未勾选处理
        logger.warning("[SlashCommand] config load failed: %s", exc)
        return None
    if template_row is None:
        return None
    return _parse_slash_commands(template_row.get("data"))


def _identity_in_scope(
    matches: Any,
    resource_row: Mapping[str, Any],
    routing: Mapping[str, Any],
) -> bool:
    """按实例行 match_expr 核对路由身份；表达式缺失视为不限制，非法按不匹配。"""
    identity = {
        key: str(routing.get(key) or "").strip()
        for key in ("user_id", "group_id", "bot_id")
    }
    try:
        return bool(matches(resource_row.get("match_expr"), identity))
    except (ValueError, TypeError, AttributeError):
        return False


async def _read_config_from_metadata(
    metadata: Mapping[str, Any] | None,
) -> dict[str, list[str]] | None:
    """门禁与目录过滤共用的身份判定：只读 metadata 中的路由身份。

    以 routing.bot_id 查实例行并用 ref_template_id 取模板；按实例行 match_expr
    核对路由身份，带认证组织列表时核对 group_id 归属。agent_identity.agent_template_id
    是客户端可声明的展示身份，不参与授权。
    """
    from agent_gateway.common.request_identity import (
        USER_GROUPS_METADATA_KEY,
        web_routing_identity,
    )

    routing = web_routing_identity(metadata)
    groups = metadata.get(USER_GROUPS_METADATA_KEY) if isinstance(metadata, Mapping) else None
    group_id = str(routing.get("group_id") or "").strip()
    if isinstance(groups, Mapping) and groups and group_id and group_id not in groups:
        logger.warning("[SlashCommand] route group not in authenticated groups")
        return None
    return await read_slash_command_config(
        bot_id=routing.get("bot_id"),
        match_identity=routing,
    )


async def enterprise_slash_command_denial(
    *,
    method: str,
    metadata: Mapping[str, Any] | None,
    params: Mapping[str, Any] | None = None,
) -> tuple[str, str] | None:
    """返回 ``(message, code)`` 表示拒绝；``None`` 放行。Web 入口转发前调用。

    compact 按命令是否勾选判断；mcp 按 ``params.action`` 逐个判断（缺省 list，
    list_tools 跟随 show 勾选），未勾选的 action 一律 MCP_FORBIDDEN_ACTION；
    chat.send / session.create 携带 plan wire mode 时按模板 ``plan`` 勾选拒绝。
    """
    from agent_gateway.enterprise import is_enterprise

    if not is_enterprise():
        return None
    if method in _PLAN_MODE_METHODS:
        mode = params.get("mode") if isinstance(params, Mapping) else None
        if _is_plan_mode_request(mode):
            config = await _read_config_from_metadata(metadata)
            if config is None or "plan" not in config:
                return (
                    "plan mode is not enabled for this Agent template",
                    "FORBIDDEN",
                )
        return None
    command = _GUARDED_METHOD_COMMANDS.get(method)
    if command is None:
        return None

    config = await _read_config_from_metadata(metadata)
    if command == "mcp":
        checked = (config or {}).get("mcp", [])
        action = str((params or {}).get("action") or "list").strip().lower()
        # list_tools 跟随 show 勾选；可勾选清单外的写操作即使出现在模板配置里也必须拒绝。
        required = "show" if action == "list_tools" else action
        if (
            config is None
            or required not in WEB_COMMAND_ARGS["mcp"]
            or "mcp" not in config
            or required not in checked
        ):
            return (
                f"mcp action '{action}' is not enabled for this Agent template",
                "MCP_FORBIDDEN_ACTION",
            )
        return None
    if config is None or command not in config:
        return (
            f"{command} command is not enabled for this Agent template",
            "FORBIDDEN",
        )
    return None


async def filter_commands_for_enterprise(
    payload: dict[str, Any],
    metadata: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """企业版命令目录：只保留已勾选且有 Web 执行入口的命令，附 allowed_args。

    身份与执行门禁同一份判定：只读 metadata 中的路由身份，不读客户端 params 里的
    agent_template_id/bot_id（客户端可控，注入会按别的模板过滤，且绕过
    GATEWAY_WEB_HTTP_TRUST_CLIENT_HEADERS 的关闭开关），agent_identity.agent_template_id
    也不作为授权依据。配置读不到（识别不到 Agent / 读取失败）时目录为空，避免
    “候选里能看到、执行时被拒绝”。个人版不走本函数。
    """
    config = await _read_config_from_metadata(metadata)
    commands = payload.get("commands") if isinstance(payload, dict) else None
    if config is None or not isinstance(commands, list):
        return {"commands": []}
    allowed: list[dict[str, Any]] = []
    for cmd in commands:
        if not isinstance(cmd, dict):
            continue
        name = cmd.get("name")
        if not isinstance(name, str) or name not in config or name not in WEB_COMMAND_ARGS:
            continue
        entry_args = WEB_COMMAND_ARGS[name]
        allowed_args = [arg for arg in config[name] if arg in entry_args]
        # 按参数授权的命令（mcp）交集为空时不可执行，目录也不返回；命令级授权
        # （compact、plan，entry_args 为空）仍按命令勾选展示且 allowed_args 恒为 []。
        if entry_args and not allowed_args:
            continue
        allowed.append({**cmd, "allowed_args": allowed_args})
    return {"commands": allowed}

