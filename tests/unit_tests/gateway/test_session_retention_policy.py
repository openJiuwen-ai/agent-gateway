# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Verify retention decisions against isolated session and history directories."""

import os
from types import SimpleNamespace

import pytest

from agent_gateway import cleanup


DAY = 86400
NOW = 1700000000


@pytest.fixture
def profile(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    workspace = tmp_path / "workspace"
    data = tmp_path / "data"
    sessions.mkdir()
    for root in (workspace, data):
        (root / ".agent_history").mkdir(parents=True)
    monkeypatch.setattr(cleanup, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(cleanup, "get_agent_workspace_dir", lambda: workspace)
    monkeypatch.setattr(cleanup, "get_profile_data_dir", lambda: data)
    monkeypatch.setattr(cleanup, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.delenv("CLEANUP_PERIOD_DAYS", raising=False)
    return sessions, workspace, data


def create_session(sessions, name, age_seconds):
    folder = sessions / name
    folder.mkdir()
    (folder / "state").write_text(name, encoding="utf-8")
    timestamp = NOW - age_seconds
    os.utime(folder, (timestamp, timestamp))
    return folder


def history(root, session):
    path = root / ".agent_history" / f"file_ops_jiuwenswarm_{session}.json"
    path.write_text("[]", encoding="utf-8")
    return path


@pytest.mark.parametrize("configured,override,days", [
    (2, None, 2),
    (2, "1", 1),
    (2, "", 2),
    (-1, None, 30),
    (2, "invalid", 30),
])
def test_cleanup_preserves_exact_retention_boundary(profile, monkeypatch, configured, override, days):
    sessions, _, _ = profile
    monkeypatch.setattr(cleanup, "get_config", lambda: {"session_cleanup": {"retention_days": configured}})
    if override is not None:
        monkeypatch.setenv("CLEANUP_PERIOD_DAYS", override)
    expired = create_session(sessions, "expired", days * DAY + 1)
    boundary = create_session(sessions, "boundary", days * DAY)
    recent = create_session(sessions, "recent", days * DAY - 1)
    assert cleanup.cleanup_old_sessions() == {"removed": 1, "errors": 0}
    assert not expired.exists()
    for folder in (boundary, recent):
        assert (folder / "state").read_text(encoding="utf-8") == folder.name


@pytest.mark.parametrize("configured,override", [(0, None), (1, "0")])
async def test_disabled_cycle_keeps_expired_sessions_and_orphan_history(profile, monkeypatch, configured, override):
    sessions, workspace, data = profile
    monkeypatch.setattr(cleanup, "get_config", lambda: {"session_cleanup": {"retention_days": configured}})
    if override is not None:
        monkeypatch.setenv("CLEANUP_PERIOD_DAYS", override)
    old = create_session(sessions, "long-expired", 90 * DAY)
    orphan_logs = [history(root, "no-such-session") for root in (workspace, data)]

    await cleanup.run_cleanup()

    assert (old / "state").is_file()
    assert all(path.is_file() for path in orphan_logs)


async def test_full_cycle_removes_history_of_just_expired_session(profile, monkeypatch):
    sessions, workspace, data = profile
    monkeypatch.setattr(cleanup, "get_config", lambda: {"session_cleanup": {"retention_days": 1}})
    expired = create_session(sessions, "expired", DAY + 1)
    active = create_session(sessions, "active", 60)
    removed = [history(root, "expired") for root in (workspace, data)]
    retained = [history(root, "active") for root in (workspace, data)]
    unrelated = workspace / ".agent_history" / "notes.json"
    unrelated.write_text("{}", encoding="utf-8")

    await cleanup.run_cleanup()

    assert not expired.exists()
    assert active.is_dir()
    assert not any(path.exists() for path in removed)
    assert all(path.is_file() for path in retained)
    assert unrelated.read_text(encoding="utf-8") == "{}"
