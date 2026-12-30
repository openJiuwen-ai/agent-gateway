# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway assembly for Extensions V2: event bus, runtime and lifecycle.

The Gateway mirrors AgentServer's assembly: one process-wide object is built
from the resolved configuration, a startup failure disables the feature
instead of the Gateway, and shutdown releases every handler it registered.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_gateway.extensions_v2.config import GatewayExtensionConfig, load_gateway_config

if TYPE_CHECKING:
    from openjiuwen.core.events import ExtensionEventBus

    from agent_gateway.extensions_v2.runtime import GatewayRuntime
    from agent_gateway.extensions_v2.state import UiStateStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class GatewayAssembly:
    """Objects owned by one Gateway process for the lifetime of the channel."""

    bus: ExtensionEventBus
    runtime: GatewayRuntime
    store: UiStateStore


_ASSEMBLY: GatewayAssembly | None = None
_LOCK = asyncio.Lock()
_LOCAL_CLI: Any = None


async def install_gateway_extensions(
    channel: Any,
    config: GatewayExtensionConfig | Mapping[str, Any] | None = None,
) -> GatewayAssembly | None:
    """Assemble Extensions V2 once; a failure disables the feature, not the Gateway."""

    global _ASSEMBLY, _LOCAL_CLI
    async with _LOCK:
        if _ASSEMBLY is not None:
            return _ASSEMBLY
        try:
            settings = config if isinstance(config, GatewayExtensionConfig) else load_gateway_config(config)
            if settings.report_path is not None:
                from agent_gateway.common.extension_workspace import prepare_copied_extension_workspace

                await asyncio.to_thread(
                    prepare_copied_extension_workspace, settings.install_dir, settings.report_path,
                )
            if not settings.enabled:
                if settings.report_path is not None:
                    from agent_gateway.common.extension_packages import PreparedPackages
                    from agent_gateway.extensions_v2.manifest import DOMAIN_GATEWAY

                    diagnostics = PreparedPackages(settings.install_dir).diagnostics(settings.report_path)
                    diagnostics.set_startup_pending(DOMAIN_GATEWAY, False)
                logger.info("[GatewayExtensions] disabled by configuration")
                return None
            assembly = _build_assembly(channel, settings)
        except Exception:  # noqa: BLE001 - a bad config disables the feature, not the Gateway
            logger.exception("[GatewayExtensions] invalid configuration; extension features are unavailable")
            return None
        try:
            await assembly.runtime.start()
            _hook_disconnect(channel)
            _ASSEMBLY = assembly
            try:
                from agent_gateway.extensions_v2.management.local_cli import start_local_cli

                _LOCAL_CLI = await start_local_cli(assembly.runtime)
            except Exception:  # noqa: BLE001 - CLI unavailability must not disable the Gateway
                logger.exception("[GatewayExtensions] local CLI unavailable")
        except (Exception, asyncio.CancelledError) as exc:
            # The channel takes ownership only after installation returns.
            _ASSEMBLY = None
            cancelled = exc if isinstance(exc, asyncio.CancelledError) else None
            if cancelled is None:
                logger.exception("[GatewayExtensions] assembly failed; extension features are unavailable")
            error, cancelled = await _wait_for_close(assembly.runtime.shutdown(), cancelled)
            if error is not None:
                logger.warning("[GatewayExtensions] install rollback failed", exc_info=error)
            if cancelled is not None:
                raise cancelled
            return None
        logger.info("[GatewayExtensions] assembly ready")
        return assembly


async def _wait_for_close(
    operation: Awaitable[None], cancelled: asyncio.CancelledError | None = None,
) -> tuple[BaseException | None, asyncio.CancelledError | None]:
    """Finish one close, keeping its result separate from the caller's first cancellation."""
    closing = asyncio.gather(operation, return_exceptions=True)
    while not closing.done():
        try:
            await asyncio.shield(closing)
        except asyncio.CancelledError as exc:
            if cancelled is None:
                cancelled = exc
    (result,) = closing.result()
    return result if isinstance(result, BaseException) else None, cancelled


async def shutdown_gateway_extensions() -> None:
    """Stop the runtime and drop its handlers; idempotent."""

    global _ASSEMBLY, _LOCAL_CLI
    cli_error = runtime_error = cancelled = None
    async with _LOCK:
        assembly, _ASSEMBLY = _ASSEMBLY, None
        # Take the CLI reference in the same critical section: a concurrent install
        # may publish a new one while the old runtime is still closing.
        local_cli, _LOCAL_CLI = _LOCAL_CLI, None
        if local_cli is not None:
            cli_error, cancelled = await _wait_for_close(local_cli.close())
    if assembly is not None:
        runtime_error, cancelled = await _wait_for_close(assembly.runtime.shutdown(), cancelled)

    # Neither resource can be recovered by a later stop once it has been detached.
    failure: BaseException | None = cancelled
    for stage, error in (("CLI", cli_error), ("runtime", runtime_error)):
        if error is None:
            continue
        if failure is None:
            failure = error
        else:
            logger.warning("[GatewayExtensions] %s shutdown also failed: %s", stage, type(error).__name__)
    if failure is not None:
        raise failure


def get_gateway_assembly() -> GatewayAssembly | None:
    """Return the active assembly, or None when extensions are disabled."""

    return _ASSEMBLY


def get_extension_bus() -> ExtensionEventBus | None:
    """Return the Gateway bus, or None when extensions are disabled."""

    return _ASSEMBLY.bus if _ASSEMBLY is not None else None


def get_gateway_runtime() -> GatewayRuntime | None:
    """Return the active runtime, or None when extensions are disabled."""

    return _ASSEMBLY.runtime if _ASSEMBLY is not None else None


def _build_assembly(channel: Any, settings: GatewayExtensionConfig) -> GatewayAssembly:
    from agent_gateway.extensions_v2.runtime import GatewayRuntime

    runtime = GatewayRuntime(channel=channel, config=settings)
    return GatewayAssembly(bus=runtime.bus, runtime=runtime, store=runtime.store)


def _hook_disconnect(channel: Any) -> None:
    """Subscribe the runtime to the channel's disconnect callback once."""

    if getattr(channel, "_gateway_extensions_hooked", False):
        return
    register = getattr(channel, "on_disconnect", None)
    if not callable(register):
        return
    from agent_gateway.extensions_v2 import notify_gateway_connect, notify_gateway_disconnect

    register(notify_gateway_disconnect)
    connect = getattr(channel, "on_connect", None)
    if callable(connect):
        # Share the channel's announcement dedup: the same connection can also be
        # announced lazily by its first business frame.
        announce = getattr(channel, "announce_extensions_once", None)
        connect(announce if callable(announce) else notify_gateway_connect)
    setattr(channel, "_gateway_extensions_hooked", True)
