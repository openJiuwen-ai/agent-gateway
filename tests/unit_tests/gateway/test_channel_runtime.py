# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""生命周期运行记录与注册适配器的确定性覆盖。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_gateway.application.channel_runtime import (
    ChannelRuntime,
    ChannelSpec,
    CustomInboundAdapter,
    LifecycleState,
    ProxyAdapter,
    SharedInboundAdapter,
    adapter_for_inbound,
)
from agent_gateway.channel_manager.catalog import (
    ConfigSource,
    InboundMode,
    ListenOwnership,
    StartupStage,
    StopMode,
)
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.routing.keys import ChannelKey
from tests.unit_tests.gateway.channel_manager_stubs import (
    MessageHandlerStub,
    StubChannel,
)


def _manager() -> ChannelManager:
    return ChannelManager(MessageHandlerStub())


def test_lifecycle_state_values():
    assert {s.value for s in LifecycleState} == {
        "stopped", "starting", "running", "failed", "stopping",
    }


def test_runtime_defaults():
    key = ChannelKey("telegram", "default")
    rt = ChannelRuntime(key=key, descriptor=None, desired={"enabled": True})
    assert rt.state is LifecycleState.STOPPED
    assert rt.effective is None
    assert rt.channel is None
    assert rt.start_task is None
    assert rt.last_error is None
    assert rt.revision == 0


def test_spec_holds_key_config_factory():
    key = ChannelKey("feishu", "cli_x")
    factory = Mock()
    spec = ChannelSpec(key=key, config={"app_id": "cli_x"}, factory=factory)
    assert spec.key is key
    assert spec.factory is factory


def test_spec_inherits_descriptor_mount_declaration():
    feishu = ChannelSpec(key=ChannelKey("feishu", "cli_x"), config={}, factory=Mock())
    assert feishu.mount.config_source is ConfigSource.CHANNELS_CONFIG
    assert feishu.mount.listen_ownership is ListenOwnership.SELF
    assert feishu.mount.inbound_mode is InboundMode.SHARED
    assert feishu.mount.startup_stage is StartupStage.DEFERRED_CONFIG

    web = ChannelSpec(key=ChannelKey("web", "default"), config={}, factory=Mock())
    assert web.mount.config_source is ConfigSource.FIXED
    assert web.mount.inbound_mode is InboundMode.CUSTOM
    assert web.mount.startup_stage is StartupStage.WEB_CORE

    a2a = ChannelSpec(key=ChannelKey("a2a", "default"), config={}, factory=Mock())
    assert a2a.mount.config_source is ConfigSource.ENV
    assert a2a.mount.startup_stage is StartupStage.STARTUP

    dingtalk = ChannelSpec(key=ChannelKey("dingtalk", "default"), config={}, factory=Mock())
    assert dingtalk.mount.stop_mode is StopMode.BACKGROUND

    welink = ChannelSpec(key=ChannelKey("welink", "default"), config={}, factory=Mock())
    assert welink.mount.stop_family_first is True


def test_spec_unknown_family_uses_default_mount():
    spec = ChannelSpec(key=ChannelKey("unknown", "default"), config={}, factory=Mock())
    assert spec.mount.config_source is ConfigSource.CHANNELS_CONFIG
    assert spec.mount.inbound_mode is InboundMode.SHARED
    assert spec.mount.startup_stage is StartupStage.DEFERRED_CONFIG


def test_adapter_for_inbound_maps_declared_modes():
    callback = Mock()
    assert isinstance(adapter_for_inbound(InboundMode.SHARED), SharedInboundAdapter)
    custom = adapter_for_inbound(InboundMode.CUSTOM, callback)
    assert isinstance(custom, CustomInboundAdapter)
    custom_channel = StubChannel("tui")
    custom.register(_manager(), ChannelKey("tui", "default"), custom_channel)
    custom_channel.on_message.assert_called_once_with(callback)
    assert isinstance(adapter_for_inbound(InboundMode.EXTERNAL), ProxyAdapter)
    assert adapter_for_inbound(InboundMode.NONE) is None
    with pytest.raises(ValueError, match="on_message"):
        adapter_for_inbound(InboundMode.CUSTOM)


def test_shared_inbound_adapter_wires_default_callback():
    manager = _manager()
    channel = StubChannel("telegram")
    SharedInboundAdapter().register(manager, ChannelKey("telegram", "default"), channel)
    assert manager.get_by_key(ChannelKey("telegram", "default")) is channel
    channel.on_message.assert_called_once_with(manager._on_channel_message)


def test_custom_inbound_adapter_wires_custom_callback():
    manager = _manager()
    channel = StubChannel("web")
    callback = Mock()
    CustomInboundAdapter(callback).register(manager, ChannelKey("web", "default"), channel)
    assert manager.get_by_key(ChannelKey("web", "default")) is channel
    channel.on_message.assert_called_once_with(callback)


def test_proxy_adapter_registers_without_inbound_wiring():
    manager = _manager()
    channel = StubChannel("acp")
    ProxyAdapter().register(manager, ChannelKey("acp", "default"), channel)
    assert manager.get_by_key(ChannelKey("acp", "default")) is channel
    channel.on_message.assert_not_called()


def test_adapter_uses_explicit_key_not_app_id_guess():
    manager = _manager()
    # 通道自带 app_id 与期望键不同：注册必须落在显式键上，而非属性猜测。
    channel = StubChannel("dingtalk", "guess-me")
    SharedInboundAdapter().register(manager, ChannelKey("dingtalk", "default"), channel)
    assert manager.get_by_key(ChannelKey("dingtalk", "default")) is channel
    assert manager.get_by_key(ChannelKey("dingtalk", "guess-me")) is None


def test_unregister_by_key_is_precise_for_multi_instance():
    manager = _manager()
    first = StubChannel("feishu", "app-1")
    second = StubChannel("feishu", "app-2")
    adapter = SharedInboundAdapter()
    adapter.register(manager, ChannelKey("feishu", "app-1"), first)
    adapter.register(manager, ChannelKey("feishu", "app-2"), second)
    # 按 ChannelKey 精确注销，不得误删同族另一实例。
    adapter.unregister(manager, ChannelKey("feishu", "app-1"))
    assert manager.get_by_key(ChannelKey("feishu", "app-1")) is None
    assert manager.get_by_key(ChannelKey("feishu", "app-2")) is second


def test_first_registered_instance_is_stable_across_reregistration():
    manager = _manager()
    first = StubChannel("feishu", "A")
    second = StubChannel("feishu", "B")
    manager.register_channel_by_key(ChannelKey("feishu", "A"), first)
    manager.register_channel_by_key(ChannelKey("feishu", "B"), second)
    assert manager._get_channel_by_id("feishu") is first
    # 同键重启：注销后重新注册不得把 A 变成"最后注册"，兜底仍选 A 的新实例。
    manager.unregister_channel(ChannelKey("feishu", "A"))
    replacement = StubChannel("feishu", "A")
    manager.register_channel_by_key(ChannelKey("feishu", "A"), replacement)
    assert manager._get_channel_by_id("feishu") is replacement
    assert manager.get_channels_by_id("feishu") == [replacement, second]
    # 移除 A 后，B 成为首个注册实例。
    manager.unregister_channel(ChannelKey("feishu", "A"))
    assert manager._get_channel_by_id("feishu") is second


def test_enabled_channels_keeps_first_registration_order():
    manager = _manager()
    manager.register_channel_by_key(ChannelKey("feishu", "A"), StubChannel("feishu", "A"))
    manager.register_channel_by_key(ChannelKey("xiaoyi", "X"), StubChannel("xiaoyi", "X"))
    manager.unregister_channel(ChannelKey("feishu", "A"))
    manager.register_channel_by_key(ChannelKey("feishu", "A"), StubChannel("feishu", "A"))
    assert manager.enabled_channels == ["feishu", "xiaoyi"]


def test_shared_inbound_adapter_refuses_to_overwrite_registered_instance():
    manager = _manager()
    key = ChannelKey("feishu", "app-1")
    first = StubChannel("feishu", "app-1")
    adapter = SharedInboundAdapter()
    adapter.register(manager, key, first)
    # 同一实例重复注册幂等。
    adapter.register(manager, key, first)
    with pytest.raises(ValueError, match="already registered"):
        adapter.register(manager, key, StubChannel("feishu", "app-1"))
    assert manager.get_by_key(key) is first
