# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Pending follow-ups share a directory across channels and principals."""

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_gateway.routing import interaction_context as context
from agent_gateway.routing.interaction_context import PendingInteraction


_NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "get_interactions_dir", lambda: tmp_path)
    monkeypatch.setattr(context, "time", SimpleNamespace(time=lambda: _NOW))


def _save(identifier: str, age: int, **overrides) -> Path:
    data = {
        "interaction_id": identifier,
        "mode": "group" if identifier.startswith("gpq_") else "dm",
        "origin_channel_id": "feishu",
        "origin_session_id": "chat",
        "origin_content": "request",
        "origin_sender_name": "Sender",
        "origin_sender_id": "sender",
        "question": "follow up",
        "target_user_id": "owner",
        "created_at": _NOW - age,
    }
    interaction = PendingInteraction(**{**data, **overrides})
    interaction.save()
    return interaction._path()


def test_lookup_reads_each_file_once_and_cleans_other_channels(tmp_path, monkeypatch):
    dm = _save("iact_feishu_1", 10)
    group = _save("gpq_chat_owner", 20)
    other = _save("iact_wecom_2", 30)
    stale = _save("iact_wecom_3", 86_401, status="answered")
    broken = tmp_path / "gpq_bad.json"
    broken.write_text("{invalid", encoding="utf-8")
    reads = Counter()
    read_text = Path.read_text

    def count(path, *args, **kwargs):
        reads[path] += 1
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", count)
    assert PendingInteraction.find_pending("feishu", "owner").interaction_id == group.stem
    assert not stale.exists()
    assert other.exists() and broken.exists()
    assert reads == Counter([dm, group, other, stale, broken])


@pytest.mark.parametrize("group_age, result", [(10, "iact_feishu_1"), (11, "gpq_chat_owner")])
def test_oldest_wins_with_dm_first_only_for_ties(group_age, result, monkeypatch):
    group = _save("gpq_chat_owner", group_age)
    dm = _save("iact_feishu_1", 10)
    original = context.glob.glob

    def group_first(*args, **kwargs):
        return sorted(original(*args, **kwargs), key=lambda name: Path(name).stem != group.stem)

    monkeypatch.setattr(context.glob, "glob", group_first)
    assert PendingInteraction.find_pending("feishu", "owner").interaction_id == result
    assert group.exists() and dm.exists()


def test_filters_both_identities_and_status_while_preserving_ttl_boundary(tmp_path):
    expired = _save("iact_feishu_expired", 86_401)
    boundary = _save("iact_feishu_boundary", 86_400, target_user_id="", principal_id="owner")
    _save("iact_feishu_wrong_principal", 80, principal_id="other")
    _save("gpq_wrong_target", 70, principal_id="owner", target_user_id="other")
    _save("iact_feishu_answered", 60, status="answered")
    _save("iact_feishu2_other_channel", 50)
    _save("unrelated", 40)
    invalid = tmp_path / "gpq_missing_fields.json"
    invalid.write_text(json.dumps({"created_at": _NOW - 30}), encoding="utf-8")
    assert PendingInteraction.find_pending("feishu", "owner").interaction_id == boundary.stem
    assert not expired.exists()
    boundary.unlink()
    assert PendingInteraction.find_pending("feishu", "owner") is None
    assert invalid.exists()


def test_standalone_cleanup_uses_custom_ttl_without_requiring_full_records(tmp_path):
    old = _save("gpq_old", 61)
    recent = _save("iact_wecom_current", 60)
    partial = tmp_path / "legacy.json"
    partial.write_text(json.dumps({"created_at": str(_NOW - 90)}), encoding="utf-8")
    invalid = tmp_path / "invalid.json"
    invalid.write_text("not JSON", encoding="utf-8")
    assert PendingInteraction.cleanup_expired(ttl=60) == 2
    assert not old.exists() and not partial.exists()
    assert recent.exists() and invalid.exists()
    assert PendingInteraction.cleanup_expired(ttl=60) == 0


def test_failed_expiry_and_incomplete_candidates_do_not_hide_valid_reply(tmp_path, monkeypatch):
    expired = _save("iact_feishu_stale", 86_401)
    incomplete = tmp_path / "gpq_partial.json"
    incomplete.write_text(json.dumps({"created_at": _NOW - 50}), encoding="utf-8")
    _save("iact_feishu_text_time", 10, created_at=str(_NOW - 40))
    valid = _save("gpq_valid", 20)
    legacy = json.loads(valid.read_text(encoding="utf-8"))
    del legacy["status"]
    legacy["extra"] = "ignored"
    valid.write_text(json.dumps(legacy), encoding="utf-8")
    unlink = Path.unlink

    def fail_one(path, *args, **kwargs):
        if path == expired:
            raise PermissionError("busy")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_one)
    assert PendingInteraction.find_pending("feishu", "owner").interaction_id == valid.stem
    assert expired.exists() and incomplete.exists()
    assert PendingInteraction.cleanup_expired() == 0


def test_lookup_handles_interactions_directory_with_glob_characters(tmp_path, monkeypatch):
    interactions = tmp_path / "interactions[archive]"
    monkeypatch.setattr(context, "get_interactions_dir", lambda: interactions)
    dm = _save("iact_feishu_1", 10)
    group = _save("gpq_chat_owner", 20)
    stale = _save("iact_wecom_2", 86_401, status="answered")

    assert PendingInteraction.find_pending("feishu", "owner").interaction_id == group.stem
    assert dm.exists() and group.exists()
    assert not stale.exists()
