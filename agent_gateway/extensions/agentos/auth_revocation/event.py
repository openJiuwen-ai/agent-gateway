# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""User-deletion marks that the management plane publishes in etcd.

The management plane is the authority on account validity. After it deletes a
user it publishes one mark under ``/agentos/manager/deleted-user/{username}``
whose value is the deleted account's UUID, and lets a fixed lease remove the
key later. A Gateway process reads the prefix, marks that UUID revoked and
never undoes that: a key that disappears only means its mark was cleaned up.

The mark serves the deletion notice and the same-name cooldown at once. The
UUID in the value is the only identity connections and tasks may be matched
against; the username in the key can be handed to a different account once the
lease has run out.

Trust boundary: this prefix decides whose connections a Gateway closes. The
etcd endpoint must be restricted to trusted networks, the management plane
alone may write the prefix, and a Gateway only needs read and watch access to
it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: Lease the management plane attaches to every mark, in seconds.
MARK_LEASE_SECONDS = 86400.0

#: etcd key prefix that holds every deletion mark.
DELETED_USER_PREFIX = b"/agentos/manager/deleted-user/"

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_USERNAME_RE = re.compile(r"^[^\s/\x00-\x1f\x7f]{1,128}$")


class DeletedUserMarkError(ValueError):
    """A deletion mark does not follow the agreed format."""


@dataclass(frozen=True)
class DeletedUserMark:
    """One deletion mark: account ``user_id`` was deleted, last named ``username``.

    ``user_id`` is the UUID the management plane wrote as the mark's value,
    lower-cased into one canonical form; ``username`` is the path segment the
    key ends with. Only ``user_id`` identifies the account: the same username
    may belong to a different account once the mark's lease has run out.
    """

    username: str
    user_id: str
    key: bytes
    #: etcd revision of the mark key; 0 when the source did not report one.
    revision: int = 0


def username_from_key(key: bytes) -> str | None:
    """Return the username that *key* ends with, or ``None`` outside the mark prefix.

    A username is one path segment: a key with a further slash does not name a
    user and must not be consumed as one.
    """
    if not key.startswith(DELETED_USER_PREFIX):
        return None
    try:
        username = key[len(DELETED_USER_PREFIX):].decode("utf-8")
    except UnicodeDecodeError:
        return None
    return username if _USERNAME_RE.fullmatch(username) else None


def parse_deleted_user_mark(key: bytes, value: bytes, *, revision: int = 0) -> DeletedUserMark:
    """Parse one deletion mark and check that it names an account.

    Every check fails closed. A Gateway that cannot understand a mark pauses
    its subscription instead of guessing which account it names, so an
    unparseable mark raises :class:`DeletedUserMarkError` rather than being
    skipped.
    """
    username = username_from_key(key)
    if username is None:
        raise DeletedUserMarkError(
            "deletion mark key is not a single username under the deleted-user prefix"
        )
    try:
        user_id = value.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DeletedUserMarkError("deletion mark value is not valid UTF-8") from exc
    if not _UUID_RE.fullmatch(user_id):
        raise DeletedUserMarkError("deletion mark value is not a UUID")
    return DeletedUserMark(
        username=username,
        user_id=user_id.lower(),
        key=key,
        revision=int(revision or 0),
    )


__all__ = [
    "DELETED_USER_PREFIX",
    "MARK_LEASE_SECONDS",
    "DeletedUserMark",
    "DeletedUserMarkError",
    "parse_deleted_user_mark",
    "username_from_key",
]
