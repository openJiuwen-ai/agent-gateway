"""Regression coverage for atomic channel configuration updates."""

from __future__ import annotations

import asyncio

import pytest

from agent_gateway.channel_manager.channel_manager import ChannelManager


class _MessageHandler:
    pass


async def test_set_conf_restores_last_working_config_when_callback_fails() -> None:
    async def reject_bad_config(config: dict) -> None:
        if config.get("bad"):
            raise RuntimeError("optional channel unavailable")

    manager = ChannelManager(
        _MessageHandler(),
        config={"working": {"enabled": True}},
        on_config_updated=reject_bad_config,
    )

    with pytest.raises(RuntimeError, match="optional channel unavailable"):
        await manager.set_conf("bad", {"enabled": True})

    assert manager.get_conf("working") == {"enabled": True}
    assert manager.get_conf("bad") == {}
    # The failed write is still observable to a background retry.  Otherwise a
    # user disabling the channel while that retry sleeps is indistinguishable
    # from the retry's own rollback-to-empty state.
    assert manager.get_conf_revision("bad") == 1


async def test_set_config_restores_last_working_snapshot_when_callback_fails() -> None:
    async def reject_new_config(config: dict) -> None:
        if "bad" in config:
            raise RuntimeError("optional channel unavailable")

    manager = ChannelManager(
        _MessageHandler(),
        config={"working": {"enabled": True}},
        on_config_updated=reject_new_config,
    )

    with pytest.raises(RuntimeError, match="optional channel unavailable"):
        await manager.set_config({"bad": {"enabled": True}})

    assert manager.get_conf("working") == {"enabled": True}
    assert manager.get_conf("bad") == {}
    assert manager.get_conf_revision("bad") == 1


async def test_config_revision_changes_when_a_user_disables_a_channel() -> None:
    manager = ChannelManager(_MessageHandler(), config={"telegram": {"enabled": True}})

    initial_revision = manager.get_conf_revision("telegram")
    await manager.set_conf("telegram", {})

    assert manager.get_conf("telegram") == {}
    assert manager.get_conf_revision("telegram") == initial_revision + 1


async def test_commit_conf_snapshot_bumps_revisions_without_callback() -> None:
    calls = []

    async def on_updated(conf: dict) -> None:
        calls.append(conf)

    manager = ChannelManager(
        _MessageHandler(),
        config={"working": {"enabled": True}},
        on_config_updated=on_updated,
    )
    revisions = manager.commit_conf_snapshot({"telegram": {"enabled": False}})
    assert revisions == {"telegram": 1}
    assert manager.get_conf("telegram") == {"enabled": False}
    assert manager.get_conf("working") == {"enabled": True}
    assert manager.get_conf_revision("telegram") == 1
    assert calls == []


@pytest.mark.parametrize("newer", ["save", "snapshot", "remove", "cancel"])
async def test_failed_save_cannot_revert_a_later_write(newer: str) -> None:
    manager = ChannelManager(_MessageHandler(), config={"chat": {"original": True}})

    async def apply(config):
        if not config.get("chat", {}).get("bad"):
            if newer == "cancel":
                raise asyncio.CancelledError
            return
        if newer == "snapshot":
            assert manager.commit_conf_snapshot({"chat": {}}) == {"chat": 2}
        elif newer == "remove":
            await manager.set_config({})
        elif newer == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await manager.set_conf("chat", {})
        else:
            await manager.set_conf("chat", {})
        raise ValueError("earlier save failed")

    manager.set_config_callback(apply)
    with pytest.raises(ValueError, match="earlier save failed"):
        await manager.set_conf("chat", {"bad": True})

    assert manager.get_conf_section("chat") == (None if newer == "remove" else {})
    assert manager.get_conf_revision("chat") == 2
    assert manager.pop_channel_restart_pending() == {"chat"}


@pytest.mark.parametrize("first_to_fail", [0, 1])
async def test_overlapping_failures_never_restore_a_rejected_value(first_to_fail: int) -> None:
    started = [asyncio.Event(), asyncio.Event()]
    release = [asyncio.Event(), asyncio.Event()]

    async def reject(config):
        index = config["chat"]["attempt"]
        started[index].set()
        await release[index].wait()
        raise ValueError(str(index))

    manager = ChannelManager(_MessageHandler(), config={"chat": {}}, on_config_updated=reject)
    tasks = []
    try:
        for index in range(2):
            tasks.append(asyncio.create_task(manager.set_conf("chat", {"attempt": index})))
            await asyncio.wait_for(started[index].wait(), timeout=2)
        for index in (first_to_fail, 1 - first_to_fail):
            release[index].set()
            with pytest.raises(ValueError, match=str(index)):
                await tasks[index]
            if index == first_to_fail:
                assert manager.get_conf_section("chat") == {"attempt": 1 - index}
        assert manager.get_conf_section("chat") == {}
        assert manager.get_conf_revision("chat") == 2
    finally:
        for event in release:
            event.set()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_failed_replacement_preserves_newer_sections_and_restores_omissions() -> None:
    manager = ChannelManager(_MessageHandler(), config={"removed": {}, "chat": {"old": True}})

    async def apply(config):
        if "chat" not in config:
            await manager.set_conf("chat", {"new": True})
            manager.commit_conf_snapshot({"initial": {"enabled": False}})
            raise ValueError("replacement failed")

    manager.set_config_callback(apply)
    with pytest.raises(ValueError, match="replacement failed"):
        await manager.set_config({"unavailable": {}})
    assert manager.get_conf_section("removed") == {}
    assert manager.get_conf_section("chat") == {"new": True}
    assert manager.get_conf_section("initial") == {"enabled": False}
    assert manager.get_conf_section("unavailable") is None
    assert manager.get_conf_revision("chat") == 2
    assert manager.get_conf_revision("removed") == 1


async def test_second_replacement_confirms_a_pending_removal_without_extra_revision() -> None:
    manager = ChannelManager(_MessageHandler(), config={"chat": {}})

    async def apply(config):
        if "bad" in config:
            await manager.set_config({})
            raise ValueError("replacement failed")

    manager.set_config_callback(apply)
    with pytest.raises(ValueError, match="replacement failed"):
        await manager.set_config({"bad": {}})
    assert manager.get_conf_section("chat") is None
    assert manager.get_conf_revision("chat") == 1


async def test_equal_before_values_do_not_make_writes_interchangeable() -> None:
    manager = ChannelManager(_MessageHandler(), config={"chat": {}})

    async def apply(config):
        if config["chat"]:
            raise ValueError("invalid")
        with pytest.raises(ValueError, match="invalid"):
            await manager.set_conf("chat", {"bad": True})
        assert manager.get_conf_section("chat") == {}

    manager.set_config_callback(apply)
    await manager.set_conf("chat", {})
    assert manager.get_conf_section("chat") == {}
    assert manager.get_conf_revision("chat") == 2
