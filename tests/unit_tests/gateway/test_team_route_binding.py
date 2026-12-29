# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway enterprise Team: route binding store + Web membership registry."""

from __future__ import annotations

import pytest

from agent_gateway.enterprise.team.route_binding_store import (
    ROUTE_STATUS_ACTIVE,
    ROUTE_STATUS_UNHEALTHY,
    InMemoryTeamRouteBindingStore,
    SqliteTeamRouteBindingStore,
    TeamRouteBinding,
    binding_from_row,
    clean_binding_text,
    merged_binding,
    new_binding,
)


@pytest.fixture(params=["memory", "file"])
def store(request, tmp_path):
    if request.param == "memory":
        s = InMemoryTeamRouteBindingStore()
    else:
        s = SqliteTeamRouteBindingStore(tmp_path / "routes.db")
    yield s
    s.close()


def test_upsert_insert_then_update_bumps_version_on_endpoint_change(store):
    b1 = store.upsert(
        team_session_id="sess-1", endpoint="http://10.0.0.1:8086",
        agent_service_id="pod-1", route_request_id="r1", owner=("g1", "b1", "u1"),
    )
    assert b1.route_version == 1 and b1.has_owner
    assert b1.owner_triple() == ("g1", "b1", "u1")

    same = store.upsert(team_session_id="sess-1", endpoint="http://10.0.0.1:8086",
                        agent_service_id="pod-1", route_request_id="r2")
    assert same.route_version == 1
    assert same.route_request_id == "r2"

    moved = store.upsert(team_session_id="sess-1", endpoint="http://10.0.0.2:8086",
                         agent_service_id="pod-2", route_request_id="r3")
    assert moved.route_version == 2
    assert moved.agent_service_id == "pod-2"
    # owner preserved across updates
    assert moved.owner_triple() == ("g1", "b1", "u1")


def test_owner_is_write_once(store):
    store.upsert(team_session_id="s", endpoint="http://a", owner=("g1", "b1", "owner"))
    b = store.upsert(team_session_id="s", endpoint="http://a", owner=("g1", "b1", "member"))
    assert b.owner_user_id == "owner"
    # a session bound without owner picks the first owner offered later
    store.upsert(team_session_id="s2", endpoint="http://a")
    b2 = store.upsert(team_session_id="s2", endpoint="http://a", owner=("g1", "b1", "late"))
    assert b2.owner_user_id == "late"


def test_team_id_backfill_and_lookup(store):
    store.upsert(team_session_id="sess-1", endpoint="http://a")
    assert store.get_by_team_id("T1") is None
    b = store.upsert(team_session_id="sess-1", endpoint="http://a", team_id="T1")
    assert b.team_id == "T1"
    assert store.get_by_team_id("T1").team_session_id == "sess-1"
    # empty team_id does not erase
    b2 = store.upsert(team_session_id="sess-1", endpoint="http://a", team_id="")
    assert b2.team_id == "T1"


def test_status_touch_delete_list(store):
    store.upsert(team_session_id="s1", endpoint="http://a")
    store.upsert(team_session_id="s2", endpoint="http://b")
    assert {b.team_session_id for b in store.list_all()} == {"s1", "s2"}

    marked = store.mark_status("s1", ROUTE_STATUS_UNHEALTHY)
    assert marked.status == ROUTE_STATUS_UNHEALTHY
    assert store.mark_status("missing", ROUTE_STATUS_ACTIVE) is None

    before = store.get_by_session("s2").last_heartbeat_at
    store.touch("s2")
    assert store.get_by_session("s2").last_heartbeat_at >= before

    assert store.delete("s1") is True
    assert store.delete("s1") is False
    assert store.get_by_session("s1") is None


# ── 两个后端共用的建行 / 合并原语 ────────────────────────────────────────────


def test_clean_binding_text_trims_and_collapses_blanks():
    assert clean_binding_text("  sess-1  ") == "sess-1"
    assert clean_binding_text(None) == ""
    assert clean_binding_text("   ") == ""


def test_new_binding_starts_at_version_one_and_takes_offered_owner():
    binding = new_binding(
        team_session_id="  sess-1  ",
        endpoint="  http://a  ",
        agent_service_id="  pod-1  ",
        route_request_id="  ",
        team_id=None,
        owner=("g1", "b1", "u1"),
        gateway_id=None,
        status=ROUTE_STATUS_ACTIVE,
        now=100.0,
    )
    assert binding == TeamRouteBinding(
        team_session_id="sess-1",
        endpoint="http://a",
        agent_service_id="pod-1",
        route_request_id="",
        team_id="",
        owner_user_id="u1",
        owner_group_id="g1",
        owner_bot_id="b1",
        gateway_id="",
        status=ROUTE_STATUS_ACTIVE,
        route_version=1,
        created_at=100.0,
        updated_at=100.0,
        last_heartbeat_at=100.0,
    )


def test_merged_binding_bumps_version_only_when_route_moves():
    existing = new_binding(
        team_session_id="sess-1",
        endpoint="http://a",
        agent_service_id="pod-1",
        owner=("g1", "b1", "u1"),
        now=100.0,
    )

    same_route = merged_binding(
        existing, endpoint="http://a", agent_service_id="pod-1",
        route_request_id="r2", now=200.0,
    )
    assert same_route.route_version == 1
    assert same_route.route_request_id == "r2"
    assert same_route.updated_at == 200.0
    assert same_route.created_at == 100.0

    moved_endpoint = merged_binding(existing, endpoint="http://b", now=200.0)
    assert moved_endpoint.route_version == 2

    moved_service = merged_binding(
        existing, endpoint="http://a", agent_service_id="pod-2", now=200.0,
    )
    assert moved_service.route_version == 2
    assert moved_service.agent_service_id == "pod-2"


def test_merged_binding_keeps_owner_write_once_and_never_erases_team_id():
    existing = new_binding(
        team_session_id="sess-1",
        endpoint="http://a",
        team_id="T1",
        owner=("g1", "b1", "u1"),
        gateway_id="gw-1",
        now=100.0,
    )

    rebound = merged_binding(
        existing,
        endpoint="http://a",
        team_id="",
        owner=("g2", "b2", "u2"),
        gateway_id=None,
        now=200.0,
    )
    assert rebound.owner_triple() == ("g1", "b1", "u1")
    assert rebound.team_id == "T1"
    assert rebound.gateway_id == "gw-1"

    unowned = new_binding(team_session_id="sess-2", endpoint="http://a", now=100.0)
    claimed = merged_binding(
        unowned, endpoint="http://a", owner=("g3", "b3", "u3"), now=200.0,
    )
    assert claimed.owner_triple() == ("g3", "b3", "u3")


def test_binding_from_row_coerces_blank_text_columns():
    binding = binding_from_row({
        "team_session_id": "sess-1",
        "team_id": None,
        "endpoint": "http://a",
        "agent_service_id": None,
        "route_request_id": None,
        "owner_user_id": None,
        "owner_group_id": None,
        "owner_bot_id": None,
        "gateway_id": None,
        "status": ROUTE_STATUS_ACTIVE,
        "route_version": "3",
        "created_at": "100.5",
        "updated_at": "200.5",
        "last_heartbeat_at": "300.5",
    })
    assert binding.team_id == ""
    assert binding.agent_service_id == ""
    assert binding.owner_triple() == ("", "", "")
    assert binding.route_version == 3
    assert binding.created_at == 100.5
    assert binding.last_heartbeat_at == 300.5


def test_merged_binding_edge_rules():
    existing = new_binding(
        team_session_id="sess-1",
        endpoint="http://a",
        agent_service_id="pod-1",
        gateway_id="gw-1",
        owner=("g1", "b1", ""),
        now=100.0,
    )
    assert not existing.has_owner

    kept = merged_binding(
        existing,
        endpoint="http://a",
        agent_service_id="",
        gateway_id="",
        now=200.0,
    )
    # a blank agent_service_id keeps the stored id and never bumps the version
    assert kept.agent_service_id == "pod-1"
    assert kept.route_version == 1
    # an explicit blank gateway_id erases the stored one, None keeps it
    assert kept.gateway_id == ""
    assert merged_binding(existing, endpoint="http://a", now=200.0).gateway_id == "gw-1"

    # an incomplete stored triple can still be claimed, and status passes through
    claimed = merged_binding(
        existing,
        endpoint="http://a",
        owner=("g2", "b2", "u2"),
        status=ROUTE_STATUS_UNHEALTHY,
        now=200.0,
    )
    assert claimed.owner_triple() == ("g2", "b2", "u2")
    assert claimed.status == ROUTE_STATUS_UNHEALTHY


def test_upsert_requires_session_and_endpoint(store):
    with pytest.raises(ValueError):
        store.upsert(team_session_id="", endpoint="http://a")
    with pytest.raises(ValueError):
        store.upsert(team_session_id="s", endpoint="")


