# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""One durable reader fans group history out to independently bound assistants."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any

from .facts import welink_connection_key
from .welink_cli import WelinkCli
from .welink_messages import WelinkHistoryMessage, WelinkMedia, parse_auth_status, select_new_messages
from .welink_poller import CursorStore, HistoryMode, WelinkPoller
from .welink_subscriptions import MentionSubscriptions

if TYPE_CHECKING:
    from .welink_connect import WelinkChannel

logger = logging.getLogger(__name__)


def auth_recheck_due(last_success: float, now: float, *, interval: float = 600) -> bool:
    """Retry failures on every tick and cache successful checks for ten minutes."""
    return last_success <= 0 or now - last_success >= interval


async def refresh_reader_auth(cli: WelinkCli, account: str, last_success: float) -> float:
    """Return the timestamp authorizing polling, or zero to defer polling and replay."""
    now = time.monotonic()
    if not auth_recheck_due(last_success, now):
        return last_success
    try:
        status = await asyncio.to_thread(cli.auth_status)
    except Exception:
        return 0.0
    if not status.ok:
        return 0.0
    logged_in, resolved = parse_auth_status(status.stdout, status.stderr)
    # As at QR login, a status-only CLI may use the declared account but cannot contradict it.
    if not logged_in or not account.strip():
        return 0.0
    if resolved and welink_connection_key(resolved) != welink_connection_key(account):
        return 0.0
    return now


def read_checkpoint(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_checkpoint(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            staged = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        staged.replace(path)
    except BaseException:
        if staged is not None:
            staged.unlink(missing_ok=True)
        raise


class WelinkReader:
    def __init__(self, cli, account: str, directory: str, interval: float, channels: dict[str, WelinkChannel]):
        self._cli = cli
        self.account = account
        self.directory = Path(directory)
        self.interval = interval
        self.channels = channels
        self._subscriptions = MentionSubscriptions(self.directory / 'mention-subscriptions.sqlite3', account)
        self._poller = WelinkPoller(
            cli, account, CursorStore(self.directory / 'cursors.json'),
            registered_groups=self._registered_groups,
            revoke_group=self._subscriptions.revoke,
            history_mode=self._history_mode,
        )
        self._pending_path = self.directory / 'fanout-pending.json'
        self._seen_path = self.directory / 'assistant-observations.json'
        self._aliases_path = self.directory / 'message-aliases.json'
        self._aliases = read_checkpoint(self._aliases_path) if self._aliases_path.exists() else {}
        self._seen = set(read_checkpoint(self._seen_path)) if self._seen_path.exists() else set()
        self._pending = read_checkpoint(self._pending_path) if self._pending_path.exists() else []
        # Upgrade the old single-reader pending batch without dropping unaccepted messages.
        old = self.directory / ('pending-' + hashlib.sha256(account.encode()).hexdigest()[:24] + '.json')
        if not self._pending_path.exists() and old.exists():
            if len(channels) != 1:
                raise ValueError('legacy WeLink pending batch has ambiguous assistant ownership')
            self._pending = [{'message': raw, 'targets': list(channels),
                              'target_agents': self._target_agents(channels), 'commit': True}
                             for raw in read_checkpoint(old)]
            write_checkpoint(self._pending_path, self._pending)
        for job in self._pending:
            if 'target_agents' not in job:
                credentials = [job['credential']] if job.get('prepare_catchup') else job.get('targets', [])
                job['target_agents'] = self._target_agents(credentials)
        if self._pending:
            write_checkpoint(self._pending_path, self._pending)
        self._auth_ok_at = 0.0

    @staticmethod
    def _message(raw) -> WelinkHistoryMessage:
        values = dict(raw)
        values['media'] = tuple(WelinkMedia(**item) for item in values.get('media', ()))
        return WelinkHistoryMessage(**values)

    def _registered_groups(self) -> list[str]:
        # The runtime updates this dict in place while poll() runs in a worker.
        bindings = {key: channel.config.agent_id for key, channel in self.channels.copy().items()}
        return self._subscriptions.groups(bindings)

    def _history_mode(self, group: str) -> HistoryMode:
        eligible = self._eligible(group)
        if not eligible:
            return HistoryMode.SKIP
        for credential, channel in eligible.items():
            if self._key(credential, group, channel) not in self._seen:
                return HistoryMode.CATCH_UP
        return HistoryMode.INCREMENTAL

    def _key(self, credential: str, group: str, channel: WelinkChannel | None = None) -> str:
        if channel is None:
            channel = self.channels[credential]
        return json.dumps([credential, channel.config.agent_id, group])

    def _target_agents(self, credentials) -> dict[str, str]:
        return {key: self.channels[key].config.agent_id for key in credentials if key in self.channels}

    def _eligible(self, group: str) -> dict[str, WelinkChannel]:
        targets = self._subscriptions.targets(group)
        return {key: channel for key, channel in tuple(self.channels.items())
                if (key, channel.config.agent_id) in targets}

    async def scan(self) -> None:
        if not self._pending:
            messages = await asyncio.to_thread(self._poller.poll)
            jobs = []
            page = self._poller.last_page
            if page is not None:
                group, history = page
                for credential, channel in self._eligible(group).items():
                    key = self._key(credential, group, channel)
                    if key in self._seen:
                        continue
                    jobs.append({'prepare_catchup': True, 'group': group, 'credential': credential, 'seen_key': key,
                                 'history': [asdict(item) for item in history],
                                 'target_agents': self._target_agents([credential])})
            for item in messages:
                targets = list(self._eligible(item.group_id))
                jobs.append({'message': asdict(item), 'targets': targets,
                             'target_agents': self._target_agents(targets), 'commit': True})
            self._pending = jobs
            write_checkpoint(self._pending_path, jobs)
        while self._pending:
            job = self._pending[0]
            if job.get('prepare_catchup'):
                group, credential = job['group'], job['credential']
                channel = self.channels.get(credential)
                if channel is None or job['target_agents'].get(credential) != channel.config.agent_id:
                    self._pending.pop(0)
                    write_checkpoint(self._pending_path, self._pending)
                    continue
                if not self._eligible(group).get(credential):
                    self._pending.pop(0)
                    write_checkpoint(self._pending_path, self._pending)
                    continue
                # Old discovery-era catchup jobs have no authorized history page.
                # Drop them; a later subscribed poll prepares a fresh bounded page.
                if 'history' not in job:
                    self._pending.pop(0)
                    write_checkpoint(self._pending_path, self._pending)
                    continue
                history = [self._message(raw) for raw in job['history']]
                catchup, _ = select_new_messages(history, None, account=self.account)
                now = datetime.now(timezone.utc).isoformat()
                catchup = [replace(item, received_at=item.received_at or now) for item in catchup]
                boundary = min((item.received_at for item in catchup), default=now)
                prepared = [{'message': asdict(item), 'targets': [credential], 'commit': False,
                             'first_observation': True, 'visible_from': boundary,
                             'target_agents': dict(job['target_agents']),
                             'seen_key': job['seen_key'] if index == len(catchup) - 1 else ''}
                            for index, item in enumerate(catchup)]
                if not prepared:
                    self._seen.add(job['seen_key'])
                    write_checkpoint(self._seen_path, sorted(self._seen))
                self._pending = prepared + self._pending[1:]
                write_checkpoint(self._pending_path, self._pending)
                continue
            original = self._message(job['message'])
            alias_key = json.dumps([original.group_id, original.message_id])
            canonical = job.get('canonical_message_id') or self._aliases.get(alias_key)
            if not canonical:
                canonical = original.message_id
                # Persist the archive/request key before any recipient can accept it.
                for channel in tuple(self.channels.values()):
                    if channel._link is not None:
                        channel._link.claim_polled(original.group_id, original.message_id, original.text, sender_id=original.sender_id)
                        candidate = channel._link.canonical_message_id(original.group_id, original.message_id)
                        if candidate != original.message_id:
                            canonical = candidate
                            break
            if self._aliases.get(alias_key) != canonical:
                self._aliases[alias_key] = canonical
                write_checkpoint(self._aliases_path, self._aliases)
            if job.get('canonical_message_id') != canonical:
                job['canonical_message_id'] = canonical
                write_checkpoint(self._pending_path, self._pending)
            message = replace(original, message_id=canonical)
            eligible = self._eligible(original.group_id)
            for credential in list(job['targets']):
                channel = eligible.get(credential)
                if channel is None or job['target_agents'].get(credential) != channel.config.agent_id:
                    job['targets'].remove(credential)
                    write_checkpoint(self._pending_path, self._pending)
                    continue
                accepted = await channel._deliver(message, first_observation=job.get('first_observation', False),
                                                  visible_from=job.get('visible_from', ''))
                if not accepted:
                    return
                job['targets'].remove(credential)
                write_checkpoint(self._pending_path, self._pending)
            if job.get('commit'):
                self._poller.commit(original.group_id, original.message_id)
            if job.get('seen_key'):
                self._seen.add(job['seen_key'])
                write_checkpoint(self._seen_path, sorted(self._seen))
            self._pending.pop(0)
            write_checkpoint(self._pending_path, self._pending)

    async def run(self) -> None:
        while True:
            try:
                if self.channels:
                    self._auth_ok_at = await refresh_reader_auth(self._cli, self.account, self._auth_ok_at)
                if self.channels and self._auth_ok_at:
                    await self.scan()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning('[Welink] shared reader scan unavailable')
            await asyncio.sleep(max(self.interval, 1))
