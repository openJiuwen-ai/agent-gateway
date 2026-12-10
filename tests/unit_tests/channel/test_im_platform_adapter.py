# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest

from agent_gateway.channel_manager.im_platforms.feishu.feishu_im_adapter import (
    FeishuIMPlatformAdapter,
)
from agent_gateway.channel_manager.im_platforms.platform_adapter.base import (
    IMPlatformAdapterBase,
)
from agent_gateway.channel_manager.im_platforms.platform_adapter.message import (
    MessageStore,
)
from agent_gateway.channel_manager.im_platforms.wecom.wecom_im_adapter import (
    WecomIMPlatformAdapter,
)
from agent_gateway.im_pipeline.im_inbound import IMHistoryMessage

ADAPTER_CASES = (
    (FeishuIMPlatformAdapter, "_my_open_id"),
    (WecomIMPlatformAdapter, "_my_user_id"),
)
ADAPTER_TYPES = tuple(adapter_type for adapter_type, _ in ADAPTER_CASES)


def test_adapter_base_requires_platform_contract() -> None:
    with pytest.raises(TypeError, match="abstract"):
        IMPlatformAdapterBase()


@pytest.mark.parametrize("adapter_type", ADAPTER_TYPES)
def test_constructor_binds_api_client_and_message_store(adapter_type) -> None:
    api_client = object()

    adapter = adapter_type(api_client=api_client)

    assert adapter._api_client is api_client
    assert isinstance(adapter._message_store, MessageStore)
    assert adapter._target_user_name_cache is None


@pytest.mark.parametrize(("adapter_type", "principal_attr"), ADAPTER_CASES)
def test_principal_display_name_is_cached(
    adapter_type,
    principal_attr,
    monkeypatch,
) -> None:
    adapter = adapter_type()
    setattr(adapter, principal_attr, "user-1")
    resolve_display_name = Mock(return_value="Alice")
    monkeypatch.setattr(adapter, "resolve_user_display_name", resolve_display_name)

    assert adapter.get_principal_display_name() == "Alice"

    setattr(adapter, principal_attr, "user-2")
    assert adapter.get_principal_display_name() == "Alice"
    resolve_display_name.assert_called_once_with("user-1")


@pytest.mark.parametrize(("adapter_type", "principal_attr"), ADAPTER_CASES)
def test_principal_display_name_caches_empty_principal(
    adapter_type,
    principal_attr,
    monkeypatch,
) -> None:
    adapter = adapter_type()
    resolve_display_name = Mock()
    monkeypatch.setattr(adapter, "resolve_user_display_name", resolve_display_name)

    assert adapter.get_principal_display_name() == ""

    setattr(adapter, principal_attr, "user-1")
    assert adapter.get_principal_display_name() == ""
    resolve_display_name.assert_not_called()


@pytest.mark.parametrize("adapter_type", ADAPTER_TYPES)
def test_set_api_client_updates_adapter_and_resets_principal_display_name_cache(
    adapter_type,
) -> None:
    adapter = adapter_type()
    adapter._target_user_name_cache = "cached"
    api_client = object()

    adapter.set_api_client(api_client)

    assert adapter._api_client is api_client
    assert adapter._target_user_name_cache is None


@pytest.mark.parametrize(
    ("adapter_type", "id_key"),
    (
        (FeishuIMPlatformAdapter, "open_id"),
        (WecomIMPlatformAdapter, "user_id"),
    ),
)
def test_load_recent_messages_normalizes_and_limits_history(
    adapter_type,
    id_key,
    monkeypatch,
) -> None:
    adapter = adapter_type()
    monkeypatch.setattr(adapter, "resolve_user_display_name", lambda uid: f"resolved-{uid}")
    monkeypatch.setattr(
        adapter._message_store,
        "load_memory",
        lambda _thread_id: [
            "not-a-dict",
            {id_key: " u1 ", "user_name": " Alice ", "content": " first ", "timestamp": "10"},
            {id_key: " u2 ", "content": " second ", "timestamp": 20},
            {id_key: " u3 ", "user_name": "", "content": " third ", "timestamp": None},
        ],
    )

    messages = adapter.load_recent_messages("chat-1", limit=2)

    assert messages == [
        IMHistoryMessage(
            user_id="u2",
            user_name="resolved-u2",
            content="second",
            timestamp_ms=20,
        ),
        IMHistoryMessage(
            user_id="u3",
            user_name="resolved-u3",
            content="third",
            timestamp_ms=0,
        ),
    ]


@pytest.mark.parametrize(
    ("adapter_type", "principal_attr", "candidate_key"),
    (
        (FeishuIMPlatformAdapter, "_my_open_id", "reply_candidate_feishu_open_id"),
        (WecomIMPlatformAdapter, "_my_user_id", "reply_candidate_wecom_user_id"),
    ),
)
def test_build_relevance_metadata_handles_guards_and_target_patch(
    adapter_type,
    principal_attr,
    candidate_key,
    monkeypatch,
) -> None:
    adapter = adapter_type()
    setattr(adapter, principal_attr, "owner-1")
    monkeypatch.setattr(adapter, "resolve_user_display_name", lambda _uid: "Owner")

    assert (
        adapter.build_relevance_metadata(
            {"chat_type": "group"},
            sender_user_id="other-1",
            relevant=False,
        )
        == {}
    )
    assert (
        adapter.build_relevance_metadata(
            {"chat_type": "group", "reply_scope": "dm"},
            sender_user_id="other-1",
            relevant=True,
        )
        == {}
    )
    assert (
        adapter.build_relevance_metadata(
            {"chat_type": "p2p"},
            sender_user_id="other-1",
            relevant=True,
        )
        == {}
    )
    assert (
        adapter.build_relevance_metadata(
            {"chat_type": "group"},
            sender_user_id="owner-1",
            relevant=True,
        )
        == {}
    )
    assert adapter.build_relevance_metadata(
        {"chat_type": "group"},
        sender_user_id="other-1",
        relevant=True,
    ) == {
        candidate_key: "owner-1",
        "reply_candidate_reason": "processor_target_user",
        "reply_candidate_user_id": "owner-1",
        "reply_target_name": "Owner",
    }


def test_resolve_user_id_by_name_reads_interactions_and_preserves_feishu_client_guard(
    tmp_path,
    monkeypatch,
) -> None:
    (tmp_path / "broken.json").write_text("{invalid", encoding="utf-8")
    (tmp_path / "valid.json").write_text(
        json.dumps({"target_user_name": "Alice", "target_user_id": " uid-alice "}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "agent_gateway.common.paths.get_interactions_dir",
        lambda: tmp_path,
    )

    assert FeishuIMPlatformAdapter(api_client=None).resolve_user_id_by_name("Alice") == ""
    assert FeishuIMPlatformAdapter(api_client=object()).resolve_user_id_by_name("Alice") == "uid-alice"
    assert WecomIMPlatformAdapter.resolve_user_id_by_name("Alice") == "uid-alice"
    assert WecomIMPlatformAdapter.resolve_user_id_by_name("Missing") == ""
