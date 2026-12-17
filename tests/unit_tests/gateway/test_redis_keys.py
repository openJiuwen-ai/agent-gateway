# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for Gateway Redis key and Pub/Sub channel naming helpers."""

from __future__ import annotations

import pytest

from agent_gateway.extensions.redis.redis_keys import (
    cron_active_session_rel,
    cron_active_session_scan_rel,
    cron_active_sessions_hash_rel,
    cron_jobs_hash_key,
    cron_jobs_hash_rel,
    cron_live_channel_rel,
    cron_live_replay_key_rel,
    cron_permission_hold_by_session_rel,
    cron_permission_hold_rel,
    leader_lock_key,
    session_map_hash_key,
)


@pytest.mark.parametrize(
    ("raw_prefix", "expected_prefix"),
    [
        ("", ""),
        ("   ", ""),
        ("jiuwenswarm", "jiuwenswarm:"),
        (" jiuwenswarm: ", "jiuwenswarm:"),
    ],
)
def test_prefixed_keys_normalize_key_prefix(
    raw_prefix: str,
    expected_prefix: str,
) -> None:
    assert (
        session_map_hash_key(raw_prefix, "u1:web")
        == f"{expected_prefix}gateway:session_map:u1:web"
    )
    assert (
        cron_jobs_hash_key(raw_prefix, " gw-1 ")
        == f"{expected_prefix}gateway:cron_jobs:gw-1"
    )
    assert (
        leader_lock_key(raw_prefix, "feishu")
        == f"{expected_prefix}gateway:leader:feishu"
    )


@pytest.mark.parametrize(
    ("builder", "raw_id", "expected"),
    [
        (cron_jobs_hash_rel, " gw-1 ", "gateway:cron_jobs:gw-1"),
        (cron_live_channel_rel, " s-1 ", "gateway:cron_live:s-1"),
        (cron_live_replay_key_rel, " s-1 ", "gateway:cron_live_replay:s-1"),
        (cron_permission_hold_rel, " job-9 ", "gateway:cron_permission_hold:job-9"),
        (
            cron_permission_hold_by_session_rel,
            " s-1 ",
            "gateway:cron_permission_hold_by_session:s-1",
        ),
        (cron_active_session_rel, " job-9 ", "gateway:cron_active_session:job-9"),
    ],
)
def test_relative_key_builders_strip_required_identifiers(
    builder,
    raw_id: str,
    expected: str,
) -> None:
    assert builder(raw_id) == expected


@pytest.mark.parametrize(
    ("builder", "field_name"),
    [
        (cron_jobs_hash_rel, "gateway_instance_id"),
        (cron_live_channel_rel, "session_id"),
        (cron_live_replay_key_rel, "session_id"),
        (cron_permission_hold_rel, "job_id"),
        (cron_permission_hold_by_session_rel, "session_id"),
        (cron_active_session_rel, "job_id"),
    ],
)
@pytest.mark.parametrize("empty_value", ["", "   "])
def test_relative_key_builders_reject_blank_identifiers(
    builder,
    field_name: str,
    empty_value: str,
) -> None:
    with pytest.raises(ValueError, match=f"{field_name} is required"):
        builder(empty_value)


def test_static_active_session_keys() -> None:
    assert cron_active_session_scan_rel() == "gateway:cron_active_session:*"
    assert cron_active_sessions_hash_rel() == "gateway:cron_active_sessions"
