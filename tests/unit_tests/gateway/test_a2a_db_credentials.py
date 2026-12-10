# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Behavior tests for the outbound credential store on a real database."""

import asyncio
from contextlib import asynccontextmanager
from secrets import token_bytes
from datetime import datetime, timezone

import pytest
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler
from sqlalchemy import select, update
from sqlalchemy.orm import DeclarativeBase
from openjiuwen_runtime.foundation.db import sqlalchemy_handler

from agent_gateway.common.secrets.providers import Aes256GcmAlgorithm
from agent_gateway.config.enterprise.tables.a2a_models import (
    A2A_OUTBOUND_CREDENTIAL_TABLE_DEF,
    A2A_OUTBOUND_RUNTIME_STATE_TABLE_DEF,
    A2A_OUTBOUND_USER_STATE_TABLE_DEF,
)
from agent_gateway.config.enterprise.tables.template_models import A2A_OUTBOUND_TEMPLATE_TABLE_DEF
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.db_credentials import (
    TABLE_NAME,
    DbOutboundCredentials,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.errors import (
    A2AOutboundError,
    A2AOutboundErrorCode,
)


@asynccontextmanager
async def database(path):
    class TestBase(DeclarativeBase):
        pass

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sqlalchemy_handler, "Base", TestBase)
        handler = SQLiteHandler(str(path))
        await handler.init_database()
        await handler.connect()
        try:
            for table in (
                A2A_OUTBOUND_CREDENTIAL_TABLE_DEF, A2A_OUTBOUND_TEMPLATE_TABLE_DEF,
                A2A_OUTBOUND_RUNTIME_STATE_TABLE_DEF, A2A_OUTBOUND_USER_STATE_TABLE_DEF,
            ):
                await handler.init_table(table)
            yield handler
        finally:
            await handler.disconnect()

@pytest.mark.asyncio
async def test_encrypted_store_shares_state_and_isolates_scopes(tmp_path):
    path = tmp_path / "shared.sqlite3"
    cipher = Aes256GcmAlgorithm(token_bytes(32))
    async with database(path) as handler:
        first = DbOutboundCredentials(handler, "deployment-a", cipher)
        other = DbOutboundCredentials(handler, "deployment-b", cipher)
        await first.check_ready()
        ref = await first.set_for_agent("agent", "synthetic value")
        assert await other.get(ref) == ""
        await other.set_for_agent("agent", "other value")
        table = handler.get_table(TABLE_NAME)
        async with handler.get_engine().connect() as conn:
            values = (await conn.execute(select(table.c.envelope))).scalars().all()
        assert len(values) == 2
        assert all(v.startswith("ENC:v1:aes256gcm:") for v in values)
        assert all("synthetic value" not in v and "other value" not in v for v in values)

    async with database(path) as reopened:
        first = DbOutboundCredentials(reopened, "deployment-a", cipher)
        assert await first.get(ref) == "synthetic value"
        await first.delete(ref)
        assert await first.get(ref) == ""
        assert await DbOutboundCredentials(reopened, "deployment-b", cipher).get(ref) == "other value"


@pytest.mark.asyncio
async def test_two_writers_can_create_the_same_key(tmp_path):
    async with database(tmp_path / "shared.sqlite3") as handler:
        cipher = Aes256GcmAlgorithm(token_bytes(32))
        one = DbOutboundCredentials(handler, "shared", cipher)
        two = DbOutboundCredentials(handler, "shared", cipher)
        refs = await asyncio.gather(
            one.set_for_agent("agent", "first"),
            two.set_for_agent("agent", "second"),
        )
        assert refs[0] == refs[1]
        assert await two.get(refs[0]) in {"first", "second"}


@pytest.mark.asyncio
async def test_wrong_key_and_plaintext_fail_closed(tmp_path):
    async with database(tmp_path / "shared.sqlite3") as handler:
        key = token_bytes(32)
        cipher = Aes256GcmAlgorithm(key)
        store = DbOutboundCredentials(handler, "shared", cipher)
        ref = await store.set_for_agent("agent", "synthetic")
        wrong_key = bytes([key[0] ^ 1]) + key[1:]
        wrong = DbOutboundCredentials(handler, "shared", Aes256GcmAlgorithm(wrong_key))
        with pytest.raises(A2AOutboundError) as error:
            await wrong.get(ref)
        assert error.value.code == A2AOutboundErrorCode.STORE_INVALID
        assert await store.get(ref) == "synthetic"

        async with handler.get_engine().begin() as conn:
            table = handler.get_table(TABLE_NAME)
            await conn.execute(update(table).values(envelope="sample plaintext"))
        with pytest.raises(A2AOutboundError) as error:
            await store.get(ref)
        assert error.value.code == A2AOutboundErrorCode.STORE_INVALID


@pytest.mark.asyncio
async def test_template_and_credential_commit_and_roll_back_together(tmp_path):
    async with database(tmp_path / "shared.sqlite3") as handler:
        store = DbOutboundCredentials(handler, "shared", Aes256GcmAlgorithm(token_bytes(32)))
        values = {
            "template_name": "agent", "source_url": "https://example.test",
            "card_path": "/card", "agent_card": {}, "card_fingerprint": "fixture",
            "card_revision": 1, "selected_interface": {},
            "connect_timeout_seconds": 5, "sync_wait_seconds": 5,
            "updated_at": datetime.now(timezone.utc),
        }
        await store.write_template("agent", values, "replace", "old", full=True)
        table = handler.get_table("a2a_outbound_template")
        async with handler.get_engine().begin() as conn:
            ref = (await conn.execute(select(table.c.credential_ref))).scalar_one()
            await conn.exec_driver_sql(
                "CREATE TRIGGER reject_template BEFORE UPDATE ON a2a_outbound_template "
                "BEGIN SELECT RAISE(ABORT, 'fixture failure'); END"
            )
        assert await store.get(ref) == "old"
        with pytest.raises(A2AOutboundError, match="A2A"):
            await store.write_template("agent", values, "replace", "new", full=False)
        assert await store.get(ref) == "old"
        await store.delete_template("agent")
        assert await store.get(ref) == ""
        async with handler.get_engine().connect() as conn:
            assert (await conn.execute(select(table.c.id))).first() is None


@pytest.mark.asyncio
async def test_migration_preview_retry_and_conflict_do_not_overwrite(tmp_path):
    async with database(tmp_path / "shared.sqlite3") as handler:
        store = DbOutboundCredentials(handler, "shared", Aes256GcmAlgorithm(token_bytes(32)))
        values = {
            "template_name": "agent", "source_url": "https://example.test",
            "card_path": "/card", "agent_card": {}, "card_fingerprint": "fixture",
            "card_revision": 1, "selected_interface": {},
            "connect_timeout_seconds": 5, "sync_wait_seconds": 5,
            "updated_at": datetime.now(timezone.utc),
        }
        await store.write_template("agent", values, "replace", "initial", full=True)
        ref = "a2a/outbound/agent.api_key"
        await store.delete(ref)

        class Source:
            value = "migrated"

            def get(self, key):
                assert key == ref
                return self.value

        source = Source()
        assert (await store.import_local(source))["ready"] == 1
        assert await store.get(ref) == ""
        assert (await store.import_local(source, apply=True))["imported"] == 1
        assert await store.get(ref) == "migrated"
        assert (await store.import_local(source, apply=True))["unchanged"] == 1
        source.value = "different"
        assert (await store.import_local(source, apply=True))["conflict"] == 1
        assert await store.get(ref) == "migrated"


@pytest.mark.asyncio
async def test_dispatch_uses_db_credential_and_refuses_cleared_reference(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from agent_gateway.enterprise.capabilities.a2a_manager.outbound import db_credentials
    from agent_gateway.enterprise.capabilities.a2a_manager.outbound.dispatcher import A2AOutboundDispatcher
    from agent_gateway.enterprise.config.manager_config.core.template.a2a_outbound_template import (
        A2AOutboundTemplateService,
    )

    async with database(tmp_path / "shared.sqlite3") as handler:
        store = DbOutboundCredentials(handler, "shared", Aes256GcmAlgorithm(token_bytes(32)))
        monkeypatch.setattr(db_credentials, "db_credentials_enabled", lambda: True)
        monkeypatch.setattr(db_credentials, "_backend", store)
        values = {
            "template_name": "agent", "source_url": "https://example.test",
            "card_path": "/card", "agent_card": {}, "card_fingerprint": "fixture",
            "card_revision": 1, "selected_interface": {},
            "connect_timeout_seconds": 5, "sync_wait_seconds": 5,
            "updated_at": datetime.now(timezone.utc),
        }
        await store.write_template("agent", values, "replace", "synthetic", full=True)
        ref = "a2a/outbound/agent.api_key"
        agent = SimpleNamespace(credential_ref=ref, agent_card={
            "securityRequirements": [{"schemes": {"bearer": {}}}],
            "securitySchemes": {"bearer": {"httpAuthSecurityScheme": {"scheme": "bearer"}}},
        })
        builder = AsyncMock()
        dispatcher = A2AOutboundDispatcher(SimpleNamespace(manager_owned=True), client_builder=builder)
        local_read = Mock(return_value="stale-local-value")
        monkeypatch.setattr(dispatcher._credentials, "get", local_read)
        await dispatcher._build_client(agent)
        builder.assert_awaited_once_with(agent, "synthetic")

        await A2AOutboundTemplateService().update("agent", {"credential": {"operation": "clear"}})
        table = handler.get_table("a2a_outbound_template")
        async with handler.get_engine().connect() as conn:
            row = (await conn.execute(select(table.c.credential_ref, table.c.template_name))).one()
        assert tuple(row) == (None, "agent")
        assert await store.get(ref) == ""

        builder.reset_mock()
        with pytest.raises(A2AOutboundError) as error:
            await dispatcher._build_client(agent)
        assert error.value.code == A2AOutboundErrorCode.AUTH_REQUIRED
        builder.assert_not_awaited()
        local_read.assert_not_called()


@pytest.mark.asyncio
async def test_migration_rolls_back_import_when_target_credential_is_corrupt(tmp_path):
    from unittest.mock import Mock

    async with database(tmp_path / "shared.sqlite3") as handler:
        store = DbOutboundCredentials(handler, "shared", Aes256GcmAlgorithm(token_bytes(32)))
        values = {
            "template_name": "agent", "source_url": "https://example.test",
            "card_path": "/card", "agent_card": {}, "card_fingerprint": "fixture",
            "card_revision": 1, "selected_interface": {},
            "connect_timeout_seconds": 5, "sync_wait_seconds": 5,
            "updated_at": datetime.now(timezone.utc),
        }
        await store.write_template("first", values, "replace", "old", full=True)
        await store.write_template("second", values, "replace", "old", full=True)
        first_ref = "a2a/outbound/first.api_key"
        second_ref = "a2a/outbound/second.api_key"
        await store.delete(first_ref)
        table = handler.get_table(TABLE_NAME)
        async with handler.get_engine().begin() as conn:
            await conn.execute(
                update(table).where(table.c.credential_ref == second_ref)
                .values(envelope="corrupt fixture data")
            )

        source = Mock()
        source.get.return_value = "new fixture value"
        with pytest.raises(A2AOutboundError) as error:
            await store.import_local(source, apply=True)
        assert error.value.code == A2AOutboundErrorCode.STORE_INVALID
        assert await store.get(first_ref) == ""
        async with handler.get_engine().connect() as conn:
            assert (await conn.execute(select(table.c.envelope))).scalars().all() == [
                "corrupt fixture data"
            ]
