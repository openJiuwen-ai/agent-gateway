# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.common.cron_settings import CronStoreSettings, load_cron_store_settings
from agent_gateway.cron import factory, policy
from agent_gateway.cron.domain import models as domain_models
from agent_gateway.cron.storage.etcd_store import EtcdCronJobStore
from agent_gateway.cron.storage.store import FileCronJobStore
from agent_gateway.enterprise.config.manager_config.core.application_config.cron_policy import (
    coerce_max_jobs_per_user,
)

_REMOVED_SUBMODULES = (
    "models",
    "cron_expr",
    "cron_job_mutations",
    "store_base",
    "store",
    "etcd_store",
    "file_migration",
    "dingtalk_routing",
    "factory",
)


def test_runtime_cron_keeps_only_sdk_exports_and_removed_submodules_fail() -> None:
    runtime_pkg = importlib.import_module("agent_gateway.runtime.cron")
    assert runtime_pkg.CronJob is domain_models.CronJob
    for name in _REMOVED_SUBMODULES:
        module_name = f"agent_gateway.runtime.cron.{name}"
        with pytest.raises(ModuleNotFoundError) as caught:
            importlib.import_module(module_name)
        assert caught.value.name == module_name


def test_package_sdk_exports_and_lazy_symbols_match_canonical_objects() -> None:
    cron_pkg = importlib.import_module("agent_gateway.cron")
    runtime_pkg = importlib.import_module("agent_gateway.runtime")
    runtime_cron_pkg = importlib.import_module("agent_gateway.runtime.cron")
    assert list(cron_pkg.__all__) == [
        "CronJob",
        "CronTarget",
        "CronTargetChannel",
        "CronJobStore",
        "CronJobStoreBackend",
        "FileCronJobStore",
        "CronSchedulerService",
        "CronController",
        "create_gateway_cron_store",
    ]
    expected_runtime_all = ["CronJob", "CronJobStore", "CronRunState", "CronTargetChannel"]
    assert list(runtime_pkg.__all__) == expected_runtime_all
    assert list(runtime_cron_pkg.__all__) == expected_runtime_all
    assert set(cron_pkg.__all__) <= set(dir(cron_pkg))

    from agent_gateway.cron.controller import CronController
    from agent_gateway.cron.scheduler import CronSchedulerService

    assert cron_pkg.CronController is CronController
    assert cron_pkg.CronSchedulerService is CronSchedulerService
    assert cron_pkg.create_gateway_cron_store is factory.create_gateway_cron_store
    store_module = importlib.import_module("agent_gateway.cron.storage.store")
    expected_sdk = {
        "CronJob": domain_models.CronJob,
        "CronRunState": domain_models.CronRunState,
        "CronTargetChannel": domain_models.CronTargetChannel,
        "CronJobStore": store_module.CronJobStore,
    }
    for pkg in (runtime_pkg, runtime_cron_pkg):
        for name, expected in expected_sdk.items():
            assert getattr(pkg, name) is expected
    for pkg in (cron_pkg, runtime_cron_pkg):
        assert not hasattr(pkg, "create_store_from_settings")


@pytest.mark.asyncio
async def test_registered_provider_invokes_unified_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.common import external_providers

    monkeypatch.setattr(
        external_providers, "_providers", dict(external_providers._providers)
    )
    monkeypatch.delenv("AGENTOS_WORKSPACE_AFFINITY", raising=False)
    external_providers.register("cron_store_factory", factory)
    registered = external_providers.provider("cron_store_factory")
    assert registered is factory
    assert isinstance(await registered.create_gateway_cron_store({}), FileCronJobStore)

    monkeypatch.setattr(factory, "is_enterprise", lambda: True)
    monkeypatch.setenv("GATEWAY_DB_HOST", "db.internal")
    sentinel = object()
    monkeypatch.setattr(
        "agent_gateway.cron.storage.db_store.GatewayDbCronJobStore",
        lambda: sentinel,
    )
    assert await registered.create_gateway_cron_store() is sentinel


def test_quota_defaults_and_managed_none_semantics_stay_distinct() -> None:
    assert not hasattr(policy, "coerce_max_jobs_per_user")
    assert coerce_max_jobs_per_user("bad") == 5
    assert coerce_max_jobs_per_user(True) == 5
    assert policy._parse_managed_limit("bad") is None
    assert policy._parse_managed_limit(True) is None
    assert policy._parse_managed_limit(0) == 0


@pytest.mark.asyncio
async def test_quota_managed_invalid_row_is_unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = SimpleNamespace(get=AsyncMock(return_value={"max_jobs_per_user": -1}))
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "agent_gateway.config.enterprise.access.get_enterprise_record_repository",
        lambda _name: repo,
    )
    assert await policy.resolve_max_jobs_per_user() is None


def test_domain_model_rule_uses_injected_sources_in_priority_order() -> None:
    calls: list[str] = []

    def config_entry(name: str):
        calls.append(f"config:{name}")
        return None

    def login_models():
        calls.append("login")
        return [SimpleNamespace(model_name="login-model")]

    result = domain_models.resolve_cron_model(
        "alias",
        [{"model_name": "canonical", "alias": "alias"}],
        get_config_entry=config_entry,
        resolve_env=lambda value: value,
        get_login_models=login_models,
        bare_login_model_name=lambda value: value.split("#", 1)[0],
        get_config_names=lambda: [],
    )
    assert result == ("canonical", domain_models.CRON_MODEL_SOURCE_ZEN)
    assert calls == ["config:alias"]


@pytest.mark.asyncio
@pytest.mark.parametrize("affinity", [False, True])
async def test_factory_parses_settings_and_calls_lower_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, affinity: bool
) -> None:
    monkeypatch.setattr(
        "agent_gateway.extensions.agentos.workspace_affinity.workspace_affinity_enabled",
        lambda: affinity,
    )
    monkeypatch.setattr(factory, "is_enterprise", lambda: False)
    base_settings = CronStoreSettings(
        backend="etcd" if affinity else "file",
        endpoints=("http://etcd:2379",) if affinity else (),
        file_path=tmp_path / "cron_jobs.json",
    )
    loads: list[CronStoreSettings] = []
    lowered: list[CronStoreSettings] = []

    def load(config):
        result = load_cron_store_settings(config)
        resolved = CronStoreSettings(
            backend=result.backend,
            endpoints=result.endpoints or base_settings.endpoints,
            prefix=result.prefix,
            file_path=base_settings.file_path,
        )
        loads.append(resolved)
        return resolved

    real_lower = factory.create_store_from_settings

    async def lower(value: CronStoreSettings):
        lowered.append(value)
        return await real_lower(value)

    monkeypatch.setattr(factory, "load_cron_store_settings", load)
    monkeypatch.setattr(factory, "create_store_from_settings", lower)
    migrate = Mock()
    monkeypatch.setattr(factory, "migrate_legacy_cron_files", migrate)
    config = {
        "gateway": {
            "cron": {
                "store_backend": "etcd" if affinity else "file",
                "etcd_endpoints": ["http://etcd:2379"] if affinity else [],
            }
        }
    }
    store = await factory.create_gateway_cron_store(config)
    assert len(loads) == 1 and lowered == [loads[0]] and lowered[0] is loads[0]
    assert migrate.call_count == (0 if affinity else 1)
    assert isinstance(store, EtcdCronJobStore if affinity else FileCronJobStore)


@pytest.mark.asyncio
async def test_enterprise_factory_never_calls_file_etcd_lower(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENTOS_WORKSPACE_AFFINITY", raising=False)
    monkeypatch.setenv("GATEWAY_DB_HOST", "db.internal")
    monkeypatch.setattr(factory, "is_enterprise", lambda: True)
    load = Mock(wraps=load_cron_store_settings)
    lower = AsyncMock(side_effect=AssertionError("lower must not run"))
    sentinel = object()
    monkeypatch.setattr(factory, "load_cron_store_settings", load)
    monkeypatch.setattr(factory, "create_store_from_settings", lower)
    monkeypatch.setattr(
        "agent_gateway.cron.storage.db_store.GatewayDbCronJobStore",
        lambda: sentinel,
    )
    assert await factory.create_gateway_cron_store() is sentinel
    assert load.call_count == 0 and lower.call_count == 0


@pytest.mark.asyncio
async def test_invalid_affinity_wins_over_missing_db_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_WORKSPACE_AFFINITY", "1")
    monkeypatch.delenv("GATEWAY_DB_HOST", raising=False)
    monkeypatch.setattr(
        "agent_gateway.extensions.agentos.workspace_affinity.is_agentos_runtime",
        lambda: False,
    )
    get_config = Mock(side_effect=AssertionError("config must not be read"))
    lower = AsyncMock(side_effect=AssertionError("lower must not run"))
    monkeypatch.setattr("agent_gateway.common.config.get_config", get_config)
    monkeypatch.setattr(factory, "create_store_from_settings", lower)
    with pytest.raises(ValueError, match="requires the AgentOS appliance runtime"):
        await factory.create_gateway_cron_store()
    assert get_config.call_count == 0 and lower.call_count == 0


@pytest.mark.asyncio
async def test_explicit_empty_config_does_not_reread_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTOS_WORKSPACE_AFFINITY", raising=False)
    monkeypatch.setattr(factory, "is_enterprise", lambda: False)
    get_config = Mock(side_effect=AssertionError("config must not be read"))
    monkeypatch.setattr("agent_gateway.common.config.get_config", get_config)
    store = await factory.create_gateway_cron_store({})
    assert isinstance(store, FileCronJobStore)
    assert get_config.call_count == 0


@pytest.mark.asyncio
async def test_default_config_is_read_once_and_failure_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENTOS_WORKSPACE_AFFINITY", raising=False)
    monkeypatch.setattr(factory, "is_enterprise", lambda: False)
    get_config = Mock(return_value={})
    monkeypatch.setattr("agent_gateway.common.config.get_config", get_config)
    assert isinstance(await factory.create_gateway_cron_store(), FileCronJobStore)
    assert get_config.call_count == 1
    get_config.side_effect = RuntimeError("config unavailable")
    assert isinstance(await factory.create_gateway_cron_store(), FileCronJobStore)
    assert get_config.call_count == 2


@pytest.mark.asyncio
async def test_tls_precheck_stays_only_in_deployment_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.common.etcd import client as etcd_client
    from agent_gateway.enterprise.user_plane_auth import enabled as user_plane_enabled
    from agent_gateway.southbound.orchestration import mode as client_mode
    from agent_gateway.startup import deployment_profile

    precheck = Mock()
    monkeypatch.setattr(etcd_client, "etcd_ssl_context", precheck)
    monkeypatch.setattr(client_mode, "validate_agent_client_configuration", Mock())
    monkeypatch.setattr(user_plane_enabled, "validate_user_plane_configuration", Mock())
    profile = SimpleNamespace(client_mode="websocket", is_enterprise=False, user_plane_enabled=False)
    deployment_profile._validate_static_profile(profile, {})
    assert precheck.call_count == 1
    monkeypatch.delenv("AGENTOS_WORKSPACE_AFFINITY", raising=False)
    monkeypatch.setattr(factory, "is_enterprise", lambda: False)
    await factory.create_gateway_cron_store({})
    assert precheck.call_count == 1
