# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``heartbeat.job.*`` RPC 适配：TUI 与 Web 渠道共用同一套校验与错误映射。

两侧处理器的参数校验、错误码映射和成功 payload 形状一致，只在以下几点按渠道不同。
调用方用工厂参数显式声明这些差异，共享实现不悄悄改变任何一侧的既有行为：

- ``create`` 写入的 ``channel_id`` / ``source``；
- 任务级写操作（``create`` / ``update`` / ``delete`` / ``toggle`` / ``preview`` /
  ``run_now`` / ``cancel``）仅在直接调用省略 ``user_id`` 时通过 ``actor_user_id``
  回退到连接身份；分发器显式传入的 ``None`` 也是有效结果，不再回读连接；
- 未预期异常：``internal_error_actions`` 中的动作在处理器内转成 ``INTERNAL_ERROR``
  响应（``log_internal_error`` 决定是否记 warning），其余继续上抛给渠道调度器；
- ``map_response_errors``：仅 TUI 对非 meta 动作的结果发送异常沿用控制器错误映射；
- ``toggle`` 的校验顺序：``toggle_checks_enabled_first`` 为真时先校验 ``enabled``
  再校验 ``id``，否则先校验 ``id``。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from agent_gateway.heartbeat.proxy import HeartbeatServiceUnavailableError
from agent_gateway.routing.route_binding import resolve_handler_ref

logger = logging.getLogger(__name__)

JobRpcHandler = Callable[..., Awaitable[None]]
_USER_ID_UNSET = object()

# 除共同的服务不可用外，各动作只映射原处理器声明的异常。
_UPDATE_ERRORS = (KeyError, ValueError, PermissionError)
_JOB_ERRORS = {
    "list": (ValueError, PermissionError),
    "get": (PermissionError, KeyError),
    "create": (ValueError,),
    "update": _UPDATE_ERRORS,
    "delete": (KeyError, RuntimeError, PermissionError),
    "toggle": _UPDATE_ERRORS,
    "preview": _UPDATE_ERRORS,
    "run_now": _UPDATE_ERRORS,
    "cancel": (KeyError, PermissionError),
}


def make_heartbeat_job_handlers(
    channel: Any,
    heartbeat_controller: Any,
    *,
    channel_id: str,
    source: str,
    actor_user_id: Callable[[Any, Any], str] | None = None,
    internal_error_actions: frozenset[str] = frozenset(),
    log_internal_error: bool = False,
    map_response_errors: bool = False,
    toggle_checks_enabled_first: bool = False,
) -> dict[str, JobRpcHandler]:
    """返回 ``heartbeat.job.*`` 方法名到处理器的映射。

    ``heartbeat_controller`` 可以是控制器实例，也可以是注册后才填充的
    ``{"value": ...}`` 引用；每次请求都会重新解析。
    """

    async def _unavailable(
        ws: Any, req_id: str, error: Any = "heartbeat not available"
    ) -> None:
        await channel.send_response(
            ws, req_id, ok=False, error=str(error), code="SERVICE_UNAVAILABLE"
        )

    async def _bad_request(ws: Any, req_id: str, error: str) -> None:
        await channel.send_response(ws, req_id, ok=False, error=error, code="BAD_REQUEST")

    async def _job_error(action: str, ws: Any, req_id: str, exc: Exception) -> None:
        if isinstance(exc, HeartbeatServiceUnavailableError):
            await _unavailable(ws, req_id, exc)
        elif not isinstance(exc, _JOB_ERRORS[action]):
            if action not in internal_error_actions:
                raise exc
            if log_internal_error:
                logger.warning("[heartbeat.job.%s] %s", action, exc)
            await channel.send_response(ws, req_id, ok=False, error=str(exc), code="INTERNAL_ERROR")
        elif isinstance(exc, PermissionError):
            await channel.send_response(ws, req_id, ok=False, error=str(exc), code="FORBIDDEN")
        elif isinstance(exc, KeyError):
            await channel.send_response(ws, req_id, ok=False, error="job not found", code="NOT_FOUND")
        elif isinstance(exc, ValueError):
            await _bad_request(ws, req_id, str(exc))
        elif isinstance(exc, RuntimeError):
            await channel.send_response(ws, req_id, ok=False, error=str(exc), code="CONFLICT")
        else:
            raise exc

    async def _send_result(action: str, ws: Any, req_id: str, result: Any) -> None:
        if action == "get" and result is None:
            await channel.send_response(ws, req_id, ok=False, error="job not found", code="NOT_FOUND")
            return
        if action == "list":
            result = {"jobs": result.get("jobs", [])}
        elif action in {"get", "create", "update", "toggle"}:
            result = {"job": result}
        await channel.send_response(ws, req_id, ok=True, payload=result)

    async def _run_job(
        action: str, ws: Any, req_id: str, call: Callable[[], Awaitable[Any]]
    ) -> None:
        try:
            result = await call()
        except Exception as exc:
            await _job_error(action, ws, req_id, exc)
            return

        # Web 由调度器处理发送故障；只有 TUI 沿用原处理器的发送异常映射。
        if not map_response_errors:
            await _send_result(action, ws, req_id, result)
            return
        try:
            await _send_result(action, ws, req_id, result)
        except Exception as exc:
            await _job_error(action, ws, req_id, exc)

    async def _require_controller(ws: Any, req_id: str) -> Any:
        controller = resolve_handler_ref(heartbeat_controller)
        if controller is None:
            await _unavailable(ws, req_id)
        return controller

    async def _job_id(ws: Any, req_id: str, params: Any) -> str | None:
        """校验 params 为对象并取出非空 id；校验失败时已回 BAD_REQUEST。"""
        if not isinstance(params, dict):
            await _bad_request(ws, req_id, "params must be object")
            return None
        job_id = str(params.get("id") or "").strip()
        if not job_id:
            await _bad_request(ws, req_id, "id is required")
            return None
        return job_id

    def _actor(ws: Any, user_id: Any) -> str:
        if user_id is not _USER_ID_UNSET:
            return str(user_id or "")
        return actor_user_id(ws, None) if actor_user_id is not None else ""

    async def _hb_job_list(ws, req_id, params, session_id, user_id=None):
        hc = await _require_controller(ws, req_id)
        if hc is None:
            return
        await _run_job(
            "list", ws, req_id,
            lambda: hc.list_jobs(
                params if isinstance(params, dict) else {},
                access_session_id=session_id,
                user_id=str(user_id or ""),
            ),
        )

    async def _hb_job_meta(ws, req_id, params, session_id, user_id=None):
        hc = await _require_controller(ws, req_id)
        if hc is None:
            return
        try:
            result = await hc.get_meta(user_id=str(user_id or ""))
        except HeartbeatServiceUnavailableError as exc:
            await _unavailable(ws, req_id, exc)
            return
        await channel.send_response(ws, req_id, ok=True, payload=result)

    async def _hb_job_get(ws, req_id, params, session_id, user_id=None):
        hc = await _require_controller(ws, req_id)
        if hc is None:
            return
        job_id = await _job_id(ws, req_id, params)
        if job_id is None:
            return
        await _run_job(
            "get", ws, req_id,
            lambda: hc.get_job(
                job_id,
                access_session_id=session_id,
                user_id=str(user_id or ""),
            ),
        )

    async def _hb_job_create(ws, req_id, params, session_id, user_id=_USER_ID_UNSET):
        hc = await _require_controller(ws, req_id)
        if hc is None:
            return
        if not isinstance(params, dict):
            await _bad_request(ws, req_id, "params must be object")
            return
        # RPC 只能绑定当前渠道与当前 session；跨 session 迁移需独立管理权限入口。
        create_params = {
            **params,
            "channel_id": channel_id,
            "session_id": session_id,
            "source": source,
        }
        await _run_job(
            "create", ws, req_id,
            lambda: hc.create_job(create_params, user_id=_actor(ws, user_id)),
        )

    async def _hb_job_update(ws, req_id, params, session_id, user_id=_USER_ID_UNSET):
        hc = await _require_controller(ws, req_id)
        if hc is None:
            return
        job_id = await _job_id(ws, req_id, params)
        if job_id is None:
            return
        patch = params.get("patch")
        if not isinstance(patch, dict):
            await _bad_request(ws, req_id, "patch must be object")
            return
        await _run_job(
            "update", ws, req_id,
            lambda: hc.update_job(
                job_id,
                patch,
                access_session_id=session_id,
                user_id=_actor(ws, user_id),
            ),
        )

    async def _hb_job_delete(ws, req_id, params, session_id, user_id=_USER_ID_UNSET):
        hc = await _require_controller(ws, req_id)
        if hc is None:
            return
        job_id = await _job_id(ws, req_id, params)
        if job_id is None:
            return
        await _run_job(
            "delete", ws, req_id,
            lambda: hc.delete_job(
                job_id,
                access_session_id=session_id,
                user_id=_actor(ws, user_id),
            ),
        )

    async def _hb_job_toggle(ws, req_id, params, session_id, user_id=_USER_ID_UNSET):
        hc = await _require_controller(ws, req_id)
        if hc is None:
            return
        if not isinstance(params, dict):
            await _bad_request(ws, req_id, "params must be object")
            return
        job_id = str(params.get("id") or "").strip()
        enabled = params.get("enabled")
        if toggle_checks_enabled_first:
            if not isinstance(enabled, bool):
                await _bad_request(ws, req_id, "enabled must be boolean")
                return
            if not job_id:
                await _bad_request(ws, req_id, "id is required")
                return
        else:
            if not job_id:
                await _bad_request(ws, req_id, "id is required")
                return
            if not isinstance(enabled, bool):
                await _bad_request(ws, req_id, "enabled must be boolean")
                return
        await _run_job(
            "toggle", ws, req_id,
            lambda: hc.toggle_job(
                job_id,
                enabled,
                access_session_id=session_id,
                user_id=_actor(ws, user_id),
            ),
        )

    async def _hb_job_preview(ws, req_id, params, session_id, user_id=_USER_ID_UNSET):
        hc = await _require_controller(ws, req_id)
        if hc is None:
            return
        job_id = await _job_id(ws, req_id, params)
        if job_id is None:
            return
        count = 5
        raw_count = params.get("count")
        if isinstance(raw_count, int) and raw_count > 0:
            count = raw_count
        await _run_job(
            "preview", ws, req_id,
            lambda: hc.preview_job(
                job_id,
                count=count,
                access_session_id=session_id,
                user_id=_actor(ws, user_id),
            ),
        )

    async def _hb_job_run_now(ws, req_id, params, session_id, user_id=_USER_ID_UNSET):
        hc = await _require_controller(ws, req_id)
        if hc is None:
            return
        job_id = await _job_id(ws, req_id, params)
        if job_id is None:
            return
        reschedule = params.get("reschedule", False)
        if not isinstance(reschedule, bool):
            await _bad_request(ws, req_id, "reschedule must be boolean")
            return
        await _run_job(
            "run_now", ws, req_id,
            lambda: hc.run_now(
                job_id,
                reschedule=reschedule,
                access_session_id=session_id,
                user_id=_actor(ws, user_id),
            ),
        )

    async def _hb_job_cancel(ws, req_id, params, session_id, user_id=_USER_ID_UNSET):
        hc = await _require_controller(ws, req_id)
        if hc is None:
            return
        job_id = await _job_id(ws, req_id, params)
        if job_id is None:
            return
        pause_schedule = params.get("pause_schedule", False)
        if not isinstance(pause_schedule, bool):
            await _bad_request(ws, req_id, "pause_schedule must be boolean")
            return
        await _run_job(
            "cancel", ws, req_id,
            lambda: hc.cancel_run(
                job_id,
                pause_schedule=pause_schedule,
                access_session_id=session_id,
                user_id=_actor(ws, user_id),
            ),
        )

    return {
        "heartbeat.job.list": _hb_job_list,
        "heartbeat.job.meta": _hb_job_meta,
        "heartbeat.job.get": _hb_job_get,
        "heartbeat.job.create": _hb_job_create,
        "heartbeat.job.update": _hb_job_update,
        "heartbeat.job.delete": _hb_job_delete,
        "heartbeat.job.toggle": _hb_job_toggle,
        "heartbeat.job.preview": _hb_job_preview,
        "heartbeat.job.run_now": _hb_job_run_now,
        "heartbeat.job.cancel": _hb_job_cancel,
    }


__all__ = ["make_heartbeat_job_handlers"]
