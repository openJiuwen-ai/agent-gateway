# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版 Web 斜杠命令门禁：按 Agent 模板勾选配置放行 command.compact*。

只在企业版 Web 入口（invoke.dispatch_web_request，HTTP/WS 共用）生效；个人版、
TUI/ACP 与 Gateway 内部调用不受影响。身份只读进站已采信的 metadata 投影，不重读
原始请求头；识别不到 Agent 或配置读取失败一律按全部未勾选处理（失败关闭）。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)

# method → 配置里的命令名。批次一只登记 compact；command.mcp 的映射随批次二补充。
_GUARDED_METHOD_COMMANDS = {
    "command.compact": "compact",
    "command.compact.status": "compact",
}

# 有 Web 执行入口定义的命令及其可勾选参数（批次一仅 compact；mcp 随批次二登记）。
# 命令目录过滤与执行门禁共用这一份定义，配置里多出的命令/参数忽略。
WEB_COMMAND_ARGS: dict[str, tuple[str, ...]] = {"compact": ()}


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
    agent_template_id: str | None,
    bot_id: str | None,
) -> dict[str, list[str]] | None:
    """读当前 Agent 的模板勾选配置；识别不到 Agent 或读取失败返回 None。

    agent_template_id（X-Agent-Template-Id 投影）优先；否则 bot_id(resource_id) →
    实例行 ref_template_id → 模板行。复用企业配置行级缓存（TTL 600s）。
    """
    from agent_gateway.enterprise.config.effective.loader import (
        _fetch_agent_template_row,
        _fetch_instance_agent_resource,
    )

    template_id = str(agent_template_id or "").strip()
    try:
        if not template_id:
            resource_id = str(bot_id or "").strip()
            if not resource_id:
                return None
            resource_row = await _fetch_instance_agent_resource(resource_id)
            if resource_row is None:
                return None
            template_id = str(resource_row.get("ref_template_id") or "").strip()
            if not template_id:
                return None
        template_row = await _fetch_agent_template_row(template_id)
    except Exception as exc:  # noqa: BLE001 — 配置读取失败按未勾选处理
        logger.warning("[SlashCommand] config load failed: %s", exc)
        return None
    if template_row is None:
        return None
    return _parse_slash_commands(template_row.get("data"))


async def enterprise_slash_command_denial(
    *,
    method: str,
    metadata: Mapping[str, Any] | None,
) -> tuple[str, str] | None:
    """返回 ``(message, code)`` 表示拒绝；``None`` 放行。Web 入口转发前调用。"""
    from agent_gateway.enterprise import is_enterprise

    if not is_enterprise():
        return None
    command = _GUARDED_METHOD_COMMANDS.get(method)
    if command is None:
        return None

    from agent_gateway.common.request_identity import (
        read_agent_identity,
        web_routing_identity,
    )

    identity = read_agent_identity(metadata)
    routing = web_routing_identity(metadata)
    config = await read_slash_command_config(
        agent_template_id=identity.get("agent_template_id"),
        bot_id=routing.get("bot_id"),
    )
    if config is None or command not in config:
        return (
            f"{command} command is not enabled for this Agent template",
            "FORBIDDEN",
        )
    return None

async def filter_commands_for_enterprise(
    payload: dict[str, Any],
    params: Mapping[str, Any],
) -> dict[str, Any]:
    """企业版命令目录：只保留已勾选且有 Web 执行入口的命令，附 allowed_args。

    配置读不到（识别不到 Agent / 读取失败）时目录为空，与执行门禁同一份判定，
    避免“候选里能看到、执行时被拒绝”。个人版不走本函数。
    """
    config = await read_slash_command_config(
        agent_template_id=str(params.get("agent_template_id") or ""),
        bot_id=str(params.get("bot_id") or ""),
    )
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
        allowed.append({
            **cmd,
            "allowed_args": [arg for arg in config[name] if arg in entry_args],
        })
    return {"commands": allowed}

