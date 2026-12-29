# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Gateway enterprise DB 连接。"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING, Any

from agent_gateway.storage.cleanup import wait_for_cleanup
from agent_gateway.storage.errors import StorageUnavailableError

if TYPE_CHECKING:
    from openjiuwen_runtime.foundation.security.link_profile import LinkProfile

    from agent_gateway.enterprise.db.database import Database

logger = logging.getLogger(__name__)


def resolve_gateway_replicas() -> int:
    """解析 ``GATEWAY_REPLICAS``；缺省为 1。"""
    raw = os.getenv("GATEWAY_REPLICAS")
    if raw is None or not str(raw).strip():
        return 1
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise StorageUnavailableError(f"invalid GATEWAY_REPLICAS={raw!r}") from exc
    if value < 1:
        raise StorageUnavailableError(f"invalid GATEWAY_REPLICAS={raw!r}")
    return value


def resolve_gateway_db_type() -> str:
    """解析 ``GATEWAY_DB_TYPE``（可回退 ``DB_TYPE``）；缺省 ``sqlite``。"""
    raw = os.getenv("GATEWAY_DB_TYPE") or os.getenv("DB_TYPE") or "sqlite"
    return str(raw).strip().lower() or "sqlite"


def _is_sqlite(db_type: str) -> bool:
    try:
        from openjiuwen_runtime.foundation.db.utils import is_sqlite
    except ImportError:
        return str(db_type).strip().lower() in ("sqlite", "sqlite3")
    return bool(is_sqlite(db_type))


def assert_replicas_db_compat() -> None:
    """``GATEWAY_REPLICAS > 1`` 时禁止 sqlite。"""
    replicas = resolve_gateway_replicas()
    db_type = resolve_gateway_db_type()
    if replicas > 1 and _is_sqlite(db_type):
        raise StorageUnavailableError(
            f"GATEWAY_REPLICAS={replicas} forbids sqlite; "
            "set GATEWAY_DB_TYPE to mysql or postgresql"
        )


class GatewayDbConnection:
    """绑定 ``Database`` 进程内单例。建表只在首次 ``ensure_ready`` 执行。"""

    def __init__(self, *, link_profile: LinkProfile | None = None, defer_publish: bool = False) -> None:
        self._link_profile = link_profile
        self._defer_publish = defer_publish
        self._db_obj: Database | None = None
        self._owner: object | None = None
        self._handler: Any | None = None
        self._lock = asyncio.Lock()

    async def ensure_ready(self) -> Any:
        if self._handler is not None:
            return self._handler
        async with self._lock:
            if self._handler is not None:
                return self._handler
            assert_replicas_db_compat()
            from agent_gateway.enterprise.db.database import Database

            db = Database.current()
            owner = object()
            handler = await db.acquire_storage(owner, log_prefix="gateway_storage")
            try:
                await self._validate_binding(handler)
                if not self._defer_publish:
                    db.publish_storage(owner)
            except BaseException:
                try:
                    await wait_for_cleanup(asyncio.create_task(db.release_storage(owner)))
                except (Exception, asyncio.CancelledError):
                    logger.warning("Storage binding cleanup interrupted")
                raise
            self._db_obj = db
            self._owner = owner
            self._handler = handler
            return handler

    async def _validate_binding(self, handler: Any) -> None:
        profile = self._link_profile
        if profile is None:
            return
        from openjiuwen_runtime.foundation.security.link_material_store import assert_managed_state
        from openjiuwen_runtime.foundation.security.link_profile import cert_fingerprint

        profile.current()
        await assert_managed_state(
            handler, "gateway", profile, cert_fingerprint(profile.cert_file), required=True,
        )

    def publish(self) -> None:
        """Allow direct consumers only after the assembly has succeeded."""
        if self._db_obj is None or self._owner is None:
            raise StorageUnavailableError("Storage connection is not ready")
        self._db_obj.publish_storage(self._owner)
        self._defer_publish = False

    async def close(self) -> None:
        async with self._lock:
            db, owner = self._db_obj, self._owner
            self._db_obj = None
            self._owner = None
            self._handler = None
            if db is not None and owner is not None:
                await wait_for_cleanup(asyncio.create_task(db.release_storage(owner)))


__all__ = [
    "GatewayDbConnection",
    "assert_replicas_db_compat",
    "resolve_gateway_db_type",
    "resolve_gateway_replicas",
]
