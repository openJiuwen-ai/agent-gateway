# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.common.hooks_config import HookEvent, HookMatcher, HooksConfig
from agent_gateway.hooks import executor
from agent_gateway.hooks.executor import HookExecutor, HookOutcome
from agent_gateway.hooks.handler import GatewayHookHandler


@pytest.fixture
def child(monkeypatch):
    proc = Mock(spec=asyncio.subprocess.Process, returncode=None)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    return proc


@pytest.mark.asyncio
async def test_completed_command_keeps_output_and_needs_no_cleanup(child):
    child.returncode = 0
    child.communicate.return_value = (b'{"additionalContext":"ready"}', b"")

    (result,) = await HookExecutor().run_all([{"command": ["hook"]}], {})

    assert result.outcome == HookOutcome.SUCCESS
    assert result.additional_context == "ready"
    child.kill.assert_not_called()
    child.wait.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_during_command_reaps_child_and_propagates(child):
    started = asyncio.Event()

    async def communicate(input):
        started.set()
        await asyncio.Future()

    child.communicate.side_effect = communicate
    task = asyncio.create_task(HookExecutor().run_all([{"command": ["hook"]}], {}))
    await asyncio.wait_for(started.wait(), timeout=5)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    child.kill.assert_called_once_with()
    child.wait.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_command_timeout_reaps_child_and_returns_non_blocking_error(child):
    (result,) = await HookExecutor().run_all([{"command": ["hook"], "timeout": 0}], {})

    assert result.outcome == HookOutcome.NON_BLOCKING_ERROR
    assert result.error == "hook timeout after 0s"
    child.kill.assert_called_once_with()
    child.wait.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_cleanup_does_not_mask_communication_error_or_wait_forever(child, monkeypatch):
    child.communicate.side_effect = OSError("pipe closed")
    child.kill.side_effect = ProcessLookupError()
    waiting = asyncio.Event()
    child.wait.side_effect = waiting.wait
    monkeypatch.setattr(executor, "_PROCESS_EXIT_GRACE_SECONDS", 0.01)

    (result,) = await asyncio.wait_for(HookExecutor().run_all([{"command": ["hook"]}], {}), timeout=5)

    assert result.outcome == HookOutcome.NON_BLOCKING_ERROR
    assert result.error == "pipe closed"
    child.wait.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_cancel_stops_real_direct_child(monkeypatch):
    loop = asyncio.get_running_loop()
    started = loop.create_future()
    communicate = asyncio.subprocess.Process.communicate

    async def record_child(proc, **kwargs):
        started.set_result(proc)
        return await communicate(proc, **kwargs)

    monkeypatch.setattr(asyncio.subprocess.Process, "communicate", record_child)
    config = {"command": [sys.executable, "-c", "import time; time.sleep(30)"]}
    task = asyncio.create_task(HookExecutor().run_all([config], {}))
    proc = await asyncio.wait_for(started, timeout=5)
    try:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert proc.returncode is not None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


@pytest.mark.asyncio
async def test_gateway_hook_handler_dispatches_events_without_mutating_config():
    raw_hook: dict[str, object] = {"command": ["echo", "ok"]}
    custom_timeout_hook: dict[str, object] = {"command": ["echo", "slow"], "timeout": 25}
    config = HooksConfig(
        events={
            HookEvent.SESSION_START.value: [
                HookMatcher(matcher="startup", hooks=[raw_hook])
            ],
            HookEvent.USER_PROMPT_SUBMIT.value: [
                HookMatcher(matcher="*", hooks=[custom_timeout_hook])
            ],
            HookEvent.SESSION_END.value: [
                HookMatcher(matcher="clear", hooks=[raw_hook])
            ],
            HookEvent.NOTIFICATION.value: [
                HookMatcher(matcher="alert", hooks=[raw_hook])
            ],
        }
    )
    handler = GatewayHookHandler(config)
    handler._executor.run_all = AsyncMock(return_value=[])

    await handler.on_session_start("s1", source="startup")
    await handler.on_session_start("s1", source="startup")
    await handler.on_user_prompt_submit("s1", prompt="hi")
    await handler.on_notification("alert", "disk full", session_id="s1")
    await handler.on_session_end("s1", reason="clear")
    await handler.on_session_start("s1", source="startup")

    assert "timeout" not in raw_hook
    calls = handler._executor.run_all.await_args_list
    assert len(calls) == 5
    assert calls[0].args[0] == [{"command": ["echo", "ok"], "timeout": 10}]
    assert calls[0].kwargs["hook_input"]["event"] == "SessionStart"
    assert calls[1].args[0] == [{"command": ["echo", "slow"], "timeout": 25}]
    assert calls[1].kwargs["hook_input"]["event"] == "UserPromptSubmit"
    assert calls[2].kwargs["hook_input"] == {
        "event": "Notification",
        "notification_type": "alert",
        "message": "disk full",
        "session_id": "s1",
    }
    assert calls[3].kwargs["hook_input"]["event"] == "SessionEnd"
    assert calls[4].kwargs["hook_input"]["event"] == "SessionStart"


@pytest.mark.asyncio
async def test_string_command_rejected_by_default(child):
    (result,) = await HookExecutor().run_all([{"command": "echo hi"}], {})

    assert result.outcome == HookOutcome.NON_BLOCKING_ERROR
    assert "HOOKS_ALLOW_SHELL" in result.error
    child.communicate.assert_not_called()


@pytest.mark.asyncio
async def test_string_command_runs_with_shell_when_enabled(child, monkeypatch):
    monkeypatch.setenv("HOOKS_ALLOW_SHELL", "1")
    child.returncode = 0
    child.communicate.return_value = (b"", b"")

    (result,) = await HookExecutor().run_all([{"command": "echo hi", "shell": "/bin/sh"}], {})

    assert result.outcome == HookOutcome.SUCCESS
    args = asyncio.create_subprocess_exec.await_args.args
    assert args == ("/bin/sh", "-c", "echo hi")


@pytest.mark.asyncio
async def test_invalid_command_type_rejected_with_type_error(child):
    (result,) = await HookExecutor().run_all([{"command": 123}], {})

    assert result.outcome == HookOutcome.NON_BLOCKING_ERROR
    assert "unsupported hook command type" in result.error
    child.communicate.assert_not_called()


@pytest.mark.asyncio
async def test_allowed_executables_filter_applies_to_argv(child, monkeypatch):
    monkeypatch.setenv("HOOKS_ALLOWED_EXECUTABLES", "hook")
    child.returncode = 0
    child.communicate.return_value = (b"", b"")

    (ok_result,) = await HookExecutor().run_all([{"command": ["hook"]}], {})
    (blocked_result,) = await HookExecutor().run_all([{"command": ["/bin/bash", "-c", "id"]}], {})

    assert ok_result.outcome == HookOutcome.SUCCESS
    assert blocked_result.outcome == HookOutcome.NON_BLOCKING_ERROR
    assert "not allowed" in blocked_result.error
