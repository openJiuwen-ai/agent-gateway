# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Account revocation for the AgentOS IAM auth domain.

The management plane is the authority on account validity. When it deletes a
user it publishes a short-lived mark in etcd; every Gateway process reads the
marks, marks the account revoked and closes what belongs to it. Nothing in
this package writes to etcd, decides that an account is valid again, or
cleans up user resources.

- :mod:`.event` parses and checks one deletion mark.
- :mod:`.watch` reads a linearizable snapshot and follows one duplex watch stream.
- :mod:`.service` keeps the subscription and the set of revoked accounts current.

The etcd endpoint must be restricted to trusted networks; deployments grant
the management plane write access and each Gateway read-only access to the
mark prefix.
"""

from __future__ import annotations

from agent_gateway.extensions.agentos.auth_revocation.event import (
    DELETED_USER_PREFIX,
    MARK_LEASE_SECONDS,
    DeletedUserMark,
    DeletedUserMarkError,
    parse_deleted_user_mark,
    username_from_key,
)
from agent_gateway.extensions.agentos.auth_revocation.service import (
    RevocationSubscription,
    SubscriptionState,
)
from agent_gateway.extensions.agentos.auth_revocation.watch import (
    EtcdRevocationStore,
    EtcdWatchCanceled,
    EtcdWatchClosed,
    EtcdWatchStalled,
    EtcdWatchStream,
)

__all__ = [
    "DELETED_USER_PREFIX",
    "EtcdRevocationStore",
    "EtcdWatchCanceled",
    "EtcdWatchClosed",
    "EtcdWatchStalled",
    "EtcdWatchStream",
    "MARK_LEASE_SECONDS",
    "DeletedUserMark",
    "DeletedUserMarkError",
    "RevocationSubscription",
    "SubscriptionState",
    "parse_deleted_user_mark",
    "username_from_key",
]
