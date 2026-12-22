# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deletion records that the management plane publishes in etcd.

The management plane is the authority on account validity. Every deletion it
commits is published as one JSON record under a key of its own, so that a
later deletion never replaces an earlier one. The key also says what was
deleted::

    /agentos/manager/delete/{user_id}             the account was deleted
    /agentos/manager/delete/{user_id}/{inst_id}   one of its sandboxes was

``user_id`` is the account's UUID. ``inst_id`` is the id of the deleted
sandbox, which the management plane knows as the instance's ``instance_id``;
this module only keeps it, so that whatever stops the sandbox can check that
it stops the right one. Each record carries its own fixed lease, which
removes it later. The record's ``scope`` repeats what the key already says, and
the two must agree:

- ``user``: the account was deleted. A Gateway process marks its UUID revoked
  and never undoes that; a record that disappears only means it was cleaned up.
- ``sandbox``: one of the user's sandboxes was deleted. The account stays
  valid, and nothing here marks it.

Only ``user_id`` (the account's UUID) identifies an account: connections and
tasks are matched against it. ``user_name`` is what instances are looked up
by, and can belong to a different account later.

Trust boundary: these keys decide whose connections a Gateway closes and whose
instances it stops. The etcd endpoint must be restricted to trusted networks,
the management plane alone may write under the prefix, and a Gateway only
needs read and watch access to it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from enum import StrEnum

#: Lease the management plane attaches to a ``user`` record, in seconds. A
#: revoked account is kept at least this long after its record has gone.
MARK_LEASE_SECONDS = 86400.0

#: The prefix every deletion record's key starts with; see the module docstring.
DELETION_PREFIX = b"/agentos/manager/delete"

_RECORD_KEYS = frozenset({"user_id", "user_name", "scope", "agent_type"})

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


class DeletionScope(StrEnum):
    """What a deletion record says was deleted."""

    USER = "user"
    SANDBOX = "sandbox"


class DeletionMarkError(ValueError):
    """A deletion record does not follow the agreed format."""


@dataclass(frozen=True)
class DeletionMark:
    """One deletion record as the management plane wrote it.

    ``user_id`` is the account's UUID, lower-cased into one canonical form.
    ``agent_type`` names the sandbox type a ``sandbox`` record deletes and is
    empty for a ``user`` record, which covers every type the user has.
    ``inst_id`` is the id of the sandbox a ``sandbox`` record deletes, as the
    key names it, and is empty for a ``user`` record.
    """

    user_id: str
    username: str
    scope: DeletionScope
    agent_type: str
    #: The record's own key, as described in the module docstring.
    key: bytes
    #: etcd revision of the record; 0 when the source did not report one.
    revision: int = 0
    #: The deleted sandbox's id; empty for a ``user`` record.
    inst_id: str = ""

    @property
    def deletes_user(self) -> bool:
        """Whether the account itself was deleted."""
        return self.scope is DeletionScope.USER


def user_deletion_key(user_id: str) -> bytes:
    """The key of the record that says the account *user_id* was deleted."""
    return DELETION_PREFIX + b"/" + user_id.strip().lower().encode("utf-8")


def instance_deletion_key(user_id: str, inst_id: str) -> bytes:
    """The key of the record that says the instance *inst_id* of the account *user_id* was deleted."""
    return user_deletion_key(user_id) + b"/" + inst_id.encode("utf-8")


def _split_deletion_key(key: bytes) -> tuple[str, str] | None:
    """The account UUID and instance id that *key* names, or ``None`` if it is not a record's key.

    An account's record has the account alone under :data:`DELETION_PREFIX`
    and its instance id is ``""``; an instance's record adds the instance's
    id. Nothing else is a record's key.
    """
    if not key.startswith(DELETION_PREFIX + b"/"):
        return None
    account, *instances = key[len(DELETION_PREFIX) + 1 :].split(b"/")
    if len(instances) > 1 or not account or not all(instances):
        return None
    try:
        return account.decode("ascii"), instances[0].decode("utf-8") if instances else ""
    except UnicodeDecodeError:
        return None


def is_deletion_key(key: bytes) -> bool:
    """Whether *key* is one deletion record's key."""
    return _split_deletion_key(key) is not None


def parse_deletion_mark(key: bytes, value: bytes, *, revision: int = 0) -> DeletionMark:
    """Parse one deletion record and check its key, its fields and that they agree.

    The key must name the same account as the record's ``user_id``, and its
    depth must match the record's ``scope``. Every check rejects the record
    with :class:`DeletionMarkError`. The caller decides what a rejected record
    means to it; the subscription logs it and carries on rather than guessing
    which account it names.
    """
    parts = _split_deletion_key(key)
    if parts is None:
        raise DeletionMarkError(
            "deletion record key is neither "
            + DELETION_PREFIX.decode("ascii")
            + "/{user_id} nor that with /{inst_id} added"
        )
    try:
        text = value.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DeletionMarkError("deletion record value is not valid UTF-8") from exc
    mark = _parse_record(text, revision=revision)
    account, inst_id = parts
    if account.lower() != mark.user_id:
        # The key and the value disagree on the account, so neither can be
        # trusted to say whose connections this record closes.
        raise DeletionMarkError("deletion record key names another account than its user_id")
    if bool(inst_id) == mark.deletes_user:
        # The key's depth and the record's scope disagree on what was deleted.
        raise DeletionMarkError("deletion record key does not match the record's scope")
    return replace(mark, key=key, inst_id=inst_id)


def _parse_record(text: str, *, revision: int) -> DeletionMark:
    """Check the JSON *text* of a record's value; the key is left empty."""
    try:
        record = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DeletionMarkError("deletion record value is not JSON") from exc
    if not isinstance(record, dict):
        raise DeletionMarkError("deletion record value is not a JSON object")
    if set(record) != _RECORD_KEYS:
        raise DeletionMarkError(
            "deletion record keys must be exactly " + ", ".join(sorted(_RECORD_KEYS))
        )
    fields: dict[str, str] = {}
    for name in sorted(_RECORD_KEYS):
        field = record[name]
        if not isinstance(field, str):
            raise DeletionMarkError(f"deletion record field {name} is not a string")
        fields[name] = field.strip()
    if not _UUID_RE.fullmatch(fields["user_id"]):
        raise DeletionMarkError("deletion record field user_id is not a UUID")
    if not fields["user_name"]:
        raise DeletionMarkError("deletion record field user_name is empty")
    try:
        scope = DeletionScope(fields["scope"])
    except ValueError as exc:
        raise DeletionMarkError("deletion record field scope is not user or sandbox") from exc
    if scope is DeletionScope.SANDBOX and not fields["agent_type"]:
        raise DeletionMarkError("deletion record field agent_type is empty for a sandbox record")
    return DeletionMark(
        user_id=fields["user_id"].lower(),
        username=fields["user_name"],
        scope=scope,
        agent_type=fields["agent_type"] if scope is DeletionScope.SANDBOX else "",
        key=b"",
        revision=int(revision or 0),
    )


__all__ = [
    "DELETION_PREFIX",
    "MARK_LEASE_SECONDS",
    "DeletionMark",
    "DeletionMarkError",
    "DeletionScope",
    "instance_deletion_key",
    "is_deletion_key",
    "parse_deletion_mark",
    "user_deletion_key",
]
