# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Ownership of a pending WeLink reader login while CLI operations are in flight."""

from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from subprocess import TimeoutExpired
from threading import Event, current_thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_gateway.channel_manager.im_platforms.welink import welink_login
from agent_gateway.channel_manager.im_platforms.welink.welink_cli import WelinkCliResult


def _status(account=""):
    text = f"authenticated\nUID: {account}" if account else "not authenticated"
    return WelinkCliResult(returncode=0, stdout=text, stderr="")


def _process():
    process = Mock(stdout=None)
    process.poll.return_value = None
    return process


@pytest.fixture
def login(tmp_path, monkeypatch):
    manager = welink_login.WelinkLoginManager()
    cli = Mock()
    cli.auth_status.return_value = _status()
    popen = Mock(side_effect=lambda *args, **kwargs: _process())
    monkeypatch.setattr(welink_login, "WelinkCli", Mock(return_value=cli))
    monkeypatch.setattr(welink_login, "subprocess", SimpleNamespace(
        Popen=popen, PIPE=-1, STDOUT=-2, TimeoutExpired=TimeoutExpired,
    ))

    def start(account):
        return manager.start(
            agent_id="mate", account=account, credential_dir=tmp_path / account,
            cli_path="welink-cli", env_name="pro",
        )

    return SimpleNamespace(start=start, manager=manager, cli=cli, popen=popen)


@pytest.mark.parametrize("fails", [False, True])
def test_switch_during_launch_discards_the_late_process_or_error(login, fails):
    launching, release = Event(), Event()
    late = _process()

    def spawn(*args, **kwargs):
        if not launching.is_set():
            launching.set()
            assert release.wait(5)
            if fails:
                raise OSError("launch failed")
            return late
        return _process()

    login.popen.side_effect = spawn
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(login.start, "first")
        try:
            assert launching.wait(5)
            second = login.start("second")
        finally:
            release.set()
        first = pending.result(5)
    assert first.snapshot()["status"] == "cancelled"
    assert not first.error
    assert second.status == "pending"
    assert login.start("SECOND") is second
    if not fails:
        late.terminate.assert_called_once()
        late.wait.assert_called_once()


def test_switch_during_logout_keeps_cancellation_even_when_logout_fails(login):
    logging_out, release = Event(), Event()

    def logout(*args, **kwargs):
        logging_out.set()
        assert release.wait(5)
        return WelinkCliResult(returncode=1, stdout="", stderr="")

    login.cli.auth_status.side_effect = [_status("previous"), _status()]
    login.cli.run.side_effect = logout
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(login.start, "first")
        try:
            assert logging_out.wait(5)
            second = login.start("second")
        finally:
            release.set()
        first = pending.result(5)
    assert first.snapshot()["status"] == "cancelled"
    assert not first.error
    assert second.status == "pending"
    login.popen.assert_called_once()


def test_reader_start_failure_reaps_even_a_slow_child(login, monkeypatch):
    child = _process()
    child.stdout = StringIO("")
    child.wait.side_effect = [TimeoutExpired("login", 2), 1]
    login.popen.side_effect = [child]
    thread = Mock()
    thread.start.side_effect = RuntimeError("no thread available")
    monkeypatch.setattr(welink_login, "threading", SimpleNamespace(Thread=Mock(return_value=thread)))
    result = login.start("reader").snapshot()
    assert result["status"] == "failed"
    assert result["error"]
    child.terminate.assert_called_once()
    child.kill.assert_called_once()
    assert child.wait.call_count == 2
    assert child.stdout.closed


def test_reader_discards_late_output_but_still_reaps_cancelled_child(login):
    reading, release = Event(), Event()
    readers = []

    def output():
        readers.append(current_thread())
        reading.set()
        assert release.wait(5)
        yield "https://login.example/late\n"

    child = _process()
    child.stdout = output()
    child.wait.return_value = 1
    login.popen.side_effect = [child, _process()]
    first = login.start("first")
    try:
        assert reading.wait(5)
        second = login.start("second")
    finally:
        release.set()
    readers[0].join(5)
    assert not readers[0].is_alive()
    child.terminate.assert_called_once()
    child.wait.assert_called_once()
    result = first.snapshot()
    assert result["status"] == "cancelled"
    assert result["qr_url"] == result["output"] == ""
    assert second.status == "pending"
    assert login.cli.auth_status.call_count == 2


def test_switched_login_does_not_log_out_after_a_late_preflight(login):
    checking, release = Event(), Event()

    def probe():
        if not checking.is_set():
            checking.set()
            assert release.wait(5)
            return _status("previous")
        return _status()

    login.cli.auth_status.side_effect = probe
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(login.start, "first")
        try:
            assert checking.wait(5)
            second = login.start("second")
        finally:
            release.set()
        first = pending.result(5)
    assert first.snapshot()["status"] == "cancelled"
    assert second.snapshot()["status"] == "pending"
    login.cli.run.assert_not_called()
    login.popen.assert_called_once()


def test_success_cannot_be_rejected_by_an_earlier_status_query(login):
    session = login.start("reader")
    checking, release = Event(), Event()

    def probe():
        if not checking.is_set():
            checking.set()
            assert release.wait(5)
            return _status("other")
        return _status("reader")

    login.cli.auth_status.side_effect = probe
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(login.manager.refresh, session, "welink-cli", "pro")
        try:
            assert checking.wait(5)
            accepted = login.manager.refresh(session, "welink-cli", "pro")
            assert accepted["status"] == "success"
        finally:
            release.set()
        assert pending.result(5) == accepted


def test_refresh_from_an_expired_qr_cannot_finish_its_replacement(login):
    reading, expire, checking, release = (Event() for _ in range(4))
    initial, retry = _process(), _process()
    initial.stdout = StringIO("https://login.example/expired\nWaiting for scan...\n")
    readers = []

    def wait():
        readers.append(current_thread())
        reading.set()
        assert expire.wait(5)
        return 1

    def probe():
        if not checking.is_set():
            checking.set()
            assert release.wait(5)
            return _status("reader")
        return _status()

    initial.wait.side_effect = wait
    login.popen.side_effect = [initial, retry]
    session = login.start("reader")
    try:
        assert reading.wait(5)
        assert session.snapshot()["qr_url"] == "https://login.example/expired"
        login.cli.auth_status.side_effect = probe
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(login.manager.refresh, session, "welink-cli", "pro")
            try:
                assert checking.wait(5)
                expire.set()
                readers[0].join(5)
                assert not readers[0].is_alive()
                assert login.popen.call_count == 2
            finally:
                release.set()
            assert pending.result(5)["status"] == "pending"
    finally:
        expire.set()
    retry.terminate.assert_not_called()
    assert session.restarts == 1
    refreshed = login.manager.refresh(session, "welink-cli", "pro")
    assert refreshed["qr_url"] == refreshed["output"] == ""
    login.cli.auth_status.side_effect = None
    login.cli.auth_status.return_value = _status("reader")
    assert login.manager.refresh(session, "welink-cli", "pro")["status"] == "success"
    retry.terminate.assert_called_once()
