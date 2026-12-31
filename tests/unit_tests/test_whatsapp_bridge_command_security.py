"""Security regression tests for WhatsApp bridge_command execution (no shell invocation)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agent_gateway.channel_manager.im_platforms.whatsapp.whatsapp_connect import (
    WhatsAppChannel,
    WhatsAppChannelConfig,
    parse_bridge_command,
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


def test_start_aborts_and_sets_failed_state_on_invalid_bridge_command(tmp_path):
    cfg = WhatsAppChannelConfig(
        enabled=True,
        auto_start_bridge=True,
        bridge_ws_url="ws://127.0.0.1:3001",
        bridge_command='node "unterminated',
        bridge_workdir=str(tmp_path),
    )
    ch = WhatsAppChannel(cfg, SimpleNamespace())

    asyncio.run(ch.start())
    meta = ch.get_metadata().extra
    assert meta["bridge_state"] == "bridge_start_failed"
    assert getattr(ch, "_connect_task") is None


def test_start_aborts_and_sets_failed_state_when_exec_raises(tmp_path):
    cfg = WhatsAppChannelConfig(
        enabled=True,
        auto_start_bridge=True,
        bridge_ws_url="ws://127.0.0.1:3001",
        bridge_command="node bridge.js",
        bridge_workdir=str(tmp_path),
    )
    ch = WhatsAppChannel(cfg, SimpleNamespace())
    mock_exec = AsyncMock(side_effect=FileNotFoundError("node not found"))

    async def _run():
        with patch("asyncio.create_subprocess_exec", mock_exec):
            await ch.start()

    asyncio.run(_run())
    meta = ch.get_metadata().extra
    assert meta["bridge_state"] == "bridge_start_failed"
    assert getattr(ch, "_connect_task") is None


def test_parse_bridge_command_windows_embedded_escaped_quotes_and_empty_args(monkeypatch):
    monkeypatch.setattr("os.name", "nt")
    cmd = (
        r'"C:\Program Files\nodejs\node.exe" bridge.js '
        r'--flag="a b" --msg="say \"hi\"" "" --trailing="path\\"'
    )
    assert parse_bridge_command(cmd) == [
        r"C:\Program Files\nodejs\node.exe",
        "bridge.js",
        "--flag=a b",
        '--msg=say "hi"',
        "",
        "--trailing=path\\",
    ]

    with pytest.raises(ValueError, match="closing quotation"):
        parse_bridge_command('node --flag="unterminated')


def test_parse_bridge_command_accepts_explicit_argv_list():
    argv = ["node", "bridge.js", "--flag=a b", ""]
    assert parse_bridge_command(argv) == argv
