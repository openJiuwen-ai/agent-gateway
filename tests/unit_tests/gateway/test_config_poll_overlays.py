# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Check the deployed audit gate and Web masking state across polling rounds."""

from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.channel_manager.web import sensitive_mask as mask
from agent_gateway.config.audit import access as audit
from agent_gateway.config_poll import syncer
from agent_gateway.enterprise.capabilities.audit import audit_gate
from agent_gateway.enterprise.config.manager_config.core.application_config.audit_log_config import (
    AuditLogConfigService,
)
from agent_gateway.enterprise.config.manager_config.core.application_config.content_masking_config import (
    ContentMaskingConfigService,
)
from tests.unit_tests.channel._web_channel_factory import make_web_channel


@pytest.fixture
def overlay(monkeypatch, tmp_path):
    manager = Mock()
    repo = AsyncMock()
    store = AsyncMock()
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr("agent_gateway.config.enterprise.access.get_enterprise_record_repository", lambda _: repo)
    monkeypatch.setattr("agent_gateway.storage.access.get_persistent_store", lambda: store)
    monkeypatch.setattr("agent_gateway.config.user_preference.get_user_preference_service", AsyncMock)
    monkeypatch.setattr(audit, "get_audit_manager", lambda: manager)
    monkeypatch.setattr(audit_gate, "_audit_config_enabled", False)
    monkeypatch.setattr(audit_gate, "_audit_config_generation", 0, raising=False)
    monkeypatch.setattr(mask, "is_enterprise", lambda: True)
    monkeypatch.setattr(mask, "_ENTERPRISE_CONFIG", None)
    monkeypatch.setattr(mask, "_ENTERPRISE_AUTHORITATIVE", False)
    monkeypatch.setattr(mask, "_STATE_CACHE", None)
    monkeypatch.setattr(mask, "_STATE_GENERATION", 0)
    monkeypatch.setattr(mask, "_COMPILED", None)
    monkeypatch.setattr(mask, "_STREAMS", OrderedDict())
    monkeypatch.setattr(mask, "get_config_dir", lambda: tmp_path)
    (tmp_path / "config.yaml").write_text(
        "sensitive_mask:\n  enabled: true\n  rules: [{title: example, pattern: SECRET}]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(syncer, "POLL_TABLES", ("audit_log_config", "content_masking_config"))
    return SimpleNamespace(manager=manager, repo=repo, store=store, poll=syncer.ConfigPollSyncer().run_once)


def _audit_row(node):
    return {"id": 1, "revision": 1, "body": {"node": node}}


def _mask_row(pattern):
    return {
        "id": 1, "revision": 1, "enabled": bool(pattern),
        "rules": [{"title": "example", "pattern": pattern}] if pattern else [],
    }


def _web_content():
    frame = {"type": "event", "event": "chat.final", "payload": {"content": "SECRET"}}
    ws = SimpleNamespace(outbound_id="poll-viewer")
    _, result = make_web_channel()._apply_content_masking_frame(ws, frame)
    assert frame["payload"]["content"] == "SECRET"
    return result["payload"]["content"]


async def test_empty_poll_after_failed_read_clears_cold_overlays_once(overlay):
    overlay.repo.get.return_value = _audit_row("cold")
    overlay.repo.list.return_value = [_mask_row("")]
    await audit.reload_audit_log_config_from_db()
    await mask.reload_content_masking_from_db()
    overlay.store.list.side_effect = [OSError(), OSError(), [], [], [], []]
    await overlay.poll()
    assert audit_gate.is_audit_config_enabled()
    assert _web_content() == "SECRET"

    await overlay.poll()
    assert not audit_gate.is_audit_config_enabled()
    assert "＊＊＊＊" in _web_content()
    options = mask.active_web_mask_options()
    await overlay.poll()
    assert mask.active_web_mask_options() is options
    assert overlay.manager.apply_config.call_count == 2


async def test_late_rows_do_not_undo_manager_deletes_and_can_be_retried(overlay):
    overlay.repo.list.return_value = [_mask_row("")]

    async def read_across_delete(table):
        if table == "audit_log_config":
            await AuditLogConfigService().delete()
            return [_audit_row("old")]
        await ContentMaskingConfigService().delete()
        return [_mask_row("")]

    overlay.store.list.side_effect = read_across_delete
    await overlay.poll()
    overlay.repo.delete.assert_awaited_once()
    overlay.repo.delete_by_row_id.assert_awaited_once_with(1)
    assert not audit_gate.is_audit_config_enabled()
    assert "＊＊＊＊" in _web_content()

    overlay.store.list.side_effect = [[_audit_row("old")], [_mask_row("")]]
    await overlay.poll()
    assert audit_gate.is_audit_config_enabled()
    assert _web_content() == "SECRET"


async def test_unchanged_rows_reconcile_local_replacements_but_not_every_round(overlay):
    overlay.store.list.side_effect = [[_audit_row("database")], [_mask_row("SECRET")]] * 3
    await overlay.poll()
    audit.apply_audit_log_config_row(_audit_row("local"))
    mask.apply_content_masking_row(_mask_row("OTHER"))
    assert _web_content() == "SECRET"

    await overlay.poll()
    assert overlay.manager.apply_config.call_args.args[0]["node"] == "database"
    assert "＊＊＊＊" in _web_content()
    options = mask.active_web_mask_options()
    await overlay.poll()
    assert mask.active_web_mask_options() is options
    assert overlay.manager.apply_config.call_count == 3


async def test_late_empty_result_cannot_clear_replacement_with_same_switch(overlay):
    overlay.store.list.side_effect = [[_audit_row("first")], [_mask_row("OTHER")]]
    await overlay.poll()

    async def read_across_replacement(table):
        if table == "audit_log_config":
            audit.apply_audit_log_config_row(_audit_row("next"))
        else:
            mask.apply_content_masking_row(_mask_row("NEW"))
        return []

    overlay.store.list.side_effect = read_across_replacement
    await overlay.poll()
    assert audit_gate.is_audit_config_enabled()
    assert overlay.manager.apply_config.call_args.args[0]["node"] == "next"
    assert mask.active_web_mask_patterns() == ["NEW"]
    overlay.store.list.side_effect = [[], []]
    await overlay.poll()
    assert not audit_gate.is_audit_config_enabled()
    assert mask.active_web_mask_patterns() == ["SECRET"]


async def test_failed_audit_apply_retries_without_interrupting_mask_stream(overlay):
    mask.apply_content_masking_row(_mask_row("SECRET"))
    payload = {"content": "waiting SEC"}
    mask.apply_web_event_mask("chat.delta", payload, "r", "ws")
    assert payload["content"] == "waiting "
    overlay.manager.apply_config.side_effect = [RuntimeError("audit unavailable"), None]
    overlay.store.list.side_effect = [[_audit_row("db")], [_mask_row("")]] * 2

    await overlay.poll()
    assert not audit_gate.is_audit_config_enabled()
    assert _web_content() == "SECRET"
    tails = mask.pop_final_tail_frames({}, "r", "ws")
    assert [frame["payload"]["content"] for frame in tails] == ["SEC"]
    assert not mask.pop_final_tail_frames({}, "r", "ws")

    await overlay.poll()
    assert audit_gate.is_audit_config_enabled()
    assert overlay.manager.apply_config.call_count == 2
