# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Local AgentServer process recovery for personal deployments."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

RestartAgentServer = Callable[[str | None], Awaitable[None]]


@dataclass(frozen=True)
class PersonalRecoveryControl:
    """Delegate process recovery to the deployment's supervisor."""

    restart: RestartAgentServer

    async def recover(self, old_instance_id: str | None) -> None:
        await self.restart(old_instance_id)
