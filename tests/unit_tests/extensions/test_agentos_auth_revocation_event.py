# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Notification parsing and validation for account revocations; no network."""

from __future__ import annotations

import json

import pytest

from agent_gateway.extensions.agentos.auth_revocation.event import (
    EVENT_USER_DELETED,
    NOTIFICATION_LEASE_SECONDS,
    RevocationEventError,
    event_id_from_key,
    parse_revocation_event,
    revocations_prefix,
    validate_auth_domain,
)

DOMAIN = "agentos-prod-01"
PREFIX = f"/mindagent/{DOMAIN}/auth/revocations/"
EVENT_ID = "6f1c0d8e-5b0a-4c3d-9e2f-70a1b2c3d4e5"


def _key(event_id: str = EVENT_ID) -> bytes:
    return f"{PREFIX}{event_id}".encode("utf-8")


def _value(**overrides) -> bytes:
    document = {
        "schema_version": 1,
        "event_id": EVENT_ID,
        "user_id": "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b",
        "event_type": EVENT_USER_DELETED,
        "occurred_at": "2026-12-09T08:00:00Z",
    }
    document.update(overrides)
    return json.dumps(document).encode("utf-8")


def test_auth_domain_accepts_lowercase_names() -> None:
    assert validate_auth_domain("a") == "a"
    assert validate_auth_domain("agentos-prod-01") == "agentos-prod-01"
    assert validate_auth_domain("a" * 63) == "a" * 63


@pytest.mark.parametrize(
    "value",
    [
        "",
        "AgentOS-Prod-01",
        "agentos.prod",
        "agentos/prod",
        " agentos",
        "agentos ",
        "-agentos",
        "agentos-",
        "a" * 64,
        "域",
        None,
        7,
    ],
)
def test_auth_domain_rejects_anything_else(value: object) -> None:
    with pytest.raises(ValueError):
        validate_auth_domain(value)


def test_prefix_is_scoped_to_the_auth_domain() -> None:
    assert revocations_prefix(DOMAIN) == PREFIX.encode("utf-8")
    assert revocations_prefix("other") != revocations_prefix(DOMAIN)
    with pytest.raises(ValueError):
        revocations_prefix("../")


def test_event_id_is_one_path_segment_inside_the_prefix() -> None:
    prefix = revocations_prefix(DOMAIN)
    assert event_id_from_key(prefix, _key()) == EVENT_ID
    assert event_id_from_key(prefix, f"{PREFIX}{EVENT_ID}/extra".encode()) is None
    assert event_id_from_key(prefix, PREFIX[:-1].encode() + b"x/" + EVENT_ID.encode()) is None
    assert event_id_from_key(prefix, b"/mindagent/other/auth/revocations/" + EVENT_ID.encode()) is None
    assert event_id_from_key(prefix, f"{PREFIX} bad id".encode()) is None


def test_parse_reads_every_field_of_a_valid_notification() -> None:
    event = parse_revocation_event(_key(), _value(), auth_domain=DOMAIN, revision=42)

    assert event.event_id == EVENT_ID
    assert event.user_id == "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"
    assert event.auth_domain == DOMAIN
    assert event.event_type == EVENT_USER_DELETED
    assert event.occurred_at == "2026-12-09T08:00:00Z"
    assert event.key == _key()
    assert event.revision == 42


def test_parse_ignores_fields_it_does_not_know() -> None:
    event = parse_revocation_event(_key(), _value(schema_version=1, extra={"k": 1}), auth_domain=DOMAIN)

    assert event.event_id == EVENT_ID
    assert event.revision == 0


def test_parse_does_not_depend_on_the_audit_timestamp() -> None:
    value = json.loads(_value().decode("utf-8"))
    del value["occurred_at"]

    event = parse_revocation_event(_key(), json.dumps(value).encode(), auth_domain=DOMAIN)

    assert event.occurred_at == ""


@pytest.mark.parametrize(
    "key",
    [
        b"/mindagent/other/auth/revocations/" + EVENT_ID.encode(),
        f"{PREFIX}{EVENT_ID}/nested".encode(),
        PREFIX.encode() + b"..",
    ],
)
def test_parse_refuses_a_key_outside_its_auth_domain(key: bytes) -> None:
    with pytest.raises(RevocationEventError):
        parse_revocation_event(key, _value(), auth_domain=DOMAIN)


@pytest.mark.parametrize(
    "value",
    [
        b"not json",
        b"\xff\xfe",
        b"[1, 2]",
        b'"text"',
        b"null",
    ],
)
def test_parse_refuses_a_value_that_is_not_a_json_object(value: bytes) -> None:
    with pytest.raises(RevocationEventError):
        parse_revocation_event(_key(), value, auth_domain=DOMAIN)


@pytest.mark.parametrize("version", [2, 0, "1", True, None])
def test_parse_refuses_another_schema_version(version: object) -> None:
    with pytest.raises(RevocationEventError, match="schema_version"):
        parse_revocation_event(_key(), _value(schema_version=version), auth_domain=DOMAIN)


@pytest.mark.parametrize("event_type", ["USER_DISABLED", "", None, "user_deleted"])
def test_parse_refuses_another_event_type(event_type: object) -> None:
    with pytest.raises(RevocationEventError, match="event_type"):
        parse_revocation_event(_key(), _value(event_type=event_type), auth_domain=DOMAIN)


def test_parse_refuses_an_event_id_that_disagrees_with_the_key() -> None:
    value = _value(event_id="00000000-0000-0000-0000-000000000000")

    with pytest.raises(RevocationEventError, match="event_id"):
        parse_revocation_event(_key(), value, auth_domain=DOMAIN)


@pytest.mark.parametrize(
    "user_id",
    ["", " alice", "alice ", "al\tice", "al\nice", "al\x00ice", "alice\x7f", "u" * 129, None, 7, ["alice"]],
)
def test_parse_refuses_a_missing_or_malformed_user_id(user_id: object) -> None:
    with pytest.raises(RevocationEventError, match="user_id"):
        parse_revocation_event(_key(), _value(user_id=user_id), auth_domain=DOMAIN)


def test_parse_accepts_the_longest_user_id() -> None:
    event = parse_revocation_event(_key(), _value(user_id="u" * 128), auth_domain=DOMAIN)

    assert event.user_id == "u" * 128


@pytest.mark.parametrize("occurred_at", [None, 1765257600, ["today"]])
def test_parse_refuses_a_non_string_timestamp(occurred_at: object) -> None:
    with pytest.raises(RevocationEventError, match="occurred_at"):
        parse_revocation_event(_key(), _value(occurred_at=occurred_at), auth_domain=DOMAIN)


def test_notification_lease_is_thirty_minutes() -> None:
    assert NOTIFICATION_LEASE_SECONDS == 30 * 60
