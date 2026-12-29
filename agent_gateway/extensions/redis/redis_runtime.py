# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Gateway 进程内 Redis 生命周期：配置解析、连接、健康检查（§3.3.4）。

``deployment_mode=standalone`` 或未成功连上 Redis 时，不发布客户端；业务模块可通过
``get_gateway_redis_client()`` 判空后回退本地实现。
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import os
import uuid
from importlib.metadata import entry_points
from typing import Any

from agent_gateway.enterprise import is_enterprise
from agent_gateway.extensions.redis.redis_client import RedisConfig

logger = logging.getLogger(__name__)

_GATEWAY_REDIS_EP_GROUP = "gateway.redis"
_DEFAULT_GATEWAY_REDIS_EP_NAME = "redis"


def _load_gateway_redis_client_class():
    """从 entry-points 解析 Redis 客户端类；缺失或加载失败时使用内置 RedisClient。"""
    name = (os.getenv("GATEWAY_REDIS_PLUGIN_NAME") or _DEFAULT_GATEWAY_REDIS_EP_NAME).strip()
    name = name or _DEFAULT_GATEWAY_REDIS_EP_NAME

    eps = ()
    try:
        eps = tuple(entry_points(group=_GATEWAY_REDIS_EP_GROUP))
    except Exception as exc:
        logger.debug("[GatewayRedis] entry_points(group=%s): %s", _GATEWAY_REDIS_EP_GROUP, exc)

    for ep in eps:
        if ep.name != name:
            continue
        try:
            cls = ep.load()
            logger.debug("[GatewayRedis] client impl entry-point %s=%s", name, getattr(ep, "value", ep))
            return cls
        except Exception as exc:
            logger.warning(
                "[GatewayRedis] entry-point %s load failed: %s; fall back to builtin RedisClient",
                getattr(ep, "value", ep),
                exc,
            )
            break

    module = importlib.import_module("agent_gateway.extensions.redis.redis_client")
    return getattr(module, "RedisClient")


_MAX_START_PINGS = 3
_MAX_CONSECUTIVE_HEALTH_FAILURES = 3

_redis_client: Any | None = None
_declared_deployment_mode: str = "standalone"
_gateway_instance_id: str | None = None
_redis_degraded: bool = False
_consecutive_ping_failures: int = 0

_health_task: asyncio.Task[None] | None = None


def get_declared_deployment_mode() -> str:
    return _declared_deployment_mode


def get_effective_distributed_redis_active() -> bool:
    """分布式或主备模式下 Redis 已连接且未因健康检查降级。"""
    return _redis_client is not None and not _redis_degraded


def get_gateway_instance_id() -> str | None:
    return _gateway_instance_id


def is_redis_degraded() -> bool:
    return _redis_degraded


def get_gateway_redis_client() -> Any | None:
    """供 SessionMap / Cron 等后续接入；单机模式或未初始化时为 ``None``。"""
    if not get_effective_distributed_redis_active():
        return None
    return _redis_client


def get_gateway_redis_client_if_open() -> Any | None:
    """返回已 ``open`` 成功的 Redis 客户端（最佳努力）。

    与 :func:`get_gateway_redis_client` 的差异：不要求
    ``get_effective_distributed_redis_active()``（健康检查 degraded 时仍可用）。
    ``deployment_mode=standalone`` 未初始化 Redis 时仍为 ``None``。

    供 cron live 跨副本扇出等「有则用、无则本机降级」的路径。
    """
    return _redis_client


async def _ping_with_retries(client: Any, *, attempts: int) -> bool:
    for i in range(attempts):
        if await client.ping():
            return True
        if i + 1 < attempts:
            await asyncio.sleep(0.3)
    return False


async def _health_loop(client: Any, interval_s: float) -> None:
    global _consecutive_ping_failures, _redis_degraded
    while True:
        await asyncio.sleep(interval_s)
        if client is not _redis_client:
            return
        ok = await client.ping()
        if client is not _redis_client:
            return
        if ok:
            _consecutive_ping_failures = 0
            if _redis_degraded:
                logger.info("[GatewayRedis] ping recovered; clearing degraded flag")
            _redis_degraded = False
            continue
        _consecutive_ping_failures += 1
        logger.warning(
            "[GatewayRedis] health ping failed (%s/%s)",
            _consecutive_ping_failures,
            _MAX_CONSECUTIVE_HEALTH_FAILURES,
        )
        if _consecutive_ping_failures >= _MAX_CONSECUTIVE_HEALTH_FAILURES:
            _redis_degraded = True
            logger.error(
                "[GatewayRedis] degraded: %s consecutive ping failures (§3.3.6)",
                _MAX_CONSECUTIVE_HEALTH_FAILURES,
            )


async def _start_redis_health(client: Any, interval: int) -> asyncio.Task[None] | None:
    """Only a successfully opened and probed client gets a health task."""
    try:
        await client.open()
    except ImportError:
        logger.exception(
            "[GatewayRedis] Redis package missing; install optional extra redis (e.g. pip install 'jiuwenswarm[redis]')"
        )
        return None
    if not await _ping_with_retries(client, attempts=_MAX_START_PINGS):
        logger.error(
            "[GatewayRedis] Redis unreachable after %s pings; degraded to no Redis (§3.3.6)",
            _MAX_START_PINGS,
        )
        return None

    health = _health_loop(client, float(interval))
    try:
        return asyncio.create_task(health, name="gateway-redis-health")
    except BaseException:
        health.close()
        raise


async def init_gateway_redis_from_config(full_cfg: dict[str, Any] | None) -> None:
    """在读取完整 ``get_config()`` 后调用；失败时按 §3.3.6 降级为无 Redis。"""
    global _redis_client, _declared_deployment_mode, _gateway_instance_id, _health_task

    await shutdown_gateway_redis()

    cfg_in = full_cfg if isinstance(full_cfg, dict) else {}
    gw = cfg_in.get("gateway")
    gw = gw if isinstance(gw, dict) else {}
    declared = str(gw.get("deployment_mode") or "standalone").strip().lower()
    _declared_deployment_mode = (
        declared
        if declared in ("standalone", "active-standby", "distributed")
        else "standalone"
    )

    iid = str(gw.get("instance_id") or "").strip()
    # active-standby / distributed 都需要 instance_id 标识（主备选主 / 多副本区分）
    if _declared_deployment_mode in ("active-standby", "distributed"):
        _gateway_instance_id = iid or uuid.uuid4().hex
        if not iid:
            logger.info("[GatewayRedis] gateway.instance_id unset; generated %s", _gateway_instance_id)
    else:
        _gateway_instance_id = iid if iid else None

    # 仅 standalone 跳过 Redis init；active-standby / distributed 都需要连 Redis
    if _declared_deployment_mode == "standalone":
        logger.info(
            "[GatewayRedis] deployment_mode=standalone; skip Redis init (§3.3.4) "
            "(multi-replica cron live fanout requires distributed|active-standby)"
        )
        return

    # 企业版特性：仅企业版开启时启用主备 Redis
    if not is_enterprise():
        logger.warning(
            "[GatewayRedis] deployment_mode=%s but not enterprise edition; skip Redis init",
            _declared_deployment_mode,
        )
        return

    r_cfg = RedisConfig.from_mapping(cfg_in.get("redis") if isinstance(cfg_in.get("redis"), dict) else {})
    redis_client_cls = _load_gateway_redis_client_class()
    client = redis_client_cls(r_cfg)
    try:
        task = await _start_redis_health(client, r_cfg.health_check_interval)
    except BaseException:
        try:
            await client.close()
        except Exception:
            logger.exception("[GatewayRedis] failed to close uninitialized client")
        raise
    if task is None:
        await client.close()
        return

    _redis_client, _health_task = client, task
    logger.info(
        "[GatewayRedis] connected host=%s port=%s instance_id=%s",
        r_cfg.host,
        r_cfg.port,
        _gateway_instance_id,
    )


async def shutdown_gateway_redis() -> None:
    global _redis_client
    global _health_task
    global _redis_degraded
    global _consecutive_ping_failures

    # Detach before awaiting so no consumer can borrow a closing client.
    task, client = _health_task, _redis_client
    _health_task = None
    _redis_client = None
    _redis_degraded = False
    _consecutive_ping_failures = 0
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.debug("[GatewayRedis] task join: %s", exc)
    if client is not None:
        await client.close()
