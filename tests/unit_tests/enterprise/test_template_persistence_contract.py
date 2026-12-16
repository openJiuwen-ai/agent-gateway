# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业模板共享落库原语（get / upsert / delete）的契约测试。

覆盖 ``core/template/persistence.py`` 本身，以及 14 个模板模块的薄委托是否
仍按同一套主键、时间戳与读写顺序落库。
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import ModuleType
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("e2a")

from agent_gateway.enterprise.config.manager_config.core.template import (
    a2ui_template,
    advanced_config_template,
    agent_template,
    embedding_template,
    execution_guard_template,
    expert_package_template,
    extension_config_template,
    mcp_template,
    model_template,
    permissions_template,
    persistence,
    react_template,
    recommendation_template,
    skill_prebuilt_template,
    source_config_template,
)

pytestmark = pytest.mark.unit

_FIRST = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
_SECOND = datetime(2026, 2, 3, 4, 5, 6, tzinfo=timezone.utc)

# (module, 行读取函数名, 删除函数名, upsert 函数名)
TEMPLATE_MODULES: tuple[tuple[ModuleType, str, str, str], ...] = (
    (a2ui_template, "_get_row", "delete_a2ui_template", "_upsert_a2ui_template_from_sync"),
    (
        advanced_config_template,
        "_get_row",
        "delete_advanced_config_template",
        "_upsert_advanced_config_template_from_sync",
    ),
    (
        agent_template,
        "_get_row_for_instance",
        "delete_agent_template",
        "_upsert_agent_template_from_sync",
    ),
    (
        embedding_template,
        "_get_row_for_instance",
        "delete_embedding_template",
        "_upsert_embedding_template_from_sync",
    ),
    (
        execution_guard_template,
        "_get_row",
        "delete_execution_guard_template",
        "_upsert_execution_guard_template_from_sync",
    ),
    (expert_package_template, "_get_row", "delete_expert_package_template", "_upsert"),
    (
        extension_config_template,
        "_get_row_for_instance",
        "delete_extension_config_template",
        "_upsert_extension_config_template_from_sync",
    ),
    (
        mcp_template,
        "_get_row_for_instance",
        "delete_mcp_template",
        "_upsert_mcp_template_from_sync",
    ),
    (
        model_template,
        "_get_row_for_instance",
        "delete_model_template",
        "_upsert_model_template_from_sync",
    ),
    (
        permissions_template,
        "_get_row_for_instance",
        "delete_permissions_template",
        "_upsert_permissions_template_from_sync",
    ),
    (
        react_template,
        "_get_row_for_instance",
        "delete_react_template",
        "_upsert_react_template_from_sync",
    ),
    (
        recommendation_template,
        "_get_row",
        "delete_recommendation_template",
        "_upsert_recommendation_template_from_sync",
    ),
    (
        skill_prebuilt_template,
        "_get_row_for_instance",
        "delete_skill_prebuilt_template",
        "_upsert_skill_prebuilt_template_from_sync",
    ),
    (
        source_config_template,
        "_get_row_for_instance",
        "delete_source_config_template",
        "_upsert_source_config_template_from_sync",
    ),
)

GETTER_CASES = [(module, getter) for module, getter, _, _ in TEMPLATE_MODULES]
DELETE_CASES = [(module, delete) for module, _, delete, _ in TEMPLATE_MODULES]
UPSERT_CASES = [(module, upsert) for module, _, _, upsert in TEMPLATE_MODULES]
_MODULE_IDS = [module.__name__ for module, _, _, _ in TEMPLATE_MODULES]


def _row_builder(now: datetime) -> dict[str, object]:
    return {
        "template_id": "tpl-1",
        "template_name": "tpl",
        "created_at": now,
        "updated_at": now,
    }


@pytest.mark.asyncio
async def test_get_template_row_queries_normalized_id() -> None:
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1"}

    assert await persistence.get_template_row(repo, "  tpl-1  ") == {"template_id": "tpl-1"}
    repo.get.assert_awaited_once_with(template_id="tpl-1")


@pytest.mark.asyncio
async def test_get_template_row_rejects_blank_id() -> None:
    repo = AsyncMock()

    with pytest.raises(ValueError, match="template_id is required"):
        await persistence.get_template_row(repo, "   ")
    repo.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_upsert_creates_row_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(persistence, "utc_now", lambda: _FIRST)
    repo = AsyncMock()
    repo.get.return_value = None

    await persistence.upsert_template_row(repo, "  tpl-1  ", _row_builder)

    repo.get.assert_awaited_once_with(template_id="tpl-1")
    repo.create.assert_awaited_once()
    assert repo.create.await_args.args[0] == {
        "template_id": "tpl-1",
        "template_name": "tpl",
        "created_at": _FIRST,
        "updated_at": _FIRST,
    }
    repo.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_upsert_updates_row_preserving_created_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stamps = iter([_FIRST, _SECOND])
    monkeypatch.setattr(persistence, "utc_now", lambda: next(stamps))
    repo = AsyncMock()
    repo.get.return_value = {
        "template_id": "tpl-1",
        "created_at": "2026-11-01T00:00:00Z",
    }

    await persistence.upsert_template_row(repo, "tpl-1", _row_builder)

    repo.create.assert_not_awaited()
    match, updates = repo.update.await_args.args
    assert match == {"template_id": "tpl-1"}
    assert "template_id" not in updates
    assert updates["template_name"] == "tpl"
    assert updates["created_at"] == datetime(2026, 11, 1, tzinfo=timezone.utc)
    # updated_at 独立取新时间，不复用建模时的 now
    assert updates["updated_at"] == _SECOND


@pytest.mark.parametrize("created_at", [None, ""])
@pytest.mark.asyncio
async def test_upsert_keeps_builder_created_at_without_usable_existing_value(
    monkeypatch: pytest.MonkeyPatch,
    created_at: object,
) -> None:
    stamps = iter([_FIRST, _SECOND])
    monkeypatch.setattr(persistence, "utc_now", lambda: next(stamps))
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1", "created_at": created_at}

    await persistence.upsert_template_row(repo, "tpl-1", _row_builder)

    _, updates = repo.update.await_args.args
    assert updates["created_at"] == _FIRST
    assert updates["updated_at"] == _SECOND


@pytest.mark.asyncio
async def test_delete_returns_false_when_row_missing() -> None:
    repo = AsyncMock()
    repo.get.return_value = None

    assert await persistence.delete_template_row(repo, "  tpl-1  ") is False
    repo.get.assert_awaited_once_with(template_id="tpl-1")
    repo.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_returns_repository_result_when_row_present() -> None:
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1"}
    repo.delete.return_value = True

    assert await persistence.delete_template_row(repo, "  tpl-1  ") is True
    repo.delete.assert_awaited_once_with(template_id="tpl-1")


@pytest.mark.parametrize("module,getter_name", GETTER_CASES, ids=_MODULE_IDS)
@pytest.mark.asyncio
async def test_module_get_row_uses_shared_primitive(
    module: ModuleType, getter_name: str
) -> None:
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1"}

    row = await getattr(module, getter_name)(repo, "  tpl-1  ")

    assert row == {"template_id": "tpl-1"}
    repo.get.assert_awaited_once_with(template_id="tpl-1")


@pytest.mark.parametrize("module,delete_name", DELETE_CASES, ids=_MODULE_IDS)
@pytest.mark.asyncio
async def test_module_delete_uses_shared_primitive(
    module: ModuleType, delete_name: str
) -> None:
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1"}
    repo.delete.return_value = True

    assert await getattr(module, delete_name)(repo, "  tpl-1  ") is True
    repo.delete.assert_awaited_once_with(template_id="tpl-1")

    repo.get.return_value = None
    assert await getattr(module, delete_name)(repo, "  tpl-1  ") is False
    repo.delete.assert_awaited_once_with(template_id="tpl-1")


@pytest.mark.parametrize("module,upsert_name", UPSERT_CASES, ids=_MODULE_IDS)
@pytest.mark.asyncio
async def test_module_upsert_delegates_to_shared_primitive(
    module: ModuleType, upsert_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    async def fake_upsert(repo, template_id, build_row) -> None:
        captured["repo"] = repo
        captured["template_id"] = template_id
        captured["build_row"] = build_row

    monkeypatch.setattr(module, "upsert_template_row", fake_upsert)
    repo = AsyncMock()

    await getattr(module, upsert_name)(repo, {"template_id": "  tpl-1  "})

    assert captured["repo"] is repo
    assert captured["template_id"] == "  tpl-1  "
    assert callable(captured["build_row"])
    # 模块自身不再直接读写库
    repo.get.assert_not_awaited()
    repo.create.assert_not_awaited()
    repo.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_agent_upsert_creates_row_through_shared_primitive() -> None:
    repo = AsyncMock()
    repo.get.return_value = None

    await agent_template._upsert_agent_template_from_sync(
        repo,
        {
            "template_id": " agent-1 ",
            "template_name": "  agent  ",
            "template_ref": {},
            "data": {},
        },
    )

    repo.get.assert_awaited_once_with(template_id="agent-1")
    repo.update.assert_not_awaited()
    row = repo.create.await_args.args[0]
    assert row["template_id"] == "agent-1"
    assert row["template_name"] == "agent"
    assert row["created_at"] == row["updated_at"]


@pytest.mark.asyncio
async def test_mcp_upsert_update_keeps_builder_fields_and_refreshes_timestamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stamps = iter([_FIRST, _SECOND])
    monkeypatch.setattr(persistence, "utc_now", lambda: next(stamps))
    repo = AsyncMock()
    repo.get.return_value = {
        "template_id": "mcp-1",
        "created_at": "2026-11-01T00:00:00Z",
    }

    await mcp_template._upsert_mcp_template_from_sync(
        repo,
        {
            "template_id": "mcp-1",
            "template_name": "mcp",
            "mcp_entry": {
                "name": "demo",
                "transport": "streamable-http",
                "url": "http://127.0.0.1:9000/mcp",
            },
            "created_at": "2020-01-01T00:00:00Z",
            "updated_at": "2020-01-01T00:00:00Z",
        },
    )

    repo.create.assert_not_awaited()
    match, updates = repo.update.await_args.args
    assert match == {"template_id": "mcp-1"}
    assert "template_id" not in updates
    assert updates["mcp_entry"]["name"] == "demo"
    assert updates["mcp_entry"]["transport"] == "streamable-http"
    # 库内 created_at 优先于入参；updated_at 取本次落库时间
    assert updates["created_at"] == datetime(2026, 11, 1, tzinfo=timezone.utc)
    assert updates["updated_at"] == _SECOND
