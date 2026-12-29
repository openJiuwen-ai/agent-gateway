# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""同步 Store 与 Gateway 主库之间的单线程连接。

连接绑在创建它的 event loop 上。控制面和路由 Store 的方法仍是同步的，
所以每个进程只开一条后台线程，所有 SQL 都投到这条线程上执行。
不复用 Gateway 主 loop 上的 ``Database.current()``，避免跨 loop 用同一条连接。
MySQL 族（含 MariaDB）和 PostgreSQL 都走这条连接，数据库类型由 ``team_store_db_type`` 决定。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

logger = logging.getLogger(__name__)

_START_TIMEOUT_SEC = 30.0
_CANCEL_GRACE_SEC = 1.0

_actor: "TeamStoreActor | None" = None
_actor_lock = threading.Lock()


def _gateway_db_kind() -> str:
    import os

    from agent_gateway.enterprise.db.settings import get_settings

    # 只在读取团队库配置时丢掉空密码。集群 Secret 注入的空值会挡住仓库 .env，
    # 不能放进所有 Gateway 连接共用的 load_env。
    if os.environ.get("GATEWAY_DB_PASSWORD") == "":
        os.environ.pop("GATEWAY_DB_PASSWORD", None)
    return str(get_settings().gateway_db_type or "").strip().lower()


def team_store_db_type() -> str:
    """已支持的团队数据库类型：``mysql``（含 MariaDB）或 ``postgres``。

    不是这两种数据库类型时直接失败，并写明当前 ``GATEWAY_DB_TYPE``。
    """
    from openjiuwen_runtime.foundation.db.utils import is_mysql, is_postgresql

    kind = _gateway_db_kind()
    if is_mysql(kind):
        return "mysql"
    if is_postgresql(kind):
        return "postgres"
    shown = kind or "(empty)"
    raise RuntimeError(f"unsupported team store GATEWAY_DB_TYPE={shown}")


def json_value_expr(param: str) -> str:
    """SQL for a JSON text parameter.

    PostgreSQL json columns need a cast. MariaDB rejects ``CAST(... AS json)``
    and stores these columns as text, so the MySQL family binds the text as-is.
    """
    name = str(param or "").strip().lstrip(":")
    if not name:
        raise ValueError("json parameter name is required")
    if team_store_db_type() == "postgres":
        return f"CAST(:{name} AS json)"
    return f":{name}"


def policy_enabled_value(enabled: bool) -> bool | int:
    """Bind ``enabled`` the way the shared team database stores booleans."""
    if team_store_db_type() == "postgres":
        return bool(enabled)
    return 1 if enabled else 0


# 冲突分支只重写业务列：主键与创建审计列保持首次写入的值。
_POLICY_KEY_COLUMN = "policy_id"
_POLICY_IMMUTABLE_COLUMNS = frozenset(
    {_POLICY_KEY_COLUMN, "created_at", "created_by"}
)

_QUOTA_POLICY_COLUMNS = (
    "policy_id",
    "policy_name",
    "policy_desc",
    "match_expr",
    "priority",
    "max_teams_per_user",
    "max_teammates_per_team",
    "max_teams_per_org",
    "enabled",
    "source",
    "created_at",
    "created_by",
    "updated_at",
    "updated_by",
)

_SWARMFLOW_POLICY_COLUMNS = (
    "policy_id",
    "policy_name",
    "policy_desc",
    "match_expr",
    "priority",
    "swarmflow",
    "enabled",
    "source",
    "created_at",
    "created_by",
    "updated_at",
    "updated_by",
)


def _upsert_policy_sql(
    table: str,
    columns: tuple[str, ...],
    json_columns: frozenset[str] = frozenset(),
) -> str:
    """Insert-or-replace one policy row for the shared team database.

    The column order drives both halves of the statement: ``json_columns`` go
    through ``json_value_expr`` in ``VALUES``, and every column outside
    ``_POLICY_IMMUTABLE_COLUMNS`` is rewritten by the conflict branch.
    PostgreSQL rejects ``ON DUPLICATE KEY UPDATE`` and needs JSON casts;
    MariaDB rejects ``CAST(... AS json)``, so the MySQL family keeps its upsert.
    """
    if _POLICY_KEY_COLUMN not in columns:
        raise ValueError(f"{table} upsert requires the {_POLICY_KEY_COLUMN} column")
    values = ", ".join(
        json_value_expr(name) if name in json_columns else f":{name}"
        for name in columns
    )
    insert = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({values}) "
    updatable = [name for name in columns if name not in _POLICY_IMMUTABLE_COLUMNS]
    if team_store_db_type() == "postgres":
        assignments = ", ".join(f"{name}=EXCLUDED.{name}" for name in updatable)
        return insert + (
            f"ON CONFLICT ({_POLICY_KEY_COLUMN}) DO UPDATE SET {assignments}"
        )
    assignments = ", ".join(f"{name}=VALUES({name})" for name in updatable)
    return insert + f"ON DUPLICATE KEY UPDATE {assignments}"


def upsert_policy_sql() -> str:
    """Insert or replace one ``team_quota_policy`` row for the shared database."""
    return _upsert_policy_sql(
        "team_quota_policy",
        _QUOTA_POLICY_COLUMNS,
        frozenset({"match_expr"}),
    )


def upsert_swarmflow_policy_sql() -> str:
    """Insert or replace one ``team_swarmflow_policy`` row (mirror of ``upsert_policy_sql``)."""
    return _upsert_policy_sql(
        "team_swarmflow_policy",
        _SWARMFLOW_POLICY_COLUMNS,
        frozenset({"match_expr", "swarmflow"}),
    )


def use_shared_team_store() -> bool:
    """企业版团队表是否跟 Gateway 主库走同一份库。

    数据库类型支持主库就走主库。个人版和单测里未登记的类型仍走 SQLite。
    企业版遇到未登记类型时失败，不再退回各进程自己的 SQLite。
    """
    from agent_gateway.enterprise.edition import is_enterprise

    try:
        team_store_db_type()
    except RuntimeError:
        if is_enterprise():
            raise
        return False
    return True


class TeamStoreActor:
    """进程内唯一的主库连接线程。"""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._handler: Any = None
        self._reconnecting: tuple[Any, asyncio.Task[None]] | None = None
        self._ready = False
        self._start_lock = threading.Lock()
        self._call_timeout = 35.0

    def start(self) -> None:
        """连上库并建好三张控制面表。失败时异常直接抛出。"""
        if not use_shared_team_store():
            raise RuntimeError("team control actor requires a shared team store")
        if self._ready:
            return
        with self._start_lock:
            if self._ready:
                return
            loop = asyncio.new_event_loop()
            thread = threading.Thread(
                target=self._run_loop,
                args=(loop,),
                name="team-store",
                daemon=True,
            )
            try:
                thread.start()
            except BaseException:
                loop.close()
                raise

            handler, timeout = self._start_on_loop(loop)
            self._loop, self._thread = loop, thread
            self._handler, self._call_timeout = handler, timeout
            self._ready = True

    def _start_on_loop(self, loop: asyncio.AbstractEventLoop) -> tuple[Any, float]:
        # 两个协程按提交顺序进入本轮循环。只取消跨线程 Future 会丢失迟到的连接。
        initializing: asyncio.Task | None = None

        async def initialize() -> tuple[Any, float]:
            nonlocal initializing
            initializing = asyncio.current_task()
            return await self._init()

        async def rollback() -> None:
            try:
                if initializing is not None:
                    initializing.cancel()
                    (result,) = await asyncio.gather(initializing, return_exceptions=True)
                    if not isinstance(result, BaseException):
                        await self._disconnect(result[0])
            finally:
                loop.stop()

        try:
            fut = asyncio.run_coroutine_threadsafe(initialize(), loop)
            return fut.result(timeout=_START_TIMEOUT_SEC)
        except BaseException:
            asyncio.run_coroutine_threadsafe(rollback(), loop)
            raise

    def call(self, coro_fn: Callable[[], Awaitable[Any]]) -> Any:
        """在连接线程上执行协程并等结果。"""
        if not self._ready or self._loop is None or self._thread is None:
            raise RuntimeError("Team store actor is not started")
        if threading.current_thread() is self._thread:
            raise RuntimeError(
                "TeamStoreActor.call cannot be reentered from the store thread"
            )
        running: tuple[asyncio.Task[Any] | None, Any] = (None, None)

        async def _wrapped() -> Any:
            nonlocal running
            running = asyncio.current_task(), self._handler
            return await coro_fn()

        fut = asyncio.run_coroutine_threadsafe(_wrapped(), self._loop)
        try:
            # exception() 返回操作自身的异常，只有等待超时才抛 TimeoutError。
            fut.exception(timeout=self._call_timeout)
        except TimeoutError as exc:
            self._abandon_timed_out_call(fut, *running)
            raise TimeoutError(
                f"TeamStoreActor.call timed out after {self._call_timeout:.0f}s"
            ) from exc
        return fut.result()

    def _abandon_timed_out_call(
        self, fut: Any, task: asyncio.Task[Any] | None, handler: Any
    ) -> None:
        """Cancel the in-flight query. Reconnect if it keeps the connection."""
        if task is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(task.cancel)
        else:
            fut.cancel()
        try:
            # 取消期间操作以 TimeoutError 结束，不代表宽限期耗尽。
            fut.exception(timeout=_CANCEL_GRACE_SEC)
        except TimeoutError:
            logger.warning("[TeamStore] timed out call did not cancel")
        except (asyncio.CancelledError, Exception):
            if task is None or task.done():
                logger.debug("[TeamStore] timed out call cancelled", exc_info=True)
                return
            logger.warning("[TeamStore] timed out call still running")
        else:
            return
        if handler is not None:
            self._reconnect(handler)

    def _reconnect(self, expected: Any = None) -> None:
        if self._loop is None:
            return
        reset = asyncio.run_coroutine_threadsafe(self._replace_if_current(expected), self._loop)
        try:
            reset.result(timeout=_START_TIMEOUT_SEC)
        except Exception:
            logger.exception("[TeamStore] reconnect after abandoned call failed")

    async def _replace_if_current(self, expected: Any) -> None:
        # 只在库线程检查和登记。断开旧连接期间 _handler 已清空，仍须识别同一轮替换。
        if expected is None:
            expected = self._handler
        pending = self._reconnecting
        if pending is not None:
            if pending[0] is expected:
                await asyncio.shield(pending[1])
            return
        if expected is None or self._handler is not expected:
            return
        task = asyncio.current_task()
        assert task is not None
        self._reconnecting = expected, task
        try:
            await self._replace_handler()
        finally:
            self._reconnecting = None

    async def _replace_handler(self) -> None:
        """Drop the connection a cancelled query may still hold, then connect again."""
        old = self._handler
        self._handler = None
        if old is not None:
            await self._disconnect(old)
        self._handler, self._call_timeout = await self._init()

    @staticmethod
    async def _disconnect(handler: Any) -> None:
        try:
            await handler.disconnect()
        except Exception:
            logger.exception("[TeamStore] disconnect abandoned handler failed")
            engine = getattr(handler, "engine", None)
            if engine is None:
                return
            try:
                await engine.dispose()
            except Exception:
                logger.exception("[TeamStore] dispose abandoned engine failed")

    def _run_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        with asyncio.Runner(loop_factory=lambda: loop):
            loop.run_forever()

    async def _init(self) -> tuple[Any, float]:
        from openjiuwen_runtime.foundation.db.engine_options import get_command_timeout

        from agent_gateway.config.enterprise.tables.team_control_models import (
            TEAM_CONTROL_TABLES,
        )
        from agent_gateway.config.enterprise.tables.team_quota_models import (
            TEAM_QUOTA_TABLES,
        )
        from agent_gateway.config.enterprise.tables.team_swarmflow_models import (
            TEAM_SWARMFLOW_TABLES,
        )
        from agent_gateway.enterprise.db.settings import get_settings

        cfg = get_settings()
        call_timeout = float(get_command_timeout()) + 5.0
        db_type = team_store_db_type()
        if db_type == "postgres":
            from openjiuwen_runtime.foundation.db.postgresql_handler import (
                PostgreSQLHandler,
            )

            handler = PostgreSQLHandler(
                host=str(cfg.gateway_db_host).strip(),
                port=int(cfg.gateway_db_port),
                database=str(cfg.gateway_db_name).strip(),
                schema=str(cfg.gateway_pg_schema).strip(),
                user=str(cfg.gateway_db_user).strip(),
                password=str(cfg.gateway_db_password),
            )
        else:
            from openjiuwen_runtime.foundation.db.mysql_handler import MySQLHandler

            handler = MySQLHandler(
                host=str(cfg.gateway_db_host).strip(),
                port=int(cfg.gateway_db_port),
                user=str(cfg.gateway_db_user).strip(),
                password=str(cfg.gateway_db_password),
                database=str(cfg.gateway_db_name).strip(),
            )
        try:
            await handler.init_database()
            await handler.connect()
            for table_def in (*TEAM_CONTROL_TABLES, *TEAM_QUOTA_TABLES, *TEAM_SWARMFLOW_TABLES):
                await handler.init_table(table_def)
            logger.info(
                "[TeamStore] connected %s:%s/%s",
                cfg.gateway_db_host,
                cfg.gateway_db_port,
                cfg.gateway_db_name,
            )
            return handler, call_timeout
        except BaseException:
            # 等待方也可能在建表失败后的断开过程中超时。让回滚等到清理结束。
            closing = asyncio.create_task(self._disconnect(handler))
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError:
                await closing
            raise

    @property
    def handler(self) -> Any:
        if self._handler is None:
            raise RuntimeError("Team store handler is not connected")
        return self._handler


async def run_team_store(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """Run one sync team-store call.

    ``start`` and ``call`` wait with ``fut.result()``. On the HTTP event loop
    that wait is moved to a worker thread so ``/health`` can still be served.
    Personal SQLite and callers without a running loop stay on this thread.
    """
    if not use_shared_team_store():
        return fn(*args, **kwargs)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return fn(*args, **kwargs)
    return await asyncio.to_thread(fn, *args, **kwargs)


def get_team_store_actor() -> TeamStoreActor:
    """返回已连上库的 actor。第一次调用会阻塞到建表完成。"""
    global _actor
    if _actor is not None and _actor._ready:
        return _actor
    with _actor_lock:
        if _actor is not None and _actor._ready:
            return _actor
        actor = TeamStoreActor()
        actor.start()
        _actor = actor
        return actor


def reset_team_store_actor() -> None:
    """测试用：丢掉进程内 actor，下次 ``get_team_store_actor`` 重新连接。"""
    global _actor
    with _actor_lock:
        _actor = None


def is_unique_violation(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", exc)
    args = getattr(orig, "args", ())
    if args and args[0] in (1062, "1062"):
        return True
    if "Duplicate entry" in str(orig):
        return True
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate is None:
        sqlstate = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
    return str(sqlstate or "") == "23505"


_LIST_PAGE = 500


def record_to_dict(record: Any) -> dict[str, Any]:
    """Turn one handler row into the dict shape raw SQL used to return."""
    table = getattr(record, "__table__", None)
    if table is None:
        raise TypeError("handler record has no table")
    return {column.name: getattr(record, column.name) for column in table.columns}


async def list_record_dicts(
    handler: Any,
    table_name: str,
    *,
    filters: dict[str, Any] | None = None,
    order_by: list[tuple[str, bool]] | str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Read rows through ``list_records``.

    A set limit is passed through. Without one, pages are concatenated so a
    list is not cut off at the handler default of 100.
    """
    if limit is not None:
        records = await handler.list_records(
            table_name,
            filters=filters,
            limit=limit,
            order_by=order_by,
        )
        return [record_to_dict(record) for record in records]
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        records = await handler.list_records(
            table_name,
            filters=filters,
            limit=_LIST_PAGE,
            offset=offset,
            order_by=order_by,
        )
        rows.extend(record_to_dict(record) for record in records)
        if len(records) < _LIST_PAGE:
            return rows
        offset += _LIST_PAGE


async def fetch_all(handler: Any, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    engine = handler.get_engine()
    async with engine.connect() as conn:
        result = await conn.execute(text(sql), params)
        return [dict(row) for row in result.mappings().all()]


async def fetch_one(handler: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
    rows = await fetch_all(handler, sql, params)
    return rows[0] if rows else None


async def run_tx(handler: Any, fn: Callable[[AsyncConnection], Awaitable[Any]]) -> Any:
    engine = handler.get_engine()
    async with engine.begin() as conn:
        return await fn(conn)
