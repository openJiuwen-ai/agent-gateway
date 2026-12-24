# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for PTC mode matrix, E2A compat, and unknown ptc.* rejection (PTC-V-02)."""

from __future__ import annotations

import pytest
from e2a.message import EventType, Message, Mode, ReqMethod

import agent_gateway  # noqa: F401 - triggers protocol_compat initialization
from agent_gateway.channel_manager.web.agentos_compat import _mode as agentos_compat_mode
from agent_gateway.common.mode_matrix import (
    NEW_CANONICAL_MODES,
    NEW_PTC_CODE_NORMAL,
    NEW_PTC_CODE_PLAN,
    NEW_PTC_WORK_NORMAL,
    NEW_PTC_WORK_PLAN,
    PLAN_CANONICAL_MODES,
    PTC_CANONICAL_MODES,
    SINGLE_AGENT_CANONICAL_MODES,
    base_mode_without_plan,
    canonicalize_mode_text,
    compose_web_mode,
    is_code_profile_mode,
    is_plan_mode,
    is_ptc_mode,
    is_single_agent_mode,
    resolve_new_canonical_mode,
    resolve_request_mode,
    supports_single_agent_permission_profile,
)
from agent_gateway.message_handler.command_parser.slash_command import (
    ModeSubcommand,
    ParsedControlAction,
    parse_channel_control_text,
)
from agent_gateway.message_handler.message_handler import (
    _KNOWN_PTC_MODE_INPUTS,
    _NON_STREAM_PTC_NOTICE,
    ChannelMode,
    MessageHandler,
    channel_mode_from_str,
)
from agent_gateway.runtime.cron.models import CRON_JOB_MODES


def _chat_send(*, mode: str, enable_streaming: bool = True) -> Message:
    return Message(
        id="msg-ptc-1",
        type="request",
        channel_id="web",
        session_id="sess-ptc",
        req_method=ReqMethod.CHAT_SEND,
        params={"content": "scan files", "mode": mode},
        timestamp=0.0,
        ok=True,
        enable_streaming=enable_streaming,
    )


@pytest.mark.parametrize(
    ("raw_mode", "expected"),
    [
        ("ptc", ("ptc", "work", NEW_PTC_WORK_NORMAL)),
        ("ptc.work", ("ptc", "work", NEW_PTC_WORK_NORMAL)),
        ("ptc.work.normal", ("ptc", "work", NEW_PTC_WORK_NORMAL)),
        ("ptc.work.plan", ("ptc", "work.plan", NEW_PTC_WORK_PLAN)),
        ("ptc.code", ("ptc", "code", NEW_PTC_CODE_NORMAL)),
        ("ptc.code.normal", ("ptc", "code", NEW_PTC_CODE_NORMAL)),
        ("ptc.code.plan", ("ptc", "code.plan", NEW_PTC_CODE_PLAN)),
    ],
)
def test_resolve_new_canonical_mode_for_ptc_never_collapses_to_code(raw_mode: str, expected):
    assert resolve_new_canonical_mode(raw_mode) == expected


def test_ptc_mode_sets_and_helpers():
    for mode in (
        NEW_PTC_WORK_NORMAL,
        NEW_PTC_WORK_PLAN,
        NEW_PTC_CODE_NORMAL,
        NEW_PTC_CODE_PLAN,
    ):
        assert mode in NEW_CANONICAL_MODES
        assert mode in SINGLE_AGENT_CANONICAL_MODES
        assert mode in PTC_CANONICAL_MODES
        assert is_ptc_mode(mode) is True
        assert is_single_agent_mode(mode) is True

    assert is_code_profile_mode(NEW_PTC_CODE_NORMAL) is True
    assert is_code_profile_mode(NEW_PTC_CODE_PLAN) is True
    assert is_code_profile_mode("ptc.code") is True
    assert is_code_profile_mode(NEW_PTC_WORK_NORMAL) is False
    assert is_code_profile_mode(NEW_PTC_WORK_PLAN) is False

    assert NEW_PTC_WORK_PLAN in PLAN_CANONICAL_MODES
    assert NEW_PTC_CODE_PLAN in PLAN_CANONICAL_MODES
    assert is_plan_mode(NEW_PTC_WORK_PLAN) is True
    assert is_plan_mode(NEW_PTC_CODE_PLAN) is True
    assert base_mode_without_plan(NEW_PTC_WORK_PLAN) == NEW_PTC_WORK_NORMAL
    assert base_mode_without_plan(NEW_PTC_CODE_PLAN) == NEW_PTC_CODE_NORMAL


def test_web_composition_for_ptc():
    assert compose_web_mode("ptc", "work") == ("ptc", "work", NEW_PTC_WORK_NORMAL)
    assert compose_web_mode("ptc", "code") == ("ptc", "code", NEW_PTC_CODE_NORMAL)

    def _legacy_fallback(mode_text: str, *, work_mode: str | None = None):
        resolved = resolve_new_canonical_mode(mode_text)
        assert resolved is not None
        return resolved

    work_res = resolve_request_mode(
        {"mode": "ptc", "work_mode": "work"}, _legacy_fallback
    )
    assert work_res.manager_mode == "ptc"
    assert work_res.sub_mode == "work"
    assert work_res.canonical_mode == NEW_PTC_WORK_NORMAL
    assert work_res.is_code_profile is False
    assert work_res.from_web_composition is True

    code_res = resolve_request_mode(
        {"mode": "ptc", "work_mode": "code"}, _legacy_fallback
    )
    assert code_res.manager_mode == "ptc"
    assert code_res.sub_mode == "code"
    assert code_res.canonical_mode == NEW_PTC_CODE_NORMAL
    assert code_res.is_code_profile is True
    assert code_res.from_web_composition is True

    explicit_code = resolve_request_mode(
        {"mode": "ptc.code.normal"}, _legacy_fallback
    )
    assert explicit_code.manager_mode == "ptc"
    assert explicit_code.sub_mode == "code"
    assert explicit_code.canonical_mode == NEW_PTC_CODE_NORMAL
    assert explicit_code.is_code_profile is True
    assert explicit_code.profile == "code"


def test_supports_single_agent_permission_profile_for_ptc():
    assert supports_single_agent_permission_profile("ptc.work.normal", "work") is True
    assert supports_single_agent_permission_profile("ptc.code.normal", "code") is True
    assert supports_single_agent_permission_profile("ptc.work.plan", "work.plan") is True
    assert supports_single_agent_permission_profile("ptc.code.plan", "code.plan") is True
    assert supports_single_agent_permission_profile("ptc", "code", work_mode="code") is True
    assert supports_single_agent_permission_profile("ptc", "work", work_mode="work") is True
    assert supports_single_agent_permission_profile("ptc.work.normal", work_mode="code") is False


def test_e2a_mode_compat_and_channel_mode():
    assert Mode.from_raw("ptc") == Mode.PTC_WORK_NORMAL
    assert Mode.from_raw("ptc.work") == Mode.PTC_WORK_NORMAL
    assert Mode.from_raw("ptc.work.normal") == Mode.PTC_WORK_NORMAL
    assert Mode.from_raw("ptc.work.plan") == Mode.PTC_WORK_PLAN
    assert Mode.from_raw("ptc.code") == Mode.PTC_CODE_NORMAL
    assert Mode.from_raw("ptc.code.normal") == Mode.PTC_CODE_NORMAL
    assert Mode.from_raw("ptc.code.plan") == Mode.PTC_CODE_PLAN
    assert EventType.CHAT_PTC_ACTIVITY.value == "chat.ptc_activity"

    assert channel_mode_from_str("ptc") == ChannelMode.PTC_WORK_NORMAL
    assert channel_mode_from_str("ptc.code") == ChannelMode.PTC_CODE_NORMAL
    assert channel_mode_from_str("ptc.code.plan") == ChannelMode.PTC_CODE_PLAN


def test_slash_mode_subcommand_accepts_ptc_modes():
    for mode in ("ptc", "ptc.work", "ptc.code", "ptc.work.normal", "ptc.code.normal"):
        parsed = parse_channel_control_text(f"/mode {mode}")
        assert parsed.action == ParsedControlAction.MODE_OK
        assert parsed.mode_subcommand == mode
        assert ModeSubcommand(mode).value == mode

    bad = parse_channel_control_text("/mode ptc.invalid")
    assert bad.action == ParsedControlAction.MODE_BAD


@pytest.mark.parametrize("mode", ["ptc.foo", "ptc.work.fast", "PTC.BAR", "ptc."])
def test_unknown_ptc_mode_send_is_rejected(mode: str):
    assert MessageHandler._is_unknown_ptc_mode_send(_chat_send(mode=mode)) is True


@pytest.mark.parametrize(("mode", "unknown_team", "unknown_ptc"), [
    ("team.foo", True, False),
    ("ptc.foo", False, True),
    ("agent.foo", False, False),
    ("teamwork.foo", False, False),
    ("ptc2.foo", False, False),
    ("", False, False),
])
def test_unknown_mode_guards_only_reject_their_own_family(mode: str, unknown_team: bool, unknown_ptc: bool):
    msg = _chat_send(mode=mode)
    assert MessageHandler._is_unknown_team_mode_send(msg) is unknown_team
    assert MessageHandler._is_unknown_ptc_mode_send(msg) is unknown_ptc


@pytest.mark.parametrize("mode", _KNOWN_PTC_MODE_INPUTS)
def test_known_ptc_mode_inputs_are_allowed(mode: str):
    assert MessageHandler._is_unknown_ptc_mode_send(_chat_send(mode=mode)) is False
    assert canonicalize_mode_text(mode) in PTC_CANONICAL_MODES


@pytest.mark.parametrize("mode", _KNOWN_PTC_MODE_INPUTS)
def test_non_stream_ptc_send_is_rejected(mode: str):
    assert MessageHandler._is_unsupported_non_stream_ptc_send(
        _chat_send(mode=mode, enable_streaming=False)
    ) is True
    assert MessageHandler._is_unsupported_non_stream_ptc_send(
        _chat_send(mode=mode, enable_streaming=True)
    ) is False


@pytest.mark.asyncio
async def test_unknown_ptc_mode_rejection_payload():
    published: list[Message] = []
    handler = object.__new__(MessageHandler)

    async def _publish(out: Message) -> None:
        published.append(out)

    handler.publish_robot_messages = _publish
    await MessageHandler._reject_unknown_ptc_mode_send(handler, _chat_send(mode="ptc.foo"))

    assert len(published) == 1
    reply = published[0]
    assert reply.event_type == EventType.CHAT_ERROR
    assert reply.ok is False
    assert reply.payload["code"] == "UNKNOWN_PTC_MODE"
    assert "ptc.foo" in str(reply.payload["error"])


@pytest.mark.asyncio
async def test_non_stream_ptc_rejection_payload():
    published: list[Message] = []
    handler = object.__new__(MessageHandler)

    async def _publish(out: Message) -> None:
        published.append(out)

    handler.publish_robot_messages = _publish
    await MessageHandler._reject_non_stream_ptc_send(
        handler, _chat_send(mode="ptc", enable_streaming=False)
    )

    assert len(published) == 1
    reply = published[0]
    assert reply.event_type == EventType.CHAT_FINAL
    assert reply.ok is True
    assert reply.payload["content"] == _NON_STREAM_PTC_NOTICE
    assert reply.payload["is_complete"] is True
    assert reply.enable_streaming is False
    assert reply.session_id == "sess-ptc"


def test_agentos_compat_preserves_ptc_and_cron_excludes_ptc():
    assert agentos_compat_mode("ptc.work.normal") == "ptc"
    assert agentos_compat_mode("ptc.code.normal") == "ptc"
    assert agentos_compat_mode("ptc") == "ptc"
    assert agentos_compat_mode("agent.work.normal") == "agent"
    assert agentos_compat_mode("team.work.normal") == "team"

    for mode in PTC_CANONICAL_MODES:
        assert mode not in CRON_JOB_MODES


def test_web_connect_passthrough_includes_ptc_activity():
    from agent_gateway.channel_manager.web.web_connect import _WEB_FULL_PAYLOAD_EVENT_TYPES

    assert "chat.ptc_activity" in _WEB_FULL_PAYLOAD_EVENT_TYPES
