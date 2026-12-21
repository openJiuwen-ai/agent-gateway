# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``hooks.list`` 的通道无关实现。

TUI 与 Web 两个通道此前各自写了一份 ``hooks.list`` 处理函数：读取 Gateway 侧
hooks 配置、向 AgentServer 拉取工具 hooks、合并后回包。这里收敛成唯一实现，
通道侧只负责解析自己的 AgentServer 客户端与用户身份。
"""

from __future__ import annotations

from typing import Any


async def handle_hooks_list(
    channel: Any,
    ws: Any,
    req_id: Any,
    session_id: str,
    user_id: str | None,
    agent_client: Any,
) -> None:
    """Return Gateway session hooks plus AgentServer tool hooks."""
    from e2a.message import ReqMethod

    from agent_gateway.common.config import get_config
    from agent_gateway.common.hooks_config import (
        load_hooks_config,
        merge_hook_summaries,
    )
    from agent_gateway.routing.e2a_proxy import fetch_agent_unary

    try:
        gateway_hooks = load_hooks_config(get_config())
        gateway_summary = gateway_hooks.get_event_summary()
    except Exception as exc:  # noqa: BLE001
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR")
        return

    ok, agent_payload = await fetch_agent_unary(
        agent_client=agent_client,
        req_method=ReqMethod.HOOKS_LIST,
        params={},
        session_id=session_id,
        user_id=user_id,
        channel_id=channel.channel_id,
        label="hooks.list",
    )
    if not isinstance(agent_payload, dict):
        agent_payload = {}
        ok = False
    agent_summary = (
        agent_payload.get("events")
        if ok and isinstance(agent_payload.get("events"), list)
        else []
    )
    agent_disable_all_hooks = (
        bool(agent_payload.get("disable_all_hooks", False)) if ok else False
    )
    payload = merge_hook_summaries(
        gateway_summary=gateway_summary,
        agent_summary=agent_summary,
        gateway_disable_all_hooks=gateway_hooks.disable_all_hooks,
        agent_disable_all_hooks=agent_disable_all_hooks,
        degraded=not ok,
    )
    payload["source"] = "merged" if ok else "gateway"
    await channel.send_response(ws, req_id, ok=True, payload=payload)


__all__ = ["handle_hooks_list"]
