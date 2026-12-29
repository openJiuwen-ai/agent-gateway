# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Subscription removal across member, socket and identity lifecycles."""

from __future__ import annotations

from uuid import UUID

import pytest

from agent_gateway.routing.keys import AgentRef, RoutingKey, make_delivery_target
from agent_gateway.routing.session_sharing import SessionSharingRegistry, SubRole


async def _subscribe(registry, session, member, socket, *, user="alice", channel="web", app="default"):
    key = RoutingKey(user, channel, app, AgentRef("team", "team-a"), session)
    delivery = make_delivery_target(channel, ws_id=socket, chat_id=socket)
    return await registry.register(session, member, key, delivery)


class _NoScan(dict):
    def items(self):
        pytest.fail("targeted operation enumerated unrelated subscriptions")

    __iter__ = keys = values = items


@pytest.mark.parametrize("by_socket", [True, False])
async def test_targeted_removal_does_not_enumerate_unrelated_sessions(by_socket):
    registry = SessionSharingRegistry()
    live = await _subscribe(registry, "other", "reviewer", "live")
    gone = await _subscribe(registry, "target", "reviewer", "gone")
    registry._subs = _NoScan(registry._subs)

    if by_socket:
        assert await registry.unregister_by_ws_id("gone") == 1
        assert await registry.unregister_by_ws_id("unknown") == 0
    else:
        result = await registry.unregister(gone.sub_id)
        assert (result.session_id, result.member_name, result.slot_freed) == ("target", "reviewer", True)
        assert await registry.unregister("unknown") is None
    assert registry.lookup_all("other") == [live]
    assert registry.lookup_all("target") == []


async def test_member_resolution_and_exit_only_visit_matching_identity():
    registry = SessionSharingRegistry()
    other = await _subscribe(registry, "target", "reviewer", "bob", user="bob")
    held = await _subscribe(registry, "target", "reviewer", "alice")
    await _subscribe(registry, "other", "editor", "alice", app="other-app")
    await _subscribe(registry, "elsewhere", "editor", "alice", channel="tui")
    registry._subs = _NoScan(registry._subs)
    registry._subs["target"] = _NoScan(registry._subs["target"])
    registry._subs["target"]["reviewer"] = _NoScan(registry._subs["target"]["reviewer"])

    assert registry.resolve_member_by_user("web", "default", "unknown") is None
    assert registry.resolve_member_by_user("web", "default", "alice") == ("target", "reviewer")
    assert registry.lookup_by_identity("web", "default", "alice", "target") == [held]
    (result,) = await registry.unregister_all_for_identity("web", "default", "alice")
    assert not result.slot_freed
    assert registry.lookup_by_identity("web", "default", "bob", "target") == [other]
    assert registry.resolve_member_by_user("web", "default", "alice") is None
    assert registry.resolve_member_by_user("web", "other-app", "alice") == ("other", "editor")
    assert registry.resolve_member_by_user("tui", "default", "alice") == ("elsewhere", "editor")


async def test_unhashable_sender_metadata_keeps_equality_matching():
    registry = SessionSharingRegistry()
    await _subscribe(registry, "valid", "editor", "a", user="alice")
    assert registry.resolve_member_by_user("web", "default", ["alice"]) is None

    await _subscribe(registry, "other", "reviewer", "b", user=["bob"])
    await _subscribe(registry, "third", "writer", "c", user=["carol"])
    assert registry.resolve_member_by_user("web", "default", ["carol"]) == ("third", "writer")
    (released,) = await registry.unregister_all_for_identity("web", "default", ["bob"])
    assert released.session_id == "other"
    assert registry.resolve_member_by_user("web", "default", ["bob"]) is None
    assert registry.resolve_member_by_user("web", "default", ["carol"]) == ("third", "writer")
    assert registry.resolve_member_by_user("web", "default", "alice") == ("valid", "editor")


async def test_member_fallback_uses_session_and_seat_order_not_identity_join_order():
    registry = SessionSharingRegistry()
    # Other users established the older session and seat before Alice joined.
    await _subscribe(registry, "old", "first", "bob", user="bob")
    await _subscribe(registry, "new", "third", "match")
    later = await _subscribe(registry, "old", "second", "match")
    first = await _subscribe(registry, "old", "first", "other")
    again = await _subscribe(registry, "old", "first", "another")
    identity = ("web", "default", "alice")
    assert registry.resolve_member_by_user(*identity) == ("old", "first")
    assert registry.resolve_member_by_user(*identity, chat_id="match") == ("old", "second")
    assert registry.lookup_by_identity(*identity, "old") == [first, again, later]

    await registry.unregister(first.sub_id)
    await registry.unregister_by_ws_id("another")
    await registry.unregister_by_ws_id("bob")
    await _subscribe(registry, "old", "first", "recreated")
    assert registry.resolve_member_by_user(*identity) == ("old", "second")
    await registry.unregister_all_for_identity(*identity, session_id="old")
    await _subscribe(registry, "old", "first", "reopened")
    assert registry.resolve_member_by_user(*identity) == ("new", "third")


async def test_identity_exit_can_release_godview_without_resolving_it_as_a_member():
    registry = SessionSharingRegistry()
    identity = ("web", "default", "alice")
    await _subscribe(registry, "old", SubRole.GODVIEW, "watch")
    await _subscribe(registry, "new", "editor", "write")
    assert registry.lookup_by_identity(*identity, "old") == []
    assert registry.resolve_member_by_user(*identity, chat_id="watch") == ("new", "editor")
    results = await registry.unregister_all_for_identity(*identity)
    assert [item.member_name for item in results] == [SubRole.GODVIEW, "editor"]
    assert not registry.lookup_all("old")
    assert not registry.lookup_all("new")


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
    assert not registry._ids_by_identity
    assert not registry._session_order
    assert not registry._seat_order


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
