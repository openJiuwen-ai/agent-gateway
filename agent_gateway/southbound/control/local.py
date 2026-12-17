# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fixed-target control plane; no remote resource lifecycle."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from agent_gateway.southbound.contracts import ConnectionTarget
from agent_gateway.southbound.control.interfaces import ResolvedTarget, StaticControl, TargetRequest


RestartAgentServer = Callable[[str | None], Awaitable[None]]


@dataclass(frozen=True)
class PersonalRecoveryControl:
    """Delegate process recovery to the deployment's supervisor."""

    restart: RestartAgentServer

    async def recover(self, old_instance_id: str | None) -> None:
        await self.restart(old_instance_id)


@dataclass(frozen=True)
class FixedTargetControl(StaticControl):
    target: ConnectionTarget

    def get_target(self) -> ConnectionTarget:
        return self.target

    async def resolve_target(self, request: TargetRequest) -> ResolvedTarget:
        return ResolvedTarget(self.target)
