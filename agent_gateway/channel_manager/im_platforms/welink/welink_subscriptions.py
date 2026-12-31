# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Durable group subscriptions established only by assistant-link mentions."""
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SubscriptionSnapshot:
    """Pollable groups and the revocation scoped to this particular read."""

    groups: tuple[str, ...]
    _revoke: Callable[[str], None]

    def __iter__(self) -> Iterator[str]:
        return iter(self.groups)

    def revoke(self, group: str) -> None:
        if group in self.groups:
            self._revoke(group)


class MentionSubscriptions:
    def __init__(self, path: Path, account: str):
        self.path, self.account = path, account.casefold()
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as conn, conn:
            # Older writers insert four values with OR IGNORE. Refresh before the
            # uniqueness check so even a repeated mention gets a new revision.
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS subscriptions (
                    account TEXT, credential TEXT, agent TEXT, group_id TEXT,
                    PRIMARY KEY(account, credential, agent, group_id));
                CREATE TABLE IF NOT EXISTS subscription_revisions (
                    revision INTEGER PRIMARY KEY AUTOINCREMENT,
                    account TEXT, credential TEXT, agent TEXT, group_id TEXT,
                    UNIQUE(account, credential, agent, group_id));
                CREATE TRIGGER IF NOT EXISTS forget_subscription AFTER DELETE ON subscriptions BEGIN
                    DELETE FROM subscription_revisions
                    WHERE account=OLD.account AND credential=OLD.credential
                      AND agent=OLD.agent AND group_id=OLD.group_id;
                END;
                CREATE TRIGGER IF NOT EXISTS refresh_subscription BEFORE INSERT ON subscriptions BEGIN
                    DELETE FROM subscription_revisions
                    WHERE account=NEW.account AND credential=NEW.credential
                      AND agent=NEW.agent AND group_id=NEW.group_id;
                    INSERT INTO subscription_revisions(account, credential, agent, group_id)
                    VALUES (NEW.account, NEW.credential, NEW.agent, NEW.group_id);
                END;
            """)
        path.chmod(0o600)

    def register(self, credential: str, agent: str, group: str) -> None:
        if not all((credential, agent, group)) or group.startswith('p2p:'):
            return
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute('INSERT OR IGNORE INTO subscriptions VALUES (?,?,?,?)',
                         (self.account, credential, agent, group))

    def targets(self, group: str) -> set[tuple[str, str]]:
        with closing(sqlite3.connect(self.path)) as conn:
            return set(conn.execute('SELECT credential,agent FROM subscriptions '
                                     'WHERE account=? AND group_id=?', (self.account, group)))

    def groups(self, bindings: dict[str, str]) -> list[str]:
        return list(self.snapshot(bindings))

    def snapshot(self, bindings: dict[str, str]) -> SubscriptionSnapshot:
        with closing(sqlite3.connect(self.path)) as conn:
            rows = conn.execute("""
                SELECT credential, agent, group_id,
                       (SELECT coalesce(max(revision), 0) FROM subscription_revisions)
                FROM subscriptions WHERE account=?
            """, (self.account,)).fetchall()
        cutoff = rows[0][3] if rows else 0
        groups = sorted({group for credential, agent, group, _ in rows if bindings.get(credential) == agent})
        return SubscriptionSnapshot(tuple(groups), lambda group: self._revoke(group, cutoff))

    def _revoke(self, group: str, cutoff: int) -> None:
        # A pre-upgrade row has no revision until its first new mention.
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("""
                DELETE FROM subscriptions WHERE account=? AND group_id=? AND NOT EXISTS (
                    SELECT 1 FROM subscription_revisions AS r
                    WHERE r.account=subscriptions.account AND r.credential=subscriptions.credential
                      AND r.agent=subscriptions.agent AND r.group_id=subscriptions.group_id
                      AND r.revision>?
                )
            """, (self.account, group, cutoff))
