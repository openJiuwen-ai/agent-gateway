# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Asynchronous encrypted storage for Manager-owned outbound credentials."""

from __future__ import annotations

import json
import logging

from cryptography.exceptions import InvalidTag
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from agent_gateway.common.secrets.envelope import build_envelope, parse_envelope
from agent_gateway.common.secrets.providers import Aes256GcmAlgorithm

from .credentials import A2AOutboundCredentialStore
from .errors import A2AOutboundError, A2AOutboundErrorCode

logger = logging.getLogger(__name__)

TABLE_NAME = "a2a_outbound_credential"


class DbOutboundCredentials:
    """One Manager catalogue (deployment scope) per configured scope."""

    def __init__(self, handler: Any, scope: str, cipher: Aes256GcmAlgorithm) -> None:
        if not scope or len(scope) > 100:
            raise ValueError("Invalid A2A credential deployment scope")
        self._scope = scope
        self._cipher = cipher
        self._handler = handler
        self._table = handler.get_table(TABLE_NAME)
        self._engine = handler.get_engine()
        if self._engine.dialect.name not in {"sqlite", "mysql", "postgresql"}:
            raise ValueError("Unsupported A2A credential database dialect")

    def _match(self, ref: str):
        return (self._table.c.scope == self._scope, self._table.c.credential_ref == ref)

    async def check_ready(self) -> None:
        async with self._engine.connect() as conn:
            await conn.execute(select(self._table.c.envelope).limit(0))

    def _decode(self, ref: str, envelope: str) -> str:
        parsed = parse_envelope(envelope)
        if parsed is None or parsed[0] != self._cipher.name:
            raise ValueError("Invalid credential envelope")
        scope, stored_ref, value = json.loads(self._cipher.decrypt(*parsed[1:]))
        if (scope, stored_ref) != (self._scope, ref) or not isinstance(value, str):
            raise ValueError("Credential identity does not match")
        return value

    async def get(self, ref: str | None) -> str:
        if not ref:
            return ""
        ref = A2AOutboundCredentialStore.validate_reference(ref)
        try:
            async with self._engine.connect() as conn:
                result = await conn.execute(
                    select(self._table.c.envelope).where(*self._match(ref))
                )
                envelope = result.scalar_one_or_none()
            return "" if envelope is None else self._decode(ref, envelope)
        except Exception:
            raise A2AOutboundError(A2AOutboundErrorCode.STORE_INVALID) from None

    async def import_local(self, source: A2AOutboundCredentialStore, *, apply: bool = False):
        """One-time import while writes are frozen; report only aggregate counts."""
        template = self._handler.get_table("a2a_outbound_template")
        counts = dict(ready=0, imported=0, unchanged=0, conflict=0, unavailable=0)
        async with self._transaction() as conn:
            rows = (await conn.execute(select(
                template.c.template_id, template.c.credential_ref
            ).where(template.c.credential_ref.is_not(None)))).all()
            for template_id, ref in rows:
                try:
                    A2AOutboundCredentialStore.validate_for_agent(template_id, ref)
                    value = source.get(ref)
                    if not value:
                        raise ValueError("Missing source credential")
                except (ValueError, OSError, RuntimeError):
                    counts["unavailable"] += 1
                    continue
                row = (await conn.execute(
                    select(self._table.c.envelope).where(*self._match(ref)).with_for_update()
                )).scalar_one_or_none()
                if row is not None:
                    try:
                        existing = self._decode(ref, row)
                    except (ValueError, TypeError, InvalidTag):
                        counts["unavailable"] += 1
                        continue
                    counts["unchanged" if existing == value else "conflict"] += 1
                    continue
                if not apply:
                    counts["ready"] += 1
                    continue
                await conn.execute(self._insert(ref, value))
                counts["imported"] += 1
        return counts

    def _insert(self, ref: str, value: str):
        if not value:
            raise ValueError("A2A credential cannot be empty")
        wrap, payload = self._cipher.encrypt(json.dumps([self._scope, ref, value]))
        envelope = build_envelope(self._cipher.name, wrap, payload)
        dialect = self._engine.dialect.name
        values = dict(scope=self._scope, credential_ref=ref, envelope=envelope)
        insert = {"sqlite": sqlite_insert, "mysql": mysql_insert, "postgresql": postgres_insert}
        return insert[dialect](self._table).values(**values)

    def _upsert(self, ref: str, value: str):
        statement = self._insert(ref, value)
        if self._engine.dialect.name == "mysql":
            return statement.on_duplicate_key_update(envelope=statement.inserted.envelope)
        return statement.on_conflict_do_update(
            index_elements=["scope", "credential_ref"],
            set_={"envelope": statement.excluded.envelope},
        )

    @asynccontextmanager
    async def _transaction(self):
        try:
            async with self._engine.begin() as conn:
                if conn.dialect.name == "sqlite":
                    await conn.exec_driver_sql("BEGIN IMMEDIATE")
                yield conn
        except (ValueError, A2AOutboundError):
            raise
        except Exception:
            raise A2AOutboundError(A2AOutboundErrorCode.STORE_INVALID) from None

    async def set_for_agent(self, agent_id: str, value: str) -> str:
        ref = A2AOutboundCredentialStore.reference_for(agent_id)
        async with self._transaction() as conn:
            await conn.execute(self._upsert(ref, value))
        return ref

    async def delete(self, ref: str | None) -> None:
        if ref:
            ref = A2AOutboundCredentialStore.validate_reference(ref)
            async with self._transaction() as conn:
                await conn.execute(delete(self._table).where(*self._match(ref)))

    async def write_template(
        self, template_id: str, values: dict[str, Any], operation: str,
        secret: str | None, *, full: bool,
    ) -> None:
        """Commit the catalogue row and its credential together."""
        from agent_gateway.storage.backends.db.bool_codec import normalize_boolean_columns_for_write
        from agent_gateway.storage.backends.db.datetime_codec import normalize_datetime_columns_for_write

        table = self._handler.get_table("a2a_outbound_template")
        match = table.c.template_id == template_id
        ref = A2AOutboundCredentialStore.reference_for(template_id)
        async with self._transaction() as conn:
            row = (await conn.execute(select(table.c.id).where(match).with_for_update())).first()
            if row is None and not full:
                raise ValueError("a2a outbound template not found")
            values = dict(values)
            if operation == "replace":
                await conn.execute(self._upsert(ref, secret or ""))
                values["credential_ref"] = ref
            elif operation == "clear":
                await conn.execute(delete(self._table).where(*self._match(ref)))
                values["credential_ref"] = None
            values = normalize_datetime_columns_for_write(self._handler, table.name, values)
            values = normalize_boolean_columns_for_write(self._handler, table.name, values)
            if row is None:
                values["created_at"] = values["updated_at"]
                await conn.execute(table.insert().values(template_id=template_id, **values))
            elif values:
                await conn.execute(table.update().where(match).values(**values))

    async def delete_template(self, template_id: str) -> None:
        table = self._handler.get_table("a2a_outbound_template")
        match = table.c.template_id == template_id
        ref = A2AOutboundCredentialStore.reference_for(template_id)
        async with self._transaction() as conn:
            await conn.execute(select(table.c.id).where(match).with_for_update())
            for name in ("a2a_outbound_user_state", "a2a_outbound_runtime_state"):
                state = self._handler.get_table(name)
                await conn.execute(delete(state).where(state.c.template_id == template_id))
            await conn.execute(delete(self._table).where(*self._match(ref)))
            await conn.execute(delete(table).where(match))


_backend: DbOutboundCredentials | None = None


def db_credentials_enabled() -> bool:
    import os

    from agent_gateway.enterprise import is_enterprise

    return is_enterprise() and os.getenv("GATEWAY_A2A_DB_CREDENTIALS") == "1"


async def configure_db_credentials() -> None:
    from agent_gateway.common.utils import get_config_dir
    from agent_gateway.enterprise.db.database import Database
    from agent_gateway.storage_assembly.db_connection import resolve_gateway_replicas

    import os

    global _backend
    if not db_credentials_enabled():
        return
    scope = os.getenv("GATEWAY_A2A_CREDENTIAL_SCOPE", "").strip()
    if not scope:
        raise RuntimeError("GATEWAY_A2A_CREDENTIAL_SCOPE is required")
    try:
        handler = Database.current().handler
        if resolve_gateway_replicas() > 1 and handler.get_engine().dialect.name == "sqlite":
            raise ValueError("Shared A2A credentials require a server database")
        cipher = Aes256GcmAlgorithm.from_sources(
            master_key_file=str(get_config_dir() / ".master_key")
        )
        backend = DbOutboundCredentials(handler, scope, cipher)
        await backend.check_ready()
    except Exception as exc:
        logger.error("A2A DB credential initialization failed (%s)", type(exc).__name__)
        raise RuntimeError("A2A DB credential storage initialization failed") from None
    _backend = backend


def clear_db_credentials() -> None:
    global _backend
    _backend = None


def require_db_credentials() -> DbOutboundCredentials:
    if _backend is None:
        raise A2AOutboundError(A2AOutboundErrorCode.STORE_INVALID)
    return _backend
