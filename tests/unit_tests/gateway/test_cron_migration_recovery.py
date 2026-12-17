# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import json

import pytest

from agent_gateway.runtime.cron import file_migration


@pytest.fixture
def stores(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    previous = workspace / "gateway" / "cron" / "cron_jobs.json"
    agent = tmp_path / "agent" / "cron_jobs.json"
    destination = tmp_path / "profile" / "cron_jobs.json"
    for path in (previous, agent):
        path.parent.mkdir(parents=True)
    monkeypatch.setattr(file_migration.paths, "get_user_workspace_dir", lambda: workspace)
    monkeypatch.setattr(file_migration, "get_legacy_cron_jobs_path", lambda: agent)
    return previous, agent, destination


def owners(path):
    return path.with_name("cron_lifecycle_owners.json")


def write(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


def read(path):
    return json.loads(path.read_bytes())


@pytest.mark.parametrize("gateway_owners", [None, ["gateway-owner"]])
def test_previous_gateway_store_supplies_jobs_and_owners_together(stores, gateway_owners):
    previous, agent, destination = stores
    write(previous, {"jobs": [{"id": "from-gateway"}]})
    write(agent, {"jobs": [{"id": "stale-agent-job"}]})
    write(owners(agent), {"owners": ["stale-agent-owner"]})
    if gateway_owners is not None:
        write(owners(previous), {"owners": gateway_owners})

    file_migration.migrate_legacy_cron_files(destination)

    assert read(destination) == {"jobs": [{"id": "from-gateway"}]}
    assert read(owners(destination)) == {"owners": gateway_owners or []}
    assert read(owners(agent)) == {"owners": ["stale-agent-owner"]}


def test_retry_after_registry_error_keeps_updated_destination_jobs(stores):
    previous, _, destination = stores
    write(previous, {"jobs": [{"id": "original"}]})
    write(owners(previous), {"owners": None})
    with pytest.raises(ValueError, match="Invalid legacy cron data"):
        file_migration.migrate_legacy_cron_files(destination)

    assert read(destination) == {"jobs": [{"id": "original"}]}
    assert not owners(destination).exists()
    write(destination, {"jobs": [{"id": "updated-after-import"}]})
    write(owners(previous), {"owners": ["restored"]})

    file_migration.migrate_legacy_cron_files(destination)

    assert read(destination) == {"jobs": [{"id": "updated-after-import"}]}
    assert read(owners(destination)) == {"owners": ["restored"]}


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_agent_fallback_preserves_original_bytes_and_unknown_fields(stores, encoding):
    _, agent, destination = stores
    jobs = {"jobs": [{"id": "digest", "name": "早报", "custom": 42}], "version": 2}
    registry = {"owners": ["digest"], "extension": True}
    for source, payload in (
        (agent, jobs),
        (owners(agent), registry),
    ):
        source.write_bytes(json.dumps(payload, ensure_ascii=False, indent=2).encode(encoding))
    originals = (agent.read_bytes(), owners(agent).read_bytes())

    file_migration.migrate_legacy_cron_files(destination)

    assert (destination.read_bytes(), owners(destination).read_bytes()) == originals
    assert (agent.read_bytes(), owners(agent).read_bytes()) == originals


@pytest.mark.parametrize("invalid", [[], {}, {"jobs": None}, {"jobs": {}}])
def test_invalid_jobs_leave_both_destinations_unpublished(stores, invalid):
    previous, agent, destination = stores
    write(previous, invalid)
    write(agent, {"jobs": [{"id": "stale"}]})
    original = previous.read_bytes()

    with pytest.raises(ValueError, match="Invalid legacy cron data"):
        file_migration.migrate_legacy_cron_files(destination)

    assert not destination.exists()
    assert not owners(destination).exists()
    assert previous.read_bytes() == original
