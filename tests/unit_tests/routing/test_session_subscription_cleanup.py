# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Subscription removal across member, socket and identity lifecycles."""

from __future__ import annotations

from uuid import UUID

import pytest

from agent_gateway.routing.keys import AgentRef, RoutingKey, make_delivery_target
from agent_gateway.routing.session_sharing import SessionSharingRegistry, SubRole


async def _subscribe(registry, session, member, socket, *, user="alice", channel="web"):
    key = RoutingKey(user, channel, "default", AgentRef("team", "team-a"), session)
    delivery = make_delivery_target(channel, ws_id=socket, chat_id=socket)
    return await registry.register(session, member, key, delivery)


@pytest.mark.parametrize("by_socket", [True, False])
async def test_targeted_removal_does_not_enumerate_unrelated_sessions(by_socket):
    class NoScan(dict):
        def items(self):
            pytest.fail("targeted removal enumerated the entire session table")

        __iter__ = keys = values = items

    registry = SessionSharingRegistry()
    live = await _subscribe(registry, "other", "reviewer", "live")
    gone = await _subscribe(registry, "target", "reviewer", "gone")
    registry._subs = NoScan(registry._subs)

    if by_socket:
        assert await registry.unregister_by_ws_id("gone") == 1
        assert await registry.unregister_by_ws_id("unknown") == 0
    else:
        result = await registry.unregister(gone.sub_id)
        assert (result.session_id, result.member_name, result.slot_freed) == ("target", "reviewer", True)
        assert await registry.unregister("unknown") is None
    assert registry.lookup_all("other") == [live]
    assert registry.lookup_all("target") == []


async def test_disconnect_is_scoped_across_sessions_roles_and_channels():
    registry = SessionSharingRegistry()
    old = await _subscribe(registry, "s1", SubRole.GODVIEW, "same")
    await _subscribe(registry, "s2", "reviewer", "same")
    await _subscribe(registry, "s2", "reviewer", "same")
    tui = await _subscribe(registry, "s1", SubRole.GODVIEW, "same", channel="tui")
    im = await _subscribe(registry, "s1", "reviewer", "same", channel="feishu")
    live = await _subscribe(registry, "s2", "reviewer", "live")
    assert await registry.unregister_by_ws_id("  ") == 0
    assert await registry.unregister_by_ws_id(" same ", channel_id="web") == 3
    assert await registry.unregister(old.sub_id) is None
    assert await registry.unregister_by_ws_id("same", channel_id="web") == 0
    assert registry.lookup_all("s1") == [tui, im]
    assert registry.lookup_member("s2", "reviewer") == [live]
    assert await registry.unregister_by_ws_id("same") == 1
    assert registry.lookup_all("s1") == [im]
    assert (await registry.unregister(im.sub_id)).slot_freed is True


async def test_exit_and_direct_removal_keep_release_order_and_allow_socket_reuse():
    registry = SessionSharingRegistry()
    first = await _subscribe(registry, "s", "reviewer", "a")
    second = await _subscribe(registry, "s", "reviewer", "b")
    third = await _subscribe(registry, "s", "reviewer", "c")
    other = await _subscribe(registry, "s", "editor", "c", user="bob")
    later = await _subscribe(registry, "next", "editor", "a")
    snapshot = registry.lookup_member("s", "reviewer")

    assert (await registry.unregister(first.sub_id)).slot_freed is False
    assert await registry.unregister(first.sub_id) is None
    results = await registry.unregister_all_for_identity(
        "web", "default", "alice", session_id="s", member_name="reviewer",
    )
    assert [(r.session_id, r.member_name, r.slot_freed) for r in results] == [
        ("s", "reviewer", False), ("s", "reviewer", True),
    ]
    assert snapshot == [first, second, third]
    assert await registry.unregister(second.sub_id) is None
    assert await registry.unregister_by_ws_id("b") == 0
    assert registry.lookup_all("s") == [other]
    assert registry.lookup_all("next") == [later]
    replacement = await _subscribe(registry, "s", "reviewer", "b")
    assert registry.lookup_all("s") == [other, replacement]
    assert await registry.unregister_by_ws_id("b") == 1
    assert await registry.unregister_by_ws_id("c") == 1
    assert await registry.unregister_by_ws_id("a") == 1
    assert registry.lookup_all("s") == registry.lookup_all("next") == []
    assert not registry._ids_by_ws
    assert not registry._by_id
    assert not registry._subs


async def test_identity_exit_uses_logical_sessions_and_preserves_other_holders():
    registry = SessionSharingRegistry()
    route = RoutingKey("alice", "web", "default", AgentRef("team", "team-a"), "physical")
    await registry.register("s1", "reviewer", route, make_delivery_target("web", ws_id="a"))
    other = await _subscribe(registry, "s1", "reviewer", "b", user="bob")
    await _subscribe(registry, "s2", "editor", "a")
    await _subscribe(registry, "s1", "editor", "c")

    results = await registry.unregister_all_for_identity("web", "default", "alice")
    assert [(r.session_id, r.member_name, r.slot_freed) for r in results] == [
        ("s1", "reviewer", False), ("s1", "editor", True), ("s2", "editor", True),
    ]
    assert registry.lookup_all("s1") == [other]
    assert registry.lookup_all("s2") == []
    assert await registry.unregister_by_ws_id("a") == 0
    assert await registry.unregister_by_ws_id("b") == 1


async def test_live_short_id_collision_does_not_overwrite_a_subscription(monkeypatch):
    ids = iter([UUID(int=1), UUID(int=2), UUID(int=1 << 100)])
    monkeypatch.setattr("agent_gateway.routing.session_sharing.uuid.uuid4", lambda: next(ids))
    registry = SessionSharingRegistry()
    first = await _subscribe(registry, "s1", "reviewer", "a")
    second = await _subscribe(registry, "s2", "editor", "b")
    assert first.sub_id != second.sub_id
    assert (await registry.unregister(first.sub_id)).session_id == "s1"
    assert registry.lookup_all("s2") == [second]
    assert await registry.unregister_by_ws_id("b") == 1
