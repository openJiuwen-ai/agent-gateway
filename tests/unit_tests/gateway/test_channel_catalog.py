"""通道目录数据结构与查询 API 的确定性覆盖。"""
from dataclasses import FrozenInstanceError

import pytest

from agent_gateway.channel_manager.catalog import (
    Capability,
    ChannelDescriptor,
    ChannelKind,
    ScenarioState,
    describe,
    iter_descriptors,
    resolve_family,
)

# 现有全部北向入口族名，与实现/配置模板一一对应。
EXPECTED_FAMILIES = {
    "web", "tui", "acp", "a2a",
    "feishu", "feishu_enterprise", "xiaoyi", "dingtalk", "welink",
    "telegram", "discord", "slack", "whatsapp", "wecom", "wechat",
    "ssh", "web_proxy",
}
SCENARIO_KEYS = {"personal", "enterprise", "agentos"}


def test_catalog_covers_all_families_without_duplicates():
    descriptors = list(iter_descriptors())
    families = [d.family for d in descriptors]
    assert set(families) == EXPECTED_FAMILIES
    assert len(families) == len(set(families)), "族名不得重复"


def test_descriptor_fields_are_well_formed():
    for d in iter_descriptors():
        assert isinstance(d, ChannelDescriptor)
        assert isinstance(d.kind, ChannelKind)
        assert isinstance(d.capabilities, frozenset)
        assert all(isinstance(c, Capability) for c in d.capabilities)
        assert set(d.scenarios) == SCENARIO_KEYS
        assert all(isinstance(s, ScenarioState) for s in d.scenarios.values())
        assert d.instance_key
        assert d.config_key is None or isinstance(d.config_key, str)


def test_descriptor_is_frozen():
    d = describe("web")
    with pytest.raises(FrozenInstanceError):
        d.family = "other"


def test_descriptor_scenarios_are_read_only():
    d = describe("feishu")
    with pytest.raises(TypeError):
        d.scenarios["personal"] = ScenarioState.CORE


def test_resolve_family_known_and_dynamic_ids():
    assert resolve_family("web") == "web"
    assert resolve_family("feishu") == "feishu"
    # 企业飞书运行 id 携带 app_id，必须归一到稳定族名。
    assert resolve_family("feishu_enterprise:cli_abc123") == "feishu_enterprise"
    # 与 cron 目标校验一致：忽略 :chat: 等后续后缀。
    assert resolve_family("feishu_enterprise:cli_abc:chat") == "feishu_enterprise"


def test_resolve_family_unknown_id_returned_verbatim():
    assert resolve_family("not_a_channel") == "not_a_channel"
    assert resolve_family("unknown:xyz") == "unknown:xyz"
    # 空实例段与非动态族不参与冒号归一，避免放宽运行 channel_id 合法边界。
    assert resolve_family("feishu_enterprise:") == "feishu_enterprise:"
    assert resolve_family("web:foo") == "web:foo"
    assert resolve_family("ssh:bar") == "ssh:bar"


def test_describe_known_dynamic_and_unknown():
    assert describe("web").family == "web"
    assert describe("feishu_enterprise:cli_abc").family == "feishu_enterprise"
    assert describe("feishu_enterprise:cli_abc") is describe("feishu_enterprise")
    assert describe("not_a_channel") is None
    assert describe("feishu_enterprise:") is None
    assert describe("web:foo") is None


def test_proxy_channels_classification_and_registration():
    ssh = describe("ssh")
    web_proxy = describe("web_proxy")
    assert ssh.kind is ChannelKind.PROXY
    assert web_proxy.kind is ChannelKind.PROXY
    # Web Proxy 挂在 WebChannel 上，不作为独立 Channel 注册。
    assert web_proxy.registered is False
    assert ssh.registered is True
    # 代理通道不进入聊天消息管道，不声明消息类能力。
    message_caps = {
        Capability.STREAMING, Capability.ATTACHMENT, Capability.GROUP_CHAT,
        Capability.PROACTIVE_PUSH, Capability.PERSISTENT_DELIVERY,
    }
    assert not (ssh.capabilities & message_caps)
    assert not (web_proxy.capabilities & message_caps)


def test_message_channels_are_registered():
    for d in iter_descriptors():
        if d.kind is ChannelKind.MESSAGE:
            assert d.registered is True, d.family


def test_capability_declarations_match_existing_behavior():
    # 小艺不做文件回传，cron 推送被策略门禁拦截。
    xiaoyi = describe("xiaoyi")
    assert Capability.ATTACHMENT not in xiaoyi.capabilities
    assert Capability.PROACTIVE_PUSH not in xiaoyi.capabilities
    # Slack 显式丢弃 CHAT_DELTA，不支持流式。
    assert Capability.STREAMING not in describe("slack").capabilities
    # 微信仅私聊，无群聊。
    assert Capability.GROUP_CHAT not in describe("wechat").capabilities
    # 钉钉无流式下发。
    assert Capability.STREAMING not in describe("dingtalk").capabilities
    # 普通 A2A 路径无鉴权中间件，企业入站被显式禁用。
    a2a = describe("a2a")
    assert Capability.INBOUND_AUTH not in a2a.capabilities
    assert a2a.scenarios["enterprise"] is ScenarioState.RESTRICTED


def test_persistent_delivery_only_wired_families():
    persistent = {
        d.family for d in iter_descriptors()
        if Capability.PERSISTENT_DELIVERY in d.capabilities
    }
    assert persistent == {"feishu", "feishu_enterprise", "dingtalk", "welink"}


def test_multi_instance_families():
    multi = {
        d.family for d in iter_descriptors()
        if Capability.MULTI_INSTANCE in d.capabilities
    }
    assert multi == {"feishu", "feishu_enterprise", "xiaoyi", "dingtalk", "welink"}


def test_scenario_states_match_matrix():
    # 三场景核心交互面。
    for family in ("web",):
        assert all(s is ScenarioState.CORE for s in describe(family).scenarios.values())
    assert describe("tui").scenarios["agentos"] is ScenarioState.CORE
    assert describe("acp").scenarios["personal"] is ScenarioState.CORE
    # AgentOS IM 多用户路由未完整实现，受限项不得标为完整支持。
    for d in iter_descriptors():
        if d.config_key in {"feishu", "feishu_enterprise", "xiaoyi", "dingtalk", "welink",
                            "telegram", "discord", "slack", "whatsapp", "wecom", "wechat"}:
            assert d.scenarios["agentos"] is ScenarioState.RESTRICTED, d.family
    # 路由型代理通道在 AgentOS 场景专用，普通个人/企业受限。
    for family in ("ssh", "web_proxy"):
        scenarios = describe(family).scenarios
        assert scenarios["agentos"] is ScenarioState.DEDICATED
        assert scenarios["personal"] is ScenarioState.RESTRICTED


def test_instance_keys_match_channel_key_source():
    expected = {
        "feishu": "app_id", "feishu_enterprise": "app_id",
        "xiaoyi": "agent_id", "dingtalk": "client_id", "welink": "credential_id",
    }
    for family, key in expected.items():
        assert describe(family).instance_key == key
    for d in iter_descriptors():
        if d.family not in expected:
            assert d.instance_key == "default", d.family