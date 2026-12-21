# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deleting an internal Session must release the ACP/a2a alias entries for it."""

import asyncio

import pytest
from e2a.message import Message

from agent_gateway.message_handler.message_handler import MessageHandler


class _AliasOnlyHandler:
    """The alias maps and release path, without MessageHandler's dependencies."""

    forget_session_context = MessageHandler.forget_session_context
    _bind_acp_alias = MessageHandler._bind_acp_alias
    _bind_external_alias = MessageHandler._bind_external_alias
    _unbind_acp_alias = MessageHandler._unbind_acp_alias
    _unbind_external_alias = MessageHandler._unbind_external_alias
    _resolve_acp_internal_session_id = MessageHandler._resolve_acp_internal_session_id
    _resolve_acp_external_session_id = MessageHandler._resolve_acp_external_session_id
    _resolve_external_channel_session = MessageHandler._resolve_external_channel_session

    def __init__(self) -> None:
        self._session_last_user_query: dict[str, str] = {}
        self._session_last_originator: dict[str, tuple[str, str]] = {}
        self._acp_session_aliases: dict[str, str] = {}
        self._acp_alias_by_internal: dict[str, list[str]] = {}
        self._acp_session_alias_lock = asyncio.Lock()
        self._external_session_aliases: dict[tuple[str, str], str] = {}
        self._external_alias_by_internal: dict[str, list[tuple[str, str]]] = {}
        self._external_session_alias_lock = asyncio.Lock()
        self._created = 0

    async def _ensure_acp_agent_session(self) -> str:
        self._created += 1
        return f"internal-{self._created}"

    async def _allocate_channel_session(self, msg, state) -> str:
        self._created += 1
        return f"internal-{self._created}"


def _a2a_message(external_id: str) -> Message:
    return Message(
        id=f"msg-{external_id}",
        type="req",
        channel_id="a2a",
        session_id=external_id,
        params={"mode": "agent"},
        timestamp=0.0,
        ok=True,
    )


@pytest.mark.asyncio
async def test_forget_session_context_drops_acp_alias() -> None:
    handler = _AliasOnlyHandler()

    internal, aliased = await handler._resolve_acp_internal_session_id("ide-session-1")
    assert (internal, aliased) == ("internal-1", True)
    assert handler._acp_session_aliases == {"ide-session-1": "internal-1"}
    handler._session_last_user_query["internal-1"] = "hello"
    handler._session_last_originator["internal-1"] = ("web", "alice")

    handler.forget_session_context("internal-1")

    assert handler._session_last_user_query == {}
    assert handler._session_last_originator == {}
    assert handler._acp_session_aliases == {}
    assert handler._acp_alias_by_internal == {}
    # No alias left: the caller's id is passed through unchanged.
    assert handler._resolve_acp_external_session_id("internal-1") == "internal-1"


@pytest.mark.asyncio
async def test_forget_session_context_drops_a2a_alias() -> None:
    handler = _AliasOnlyHandler()
    msg = _a2a_message("context-1")

    await handler._resolve_external_channel_session(msg)
    assert msg.session_id == "internal-1"
    assert handler._external_session_aliases == {("a2a", "context-1"): "internal-1"}

    handler.forget_session_context("internal-1")

    assert handler._external_session_aliases == {}
    assert handler._external_alias_by_internal == {}


@pytest.mark.asyncio
async def test_forget_session_context_keeps_aliases_of_other_sessions() -> None:
    handler = _AliasOnlyHandler()
    await handler._resolve_acp_internal_session_id("ide-a")
    await handler._resolve_acp_internal_session_id("ide-b")
    a2a = _a2a_message("context-b")
    await handler._resolve_external_channel_session(a2a)

    handler.forget_session_context("internal-1")

    assert handler._acp_session_aliases == {"ide-b": "internal-2"}
    assert handler._external_session_aliases == {("a2a", "context-b"): "internal-3"}
    assert handler._resolve_acp_external_session_id("internal-2") == "ide-b"


def test_forget_session_context_ignores_blank_ids_for_aliases() -> None:
    handler = _AliasOnlyHandler()
    handler._acp_session_aliases["ide-a"] = "internal-1"
    handler._acp_alias_by_internal["internal-1"] = ["ide-a"]

    handler.forget_session_context("")
    handler.forget_session_context("   ")
    handler.forget_session_context(None)

    assert handler._acp_session_aliases == {"ide-a": "internal-1"}
    assert handler._acp_alias_by_internal == {"internal-1": ["ide-a"]}


@pytest.mark.asyncio
async def test_alias_maps_keep_every_external_id_and_reverse_returns_earliest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _AliasOnlyHandler()

    async def shared_session() -> str:
        return "shared-internal"

    monkeypatch.setattr(handler, "_ensure_acp_agent_session", shared_session)
    monkeypatch.setattr(
        handler, "_allocate_channel_session", lambda _msg, _state: shared_session()
    )
    await handler._resolve_acp_internal_session_id("ide-first")
    await handler._resolve_acp_internal_session_id("ide-second")
    await handler._resolve_external_channel_session(_a2a_message("ctx-first"))
    await handler._resolve_external_channel_session(_a2a_message("ctx-second"))

    # Every external id keeps its forward entry; the reverse lookup still
    # answers with the earliest one written for this Session.
    assert handler._acp_session_aliases == {
        "ide-first": "shared-internal",
        "ide-second": "shared-internal",
    }
    assert handler._acp_alias_by_internal == {"shared-internal": ["ide-first", "ide-second"]}
    assert handler._resolve_acp_external_session_id("shared-internal") == "ide-first"
    assert handler._external_session_aliases == {
        ("a2a", "ctx-first"): "shared-internal",
        ("a2a", "ctx-second"): "shared-internal",
    }
    assert handler._external_alias_by_internal == {
        "shared-internal": [("a2a", "ctx-first"), ("a2a", "ctx-second")]
    }

    handler.forget_session_context("shared-internal")

    assert handler._acp_session_aliases == {}
    assert handler._acp_alias_by_internal == {}
    assert handler._external_session_aliases == {}
    assert handler._external_alias_by_internal == {}


@pytest.mark.asyncio
async def test_original_session_metadata_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = _AliasOnlyHandler()
    await handler._resolve_acp_internal_session_id("ide-session-1")

    resolved = handler._resolve_acp_external_session_id(
        "internal-1", {"acp_original_session_id": "ide-session-1"}
    )

    assert resolved == "ide-session-1"


def test_forget_session_context_preserves_rebound_forward_entry() -> None:
    handler = _AliasOnlyHandler()
    handler._acp_session_aliases["ide-rebound"] = "internal-new"
    handler._acp_alias_by_internal["internal-old"] = ["ide-rebound"]
    handler._external_session_aliases[("a2a", "ctx-rebound")] = "internal-new"
    handler._external_alias_by_internal["internal-old"] = [("a2a", "ctx-rebound")]

    handler.forget_session_context("internal-old")

    assert handler._acp_session_aliases == {"ide-rebound": "internal-new"}
    assert handler._external_session_aliases == {("a2a", "ctx-rebound"): "internal-new"}


@pytest.mark.asyncio
async def test_rebinding_one_external_id_leaves_the_others_bound() -> None:
    handler = _AliasOnlyHandler()

    async def shared_session() -> str:
        return "shared-internal"

    handler._ensure_acp_agent_session = shared_session
    await handler._resolve_acp_internal_session_id("ide-first")
    await handler._resolve_acp_internal_session_id("ide-second")

    handler._bind_acp_alias("ide-second", "other-internal")

    assert handler._acp_session_aliases == {
        "ide-first": "shared-internal",
        "ide-second": "other-internal",
    }
    assert handler._acp_alias_by_internal == {
        "shared-internal": ["ide-first"],
        "other-internal": ["ide-second"],
    }
    assert handler._resolve_acp_external_session_id("shared-internal") == "ide-first"
