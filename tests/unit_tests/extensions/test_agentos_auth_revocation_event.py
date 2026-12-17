# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deletion marks: the key prefix, the username path segment and the UUID value.

Every check fails closed: a mark that does not follow the agreed shape raises,
so the subscription pauses instead of guessing which account it names.
"""

from __future__ import annotations

import pytest

from agent_gateway.extensions.agentos.auth_revocation.event import (
    DELETED_USER_PREFIX,
    MARK_LEASE_SECONDS,
    DeletedUserMark,
    DeletedUserMarkError,
    parse_deleted_user_mark,
    username_from_key,
)

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"
UPPER_ALICE = "0B9B8F6E-4C1D-4E7A-8F2B-1C3D5E7F9A0B"


def _key(username: str) -> bytes:
    return DELETED_USER_PREFIX + username.encode("utf-8")


# ── The prefix and the username segment ───────────────────────────────────────


def test_the_prefix_is_the_manager_deleted_user_namespace() -> None:
    assert DELETED_USER_PREFIX == b"/agentos/manager/deleted-user/"
    assert MARK_LEASE_SECONDS == 86400.0


@pytest.mark.parametrize(
    "username",
    ["alice", "bob.smith", "carol-doe", "dave_01", "e" * 128, "用户甲"],
)
def test_a_key_ending_in_one_segment_names_that_username(username: str) -> None:
    assert username_from_key(_key(username)) == username


@pytest.mark.parametrize(
    "key",
    [
        b"/agentos/manager/deleted-user/alice/more",  # A further slash is not a username.
        b"/agentos/manager/deleted-user/",  # The prefix alone names nothing.
        b"/agentos/manager/other/alice",
        b"/mindagent/agentos-prod-01/auth/revocations/event-1",
        b"/agentos/manager/deleted-userx/alice",
        b"agentos/manager/deleted-user/alice",  # Not rooted at the prefix.
    ],
)
def test_a_key_outside_or_beyond_the_prefix_names_nothing(key: bytes) -> None:
    assert username_from_key(key) is None


@pytest.mark.parametrize(
    "username",
    ["a b", "alice\n", " ", "e" * 129, " oops"],
)
def test_a_segment_with_whitespace_or_over_length_names_nothing(username: str) -> None:
    assert username_from_key(_key(username)) is None


def test_a_segment_that_is_not_utf8_names_nothing() -> None:
    key = DELETED_USER_PREFIX + b"\xff\xfe"

    assert username_from_key(key) is None


# ── Parsing a mark ────────────────────────────────────────────────────────────


def test_a_well_formed_mark_parses_into_username_and_user_id() -> None:
    mark = parse_deleted_user_mark(_key("alice"), ALICE.encode("utf-8"), revision=7)

    assert mark == DeletedUserMark(
        username="alice", user_id=ALICE, key=_key("alice"), revision=7
    )


def test_the_revision_defaults_to_zero() -> None:
    mark = parse_deleted_user_mark(_key("alice"), ALICE.encode("utf-8"))

    assert mark.revision == 0


def test_an_upper_case_uuid_is_canonicalized_to_lower_case() -> None:
    mark = parse_deleted_user_mark(_key("alice"), UPPER_ALICE.encode("utf-8"))

    assert mark.user_id == ALICE


def test_marks_are_immutable() -> None:
    mark = parse_deleted_user_mark(_key("alice"), ALICE.encode("utf-8"))

    with pytest.raises(Exception):
        mark.username = "mallory"  # type: ignore[misc]


@pytest.mark.parametrize(
    "key",
    [
        b"/agentos/manager/other/alice",
        b"/agentos/manager/deleted-user/alice/more",
        b"/agentos/manager/deleted-user/",
    ],
)
def test_a_key_that_names_no_username_is_refused(key: bytes) -> None:
    with pytest.raises(DeletedUserMarkError):
        parse_deleted_user_mark(key, ALICE.encode("utf-8"))


@pytest.mark.parametrize(
    "value",
    [
        b"",
        b"   ",
        b"alice",  # A username is not a UUID.
        b"not-a-uuid",
        b"123e4567e89b12d3a456642744414174",  # Hex without hyphens.
        b"{0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b}",  # Braced form.
        b"urn:uuid:0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b",
        b"0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b\n",
        b'{"user_id": "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"}',  # The value is not JSON.
        b"0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b0",  # One group too long.
        b"\xff\xfe",
    ],
)
def test_a_value_that_is_not_a_plain_uuid_is_refused(value: bytes) -> None:
    with pytest.raises(DeletedUserMarkError):
        parse_deleted_user_mark(_key("alice"), value)
