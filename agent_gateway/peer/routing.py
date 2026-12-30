# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve per operation. Never accept a dial address from an application or a frame."""
from time import time
from math import isfinite

from agent_gateway.extensions.sdk.peer import PeerRoute


class RoutePlanner:
    def __init__(self, resolver, policy, nodes):
        self.resolver, self.policy, self.nodes = resolver, policy, frozenset(nodes)

    async def resolve(self, actor, subject: str, *, inbound=False) -> PeerRoute:
        route = await self.resolver.resolve(actor, subject, inbound=inbound)
        if not isinstance(route, PeerRoute) or route.node not in self.nodes:
            raise PermissionError("No trusted node for subject")
        if not inbound and route.party.subject != subject:
            raise PermissionError("Resolved a different subject")
        self.check(actor, route)
        return route

    def check(self, actor, route: PeerRoute) -> None:
        if not isfinite(route.expires_at) or route.expires_at <= time():
            raise PermissionError("Expired route")
        self.policy.check(actor, route)
