from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.common.etcd.client import (
    EtcdCasError,
    EtcdError,
    EtcdJsonClient,
    EtcdKv,
    EtcdRangeResult,
    prefix_range_end,
)
from agent_gateway.cron.storage.etcd_store import EtcdCronJobStore


class FakeEtcdJsonClient:
    def __init__(self) -> None:
        self.kvs: dict[bytes, tuple[bytes, int]] = {}
        self.revision = 1
        self.watch_queue: asyncio.Queue[list[EtcdKv] | None] = asyncio.Queue()
        self.watch_started = asyncio.Event()

    @property
    def endpoints(self) -> list[str]:
        return ["http://etcd.test:2379"]

    async def aclose(self) -> None:
        return None

    def _matches(self, key: bytes, range_end: bytes | None) -> list[bytes]:
        if range_end is None:
            return [key] if key in self.kvs else []
        return [item for item in self.kvs if key <= item < range_end]

    async def range(self, key: bytes, *, range_end: bytes | None = None, strict=False) -> EtcdRangeResult:
        found: list[EtcdKv] = []
        for item in self._matches(key, range_end):
            value, mod_rev = self.kvs[item]
            found.append(EtcdKv(key=item, value=value, mod_revision=mod_rev))
        return EtcdRangeResult(kvs=found, revision=self.revision)

    async def put(self, key: bytes, value: bytes) -> int:
        self.revision += 1
        self.kvs[key] = (value, self.revision)
        return self.revision

    async def delete(self, key: bytes) -> int:
        self.kvs.pop(key, None)
        self.revision += 1
        return self.revision

    async def put_if_mod_revision(
        self, key: bytes, value: bytes, *, mod_revision: int
    ) -> int:
        current = self.kvs.get(key)
        current_rev = current[1] if current else 0
        if current_rev != int(mod_revision):
            raise EtcdCasError(f"cas failed key={key!r} mod_revision={mod_revision}")
        return await self.put(key, value)

    async def put_and_delete_if_unchanged(
        self, key, value, *, mod_revision, snapshot_prefix, snapshot_revision, delete_keys,
    ):
        if any(
            rev > snapshot_revision for k, (_, rev) in self.kvs.items() if k.startswith(snapshot_prefix)
        ):
            raise EtcdCasError("changed snapshot")
        revision = await self.put_if_mod_revision(key, value, mod_revision=mod_revision)
        for target in delete_keys:
            self.kvs.pop(target, None)
        return revision

    async def watch_prefix(
        self,
        prefix: bytes,
        *,
        start_revision: int | None = None,
    ):
        del start_revision
        self.watch_started.set()
        while True:
            batch = await self.watch_queue.get()
            if batch is None:
                return
            yield batch


def _store(client: FakeEtcdJsonClient | None = None) -> tuple[EtcdCronJobStore, FakeEtcdJsonClient]:
    fake = client or FakeEtcdJsonClient()
    store = EtcdCronJobStore(
        endpoints=["http://etcd.test:2379"],
        client=fake,  # type: ignore[arg-type]
    )
    return store, fake


def _legacy_job(job_id: str) -> dict:
    return {
        "id": job_id, "name": "daily", "cron_expr": "0 9 * * *", "timezone": "UTC",
        "description": "reminder", "targets": [{"channel_id": "tui"}], "custom": 42,
    }


@pytest.mark.asyncio
async def test_work_mode_migration_only_writes_changed_keys():
    store, fake = _store()
    legacy = _legacy_job("legacy")
    key = store._job_key("legacy")
    await fake.put(key, json.dumps(legacy).encode())
    for index in range(100):
        job = {**_legacy_job(str(index)), "work_mode": "work"}
        await fake.put(store._job_key(job["id"]), json.dumps(job).encode())
    before = fake.kvs.copy()
    revision = fake.revision

    jobs = await store.list_jobs_read_failure_safe()

    assert len(jobs) == 101
    assert {job.id for job in jobs if job.work_mode == "code"} == {"legacy"}
    assert json.loads(fake.kvs[key][0]) == {**legacy, "work_mode": "code"}
    assert fake.revision - revision == 1
    assert all(fake.kvs[k] == original for k, original in before.items() if k != key)
    assert len(await store.list_jobs(strict=True)) == 101
    assert fake.revision - revision == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("delete", [False, True])
async def test_work_mode_migration_does_not_revert_a_concurrent_change(monkeypatch, delete):
    store, fake = _store()
    key = store._job_key("legacy")
    legacy = _legacy_job("legacy")
    await fake.put(key, json.dumps(legacy).encode())
    newer = {**legacy, "name": "edited", "work_mode": "work"}
    read = fake.range

    async def race(*args, **kwargs):
        snapshot = await read(*args, **kwargs)
        if delete:
            await fake.delete(key)
        else:
            await fake.put(key, json.dumps(newer).encode())
        return snapshot

    monkeypatch.setattr(fake, "range", race)
    jobs = await store.list_jobs()

    assert [(job.id, job.work_mode) for job in jobs] == [("legacy", "code")]
    if delete:
        assert key not in fake.kvs
    else:
        assert json.loads(fake.kvs[key][0]) == newer


@pytest.mark.asyncio
async def test_strict_decode_error_prevents_partial_migration():
    store, fake = _store()
    await fake.put(store._job_key("legacy"), json.dumps(_legacy_job("legacy")).encode())
    await fake.put(store._job_key("broken"), b"not-json")
    before = fake.kvs.copy()

    with pytest.raises(json.JSONDecodeError):
        await store.list_jobs(strict=True)
    assert fake.kvs == before


@pytest.mark.asyncio
async def test_migration_requires_matching_key_and_positive_revision(monkeypatch):
    store, fake = _store()
    await fake.put(store._job_key("other"), json.dumps(_legacy_job("legacy")).encode())
    fake.kvs[store._job_key("unversioned")] = (json.dumps(_legacy_job("unversioned")).encode(), 0)
    before = fake.kvs.copy()
    write = AsyncMock(wraps=fake.put_if_mod_revision)
    monkeypatch.setattr(fake, "put_if_mod_revision", write)

    jobs = await store.list_jobs()

    assert {job.id: job.work_mode for job in jobs} == {"legacy": "code", "unversioned": "code"}
    write.assert_not_awaited()
    assert fake.kvs == before


@pytest.mark.asyncio
async def test_migration_normalizes_string_revision_and_skips_invalid_values(monkeypatch):
    store, fake = _store()
    records = [
        SimpleNamespace(key=store._job_key(job), value=json.dumps(_legacy_job(job)).encode(), mod_revision=revision)
        for job, revision in (("invalid", "bad"), ("missing", None), ("zero", "0"), ("legacy", "7"))
    ]
    monkeypatch.setattr(fake, "range", AsyncMock(return_value=EtcdRangeResult(kvs=records, revision=7)))
    write = AsyncMock()
    monkeypatch.setattr(fake, "put_if_mod_revision", write)

    assert len(await store.list_jobs(strict=True)) == 4
    write.assert_awaited_once()
    assert write.await_args.args[0] == store._job_key("legacy")
    assert write.await_args.kwargs == {"mod_revision": 7}


@pytest.mark.asyncio
async def test_failed_migration_does_not_block_other_jobs(monkeypatch):
    store, fake = _store()
    first, second = store._job_key("first"), store._job_key("second")
    await fake.put(first, json.dumps(_legacy_job("first")).encode())
    await fake.put(second, json.dumps({**_legacy_job("second"), "targets": "web"}).encode())
    original = fake.kvs[first]
    write = fake.put_if_mod_revision

    async def fail_first(key, value, *, mod_revision):
        if key == first:
            raise EtcdError("write unavailable")
        return await write(key, value, mod_revision=mod_revision)

    monkeypatch.setattr(fake, "put_if_mod_revision", fail_first)
    jobs = await store.list_jobs_read_failure_safe()

    assert {job.id: job.work_mode for job in jobs} == {"first": "code", "second": "work"}
    assert fake.kvs[first] == original
    assert json.loads(fake.kvs[second][0])["work_mode"] == "work"


@pytest.mark.asyncio
async def test_owner_normalizes_legacy_ids_and_retired_history():
    store, fake = _store()
    owner = b"/jiuwenswarm/cron/jobs-owners/alice"
    await fake.put(owner, b'{"iam_id":"Aa-Bb","retired":["C-D"]}')
    job = store._job_key("legacy")
    await fake.put(job, b'{"user_id":"alice"}')
    assert await store.reconcile_owner(" alice ", " AA-bb ") is False
    with pytest.raises(PermissionError):
        await store.reconcile_owner("alice", "c-d")
    assert await store.owner_matches(" alice ", "aa-bb")
    assert not await store.owner_matches(" alice ", "c-d")
    assert job in fake.kvs
    assert await store.reconcile_owner("alice", "E-F") is True
    with pytest.raises(PermissionError):
        await store.reconcile_owner("alice", "aA-BB")


@pytest.mark.asyncio
async def test_owner_switch_batches_resume_after_interruption():
    store, fake = _store()
    await store.reconcile_owner("alice", "old")
    for i in range(255):
        await fake.put(store._job_key(str(i)), b'{"user_id":"alice"}')
    other = store._job_key("other")
    await fake.put(other, b'{"user_id":"bob"}')
    txn = fake.put_and_delete_if_unchanged
    batches = []

    async def interrupt(*args, **kwargs):
        batches.append(len(kwargs["delete_keys"]))
        if len(batches) == 2:
            raise EtcdError("interrupted")
        return await txn(*args, **kwargs)

    fake.put_and_delete_if_unchanged = interrupt
    with pytest.raises(EtcdError, match="interrupted"):
        await store.reconcile_owner("alice", "new")
    restarted, _ = _store(fake)
    for identity in ("old", "unrelated"):
        with pytest.raises(PermissionError):
            await restarted.reconcile_owner("alice", identity)
    assert await restarted.reconcile_owner("alice", "NEW") is True
    assert batches == [127, 127, 127, 1]
    assert fake._matches(store._prefix_bytes(), prefix_range_end(store._prefix_bytes())) == [other]
    assert await store.reconcile_owner("alice", "new") is False


@pytest.mark.asyncio
async def test_owner_switch_persists_history_and_only_deletes_matching_raw_keys():
    store, fake = _store()
    assert await store.reconcile_owner("alice", "a") is False
    await fake.put(store._job_key("one"), b'{"id":"other","user_id":"alice"}')
    await fake.put(store._job_key("two"), b'{"user_id":" alice "}')
    other = store._job_key("other")
    await fake.put(other, b'{"user_id":"bob"}')
    revision = fake.revision
    restarted, _ = _store(fake)
    assert await restarted.reconcile_owner("alice", "a") is False
    assert fake.revision == revision
    assert await restarted.reconcile_owner("alice", "b") is True
    assert fake._matches(store._prefix_bytes(), prefix_range_end(store._prefix_bytes())) == [other]
    assert await store.reconcile_owner("alice", "c") is True
    for old in ("a", "b"):
        with pytest.raises(PermissionError, match="retired"):
            await restarted.reconcile_owner("alice", old)
    assert await store.reconcile_owner("bob", "b") is False
    assert other in fake.kvs
    assert await store.reconcile_owner("carol", "d") is False
    assert [job["user_id"] for job in await store._read_jobs_raw(strict=True)] == ["bob"]


@pytest.mark.asyncio
async def test_work_mode_migration_does_not_resurrect_retired_jobs():
    store, fake = _store()
    peer, _ = _store(fake)
    await store.reconcile_owner("alice", "a")
    key = store._job_key("one")
    await fake.put(key, b'{"id":"one","user_id":"alice"}')
    cas = fake.put_if_mod_revision

    async def race(*args, **kwargs):
        fake.put_if_mod_revision = cas
        assert await peer.reconcile_owner("alice", "b") is True
        return await cas(*args, **kwargs)

    fake.put_if_mod_revision = race
    await store._read_jobs_raw(strict=True)
    assert key not in fake.kvs


@pytest.mark.asyncio
@pytest.mark.parametrize("contender", ["a", "b"])
async def test_first_login_preserves_legacy_jobs_during_concurrent_binding(contender):
    store, fake = _store()
    peer, _ = _store(fake)
    key = store._job_key("legacy")
    await fake.put(key, b'{"user_id":"alice","enabled":false}')
    original = fake.kvs[key]
    put = fake.put_if_mod_revision

    async def race(*args, **kwargs):
        fake.put_if_mod_revision = put
        assert await peer.reconcile_owner("alice", "a") is False
        return await put(*args, **kwargs)

    fake.put_if_mod_revision = race
    if contender == "a":
        assert await store.reconcile_owner("alice", contender) is False
    else:
        with pytest.raises(EtcdCasError):
            await store.reconcile_owner("alice", contender)
    assert await store.reconcile_owner("alice", "a") is False
    assert fake.kvs[key] == original


@pytest.mark.asyncio
async def test_owner_switch_rechecks_concurrent_inserts_and_replacements():
    store, fake = _store()
    await store.reconcile_owner("alice", "a")
    await fake.put(store._job_key("one"), b'{"user_id":"alice"}')
    txn = fake.put_and_delete_if_unchanged

    async def race(*args, **kwargs):
        fake.put_and_delete_if_unchanged = txn
        await fake.put(store._job_key("one"), b'{"user_id":"bob"}')
        await fake.put(store._job_key("two"), b'{"user_id":"alice"}')
        return await txn(*args, **kwargs)

    fake.put_and_delete_if_unchanged = race
    assert await store.reconcile_owner("alice", "b") is True
    assert store._job_key("two") not in fake.kvs
    assert store._job_key("one") in fake.kvs


@pytest.mark.asyncio
@pytest.mark.parametrize("contender", ["b", "c"])
async def test_owner_race_does_not_retire_winning_login(contender):
    store, fake = _store()
    peer, _ = _store(fake)
    await store.reconcile_owner("alice", "a")
    txn = fake.put_and_delete_if_unchanged

    async def race(*args, **kwargs):
        fake.put_and_delete_if_unchanged = txn
        assert await peer.reconcile_owner("alice", "b") is True
        return await txn(*args, **kwargs)

    fake.put_and_delete_if_unchanged = race
    if contender == "b":
        assert await store.reconcile_owner("alice", contender) is False
    else:
        with pytest.raises(EtcdCasError):
            await store.reconcile_owner("alice", contender)
    assert await store.reconcile_owner("alice", "b") is False


@pytest.mark.asyncio
async def test_owner_failures_leave_owner_and_jobs_unchanged():
    store, fake = _store()
    await store.reconcile_owner("alice", "a")
    await fake.put(store._job_key("one"), b'{"user_id":"alice"}')
    before = fake.kvs.copy()
    fake.put_and_delete_if_unchanged = AsyncMock(side_effect=EtcdCasError("busy"))
    with pytest.raises(EtcdCasError):
        await store.reconcile_owner("alice", "b")
    assert fake.put_and_delete_if_unchanged.await_count == 4
    assert fake.kvs == before
    await fake.put(b"/jiuwenswarm/cron/jobs-owners/alice", b'{"iam_id":"a"}')
    with pytest.raises(ValueError):
        await store.reconcile_owner("alice", "b")
    with pytest.raises(ValueError):
        await store.reconcile_owner("alice", " ")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra_fields",
    [
        {},
        {"mcp": ["tool"], "credential_ref": "0123456789abcdef0123456789abcdef"},
        {"group_id": "tenant-1030", "bot_id": "bot-1030"},
    ],
)
async def test_etcd_put_get_list_delete(extra_fields):
    store, fake = _store()
    created = await store.create_job(
        name="daily",
        cron_expr="0 9 * * *",
        timezone="Asia/Shanghai",
        description="ping",
        targets="web",
        user_id="u1",
        **extra_fields,
    )
    # A new store instance must recover the fields from persisted JSON.
    reader, _ = _store(fake)
    fetched = await reader.get_job(created.id)
    assert fetched is not None
    assert fetched.name == "daily"
    assert fetched.user_id == "u1"
    assert fetched.group_id == extra_fields.get("group_id", "")
    assert fetched.bot_id == extra_fields.get("bot_id", "")
    assert fetched.mcp == extra_fields.get("mcp")
    assert fetched.credential_ref == extra_fields.get("credential_ref", "")
    listed = await reader.list_jobs()
    assert [job.id for job in listed] == [created.id]
    assert listed[0].group_id == fetched.group_id
    assert listed[0].bot_id == fetched.bot_id
    assert listed[0].mcp == fetched.mcp
    assert listed[0].credential_ref == fetched.credential_ref
    assert await store.delete_job(created.id) is True
    assert await store.get_job(created.id) is None
    assert await store.list_jobs() == []


@pytest.mark.asyncio
async def test_controller_creates_etcd_job_without_login_model(monkeypatch):
    """AgentOS creation passes mcp and an empty credential_ref without login."""
    from agent_gateway.cron.controller import CronController

    def unexpected_login_binding(*_args):
        raise AssertionError("ordinary cron must not bind login credentials")

    monkeypatch.setattr(
        "agent_gateway.cron.controller._login_credential_ref_from_session",
        unexpected_login_binding,
    )
    store, fake = _store()
    scheduler = SimpleNamespace(
        reload=AsyncMock(),
        project_execution_allowed=AsyncMock(return_value=True),
    )
    controller = CronController(store=store, scheduler=scheduler)
    job = await controller.create_job(
        {
            "name": "agentos-job",
            "cron_expr": "0 0 9 * * ? *",
            "timezone": "UTC",
            "description": "reminder",
            "targets": "web",
            "project_id": "agentos-project",
            "work_mode": "work",
            "user_id": "route-user",
            "mcp": [" tool ", "tool"],
            "_agentos_project_binding_verified": True,
        }
    )
    reader, _ = _store(fake)
    stored = await reader.get_job(job["id"])
    assert stored is not None
    assert stored.project_id == "agentos-project"
    assert stored.user_id == "route-user"
    assert stored.mcp == ["tool"]
    assert stored.credential_ref == ""
    assert "credential_ref" not in job
    scheduler.reload.assert_awaited_once()


@pytest.mark.asyncio
async def test_etcd_create_job_persists_mcp_and_credential_ref():
    """Regression: EtcdCronJobStore.create_job must accept mcp/credential_ref
    (mirrors FileCronJobStore). 0.2.7 shipped the cron-mcp feature with the
    etcd store signature missing these params, so every create on
    store_backend=etcd raised "unexpected keyword argument 'mcp'". This pins
    the etcd store to the same contract as the file store.
    """
    store, _fake = _store()
    created = await store.create_job(
        name="daily",
        cron_expr="0 9 * * *",
        timezone="Asia/Shanghai",
        description="with-mcp",
        targets="web",
        mcp=["vision", "audio"],
        credential_ref="cred-abc",
    )
    assert created.mcp == ["vision", "audio"]
    assert created.credential_ref == "cred-abc"

    fetched = await store.get_job(created.id)
    assert fetched is not None
    assert fetched.mcp == ["vision", "audio"]
    assert fetched.credential_ref == "cred-abc"


@pytest.mark.asyncio
async def test_etcd_cas_conflict_retries_once():
    store, fake = _store()
    job = await store.create_job(
        name="cas",
        cron_expr="0 9 * * *",
        timezone="UTC",
        description="x",
        targets="web",
    )
    key = f"/jiuwenswarm/cron/jobs/{job.id}".encode("utf-8")
    original_get = store._get_job_with_rev
    calls = {"n": 0}

    async def _flaky_get(job_id: str):
        existing, rev = await original_get(job_id)
        calls["n"] += 1
        if calls["n"] == 1:
            # A second writer changes another field between our read and CAS.
            concurrent = json.loads(fake.kvs[key][0])
            concurrent["name"] = "renamed"
            await fake.put(key, json.dumps(concurrent).encode("utf-8"))
            return existing, rev
        return existing, rev

    store._get_job_with_rev = _flaky_get  # type: ignore[method-assign]
    updated = await store.update_job(job.id, {"description": "after-cas"})
    assert updated.description == "after-cas"
    assert updated.name == "renamed"
    assert (await store.get_job(job.id)).name == "renamed"
    assert calls["n"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type, attempts", [(EtcdCasError, 2), (EtcdError, 1)])
async def test_etcd_failed_update_retries_only_conflicts(error_type, attempts):
    store, fake = _store()
    job = await store.create_job(
        name="cas-fail",
        cron_expr="0 9 * * *",
        timezone="UTC",
        description="x",
        targets="web",
    )

    write = AsyncMock(side_effect=error_type("failed"))
    fake.put_if_mod_revision = write  # type: ignore[method-assign]
    with pytest.raises(EtcdError, match="etcd cas-put failed") as error:
        await store.update_job(job.id, {"description": "nope"})
    assert isinstance(error.value.__cause__, error_type)
    assert write.await_count == attempts


@pytest.mark.asyncio
async def test_etcd_prefix_list_isolates_other_keys():
    store, fake = _store()
    await fake.put(b"/jiuwenswarm/cron/other", b"{}")
    job = await store.create_job(
        name="keep",
        cron_expr="0 9 * * *",
        timezone="UTC",
        description="x",
        targets="web",
    )
    jobs = await store.list_jobs()
    assert [item.id for item in jobs] == [job.id]


@pytest.mark.asyncio
async def test_etcd_watch_invokes_callback():
    store, fake = _store()
    hits: list[int] = []

    async def _cb() -> None:
        hits.append(1)

    task = asyncio.create_task(store.watch(_cb))
    await asyncio.wait_for(fake.watch_started.wait(), timeout=2)
    # First successful connect already reloads once.
    assert hits == [1]
    await fake.watch_queue.put([EtcdKv(key=b"k", value=b"v", mod_revision=2)])
    await asyncio.sleep(0.05)
    assert hits == [1, 1]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_prefix_range_end_increments_last_byte():
    assert prefix_range_end(b"/jiuwenswarm/cron/jobs/") == b"/jiuwenswarm/cron/jobs0"


def test_normalize_endpoint_adds_scheme():
    client = EtcdJsonClient(["127.0.0.1:2379"])
    assert client.endpoints == ["http://127.0.0.1:2379"]


@pytest.mark.asyncio
async def test_watch_triggers_scheduler_reload():
    from agent_gateway.cron.scheduler import CronSchedulerService

    class _StubAgent:
        async def send_request(self, *_a, **_k):
            raise AssertionError("not used")

    class _StubHandler:
        async def publish_robot_messages(self, _msg):
            return None

    store, fake = _store()
    svc = CronSchedulerService(
        store=store,
        agent_client=_StubAgent(),  # type: ignore[arg-type]
        message_handler=_StubHandler(),  # type: ignore[arg-type]
    )
    await svc.start()
    try:
        await asyncio.wait_for(fake.watch_started.wait(), timeout=2)
        assert svc._jobs == {}
        job = await store.create_job(
            name="watched",
            cron_expr="0 0 9 * * ? *",
            timezone="UTC",
            description="x",
            targets="web",
        )
        await fake.watch_queue.put(
            [EtcdKv(key=store._job_key(job.id), value=b"{}", mod_revision=2)]
        )
        for _ in range(20):
            if job.id in svc._jobs:
                break
            await asyncio.sleep(0.05)
        assert job.id in svc._jobs
        assert svc._jobs[job.id].name == "watched"
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_scheduler_retries_failed_reload_without_another_etcd_change(monkeypatch):
    from agent_gateway.cron.scheduler import CronSchedulerService

    monkeypatch.delenv("AGENTOS_WORKSPACE_AFFINITY", raising=False)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr("agent_gateway.cron.storage.etcd_store._CONNECT_INITIAL_DELAY", 0)
    store, client = _store()
    midnight = datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()
    scheduler = CronSchedulerService(
        store=store, agent_client=AsyncMock(), message_handler=AsyncMock(), now_fn=lambda: midnight,
    )
    job = await store.create_job(
        name="daily", cron_expr="0 9 * * *", timezone="UTC", description="daily", targets="web",
    )

    def push_times():
        return [at for at, _, event in scheduler._events if event.kind == "push" and event.job_id == job.id]

    await scheduler.start()
    try:
        await asyncio.wait_for(client.watch_started.wait(), timeout=2)
        assert push_times() == [midnight + 9 * 3600]
        client.watch_started.clear()
        await store.update_job(job.id, {"cron_expr": "0 10 * * *"})
        original_list = store.list_jobs
        attempts = 0

        async def list_jobs():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("transient reload failure")
            return await original_list()

        monkeypatch.setattr(store, "list_jobs", list_jobs)
        await client.watch_queue.put([EtcdKv(key=store._job_key(job.id), value=b"{}", mod_revision=client.revision)])
        await asyncio.wait_for(client.watch_started.wait(), timeout=2)
        assert attempts == 2
        assert push_times() == [midnight + 10 * 3600]
    finally:
        await scheduler.stop()


@pytest.mark.asyncio
async def test_watch_skips_reload_when_etcd_read_fails():
    """An unreachable etcd must not look like "every job was deleted".

    A watch-driven reload that reads an empty table makes the scheduler cancel
    all in-flight runs. The read failure has to be distinguished from a
    genuinely empty store, otherwise a transient outage wipes the schedule.
    """
    store, fake = _store()
    hits: list[int] = []

    async def _cb() -> None:
        hits.append(1)

    original_range = fake.range

    async def failing_range(key, *, range_end=None):
        raise EtcdError("etcd unreachable")

    task = asyncio.create_task(store.watch(_cb))
    await asyncio.wait_for(fake.watch_started.wait(), timeout=2)
    assert hits == [1], "initial reload should run while etcd is readable"

    fake.range = failing_range
    await fake.watch_queue.put([EtcdKv(key=b"k", value=b"v", mod_revision=2)])
    await asyncio.sleep(0.05)

    assert hits == [1], "reload must be skipped when etcd cannot be read"
    fake.range = original_range
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_read_failure_safe_raises_on_unreachable_etcd():
    """The probe read must raise instead of returning an empty table."""
    store, fake = _store()

    async def failing_range(key, *, range_end=None):
        raise EtcdError("etcd unreachable")

    fake.range = failing_range
    with pytest.raises(EtcdError):
        await store.list_jobs_read_failure_safe()


@pytest.mark.asyncio
async def test_read_failure_safe_tolerates_single_corrupt_entry():
    """One corrupt entry must not stop the other jobs from loading.

    ``list_jobs(strict=True)`` would raise here and disable the scheduler;
    this variant keeps the per-entry tolerance of ``parse_cron_jobs``.
    """
    store, fake = _store()
    job = await store.create_job(
        name="good",
        cron_expr="0 0 9 * * ? *",
        timezone="UTC",
        description="x",
        targets="web",
    )
    fake.kvs[b"/jiuwenswarm/cron/jobs/broken"] = (b"not-json", 2)

    jobs = await store.list_jobs_read_failure_safe()

    assert [j.id for j in jobs] == [job.id]


@pytest.mark.asyncio
async def test_controller_owner_change_clears_schedule_and_preserves_new_jobs():
    from agent_gateway.extensions.agentos.auth_revocation.cron_cleanup import delete_account_jobs
    from agent_gateway.cron.controller import CronController
    from agent_gateway.cron.scheduler import CronSchedulerService

    store, _ = _store()
    scheduler = CronSchedulerService(store=store, agent_client=AsyncMock(), message_handler=AsyncMock())
    controller = CronController(store=store, scheduler=scheduler)

    async def create(username):
        return await store.create_job(
            name="daily", cron_expr="0 0 9 * * ? *", timezone="UTC",
            description="reminder", targets="web", user_id=username,
        )

    old = await create("alice")
    other = await create("bob")
    await scheduler.reload()
    scheduler._schedule_event(datetime.now(timezone.utc), "push_update", old.id, "pending")
    await controller.reconcile_owner("alice", "old")
    assert await store.get_job(old.id) is not None
    assert any(event.job_id == old.id for _, _, event in scheduler._events)
    await controller.reconcile_owner("alice", "new")
    assert await store.get_job(old.id) is None
    assert set(scheduler._jobs) == {other.id}
    assert all(event.job_id != old.id for _, _, event in scheduler._events)
    new = await create("alice")
    delayed = SimpleNamespace(username=" alice ", user_id="OLD")
    assert await delete_account_jobs(controller, delayed) == 0
    await controller.reconcile_owner("alice", "new")
    with pytest.raises(PermissionError):
        await controller.reconcile_owner("alice", "old")
    assert {job.id for job in await store.list_jobs()} == {other.id, new.id}
