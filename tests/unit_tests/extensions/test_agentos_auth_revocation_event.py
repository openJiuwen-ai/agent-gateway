# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deletion records: the keys they are published at and their four fields.

Every check rejects the record: one that does not follow the agreed shape
raises, so the subscription can skip it instead of guessing what it says.
"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from agent_gateway.extensions.agentos.auth_revocation.event import (
    DELETION_PREFIX,
    MARK_LEASE_SECONDS,
    DeletionMark,
    DeletionMarkError,
    DeletionScope,
    instance_deletion_key,
    is_deletion_key,
    parse_deletion_mark,
    user_deletion_key,
)

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"
UPPER_ALICE = "0B9B8F6E-4C1D-4E7A-8F2B-1C3D5E7F9A0B"
BOB = "7a6c5d4e-3f2b-4c1d-8e0f-9a8b7c6d5e4f"


def _user_key(user_id: str = ALICE) -> bytes:
    return user_deletion_key(user_id)


def _inst_key(inst_id: str = "i1", user_id: str = ALICE) -> bytes:
    return instance_deletion_key(user_id, inst_id)


def _record(user_id: str = ALICE, **overrides: Any) -> bytes:
    record: dict[str, Any] = {
        "user_id": user_id,
        "user_name": "alice",
        "scope": "user",
        "agent_type": "",
    }
    record.update(overrides)
    return json.dumps(record).encode("utf-8")


def _sandbox_record(agent_type: str = "jiuwenswarm", **overrides: Any) -> bytes:
    return _record(scope="sandbox", agent_type=agent_type, **overrides)


# ── The keys ──────────────────────────────────────────────────────────────────


def test_an_account_s_record_is_published_under_the_account_alone() -> None:
    assert DELETION_PREFIX == b"/agentos/manager/delete"
    assert user_deletion_key(ALICE) == b"/agentos/manager/delete/" + ALICE.encode()
    assert user_deletion_key(UPPER_ALICE) == user_deletion_key(ALICE)  # One spelling per account.
    assert user_deletion_key(ALICE) != user_deletion_key(BOB)
    assert MARK_LEASE_SECONDS == 86400.0


def test_an_instance_s_record_is_published_under_the_account_and_the_instance() -> None:
    assert instance_deletion_key(ALICE, "generic_1a2b3c4d") == (
        user_deletion_key(ALICE) + b"/generic_1a2b3c4d"
    )
    # The two kinds of deletion never share a key, nor do two instances.
    assert instance_deletion_key(ALICE, "generic_1a2b3c4d") != user_deletion_key(ALICE)
    assert instance_deletion_key(ALICE, "generic_1a2b3c4d") != instance_deletion_key(ALICE, "i2")
    assert instance_deletion_key(ALICE, "i1") != instance_deletion_key(BOB, "i1")


def test_a_key_needs_the_prefix_an_account_and_at_most_an_instance_id() -> None:
    assert is_deletion_key(_user_key())
    assert is_deletion_key(_inst_key("i1"))
    assert is_deletion_key(_inst_key("generic_1a2b3c4d"))


@pytest.mark.parametrize(
    "key",
    [
        DELETION_PREFIX,  # The one key every deletion used to share.
        DELETION_PREFIX + b"/",
        DELETION_PREFIX + b"/" + ALICE.encode() + b"/",  # No instance id.
        DELETION_PREFIX + b"/" + ALICE.encode() + b"/i1/extra",
        DELETION_PREFIX + b"//" + ALICE.encode() + b"/i1",
        DELETION_PREFIX + b"-backup",  # Merely shares the prefix.
        b"/agentos/manager/deletion/" + ALICE.encode() + b"/r1",  # An earlier draft.
        b"/agentos/manager/deleted-user/alice",
        b"agentos/manager/delete/" + ALICE.encode(),  # Not rooted.
    ],
)
def test_any_other_key_holds_no_deletion_record(key: bytes) -> None:
    assert not is_deletion_key(key)


def test_every_name_the_package_exports_can_be_imported_from_it() -> None:
    # The tests import from ``event`` directly; a name listed but not imported
    # by the package would only fail for a caller of the package.
    from agent_gateway.extensions.agentos import auth_revocation

    assert all(hasattr(auth_revocation, name) for name in auth_revocation.__all__)


# ── Parsing a record ──────────────────────────────────────────────────────────


def test_a_user_record_names_the_account_and_covers_every_agent_type() -> None:
    mark = parse_deletion_mark(_user_key(), _record(), revision=7)

    assert mark == DeletionMark(
        user_id=ALICE,
        username="alice",
        scope=DeletionScope.USER,
        agent_type="",
        key=_user_key(),
        revision=7,
    )
    assert mark.deletes_user
    assert mark.inst_id == ""


def test_the_revision_defaults_to_zero() -> None:
    assert parse_deletion_mark(_user_key(), _record()).revision == 0


def test_an_upper_case_uuid_is_canonicalized_to_lower_case() -> None:
    mark = parse_deletion_mark(_user_key(), _record(UPPER_ALICE))

    assert mark.user_id == ALICE


def test_the_key_may_spell_the_uuid_in_any_case() -> None:
    # Both spellings name the same account; neither makes the record wrong.
    assert parse_deletion_mark(_user_key(UPPER_ALICE), _record(UPPER_ALICE)).user_id == ALICE
    assert parse_deletion_mark(_user_key(UPPER_ALICE), _record()).user_id == ALICE
    assert parse_deletion_mark(_user_key(), _record(UPPER_ALICE)).user_id == ALICE
    assert parse_deletion_mark(_inst_key("i1", UPPER_ALICE), _sandbox_record()).user_id == ALICE


def test_a_key_that_names_another_account_than_the_record_is_refused() -> None:
    # The key and the value disagree on the account, so the record does not
    # say whose connections may be closed.
    with pytest.raises(DeletionMarkError, match="another account"):
        parse_deletion_mark(_user_key(BOB), _record())
    with pytest.raises(DeletionMarkError, match="another account"):
        parse_deletion_mark(_inst_key("i1", user_id=BOB), _sandbox_record())


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (_inst_key("i1"), _record()),  # An account's record under an instance's key.
        (_user_key(), _sandbox_record()),  # An instance's record under the account's key.
    ],
)
def test_a_key_whose_depth_disagrees_with_the_scope_is_refused(key: bytes, value: bytes) -> None:
    # The key says what was deleted; a record that says something else is not
    # one anybody can act on.
    with pytest.raises(DeletionMarkError, match="scope"):
        parse_deletion_mark(key, value)


def test_a_user_record_ignores_the_agent_type_field() -> None:
    mark = parse_deletion_mark(_user_key(), _record(agent_type="jiuwenswarm"))

    assert mark.agent_type == ""


def test_a_sandbox_record_keeps_the_agent_type_and_leaves_the_user_valid() -> None:
    mark = parse_deletion_mark(_inst_key("i2"), _sandbox_record("DeepSeek Harness"), revision=9)

    assert mark.scope is DeletionScope.SANDBOX
    assert mark.agent_type == "DeepSeek Harness"
    assert mark.user_id == ALICE
    assert mark.username == "alice"
    assert mark.key == _inst_key("i2")
    assert mark.inst_id == "i2"  # The sandbox the record is about.
    assert not mark.deletes_user


def test_surrounding_whitespace_in_the_fields_is_dropped() -> None:
    mark = parse_deletion_mark(_inst_key(), _sandbox_record("  jiuwenswarm  ", user_name=" alice "))

    assert mark.username == "alice"
    assert mark.agent_type == "jiuwenswarm"


def test_records_are_immutable() -> None:
    mark = parse_deletion_mark(_user_key(), _record())

    with pytest.raises(FrozenInstanceError):
        mark.username = "mallory"  # type: ignore[misc]


@pytest.mark.parametrize(
    "key",
    [
        DELETION_PREFIX,
        DELETION_PREFIX + b"/" + ALICE.encode() + b"/",
        DELETION_PREFIX + b"/" + ALICE.encode() + b"/i1/extra",
        DELETION_PREFIX + b"-backup",
        b"/agentos/manager/deleted-user/alice",
        b"/agentos/manager/other",
    ],
)
def test_a_record_published_anywhere_else_is_refused(key: bytes) -> None:
    with pytest.raises(DeletionMarkError):
        parse_deletion_mark(key, _record())


@pytest.mark.parametrize(
    "value",
    [
        b"",
        b"   ",
        ALICE.encode("utf-8"),  # A bare UUID is no record.
        b"not-json",
        b"\xff\xfe",  # Not UTF-8.
        b"[]",  # Not an object.
        b"null",
    ],
)
def test_a_value_that_is_not_a_json_object_is_refused(value: bytes) -> None:
    with pytest.raises(DeletionMarkError):
        parse_deletion_mark(_user_key(), value)


@pytest.mark.parametrize("missing", ["user_id", "user_name", "scope", "agent_type"])
def test_a_record_missing_a_field_is_refused(missing: str) -> None:
    record = json.loads(_record())
    del record[missing]

    with pytest.raises(DeletionMarkError):
        parse_deletion_mark(_user_key(), json.dumps(record).encode("utf-8"))


def test_a_record_with_an_extra_field_is_refused() -> None:
    with pytest.raises(DeletionMarkError):
        parse_deletion_mark(_user_key(), _record(reason="cleanup"))


@pytest.mark.parametrize("field", ["user_id", "user_name", "scope", "agent_type"])
def test_a_field_that_is_not_a_string_is_refused(field: str) -> None:
    with pytest.raises(DeletionMarkError):
        parse_deletion_mark(_user_key(), _record(**{field: 42}))


@pytest.mark.parametrize(
    "user_id",
    [
        "",
        "alice",  # A username is not a UUID.
        "not-a-uuid",
        "123e4567e89b12d3a456642744414174",  # Hex without hyphens.
        "{0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b}",  # Braced form.
        "urn:uuid:0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b",
        "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b0",  # One group too long.
    ],
)
def test_a_user_id_that_is_not_a_uuid_is_refused(user_id: str) -> None:
    with pytest.raises(DeletionMarkError):
        parse_deletion_mark(_user_key(), _record(user_id))


@pytest.mark.parametrize("user_name", ["", "   "])
def test_an_empty_user_name_is_refused(user_name: str) -> None:
    with pytest.raises(DeletionMarkError):
        parse_deletion_mark(_user_key(), _record(user_name=user_name))


@pytest.mark.parametrize("scope", ["", "account", "USER", "users"])
def test_a_scope_other_than_user_or_sandbox_is_refused(scope: str) -> None:
    with pytest.raises(DeletionMarkError):
        parse_deletion_mark(_user_key(), _record(scope=scope))


@pytest.mark.parametrize("agent_type", ["", "   "])
def test_a_sandbox_record_without_an_agent_type_is_refused(agent_type: str) -> None:
    with pytest.raises(DeletionMarkError):
        parse_deletion_mark(_inst_key(), _sandbox_record(agent_type))
