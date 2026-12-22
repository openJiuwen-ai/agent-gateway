# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Gateway 层的 hooks 查询与会话生命周期处理。"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from agent_gateway.common.hooks_config import (
    HookEvent,
    HooksConfig,
    load_hooks_config,
    merge_hook_summaries,
)
from agent_gateway.hooks.executor import HookExecutor, HookOutcome

logger = logging.getLogger(__name__)


def make_hooks_list_handler(
    channel: Any,
    resolve_client: Callable[[], Any],
    *,
    fallback_user_id: Callable[[Any], str | None] | None = None,
) -> Callable[..., Awaitable[None]]:
    """Build the Web/TUI hooks.list handler, resolving the client on each request."""
    async def handle(
        ws: Any,
        req_id: str,
        params: dict[str, Any],
        session_id: str | None,
        user_id: str | None = None,
    ) -> None:
        from e2a.message import ReqMethod

        from agent_gateway.routing.e2a_proxy import fetch_agent_unary

        try:
            gateway_hooks = load_hooks_config()
            gateway_summary = gateway_hooks.get_event_summary()
        except Exception as exc:  # noqa: BLE001
            await channel.send_response(ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR")
            return

        if not user_id and fallback_user_id is not None:
            user_id = fallback_user_id(ws)
        ok, agent_payload = await fetch_agent_unary(
            agent_client=resolve_client(),
            req_method=ReqMethod.HOOKS_LIST,
            params={},
            session_id=session_id,
            user_id=user_id,
            channel_id=channel.channel_id,
            label="hooks.list",
        )
        if not ok or not isinstance(agent_payload, dict):
            agent_payload = {}
            ok = False
        events = agent_payload.get("events")
        payload = merge_hook_summaries(
            gateway_summary=gateway_summary,
            agent_summary=events if isinstance(events, list) else [],
            gateway_disable_all_hooks=gateway_hooks.disable_all_hooks,
            agent_disable_all_hooks=bool(agent_payload.get("disable_all_hooks", False)),
            degraded=not ok,
        )
        payload["source"] = "merged" if ok else "gateway"
        await channel.send_response(ws, req_id, ok=True, payload=payload)

    return handle


class GatewayHookHandler:
    """Gateway 层的 hooks 处理器.

    Gateway hooks 特点：
    - 同步串行执行（保证 session 生命周期顺序）
    - 超时默认 10s（短于 AgentServer 30s，避免阻塞消息转发）
    - 失败永不阻塞用户请求（只做日志记录）
    """

    def __init__(self, hooks_config: HooksConfig):
        self._config = hooks_config
        self._executor = HookExecutor()
        self._gateway_timeout = 10
        self._active_sessions: set[str] = set()

    async def _dispatch_event_hooks(
        self,
        event: HookEvent,
        *,
        query: str = "",
        hook_input: dict[str, Any],
    ) -> None:
        hook_configs = [
            {**cfg, "timeout": cfg.get("timeout", self._gateway_timeout)}
            for cfg in self._config.match(event.value, query=query)
        ]
        if not hook_configs:
            return

        try:
            results = await self._executor.run_all(hook_configs, hook_input=hook_input)
            for result in results or []:
                if result.outcome != HookOutcome.SUCCESS:
                    logger.warning(
                        "GatewayHookHandler: %s hook ended with %s: %s",
                        event.value,
                        result.outcome,
                        result.error,
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "GatewayHookHandler: %s hook failed: %s",
                event.value,
                exc,
            )

    async def on_session_start(self, session_id: str, source: str = "startup") -> None:
        """会话开始时触发 SessionStart hooks."""
        if session_id in self._active_sessions:
            return
        self._active_sessions.add(session_id)

        await self._dispatch_event_hooks(
            HookEvent.SESSION_START,
            query=source,
            hook_input={
                "event": HookEvent.SESSION_START.value,
                "source": source,
                "session_id": session_id,
                "cwd": str(Path.cwd()),
            },
        )

    async def on_user_prompt_submit(self, session_id: str, prompt: str) -> None:
        """用户提交消息时触发 UserPromptSubmit hooks."""
        await self._dispatch_event_hooks(
            HookEvent.USER_PROMPT_SUBMIT,
            hook_input={
                "event": HookEvent.USER_PROMPT_SUBMIT.value,
                "prompt": prompt,
                "session_id": session_id,
            },
        )

    async def on_session_end(self, session_id: str, reason: str = "clear") -> None:
        """会话结束时触发 SessionEnd hooks."""
        self._active_sessions.discard(session_id)

        await self._dispatch_event_hooks(
            HookEvent.SESSION_END,
            query=reason,
            hook_input={
                "event": HookEvent.SESSION_END.value,
                "reason": reason,
                "session_id": session_id,
            },
        )

    async def on_notification(self, notification_type: str, message: str,
                              session_id: str = "") -> None:
        """通知发送时触发 Notification hooks."""
        await self._dispatch_event_hooks(
            HookEvent.NOTIFICATION,
            query=notification_type,
            hook_input={
                "event": HookEvent.NOTIFICATION.value,
                "notification_type": notification_type,
                "message": message,
                "session_id": session_id,
            },
        )
