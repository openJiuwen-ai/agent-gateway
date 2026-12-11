# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Behavioral coverage for SecretStore across persistence media."""

import base64
import json
import os
import secrets
from unittest.mock import create_autospec

import pytest
import yaml

from agent_gateway.common import local_env_config
from agent_gateway.common.secrets import SecretStore
from agent_gateway.common.secrets.persistence import (
    DefaultFileStorageBackend,
    EnvMediumAdapter,
    FileMediumAdapter,
    PersistenceGateway,
)
from agent_gateway.common.secrets.persistence.db import DbMediumAdapter
from agent_gateway.common.secrets.registry import SecretRegistry, StorageLocation
from agent_gateway.common.secrets.transform import SecretTransform


@pytest.fixture(autouse=True)
def reset_env_state():
    local_env_config.reset_local_env_state_for_tests()
    yield
    local_env_config.reset_local_env_state_for_tests()


@pytest.fixture
def store_factory(tmp_path):
    config = tmp_path / "config"
    workspace = tmp_path / "workspace"
    config.mkdir()

    def build(entries=None):
        if entries is not None:
            (config / "secret_registry.yaml").write_text(
                yaml.safe_dump(entries), encoding="utf-8"
            )
        return SecretStore.build_default(config_dir=config, workspace_dir=workspace)

    return build, config, workspace


@pytest.mark.parametrize("suffix", ["json", "yaml"])
@pytest.mark.parametrize("in_workspace", [False, True])
def test_structured_update_and_delete_preserve_sibling_fields(
    store_factory, suffix, in_workspace
):
    build, config, workspace = store_factory
    name = f"nested/settings.{suffix}"
    registry_path = f"workspace/{name}" if in_workspace else name
    target = (workspace if in_workspace else config) / name
    target.parent.mkdir(parents=True)
    data = {"service": {"token": "old value", "timeout": 30}, "enabled": True}
    dump, load = (json.dumps, json.loads) if suffix == "json" else (
        yaml.safe_dump, yaml.safe_load
    )
    target.write_text(dump(data), encoding="utf-8")
    store = build({
        "sample-token": {"medium": "file", "path": registry_path, "field": "service.token"}
    })

    assert store.get("sample-token") == "old value"
    store.set("sample-token", "new value")
    assert build().get("sample-token") == "new value"
    data["service"]["token"] = "new value"
    assert load(target.read_text(encoding="utf-8")) == data

    store.delete("sample-token")
    del data["service"]["token"]
    assert build().get("sample-token") == ""
    assert load(target.read_text(encoding="utf-8")) == data


@pytest.mark.parametrize("action", ["get", "set", "delete"])
@pytest.mark.parametrize(
    ("suffix", "original", "error"),
    [("json", b'{"token":', json.JSONDecodeError), ("yaml", b"token: [", yaml.YAMLError)],
)
def test_invalid_structured_file_is_not_overwritten(
    store_factory, action, suffix, original, error
):
    build, config, _ = store_factory
    filename = f"broken.{suffix}"
    store = build({
        "sample-token": {"medium": "file", "path": filename, "field": "token"}
    })
    path = config / filename
    path.write_bytes(original)

    with pytest.raises(error):
        args = ("sample-token", "replacement") if action == "set" else ("sample-token",)
        getattr(store, action)(*args)

    assert path.read_bytes() == original


def test_text_file_lifecycle(store_factory):
    build, config, _ = store_factory
    store = build({"sample-token": {"medium": "file", "path": "nested/value.txt"}})

    assert store.get("sample-token") == ""
    store.set("sample-token", "line one\nline two")
    path = config / "nested/value.txt"
    assert path.read_text(encoding="utf-8") == "line one\nline two"
    assert build().get("sample-token") == "line one\nline two"

    store.delete("sample-token")
    assert build().get("sample-token") == ""


def test_unregistered_keys_persist_independently(store_factory):
    build, config, _ = store_factory
    store = build()
    assert store.get("unmapped-a") == ""

    store.set("unmapped-a", "first")
    store.set("unmapped-b", "second")
    reader = build()
    assert reader.get("unmapped-a") == "first"
    assert reader.get("unmapped-b") == "second"

    reader.delete("unmapped-a")
    assert build().get("unmapped-a") == ""
    assert json.loads((config / "secrets_store.json").read_text(encoding="utf-8")) == {
        "unmapped-b": "second"
    }


def test_env_round_trip_preserves_other_entries(store_factory, monkeypatch):
    build, config, _ = store_factory
    name = "GATEWAY_TEST_SAMPLE_VALUE"
    monkeypatch.setenv(name, "initial process value")
    store = build({"sample-token": {"medium": "env", "path": name}})
    path = config / ".env"
    other_lines = '# fixture comment\nGATEWAY_TEST_SAMPLE_VALUE_OTHER="keep"\n'
    path.write_text(other_lines + f"{name}=previous\n", encoding="utf-8")

    assert store.get("sample-token") == "previous"
    value = '  sample "quoted" \\ value\r\ncontinued  '
    store.set("sample-token", value)
    assert local_env_config.get_os_environ(name) == value
    assert local_env_config.get_process_baseline()[name] == value
    assert os.environ[name] == "initial process value"
    monkeypatch.setenv(name, "process changed independently")
    assert build().get("sample-token") == value

    store.delete("sample-token")
    assert local_env_config.get_os_environ(name) is None
    assert name not in local_env_config.get_process_baseline()
    assert build().get("sample-token") == ""
    assert path.read_text(encoding="utf-8") == other_lines + f"{name}=\n"


@pytest.fixture
def aes_store_factory(store_factory, monkeypatch):
    build, config, _ = store_factory
    env_name = "GATEWAY_TEST_AES_MASTER_KEY"

    def configured(key):
        monkeypatch.setenv(env_name, base64.b64encode(key).decode("ascii"))
        store = build()
        store.configure_aes256gcm(
            master_key_env=env_name,
            master_key_file=str(config / "unused-master-key"),
        )
        return store

    return configured, config


def test_encrypted_value_survives_new_instance_and_rejects_wrong_key(aes_store_factory):
    configured, config = aes_store_factory
    key = secrets.token_bytes(32)
    value = "synthetic value for encryption"
    configured(key).set("sample-token", value, algorithm="aes256gcm")
    path = config / "secrets_store.json"
    stored = path.read_text(encoding="utf-8")
    envelope = json.loads(stored)["sample-token"]

    assert envelope.startswith("ENC:v1:aes256gcm:")
    assert value not in stored
    assert configured(key).get("sample-token") == value

    wrong_key = bytes([key[0] ^ 1]) + key[1:]
    with pytest.raises(ValueError, match="builtin decrypt failed"):
        configured(wrong_key).get("sample-token")
    assert path.read_text(encoding="utf-8") == stored


def test_configured_store_can_read_preexisting_plaintext(store_factory, aes_store_factory):
    build, _, _ = store_factory
    build().set("historical-token", "value written before encryption")
    configured, _ = aes_store_factory

    assert configured(secrets.token_bytes(32)).get("historical-token") == (
        "value written before encryption"
    )


def test_requesting_unconfigured_encryption_preserves_previous_value(store_factory):
    build, config, _ = store_factory
    store = build()
    store.set("sample-token", "previous")
    path = config / "secrets_store.json"
    original = path.read_bytes()

    with pytest.raises(ValueError, match="algorithm .* is not configured"):
        store.set("sample-token", "replacement", algorithm="aes256gcm")

    assert path.read_bytes() == original
    assert build().get("sample-token") == "previous"


def test_db_entry_uses_injected_adapter(store_factory):
    _, config, workspace = store_factory
    location = StorageLocation(medium="db", path="credentials", field="service.token")
    registry = SecretRegistry(
        config_dir=config, workspace_dir=workspace, entries={"sample-token": location}
    )
    db = create_autospec(DbMediumAdapter, instance=True, spec_set=True)
    gateway = PersistenceGateway(
        env_adapter=EnvMediumAdapter(config / ".env"),
        file_adapter=FileMediumAdapter(config_dir=config, workspace_dir=workspace),
        default_backend=DefaultFileStorageBackend(config / "secrets_store.json"),
        db_adapter=db,
    )
    store = SecretStore(registry=registry, transform=SecretTransform(), gateway=gateway)

    db.read_raw.return_value = "previous"
    assert store.get("sample-token") == "previous"
    db.read_raw.assert_called_once_with(location)
    store.set("sample-token", "replacement")
    db.write_raw.assert_called_once_with(location, "replacement")
    store.delete("sample-token")
    db.delete_raw.assert_called_once_with(location)


@pytest.mark.parametrize("action", ["get", "set", "delete"])
def test_default_store_reports_unavailable_db_adapter(store_factory, action):
    build, _, _ = store_factory
    store = build({"sample-token": {"medium": "db", "path": "credentials"}})
    args = ("sample-token", "replacement") if action == "set" else ("sample-token",)
    with pytest.raises(NotImplementedError, match="medium=db.*credentials"):
        getattr(store, action)(*args)
