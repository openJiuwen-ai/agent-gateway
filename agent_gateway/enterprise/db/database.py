# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""企业库 ``Database``：连接创建与进程内单例。"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, ClassVar

from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.db.mysql_handler import MySQLHandler
from openjiuwen_runtime.foundation.db.postgresql_handler import PostgreSQLHandler
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler
from openjiuwen_runtime.foundation.db.utils import is_mysql, is_postgresql, is_sqlite

from agent_gateway.config.enterprise.tables.table_init import init_all_tables
from agent_gateway.enterprise.db.settings import Settings, get_settings
from agent_gateway.storage.cleanup import wait_for_cleanup
from agent_gateway.storage.errors import StorageUnavailableError

logger = logging.getLogger(__name__)

# gateway/enterprise/db/database.py → parents[3] = 仓库根（相对 sqlite 路径兜底）
_DEFAULT_RELATIVE_ROOT = Path(__file__).resolve().parents[3]


class Database:
    """企业库连接：解析路径、创建 ``DBHandler``、进程内单例。"""

    _current: ClassVar[Database | None] = None

    def __init__(
        self,
        cfg: Settings | Any | None = None,
        *,
        relative_root: Path | None = None,
    ) -> None:
        self._cfg = cfg
        self._relative_root = relative_root if relative_root is not None else _DEFAULT_RELATIVE_ROOT
        self._handler: DBHandler | None = None
        self.tables_registered = False
        self._ready_lock = asyncio.Lock()
        self._storage_users: set[object] = set()
        self._storage_created = False
        self._pending_owner: object | None = None
        self._released = False

    @classmethod
    def current(cls) -> Database:
        """进程内唯一企业库实例。"""
        if cls._current is None:
            cls._current = cls()
        return cls._current

    @classmethod
    async def release(cls) -> None:
        """断连时释放连接池。"""
        db = cls._current
        if db is not None:
            async with db._ready_lock:
                await db._close_locked()
                # A waiter may already hold a reference to the old singleton.
                db._released = True
                if cls._current is db:
                    cls._current = None

    @property
    def settings(self) -> Settings | Any:
        return self._cfg or get_settings()

    @property
    def handler(self) -> DBHandler:
        self._check_available()
        if self._handler is None:
            raise RuntimeError(
                "Database handler is not initialized; call ensure_ready first."
            )
        return self._handler

    def resolve_sqlite_path(self) -> Path:
        cfg = self.settings
        raw_path = Path(str(cfg.gateway_sqlite_path or "").strip()).expanduser()
        if raw_path.is_absolute():
            return raw_path.resolve()

        data_dir = os.getenv("JIUWENCLAW_DATA_DIR", "").strip()
        if data_dir:
            return (Path(data_dir) / raw_path).resolve()

        if self._relative_root is not None:
            return (self._relative_root / raw_path).resolve()

        return raw_path.resolve()

    def config_summary(self) -> dict[str, Any]:
        cfg = self.settings
        db_type = str(cfg.gateway_db_type or "").strip().lower() or "sqlite"
        if is_sqlite(db_type):
            result = {
                "db_type": db_type,
                "sqlite_path": str(self.resolve_sqlite_path()),
            }
        else:
            result = {
                "db_type": db_type,
                "host": cfg.gateway_db_host,
                "port": cfg.gateway_db_port,
                "database": cfg.gateway_db_name,
            }
        if is_postgresql(db_type):
            result["schema"] = cfg.gateway_pg_schema
        return result

    def _create_sqlite_handler(self) -> SQLiteHandler:
        db_path = self.resolve_sqlite_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        return SQLiteHandler(str(db_path.as_posix()))

    def _create_mysql_handler(self) -> MySQLHandler:
        cfg = self.settings
        try:
            return MySQLHandler(
                host=str(cfg.gateway_db_host).strip(),
                port=int(cfg.gateway_db_port),
                user=str(cfg.gateway_db_user).strip(),
                password=str(cfg.gateway_db_password),
                database=str(cfg.gateway_db_name).strip(),
            )
        except (TypeError, ValueError) as e:
            logger.exception("Invalid MySQL database configuration.")
            raise ValueError("Invalid MySQL database configuration.") from e

    def _create_pg_handler(self) -> PostgreSQLHandler:
        cfg = self.settings
        try:
            return PostgreSQLHandler(
                host=str(cfg.gateway_db_host).strip(),
                port=int(cfg.gateway_db_port),
                database=str(cfg.gateway_db_name).strip(),
                schema=str(cfg.gateway_pg_schema).strip(),
                user=str(cfg.gateway_db_user).strip(),
                password=str(cfg.gateway_db_password),
            )
        except (TypeError, ValueError) as e:
            logger.exception("Invalid PostgreSQL database configuration.")
            raise ValueError("Invalid PostgreSQL database configuration.") from e

    def create_handler(self) -> DBHandler:
        """根据配置创建 ``DBHandler`` 并缓存在本实例上。"""
        self._check_available()
        return self._create_handler()

    def _check_available(self) -> None:
        if self._ready_lock.locked() or self._pending_owner is not None or self._released:
            raise StorageUnavailableError("Database handler is not available for direct access")

    def _create_handler(self) -> DBHandler:
        if self._handler is not None:
            return self._handler

        cfg = self.settings
        db_type = str(cfg.gateway_db_type or "").strip().lower() or "sqlite"
        logger.info("Using database: %s", db_type)

        if is_sqlite(db_type):
            self._handler = self._create_sqlite_handler()
        elif is_mysql(db_type):
            self._handler = self._create_mysql_handler()
        elif is_postgresql(db_type):
            self._handler = self._create_pg_handler()
        else:
            raise ValueError(
                f"Unsupported db_type: {db_type}. Use 'sqlite', 'mysql' or 'postgresql'."
            )

        return self._handler

    async def ensure_ready(
        self,
        *,
        log_prefix: str = "",
    ) -> DBHandler:
        """连接数据库并注册 Gateway 表定义（进程内幂等、并发安全）。"""
        async with self._ready_lock:
            return await self._ready_locked(log_prefix)

    async def acquire_storage(self, owner: object, *, log_prefix: str = "") -> DBHandler:
        """Reserve a new handler through validation, or borrow a published one."""
        async with self._ready_lock:
            created = self._handler is None
            handler = await self._ready_locked(log_prefix)
            if created:
                self._storage_created = True
                self._pending_owner = owner
            self._storage_users.add(owner)
            return handler

    def publish_storage(self, owner: object) -> None:
        if owner not in self._storage_users:
            raise StorageUnavailableError("Storage connection is no longer active")
        if self._pending_owner is owner:
            self._pending_owner = None

    async def release_storage(self, owner: object) -> None:
        async with self._ready_lock:
            if owner not in self._storage_users:
                return
            self._storage_users.remove(owner)
            if not self._storage_users and self._storage_created:
                await self._close_locked()

    async def _ready_locked(self, log_prefix: str) -> DBHandler:
        if self._released or self._pending_owner is not None:
            raise StorageUnavailableError("Database is not available for reuse")
        if self._handler is not None:
            if not self.tables_registered:
                raise StorageUnavailableError("Close the uninitialized database handler before use")
            return self._handler

        handler = self._create_handler()
        try:
            await handler.init_database()
            await handler.connect()
            await init_all_tables(handler)
            prefix = f"[{log_prefix}] " if log_prefix else ""
            logger.info("%sdatabase handler ready: %s", prefix, self.config_summary())
            self.tables_registered = True
            return handler
        except BaseException:
            try:
                await self._close_locked()
            except (Exception, asyncio.CancelledError):
                logger.warning("Database initialization cleanup interrupted")
            raise

    async def close(self) -> None:
        """断开连接并释放 handler（CLI / 短生命周期脚本应在 event loop 关闭前调用）。"""
        async with self._ready_lock:
            await self._close_locked()

    async def _close_locked(self) -> None:
        if self._storage_users:
            raise StorageUnavailableError("Database is in use by storage")
        if self._handler is None:
            return
        try:
            await wait_for_cleanup(asyncio.create_task(self._handler.disconnect()))
        except Exception:
            logger.warning("Database disconnect failed")
        finally:
            self._handler = None
            self.tables_registered = False
            self._pending_owner = None
            self._storage_created = False


__all__ = (
    "Database",
)
