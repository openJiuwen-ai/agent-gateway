# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""gateway 包惰性导出不变量。

历史包袱：``gateway/__init__.py`` 曾在包初始化时急切导入
ChannelManager/MessageHandler 等重量级成员，连带整个 gateway 运行时
（1674 个模块 / ~1.4s）。web 静态服务（app_web）等快路径只需要
``agent_gateway.routing.agent_http_bridge`` 里一个纯 stdlib 的函数，却被迫付清
全部导入税——冻结 web 服务首次可服务的耗时因此多出 ~1.3s（实测
1693ms → 750ms，见 docs/zh/desktop-electron-packaging.md §7）。

已改为 PEP 562 惰性导出（``from agent_gateway import X`` 兼容）。
本测试防止任何改动把急切导入加回来。
"""

from __future__ import annotations

import subprocess
import sys

_HEAVY_PREFIXES = (
    "agent_gateway.channel_manager",
    "agent_gateway.message_handler",
    "agent_gateway.health_check",
    "agent_gateway.routing.agent_client",
)


def _run_isolated(code: str) -> str:
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def test_gateway_package_import_stays_lazy() -> None:
    code = (
        "import sys\n"
        "import agent_gateway\n"
        f"heavy = [m for m in sys.modules if m.startswith({_HEAVY_PREFIXES!r})]\n"
        "print(heavy)\n"
    )
    assert _run_isolated(code) == "[]"


def test_websocket_import_does_not_load_southbound_client() -> None:
    code = (
        "import sys\n"
        "from agent_gateway.southbound.data.websocket import WebSocketConnection\n"
        "print('agent_gateway.southbound.client' in sys.modules)\n"
    )
    assert _run_isolated(code) == "False"


def test_client_mode_loads_assembly_only_for_legacy_resolver_import() -> None:
    code = (
        "import sys\n"
        "from agent_gateway import agent_client_mode\n"
        "from agent_gateway.southbound.orchestration import mode\n"
        "assert agent_client_mode is mode\n"
        "assert 'agent_gateway.southbound.orchestration.assembly' not in sys.modules\n"
        "from agent_gateway.agent_client_mode import resolve_agent_server_client\n"
        "from agent_gateway.southbound.orchestration import assembly\n"
        "assert resolve_agent_server_client is assembly.resolve_agent_server_client\n"
    )
    _run_isolated(code)


def test_lazy_reexports_remain_usable() -> None:
    code = (
        "from agent_gateway import (\n"
        "    AgentServerClient, ChannelManager,\n"
        "    GatewayHealthCheckService, HEALTH_CHECK_CHANNEL_ID,\n"
        "    HealthCheckConfig, IHealthCheck, MessageHandler,\n"
        ")\n"
        "print(ChannelManager.__name__)\n"
    )
    assert _run_isolated(code) == "ChannelManager"
