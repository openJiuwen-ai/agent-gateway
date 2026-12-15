# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""File-level compatibility checks for importing and exporting cron jobs."""

import json

import pytest

from agent_gateway.cron.cron_json_convert import main


def convert(source, destination, target):
    original = source.read_bytes()
    assert main(["--input", str(source), "--output", str(destination), "--to", target]) == 0
    assert source.read_bytes() == original
    return json.loads(destination.read_text(encoding="utf-8"))


@pytest.fixture
def external_job():
    return {
        "id": "digest",
        "name": "早报",
        "enabled": True,
        "description": "fallback",
        "schedule": {"kind": "cron", "expr": "0 8 * * 1-5", "tz": "Asia/Shanghai"},
        "delivery": {"mode": "announce", "channel": "webchat"},
        "payload": {"kind": "systemEvent", "text": "发送工作日早报"},
        "createdAtMs": 1250,
        "updatedAtMs": 9875,
    }


@pytest.mark.parametrize("target", ["jiuwenswarm", "jiuwenclaw"])
def test_import_accepts_bom_and_preserves_mixed_job_order(tmp_path, external_job, target):
    source = tmp_path / "export.json"
    destination = tmp_path / "nested" / "jobs.json"
    native = {"id": "native", "cron_expr": "* * * * *", "timezone": "UTC", "custom": 42}
    source.write_text(
        json.dumps({"jobs": [native, None, external_job]}, ensure_ascii=False),
        encoding="utf-8-sig",
    )
    original = source.read_bytes()

    result = convert(source, destination, target)

    assert result == {
        "version": 1,
        "jobs": [
            native,
            {
                "id": "digest",
                "name": "早报",
                "enabled": True,
                "description": "发送工作日早报",
                "cron_expr": "0 8 * * 1-5",
                "timezone": "Asia/Shanghai",
                "wake_offset_seconds": 0,
                "targets": "web",
                "created_at": 1.25,
                "updated_at": 9.875,
            },
        ],
    }
    assert source.read_bytes() == original


@pytest.mark.parametrize("channel, external", [("web", "webchat"), ("dingtalk", "dingtalk")])
def test_export_and_reimport_preserve_job_semantics(tmp_path, channel, external):
    source = tmp_path / "native.json"
    exported = tmp_path / "external.json"
    restored = tmp_path / "restored.json"
    job = {
        "id": "evening",
        "name": "Daily reminder",
        "enabled": False,
        "cron_expr": "30 17 * * *",
        "timezone": "UTC",
        "description": "prepare tomorrow's schedule",
        "targets": channel,
        "wake_offset_seconds": 0,
        "created_at": 0.0,
        "updated_at": 12.375,
    }
    source.write_text(json.dumps({"jobs": [job]}), encoding="utf-8")

    item, = convert(source, exported, "openclaw")["jobs"]
    assert item["delivery"] == {"mode": "announce", "channel": external}
    assert item["payload"] == {"kind": "systemEvent", "text": job["description"]}
    assert item["schedule"] == {
        "kind": "cron", "expr": "30 17 * * *", "tz": "UTC", "staggerMs": 0
    }
    assert item["createdAtMs"] == 0
    assert item["updatedAtMs"] == 12375
    assert item["enabled"] is False
    assert convert(exported, restored, "jiuwenclaw")["jobs"] == [job]


def test_import_prefers_native_timestamps_and_falls_back_to_legacy_fields(tmp_path, external_job):
    external_job.update(created_at=0.0, updated_at=3.75, targets="feishu")
    external_job.pop("delivery")
    external_job["payload"] = {"kind": "systemEvent", "text": " "}
    source = tmp_path / "source.json"
    source.write_text(json.dumps({"jobs": [external_job]}), encoding="utf-8")

    job, = convert(source, tmp_path / "result.json", "jiuwenswarm")["jobs"]
    assert job["description"] == "fallback"
    assert job["targets"] == "feishu"
    assert job["created_at"] == 0.0
    assert job["updated_at"] == 3.75


@pytest.mark.parametrize("invalid, error", [("{", json.JSONDecodeError), ("[]", ValueError)])
def test_invalid_source_does_not_replace_existing_destination(tmp_path, invalid, error):
    source = tmp_path / "source.json"
    destination = tmp_path / "jobs.json"
    existing = b'{"jobs":[{"id":"keep"}]}'
    destination.write_bytes(existing)
    source.write_text(invalid, encoding="utf-8")

    with pytest.raises(error):
        convert(source, destination, "openclaw")

    assert destination.read_bytes() == existing
