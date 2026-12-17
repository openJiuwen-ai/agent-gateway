# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Gateway Redis Key / 频道命名（gateway-reliability-enhancement-design §3.3.7）.

相对路径片段会与 ``RedisConfig.key_prefix`` 拼接为完整 Redis key 或 Pub/Sub 频道名。
模板字面量以 ``e2a.redis_keys`` 为唯一 source of truth；本模块统一做
prefix 归一化、必填标识校验与模板拼装。
"""

from __future__ import annotations

from e2a.redis_keys import (
    GATEWAY_CRON_JOBS_HASH_TEMPLATE,
    GATEWAY_CRON_LIVE_CHANNEL_TEMPLATE,
    GATEWAY_CRON_LIVE_REPLAY_TEMPLATE,
    GATEWAY_CRON_PERMISSION_HOLD_BY_SESSION_TEMPLATE,
    GATEWAY_CRON_PERMISSION_HOLD_TEMPLATE,
    GATEWAY_LEADER_LOCK_TEMPLATE,
    GATEWAY_SESSION_MAP_HASH_TEMPLATE,
    REDIS_KEY_PREFIX_SEPARATOR,
)

GATEWAY_CRON_ACTIVE_SESSION_TEMPLATE = "gateway:cron_active_session:{job_id}"


def _normalize_prefix(key_prefix: str) -> str:
    p = (key_prefix or "").strip()
    if not p:
        return ""
    return (
        p
        if p.endswith(REDIS_KEY_PREFIX_SEPARATOR)
        else f"{p}{REDIS_KEY_PREFIX_SEPARATOR}"
    )


def _prefixed_key(key_prefix: str, relative_key: str) -> str:
    return f"{_normalize_prefix(key_prefix)}{relative_key}"


def _format_required_template(
    template: str,
    raw_id: str,
    *,
    field_name: str,
) -> str:
    cleaned = str(raw_id or "").strip()
    if not cleaned:
        raise ValueError(f"{field_name} is required")
    return template.format(**{field_name: cleaned})


def session_map_hash_key(key_prefix: str, identity_key: str) -> str:
    """``{key_prefix}gateway:session_map:{identity_key}`` Hash。"""
    return _prefixed_key(
        key_prefix,
        GATEWAY_SESSION_MAP_HASH_TEMPLATE.format(identity_key=identity_key),
    )


def cron_jobs_hash_rel(gateway_instance_id: str) -> str:
    """``gateway:cron_jobs:{gateway_instance_id}`` Hash（相对名，经 RedisClient 加 prefix）。"""
    return _format_required_template(
        GATEWAY_CRON_JOBS_HASH_TEMPLATE,
        gateway_instance_id,
        field_name="gateway_instance_id",
    )


def cron_jobs_hash_key(key_prefix: str, gateway_instance_id: str) -> str:
    """``{key_prefix}gateway:cron_jobs:{gateway_instance_id}`` Hash。"""
    return _prefixed_key(key_prefix, cron_jobs_hash_rel(gateway_instance_id))


def leader_lock_key(key_prefix: str, channel_id: str) -> str:
    """``{key_prefix}gateway:leader:{channel_id}`` String（带 TTL）。"""
    return _prefixed_key(
        key_prefix,
        GATEWAY_LEADER_LOCK_TEMPLATE.format(channel_id=channel_id),
    )


def cron_live_channel_rel(session_id: str) -> str:
    """``gateway:cron_live:{session_id}`` Pub/Sub 频道（相对名，经 RedisClient 加 prefix）。"""
    return _format_required_template(
        GATEWAY_CRON_LIVE_CHANNEL_TEMPLATE,
        session_id,
        field_name="session_id",
    )


def cron_live_replay_key_rel(session_id: str) -> str:
    """``gateway:cron_live_replay:{session_id}`` List（相对名；短 TTL 晚订回放）。"""
    return _format_required_template(
        GATEWAY_CRON_LIVE_REPLAY_TEMPLATE,
        session_id,
        field_name="session_id",
    )


def cron_permission_hold_rel(job_id: str) -> str:
    """``gateway:cron_permission_hold:{job_id}`` String（相对名；TTL=审批窗口）。"""
    return _format_required_template(
        GATEWAY_CRON_PERMISSION_HOLD_TEMPLATE,
        job_id,
        field_name="job_id",
    )


def cron_permission_hold_by_session_rel(session_id: str) -> str:
    """``gateway:cron_permission_hold_by_session:{session_id}`` → job_id（跨进程释放）。"""
    return _format_required_template(
        GATEWAY_CRON_PERMISSION_HOLD_BY_SESSION_TEMPLATE,
        session_id,
        field_name="session_id",
    )


def cron_active_session_rel(job_id: str) -> str:
    """``gateway:cron_active_session:{job_id}`` String：该 job 正在执行的会话号。"""
    return _format_required_template(
        GATEWAY_CRON_ACTIVE_SESSION_TEMPLATE,
        job_id,
        field_name="job_id",
    )


def cron_active_session_scan_rel() -> str:
    """``gateway:cron_active_session:*``，供 collect 扫描所有进行中会话。"""
    return "gateway:cron_active_session:*"


def cron_active_sessions_hash_rel() -> str:
    """旧版整表 Hash（已废弃），保留名仅用于迁移清理。"""
    return "gateway:cron_active_sessions"
