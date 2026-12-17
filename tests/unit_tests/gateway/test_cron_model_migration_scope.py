# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.common.model_migration import migrate_legacy_cron_selections


def job(identifier, name, owner="alice", selection=None):
    return SimpleNamespace(id=identifier, model_name=name, user_id=owner, model_selection=selection)


@pytest.mark.asyncio
async def test_migration_updates_only_unambiguous_unselected_jobs_of_requested_user():
    rows = [
        {"model_id": "first", "model_name": "Atlas", "alias": "primary"},
        {"model_id": "second", "model_name": "Nova", "alias": "Atlas"},
        {"model_id": "first", "model_name": "Atlas", "alias": "primary"},
    ]
    catalog = Mock()
    catalog.list_public_models.return_value = rows
    jobs = [
        job("ambiguous", "Atlas"),
        job("unique", "primary"),
        job("other-user", "primary", owner="bob"),
        job("selected", "primary", selection={"type": "model", "id": "second"}),
        job("unlisted", "retired"),
    ]
    store = SimpleNamespace(list_jobs=AsyncMock(return_value=jobs), update_job=AsyncMock())
    assert await migrate_legacy_cron_selections(store, catalog=catalog, user_id="alice") == 1
    store.update_job.assert_awaited_once_with("unique", {
        "model_selection": {"type": "model", "id": "first"},
        "_expected_legacy_model_name": "primary",
        "_model_selection_remote_validated": False,
    })


@pytest.mark.asyncio
async def test_catalog_failure_does_not_write_partial_model_selections():
    catalog = Mock()
    catalog.list_public_models.side_effect = RuntimeError("catalog unavailable")
    store = SimpleNamespace(list_jobs=AsyncMock(return_value=[job("legacy", "primary")]), update_job=AsyncMock())
    with pytest.raises(RuntimeError, match="catalog unavailable"):
        await migrate_legacy_cron_selections(store, catalog=catalog, user_id="alice")
    catalog.list_public_models.assert_called_once_with()
    store.update_job.assert_not_awaited()
