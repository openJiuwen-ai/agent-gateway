# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Registry results consumed by /exit when several windows occupy one seat."""

import pytest

from agent_gateway.routing.keys import AgentRef, RoutingKey, WebDeliveryTarget
from agent_gateway.routing.session_sharing import SessionSharingRegistry

pytestmark = pytest.mark.asyncio


async def join(registry, socket, *, session="team", seat="reviewer", app="desk", user="alice"):
    key = RoutingKey(
        user_id=user, channel_id="web", app_id=app,
        agent_ref=AgentRef("team", "support"), session_id=session,
    )
    return await registry.register(session, seat, key, WebDeliveryTarget(ws_id=socket))


async def test_exit_from_one_seat_preserves_other_sessions_seats_and_applications():
    registry = SessionSharingRegistry()
    await join(registry, "first")
    await join(registry, "second")
    other_app = await join(registry, "third", app="mobile")
    other_seat = await join(registry, "fourth", seat="writer")
    other_session = await join(registry, "fifth", session="other")

    removed = await registry.unregister_all_for_identity(
        "web", "desk", "alice", session_id="team", member_name="reviewer",
    )

    assert len(removed) == 2
    assert all(not result.slot_freed for result in removed)
    assert registry.lookup_member("team", "reviewer") == [other_app]
    assert registry.lookup_member("team", "writer") == [other_seat]
    assert registry.lookup_all("other") == [other_session]
    assert await registry.unregister_all_for_identity(
        "web", "desk", "alice", session_id="team", member_name="reviewer",
    ) == []


async def test_identity_exit_reports_release_once_per_vacated_seat():
    registry = SessionSharingRegistry()
    await join(registry, "first")
    await join(registry, "second")
    await join(registry, "third", session="other")
    await join(registry, "fourth", seat="writer")
    remaining = await join(registry, "fifth", seat="writer", user="bob")

    removed = await registry.unregister_all_for_identity("web", "desk", "alice")

    assert len(removed) == 4
    released = sorted((r.session_id, r.member_name) for r in removed if r.slot_freed)
    assert released == [("other", "reviewer"), ("team", "reviewer")]
    assert registry.lookup_all("other") == []
    assert registry.lookup_all("team") == [remaining]
