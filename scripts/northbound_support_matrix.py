# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""场景基线：只读 profile 与支持矩阵（仓库工具，不随包发布）。

由 edition / AgentOS 运行时与通道目录形成当前场景视图，供评审与文档核对使用。
本模块不 import 任何通道实现或可选 SDK，不触发装配、启停或配置写入；目录登记
不等于场景完整支持，归一进度与场景支持状态分别声明，受限组合保持明确状态。

归一进度口径（第一轮北向重构）：
- NORMALIZED：交互式通道（Web / TUI / ACP）出站目标模型已归一。
- MANAGEMENT_ONLY：IM 通道仅目录与管理面归一，出站与持久投递归一尚未纳入本轮。
- COMPAT：保持兼容、尚未归一；A2A 数据面与代理通道治理留待后续专项。

用法：``.venv/bin/python scripts/northbound_support_matrix.py [scenario]``
自测：``.venv/bin/python -m pytest scripts/test_northbound_support_matrix.py``
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from enum import Enum

from agent_gateway.channel_manager.catalog import (
    Capability,
    ChannelDescriptor,
    ChannelKind,
    ScenarioState,
    describe,
    iter_descriptors,
)
from agent_gateway.common.agentos_runtime import is_agentos_runtime
from agent_gateway.enterprise.edition import is_enterprise

SCENARIOS: tuple[str, ...] = ("personal", "enterprise", "agentos")

_INTERACTIVE_FAMILIES = frozenset({"web", "tui", "acp"})
# 数据面/治理尚未归一的族：A2A 数据面与代理通道治理留待后续专项。
_COMPAT_FAMILIES = frozenset({"a2a", "ssh", "web_proxy"})


class Normalization(str, Enum):
    """第一轮北向重构的归一进度。"""

    NORMALIZED = "normalized"
    MANAGEMENT_ONLY = "management_only"
    COMPAT = "compat"


@dataclass(frozen=True)
class ChannelSupport:
    """一个通道族在某个场景下的只读支持视图。"""

    family: str
    kind: ChannelKind
    scenario: str
    state: ScenarioState
    normalization: Normalization
    capabilities: frozenset[Capability]
    config_key: str | None
    registered: bool

    @property
    def supported(self) -> bool:
        """受限项不算支持；其余状态仅表示可用，是否启用仍由配置决定。"""
        return self.state is not ScenarioState.RESTRICTED


def current_scenario() -> str:
    """当前部署场景：AgentOS 运行时优先，其次企业版，否则个人版。"""
    if is_agentos_runtime():
        return "agentos"
    return "enterprise" if is_enterprise() else "personal"


def _normalization(descriptor: ChannelDescriptor) -> Normalization:
    if descriptor.family in _INTERACTIVE_FAMILIES:
        return Normalization.NORMALIZED
    if descriptor.family in _COMPAT_FAMILIES:
        return Normalization.COMPAT
    return Normalization.MANAGEMENT_ONLY


def _support(descriptor: ChannelDescriptor, scenario: str) -> ChannelSupport:
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario: {scenario!r}")
    return ChannelSupport(
        family=descriptor.family,
        kind=descriptor.kind,
        scenario=scenario,
        state=descriptor.scenarios[scenario],
        normalization=_normalization(descriptor),
        capabilities=descriptor.capabilities,
        config_key=descriptor.config_key,
        registered=descriptor.registered,
    )


def support_of(channel_id: str, scenario: str | None = None) -> ChannelSupport | None:
    """按运行 channel_id 查询支持视图；不在册返回 None。"""
    descriptor = describe(channel_id)
    if descriptor is None:
        return None
    return _support(descriptor, scenario or current_scenario())


def support_matrix(scenario: str | None = None) -> tuple[ChannelSupport, ...]:
    """按目录登记顺序返回某场景的全部支持视图。"""
    target = scenario or current_scenario()
    return tuple(_support(descriptor, target) for descriptor in iter_descriptors())


def restricted_families(scenario: str | None = None) -> tuple[str, ...]:
    """负向门禁：某场景下明确受限（不算支持）的族。"""
    return tuple(entry.family for entry in support_matrix(scenario) if not entry.supported)


def main(argv: list[str] | None = None) -> int:
    """打印某场景的支持矩阵与受限族，供评审与文档核对。"""
    args = list(argv if argv is not None else sys.argv[1:])
    scenario = args[0] if args else current_scenario()
    print(f"# scenario: {scenario}")
    print("| family | kind | state | normalization | config_key |")
    print("| --- | --- | --- | --- | --- |")
    for entry in support_matrix(scenario):
        print(
            f"| {entry.family} | {entry.kind.value} | {entry.state.value} "
            f"| {entry.normalization.value} | {entry.config_key or '-'} |"
        )
    print(f"restricted: {', '.join(restricted_families(scenario)) or '-'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
