# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Secrets registry 与 env tip 写入口的回归锚定。

- bundled_registry_path 必须指向 gateway 包根下的 resources（与搬迁前
  jiuwenswarm/resources 的包内语义一致），防止未来再搬迁时静默漂移；
- bundled registry 文件缺失时按既有设计静默回退 user-only；
- set_os_environ 的两个写出口必须失效 resolved-config 缓存，
  与 promote_staged_env 等其余 tip 写入口对齐（检视意见回归）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

import agent_gateway
import agent_gateway.common.local_env_config as lec
from agent_gateway.common.secrets.persistence import (
    DefaultFileStorageBackend,
    EnvMediumAdapter,
    FileMediumAdapter,
    PersistenceGateway,
)
from agent_gateway.common.secrets.registry import (
    DefaultLocation,
    SecretRegistry,
    StorageLocation,
    bundled_registry_path,
)


@pytest.fixture(autouse=True)
def _reset_env_tip_state():
    yield
    lec.reset_local_env_state_for_tests()


def test_bundled_registry_path_anchors_to_gateway_package_resources():
    package_root = Path(agent_gateway.__file__).resolve().parent
    assert bundled_registry_path() == package_root / "resources" / "secret_registry.yaml"


def test_missing_bundled_registry_falls_back_to_user_only(tmp_path):
    reg = SecretRegistry(config_dir=tmp_path, workspace_dir=tmp_path)
    assert not reg._entries
    (tmp_path / "secret_registry.yaml").write_text(
        "TEST_KEY:\n  medium: env\n  path: TEST_KEY\n", encoding="utf-8"
    )
    reg = SecretRegistry(config_dir=tmp_path, workspace_dir=tmp_path)
    assert "TEST_KEY" in reg._entries


@pytest.mark.parametrize("value", ["v", None])
def test_set_os_environ_invalidates_resolved_config_cache(monkeypatch, value):
    calls: list[tuple] = []
    monkeypatch.setattr(
        lec,
        "_invalidate_resolved_config_cache",
        lambda service_id=None, agent_id=None: calls.append((service_id, agent_id)),
    )
    lec.set_os_environ("SOME_TIP_KEY", value, service_id="svc", agent_id="agt")
    assert calls == [("svc", "agt")]


def test_user_registry_overrides_bundled_route_and_keeps_other_entries(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    bundled = tmp_path / "bundled.yaml"
    bundled.write_text(
        "overridden: {medium: env, path: OLD_NAME}\n"
        "retained: {medium: env, path: RETAINED_NAME}\n",
        encoding="utf-8",
    )
    (config / "secret_registry.yaml").write_text(
        "overridden: {medium: file, path: new.txt}\n", encoding="utf-8"
    )
    registry = SecretRegistry(config_dir=config, workspace_dir=tmp_path, bundled_path=bundled)

    assert registry.resolve("overridden") == StorageLocation(medium="file", path="new.txt")
    assert registry.resolve("retained") == StorageLocation(medium="env", path="RETAINED_NAME")
    assert registry.resolve("unregistered") == DefaultLocation(logical_key="unregistered")


def test_persistence_gateway_routes_all_media_and_default_backend(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_SECRET_ENV_KEY", raising=False)
    cfg_dir = tmp_path / "cfg"
    ws_dir = tmp_path / "ws"
    gateway = PersistenceGateway(
        env_adapter=EnvMediumAdapter(cfg_dir / ".env"),
        file_adapter=FileMediumAdapter(config_dir=cfg_dir, workspace_dir=ws_dir),
        default_backend=DefaultFileStorageBackend(cfg_dir / "secrets_store.json"),
    )

    default_target = DefaultLocation(logical_key="default.token")
    assert gateway.read(default_target) == ""
    gateway.write(default_target, "default-val")
    assert gateway.read(default_target) == "default-val"
    gateway.delete(default_target)
    assert gateway.read(default_target) == ""

    file_target = StorageLocation(medium="file", path="creds.json", field="auth.token", format="json")
    assert gateway.read(file_target) == ""
    gateway.write(file_target, "file-val")
    assert gateway.read(file_target) == "file-val"
    gateway.delete(file_target)
    assert gateway.read(file_target) == ""

    env_target = StorageLocation(medium="env", path="TEST_SECRET_ENV_KEY")
    try:
        gateway.write(env_target, "env-val")
        assert gateway.read(env_target) == "env-val"
    finally:
        gateway.delete(env_target)
    assert gateway.read(env_target) == ""

    db_target = StorageLocation(medium="db", path="secrets_table")
    with pytest.raises(NotImplementedError, match="medium=db is not available yet"):
        gateway.read(db_target)
    with pytest.raises(NotImplementedError, match="medium=db is not available yet"):
        gateway.write(db_target, "db-val")
    with pytest.raises(NotImplementedError, match="medium=db is not available yet"):
        gateway.delete(db_target)

    unknown_target = StorageLocation(medium="vault", path="k")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown medium: vault"):
        gateway.read(unknown_target)
