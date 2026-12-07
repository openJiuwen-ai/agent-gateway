# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""实例授权的数据来源：从 Manager 库的只读视图读取授权给用户或其组织的行。

实例授权保存在 Manager 的管理库，Manager 启动时创建只读视图
``user_access_instance_grant`` 并把读取权限授予一个只读账号。本模块用这个账号连接
Manager 库，与 user-backend 今天的做法相同。

读取放在 ``InstanceGrantSource`` 这个接口后面。以后如果改成“Manager 推送、Gateway
读本地表”，只需要新增一个实现，判定规则不变。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from sqlalchemy import Column, MetaData, Table, and_, or_, select
from sqlalchemy.exc import SQLAlchemyError

from agent_gateway.enterprise.user_plane_auth.settings import UserPlaneSettings

if TYPE_CHECKING:
    from openjiuwen_runtime.foundation.db.handler import DBHandler

logger = logging.getLogger(__name__)

# Manager 发布的只读视图。列的类型随数据库不同而变化，这里只声明列名，
# 取值后的归一在判定里完成。
GRANT_VIEW = "user_access_instance_grant"
_GRANTS = Table(
    GRANT_VIEW,
    MetaData(),
    Column("cluster_id"),
    Column("subject_type"),
    Column("subject_id"),
    Column("login_policy"),
    Column("enabled"),
    Column("expires_at"),
)


class GrantsUnavailable(Exception):
    """授权数据读不到：既不能放行，也不能判定为未授权。"""


@dataclass(frozen=True)
class GrantRow:
    """视图中的一行授权。``enabled`` 和 ``expires_at`` 保持数据库返回的原样。"""

    subject_type: str
    subject_id: str
    login_policy: str
    enabled: Any
    expires_at: Any


class InstanceGrantSource(Protocol):
    """实例授权的数据来源。实现只负责取数，不负责判定。"""

    async def active_grants(
        self, user_id: str, org_ids: Collection[str] | Mapping[str, str]
    ) -> list[GrantRow]:
        """返回授权给该用户或其任一组织的行，包含已失效的行，由判定方过滤。"""
        ...


def create_manager_handler(settings: UserPlaneSettings) -> DBHandler:
    """按配置创建连接 Manager 库的句柄；配置不受支持时抛出 ``GrantsUnavailable``。"""
    # 启动时会导入本包做配置校验，所以句柄的类型在使用时才导入：
    # 没有启用用户面认证的部署可以不安装 openjiuwen_runtime。
    from openjiuwen_runtime.foundation.db.mysql_handler import MySQLHandler
    from openjiuwen_runtime.foundation.db.postgresql_handler import PostgreSQLHandler
    from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler
    from openjiuwen_runtime.foundation.db.utils import is_mysql, is_postgresql, is_sqlite

    kind = str(settings.manager_db_type or "").strip().lower()
    if is_sqlite(kind):
        return SQLiteHandler(str(settings.manager_db_sqlite_path))
    if is_mysql(kind):
        return MySQLHandler(
            host=str(settings.manager_db_host).strip(),
            port=int(settings.manager_db_port or 0),
            user=str(settings.manager_db_user or ""),
            password=str(settings.manager_db_password or ""),
            database=str(settings.manager_db_name or "").strip(),
        )
    if is_postgresql(kind):
        return PostgreSQLHandler(
            host=str(settings.manager_db_host).strip(),
            port=int(settings.manager_db_port or 0),
            database=str(settings.manager_db_name or "").strip(),
            schema=str(settings.manager_pg_schema or "public").strip(),
            user=str(settings.manager_db_user or ""),
            password=str(settings.manager_db_password or ""),
        )
    raise GrantsUnavailable(f"unsupported manager database type: {kind or '(empty)'}")


async def current_instance_id() -> str:
    """本 Gateway 所属的实例；还没有读到时返回空串。"""
    from agent_gateway.config.cluster_identity import current_cluster_identity

    return str((await current_cluster_identity()).cluster_id or "")


async def _call(provider: Callable[[], Any]) -> Any:
    """调用实例标识的提供方，兼容同步和异步两种写法。"""
    value = provider()
    if inspect.isawaitable(value):
        value = await value
    return value


class ManagerDbGrantSource:
    """读 Manager 库视图的实现。首次查询时建立连接，之后复用。"""

    def __init__(
        self,
        settings: UserPlaneSettings,
        *,
        handler: DBHandler | None = None,
        instance_id: Callable[[], Awaitable[str]] = current_instance_id,
    ) -> None:
        self._settings = settings
        self._instance_id = instance_id
        self._handler = handler
        self._ready = asyncio.Lock()

    async def active_grants(self, user_id: str, org_ids: Collection[str] | Mapping[str, str]) -> list[GrantRow]:
        cluster_id = str(await _call(self._instance_id) or "").strip()
        if not cluster_id:
            # 不知道自己属于哪个实例就无法筛选授权，按数据不可用处理。
            raise GrantsUnavailable("instance identity is not loaded")
        handler = await self._ensure_handler()
        # 实例条件对两个主体分支都必须成立，否则别的实例上的组织授权会被当成本实例的。
        subject = and_(_GRANTS.c.subject_type == "user", _GRANTS.c.subject_id == user_id)
        orgs = list(org_ids)
        if orgs:
            subject = or_(
                subject,
                and_(_GRANTS.c.subject_type == "org", _GRANTS.c.subject_id.in_(orgs)),
            )
        statement = select(
            _GRANTS.c.subject_type,
            _GRANTS.c.subject_id,
            _GRANTS.c.login_policy,
            _GRANTS.c.enabled,
            _GRANTS.c.expires_at,
        ).where(and_(_GRANTS.c.cluster_id == cluster_id, subject))
        try:
            async with asyncio.timeout(self._settings.manager_db_query_timeout_s):
                async with handler.engine.connect() as connection:
                    result = await connection.execute(statement)
                    # 取行要在连接归还之前完成，并且计入查询超时。
                    rows = [GrantRow(**dict(row)) for row in result.mappings().all()]
        except (SQLAlchemyError, TimeoutError, OSError) as exc:
            # 只记录异常类名；数据库错误文本里可能带有连接信息。
            raise GrantsUnavailable(type(exc).__name__) from exc
        return rows

    async def _ensure_handler(self) -> DBHandler:
        async with self._ready:
            if self._handler is not None and getattr(self._handler, "engine", None) is not None:
                return self._handler
            handler = self._handler or create_manager_handler(self._settings)
            # 只建连。不调用 init_database()：它执行建库、建 schema 的 DDL，适用于
            # Gateway 自己的库；Manager 库由 Manager 管理，这里用的是只读账号。
            try:
                await handler.connect()
            except Exception as exc:  # noqa: BLE001 - 任何建连失败都归为数据不可用
                raise GrantsUnavailable(type(exc).__name__) from exc
            if getattr(handler, "engine", None) is None:
                raise GrantsUnavailable("manager database engine is not ready")
            self._handler = handler
            return handler

    async def aclose(self) -> None:
        """断开与 Manager 库的连接；下一次查询会重新建立。"""
        async with self._ready:
            handler, self._handler = self._handler, None
        if handler is not None:
            try:
                await handler.disconnect()
            except Exception:  # noqa: BLE001 - 关闭失败只记录，不影响调用方
                logger.warning("[UserPlane] manager database close failed", exc_info=True)


__all__ = [
    "GRANT_VIEW",
    "GrantRow",
    "GrantsUnavailable",
    "InstanceGrantSource",
    "ManagerDbGrantSource",
    "create_manager_handler",
    "current_instance_id",
]
