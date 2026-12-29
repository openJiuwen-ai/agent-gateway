# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""北向通道目录：唯一通道事实清单，只描述与查询，不改变消息走向。

本模块是纯数据，禁止 import 任何通道实现或可选 SDK，否则会破坏
``channel_manager`` 冷启动不加载可选依赖的契约。目录覆盖现有全部北向入口，
``mount`` 挂载声明供启动期统一挂载循环与生命周期管理消费。
``PERSISTENT_DELIVERY`` 是出站持久投递的准入门禁，由通道目录能力派生；
企业飞书通过 ``feishu`` 载荷投递，不作为独立载荷通道。

能力（Capability）口径，均与现有实现行为对齐：
- STREAMING：支持流式/过程消息下发（delta、流式卡片、SSE 等）。
- ATTACHMENT：接入通道文件投递管道（send_file_allowed / file_service / 落盘钩子）。
- GROUP_CHAT：入站支持群聊/多人群组语义。
- PROACTIVE_PUSH：支持 cron/定时任务结果主动推送到该通道。
- PERSISTENT_DELIVERY：接入持久结果回投/持久群扇出回调。
- MULTI_INSTANCE：支持同族多实例（apps[]、多 Bot、多绑定）。
- INBOUND_AUTH：入站携带可校验凭据或经显式身份白名单门禁（验签/token/公钥/
  平台凭据/allow_from）；本机进程信任（TUI/ACP）不计入。

场景状态（ScenarioState）按 personal / enterprise / agentos 三场景标注；
“非主用但可配置”归入 CONFIGURABLE，受限项不得标为完整支持。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from enum import Enum
from types import MappingProxyType


class ChannelKind(str, Enum):
    """通道分类：消息通道走 Message 入站/出站管道，代理通道只共享管理面。"""

    MESSAGE = "message"
    PROXY = "proxy"


class Capability(str, Enum):
    """通道能力声明，取值口径见模块文档。"""

    STREAMING = "streaming"
    ATTACHMENT = "attachment"
    GROUP_CHAT = "group_chat"
    PROACTIVE_PUSH = "proactive_push"
    PERSISTENT_DELIVERY = "persistent_delivery"
    MULTI_INSTANCE = "multi_instance"
    INBOUND_AUTH = "inbound_auth"


class ScenarioState(str, Enum):
    """通道在某场景的支持状态。"""

    CORE = "core"                  # 该场景主入口，启动时装配
    CONFIGURABLE = "configurable"  # 有通用实现，可按配置/环境变量启用
    DEDICATED = "dedicated"        # 依赖该场景南向路由或外部基础设施
    RESTRICTED = "restricted"      # 模板/入口存在，但有明确门禁或能力缺口


class ConfigSource(str, Enum):
    """通道配置来源声明。"""

    FIXED = "fixed"
    ENV = "env"
    CHANNELS_CONFIG = "channels_config"


class ListenOwnership(str, Enum):
    """通道监听归属声明。"""

    SELF = "self"
    PROTOCOL_RUNTIME = "protocol_runtime"
    EXTERNAL = "external"


class InboundMode(str, Enum):
    """通道入站回调装配方式声明。"""

    SHARED = "shared"
    CUSTOM = "custom"
    EXTERNAL = "external"
    NONE = "none"


class StartupStage(str, Enum):
    """通道启动阶段声明。"""

    STARTUP = "startup"
    WEB_CORE = "web_core"
    AFTER_WEB_READY = "after_web_ready"
    DEFERRED_CONFIG = "deferred_config"


class StopMode(str, Enum):
    """通道停止等待语义声明。"""

    FOREGROUND = "foreground"
    BACKGROUND = "background"


class MountPrecondition(str, Enum):
    """挂载前置条件声明，由挂载循环按名称显式满足。"""

    WEB_REGISTERED = "web_registered"
    TUI_REGISTERED = "tui_registered"
    CLIENT_SUBSCRIBED = "client_subscribed"


@dataclass(frozen=True)
class ChannelMountDeclaration:
    """通道启动期挂载声明：只描述配置来源、监听、入站、阶段与停止语义。

    inbound_mode 决定注册适配器，startup_stage 与 preconditions 决定挂载批次
    与前置门控，listen_ownership 决定是否自建通道 start 任务，stop_mode 决定
    配置变更时的后台等待策略（进程停机统一前台等待），stop_timeout_sec 为
    通道 stop() 等待上限（None 表示不设上限等待优雅退出），stop_family_first
    控制族级共享资源先于实例停止。config_source、isolate_instance、
    retry_on_failure 当前仅为预留纯数据声明，生产运行时尚未消费，不代表已生效
    的行为配置。
    """

    config_source: ConfigSource
    listen_ownership: ListenOwnership
    inbound_mode: InboundMode
    startup_stage: StartupStage
    stop_mode: StopMode = StopMode.FOREGROUND
    stop_family_first: bool = False
    isolate_instance: bool = True
    retry_on_failure: bool = False
    stop_timeout_sec: float | None = 10.0
    preconditions: tuple[MountPrecondition, ...] = ()


DEFAULT_CHANNEL_MOUNT = ChannelMountDeclaration(
    config_source=ConfigSource.CHANNELS_CONFIG,
    listen_ownership=ListenOwnership.SELF,
    inbound_mode=InboundMode.SHARED,
    startup_stage=StartupStage.DEFERRED_CONFIG,
)


@dataclass(frozen=True)
class ChannelDescriptor:
    """一个通道族的稳定描述。

    family 为稳定族名；config_key 为 ``channels.<key>`` 配置入口，固定装配且无
    channels 配置项时为 None（A2A 走 ``A2A_SERVER_*`` 环境变量，亦为 None）。
    instance_key 为 ChannelKey.app_id 的来源维度。registered 表示是否作为独立
    Channel 注册到 ChannelManager（Web Proxy 挂在 WebChannel 上，为 False）。
    mount 声明启动期挂载语义，供统一挂载循环消费。
    """

    family: str
    kind: ChannelKind
    config_key: str | None
    instance_key: str
    capabilities: frozenset[Capability]
    scenarios: Mapping[str, ScenarioState]
    registered: bool = True
    mount: ChannelMountDeclaration = DEFAULT_CHANNEL_MOUNT

    def __post_init__(self) -> None:
        # 场景映射封装为只读副本，避免共享字典被原地修改污染其他描述。
        object.__setattr__(self, "scenarios", MappingProxyType(dict(self.scenarios)))


# 三场景 IM 通用状态：个人/企业可配置，AgentOS 多用户路由未完整实现故受限。
_IM_SCENARIOS: Mapping[str, ScenarioState] = {
    "personal": ScenarioState.CONFIGURABLE,
    "enterprise": ScenarioState.CONFIGURABLE,
    "agentos": ScenarioState.RESTRICTED,
}
# 路由型代理通道：普通 WebSocket 南向不启动，AgentOS 场景专用。
_PROXY_SCENARIOS: Mapping[str, ScenarioState] = {
    "personal": ScenarioState.RESTRICTED,
    "enterprise": ScenarioState.RESTRICTED,
    "agentos": ScenarioState.DEDICATED,
}

_C = Capability
_S = ScenarioState
_MSG = ChannelKind.MESSAGE
_PROXY = ChannelKind.PROXY

_WEB_MOUNT = ChannelMountDeclaration(
    ConfigSource.FIXED, ListenOwnership.SELF, InboundMode.CUSTOM, StartupStage.WEB_CORE,
    isolate_instance=False,
)
_TUI_MOUNT = ChannelMountDeclaration(
    ConfigSource.FIXED, ListenOwnership.PROTOCOL_RUNTIME, InboundMode.CUSTOM,
    StartupStage.AFTER_WEB_READY, isolate_instance=False,
    preconditions=(MountPrecondition.WEB_REGISTERED,),
)
_ACP_MOUNT = ChannelMountDeclaration(
    ConfigSource.FIXED, ListenOwnership.PROTOCOL_RUNTIME, InboundMode.EXTERNAL,
    StartupStage.AFTER_WEB_READY, isolate_instance=False,
    preconditions=(MountPrecondition.TUI_REGISTERED, MountPrecondition.CLIENT_SUBSCRIBED),
)
_A2A_MOUNT = ChannelMountDeclaration(
    ConfigSource.ENV, ListenOwnership.SELF, InboundMode.SHARED, StartupStage.STARTUP,
    # 保留基线无超时等待：A2A 在途请求需在 uvicorn 优雅退出完成后再清理挂起请求。
    stop_timeout_sec=None,
)
_IM_MOUNT = DEFAULT_CHANNEL_MOUNT
_DINGTALK_MOUNT = replace(_IM_MOUNT, stop_mode=StopMode.BACKGROUND)
_WELINK_MOUNT = replace(_IM_MOUNT, stop_family_first=True)
_WEB_PROXY_MOUNT = ChannelMountDeclaration(
    ConfigSource.CHANNELS_CONFIG, ListenOwnership.EXTERNAL, InboundMode.NONE,
    StartupStage.DEFERRED_CONFIG,
)

# 唯一通道事实清单。覆盖现有全部北向入口，族名不重复。
_DESCRIPTORS: tuple[ChannelDescriptor, ...] = (
    ChannelDescriptor(
        family="web", kind=_MSG, config_key="web", instance_key="default",
        capabilities=frozenset({_C.STREAMING, _C.ATTACHMENT, _C.PROACTIVE_PUSH, _C.INBOUND_AUTH}),
        scenarios={"personal": _S.CORE, "enterprise": _S.CORE, "agentos": _S.CORE},
        mount=_WEB_MOUNT,
    ),
    ChannelDescriptor(
        family="tui", kind=_MSG, config_key=None, instance_key="default",
        capabilities=frozenset({_C.STREAMING, _C.PROACTIVE_PUSH}),
        scenarios={"personal": _S.CORE, "enterprise": _S.CONFIGURABLE, "agentos": _S.CORE},
        mount=_TUI_MOUNT,
    ),
    ChannelDescriptor(
        family="acp", kind=_MSG, config_key=None, instance_key="default",
        capabilities=frozenset({_C.STREAMING}),
        scenarios={"personal": _S.CORE, "enterprise": _S.CONFIGURABLE, "agentos": _S.CONFIGURABLE},
        mount=_ACP_MOUNT,
    ),
    # 普通 A2A 路径未挂载鉴权中间件，企业入站被显式禁用，故不声明 INBOUND_AUTH。
    ChannelDescriptor(
        family="a2a", kind=_MSG, config_key=None, instance_key="default",
        capabilities=frozenset({_C.STREAMING, _C.ATTACHMENT}),
        scenarios={"personal": _S.CONFIGURABLE, "enterprise": _S.RESTRICTED, "agentos": _S.CONFIGURABLE},
        mount=_A2A_MOUNT,
    ),
    ChannelDescriptor(
        family="feishu", kind=_MSG, config_key="feishu", instance_key="app_id",
        capabilities=frozenset({
            _C.STREAMING, _C.ATTACHMENT, _C.GROUP_CHAT, _C.PROACTIVE_PUSH,
            _C.PERSISTENT_DELIVERY, _C.MULTI_INSTANCE, _C.INBOUND_AUTH,
        }),
        scenarios=_IM_SCENARIOS,
        mount=_IM_MOUNT,
    ),
    ChannelDescriptor(
        family="feishu_enterprise", kind=_MSG, config_key="feishu_enterprise", instance_key="app_id",
        capabilities=frozenset({
            _C.STREAMING, _C.ATTACHMENT, _C.GROUP_CHAT, _C.PROACTIVE_PUSH,
            _C.PERSISTENT_DELIVERY, _C.MULTI_INSTANCE, _C.INBOUND_AUTH,
        }),
        scenarios=_IM_SCENARIOS,
        mount=_IM_MOUNT,
    ),
    ChannelDescriptor(
        family="xiaoyi", kind=_MSG, config_key="xiaoyi", instance_key="agent_id",
        # 小艺不做文件回传（send_file_allowed=false），cron 推送被策略门禁拦截。
        capabilities=frozenset({_C.STREAMING, _C.MULTI_INSTANCE, _C.INBOUND_AUTH}),
        scenarios=_IM_SCENARIOS,
        mount=_IM_MOUNT,
    ),
    ChannelDescriptor(
        family="dingtalk", kind=_MSG, config_key="dingtalk", instance_key="client_id",
        capabilities=frozenset({
            _C.ATTACHMENT, _C.GROUP_CHAT, _C.PROACTIVE_PUSH,
            _C.PERSISTENT_DELIVERY, _C.MULTI_INSTANCE, _C.INBOUND_AUTH,
        }),
        scenarios=_IM_SCENARIOS,
        mount=_DINGTALK_MOUNT,
    ),
    ChannelDescriptor(
        family="welink", kind=_MSG, config_key="welink", instance_key="credential_id",
        capabilities=frozenset({
            _C.GROUP_CHAT, _C.PERSISTENT_DELIVERY, _C.MULTI_INSTANCE, _C.INBOUND_AUTH,
        }),
        scenarios=_IM_SCENARIOS,
        mount=_WELINK_MOUNT,
    ),
    ChannelDescriptor(
        family="telegram", kind=_MSG, config_key="telegram", instance_key="default",
        capabilities=frozenset({_C.GROUP_CHAT, _C.INBOUND_AUTH}),
        scenarios=_IM_SCENARIOS,
        mount=_IM_MOUNT,
    ),
    ChannelDescriptor(
        family="discord", kind=_MSG, config_key="discord", instance_key="default",
        capabilities=frozenset({_C.GROUP_CHAT, _C.INBOUND_AUTH}),
        scenarios=_IM_SCENARIOS,
        mount=_IM_MOUNT,
    ),
    ChannelDescriptor(
        family="slack", kind=_MSG, config_key="slack", instance_key="default",
        capabilities=frozenset({_C.GROUP_CHAT, _C.INBOUND_AUTH}),
        scenarios=_IM_SCENARIOS,
        mount=_IM_MOUNT,
    ),
    ChannelDescriptor(
        family="whatsapp", kind=_MSG, config_key="whatsapp", instance_key="default",
        capabilities=frozenset({_C.STREAMING, _C.PROACTIVE_PUSH, _C.INBOUND_AUTH}),
        scenarios=_IM_SCENARIOS,
        mount=_IM_MOUNT,
    ),
    ChannelDescriptor(
        family="wecom", kind=_MSG, config_key="wecom", instance_key="default",
        capabilities=frozenset({
            _C.STREAMING, _C.ATTACHMENT, _C.GROUP_CHAT, _C.PROACTIVE_PUSH, _C.INBOUND_AUTH,
        }),
        scenarios=_IM_SCENARIOS,
        mount=_IM_MOUNT,
    ),
    ChannelDescriptor(
        family="wechat", kind=_MSG, config_key="wechat", instance_key="default",
        capabilities=frozenset({_C.STREAMING, _C.PROACTIVE_PUSH, _C.INBOUND_AUTH}),
        scenarios=_IM_SCENARIOS,
        mount=_IM_MOUNT,
    ),
    ChannelDescriptor(
        family="ssh", kind=_PROXY, config_key="ssh", instance_key="default",
        capabilities=frozenset({_C.INBOUND_AUTH}),
        scenarios=_PROXY_SCENARIOS,
        mount=_IM_MOUNT,
    ),
    ChannelDescriptor(
        family="web_proxy", kind=_PROXY, config_key="web_proxy", instance_key="default",
        capabilities=frozenset({_C.INBOUND_AUTH}),
        scenarios=_PROXY_SCENARIOS,
        mount=_WEB_PROXY_MOUNT,
        registered=False,
    ),
)

_BY_FAMILY: dict[str, ChannelDescriptor] = {d.family: d for d in _DESCRIPTORS}


# 仅运行 channel_id 实际携带实例后缀的族参与冒号归一。
_DYNAMIC_ID_FAMILIES = frozenset({"feishu_enterprise"})


def resolve_family(channel_id: str) -> str:
    """把运行 channel_id 归一到稳定族名。

    仅归一企业飞书动态 id（``feishu_enterprise:<app_id>``）：实例段须非空，
    忽略 ``:chat:`` 等后续后缀（与 cron 目标校验一致）。其余含冒号输入原样
    返回，由 describe 判定是否在册。
    """
    if channel_id in _BY_FAMILY:
        return channel_id
    prefix, sep, rest = channel_id.partition(":")
    if sep and prefix in _DYNAMIC_ID_FAMILIES and rest.split(":", 1)[0].strip():
        return prefix
    return channel_id


def describe(channel_id: str) -> ChannelDescriptor | None:
    """按运行 channel_id 查询通道描述，不在册返回 None。"""
    return _BY_FAMILY.get(resolve_family(channel_id))


def iter_descriptors() -> Iterator[ChannelDescriptor]:
    """按登记顺序遍历全部通道族描述。"""
    return iter(_DESCRIPTORS)
