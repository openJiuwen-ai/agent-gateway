# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve explicit peer bindings before application startup."""
from __future__ import annotations

import asyncio
from typing import Any

from agent_gateway.extensions.sdk.peer import PeerBindingError, PeerPort, PeerProvider


class PeerRuntime:
    """Registry-local. No network work until an application starts its port."""

    def __init__(self) -> None:
        self._providers = {}
        self._compiled = {}
        self._ports = {}
        self._closed = False

    def register(self, provider: PeerProvider) -> None:
        if self._closed or self._compiled:
            raise PeerBindingError("Peer registration has closed")
        from .bindings import KINDS, builtins

        if (not isinstance(provider, PeerProvider) or provider.kind not in KINDS
                or not isinstance(provider.name, str) or not provider.name.strip()
                or not callable(provider.create)):
            raise PeerBindingError("Invalid Peer SDK provider")
        index = provider.kind, provider.name
        if index in self._providers or index in builtins():
            raise PeerBindingError("Duplicate Peer SDK provider")
        self._providers[index] = provider

    def prepare(self, bindings: dict) -> None:
        from .bindings import BindingCompiler, builtins

        if self._closed or self._compiled or not isinstance(bindings, dict):
            raise PeerBindingError("Registry not available")
        plans = {}
        for name, spec in bindings.items():
            if not isinstance(name, str) or not name.strip():
                raise PeerBindingError("Invalid peer binding")
            try:
                plan = BindingCompiler(builtins() | self._providers, spec)
            except (KeyError, AttributeError, TypeError, ValueError) as exc:
                raise PeerBindingError(f"Invalid Peer SDK binding {name}: {exc}") from exc
            plans[name] = plan
        self._compiled = plans

    def bind(self, name: str, application: str, protocol: str, context: Any) -> PeerPort:
        plan = self._compiled.get(name)
        if self._closed or not plan or (plan.owner, plan.protocol) != (application, protocol):
            raise PeerBindingError(f"Unauthorized or unknown peer binding {name}")
        if name in self._ports:
            raise PeerBindingError(f"Peer binding already bound: {name}")
        try:
            adapter = plan.create(context)
            if any(port.links.driver is adapter.links.driver for port in self._ports.values()):
                raise PeerBindingError("One driver instance per binding required")
            self._ports[name] = adapter
        except Exception as exc:
            raise PeerBindingError(f"Cannot create peer port for {name}") from exc
        return adapter

    def check_bindings(self) -> None:
        missing = self._compiled.keys() - self._ports.keys()
        if missing:
            raise PeerBindingError(f"Unbound peer bindings: {sorted(missing)}")

    async def close(self) -> None:
        self._closed = True
        ports, self._ports = self._ports, {}
        results = await asyncio.gather(*(port.close() for port in ports.values()), return_exceptions=True)
        self._providers.clear()
        self._compiled.clear()
        for result in results:
            if isinstance(result, BaseException):
                raise PeerBindingError("Peer binding shutdown failed") from result
