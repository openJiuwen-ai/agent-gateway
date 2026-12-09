# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from pathlib import Path

from agent_gateway.channel_manager.im_platforms.platform_adapter.message import (
    MessageStore,
)


def test_add_message_round_trips_through_platform_memory(tmp_path: Path) -> None:
    memory_dir = tmp_path / "group_chat"
    store = MessageStore()
    store._memory_dir = memory_dir
    store._memory_file = memory_dir / "feishu_memory.json"
    message = {
        "message_id": "msg-1",
        "open_id": "user-1",
        "content": "hello",
        "timestamp": 123,
    }

    store.add_message_to_memory("chat-1", message)

    assert store.load_memory("chat-1") == [
        {
            "message_id": "msg-1",
            "open_id": "user-1",
            "content": "hello",
            "timestamp": 123,
            "user_name": "",
        }
    ]
