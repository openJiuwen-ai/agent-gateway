# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""配置域 Repository 与存储装配接线。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

import pytest

from agent_gateway.config.channel.access import (
    clear_channel_config_repository,
    get_channel_config_repository,
    schedule_channel_config,
    update_xiaoyi_runtime_in_config,
)
from agent_gateway.config.channel.repository import find_xiaoyi_app
from agent_gateway.config.enterprise.catalog import ENTERPRISE_RECORD_STORE_NAMES
from agent_gateway.config.logging.access import (
    clear_logging_config_repository,
    get_logging_config_repository,
    schedule_logging_config,
)
from agent_gateway.config.memory.access import schedule_memory_config
from agent_gateway.config.permissions.access import (
    clear_permissions_config_repository,
    get_permissions_config_repository,
    schedule_permissions_config,
)
from agent_gateway.routing.session_map_access import (
    clear_session_map_repository,
    get_session_map_repository,
)
from agent_gateway.storage.access import clear_persistent_store, get_persistent_store
from agent_gateway.storage.async_bridge import schedule_awaitable
from agent_gateway.storage.backends.memory_ephemeral import MemoryEphemeralBackend
from agent_gateway.storage.context import StorageContext
from agent_gateway.storage_assembly.setup import (
    create_channel_config_repository,
    create_enterprise_record_repositories,
    create_logging_config_repository,
    create_permissions_config_repository,
    is_storage_repositories_enabled,
    setup_gateway_storage_repositories,
    start_gateway_storage,
    teardown_gateway_storage_repositories,
)


class _DictPersistentStore:
    """测试用 dict PersistentStore（不作为正式 backend 导出）。"""

    def __init__(self) -> None:
        self._tables: dict[str, list[dict[str, Any]]] = {}

    async def ensure_ready(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def _rows(self, name: str) -> list[dict[str, Any]]:
        return self._tables.setdefault(name, [])

    @staticmethod
    def _matches(row: dict[str, Any], key: dict[str, Any]) -> bool:
        return all(row.get(k) == v for k, v in key.items())

    async def get(self, name: str, key: dict[str, Any]) -> dict[str, Any] | None:
        for row in self._rows(name):
            if self._matches(row, key):
                return dict(row)
        return None

    async def create(self, name: str, record: dict[str, Any]) -> dict[str, Any]:
        row = dict(record)
        self._rows(name).append(row)
        return dict(row)

    async def update(
        self,
        name: str,
        key: dict[str, Any],
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        for index, row in enumerate(self._rows(name)):
            if self._matches(row, key):
                merged = dict(row)
                merged.update(updates)
                self._rows(name)[index] = merged
                return dict(merged)
        return None

    async def delete(
        self,
        name: str,
        key: dict[str, Any],
        *,
        expected: dict[str, Any] | None = None,
    ) -> bool:
        rows = self._rows(name)
        for index, row in enumerate(rows):
            if self._matches(row, key) and (expected is None or row == expected):
                rows.pop(index)
                return True
        if not key:
            if rows and expected is None:
                rows.clear()
                return True
            return False
        return False

    async def list(
        self,
        name: str,
        *,
        filters: dict[str, Any] | None = None,
        order_by: str = "",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        _ = order_by
        rows = [dict(row) for row in self._rows(name)]
        if filters:
            rows = [row for row in rows if self._matches(row, filters)]
        if offset:
            rows = rows[offset:]
        if limit is not None:
            rows = rows[:limit]
        return rows


def _test_ctx() -> StorageContext:
    return StorageContext(
        _DictPersistentStore(),
        ephemeral_factory=lambda ns: MemoryEphemeralBackend(ns),
    )


@pytest.fixture(autouse=True)
def _clear_injections():
    yield
    clear_channel_config_repository()
    clear_permissions_config_repository()
    clear_logging_config_repository()
    clear_session_map_repository()
    clear_persistent_store()


@pytest.mark.asyncio
async def test_yaml_section_roundtrip() -> None:
    store = _DictPersistentStore()
    repo = create_logging_config_repository(store)
    await repo.replace({"level": "INFO", "gateway": "DEBUG"})
    body = await repo.get_body()
    assert body["level"] == "INFO"
    assert body["gateway"] == "DEBUG"


@pytest.mark.asyncio
async def test_create_star_uses_yaml_when_personal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    store = _DictPersistentStore()
    channel = create_channel_config_repository(store)
    perms = create_permissions_config_repository(store)
    logging_repo = create_logging_config_repository(store)
    assert channel is not None
    assert perms is not None
    assert logging_repo is not None
    await logging_repo.replace({"level": "INFO"})
    assert (await logging_repo.get_body())["level"] == "INFO"


def test_enterprise_record_repositories_cover_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    store = _DictPersistentStore()
    repos = create_enterprise_record_repositories(store)
    assert set(repos) == set(ENTERPRISE_RECORD_STORE_NAMES)


def test_find_xiaoyi_app_updates_selected_app_and_ignores_invalid_apps() -> None:
    apps = [{"agent_id": "agent"}, {"api_id": "api"}]

    assert find_xiaoyi_app(None, "api", "agent", push_id="new") is None
    assert find_xiaoyi_app(apps, "api", "agent", push_id="new") is apps[1]
    assert apps[1]["push_id"] == "new"


@pytest.mark.asyncio
@pytest.mark.parametrize(("apps", "api_id", "agent_id", "selected"), [
    ([{"is_default": True}, {"agent_id": "agent"}, {"api_id": " api "}], "api", "agent", 2),
    ([{"is_default": True}, {"agent_id": "agent"}], "absent", " agent ", 1),
    ([{}, {"is_default": True}, {"is_default": True}], "", "", 1),
    ([{}], "", "", 0),
    ([None, {}], "", "", None),
])
async def test_xiaoyi_push_id_selects_same_app_in_yaml_and_repository(
    tmp_path, monkeypatch, apps, api_id, agent_id, selected,
) -> None:
    from agent_gateway.common import config

    path = tmp_path / "config.yaml"
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", path)
    config.dump_yaml_round_trip(path, {"channels": {"xiaoyi": {"apps": apps}}})
    await update_xiaoyi_runtime_in_config(
        {"push_id": "yaml"},
        api_id=api_id,
        agent_id=agent_id,
    )
    yaml_section = config.load_yaml_round_trip(path)["channels"]["xiaoyi"]

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    repo = create_channel_config_repository(_DictPersistentStore())
    await repo.merge_body("xiaoyi", {"apps": deepcopy(apps)})
    await repo.update_xiaoyi_runtime(
        {"push_id": "repo"}, api_id=api_id, agent_id=agent_id
    )
    saved = await repo.get("xiaoyi")
    assert saved is not None

    for section, push_id in ((yaml_section, "yaml"), (saved.body, "repo")):
        assert section["push_id"] == push_id
        updated_indices = [
            i for i, app in enumerate(section["apps"])
            if isinstance(app, dict) and app.get("push_id") == push_id
        ]
        assert updated_indices == ([] if selected is None else [selected])


def test_storage_repositories_flag_default_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GATEWAY_STORAGE_REPOSITORIES", raising=False)
    assert is_storage_repositories_enabled({}) is True


@pytest.mark.asyncio
async def test_setup_wires_and_teardown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.delenv("GATEWAY_STORAGE_REPOSITORIES", raising=False)
    monkeypatch.delenv("GATEWAY_SESSION_MAP_REPOSITORY", raising=False)
    ctx = _test_ctx()
    monkeypatch.setattr(
        "agent_gateway.storage_assembly.setup.create_gateway_storage_context",
        lambda cfg=None: ctx,
    )
    wired = await setup_gateway_storage_repositories({})
    assert wired is ctx
    assert get_channel_config_repository() is not None
    assert get_permissions_config_repository() is not None
    assert get_logging_config_repository() is not None
    assert get_session_map_repository() is not None
    assert get_persistent_store() is not None

    await teardown_gateway_storage_repositories(ctx)
    assert get_channel_config_repository() is None
    assert get_session_map_repository() is None
    assert get_persistent_store() is None


@pytest.mark.asyncio
async def test_setup_skipped_when_flags_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GATEWAY_STORAGE_REPOSITORIES", "0")
    monkeypatch.setenv("GATEWAY_SESSION_MAP_REPOSITORY", "0")
    assert await setup_gateway_storage_repositories({}) is None
    assert get_channel_config_repository() is None


@pytest.mark.asyncio
async def test_start_gateway_storage_skips_personal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    called = {"n": 0}

    async def _setup(cfg=None):
        called["n"] += 1
        return _test_ctx()

    monkeypatch.setattr(
        "agent_gateway.storage_assembly.setup.setup_gateway_storage_repositories",
        _setup,
    )
    assert await start_gateway_storage({}) is None
    assert called["n"] == 0
    assert get_channel_config_repository() is None
    assert get_persistent_store() is None


@pytest.mark.asyncio
async def test_start_gateway_storage_wires_enterprise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.delenv("GATEWAY_STORAGE_REPOSITORIES", raising=False)
    monkeypatch.delenv("GATEWAY_SESSION_MAP_REPOSITORY", raising=False)
    ctx = _test_ctx()
    monkeypatch.setattr(
        "agent_gateway.storage_assembly.setup.create_gateway_storage_context",
        lambda cfg=None: ctx,
    )
    wired = await start_gateway_storage({})
    try:
        assert wired is ctx
        assert get_channel_config_repository() is not None
        assert get_permissions_config_repository() is not None
        assert get_logging_config_repository() is not None
        assert get_session_map_repository() is not None
        assert get_persistent_store() is not None
        from agent_gateway.config.enterprise.access import (
            get_enterprise_record_repository,
        )
        from agent_gateway.config.memory.access import (
            get_memory_config_repository,
        )

        assert get_memory_config_repository() is not None
        assert get_enterprise_record_repository("cron_job") is not None
    finally:
        if wired is not None:
            await teardown_gateway_storage_repositories(wired)


def test_enterprise_schema_catalogue_covers_audit_and_tenant_cron() -> None:
    from agent_gateway.config.enterprise.tables.table_init import ALL_TABLE_DEFINITIONS

    definitions = {table.table_name: table for table in ALL_TABLE_DEFINITIONS}
    assert "audit_log_config" in definitions
    assert "audit_log_config" in ENTERPRISE_RECORD_STORE_NAMES
    assert "a4p_cron_intent_token" in definitions
    assert "a4p_cron_intent_token" in ENTERPRISE_RECORD_STORE_NAMES
    cron_columns = {column.name for column in definitions["cron_job"].columns}
    assert {"job_id", "user_id", "group_id", "bot_id"}.issubset(cron_columns)
    token_columns = {
        column.name: column.data_type
        for column in definitions["a4p_cron_intent_token"].columns
    }
    assert token_columns["job_id"] == "string"
    assert token_columns["token_json"] == "json"
    assert token_columns["expire_at"] == "datetime"
    assert token_columns["created_at"] == "datetime"
    assert token_columns["updated_at"] == "datetime"


@pytest.mark.asyncio
async def test_gateway_startup_does_not_load_execution_memory(monkeypatch):
    import builtins

    from agent_gateway.storage_assembly.setup import (
        wire_enterprise_persistent_repositories_async,
    )

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.delenv("GATEWAY_STORAGE_REPOSITORIES", raising=False)
    monkeypatch.delenv("GATEWAY_SESSION_MAP_REPOSITORY", raising=False)
    original_import = builtins.__import__
    execution_imports = []

    def reject_execution_memory(name, globals=None, locals=None, fromlist=(), level=0):
        if name.startswith("jiuwenswarm.agents.harness.common.memory"):
            execution_imports.append(name)
            raise AssertionError("Gateway storage must not import execution memory")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", reject_execution_memory)
    ctx = _test_ctx()
    monkeypatch.setattr(
        "agent_gateway.storage_assembly.setup.create_gateway_storage_context",
        lambda cfg=None: ctx,
    )
    wired = await setup_gateway_storage_repositories({})
    try:
        await wire_enterprise_persistent_repositories_async(ctx, {})
        assert execution_imports == []
    finally:
        await teardown_gateway_storage_repositories(wired)


@pytest.mark.parametrize(
    "scheduler",
    [
        schedule_awaitable,
        schedule_channel_config,
        schedule_logging_config,
        schedule_memory_config,
        schedule_permissions_config,
    ],
)
def test_config_schedulers_execute_synchronously_without_running_loop(
    scheduler: Any,
) -> None:
    executed: list[str] = []

    async def _persist() -> None:
        executed.append("done")

    scheduler(_persist())
    assert executed == ["done"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scheduler",
    [
        schedule_awaitable,
        schedule_channel_config,
        schedule_logging_config,
        schedule_memory_config,
        schedule_permissions_config,
    ],
)
async def test_config_schedulers_enqueue_task_on_running_loop(
    scheduler: Any,
) -> None:
    started = asyncio.Event()

    async def _persist() -> None:
        started.set()

    scheduler(_persist())
    assert not started.is_set()
    await asyncio.wait_for(started.wait(), timeout=1.0)
