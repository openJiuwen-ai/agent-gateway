# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web content masking caches config reads and skips disabled frame copies."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from agent_gateway.channel_manager.web import sensitive_mask
from agent_gateway.common.config import resolve_env_vars
from tests.unit_tests.channel._web_channel_factory import make_web_channel


@pytest.fixture(autouse=True)
def _reset_sensitive_mask(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(sensitive_mask, "_ENTERPRISE_CONFIG", None)
    monkeypatch.setattr(sensitive_mask, "_ENTERPRISE_AUTHORITATIVE", False)
    sensitive_mask.reset_sensitive_mask_state()
    yield
    sensitive_mask.reset_sensitive_mask_state()


def _replace_file(path: Path, text: str) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def _section(pattern: str = "SECRET", *, enabled: bool = True) -> dict[str, Any]:
    rules = [{"title": "secret", "pattern": pattern}] if pattern else []
    return {"enabled": enabled, "rules": rules}


def test_personal_mask_config_is_cached_and_reloads_after_file_replace(monkeypatch, tmp_path):
    path = tmp_path / "config-gateway.yaml"
    _replace_file(path, "revision: 1\n")
    raw_section = _section("SECRET")
    config_section = raw_section
    config_calls = 0

    def fake_get_config():
        nonlocal config_calls
        config_calls += 1
        return {"sensitive_mask": config_section}

    monkeypatch.setattr(sensitive_mask, "get_config_file", lambda: path)
    monkeypatch.setattr(sensitive_mask, "get_config_raw", lambda: {"sensitive_mask": raw_section})
    monkeypatch.setattr(sensitive_mask, "get_config", fake_get_config)

    assert sensitive_mask.active_web_mask_patterns() == ["SECRET"]
    assert sensitive_mask.active_web_mask_patterns() == ["SECRET"]
    assert config_calls == 1

    raw_section = _section("TOKEN")
    config_section = raw_section
    _replace_file(path, "revision: 2\n")

    assert sensitive_mask.active_web_mask_patterns() == ["TOKEN"]
    assert sensitive_mask.get_sensitive_mask_config() == {
        "enabled": True,
        "rules": [{"title": "secret", "pattern": "TOKEN"}],
    }
    assert config_calls == 2


def test_personal_mask_reloads_only_when_referenced_env_changes(monkeypatch, tmp_path):
    path = tmp_path / "config-gateway.yaml"
    _replace_file(path, "revision: 1\n")
    monkeypatch.setenv("MASK_PATTERN", "SECRET")
    config_calls = 0

    def fake_get_config():
        nonlocal config_calls
        config_calls += 1
        return {"sensitive_mask": _section(os.getenv("MASK_PATTERN") or "")}

    raw_section = _section("${MASK_PATTERN}")
    monkeypatch.setattr(sensitive_mask, "get_config_file", lambda: path)
    monkeypatch.setattr(sensitive_mask, "get_config_raw", lambda: {"sensitive_mask": raw_section})
    monkeypatch.setattr(sensitive_mask, "get_config", fake_get_config)

    assert sensitive_mask.active_web_mask_patterns() == ["SECRET"]
    assert config_calls == 1

    monkeypatch.setenv("MASK_PATTERN", "TOKEN[0-9]+")
    assert sensitive_mask.active_web_mask_patterns() == ["TOKEN[0-9]+"]
    assert config_calls == 2

    monkeypatch.setenv("UNRELATED_MASK_SETTING", "changed")
    assert sensitive_mask.active_web_mask_patterns() == ["TOKEN[0-9]+"]
    assert config_calls == 2


def test_personal_mask_refreshes_provider_dependent_env_without_env_changes(monkeypatch, tmp_path):
    path = tmp_path / "config-gateway.yaml"
    _replace_file(path, "revision: 1\n")
    monkeypatch.setenv("MASK_TOKEN", "UNRESOLVED")
    section = _section("${MASK_TOKEN}")
    provider = None
    monkeypatch.setattr("agent_gateway.common.config.get_crypto_provider", lambda: provider)
    monkeypatch.setattr(sensitive_mask, "get_config_file", lambda: path)
    monkeypatch.setattr(sensitive_mask, "get_config_raw", lambda: {"sensitive_mask": section})
    monkeypatch.setattr(sensitive_mask, "get_config", lambda: {"sensitive_mask": resolve_env_vars(section)})

    assert sensitive_mask.active_web_mask_patterns() == ["UNRESOLVED"]
    provider = SimpleNamespace(decrypt=lambda value: "SECRET")
    assert sensitive_mask.active_web_mask_patterns() == ["SECRET"]


def test_enterprise_rows_invalidate_cache_and_none_falls_back_to_file(monkeypatch, tmp_path):
    path = tmp_path / "config-gateway.yaml"
    _replace_file(path, "revision: 1\n")
    file_section = _section("FILE")
    config_calls = 0

    def fake_get_config():
        nonlocal config_calls
        config_calls += 1
        return {"sensitive_mask": file_section}

    monkeypatch.setattr(sensitive_mask, "is_enterprise", lambda: True)
    monkeypatch.setattr(sensitive_mask, "get_config_file", lambda: path)
    monkeypatch.setattr(sensitive_mask, "get_config_raw", lambda: {"sensitive_mask": file_section})
    monkeypatch.setattr(sensitive_mask, "get_config", fake_get_config)

    sensitive_mask.apply_content_masking_row({
        "enabled": True,
        "rules": [{"title": "secret", "pattern": "SECRET"}],
    })
    assert sensitive_mask.active_web_mask_patterns() == ["SECRET"]
    assert config_calls == 0

    sensitive_mask.apply_content_masking_row({
        "enabled": True,
        "rules": [{"title": "token", "pattern": "TOKEN"}],
    })
    assert sensitive_mask.active_web_mask_patterns() == ["TOKEN"]
    assert config_calls == 0

    sensitive_mask.apply_content_masking_row(None)
    assert sensitive_mask.active_web_mask_patterns() == ["FILE"]
    assert config_calls == 1

    sensitive_mask.reset_sensitive_mask_state()
    assert sensitive_mask.active_web_mask_patterns() == ["FILE"]
    assert config_calls == 2


def test_apply_content_masking_frame_skips_copy_and_reload_when_disabled(monkeypatch, tmp_path):
    path = tmp_path / "config-gateway.yaml"
    _replace_file(path, "revision: 1\n")
    config_calls: list[int] = []

    def fake_get_config():
        config_calls.append(1)
        return {"sensitive_mask": {"enabled": False, "rules": []}}

    monkeypatch.setattr(sensitive_mask, "get_config_file", lambda: path)
    monkeypatch.setattr(sensitive_mask, "get_config_raw", lambda: {"sensitive_mask": {"enabled": False, "rules": []}})
    monkeypatch.setattr(sensitive_mask, "get_config", fake_get_config)

    channel = make_web_channel()
    ws = SimpleNamespace(outbound_id="ws-1")
    frame = {"type": "event", "event": "chat.delta", "payload": {"request_id": "r1", "content": "hello"}}

    for _ in range(3):
        tails, result = channel._apply_content_masking_frame(ws, frame)
        assert tails == []
        assert result is frame
    assert len(config_calls) == 1


def test_apply_content_masking_frame_skips_unwatched_event_without_reading_config(monkeypatch):
    channel = make_web_channel()
    lookup_patterns = Mock(return_value=None)
    monkeypatch.setattr(sensitive_mask, "active_web_mask_options", lookup_patterns)
    ws = SimpleNamespace(outbound_id="ws-1")
    frame = {"type": "event", "event": "chat.processing_status", "payload": {"session_id": "s1"}}

    tails, result = channel._apply_content_masking_frame(ws, frame)
    lookup_patterns.assert_not_called()
    assert tails == []
    assert result is frame


def test_apply_content_masking_frame_masks_connection_copy_and_emits_final_tail(monkeypatch, tmp_path):
    path = tmp_path / "config-gateway.yaml"
    _replace_file(path, "revision: 1\n")
    section = _section("SECRET")

    monkeypatch.setattr(sensitive_mask, "get_config_file", lambda: path)
    monkeypatch.setattr(sensitive_mask, "get_config_raw", lambda: {"sensitive_mask": section})
    monkeypatch.setattr(sensitive_mask, "get_config", lambda: {"sensitive_mask": section})

    channel = make_web_channel()
    ws = SimpleNamespace(outbound_id="ws-1")
    delta = {
        "type": "event",
        "event": "chat.delta",
        "payload": {"session_id": "s1", "request_id": "r1", "content": "hello SEC"},
    }

    tails, masked = channel._apply_content_masking_frame(ws, delta)
    assert tails == []
    assert masked is not delta
    assert masked["payload"] is not delta["payload"]
    assert masked["payload"]["content"] == "hello "
    assert delta["payload"]["content"] == "hello SEC"

    final = {
        "type": "event",
        "event": "chat.final",
        "payload": {"session_id": "s1", "request_id": "r1", "content": "done SECRET"},
    }
    tails, masked_final = channel._apply_content_masking_frame(ws, final)
    assert [tail["event"] for tail in tails] == ["chat.delta"]
    assert tails[0]["payload"]["content"] == "SEC"
    assert "CRET" not in masked_final["payload"]["content"]
    assert "＊＊＊＊" in masked_final["payload"]["content"]
    assert masked_final is not final
    assert final["payload"]["content"] == "done SECRET"


def test_apply_content_masking_frame_fails_open_when_config_load_raises(monkeypatch, tmp_path):
    path = tmp_path / "config-gateway.yaml"
    _replace_file(path, "revision: 1\n")

    def broken_get_config():
        raise RuntimeError("config unavailable")

    monkeypatch.setattr(sensitive_mask, "get_config_file", lambda: path)
    monkeypatch.setattr(sensitive_mask, "get_config_raw", lambda: {"sensitive_mask": {"enabled": True, "rules": []}})
    monkeypatch.setattr(sensitive_mask, "get_config", broken_get_config)

    channel = make_web_channel()
    ws = SimpleNamespace(outbound_id="ws-1")
    frame = {"type": "event", "event": "chat.delta", "payload": {"request_id": "r1", "content": "SECRET"}}

    tails, result = channel._apply_content_masking_frame(ws, frame)
    assert tails == []
    assert result is frame


def test_disabling_mask_flushes_pending_stream_once(monkeypatch, tmp_path):
    path = tmp_path / "config-gateway.yaml"
    _replace_file(path, "revision: 1\n")
    section = _section("SECRET")
    config_calls: list[int] = []

    def fake_get_config():
        config_calls.append(1)
        return {"sensitive_mask": section}

    monkeypatch.setattr(sensitive_mask, "get_config_file", lambda: path)
    monkeypatch.setattr(sensitive_mask, "get_config_raw", lambda: {"sensitive_mask": section})
    monkeypatch.setattr(sensitive_mask, "get_config", fake_get_config)

    channel = make_web_channel()
    ws = SimpleNamespace(outbound_id="ws-1")
    delta = {
        "type": "event",
        "event": "chat.delta",
        "payload": {"session_id": "s1", "request_id": "r1", "content": "hello SEC"},
    }
    _, masked = channel._apply_content_masking_frame(ws, delta)
    assert masked["payload"]["content"] == "hello "

    section = {"enabled": False, "rules": []}
    _replace_file(path, "revision: 2\n")
    final = {"type": "event", "event": "chat.final", "payload": {"session_id": "s1", "request_id": "r1", "content": ""}}

    tails, result = channel._apply_content_masking_frame(ws, final)
    assert [tail["payload"]["content"] for tail in tails] == ["SEC"]
    assert not sensitive_mask.pop_final_tail_frames(final["payload"], "r1", "ws-1")
    assert result is final
    assert len(config_calls) == 2
