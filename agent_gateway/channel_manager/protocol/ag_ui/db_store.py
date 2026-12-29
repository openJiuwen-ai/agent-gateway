# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Transactional AG-UI thread ownership on the existing Gateway database."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import anyio
from sqlalchemy import Insert, func, inspect, select
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from agent_gateway.storage.errors import StorageUnavailableError

from .store import (
    AGUIError, Claim, ClaimLostError, Snapshot, ThreadKey,
    ensure_available, new_request_id, new_snapshot,
)

logger = logging.getLogger(__name__)
_T = TypeVar("_T")
_CLAIM_CLEANUP_TIMEOUT = 5.0


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def _digest(encoded_key: str) -> str:
    # Bound the index length without folding case or trimming application IDs.
    return hashlib.sha256(encoded_key.encode("ascii")).hexdigest()


def _thread_identity(key: ThreadKey) -> str:
    return _json([1, key.principal, key.thread_id])


def _encode_snapshot(snapshot: Snapshot) -> str:
    return _json({**snapshot, "schema_version": 1})


def _decode_snapshot(raw: str) -> Snapshot:
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, RecursionError) as exc:
        raise StorageUnavailableError("invalid AG-UI snapshot") from exc
    version = data.pop("schema_version", None) if isinstance(data, dict) else None
    if type(version) is not int or version != 1:
        raise StorageUnavailableError("unsupported AG-UI snapshot version")
    session_id = data.get("session_id", "")
    if (not isinstance(data.get("create_token"), str) or not data["create_token"]
            or session_id is not None and (not isinstance(session_id, str) or not session_id)
            or not isinstance(data.get("messages"), list) or not isinstance(data.get("pending"), list)
            or not isinstance(data.get("blocked"), bool) or "request_id" in data):
        raise StorageUnavailableError("invalid AG-UI snapshot")
    return data


def _error_code(exc: DBAPIError) -> str:
    orig = exc.orig
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return str(code or getattr(orig, "sqlite_errorcode", None) or (orig.args[0] if orig.args else ""))


class _RunConflict(Exception):
    """A run insert hit a unique key. Verify the identity after rollback."""


class DbThreadStore:
    """One short transaction per operation. Never hold a connection across SSE."""

    def __init__(self, handler: Any) -> None:
        self._engine = handler.get_engine()
        self._threads = handler.get_table("ag_ui_threads")
        self._runs = handler.get_table("ag_ui_runs")
        self._owner = os.getenv("POD_NAME") or os.getenv("HOSTNAME")

    async def check_ready(self) -> None:
        """Check both tables and their actual primary keys before accepting traffic."""
        async with self._engine.connect() as conn:
            for table in (self._threads, self._runs):
                await conn.execute(select(table).limit(0))
                pk = await conn.run_sync(
                    lambda sync_conn: inspect(sync_conn).get_pk_constraint(table.name, schema=table.schema)
                )
                if pk["constrained_columns"] != list(table.primary_key.columns.keys()):
                    raise StorageUnavailableError(f"unexpected primary key on {table.name}")

    async def _write(self, operation: Callable[[AsyncConnection], Awaitable[_T]]) -> _T:
        for attempt in range(3):
            try:
                async with self._engine.begin() as conn:
                    return await operation(conn)
            except DBAPIError as exc:
                # Only retry server-aborted transactions, never an uncertain COMMIT.
                if (attempt == 2 or exc.connection_invalidated
                        or _error_code(exc) not in {"40001", "40P01", "1213"}):
                    raise
                await asyncio.sleep(0.01 * (attempt + 1))

    async def _read(
        self, conn: AsyncConnection, identity: str, *, lock: bool = False,
    ) -> tuple[Snapshot, str | None]:
        columns = self._threads.c
        query = select(columns.key_json, columns.snapshot_json, columns.active_request_id).where(
            columns.thread_key == _digest(identity)
        )
        row = (await conn.execute(query.with_for_update() if lock else query)).one_or_none()
        if row is None:
            raise AGUIError("thread not found", "THREAD_NOT_FOUND", 404)
        if row.key_json != identity:
            raise StorageUnavailableError("AG-UI thread key mismatch")
        return _decode_snapshot(row.snapshot_json), row.active_request_id

    async def load(self, key: ThreadKey) -> tuple[Snapshot, str | None]:
        async with self._engine.connect() as conn:
            return await self._read(conn, _thread_identity(key))

    def _insert_if_absent(self, thread_key: str, identity: str) -> Insert:
        # Materialize a lockable row even on the very first concurrent POST.
        table = self._threads
        dialect = self._engine.dialect.name
        if dialect in {"mysql", "mariadb"}:
            stmt = mysql.insert(table).on_duplicate_key_update(thread_key=table.c.thread_key)
        elif dialect in {"postgresql", "sqlite"}:
            insert = postgresql.insert if dialect == "postgresql" else sqlite.insert
            stmt = insert(table).on_conflict_do_nothing(index_elements=[table.c.thread_key])
        else:
            raise StorageUnavailableError("unsupported AG-UI database dialect")
        return stmt.values(
            thread_key=thread_key, key_json=identity, snapshot_json=_encode_snapshot(new_snapshot()),
            revision=0, updated_at=func.now(),
        )

    async def _insert_run(self, conn: AsyncConnection, **values: str) -> None:
        runs = self._runs
        if self._engine.dialect.name == "sqlite":
            # pysqlite3 may report only SQLITE_CONSTRAINT. Target the run key
            # explicitly so other integrity failures still abort the request.
            stmt = sqlite.insert(runs).values(**values, created_at=func.now())
            result = await conn.execute(stmt.on_conflict_do_nothing(index_elements=[runs.c.run_key]))
            if result.rowcount == 0:
                raise _RunConflict
            return

        try:
            await conn.execute(runs.insert().values(**values, created_at=func.now()))
        except IntegrityError as exc:
            if _error_code(exc) not in {"23505", "1062"}:
                raise
            raise _RunConflict from exc

    async def claim(self, key: ThreadKey, run_id: str) -> Claim:
        identity = _thread_identity(key)
        thread_key = _digest(identity)
        run_key = _digest(_json([1, key.principal, key.thread_id, run_id]))
        run_id_json = _json(run_id)
        request_id = new_request_id()
        threads, runs = self._threads, self._runs
        candidate: Claim | None = None

        async def reserve(conn: AsyncConnection) -> Claim:
            nonlocal candidate
            candidate = None
            await conn.execute(self._insert_if_absent(thread_key, identity))
            snapshot, active = await self._read(conn, identity, lock=True)
            ensure_available(snapshot, active)
            await self._insert_run(
                conn, run_key=run_key, thread_key=thread_key, run_id_json=run_id_json,
                request_id=request_id,
            )
            result = await conn.execute(threads.update().where(
                threads.c.thread_key == thread_key, threads.c.active_request_id.is_(None),
            ).values(
                active_request_id=request_id, owner_pod=self._owner, claimed_at=func.now(),
                revision=threads.c.revision + 1, updated_at=func.now(),
            ))
            if result.rowcount != 1:
                raise ClaimLostError()
            candidate = Claim(key, request_id, snapshot)
            return candidate

        async def confirmed(owner: Claim) -> bool:
            # The transaction body completed, but the COMMIT reply may be lost.
            # Read both rows together. A run record alone cannot prove ownership.
            async with self._engine.connect() as conn:
                row = (await conn.execute(
                    select(threads.c.key_json, threads.c.snapshot_json, threads.c.active_request_id,
                           runs.c.run_id_json, runs.c.request_id)
                    .join_from(threads, runs, threads.c.thread_key == runs.c.thread_key)
                    .where(threads.c.thread_key == thread_key, runs.c.run_key == run_key)
                )).one_or_none()
            return (row is not None and row.key_json == identity and row.run_id_json == run_id_json
                    and row.request_id == request_id and row.active_request_id == request_id
                    and _decode_snapshot(row.snapshot_json) == owner.snapshot)

        async def reserve_or_recover() -> Claim:
            try:
                return await self._write(reserve)
            except Exception:
                if candidate is None or not await confirmed(candidate):
                    raise
                return candidate

        try:
            return await reserve_or_recover()
        except asyncio.CancelledError:
            # Cancellation can also interrupt the ordinary COMMIT read-back.
            # The caller has no token yet and has never dispatched this request.
            if candidate is not None:
                try:
                    with anyio.fail_after(_CLAIM_CLEANUP_TIMEOUT, shield=True):
                        if await confirmed(candidate):
                            await self.save(candidate, candidate.snapshot, release=True)
                except Exception as exc:
                    logger.warning("AG-UI cancelled claim cleanup unconfirmed request_id=%s error=%s",
                                   request_id, type(exc).__name__)
            raise
        except _RunConflict as exc:
            async with self._engine.connect() as conn:
                stored = (await conn.execute(select(runs.c.thread_key, runs.c.run_id_json).where(
                    runs.c.run_key == run_key
                ))).one_or_none()
            if stored != (thread_key, run_id_json):
                raise StorageUnavailableError("AG-UI run key mismatch") from exc
            raise AGUIError("runId has already been submitted", "DUPLICATE_RUN", 409) from exc

    async def save(self, claim: Claim, snapshot: Snapshot, *, release: bool = False) -> None:
        table = self._threads
        identity = _thread_identity(claim.key)
        update = table.update().where(
            table.c.thread_key == _digest(identity),
            table.c.active_request_id == claim.request_id,
        ).values(snapshot_json=_encode_snapshot(snapshot), revision=table.c.revision + 1, updated_at=func.now())
        if release:
            update = update.values(active_request_id=None, owner_pod=None, claimed_at=None)

        async def persist(conn: AsyncConnection) -> None:
            result = await conn.execute(update)
            if result.rowcount != 1:
                raise ClaimLostError()

        await self._write(persist)
