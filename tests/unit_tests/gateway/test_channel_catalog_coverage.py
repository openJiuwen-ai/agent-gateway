# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""通道目录覆盖与兼容护栏：目录与实现/模板一致，且不改变运行行为。"""
from pathlib import Path
import os
import subprocess
import sys

import yaml

from agent_gateway.channel_manager.base import ChannelType
from agent_gateway.channel_manager.catalog import (
    describe,
    iter_descriptors,
    resolve_family,
)
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.routing.keys import ChannelKey

ROOT = Path(__file__).resolve().parents[3]
RESOURCES = ROOT / "agent_gateway" / "resources"


def _channels_keys(template: str) -> set[str]:
    data = yaml.safe_load((RESOURCES / template).read_text(encoding="utf-8"))
    return set(data["channels"])


def test_catalog_config_keys_cover_base_template_exactly():
    catalog_keys = {d.config_key for d in iter_descriptors() if d.config_key}
    # 基础模板的每个 channels.* 入口都在册，且无多余配置入口。
    assert _channels_keys("config.yaml") == catalog_keys
    # AgentOS 模板是基础模板的子集（如 welink 不在一体机模板）。
    assert _channels_keys("config.agentos.yaml") <= catalog_keys


def test_each_config_key_maps_to_matching_descriptor():
    for d in iter_descriptors():
        if d.config_key is not None:
            assert describe(d.family).config_key == d.config_key


def test_fixed_assembly_channels_have_no_channels_config_key():
    # TUI/ACP 固定装配、A2A 走环境变量，均无 channels.* 配置入口。
    for family in ("tui", "acp", "a2a"):
        assert describe(family).config_key is None


def test_channel_type_members_all_covered():
    for member in ChannelType:
        assert describe(member.value) is not None, member.value


def test_catalog_fills_channel_type_gap_without_modifying_it():
    families = {d.family for d in iter_descriptors()}
    enum_values = {m.value for m in ChannelType}
    # 目录补齐 ChannelType 未覆盖的族，但本阶段不修改 ChannelType 本身。
    assert families - enum_values == {"a2a", "feishu_enterprise", "welink", "web_proxy"}
    assert enum_values <= families


def test_registered_channel_id_literals_all_resolvable():
    for d in iter_descriptors():
        if d.registered:
            assert describe(d.family) is not None
            assert resolve_family(d.family) == d.family


class _MessageHandler:
    @staticmethod
    def resolve_app_id(msg) -> str:
        return getattr(msg, "app_id", None) or "default"


class _StubChannel:
    def __init__(self, channel_id: str, app_id: str = "default") -> None:
        self.channel_id = channel_id
        self.app_id = app_id

    def on_message(self, callback) -> None:
        pass


def test_registered_families_match_channel_manager_index():
    """目录在册族与 ChannelManager 实际可注册的通道集合一致（含动态 id 归一）。"""
    manager = ChannelManager(_MessageHandler())
    registered = {d.family for d in iter_descriptors() if d.registered}
    resolved = set()
    for family in registered:
        # 企业飞书运行 id 携带 app_id，按真实注册形态登记。
        cid = "feishu_enterprise:cli_demo" if family == "feishu_enterprise" else family
        stub = _StubChannel(cid)
        manager.register_channel(stub)
        assert manager.get_by_key(ChannelKey(cid, "default")) is stub
        resolved.add(resolve_family(cid))
    assert resolved == registered
    # Web Proxy 不作为独立通道注册。
    assert "web_proxy" not in registered


def test_catalog_import_keeps_optional_sdks_unloaded(tmp_path):
    env = os.environ.copy()
    for key in ("JIUWENSWARM_HOME", "JIUWENSWARM_DATA_DIR", "AGENTOS_GATEWAY_LOG_DIR"):
        env[key] = str(tmp_path / key)
    result = subprocess.run(
        [sys.executable, "-c", """
import importlib, sys
importlib.import_module('agent_gateway.channel_manager.catalog')
for module in ('agent_gateway.app_gateway', 'telegram', 'discord', 'slack_bolt',
               'asyncssh', 'lark_oapi', 'dingtalk_stream', 'wecom_aibot_sdk'):
    assert module not in sys.modules, module
"""], env=env, capture_output=True, text=True, timeout=25,
    )
    assert result.returncode == 0, result.stderr