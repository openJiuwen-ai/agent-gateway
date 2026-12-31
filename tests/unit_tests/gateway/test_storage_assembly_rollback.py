# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the actual storage handoff with controlled database and poll I/O."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.channel_manager.web import sensitive_mask
from agent_gateway.config import cluster_identity
from agent_gateway.config.audit import access as audit
from agent_gateway.config.channel import access as channel
from agent_gateway.config.enterprise import access as records
from agent_gateway.config.enterprise.catalog import ENTERPRISE_RECORD_STORE_NAMES
from agent_gateway.config.logging.access import get_logging_config_repository
from agent_gateway.config.memory import access as memory
from agent_gateway.config.permissions.access import get_permissions_config_repository
from agent_gateway.config_poll import scheduler
from agent_gateway.enterprise.db import database
from agent_gateway.routing import session_map_access as sessions
from agent_gateway.storage import access
from agent_gateway.storage.errors import StorageUnavailableError
from agent_gateway.storage_assembly import lifecycle, setup

pytestmark = pytest.mark.asyncio
LOADERS = (
    (audit, "reload_audit_log_config_from_db"),
    (cluster_identity, "reload_cluster_identity_from_db"),
    (sensitive_mask, "reload_content_masking_from_db"),
)


def _config(session=True, repositories=True):
    return {"gateway": {"storage": {"session_map_repository": session, "repositories": repositories}}}


def _check_bindings(session=False, repositories=False, enterprise=False):
    assert (sessions.get_session_map_repository() is not None) is session
    for read in (
        channel.get_channel_config_repository, get_logging_config_repository,
        memory.get_memory_config_repository, get_permissions_config_repository, access.get_persistent_store,
    ):
        assert (read() is not None) is repositories
    assert set(records.list_injected_store_names()) == (set(ENTERPRISE_RECORD_STORE_NAMES) if enterprise else set())


@pytest.fixture
async def runtime(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_REPLICAS", "1")
    monkeypatch.setenv("GATEWAY_DB_TYPE", "sqlite")
    monkeypatch.setenv("GATEWAY_EPHEMERAL_BACKEND", "memory")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "off")
    db = database.Database(SimpleNamespace(gateway_db_type="sqlite", gateway_sqlite_path="unused.db"))
    monkeypatch.setattr(database.Database, "_current", db)
    handlers = []

    def create_handler():
        handler = SimpleNamespace(init_database=AsyncMock(), connect=AsyncMock(), disconnect=AsyncMock())
        handlers.append(handler)
        return handler

    monkeypatch.setattr(db, "_create_sqlite_handler", create_handler)
    monkeypatch.setattr(database, "init_all_tables", AsyncMock())
    poll = scheduler.ConfigPollScheduler(enabled=True, interval_seconds=10)
    monkeypatch.setattr(poll._syncer, "run_once", AsyncMock())
    monkeypatch.setattr(scheduler, "_scheduler", poll)
    for module, name in LOADERS:
        monkeypatch.setattr(module, name, AsyncMock())
    try:
        yield SimpleNamespace(db=db, handlers=handlers, poll=poll)
    finally:
        await poll.stop()
        if lifecycle._active is not None:
            await setup.teardown_gateway_storage_repositories(lifecycle._active.ctx)
        await db.close()


@pytest.mark.parametrize("session,repositories", [(False, False), (True, False), (False, True), (True, True)])
async def test_start_uses_one_flag_snapshot(runtime, monkeypatch, session, repositories):
    monkeypatch.setenv("GATEWAY_STORAGE_REPOSITORIES", str(int(not repositories)))
    monkeypatch.setenv("GATEWAY_SESSION_MAP_REPOSITORY", str(int(not session)))
    ctx = await setup.start_gateway_storage(_config(session, repositories))
    assert (ctx is not None) is (session or repositories)
    _check_bindings(session, repositories, session or repositories)
    assert runtime.poll._running is repositories
    assert len(runtime.handlers) == int(session or repositories)
    await setup.teardown_gateway_storage_repositories(ctx)
    _check_bindings()
    assert not runtime.poll._running


@pytest.mark.parametrize("stage", ["init_database", "connect", "tables"])
@pytest.mark.parametrize("cancelled", [True, False])
async def test_initialization_failure_releases_handler_before_retry(runtime, monkeypatch, stage, cancelled):
    entered = asyncio.Event()
    failure = ConnectionError("initialization failed")

    async def fail(*args):
        entered.set()
        if cancelled:
            await asyncio.Future()
        raise failure

    factory = runtime.db._create_sqlite_handler

    def failing_factory():
        handler = factory()
        getattr(handler, stage).side_effect = fail
        return handler

    with monkeypatch.context() as patch:
        if stage == "tables":
            patch.setattr(database, "init_all_tables", fail)
        else:
            patch.setattr(runtime.db, "_create_sqlite_handler", failing_factory)
        task = asyncio.create_task(setup.start_gateway_storage(_config()))
        await asyncio.wait_for(entered.wait(), 5)
        if cancelled:
            with pytest.raises(StorageUnavailableError):
                await setup.start_gateway_storage(_config())
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancelled else ConnectionError) as raised:
            await task
        if not cancelled:
            assert raised.value is failure
    _check_bindings()
    runtime.handlers[0].disconnect.assert_awaited_once()
    assert not runtime.db.tables_registered
    with pytest.raises(RuntimeError, match="not initialized"):
        _ = runtime.db.handler
    ctx = await setup.start_gateway_storage(_config())
    assert runtime.db.handler is runtime.handlers[1]
    await setup.teardown_gateway_storage_repositories(ctx)


@pytest.mark.parametrize("stage", ["memory", "enterprise", "setter"])
async def test_prepare_before_publish_and_undo_setter_that_wrote_then_failed(runtime, monkeypatch, stage):
    error = ValueError(stage)

    def fail(*args, **kwargs):
        _check_bindings()
        raise error

    if stage == "setter":
        write = records.set_enterprise_record_repository

        def write_then_fail(name, value):
            write(name, value)
            if value is not None and len(records.list_injected_store_names()) == 3:
                raise error

        monkeypatch.setattr(records, "set_enterprise_record_repository", write_then_fail)
    else:
        factory = "create_memory_config_repository" if stage == "memory" else "create_enterprise_record_repository"
        monkeypatch.setattr(setup, factory, fail)
    with pytest.raises(ValueError) as raised:
        await setup.start_gateway_storage(_config())
    assert raised.value is error
    _check_bindings()
    runtime.handlers[0].disconnect.assert_awaited_once()


@pytest.mark.parametrize("module,name", LOADERS)
async def test_cancel_during_cold_load_with_private_database(runtime, monkeypatch, module, name):
    entered = asyncio.Event()

    async def pause():
        entered.set()
        await asyncio.Future()

    monkeypatch.setattr(module, name, pause)
    task = asyncio.create_task(setup.start_gateway_storage(_config()))
    await asyncio.wait_for(entered.wait(), 5)
    _check_bindings(True, True, True)
    with pytest.raises(StorageUnavailableError):
        await runtime.db.ensure_ready()
    with pytest.raises(StorageUnavailableError):
        await setup.start_gateway_storage(_config())
    task.cancel("cold load")
    with pytest.raises(asyncio.CancelledError, match="cold load"):
        await task
    _check_bindings()
    runtime.handlers[0].disconnect.assert_awaited_once()


async def test_optional_failures_continue_and_borrowed_database_survives(runtime, monkeypatch):
    handler = await runtime.db.ensure_ready()
    order = []
    for module, name in LOADERS:
        async def fail(item=name):
            order.append(item)
            raise ValueError(item)

        monkeypatch.setattr(module, name, fail)
    start = runtime.poll.start_owned

    async def fail_after_start(owner):
        await start(owner)
        raise ValueError("poll")

    monkeypatch.setattr(runtime.poll, "start_owned", fail_after_start)
    ctx = await setup.start_gateway_storage(_config())
    assert order == [name for _, name in LOADERS]
    assert runtime.poll._task is None
    _check_bindings(True, True, True)
    await setup.teardown_gateway_storage_repositories(ctx)
    assert await runtime.db.ensure_ready() is handler
    handler.disconnect.assert_not_awaited()


@pytest.mark.parametrize("mode", ["disabled", "external", "restarted"])
async def test_teardown_only_stops_its_original_poll(runtime, mode):
    poll = runtime.poll
    if mode == "disabled":
        poll._enabled = False
    if mode == "external":
        await poll.start()
    original = poll._task
    ctx = await setup.start_gateway_storage(_config())
    if mode == "restarted":
        await poll.stop()
        await poll.start()
        original = poll._task
    await setup.teardown_gateway_storage_repositories(ctx)
    assert poll._task is original
    assert original is None if mode == "disabled" else not original.done()


async def test_cancel_while_waiting_to_start_poll_does_not_take_over(runtime, monkeypatch):
    poll = runtime.poll
    await poll.start()
    original = poll._task
    entered = asyncio.Event()
    start = poll.start_owned

    async def signal(owner):
        entered.set()
        return await start(owner)

    monkeypatch.setattr(poll, "start_owned", signal)
    async with poll._lifecycle_lock:
        task = asyncio.create_task(setup.start_gateway_storage(_config()))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert poll._task is original and not original.done()
    _check_bindings()


async def test_cancellation_during_optional_poll_recovery_still_aborts_startup(runtime, monkeypatch):
    poll = runtime.poll
    start = poll.start_owned
    entered, draining, resume = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def poll_once():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            draining.set()
            await resume.wait()

    async def fail_after_start(owner):
        await start(owner)
        await entered.wait()
        raise RuntimeError("poll setup")

    monkeypatch.setattr(poll._syncer, "run_once", poll_once)
    monkeypatch.setattr(poll, "start_owned", fail_after_start)
    async with asyncio.timeout(5):
        task = asyncio.create_task(setup.start_gateway_storage(_config()))
        await draining.wait()
        task.cancel("cancel recovery")
        await asyncio.sleep(0)
        resume.set()
        with pytest.raises(asyncio.CancelledError, match="cancel recovery"):
            await task
    assert poll._task is None
    _check_bindings()
    runtime.handlers[0].disconnect.assert_awaited_once()


async def test_failed_task_creation_allows_restart_and_poll_drains_before_unpublish(runtime, monkeypatch):
    poll = runtime.poll
    create = Mock(side_effect=RuntimeError("task creation failed"))
    with monkeypatch.context() as patch:
        patch.setattr(scheduler, "asyncio", SimpleNamespace(create_task=create))
        with pytest.raises(RuntimeError, match="task creation failed"):
            await poll.start()
    assert create.call_args.args[0].cr_frame is None
    assert not poll._running
    entered = asyncio.Event()
    seen = []

    async def run_once():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            seen.append(access.get_persistent_store())

    monkeypatch.setattr(poll._syncer, "run_once", run_once)
    ctx = await setup.start_gateway_storage(_config())
    await asyncio.wait_for(entered.wait(), 5)
    task = poll._task
    store = await ctx.persistent()
    await setup.teardown_gateway_storage_repositories(ctx)
    assert task.done() and seen == [store]
    _check_bindings()


async def test_cancelled_stop_does_not_skip_unpublish_or_allow_takeover(runtime, monkeypatch):
    monkeypatch.setattr(lifecycle, "_active", None)
    ctx = await setup.start_gateway_storage(_config())
    monkeypatch.setattr(runtime.poll, "stop_owned", AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(StorageUnavailableError, match="restart"):
        await setup.teardown_gateway_storage_repositories(ctx)
    _check_bindings()
    runtime.handlers[0].disconnect.assert_awaited_once()
    with pytest.raises(StorageUnavailableError, match="restart"):
        await setup.start_gateway_storage(_config())
    await runtime.poll.stop()
    monkeypatch.setattr(lifecycle, "_active", None)


async def test_foreign_bindings_and_stale_teardown_survive_restart(runtime):
    sentinel = object()
    memory.set_memory_config_repository(sentinel)
    try:
        with pytest.raises(StorageUnavailableError):
            await setup.start_gateway_storage(_config())
        assert sessions.get_session_map_repository() is None
        assert memory.get_memory_config_repository() is sentinel
    finally:
        memory.clear_memory_config_repository()
    first = await setup.start_gateway_storage(_config())
    with pytest.raises(StorageUnavailableError):
        await setup.setup_session_map_repository(_config())
    memory.set_memory_config_repository(sentinel)
    try:
        await setup.teardown_gateway_storage_repositories(first)
        assert memory.get_memory_config_repository() is sentinel
    finally:
        memory.clear_memory_config_repository()
    second = await setup.start_gateway_storage(_config())
    store = await second.persistent()
    for stale in (first, None, object()):
        await setup.teardown_gateway_storage_repositories(stale)
        assert access.get_persistent_store() is store
        assert runtime.poll._running
        _check_bindings(True, True, True)
    await setup.teardown_gateway_storage_repositories(second)


async def test_supplement_undoes_only_delta_and_reuses_existing_bindings(runtime, monkeypatch):
    ctx = await setup.setup_session_map_repository(_config())
    session = sessions.get_session_map_repository()
    _check_bindings(session=True)
    write = memory.set_memory_config_repository

    def fail(value):
        write(value)
        if value is not None:
            raise ValueError("supplement")

    with monkeypatch.context() as patch:
        patch.setattr(memory, "set_memory_config_repository", fail)
        with pytest.raises(ValueError, match="supplement"):
            await setup.wire_enterprise_persistent_repositories_async(ctx, {})
    _check_bindings(session=True)
    runtime.handlers[0].disconnect.assert_not_awaited()
    await setup.wire_enterprise_persistent_repositories_async(ctx, {})
    repo = records.get_enterprise_record_repository("cron_job")
    setup.wire_enterprise_persistent_repositories(ctx, {})
    assert records.get_enterprise_record_repository("cron_job") is repo
    assert sessions.get_session_map_repository() is session
    _check_bindings(True, True, True)
    await setup.teardown_session_map_repository(ctx)
    _check_bindings()


async def test_standalone_wiring_borrows_the_store_and_does_not_close_ctx_on_error(runtime, monkeypatch):
    ctx = setup.create_gateway_storage_context({})
    store = await ctx.persistent()
    access.set_persistent_store(store)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(setup, "create_memory_config_repository", Mock(side_effect=ValueError("factory")))
            with pytest.raises(ValueError, match="factory"):
                await setup.wire_enterprise_persistent_repositories_async(ctx, {})
        runtime.handlers[0].disconnect.assert_not_awaited()
        await setup.wire_enterprise_persistent_repositories_async(ctx, {})
        await setup.teardown_gateway_storage_repositories(ctx)
        assert access.get_persistent_store() is store
        runtime.handlers[0].disconnect.assert_awaited_once()
    finally:
        access.clear_persistent_store()
        await ctx.shutdown()


async def test_teardown_waits_for_supplement_and_repeated_cancellation(runtime, monkeypatch):
    ctx = await setup.setup_session_map_repository(_config())
    entered, resume = asyncio.Event(), asyncio.Event()
    persistent = ctx.persistent

    async def pause():
        entered.set()
        await resume.wait()
        return await persistent()

    monkeypatch.setattr(ctx, "persistent", pause)
    async with asyncio.timeout(5):
        update = asyncio.create_task(setup.wire_enterprise_persistent_repositories_async(ctx, {}))
        await entered.wait()
        with pytest.raises(StorageUnavailableError):
            setup.wire_enterprise_persistent_repositories(ctx, {})
        first = asyncio.create_task(setup.teardown_session_map_repository(ctx))
        second = asyncio.create_task(setup.teardown_gateway_storage_repositories(ctx))
        await asyncio.sleep(0)
        for _ in range(2):
            first.cancel()
            await asyncio.sleep(0)
            assert not first.done() and not second.done()
        with pytest.raises(StorageUnavailableError):
            await setup.start_gateway_storage(_config())
        resume.set()
        await update
        with pytest.raises(asyncio.CancelledError):
            await first
        await second
    runtime.handlers[0].disconnect.assert_awaited_once()
    _check_bindings()


async def test_uncleared_binding_blocks_takeover_but_keeps_startup_error(runtime, monkeypatch):
    error = asyncio.CancelledError("original failure")
    write = memory.set_memory_config_repository

    def refuse_clear(value):
        if value is None:
            raise RuntimeError("cleanup")
        write(value)

    monkeypatch.setattr(lifecycle, "_active", None)
    monkeypatch.setattr(memory, "set_memory_config_repository", refuse_clear)
    monkeypatch.setattr(audit, "reload_audit_log_config_from_db", AsyncMock(side_effect=error))
    try:
        with pytest.raises(asyncio.CancelledError) as raised:
            await setup.start_gateway_storage(_config())
        assert raised.value is error
        assert sessions.get_session_map_repository() is None
        assert not records.list_injected_store_names()
        runtime.handlers[0].disconnect.assert_awaited_once()
        with pytest.raises(StorageUnavailableError, match="restart"):
            await setup.start_gateway_storage(_config())
    finally:
        write(None)


async def test_startup_error_wins_over_repeated_cancellation_and_shutdown_failure(runtime, monkeypatch):
    failure = ValueError("repository")
    closing, finish = asyncio.Event(), asyncio.Event()
    shutdown = setup.StorageContext.shutdown

    async def fail_shutdown(ctx):
        closing.set()
        await finish.wait()
        await shutdown(ctx)
        raise RuntimeError("shutdown")

    monkeypatch.setattr(setup.StorageContext, "shutdown", fail_shutdown)
    with monkeypatch.context() as patch:
        patch.setattr(setup, "create_memory_config_repository", Mock(side_effect=failure))
        async with asyncio.timeout(5):
            task = asyncio.create_task(setup.start_gateway_storage(_config()))
            await closing.wait()
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
            finish.set()
            with pytest.raises(ValueError) as raised:
                await task
            assert raised.value is failure
    runtime.handlers[0].disconnect.assert_awaited_once()
    _check_bindings()
    ctx = await setup.start_gateway_storage(_config())
    with pytest.raises(RuntimeError, match="shutdown"):
        await setup.teardown_gateway_storage_repositories(ctx)
    runtime.handlers[1].disconnect.assert_awaited_once()
    _check_bindings()
