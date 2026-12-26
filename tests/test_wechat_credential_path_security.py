# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Security tests confining WeChat credential_file unlink and write inside ~/.wx-ai-bridge."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

try:
    from agent_gateway.channel_manager.im_platforms.wechat import wechat_connect
except ModuleNotFoundError:
    _repo_root = Path(__file__).resolve().parents[1]

    def _ensure_pkg(name: str):
        if name not in sys.modules:
            m = types.ModuleType(name)
            m.__path__ = []
            sys.modules[name] = m
        return sys.modules[name]

    for pkg in (
        "e2a",
        "agent_gateway",
        "agent_gateway.channel_manager",
        "agent_gateway.channel_manager.im_platforms",
        "agent_gateway.channel_manager.im_platforms.wechat",
        "agent_gateway.routing",
    ):
        _ensure_pkg(pkg)

    _e2a_msg = types.ModuleType("e2a.message")
    _e2a_msg.EventType = types.SimpleNamespace(CHAT_ERROR="chat.error", HEALTH_CHECK_RELAY="hc")
    _e2a_msg.Message = object
    _e2a_msg.ReqMethod = object
    sys.modules["e2a.message"] = _e2a_msg

    _base = types.ModuleType("agent_gateway.channel_manager.base")
    _base.BaseChannel = object
    _base.ChannelMetadata = object
    _base.RobotMessageRouter = object
    _base.is_web_only_telemetry_event = lambda *a, **kw: False
    sys.modules["agent_gateway.channel_manager.base"] = _base

    _id = types.ModuleType("agent_gateway.channel_manager.im_platforms.inbound_dispatch")
    _id.dispatch_inbound_message = lambda *a, **kw: None
    sys.modules["agent_gateway.channel_manager.im_platforms.inbound_dispatch"] = _id

    _md = types.ModuleType("agent_gateway.channel_manager.im_platforms.message_dedup")
    _md.MessageDeduplicator = object
    sys.modules["agent_gateway.channel_manager.im_platforms.message_dedup"] = _md

    _tc = types.ModuleType("agent_gateway.channel_manager.im_platforms.thinking_content")
    _tc.is_thinking_only_content = lambda *a, **kw: False
    _tc.strip_think_tags = lambda s: s
    sys.modules["agent_gateway.channel_manager.im_platforms.thinking_content"] = _tc

    _rk = types.ModuleType("agent_gateway.routing.keys")
    _rk.DeliveryTarget = object
    sys.modules["agent_gateway.routing.keys"] = _rk

    _rs = types.ModuleType("agent_gateway.routing.session_sharing")
    _rs.RoutingTarget = object
    sys.modules["agent_gateway.routing.session_sharing"] = _rs

    _spec = importlib.util.spec_from_file_location(
        "wechat_connect_under_test",
        _repo_root
        / "agent_gateway"
        / "channel_manager"
        / "im_platforms"
        / "wechat"
        / "wechat_connect.py",
    )
    assert _spec and _spec.loader
    wechat_connect = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = wechat_connect
    _spec.loader.exec_module(wechat_connect)


def test_clear_wechat_bound_session_refuses_arbitrary_file_unlink(tmp_path: Path, monkeypatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    victim = tmp_path / "important_victim.txt"
    victim.write_text("DO NOT DELETE", encoding="utf-8")

    # Attempt arbitrary deletion outside ~/.wx-ai-bridge
    wechat_connect.clear_wechat_bound_session({"credential_file": str(victim), "bot_token": "tok"})
    assert victim.exists(), "Arbitrary file outside ~/.wx-ai-bridge must NOT be unlinked"

    # Attempt path traversal
    traversal = str(fake_home / ".wx-ai-bridge" / ".." / ".." / "important_victim.txt")
    wechat_connect.clear_wechat_bound_session({"credential_file": traversal})
    assert victim.exists(), "Path traversal must NOT unlink outside ~/.wx-ai-bridge"


def test_clear_wechat_bound_session_deletes_valid_credential_json(tmp_path: Path, monkeypatch) -> None:
    fake_home = tmp_path / "home"
    bridge_dir = fake_home / ".wx-ai-bridge"
    bridge_dir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    cred = bridge_dir / "credentials.json"
    cred.write_text('{"botToken": "secret"}', encoding="utf-8")

    out = wechat_connect.clear_wechat_bound_session({"credential_file": str(cred), "bot_token": "secret"})
    assert not cred.exists()
    assert out["bot_token"] == ""


def test_resolve_safe_credential_path_rejects_non_json_and_outside_dir(tmp_path: Path, monkeypatch) -> None:
    fake_home = tmp_path / "home"
    (fake_home / ".wx-ai-bridge").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    with pytest.raises(ValueError):
        wechat_connect._resolve_safe_credential_path(str(fake_home / ".wx-ai-bridge" / "not_json.txt"))
    with pytest.raises(ValueError):
        wechat_connect._resolve_safe_credential_path(str(tmp_path / "outside.json"))
