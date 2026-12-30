# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Check configuration polling recovery through consecutive polling rounds."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import agent_gateway.config.cluster_identity as cluster_identity_mod
from agent_gateway.config import user_preference
from agent_gateway.config_poll import db
from agent_gateway.config_poll import syncer as syncer_module
from agent_gateway.config_poll.appliers import (
    TableApplyContext,
    apply_audit_log_config_table,
    apply_cluster_identity_table,
    apply_logging_config_table,
)
from agent_gateway.config_poll.syncer import ConfigPollSyncer
from agent_gateway.storage import access


def channel(name, row_id, revision=1):
    return {"channel_id": name, "id": row_id, "revision": revision}


@pytest.mark.asyncio
async def test_poll_reads_tables_in_order_then_refreshes_only_cached_preferences(monkeypatch):
    calls = []

    async def list_rows(table):
        calls.append(table)
        return []

    async def refresh():
        calls.append("refresh_cached")

    store = SimpleNamespace(ensure_ready=AsyncMock(), list=list_rows)
    monkeypatch.setattr(access, "get_persistent_store", lambda: store)
    appliers = {table: AsyncMock() for table in syncer_module.POLL_TABLES}
    monkeypatch.setattr(syncer_module, "TABLE_APPLIERS", appliers)
    monkeypatch.setattr(
        user_preference, "get_user_preference_service",
        lambda: SimpleNamespace(poll_refresh_cached=refresh),
    )

    await ConfigPollSyncer().run_once()
    assert calls == [
        "channel_config", "logging_config", "log_masking_rule", "audit_log_config",
        "cluster_identity", "content_masking_config", "refresh_cached",
    ]
    assert [name for name, apply in appliers.items() if apply.await_count] == ["cluster_identity"]
    with pytest.raises(db.ConfigPollReadError, match="unsupported poll table: user_preference"):
        await db.list_table_records("user_preference")
    assert store.ensure_ready.await_count == 6


@pytest.fixture
def polling(monkeypatch):
    rows = {"channel_config": [channel("one", 1)], "logging_config": []}
    read_errors = {}

    async def list_rows(table):
        if table in read_errors:
            raise read_errors[table]
        return rows.get(table, [])

    store = SimpleNamespace(ensure_ready=AsyncMock(), list=list_rows)
    monkeypatch.setattr(access, "get_persistent_store", lambda: store)
    monkeypatch.setattr(db, "_skipped_uninitialized", set())
    appliers = {table: AsyncMock() for table in syncer_module.POLL_TABLES}
    monkeypatch.setattr(syncer_module, "TABLE_APPLIERS", appliers)
    refresh = AsyncMock()
    monkeypatch.setattr(
        user_preference, "get_user_preference_service",
        lambda: SimpleNamespace(poll_refresh_cached=refresh),
    )
    return SimpleNamespace(
        run=ConfigPollSyncer().run_once, rows=rows, read_errors=read_errors,
        channel=appliers["channel_config"], logging=appliers["logging_config"],
        refresh=refresh,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    ValueError("Table channel_config not initialized"),
    OSError("database unavailable"),
])
async def test_failed_read_keeps_last_snapshot_and_other_tables_progress(polling, error):
    await polling.run()
    polling.channel.reset_mock()
    polling.read_errors["channel_config"] = error
    polling.rows["logging_config"] = [{"id": 1, "revision": 1, "level": "INFO"}]

    await polling.run()

    polling.channel.assert_not_awaited()
    polling.logging.assert_awaited_once()
    assert polling.logging.await_args.args[0].rows == polling.rows["logging_config"]
    assert polling.refresh.await_count == 2

    del polling.read_errors["channel_config"]
    await polling.run()
    polling.channel.assert_not_awaited()

    polling.rows["channel_config"] = []
    await polling.run()
    polling.channel.assert_awaited_once()
    ctx = polling.channel.await_args.args[0]
    assert ctx.rows == []
    assert ctx.removed_channel_ids == frozenset({"one"})


@pytest.mark.asyncio
async def test_apply_failure_retries_same_update_and_removal_until_success(polling):
    polling.rows["channel_config"].append(channel("two", 2))
    await polling.run()
    polling.channel.reset_mock()
    polling.channel.side_effect = [RuntimeError("applier unavailable"), None]
    polling.rows["channel_config"] = [channel("two", 2, revision=2)]
    polling.rows["logging_config"] = [{"id": 1, "revision": 1, "level": "DEBUG"}]

    await polling.run()
    polling.channel.assert_awaited_once()
    polling.logging.assert_awaited_once()
    assert polling.refresh.await_count == 2

    await polling.run()
    assert polling.channel.await_count == 2
    for call in polling.channel.await_args_list:
        ctx = call.args[0]
        assert ctx.rows == polling.rows["channel_config"]
        assert ctx.removed_channel_ids == frozenset({"one"})

    await polling.run()
    assert polling.channel.await_count == 2
    polling.logging.assert_awaited_once()


@pytest.mark.asyncio
async def test_recreated_channel_is_applied_without_removal(polling):
    polling.rows["channel_config"] = [channel("one", 1, revision=5)]
    await polling.run()
    polling.channel.reset_mock()
    polling.rows["channel_config"] = [channel("one", 2)]

    await polling.run()
    await polling.run()

    polling.channel.assert_awaited_once()
    ctx = polling.channel.await_args.args[0]
    assert ctx.rows == [channel("one", 2)]
    assert ctx.removed_channel_ids == frozenset()


@pytest.mark.asyncio
async def test_singleton_table_appliers_use_first_row_and_warn_on_extra_rows(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    applied_logging: list[object] = []
    applied_audit: list[object] = []
    remembered_identity: list[dict[str, object]] = []
    monkeypatch.setattr(
        "agent_gateway.common.logging_setup.apply_logging_config_payload",
        applied_logging.append,
    )
    monkeypatch.setattr(
        "agent_gateway.config.audit.access.apply_audit_log_config_row",
        lambda row: applied_audit.append(row) or {"ok": True},
    )
    monkeypatch.setattr(
        cluster_identity_mod,
        "remember_cluster_identity",
        lambda **kwargs: remembered_identity.append(kwargs),
    )

    with caplog.at_level("WARNING"):
        await apply_logging_config_table(
            TableApplyContext(rows=[{"level": "DEBUG"}, {"level": "ERROR"}])
        )
        await apply_audit_log_config_table(
            TableApplyContext(
                rows=[{"body": {"enabled": True}}, {"body": {"enabled": False}}]
            )
        )
        await apply_cluster_identity_table(
            TableApplyContext(
                rows=[
                    {"cluster_id": "first", "cluster_name": "c1", "namespace": "n1"},
                    {"cluster_id": "second", "cluster_name": "c2", "namespace": "n2"},
                ]
            )
        )

    assert applied_logging and applied_logging[0]["level"] == "DEBUG"
    assert applied_audit == [{"body": {"enabled": True}}]
    assert remembered_identity == [
        {
            "cluster_id": "first",
            "cluster_name": "c1",
            "namespace": "n1",
            "data": None,
        }
    ]
    warnings = [
        rec.getMessage() for rec in caplog.records if rec.levelname == "WARNING"
    ]
    assert any("logging_config expected one row, got 2" in msg for msg in warnings)
    assert any("audit_log_config expected one row, got 2" in msg for msg in warnings)
    assert any("cluster_identity expected one row, got 2" in msg for msg in warnings)
