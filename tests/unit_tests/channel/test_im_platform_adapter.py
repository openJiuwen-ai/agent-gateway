# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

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
