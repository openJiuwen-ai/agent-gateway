# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Account revocation notifications that the management plane publishes in etcd.

The management plane decides whether an account is valid. After it disables an
account it publishes one notification under
``/mindagent/{auth_domain}/auth/revocations/{event_id}`` and lets a fixed lease
remove the key later. A Gateway process reads the prefix, marks the named
account revoked and never undoes that: a key that disappears only means its
notification was cleaned up.

Trust boundary: this prefix decides whose connections a Gateway closes. The etcd
endpoint must be restricted to trusted networks, the management plane alone may
write the prefix, and a Gateway only needs read and watch access to the prefix
of its own auth domain.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

#: Notification format this Gateway understands. Any other version is refused.
SCHEMA_VERSION = 1
EVENT_USER_DELETED = "USER_DELETED"
#: Lease the management plane attaches to every notification, in seconds.
NOTIFICATION_LEASE_SECONDS = 1800.0

_AUTH_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_USER_ID_RE = re.compile(r"^[^\s\x00-\x1f\x7f]{1,128}$")


class RevocationEventError(ValueError):
    """A notification does not follow the agreed event format."""


@dataclass(frozen=True)
class RevocationEvent:
    """One parsed notification: account ``user_id`` of ``auth_domain`` was deleted."""

    event_id: str
    user_id: str
    auth_domain: str
    key: bytes
    #: etcd revision of the notification key; 0 when the source did not report one.
    revision: int = 0
    event_type: str = EVENT_USER_DELETED
    occurred_at: str = ""


def validate_auth_domain(value: object) -> str:
    """Return *value* when it is a valid auth domain, else raise ``ValueError``.

    An auth domain names one account system on a shared etcd. It selects the
    notification prefix, so it is checked strictly and is never defaulted or
    derived from something else: 1-63 lower-case ASCII letters, digits or inner
    hyphens, without slashes or whitespace.
    """
    text = value if isinstance(value, str) else ""
    if not _AUTH_DOMAIN_RE.fullmatch(text):
        raise ValueError(
            "auth domain must be 1-63 lower-case ASCII letters, digits or inner hyphens"
        )
    return text


def revocations_prefix(auth_domain: str) -> bytes:
    """etcd key prefix that holds every revocation notification of *auth_domain*."""
    domain = validate_auth_domain(auth_domain)
    return f"/mindagent/{domain}/auth/revocations/".encode("utf-8")


def event_id_from_key(prefix: bytes, key: bytes) -> str | None:
    """Return the event id that *key* ends with, or ``None`` outside *prefix*.

    An event id is one path segment: a key with a further slash does not name
    an event and must not be consumed as one.
    """
    if not key.startswith(prefix):
        return None
    event_id = key[len(prefix):].decode("utf-8", "replace")
    return event_id if _EVENT_ID_RE.fullmatch(event_id) else None


def parse_revocation_event(
    key: bytes,
    value: bytes,
    *,
    auth_domain: str,
    revision: int = 0,
) -> RevocationEvent:
    """Parse one notification and check that it can be trusted for *auth_domain*.

    Every check fails closed. A Gateway that cannot understand a notification
    pauses its subscription instead of guessing which account it names, so an
    unparseable value raises :class:`RevocationEventError` rather than being
    skipped.
    """
    event_id = event_id_from_key(revocations_prefix(auth_domain), key)
    if event_id is None:
        raise RevocationEventError("notification key is not inside the auth domain prefix")
    try:
        document = json.loads(value.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RevocationEventError("notification value is not valid JSON") from exc
    if not isinstance(document, dict):
        raise RevocationEventError("notification value is not a JSON object")

    schema_version = document.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != SCHEMA_VERSION:
        raise RevocationEventError(
            f"unsupported notification schema_version {_preview(schema_version)}"
        )
    event_type = document.get("event_type")
    if event_type != EVENT_USER_DELETED:
        raise RevocationEventError(
            f"unsupported notification event_type {_preview(event_type)}"
        )
    if document.get("event_id") != event_id:
        raise RevocationEventError("notification event_id does not match its key")
    user_id = document.get("user_id")
    if not isinstance(user_id, str) or not _USER_ID_RE.fullmatch(user_id):
        raise RevocationEventError("notification user_id is missing or malformed")
    occurred_at = document.get("occurred_at", "")
    if not isinstance(occurred_at, str):
        raise RevocationEventError("notification occurred_at is not a string")

    return RevocationEvent(
        event_id=event_id,
        user_id=user_id,
        auth_domain=auth_domain,
        key=key,
        revision=int(revision or 0),
        occurred_at=occurred_at,
    )


def _preview(value: object) -> str:
    """Short rendering of an untrusted field for an error message."""
    return repr(str(value)[:64])


__all__ = [
    "EVENT_USER_DELETED",
    "NOTIFICATION_LEASE_SECONDS",
    "SCHEMA_VERSION",
    "RevocationEvent",
    "RevocationEventError",
    "event_id_from_key",
    "parse_revocation_event",
    "revocations_prefix",
    "validate_auth_domain",
]
