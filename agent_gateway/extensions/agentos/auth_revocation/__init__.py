# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Account revocation for the AgentOS IAM auth domain.

The management plane is the authority on account validity. Every deletion it
commits is published as a short-lived record under a key of its own in etcd;
every Gateway process reads the records, marks a deleted account revoked and
closes what belongs to it. Nothing in this package writes to etcd, decides that
an account is valid again, or cleans up user resources other than closing connections and deleting cron jobs.

- :mod:`.event` parses and checks one deletion record.
- :mod:`.watch` reads a linearizable snapshot and follows one duplex watch stream.
- :mod:`.service` keeps the subscription and the set of revoked accounts current.
- :mod:`.connections` indexes this process's connections by account.
- :mod:`.close` closes the connections of an account once it is revoked.
- :mod:`.jobs` runs such cleanup in the background, so the subscription's
  callbacks can return at once.
- :mod:`.cron_cleanup` deletes the cron jobs of an account once it is revoked.

The etcd endpoint must be restricted to trusted networks; deployments grant
the management plane write access and each Gateway read-only access to the
deletion records.
"""

from __future__ import annotations

from agent_gateway.extensions.agentos.auth_revocation.assembly import (
    PAUSE_TOLERANCE_SECONDS,
    SHUTDOWN_DRAIN_TIMEOUT_SECONDS,
    STARTUP_READY_TIMEOUT_SECONDS,
    RevocationRuntime,
    assemble_revocation,
)
from agent_gateway.extensions.agentos.auth_revocation.close import (
    UNAVAILABLE_CLOSE_CODE,
    UNAVAILABLE_CLOSE_REASON,
    ConnectionCloser,
    close_account_connections,
    close_all_connections,
)
from agent_gateway.extensions.agentos.auth_revocation.cron_cleanup import (
    CONFIRM_DELAY_SECONDS,
    REPORT_EVERY_ATTEMPTS,
    RETRY_DELAYS_SECONDS,
    CronCleaner,
    CronCleanupIncomplete,
    delete_account_jobs,
    retry_delay,
)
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
from agent_gateway.extensions.agentos.auth_revocation.jobs import (
    DEFAULT_CONCURRENCY,
    BackgroundJobs,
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
    "BackgroundJobs",
    "ConnectionCloser",
    "CronCleaner",
    "CronCleanupIncomplete",
    "CONFIRM_DELAY_SECONDS",
    "REPORT_EVERY_ATTEMPTS",
    "DEFAULT_CONCURRENCY",
    "DELETION_PREFIX",
    "DeletionMark",
    "DeletionMarkError",
    "DeletionScope",
    "EtcdRevocationStore",
    "EtcdWatchCanceled",
    "EtcdWatchClosed",
    "EtcdWatchStalled",
    "EtcdWatchStream",
    "MARK_LEASE_SECONDS",
    "PAUSE_TOLERANCE_SECONDS",
    "RETRY_DELAYS_SECONDS",
    "RevocationSubscription",
    "SubscriptionState",
    "RevocationRuntime",
    "SHUTDOWN_DRAIN_TIMEOUT_SECONDS",
    "STARTUP_READY_TIMEOUT_SECONDS",
    "UNAVAILABLE_CLOSE_CODE",
    "UNAVAILABLE_CLOSE_REASON",
    "assemble_revocation",
    "close_account_connections",
    "close_all_connections",
    "delete_account_jobs",
    "instance_deletion_key",
    "is_deletion_key",
    "parse_deletion_mark",
    "retry_delay",
    "user_deletion_key",
]
