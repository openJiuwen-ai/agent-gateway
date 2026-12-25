# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""群内进度提示：共享状态机（GroupProgressTracker）与飞书 / 企微渠道接线。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
    FeishuConfig,
)
from agent_gateway.channel_manager.im_platforms.group_progress import GroupProgressTracker
from agent_gateway.channel_manager.im_platforms.wecom.wecom_connect import (
    WecomChannel,
    WecomConfig,
)

FEISHU_LOGGER = "agent_gateway.channel_manager.im_platforms.feishu.feishu_connect"
WECOM_LOGGER = "agent_gateway.channel_manager.im_platforms.wecom.wecom_connect"


async def _settle() -> None:
    """让延迟为 0 的提示任务跑完。"""
    await asyncio.sleep(0.02)


def _status_message(request_id: Any, metadata: dict[str, Any]) -> Message:
    return Message(
        id=request_id,
        type="event",
        channel_id="im",
        session_id="im_session",
        params={},
        timestamp=0.0,
        ok=True,
        payload={},
        metadata=metadata,
    )


# --------------------------------------------------------------------------- #
# 共享状态机
# --------------------------------------------------------------------------- #

def _tracker(
    *,
    delay: float = 0.0,
    chat_id_key: str = "chat_id",
    should_send: Any = None,
    hint_text: str = "hint",
    send_result: bool = True,
    send_error: Exception | None = None,
    log_tag: str = "[TestChannel]",
    logger_name: str = "test.group_progress",
) -> tuple[GroupProgressTracker, list[tuple[str, str, str]]]:
    calls: list[tuple[str, str, str]] = []

    async def _send(chat_id: str, text: str, request_id: str) -> bool:
        calls.append((chat_id, text, request_id))
        if send_error is not None:
            raise send_error
        return send_result

    tracker = GroupProgressTracker(
        chat_id_key=chat_id_key,
        task_name_prefix="test-progress",
        log_tag=log_tag,
        logger=logging.getLogger(logger_name),
        delay_seconds=delay,
        should_send=should_send or (lambda metadata: True),
        build_hint_text=lambda metadata: hint_text,
        send_hint=_send,
    )
    return tracker, calls


async def test_schedule_sends_once_and_marks_request() -> None:
    tracker, calls = _tracker()

    tracker.schedule("r1", {"chat_id": "c1"})
    assert tracker._pending_tasks["r1"].get_name() == "test-progress-r1"
    await _settle()

    assert calls == [("c1", "hint", "r1")]
    assert tracker._sent_requests == {"r1"}
    assert tracker._pending_tasks == {}


async def test_schedule_skips_duplicate_pending_and_sent_requests() -> None:
    tracker, calls = _tracker(delay=30.0)

    tracker.schedule("r1", {"chat_id": "c1"})
    first = tracker._pending_tasks["r1"]
    tracker.schedule("r1", {"chat_id": "c1"})
    assert tracker._pending_tasks["r1"] is first

    tracker.schedule("", {"chat_id": "c1"})
    tracker._sent_requests.add("r2")
    tracker.schedule("r2", {"chat_id": "c1"})
    assert set(tracker._pending_tasks) == {"r1"}

    tracker.cancel_all()
    assert calls == []


async def test_schedule_skips_when_hint_does_not_apply() -> None:
    tracker, calls = _tracker(should_send=lambda metadata: False)

    tracker.schedule("r1", {"chat_id": "c1"})
    await _settle()

    assert tracker._pending_tasks == {}
    assert calls == []


async def test_clear_cancels_pending_task_and_forgets_sent_marker() -> None:
    tracker, calls = _tracker(delay=30.0)

    tracker.schedule("r1", {"chat_id": "c1"})
    task = tracker._pending_tasks["r1"]
    tracker.clear("r1")

    assert tracker._pending_tasks == {}
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()
    assert calls == []

    tracker._sent_requests.add("r1")
    tracker.clear("r1")
    assert tracker._sent_requests == set()


async def test_send_failure_logs_warning_and_keeps_request_unsent(caplog) -> None:
    tracker, calls = _tracker(send_error=RuntimeError("boom"), log_tag="[BoomChannel]")

    with caplog.at_level(logging.WARNING):
        tracker.schedule("r1", {"chat_id": "c1"})
        await _settle()

    assert calls == [("c1", "hint", "r1")]
    assert tracker._sent_requests == set()
    assert tracker._pending_tasks == {}
    assert [record.getMessage() for record in caplog.records] == [
        "[BoomChannel] 群进度提示发送失败: boom"
    ]


async def test_send_returning_false_keeps_request_unsent(caplog) -> None:
    tracker, calls = _tracker(send_result=False)

    with caplog.at_level(logging.INFO):
        tracker.schedule("r1", {"chat_id": "c1"})
        await _settle()

    assert calls == [("c1", "hint", "r1")]
    assert tracker._sent_requests == set()
    assert caplog.records == []


async def test_hint_that_stops_applying_before_send_is_dropped() -> None:
    answers = iter([True, False])
    tracker, calls = _tracker(should_send=lambda metadata: next(answers))

    tracker.schedule("r1", {"chat_id": "c1"})
    await _settle()

    assert calls == []
    assert tracker._sent_requests == set()
    assert tracker._pending_tasks == {}


async def test_empty_chat_id_or_hint_text_skips_send() -> None:
    tracker, calls = _tracker(chat_id_key="chat_id")
    tracker.schedule("r1", {"chat_id": "   "})
    await _settle()
    assert calls == []

    tracker, calls = _tracker(hint_text="")
    tracker.schedule("r1", {"chat_id": "c1"})
    await _settle()
    assert calls == []


async def test_stale_task_never_sends_and_keeps_current_task() -> None:
    tracker, calls = _tracker()
    foreign = asyncio.create_task(asyncio.sleep(60))
    tracker._pending_tasks["r1"] = foreign

    await tracker._send_after_delay("r1", {"chat_id": "c1"})

    assert calls == []
    assert tracker._pending_tasks["r1"] is foreign
    foreign.cancel()
    with pytest.raises(asyncio.CancelledError):
        await foreign


async def test_handle_processing_status_schedules_then_clears() -> None:
    tracker, calls = _tracker(delay=30.0)

    await tracker.handle_processing_status("r1", {"chat_id": "c1"}, {"is_processing": True})
    task = tracker._pending_tasks["r1"]
    await tracker.handle_processing_status("r1", {"chat_id": "c1"}, {"is_processing": False})

    assert tracker._pending_tasks == {}
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == []


@pytest.mark.parametrize("payload", [{}, {"is_processing": None}, {"is_processing": 0}])
async def test_handle_processing_status_without_processing_only_clears(payload) -> None:
    tracker, calls = _tracker()
    tracker._sent_requests.add("r1")

    await tracker.handle_processing_status("r1", {"chat_id": "c1"}, payload)
    await _settle()

    assert tracker._sent_requests == set()
    assert calls == []


async def test_handle_processing_status_ignores_empty_request_and_non_group() -> None:
    tracker, calls = _tracker()

    await tracker.handle_processing_status("", {"chat_id": "c1"}, {"is_processing": True})
    await _settle()
    assert tracker._pending_tasks == {}

    gated, gated_calls = _tracker(should_send=lambda metadata: False)
    await gated.handle_processing_status("r1", {"chat_id": "c1"}, {"is_processing": True})
    await _settle()
    assert gated._pending_tasks == {}
    assert gated_calls == []


async def test_cancel_all_cancels_pending_and_clears_state() -> None:
    tracker, calls = _tracker(delay=30.0)
    tracker.schedule("r1", {"chat_id": "c1"})
    tracker.schedule("r2", {"chat_id": "c1"})
    tracker._sent_requests.add("r3")
    tasks = list(tracker._pending_tasks.values())

    tracker.cancel_all()

    assert tracker._pending_tasks == {}
    assert tracker._sent_requests == set()
    for task in tasks:
        with pytest.raises(asyncio.CancelledError):
            await task
    assert calls == []


# --------------------------------------------------------------------------- #
# 飞书接线
# --------------------------------------------------------------------------- #

def _feishu_channel(monkeypatch, *, delay: float = 0.0) -> FeishuChannel:
    monkeypatch.setattr(FeishuChannel, "_GROUP_PROGRESS_HINT_DELAY_SECONDS", delay)
    channel = FeishuChannel(
        FeishuConfig(enabled=True, app_id="cli_test", app_secret="secret"),
        MagicMock(spec=RobotMessageRouter),
    )
    channel._build_card_content = lambda text: f"card::{text}"  # type: ignore[method-assign]
    channel._send_feishu_message = AsyncMock()  # type: ignore[method-assign]
    return channel


@pytest.mark.parametrize(
    "metadata, expected_index",
    [
        ({"chat_type": "group", "feishu_chat_id": "oc"}, 0),
        ({"chat_type": "group", "feishu_chat_id": "oc", "reply_scope": " DM "}, 1),
        ({"chat_type": "group", "feishu_chat_id": "oc", "merged_count": 2}, 2),
        ({"chat_type": "group", "feishu_chat_id": "oc", "merged_count": "x"}, 0),
        ({"chat_type": "group", "feishu_chat_id": "oc", "merged_count": None}, 0),
    ],
)
def test_feishu_hint_text_selection(monkeypatch, metadata, expected_index) -> None:
    channel = _feishu_channel(monkeypatch)

    assert (
        channel._build_group_progress_hint_text(metadata)
        == FeishuChannel._GROUP_PROGRESS_HINT_TEXTS[expected_index]
    )


async def test_feishu_sends_progress_card_once_and_logs_with_channel_logger(
    monkeypatch, caplog
) -> None:
    channel = _feishu_channel(monkeypatch)
    metadata = {"chat_type": "group", "feishu_chat_id": " oc_chat "}

    with caplog.at_level(logging.INFO):
        await channel._handle_processing_status_event(
            _status_message(" r1 ", metadata), metadata, {"is_processing": True}
        )
        await _settle()
        await channel._handle_processing_status_event(
            _status_message("r1", metadata), metadata, {"is_processing": True}
        )
        await _settle()

    hint = FeishuChannel._GROUP_PROGRESS_HINT_TEXTS[0]
    channel._send_feishu_message.assert_awaited_once_with(
        "oc_chat", "chat_id", f"card::{hint}", "group_progress:r1"
    )
    assert [
        (record.name, record.levelno, record.getMessage())
        for record in caplog.records
    ] == [
        (
            FEISHU_LOGGER,
            logging.INFO,
            f"[FeishuChannel] 群进度提示已发送: request_id=r1 chat_id=oc_chat text={hint}",
        )
    ]


async def test_feishu_send_failure_warns_and_keeps_request_retryable(monkeypatch, caplog) -> None:
    channel = _feishu_channel(monkeypatch)
    channel._send_feishu_message = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
    metadata = {"chat_type": "group", "feishu_chat_id": "oc_chat"}

    with caplog.at_level(logging.WARNING):
        await channel._handle_processing_status_event(
            _status_message("r1", metadata), metadata, {"is_processing": True}
        )
        await _settle()

    assert [
        (record.name, record.getMessage()) for record in caplog.records
    ] == [(FEISHU_LOGGER, "[FeishuChannel] 群进度提示发送失败: boom")]

    # 失败不算已发送：同一请求再次进入处理中时仍会重新安排。
    channel._send_feishu_message = AsyncMock()  # type: ignore[method-assign]
    await channel._handle_processing_status_event(
        _status_message("r1", metadata), metadata, {"is_processing": True}
    )
    await _settle()
    channel._send_feishu_message.assert_awaited_once()


@pytest.mark.parametrize(
    "metadata",
    [
        {"chat_type": "p2p", "feishu_chat_id": "oc_chat"},
        {"chat_type": "group", "feishu_chat_id": "  "},
        {"chat_type": "group"},
    ],
)
async def test_feishu_never_schedules_outside_group_chats(monkeypatch, metadata) -> None:
    channel = _feishu_channel(monkeypatch)

    await channel._handle_processing_status_event(
        _status_message("r1", metadata), metadata, {"is_processing": True}
    )
    await _settle()

    channel._send_feishu_message.assert_not_awaited()


async def test_feishu_terminal_status_cancels_pending_hint(monkeypatch) -> None:
    channel = _feishu_channel(monkeypatch, delay=30.0)
    metadata = {"chat_type": "group", "feishu_chat_id": "oc_chat"}

    await channel._handle_processing_status_event(
        _status_message("r1", metadata), metadata, {"is_processing": True}
    )
    task = channel._group_progress._pending_tasks["r1"]
    await channel._handle_processing_status_event(
        _status_message("r1", metadata), metadata, {"is_processing": False}
    )

    assert channel._group_progress._pending_tasks == {}
    with pytest.raises(asyncio.CancelledError):
        await task
    channel._send_feishu_message.assert_not_awaited()


# --------------------------------------------------------------------------- #
# 企微接线
# --------------------------------------------------------------------------- #

def _wecom_channel(
    monkeypatch,
    *,
    delay: float = 0.0,
    digital_avatar: bool = True,
    connected: bool = True,
) -> WecomChannel:
    monkeypatch.setattr(WecomChannel, "_GROUP_PROGRESS_HINT_DELAY_SECONDS", delay)
    channel = WecomChannel(
        WecomConfig(
            enabled=True,
            bot_id="bot",
            secret="secret",
            group_digital_avatar=digital_avatar,
        ),
        MagicMock(spec=RobotMessageRouter),
    )
    if connected:
        ws_client = MagicMock()
        ws_client.is_connected = True
        ws_client.send_message = AsyncMock()
        channel._ws_client = ws_client
    return channel


@pytest.mark.parametrize(
    "metadata, expected_index",
    [
        ({"chat_type": "group", "wecom_chat_id": "wc"}, 0),
        ({"chat_type": "group", "wecom_chat_id": "wc", "reply_scope": "dm"}, 0),
        ({"chat_type": "group", "wecom_chat_id": "wc", "reply_candidate_wecom_user_id": "u1"}, 0),
        ({"chat_type": "group", "wecom_chat_id": "wc", "merged_count": 3}, 1),
        ({"chat_type": "group", "wecom_chat_id": "wc", "merged_count": "x"}, 0),
    ],
)
def test_wecom_hint_text_selection(monkeypatch, metadata, expected_index) -> None:
    channel = _wecom_channel(monkeypatch)

    assert (
        channel._build_group_progress_hint_text(metadata)
        == WecomChannel._GROUP_PROGRESS_HINT_TEXTS[expected_index]
    )


async def test_wecom_sends_markdown_hint_and_logs_with_channel_logger(
    monkeypatch, caplog
) -> None:
    channel = _wecom_channel(monkeypatch)
    metadata = {"chat_type": "group", "wecom_chat_id": " wc_chat "}

    with caplog.at_level(logging.INFO):
        await channel._handle_processing_status_event(
            _status_message("r1", metadata), metadata, {"is_processing": True}
        )
        await _settle()

    hint = WecomChannel._GROUP_PROGRESS_HINT_TEXTS[0]
    channel._ws_client.send_message.assert_awaited_once_with(
        "wc_chat", {"msgtype": "markdown", "markdown": {"content": hint}}
    )
    assert [
        (record.name, record.levelno, record.getMessage())
        for record in caplog.records
    ] == [
        (
            WECOM_LOGGER,
            logging.INFO,
            f"[WecomChannel] 群进度提示已发送: request_id=r1 chat_id=wc_chat text={hint}",
        )
    ]


async def test_wecom_requires_digital_avatar(monkeypatch) -> None:
    channel = _wecom_channel(monkeypatch, digital_avatar=False)
    metadata = {"chat_type": "group", "wecom_chat_id": "wc_chat"}

    await channel._handle_processing_status_event(
        _status_message("r1", metadata), metadata, {"is_processing": True}
    )
    await _settle()

    channel._ws_client.send_message.assert_not_awaited()


async def test_wecom_disconnected_client_keeps_request_retryable(monkeypatch) -> None:
    channel = _wecom_channel(monkeypatch, connected=False)
    metadata = {"chat_type": "group", "wecom_chat_id": "wc_chat"}

    await channel._handle_processing_status_event(
        _status_message("r1", metadata), metadata, {"is_processing": True}
    )
    await _settle()
    assert channel._group_progress._pending_tasks == {}
    assert channel._group_progress._sent_requests == set()

    ws_client = MagicMock()
    ws_client.is_connected = True
    ws_client.send_message = AsyncMock()
    channel._ws_client = ws_client
    await channel._handle_processing_status_event(
        _status_message("r1", metadata), metadata, {"is_processing": True}
    )
    await _settle()
    ws_client.send_message.assert_awaited_once()


async def test_wecom_stop_cancels_pending_progress_hints(monkeypatch) -> None:
    channel = _wecom_channel(monkeypatch, delay=30.0)
    ws_client = channel._ws_client
    ws_client.disconnect = AsyncMock()
    metadata = {"chat_type": "group", "wecom_chat_id": "wc_chat"}

    await channel._handle_processing_status_event(
        _status_message("r1", metadata), metadata, {"is_processing": True}
    )
    task = channel._group_progress._pending_tasks["r1"]

    await channel.stop()

    assert channel._group_progress._pending_tasks == {}
    with pytest.raises(asyncio.CancelledError):
        await task
    ws_client.send_message.assert_not_awaited()


async def test_feishu_stop_cancels_pending_progress_hints(monkeypatch) -> None:
    channel = _feishu_channel(monkeypatch, delay=30.0)
    metadata = {"chat_type": "group", "feishu_chat_id": "oc_chat"}

    await channel._handle_processing_status_event(
        _status_message("r1", metadata), metadata, {"is_processing": True}
    )
    task = channel._group_progress._pending_tasks["r1"]

    await channel.stop()

    assert channel._group_progress._pending_tasks == {}
    with pytest.raises(asyncio.CancelledError):
        await task
    channel._send_feishu_message.assert_not_awaited()
