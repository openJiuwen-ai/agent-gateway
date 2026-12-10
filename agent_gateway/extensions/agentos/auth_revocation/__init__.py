# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Account revocation for the AgentOS IAM auth domain.

The management plane is the authority on account validity. When it deletes an
account it publishes a short-lived notification in etcd; every Gateway process
reads the notifications of its own auth domain, marks the account revoked and
closes what belongs to it. Nothing in this package writes to etcd, decides that
an account is valid again, or cleans up user resources.

- :mod:`.event` parses and checks one notification.
- :mod:`.watch` reads a linearizable snapshot and follows one duplex watch stream.
- :mod:`.service` keeps the subscription and the set of revoked accounts current.

The etcd endpoint must be restricted to trusted networks; deployments grant the
management plane write access and each Gateway read-only access to the prefix of
its own auth domain.
"""

from __future__ import annotations

from agent_gateway.extensions.agentos.auth_revocation.event import (
    RevocationEvent,
    RevocationEventError,
    parse_revocation_event,
    revocations_prefix,
    validate_auth_domain,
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
    "EtcdRevocationStore",
    "EtcdWatchCanceled",
    "EtcdWatchClosed",
    "EtcdWatchStalled",
    "EtcdWatchStream",
    "RevocationEvent",
    "RevocationEventError",
    "RevocationSubscription",
    "SubscriptionState",
    "parse_revocation_event",
    "revocations_prefix",
    "validate_auth_domain",
]
