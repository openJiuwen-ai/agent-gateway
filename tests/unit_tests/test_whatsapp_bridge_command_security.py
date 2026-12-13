"""Security regression tests for WhatsApp bridge_command execution (no shell invocation)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agent_gateway.channel_manager.im_platforms.whatsapp.whatsapp_connect import (
    WhatsAppChannel,
    WhatsAppChannelConfig,
)


def test_start_bridge_process_uses_subprocess_exec_not_shell(tmp_path):
    cfg = WhatsAppChannelConfig(
        enabled=True,
        auto_start_bridge=True,
        bridge_command="node bridge.js --port 3001",
        bridge_workdir=str(tmp_path),
    )
    ch = WhatsAppChannel(cfg, SimpleNamespace())

    fake_proc = SimpleNamespace(pid=4242, returncode=None)
    mock_exec = AsyncMock(return_value=fake_proc)
    mock_shell = AsyncMock(side_effect=AssertionError("create_subprocess_shell must not be used"))

    async def _run():
        with (
            patch("asyncio.create_subprocess_exec", mock_exec),
            patch("asyncio.create_subprocess_shell", mock_shell),
        ):
            await ch._start_bridge_process()

    asyncio.run(_run())
    mock_shell.assert_not_called()
    mock_exec.assert_awaited_once()
    call_args = mock_exec.await_args.args
    assert call_args == ("node", "bridge.js", "--port", "3001")
    assert ch._bridge_process is fake_proc


def test_start_bridge_process_strips_quotes_on_windows_paths(tmp_path, monkeypatch):
    monkeypatch.setattr("os.name", "nt")
    cfg = WhatsAppChannelConfig(
        enabled=True,
        auto_start_bridge=True,
        bridge_command='"C:\\Program Files\\nodejs\\node.exe" "C:\\app\\bridge.js" --port 3001',
        bridge_workdir=str(tmp_path),
    )
    ch = WhatsAppChannel(cfg, SimpleNamespace())
    fake_proc = SimpleNamespace(pid=4243, returncode=None)
    mock_exec = AsyncMock(return_value=fake_proc)

    async def _run():
        with patch("asyncio.create_subprocess_exec", mock_exec):
            await ch._start_bridge_process()

    asyncio.run(_run())
    assert mock_exec.await_args.args == (
        "C:\\Program Files\\nodejs\\node.exe",
        "C:\\app\\bridge.js",
        "--port",
        "3001",
    )
