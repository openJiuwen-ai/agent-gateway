# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业模板共享落库原语（get / upsert / update / delete / create 外壳）的契约测试。

覆盖 ``core/template/persistence.py`` 本身，以及 14 个模板模块的行建模函数
配合共享 upsert 后的真实落库行为：主键归一化、库内 created_at 优先、
updated_at 取本次落库时间；update 侧覆盖共享更新骨架的读行、模块归一化、
空更新守卫与返回形状；create 侧覆盖共享外壳的落库、返回与日志文案，
以及各模块在委托前自行完成的入参校验。
"""

from __future__ import annotations

import copy
import logging
from datetime import datetime, timezone
from types import ModuleType
from typing import Any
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
from agent_gateway.enterprise.config.manager_config.schemas.execution_guard_body import (
    DEFAULT_EXECUTION_GUARD_BODY,
)

pytestmark = pytest.mark.unit

_FIRST = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
_SECOND = datetime(2026, 2, 3, 4, 5, 6, tzinfo=timezone.utc)
_EXISTING_CREATED_AT = "2026-11-01T00:00:00Z"
_EXISTING_CREATED_AT_DT = datetime(2026, 11, 1, tzinfo=timezone.utc)

# (module, 行建模函数名, 入参模板, 归一化后的 template_id, 归一化后的 template_name)
TEMPLATE_CASES: tuple[tuple[ModuleType, str, dict[str, Any], str, str], ...] = (
    (
        a2ui_template,
        "_build_row_from_template",
        {"template_id": "  a2ui-1  ", "template_name": "  a2ui  "},
        "a2ui-1",
        "a2ui",
    ),
    (
        advanced_config_template,
        "_build_row_from_template",
        {"template_id": "  advanced-1  ", "template_name": "  advanced  "},
        "advanced-1",
        "advanced",
    ),
    (
        agent_template,
        "_build_row_from_template",
        {
            "template_id": "  agent-1  ",
            "template_name": "  agent  ",
            "template_ref": {},
            "data": {},
        },
        "agent-1",
        "agent",
    ),
    (
        embedding_template,
        "_build_row_from_template",
        {
            "template_id": "  embedding-1  ",
            "template_name": "  embedding  ",
            "api_base": "  http://127.0.0.1:8000  ",
            "api_key": "secret",
            "model_id": "  emb-model  ",
            "model_provider": "  openai  ",
        },
        "embedding-1",
        "embedding",
    ),
    (
        execution_guard_template,
        "_build_row_from_template",
        {
            "template_id": "  guard-1  ",
            "template_name": "  guard  ",
            "body": DEFAULT_EXECUTION_GUARD_BODY,
        },
        "guard-1",
        "guard",
    ),
    (
        expert_package_template,
        "_build_row",
        {
            "template_id": "  expert-1  ",
            "template_name": "  expert  ",
            "packages": [
                {"kind": "agent_template", "asset_id": "demo-asset", "version": "1.0.0"}
            ],
        },
        "expert-1",
        "expert",
    ),
    (
        extension_config_template,
        "_build_row_from_template",
        {
            "template_id": "  extension-1  ",
            "template_name": "  extension  ",
            "component": "gateway",
            "hook_type": "pre_request",
            "hook_config": {"handler": "demo.handler"},
        },
        "extension-1",
        "extension",
    ),
    (
        mcp_template,
        "_build_row_from_template",
        {
            "template_id": "  mcp-1  ",
            "template_name": "  mcp  ",
            "mcp_entry": {
                "name": "demo",
                "transport": "streamable-http",
                "url": "http://127.0.0.1:9000/mcp",
            },
        },
        "mcp-1",
        "mcp",
    ),
    (
        model_template,
        "_build_row_from_template",
        {
            "template_id": "  model-1  ",
            "template_name": "  model  ",
            "api_base": "  http://127.0.0.1:8001  ",
            "api_key": "secret",
            "model_id": "  chat-model  ",
            "model_provider": "  openai  ",
        },
        "model-1",
        "model",
    ),
    (
        permissions_template,
        "_build_row_from_template",
        {
            "template_id": "  permissions-1  ",
            "template_name": "  permissions  ",
            "body": {"allow": ["read"]},
        },
        "permissions-1",
        "permissions",
    ),
    (
        react_template,
        "_build_row_from_template",
        {
            "template_id": "  react-1  ",
            "template_name": "  react  ",
            "body": {"enable_task_loop": True},
        },
        "react-1",
        "react",
    ),
    (
        recommendation_template,
        "_build_row_from_template",
        {"template_id": "  recommendation-1  ", "template_name": "  recommendation  "},
        "recommendation-1",
        "recommendation",
    ),
    (
        skill_prebuilt_template,
        "_build_row_from_template",
        {
            "template_id": "  skill-1  ",
            "template_name": "  skill  ",
            "skill_id": "demo-skill",
            "package_url": "https://example.com/demo-skill.zip",
        },
        "skill-1",
        "skill",
    ),
    (
        source_config_template,
        "_build_row_from_template",
        {
            "template_id": "  source-1  ",
            "template_name": "  source  ",
            "kind": "skill",
            "source_entry": {"source_id": "src-1", "provider_type": "hub"},
        },
        "source-1",
        "source",
    ),
)

_CASE_IDS = [module.__name__.rsplit(".", 1)[-1] for module, *_ in TEMPLATE_CASES]

# 复用共享 update 骨架的 9 个模块：(module, update 函数名, 请求模型名)
UPDATE_CASES: tuple[tuple[ModuleType, str, str], ...] = (
    (a2ui_template, "update_a2ui_template", "A2UITemplateUpdateRequest"),
    (
        advanced_config_template,
        "update_advanced_config_template",
        "AdvancedConfigTemplateUpdateRequest",
    ),
    (agent_template, "update_agent_template", "AgentTemplateUpdateRequest"),
    (
        embedding_template,
        "update_embedding_template",
        "EmbeddingTemplateUpdateRequest",
    ),
    (
        execution_guard_template,
        "update_execution_guard_template",
        "ExecutionGuardTemplateUpdateRequest",
    ),
    (mcp_template, "update_mcp_template", "McpTemplateUpdateRequest"),
    (model_template, "update_model_template", "ModelTemplateUpdateRequest"),
    (
        permissions_template,
        "update_permissions_template",
        "PermissionsTemplateUpdateRequest",
    ),
    (react_template, "update_react_template", "ReactTemplateUpdateRequest"),
    (
        recommendation_template,
        "update_recommendation_template",
        "RecommendationTemplateUpdateRequest",
    ),
    (
        source_config_template,
        "update_source_config_template",
        "SourceConfigTemplateUpdateRequest",
    ),
)

_UPDATE_CASE_IDS = [module.__name__.rsplit(".", 1)[-1] for module, *_ in UPDATE_CASES]

# 服务层 create / update 契约：(module, 服务类名, 校验错误中的模板集合名)
SERVICE_CASES: tuple[tuple[ModuleType, str, str], ...] = (
    (a2ui_template, "A2UITemplateService", "a2ui_templates"),
    (
        advanced_config_template,
        "AdvancedConfigTemplateService",
        "advanced_config_templates",
    ),
    (agent_template, "AgentTemplateService", "agent_templates"),
    (embedding_template, "EmbeddingTemplateService", "embedding_templates"),
    (
        execution_guard_template,
        "ExecutionGuardTemplateService",
        "execution_guard_templates",
    ),
    (
        expert_package_template,
        "ExpertPackageTemplateService",
        "expert_package_templates",
    ),
    (
        extension_config_template,
        "ExtensionConfigTemplateService",
        "extension_config_templates",
    ),
    (mcp_template, "McpTemplateService", "mcp_templates"),
    (model_template, "ModelTemplateService", "model_templates"),
    (permissions_template, "PermissionsTemplateService", "permissions_templates"),
    (react_template, "ReactTemplateService", "react_templates"),
    (
        recommendation_template,
        "RecommendationTemplateService",
        "recommendation_templates",
    ),
    (
        skill_prebuilt_template,
        "SkillPrebuiltTemplateService",
        "skill_prebuilt_templates",
    ),
    (source_config_template, "SourceConfigTemplateService", "source_config_templates"),
)

_SERVICE_CASE_IDS = [module.__name__.rsplit(".", 1)[-1] for module, *_ in SERVICE_CASES]

_TEMPLATE_BY_MODULE = {
    module: (builder_name, template, template_id, template_name)
    for module, builder_name, template, template_id, template_name in TEMPLATE_CASES
}

# 委托共享外壳前自行校验 body / template_id + template_name 的模块
_BODY_REQUIRED_CASES = tuple(
    case
    for case in SERVICE_CASES
    if case[0] in {execution_guard_template, permissions_template, react_template}
)
_NAME_REQUIRED_CASES = tuple(
    case
    for case in SERVICE_CASES
    if case[0] in {a2ui_template, advanced_config_template, recommendation_template}
)


def _case_ids(cases: tuple[tuple[ModuleType, str, str], ...]) -> list[str]:
    return [module.__name__.rsplit(".", 1)[-1] for module, *_ in cases]


def _patch_module_repo(
    module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    repo: AsyncMock,
) -> list[str]:
    """模块内取仓库的接缝保持不变：记录被请求的表名并返回假仓库。"""
    requested: list[str] = []

    def _require(table: str) -> AsyncMock:
        requested.append(table)
        return repo

    monkeypatch.setattr(module, "require_enterprise_repository", _require)
    return requested


def _without(template: dict[str, Any], key: str) -> dict[str, Any]:
    return {name: value for name, value in template.items() if name != key}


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
        "created_at": _EXISTING_CREATED_AT,
    }

    await persistence.upsert_template_row(repo, "tpl-1", _row_builder)

    repo.create.assert_not_awaited()
    match, updates = repo.update.await_args.args
    assert match == {"template_id": "tpl-1"}
    assert "template_id" not in updates
    assert updates["template_name"] == "tpl"
    assert updates["created_at"] == _EXISTING_CREATED_AT_DT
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


@pytest.mark.parametrize(
    "module,builder_name,template,template_id,template_name",
    TEMPLATE_CASES,
    ids=_CASE_IDS,
)
@pytest.mark.asyncio
async def test_module_builder_upsert_creates_row(
    module: ModuleType,
    builder_name: str,
    template: dict[str, Any],
    template_id: str,
    template_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(persistence, "utc_now", lambda: _FIRST)
    repo = AsyncMock()
    repo.get.return_value = None
    builder = getattr(module, builder_name)

    await persistence.upsert_template_row(
        repo,
        template["template_id"],
        lambda now: builder(template, now=now),
    )

    repo.get.assert_awaited_once_with(template_id=template_id)
    repo.update.assert_not_awaited()
    row = repo.create.await_args.args[0]
    assert row["template_id"] == template_id
    assert row["template_name"] == template_name
    assert row["created_at"] == _FIRST
    assert row["updated_at"] == _FIRST


@pytest.mark.parametrize(
    "module,builder_name,template,template_id,template_name",
    TEMPLATE_CASES,
    ids=_CASE_IDS,
)
@pytest.mark.asyncio
async def test_module_builder_upsert_updates_row_preserving_created_at(
    module: ModuleType,
    builder_name: str,
    template: dict[str, Any],
    template_id: str,
    template_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stamps = iter([_FIRST, _SECOND])
    monkeypatch.setattr(persistence, "utc_now", lambda: next(stamps))
    repo = AsyncMock()
    repo.get.return_value = {
        "template_id": template_id,
        "created_at": _EXISTING_CREATED_AT,
    }
    builder = getattr(module, builder_name)

    await persistence.upsert_template_row(
        repo,
        template["template_id"],
        lambda now: builder(template, now=now),
    )

    repo.create.assert_not_awaited()
    match, updates = repo.update.await_args.args
    assert match == {"template_id": template_id}
    assert "template_id" not in updates
    assert updates["template_name"] == template_name
    # 库内 created_at 优先于入参；updated_at 取本次落库时间
    assert updates["created_at"] == _EXISTING_CREATED_AT_DT
    assert updates["updated_at"] == _SECOND


@pytest.mark.asyncio
async def test_agent_builder_upsert_creates_row_through_shared_primitive() -> None:
    repo = AsyncMock()
    repo.get.return_value = None
    template = {
        "template_id": " agent-1 ",
        "template_name": "  agent  ",
        "template_ref": {},
        "data": {},
    }

    await persistence.upsert_template_row(
        repo,
        template["template_id"],
        lambda now: agent_template._build_row_from_template(template, now=now),
    )

    repo.get.assert_awaited_once_with(template_id="agent-1")
    repo.update.assert_not_awaited()
    row = repo.create.await_args.args[0]
    assert row["template_id"] == "agent-1"
    assert row["template_name"] == "agent"
    assert row["created_at"] == row["updated_at"]


@pytest.mark.asyncio
async def test_mcp_builder_upsert_update_keeps_builder_fields_and_refreshes_timestamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stamps = iter([_FIRST, _SECOND])
    monkeypatch.setattr(persistence, "utc_now", lambda: next(stamps))
    repo = AsyncMock()
    repo.get.return_value = {
        "template_id": "mcp-1",
        "created_at": _EXISTING_CREATED_AT,
    }
    template = {
        "template_id": "mcp-1",
        "template_name": "mcp",
        "mcp_entry": {
            "name": "demo",
            "transport": "streamable-http",
            "url": "http://127.0.0.1:9000/mcp",
        },
        "created_at": "2020-01-01T00:00:00Z",
        "updated_at": "2020-01-01T00:00:00Z",
    }

    await persistence.upsert_template_row(
        repo,
        template["template_id"],
        lambda now: mcp_template._build_row_from_template(template, now=now),
    )

    repo.create.assert_not_awaited()
    match, updates = repo.update.await_args.args
    assert match == {"template_id": "mcp-1"}
    assert "template_id" not in updates
    assert updates["mcp_entry"]["name"] == "demo"
    assert updates["mcp_entry"]["transport"] == "streamable-http"
    # 库内 created_at 优先于入参；updated_at 取本次落库时间
    assert updates["created_at"] == _EXISTING_CREATED_AT_DT
    assert updates["updated_at"] == _SECOND


@pytest.mark.asyncio
async def test_apply_template_update_returns_none_when_row_missing() -> None:
    repo = AsyncMock()
    repo.get.return_value = None
    request = agent_template.AgentTemplateUpdateRequest.model_validate(
        {"template_name": "tpl"}
    )

    assert await persistence.apply_template_update(repo, "  tpl-1  ", request) is None
    repo.get.assert_awaited_once_with(template_id="tpl-1")
    repo.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_apply_template_update_reuses_existing_row_and_normalizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(persistence, "utc_now", lambda: _FIRST)
    repo = AsyncMock()
    repo.update.return_value = {"template_id": "tpl-1"}
    request = agent_template.AgentTemplateUpdateRequest.model_validate(
        {"template_name": "  tpl  "}
    )

    def _normalize(updates: dict[str, Any]) -> None:
        updates["template_name"] = updates["template_name"].strip().upper()

    result = await persistence.apply_template_update(
        repo,
        "  tpl-1  ",
        request,
        existing={"template_id": "tpl-1"},
        normalize_updates=_normalize,
    )

    repo.get.assert_not_awaited()
    match, updates = repo.update.await_args.args
    assert match == {"template_id": "tpl-1"}
    assert updates == {"template_name": "TPL", "updated_at": _FIRST}
    assert result == {"template_id": "tpl-1"}


@pytest.mark.asyncio
async def test_apply_template_update_rejects_empty_updates() -> None:
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1"}
    request = agent_template.AgentTemplateUpdateRequest.model_validate({})

    with pytest.raises(ValueError, match="请求未包含任何可更新的业务字段"):
        await persistence.apply_template_update(repo, "tpl-1", request)
    repo.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_apply_template_update_guards_after_normalization() -> None:
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1"}
    request = agent_template.AgentTemplateUpdateRequest.model_validate(
        {"template_name": "tpl"}
    )

    def _drop_all(updates: dict[str, Any]) -> None:
        updates.clear()

    with pytest.raises(ValueError, match="请求未包含任何可更新的业务字段"):
        await persistence.apply_template_update(
            repo, "tpl-1", request, normalize_updates=_drop_all
        )
    repo.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_apply_template_update_returns_none_when_repository_update_misses() -> None:
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1"}
    repo.update.return_value = None
    request = agent_template.AgentTemplateUpdateRequest.model_validate(
        {"template_name": "tpl"}
    )

    assert await persistence.apply_template_update(repo, "tpl-1", request) is None


@pytest.mark.asyncio
async def test_apply_template_update_falls_back_to_normalized_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(persistence, "utc_now", lambda: _FIRST)
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1"}
    repo.update.return_value = {}
    request = agent_template.AgentTemplateUpdateRequest.model_validate(
        {"template_name": "tpl"}
    )

    assert await persistence.apply_template_update(repo, "  tpl-1  ", request) == {
        "template_id": "tpl-1"
    }


@pytest.mark.asyncio
async def test_react_update_maps_body_to_data_through_shared_primitive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(persistence, "utc_now", lambda: _FIRST)
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "react-1"}
    repo.update.return_value = {"template_id": "react-1"}
    request = react_template.ReactTemplateUpdateRequest.model_validate(
        {"body": {"max_iterations": 3}}
    )

    result = await react_template.update_react_template(repo, "react-1", request)

    match, updates = repo.update.await_args.args
    assert match == {"template_id": "react-1"}
    assert updates == {"data": {"max_iterations": 3}, "updated_at": _FIRST}
    assert result == {"template_id": "react-1"}


@pytest.mark.parametrize(
    "module,update_name,request_name", UPDATE_CASES, ids=_UPDATE_CASE_IDS
)
@pytest.mark.asyncio
async def test_module_update_normalizes_name_through_shared_primitive(
    module: ModuleType,
    update_name: str,
    request_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(persistence, "utc_now", lambda: _FIRST)
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1"}
    repo.update.return_value = {"template_id": "tpl-1"}
    request = getattr(module, request_name).model_validate(
        {"template_name": "  renamed  "}
    )

    result = await getattr(module, update_name)(repo, "  tpl-1  ", request)

    repo.get.assert_awaited_once_with(template_id="tpl-1")
    match, updates = repo.update.await_args.args
    assert match == {"template_id": "tpl-1"}
    assert updates == {"template_name": "renamed", "updated_at": _FIRST}
    assert result == {"template_id": "tpl-1"}


@pytest.mark.parametrize(
    "module,update_name,request_name", UPDATE_CASES, ids=_UPDATE_CASE_IDS
)
@pytest.mark.asyncio
async def test_module_update_rejects_empty_request(
    module: ModuleType,
    update_name: str,
    request_name: str,
) -> None:
    repo = AsyncMock()
    repo.get.return_value = {"template_id": "tpl-1"}
    request = getattr(module, request_name).model_validate({})

    with pytest.raises(ValueError, match="请求未包含任何可更新的业务字段"):
        await getattr(module, update_name)(repo, "tpl-1", request)
    repo.update.assert_not_awaited()


@pytest.mark.parametrize(
    "module,update_name,request_name", UPDATE_CASES, ids=_UPDATE_CASE_IDS
)
@pytest.mark.asyncio
async def test_module_update_returns_none_when_row_missing(
    module: ModuleType,
    update_name: str,
    request_name: str,
) -> None:
    repo = AsyncMock()
    repo.get.return_value = None
    request = getattr(module, request_name).model_validate(
        {"template_name": "renamed"}
    )

    assert await getattr(module, update_name)(repo, "tpl-1", request) is None
    repo.update.assert_not_awaited()


@pytest.mark.parametrize("module,service_name,kind", SERVICE_CASES, ids=_SERVICE_CASE_IDS)
@pytest.mark.asyncio
async def test_service_update_validates_before_repository_access(
    module: ModuleType,
    service_name: str,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = _patch_module_repo(module, monkeypatch, AsyncMock())
    service = getattr(module, service_name)()

    with pytest.raises(ValueError) as missing:
        await service.update(None, {})
    assert str(missing.value) == f"{kind}.update requires template_id"
    with pytest.raises(ValueError) as empty:
        await service.update("", {})
    required = "template_id" if module is expert_package_template else "non-empty updates"
    assert str(empty.value) == f"{kind}.update requires {required}"
    with pytest.raises(ValueError, match="TemplateUpdateRequest"):
        await service.update("  ", {"template_name": []})
    assert requested == []


@pytest.mark.parametrize("module,service_name,kind", SERVICE_CASES, ids=_SERVICE_CASE_IDS)
@pytest.mark.asyncio
async def test_service_update_writes_and_logs_collection_name(
    module: ModuleType,
    service_name: str,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    builder, template, tid, _ = _TEMPLATE_BY_MODULE[module]
    repo = AsyncMock(store_name=module._TABLE)
    repo.get.return_value = getattr(module, builder)(copy.deepcopy(template), now=_FIRST)
    repo.update.return_value = {"template_id": tid}
    requested = _patch_module_repo(module, monkeypatch, repo)
    service = getattr(module, service_name)()

    with caplog.at_level(logging.INFO, logger=module.logger.name):
        result = await service.update(template["template_id"], {"template_name": "new"})

    assert result is None
    assert requested == [module._TABLE]
    repo.get.assert_awaited_once_with(template_id=tid)
    repo.update.assert_awaited_once()
    match, updates = repo.update.await_args.args
    assert match == {"template_id": tid}
    assert updates["template_name"] == "new"
    assert [
        record.getMessage() for record in caplog.records if record.name == module.logger.name
    ] == [f"[ManagerConfigReceiver] {kind} update template_id={tid}"]


@pytest.mark.parametrize("module,service_name,kind", SERVICE_CASES, ids=_SERVICE_CASE_IDS)
@pytest.mark.asyncio
async def test_service_update_missing_row_preserves_read_count_and_error(
    module: ModuleType,
    service_name: str,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = AsyncMock()
    repo.get.return_value = None
    _patch_module_repo(module, monkeypatch, repo)
    service = getattr(module, service_name)()
    with caplog.at_level(logging.INFO, logger=module.logger.name):
        with pytest.raises(ValueError) as missing:
            await service.update(" tpl-1 ", {"template_name": "new"})

    label = kind.removesuffix("s").replace("_", " ")
    assert str(missing.value) == f"{label} template_id='tpl-1' not found"
    single_read = module in {agent_template, embedding_template, model_template}
    assert repo.get.await_count == (1 if single_read else 2)
    repo.update.assert_not_awaited()
    assert not any(record.name == module.logger.name for record in caplog.records)


@pytest.mark.asyncio
async def test_service_update_row_appears_then_write_misses(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = AsyncMock()
    repo.get.side_effect = [None, {"template_id": "tpl-1"}]
    repo.update.return_value = None
    _patch_module_repo(react_template, monkeypatch, repo)
    service = react_template.ReactTemplateService()

    with caplog.at_level(logging.INFO, logger=react_template.logger.name):
        with pytest.raises(ValueError, match="^react template template_id='tpl-1' not found$"):
            await service.update(" tpl-1 ", {"body": {"max_iterations": 3}})

    repo.update.assert_awaited_once()
    assert repo.update.await_args.args[1]["data"] == {"max_iterations": 3}
    assert not any(record.name == react_template.logger.name for record in caplog.records)


def _demo_build_row(template: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    return {
        "template_id": "tpl-1",
        "template_name": template["template_name"],
        "created_at": now,
        "updated_at": now,
    }


@pytest.mark.asyncio
async def test_create_via_service_creates_row_and_logs_store_name(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(persistence, "utc_now", lambda: _FIRST)
    monkeypatch.setattr(
        persistence,
        "require_enterprise_repository",
        lambda table: pytest.fail("共享外壳不应自行取仓库"),
    )
    repo = AsyncMock(store_name="demo_template")
    repo.get.return_value = None
    logger = logging.getLogger("template.create.contract")

    with caplog.at_level(logging.INFO, logger=logger.name):
        result = await persistence.create_template_via_service(
            repo,
            {"template_id": "  tpl-1  ", "template_name": "tpl"},
            build_row=_demo_build_row,
            logger=logger,
        )

    assert result == {"template_id": "tpl-1"}
    repo.get.assert_awaited_once_with(template_id="tpl-1")
    repo.create.assert_awaited_once_with(
        {
            "template_id": "tpl-1",
            "template_name": "tpl",
            "created_at": _FIRST,
            "updated_at": _FIRST,
        }
    )
    assert [
        record.getMessage() for record in caplog.records if record.name == logger.name
    ] == ["[ManagerConfigReceiver] demo_template create template_id=tpl-1"]


@pytest.mark.asyncio
async def test_create_via_service_updates_existing_row_preserving_created_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stamps = iter([_FIRST, _SECOND])
    monkeypatch.setattr(persistence, "utc_now", lambda: next(stamps))
    repo = AsyncMock(store_name="demo_template")
    repo.get.return_value = {
        "template_id": "tpl-1",
        "created_at": _EXISTING_CREATED_AT,
    }

    result = await persistence.create_template_via_service(
        repo,
        {"template_id": "tpl-1", "template_name": "tpl"},
        build_row=_demo_build_row,
        logger=logging.getLogger("template.create.contract"),
    )

    repo.create.assert_not_awaited()
    match, updates = repo.update.await_args.args
    assert match == {"template_id": "tpl-1"}
    assert "template_id" not in updates
    assert updates["template_name"] == "tpl"
    assert updates["created_at"] == _EXISTING_CREATED_AT_DT
    assert updates["updated_at"] == _SECOND
    assert result == {"template_id": "tpl-1"}


@pytest.mark.parametrize("module,service_name,_kind", SERVICE_CASES, ids=_SERVICE_CASE_IDS)
@pytest.mark.asyncio
async def test_service_create_persists_row_through_shared_shell(
    module: ModuleType,
    service_name: str,
    _kind: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _builder_name, template, template_id, template_name = _TEMPLATE_BY_MODULE[module]
    monkeypatch.setattr(persistence, "utc_now", lambda: _FIRST)
    repo = AsyncMock(store_name=module._TABLE)
    repo.get.return_value = None
    requested = _patch_module_repo(module, monkeypatch, repo)
    service = getattr(module, service_name)()

    with caplog.at_level(logging.INFO, logger=module.logger.name):
        result = await service.create(copy.deepcopy(template))

    assert requested == [module._TABLE]
    assert result == {"template_id": template_id}
    repo.update.assert_not_awaited()
    row = repo.create.await_args.args[0]
    assert row["template_id"] == template_id
    assert row["template_name"] == template_name
    assert row["created_at"] == _FIRST
    assert row["updated_at"] == _FIRST
    assert [
        record.getMessage()
        for record in caplog.records
        if record.name == module.logger.name
    ] == [f"[ManagerConfigReceiver] {module._TABLE} create template_id={template_id}"]


@pytest.mark.parametrize("module,service_name,kind", SERVICE_CASES, ids=_SERVICE_CASE_IDS)
@pytest.mark.asyncio
async def test_service_create_rejects_non_dict_before_touching_repository(
    module: ModuleType,
    service_name: str,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = AsyncMock()
    requested = _patch_module_repo(module, monkeypatch, repo)
    service = getattr(module, service_name)()

    with pytest.raises(ValueError, match=f"{kind}.create requires template object"):
        await service.create("not-a-dict")

    assert requested == []
    repo.get.assert_not_awaited()
    repo.create.assert_not_awaited()
    repo.update.assert_not_awaited()


@pytest.mark.parametrize(
    "module,service_name,kind",
    _BODY_REQUIRED_CASES,
    ids=_case_ids(_BODY_REQUIRED_CASES),
)
@pytest.mark.asyncio
async def test_service_create_requires_body_before_touching_repository(
    module: ModuleType,
    service_name: str,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _builder_name, template, _template_id, _template_name = _TEMPLATE_BY_MODULE[module]
    repo = AsyncMock()
    requested = _patch_module_repo(module, monkeypatch, repo)
    service = getattr(module, service_name)()

    with pytest.raises(ValueError, match=f"{kind}.create requires body object"):
        await service.create(_without(template, "body"))

    assert requested == []
    repo.get.assert_not_awaited()
    repo.create.assert_not_awaited()
    repo.update.assert_not_awaited()


@pytest.mark.parametrize(
    "module,service_name,kind",
    _NAME_REQUIRED_CASES,
    ids=_case_ids(_NAME_REQUIRED_CASES),
)
@pytest.mark.asyncio
async def test_service_create_requires_id_and_name_before_touching_repository(
    module: ModuleType,
    service_name: str,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _builder_name, template, _template_id, _template_name = _TEMPLATE_BY_MODULE[module]
    repo = AsyncMock()
    requested = _patch_module_repo(module, monkeypatch, repo)
    service = getattr(module, service_name)()

    with pytest.raises(ValueError, match=f"{kind}.create requires template_id"):
        await service.create(_without(template, "template_id"))
    with pytest.raises(ValueError, match=f"{kind}.create requires template_name"):
        await service.create(_without(template, "template_name"))

    assert requested == []
    repo.get.assert_not_awaited()
    repo.create.assert_not_awaited()
    repo.update.assert_not_awaited()
