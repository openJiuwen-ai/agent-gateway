# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""兼容封装：优先转调经 ``external_providers`` 注入的企业版审计实现。

实现域 ``audit_emit``（见 ``gateway.common.external_providers``）；未注册或调用
失败时回退 foundation ``log_audit``（no-op 语义）。
"""

from __future__ import annotations

import inspect
import logging
import time
from typing import Any

from e2a.audit import (
    AUDIT_EVENT_EVENT,
    AUDIT_EVENT_USER_ACTION,
    AUDIT_LEVEL_INFO,
    AUDIT_LEVEL_WARN,
    AUDIT_LIFTED_FIELDS,
    AUDIT_RSPCD_FAILURE,
    AUDIT_RSPCD_SUCCESS,
)

logger = logging.getLogger(__name__)

# caller 要落到业务打点，不能停在本封装或 telemetry / foundation 入口上。
_CALLER_SKIP_MODULES = (
    "openjiuwen_runtime.foundation.audit",
    "jiuwenswarm.telemetry.audit",
    "agent_gateway.enterprise.capabilities.audit.audit_emit",
)

# 这些键留在 log_audit 顶层。其余业务字段（如 method）写入 extra，避免被格式清单滤掉。
_LIFTED_OR_FORMAT = frozenset(
    {
        "extra",
        "SUBMDL",
        "PROC",
        "RSPCD",
        "RESULT",
        "UA",
        "EVT",
        "MSG",
        "UID",
        "uid",
        "CUSTID",
        "SRCIP",
        "DSTIP",
        "COST",
        "SVRNAM",
        "ACTION",
        "SANDBOXID",
        "session_id",
        "request_id",
        "user_id",
        "caller",
        "level",
        "schema_version",
        "timestamp",
        "data_center",
        "system_code",
        "node",
        "trace_id",
        "txn_seq",
        "pid",
        "tid",
    }
)


def capture_audit_caller() -> str:
    """栈回溯：``模块.函数:行号``，跳过审计封装帧。"""
    frame = inspect.currentframe()
    try:
        while frame is not None:
            module = str(frame.f_globals.get("__name__", "") or "")
            if any(
                module == prefix or module.startswith(prefix + ".")
                for prefix in _CALLER_SKIP_MODULES
            ):
                frame = frame.f_back
                continue
            func = frame.f_code.co_name
            short = module.rsplit(".", 1)[-1] if module else "<unknown>"
            return f"{short}.{func}:{frame.f_lineno}"
        return "-"
    finally:
        del frame


def _resolve_audit_claw_log() -> Any | None:
    """取企业版审计实现；域未注册或实现不含该接口时返回 None。"""
    try:
        from agent_gateway.common.external_providers import AUDIT_EMIT_DOMAIN, provider

        return getattr(provider(AUDIT_EMIT_DOMAIN), "audit_claw_log")
    except Exception:  # noqa: BLE001
        return None


def emit_audit(
    event_type: str,
    *,
    level: str,
    SUBMDL: str,
    PROC: str,
    RSPCD: str = "0000",
    **fields: Any,
) -> None:
    """打点；个人版 no-op；异常只记 warning。"""
    caller = capture_audit_caller()
    try:
        from agent_gateway.enterprise import is_enterprise

        if not is_enterprise():
            return
    except Exception:  # noqa: BLE001
        pass

    try:
        from agent_gateway.enterprise.capabilities.audit.audit_gate import is_audit_config_enabled

        if not is_audit_config_enabled():
            return
    except Exception:  # noqa: BLE001
        return

    audit_claw_log = _resolve_audit_claw_log()
    if audit_claw_log is not None:
        try:
            keyword = str(event_type or "").strip().upper()
            success = keyword != AUDIT_EVENT_EVENT
            desc = fields.get("UA") or fields.get("EVT") or fields.get("MSG")
            # UID / session_id / request_id 必须进 audit_claw_log 顶层映射入参，
            # 不能只塞 extra（否则无 ContextVar 时 trace_id/txn_seq/UID 仍为占位，
            # 且会把 session_id/request_id 原名泄漏到 attributes）。
            _lift = AUDIT_LIFTED_FIELDS
            rest = {k: v for k, v in fields.items() if k not in _lift}
            raw_uid = fields.get("UID", fields.get("uid"))
            uid = str(raw_uid).strip() if raw_uid is not None else ""
            raw_sid = fields.get("session_id")
            raw_rid = fields.get("request_id")
            sid = str(raw_sid).strip() if raw_sid is not None else ""
            rid = str(raw_rid).strip() if raw_rid is not None else ""
            claw_kwargs: dict[str, Any] = {
                "submdl": SUBMDL,
                "proc": PROC,
                "success": success,
                "uid": uid or None,
                "session_id": sid or None,
                "request_id": rid or None,
                "rspcd": RSPCD,
                "desc": str(desc) if desc is not None else None,
                "message": str(fields.get("MSG") or ""),
                "level": level,
                "extra": rest,
            }
            # 镜像里旧版 audit_claw_log 可能没有 caller 形参；硬传会 TypeError
            # 掉进 fallback，method 等 extension 字段一起丢失。
            try:
                params = inspect.signature(audit_claw_log).parameters
                accepts_var_kw = any(
                    p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
                if "caller" in params or accepts_var_kw:
                    claw_kwargs["caller"] = caller
                elif caller:
                    rest = {**rest, "caller": caller}
                    claw_kwargs["extra"] = rest
            except (TypeError, ValueError):
                claw_kwargs["caller"] = caller
            audit_claw_log(**claw_kwargs)
            return
        except Exception:  # noqa: BLE001
            logger.warning(
                "audit_claw_log failed; falling back to log_audit SUBMDL=%s PROC=%s",
                SUBMDL,
                PROC,
                exc_info=True,
            )

    try:
        from openjiuwen_runtime.foundation.audit import log_audit

        payload = dict(fields)
        # method 等不在格式清单里的字段必须放进 extra，否则按清单过滤后会丢掉，
        # 所有 http_agent_send 只剩同一个 caller 和同一个 UA。
        extra = dict(payload.get("extra") or {})
        for key, value in payload.items():
            if key in _LIFTED_OR_FORMAT or value is None:
                continue
            extra.setdefault(key, value)
        if caller and "caller" not in extra:
            extra["caller"] = caller
        payload["extra"] = extra
        payload.setdefault("SUBMDL", SUBMDL)
        payload.setdefault("PROC", PROC)
        payload.setdefault("RSPCD", RSPCD)
        payload["caller"] = caller
        keyword = str(event_type or "").strip().upper()
        if keyword == AUDIT_EVENT_USER_ACTION:
            payload.setdefault("UA", f"{SUBMDL}.{PROC} 成功")
        elif keyword == AUDIT_EVENT_EVENT:
            payload.setdefault("EVT", f"{SUBMDL}.{PROC} 失败")
        log_audit(keyword, level=level, **payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "emit_audit failed event_type=%s SUBMDL=%s PROC=%s: %s",
            event_type,
            SUBMDL,
            PROC,
            exc,
        )


def emit_audit_ua(
    *,
    SUBMDL: str,
    PROC: str,
    RSPCD: str = AUDIT_RSPCD_SUCCESS,
    level: str = AUDIT_LEVEL_INFO,
    **fields: Any,
) -> None:
    emit_audit(
        AUDIT_EVENT_USER_ACTION,
        level=level,
        SUBMDL=SUBMDL,
        PROC=PROC,
        RSPCD=RSPCD,
        **fields,
    )


def emit_audit_evt(
    *,
    SUBMDL: str,
    PROC: str,
    RSPCD: str = AUDIT_RSPCD_FAILURE,
    level: str = AUDIT_LEVEL_WARN,
    **fields: Any,
) -> None:
    emit_audit(
        AUDIT_EVENT_EVENT,
        level=level,
        SUBMDL=SUBMDL,
        PROC=PROC,
        RSPCD=RSPCD,
        **fields,
    )


class AuditTimer:
    """上下文：记录耗时毫秒。"""

    def __init__(self) -> None:
        self._start = 0.0
        self.cost_ms = 0

    def __enter__(self) -> "AuditTimer":
        self._start = time.perf_counter()
        self.cost_ms = 0
        return self

    def __exit__(self, *exc: Any) -> None:
        self.cost_ms = int((time.perf_counter() - self._start) * 1000)
