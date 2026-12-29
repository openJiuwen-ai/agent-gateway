# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway-side extension runtime.

One runtime owns one event bus for the Gateway process. It registers the
Gateway event types, runs the single allowed ``ops.build``, publishes USER
handlers from packages installed under the shared ``extension_pkgs`` and
exposes the trigger point used by ``WebChannel``.

The runtime is deliberately independent from ``jiuwenswarm.extensions_v2``:
it only depends on ``openjiuwen.core.events`` and its own modules.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import logging
import shutil
import time
import weakref
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from openjiuwen.core.events import (
    OPS_BUILD_EVENT_TYPE,
    Event,
    EventHandlerOps,
    ExtensionEventBus,
    HandlerLevel,
    HostPackageInstallRequest,
    PackageMetadata,
    SessionContext,
)
from openjiuwen.core.extension.schema.records import ActivePackageRecord

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.events.ops_impl.store import configure_store, store_call, unconfigure_store
from openjiuwen.core.extension import ExtensionFailure
from openjiuwen.core.extension.data import JsonStore
from openjiuwen.core.extension.data.json_values import valid_package_id

from agent_gateway.extensions_v2 import bootstrap
from agent_gateway.extensions_v2.builtin.router import GatewayLocalRouter, LocalRequest
from agent_gateway.extensions_v2.config import GatewayExtensionConfig
from agent_gateway.extensions_v2.loader import LoadedPackage, load_gateway_packages, release_package_modules
from agent_gateway.extensions_v2.registry import HandlerDeclaration
from agent_gateway.extensions_v2.models import (
    EVENT_GATEWAY_CONNECT,
    EVENT_GATEWAY_FRAME,
    EVENT_GATEWAY_HANDSHAKE,
    EVENT_GATEWAY_HEARTBEAT,
    EVENT_GATEWAY_RECONNECT,
    EVENT_GATEWAY_REQUEST,
    EVENT_GATEWAY_DISCONNECT,
    EVENT_GATEWAY_RESPONSE,
    EVENT_GATEWAY_STREAM,
    GatewayConnectInput,
    GatewayConnectOutput,
    GatewayDisconnectInput,
    GatewayFrameInput,
    GatewayFrameOutput,
    GatewayHandshakeInput,
    GatewayHandshakeOutput,
    GatewayHeartbeatInput,
    GatewayReconnectInput,
    GatewayReconnectOutput,
    GatewayRequestInput,
    GatewayRequestOutput,
    GatewayResponseInput,
    GatewayResponseOutput,
    GatewayRoute,
    GatewayStreamInput,
    GatewayStreamOutput,
    gateway_session_id,
)
from agent_gateway.extensions_v2.state import UiStateStore
from agent_gateway.extensions_v2.webui.registry import ActiveRenderRegistry
from agent_gateway.extensions_v2.webui.call_context import Caller, trusted_connection
from agent_gateway.extensions_v2.webui.models import RenderTarget
from agent_gateway.extensions_v2.webui.runtime import GatewayWebUIRuntime
from agent_gateway.extensions_v2.webui.transport import GatewayTransport
from agent_gateway.extensions_v2.webui.bridge import BrowserBridge
from agent_gateway.extensions_v2.webui.host_settings import HOST_METHODS
from agent_gateway.extensions_v2.webui.presentation_control import RESULT_METHOD
from agent_gateway.common.system_plugin_recovery import begin_system_plugin_recovery_session

if TYPE_CHECKING:
    from agent_gateway.extensions_v2.management.install_state import ExtensionInstallState

logger = logging.getLogger(__name__)


class GatewayHttpDenyInjectionError(RuntimeError):
    """A denied HTTP request could not be answered; the caller must fail the request."""


#: A frame must never be blocked by an extension for longer than this.
REQUEST_TIMEOUT_S = 5.0
CONNECT_TIMEOUT_S = 2.0
RECONNECT_TIMEOUT_S = 2.0
#: Outbound and streaming paths run on the hot path: keep budgets tiny.
RESPONSE_TIMEOUT_S = 0.05
STREAM_TIMEOUT_S = 0.01
FRAME_TIMEOUT_S = 0.005
HEARTBEAT_TIMEOUT_S = 0.05

#: Close codes an extension may request through ``ops.gateway.close``.
ALLOWED_CLOSE_CODES = frozenset({1000, 1001, 1008, 1011})
#: Largest ``event`` payload ``ops.gateway.send`` accepts.
MAX_OPS_EVENT_BYTES = 256 * 1024


def _has_pending_gateway_work(store: ExtensionInstallState) -> bool:
    """True while this host still has a copy to load or release."""

    packages, bundles = store.record_snapshot()
    if any(
        record.domain == "gateway"
        and (
            (record.enabled and record.status == "pending")
            or record.status == "uninstalling"
        )
        for record in packages
    ):
        return True
    return any(
        bundle.status == "uninstalling" or any(
            member.enabled and member.status == "pending" and member.domain == "gateway"
            for member in bundle.member_records
        )
        for bundle in bundles
    )


class GatewayRuntime:
    """Process-wide event bus, package registry and frame trigger point."""

    def __init__(self, *, channel: Any, config: GatewayExtensionConfig) -> None:
        self.channel = channel
        self.config = config
        self.bus = ExtensionEventBus()
        self.store = UiStateStore()
        # Persistent package data, separate from the in-process UiStateStore above.
        self.data_store = JsonStore(Path(config.data_dir) / "store")
        self._data_store_bound = False
        self.router = GatewayLocalRouter()
        self.webui = GatewayWebUIRuntime(
            bus=self.bus,
            transport=GatewayTransport(channel, generation=lambda package_id, generation: self.browser.frame_generation(
                package_id, generation)),
            caller_for=self.caller_for,
        )
        self._pending_build_ids: list[str] = []
        self._builtin_ids: list[str] = []
        # The published activation of each package, in publication order: the one record of what runs,
        # its handlers and its identity (S_01 invariant 13). Packages and handler counts derive from it.
        self._activations: dict[str, _Activation] = {}
        # Which activation each handler's Ops belongs to; detached tasks keep using them.
        self._ops_owner: weakref.WeakKeyDictionary[Any, _Activation] = weakref.WeakKeyDictionary()
        # Handler and data calls in flight per package, across activations (S_01 invariant 12).
        self._inflight: dict[str, int] = {}
        # Publication counter per package: the integer generation the shared install report records.
        self._generations: dict[str, int] = {}
        # Prepared switches not yet committed or aborted (S_01 section 3.2); shutdown ends them.
        self._prepared: set[PreparedPackage] = set()
        # Set for good by shutdown: nothing more is prepared, and a runtime does not start twice.
        self._closed = False
        self._management: Any = None
        self._package_retry_task: asyncio.Task[None] | None = None
        self._release_pending = False
        self._member_sync_stopping = False
        self._member_sync_tasks: set[asyncio.Task[list[Any]]] = set()
        self._package_sync_lock = asyncio.Lock()
        self._started = False
        self.browser = BrowserBridge(self)

    @property
    def registry(self) -> ActiveRenderRegistry:
        """Active render instances owned by the WebUI runtime."""

        return self.webui.registry

    # ── lifecycle ─────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Register events, run ``ops.build`` once and publish packages."""

        if self._started or self._closed or not self.config.enabled:
            return
        try:
            begin_system_plugin_recovery_session(
                self.config.install_dir,
                self.config.recovery_data_dir,
            )
        except Exception:  # noqa: BLE001 - recovery history must not block Gateway startup
            logger.warning(
                "[GatewayExtensions] could not create system plugin recovery startup record",
                exc_info=True,
            )
        bootstrap.register_event_types(self.bus, self)
        self._pending_build_ids.extend(bootstrap.register_build_handlers(self.bus, self))
        self._builtin_ids.extend(bootstrap.register_request_handlers(self.bus, self))
        self._bind_package_data()
        self.browser.splash_preferences.load()
        self.browser.appearance_order.load()
        await self.bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
        # The bus freezes build handlers here, even if a later startup step fails.
        self._pending_build_ids.clear()
        if self.config.report_path is not None or self.packages.prepared_packages.prepared:
            await self.packages.init(host_version=_host_version())
            from agent_gateway.extensions_v2.management import containers

            containers.register_active_managed_roots(self.packages)
            reports = await self.packages.load_installed()
            failed = [report for report in reports if report.status != "SUCCESS"]
            if failed:
                logger.warning(
                    "[GatewayExtensions] %d package(s) did not start: %s",
                    len(failed),
                    ", ".join(report.package_id for report in failed),
                )
            # Recovery loads members through the same sync path as install, but
            # must not delay the channel becoming available.
            if self.config.report_path is not None:
                self.request_member_sync()
        else:
            for package in load_gateway_packages(self.config.install_dir):
                try:
                    self.publish(package)
                except Exception as exc:  # noqa: BLE001 - one bad package must not block startup
                    logger.warning(
                        "[GatewayExtensions] skip package %s at startup: %s",
                        package.package_id,
                        exc,
                    )
        await self.browser.transfers.purge(tuple(self._activations))
        self._started = True
        logger.info(
            "[GatewayExtensions] started: packages=%d handlers=%d install_dir=%s",
            len(self._activations),
            self.user_handler_count,
            self.config.install_dir,
        )

    async def shutdown(self) -> None:
        """Unregister mutable handlers and drop in-process state."""

        await self._stop_member_sync()
        if self._management is not None:
            try:
                await self._management.begin_shutdown()
            except Exception as exc:  # noqa: BLE001 - shutdown must keep going
                logger.warning("[GatewayExtensions] cannot mark the install report stopping: %s", exc)
        # No switch is prepared from here on, and one prepared earlier can no longer commit.
        self._closed = True
        for prepared in self._prepared:
            prepared.activation.release()
        self._prepared.clear()
        user_ids = [handler_id for activation in self._activations.values() for handler_id in activation.registered]
        for handler_id in (*user_ids, *self._pending_build_ids, *self._builtin_ids):
            try:
                self.bus.unregister_event_handler(handler_id)
            except Exception as exc:  # noqa: BLE001 - shutdown must keep going
                logger.warning("[GatewayExtensions] failed to unregister %s: %s", handler_id, exc)
        self._pending_build_ids.clear()
        self._builtin_ids.clear()
        for activation in self._activations.values():
            activation.release()
        self._activations.clear()
        self.browser.presentations.invalidate()
        await self.browser.settle()
        await self.browser.close()
        await self.webui.shutdown()
        self.store.clear()
        if self._data_store_bound:
            unconfigure_store(self.bus)
            self._data_store_bound = False
        self.browser.connections.clear()
        self.browser.appearance.clear()
        self.browser.transfers.clear()
        if self._management is not None:
            try:
                await self._management.close()
            except Exception as exc:  # noqa: BLE001 - a broken report must not block shutdown
                logger.warning("[GatewayExtensions] cannot release the install report: %s", exc)
        self._started = False

    @property
    def active(self) -> bool:
        """True when at least one USER handler may observe a frame."""

        return self._started and self.config.enabled and self.user_handler_count > 0

    @property
    def user_handler_count(self) -> int:
        """Number of published USER handlers; BUILTIN handlers never count."""

        return sum(len(activation.registered) for activation in self._activations.values())

    def has_user_handler(self, event_type: str) -> bool:
        """True when one published package declared a USER handler for ``event_type``.

        The transport-boundary events sit on hot paths; skipping them when nobody
        observes the specific type keeps the native path as cheap as before.
        """

        return any(
            declaration.event_type == event_type
            for activation in self._activations.values()
            for declaration in activation.package.handlers
        )

    @property
    def packages(self) -> Any:
        """Package management over the shared store (lazy, import-cycle free)."""

        if self._management is None:
            from agent_gateway.extensions_v2.management import GatewayPackageManager

            self._management = GatewayPackageManager(
                self,
                self.config.install_dir,
                recovery_data_dir=self.config.recovery_data_dir,
                report_path=self.config.report_path,
                poll_interval=self.config.poll_interval,
                dependency_timeout=self.config.dependency_timeout,
                lock_timeout=self.config.lock_timeout,
            )
        return self._management

    async def connection_id(self, ws: Any) -> str:
        """Public connection id used by package-management frames."""

        return await self._connection_id(ws)

    # ── container member sync (local, independent of the AgentServer) ─────

    async def _stop_member_sync(self) -> None:
        """Stop admission before taking the snapshot of runtime-owned work."""
        self._member_sync_stopping = True
        tasks = list(self._member_sync_tasks)
        if self._package_retry_task is not None:
            tasks.append(self._package_retry_task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # Web and CLI callers own their requests. Wait only for the current sync to exit.
        async with self._package_sync_lock:
            self._package_retry_task = None
            self._release_pending = False

    def request_member_sync(self) -> asyncio.Task[list[Any]]:
        """Run independently of the caller; requests during shutdown finish cancelled."""
        task = asyncio.create_task(self._recover_container_members())
        if not self._member_sync_stopping:
            self._member_sync_tasks.add(task)
            task.add_done_callback(self._member_sync_tasks.discard)
        return task

    async def _recover_container_members(self) -> list[Any]:
        """Reconcile at startup or after an enable; shutdown owns cancellation."""

        if self._member_sync_stopping:
            raise asyncio.CancelledError
        try:
            return await self.sync_container_members()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - recovery must not affect availability
            logger.warning("[GatewayExtensions] container recovery failed", exc_info=True)
            return []

    async def sync_container_members(self, *, schedule: bool = True) -> list[Any]:
        """Load or unload Gateway members through local package events."""

        if self._member_sync_stopping:
            return []
        async with self._package_sync_lock:
            if self._member_sync_stopping:
                return []
            return await self._sync_container_members(schedule=schedule)

    async def _sync_container_members(self, *, schedule: bool) -> list[Any]:
        from agent_gateway.extensions_v2.management import containers
        from agent_gateway.extensions_v2.management.install_state import ExtensionInstallState

        self._release_pending = False
        store = ExtensionInstallState.for_install_dir(self.config.install_dir)
        if self.packages.startup_pending:
            if self.packages.local_startup_pending:
                logger.debug("[GatewayExtensions] deferring member sync until local startup completes")
                return []
            logger.debug("[GatewayExtensions] deferring loads while the peer resolves startup conflicts")
            self._release_pending = await containers.sync_removals(self.packages, store)
            if schedule and (self._release_pending or _has_pending_gateway_work(store)):
                self._schedule_package_retry()
            return []

        async def trigger(operation: str, package_id: str, version: str, container_id: str, container_version: str):
            return await self.bus.trigger(
                Event(
                    "package.install",
                    HostPackageInstallRequest(
                        package_id=package_id,
                        version=version,
                        operation=operation,
                        container_id=container_id,
                        container_version=container_version,
                    ),
                )
            )

        results = await containers.sync_members(self.packages, store, trigger)
        loaded = [
            str(getattr(item, "package_id", ""))
            for item in results
            if getattr(item, "status", "") == "success"
        ]
        if loaded:
            try:
                from agent_gateway.extensions_v2.management.notifications import notify_installed

                await notify_installed(self, loaded)
            except Exception:  # noqa: BLE001 - UI notification does not undo a loaded member
                logger.warning("[GatewayExtensions] member load notification failed", exc_info=True)
        if schedule and _has_pending_gateway_work(store):
            self._schedule_package_retry()
        return results

    def _schedule_package_retry(self) -> None:
        """Retry pending Gateway members without blocking the caller."""

        task = self._package_retry_task
        if self._member_sync_stopping or (task is not None and not task.done()):
            return

        async def loop() -> None:
            deadline = time.monotonic() + float(self.config.dependency_timeout)
            delay = 0.5
            try:
                while time.monotonic() < deadline:
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 5.0)
                    await self.sync_container_members(schedule=False)
                    from agent_gateway.extensions_v2.management.install_state import ExtensionInstallState

                    store = ExtensionInstallState.for_install_dir(self.config.install_dir)
                    if not self._release_pending and not _has_pending_gateway_work(store):
                        return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - retry is best effort
                logger.warning("[GatewayExtensions] package retry failed", exc_info=True)
            finally:
                self._package_retry_task = None

        self._package_retry_task = asyncio.create_task(loop())

    # ── package publication ───────────────────────────────────────────────

    def publish(self, package: LoadedPackage) -> None:
        """Publish one loaded package, replacing its running version.

        Equivalent to :meth:`prepare` followed by :meth:`commit`; callers that must
        act between the two (management closes the running splash) use them directly.
        """

        prepared = self.prepare(package)
        try:
            self.commit(prepared)
        except BaseException:
            self.abort(prepared)
            raise

    def prepare(self, package: LoadedPackage) -> PreparedPackage:
        """Validate a package and check that every handler can be registered, changing nothing.

        The check registers a placeholder for each handler and removes the batch again in the
        same synchronous step, so no event chain can match it and no package code runs. The
        caller owns the result: it either commits or aborts it, and shutdown ends it.

        Raises:
            ExtensionFailure: The runtime has shut down.
            Exception: Validation or registration failed; the package's modules are released.
        """

        try:
            if self._closed:
                raise ExtensionFailure(StatusCode.EXTENSION_LOAD_FAILED, reason="the runtime has shut down")
            self.browser.validate_package(package)
            self._drop_handlers(self._register_batch(package, lambda declaration: _pass_on))
        except Exception:
            release_package_modules(package)
            raise
        activation = _Activation(package, uuid4().hex, application=self.browser.is_application_package(package),
                                 ops_owner=self._ops_owner, inflight=self._inflight)
        prepared = PreparedPackage(package, activation)
        self._prepared.add(prepared)
        return prepared

    def commit(self, prepared: PreparedPackage) -> None:
        """Replace the running version by a prepared one in one synchronous step.

        The new batch is registered before the old one is dropped, with no await in between:
        a chain matched before this step holds only the old handlers, one matched after it
        only the new ones (agent-core ``replace_published``).

        Raises:
            ExtensionFailure: The switch was aborted or the runtime shut down after it was prepared.
            Exception: Registering the new batch failed; the running version is untouched.
            The caller aborts the prepared package in both cases.
        """

        if prepared not in self._prepared:
            raise ExtensionFailure(
                StatusCode.EXTENSION_LOAD_FAILED, reason="the prepared switch ended before it was committed",
            )
        package, activation = prepared.package, prepared.activation
        registered = self._register_batch(package, lambda declaration: _async_handler(declaration.handler, activation))
        self._prepared.discard(prepared)
        self.unpublish(package.package_id)
        activation.registered = registered
        self._activations[package.package_id] = activation
        self._generations[package.package_id] = self._generations.get(package.package_id, 0) + 1
        self.browser.published(package.package_id)

    def abort(self, prepared: PreparedPackage) -> None:
        """Drop a prepared package that will not be committed; the running version is untouched."""

        self._prepared.discard(prepared)
        prepared.activation.release()

    def _register_batch(self, package: LoadedPackage,
                        handler_for: Callable[[HandlerDeclaration], Callable[..., Any]]) -> tuple[str, ...]:
        """Register one handler per declaration, all or nothing.

        Raises:
            Exception: A registration failed; the handlers registered so far are dropped.
        """

        metadata = PackageMetadata(
            package_id=package.package_id,
            package_version=package.version,
            root=package.root,
        )
        registered: list[str] = []
        for declaration in package.handlers:
            try:
                handler_id = self.bus.register_event_handler(
                    declaration.event_type,
                    handler_for(declaration),
                    declaration.match_pattern,
                    HandlerLevel.USER,
                    package_metadata=metadata,
                )
            except Exception as exc:  # noqa: BLE001 - roll the batch back as a whole
                logger.warning(
                    "[GatewayExtensions] package %s cannot register %s: %s",
                    package.package_id,
                    declaration.event_type,
                    exc,
                )
                self._drop_handlers(registered)
                raise
            registered.append(handler_id)
        return tuple(registered)

    def unpublish(self, package_id: str) -> bool:
        """Release every handler of one package and drop its active record."""

        activation = self._activations.pop(package_id, None)
        if activation is None:
            return False
        self._drop_handlers(activation.registered)
        activation.release()
        # The release frames keep the generation of the record being dropped: the browser
        # still holds that declaration, so a clear without it would be rejected (S_06).
        generation = activation.generation if activation.package.client else None
        self.browser.released(package_id, generation=generation)
        return True

    def _drop_handlers(self, registered: Sequence[str]) -> None:
        """Unregister handler ids; a stale id is logged and the rest still go."""

        for handler_id in registered:
            try:
                self.bus.unregister_event_handler(handler_id)
            except Exception as exc:  # noqa: BLE001 - a stale id must not block the rest
                logger.warning("[GatewayExtensions] cannot unregister %s: %s", handler_id, exc)

    # ── package store and data ────────────────────────────────────────────

    def current_activation(self, package_id: str) -> _Activation | None:
        """The published activation of ``package_id``, the one source of activation identity."""

        return self._activations.get(package_id)

    def current_activations(self) -> tuple[_Activation, ...]:
        """Every published activation."""

        return tuple(self._activations.values())

    def is_current(self, activation: _Activation) -> bool:
        """The one test of activation currency: ``activation`` is still the published one of its package."""

        return self._activations.get(activation.package_id) is activation

    def caller_for(self, ops: EventHandlerOps | None) -> Caller | None:
        """Resolve the activation that issued ``ops`` (also from a detached task) as a host caller."""

        activation = self._ops_owner.get(ops) if ops is not None else None
        if activation is None:
            return None
        connection_id = trusted_connection(ops)

        def current(target: RenderTarget | None = None) -> bool:
            if not self.is_current(activation):
                return False
            if target is None:
                return True
            lookup = getattr(self.channel, "ws_by_id", None)
            ws = lookup(connection_id) if callable(lookup) else None
            return (target.package_id == activation.package_id and bool(connection_id)
                    and (not target.connection_id or target.connection_id == connection_id)
                    and ws is not None and not getattr(ws, "closed", False))

        return Caller(activation, connection_id, current)

    def _bind_package_data(self) -> None:
        """Bind the package store before ``ops.build``.

        The bus already carries agent-core's ``store.*`` events and the
        ``ops.store`` / ``ops.package`` namespaces; they need a bound store.
        """

        if not self._data_store_bound:
            configure_store(
                self.bus, self.data_store, begin_calls=self._begin_data_calls, end_calls=self._end_data_calls,
            )
            self._data_store_bound = True

    def _begin_data_calls(self, package_ids: Sequence[str], ops: Any = None) -> None:
        """Admit one data call per package from Ops of its current activation (S_01 invariant 12).

        Raises:
            ExtensionFailure: The Ops belong to a released activation or another package.
        """

        owner = self._ops_owner.get(ops) if ops is not None else None
        for package_id in package_ids:
            if owner is None or self._activations.get(package_id) is not owner:
                raise ExtensionFailure(
                    StatusCode.EVENTS_OPS_INVALID, reason="the package activation that issued these ops has ended",
                )
        for package_id in package_ids:
            _count(self._inflight, package_id, 1)

    def _end_data_calls(self, package_ids: Sequence[str]) -> None:
        """Finish the data calls admitted by :meth:`_begin_data_calls`."""

        for package_id in package_ids:
            _count(self._inflight, package_id, -1)

    @contextmanager
    def package_data_call(self, package_id: str, ops: Any) -> Iterator[None]:
        """Count a Gateway data operation such as ``ops.data.root()`` like a store call."""

        with store_call(self.bus, package_id, ops):
            yield

    @contextmanager
    def package_io_call(self, activation: _Activation) -> Iterator[None]:
        """Keep host-mediated file work of a current activation busy through cleanup.

        Raises:
            ExtensionFailure: The activation is no longer the published one.
        """
        if not self.is_current(activation):
            raise ExtensionFailure(StatusCode.EVENTS_OPS_INVALID, reason="the file operation's activation has ended")
        _count(self._inflight, activation.package_id, 1)
        try:
            yield
        finally:
            self._end_data_calls((activation.package_id,))

    def stop_package(self, package_id: str) -> bool:
        """Unpublish a package that is about to be uninstalled.

        Raises:
            ExtensionFailure: ``EXTENSION_PACKAGE_BUSY`` while a handler or data
                call of the package is still running; nothing is unregistered.
        """

        self.require_idle(package_id)
        return self.unpublish(package_id)

    def require_idle(self, package_id: str) -> None:
        """Raise ``EXTENSION_PACKAGE_BUSY`` while the package has calls in flight.

        Handlers of an activation that a reload already replaced still count.
        """

        if self._inflight.get(package_id, 0):
            raise ExtensionFailure(
                StatusCode.EXTENSION_PACKAGE_BUSY, package_id=package_id,
                reason="in-flight calls remain; uninstall stops without unregistering",
            )

    def is_active_package(self, package_id: str) -> bool:
        """True when ``package_id`` is currently published."""

        return package_id in self._activations

    def package_data_dir(self, package_id: str) -> Path:
        """Return ``<data_dir>/packages/<package_id>`` without creating it.

        Raises:
            ValueError: The id is invalid or a directory on the path is a symlink.
        """

        if not valid_package_id(package_id):
            raise ValueError("invalid package id")
        base = Path(self.config.data_dir)
        directory = base / "packages" / package_id
        for path in (base, base / "packages", directory):
            if path.is_symlink():
                raise ValueError("package data path must not be a symlink")
        return directory

    async def cleanup_package_data(self, package_id: str) -> None:
        """Delete the store and data directory of an uninstalled package."""

        # This package's ticket directories are deleted in the background; let those finish first.
        await self.browser.transfers.settle_package(package_id)
        await self.data_store.cleanup_package(package_id, reason="uninstall")
        directory = self.package_data_dir(package_id)
        if directory.exists():
            await asyncio.to_thread(shutil.rmtree, directory)
        # Host settings about the package share its data lifecycle (S_10 section 4).
        self.browser.splash_preferences.forget(package_id)
        self.browser.appearance_order.forget(package_id)

    def active_packages(self) -> tuple[LoadedPackage, ...]:
        """Return the packages currently published on this runtime."""

        return tuple(activation.package for activation in self._activations.values())

    def active_package_records(self) -> tuple[ActivePackageRecord, ...]:
        """Facts used by install and dependency validation."""

        return tuple(
            ActivePackageRecord(
                package_id=activation.package.package_id,
                version=activation.package.version,
                root=activation.package.root,
                generation=self._generations.get(activation.package_id, 1),
                requires_packages=activation.package.requires_packages,
                domain=activation.package.domain,
            )
            for activation in self._activations.values()
        )

    def active_record(self, package_id: str) -> ActivePackageRecord | None:
        """Return one published package record, if any."""

        for record in self.active_package_records():
            if record.package_id == package_id:
                return record
        return None

    def inflight_count(self, package_id: str) -> int:
        """Handlers and data calls of one package currently executing."""

        return self._inflight.get(package_id, 0)

    def published_handlers(self, package_id: str) -> list[str]:
        """Event types registered by one active package."""

        activation = self._activations.get(package_id)
        if activation is None:
            return []
        return [declaration.event_type for declaration in activation.package.handlers]

    # ── trigger point: gateway.handshake ──────────────────────────────────

    async def handshake(
        self,
        *,
        path: str,
        headers: Mapping[str, str] | None = None,
        query: Mapping[str, str] | None = None,
        remote_addr: str = "",
        channel_id: str | None = None,
        transport: str = "websocket",
    ) -> GatewayHandshakeOutput | None:
        """Run one Upgrade attempt through ``gateway.handshake``.

        Returns the decision, or ``None`` when no USER handler takes an
        opinion (or the chain fails). ``None`` means the caller keeps the V1
        hook path, never "allow" on its own.
        """

        if not self.active:
            return None
        request = GatewayHandshakeInput(
            path=path,
            headers=_normalized_headers(headers),
            query=_text_mapping(query),
            remote_addr=remote_addr,
            channel_id=channel_id or self._channel_id(),
            transport=transport,
        )
        try:
            result = await asyncio.wait_for(
                self.bus.trigger(
                    Event(EVENT_GATEWAY_HANDSHAKE, request),
                    SessionContext(
                        gateway_session_id("handshake"),
                        None,
                        {
                            "channel_id": request.channel_id,
                            "transport": request.transport,
                            "entry": "handshake",
                        },
                    ),
                ),
                timeout=REQUEST_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[GatewayExtensions] gateway.handshake timed out after %.1fs: channel=%s",
                REQUEST_TIMEOUT_S,
                request.channel_id,
            )
            return None
        except Exception as exc:  # noqa: BLE001 - a broken chain falls back to V1
            logger.warning("[GatewayExtensions] gateway.handshake failed: %s", exc)
            return None
        if not isinstance(result, GatewayHandshakeOutput):
            return None
        return result

    # ── trigger point: gateway.request ────────────────────────────────────

    async def intercept(
        self,
        ws: Any,
        req_id: str,
        method: str,
        params: Mapping[str, Any],
        headers: Mapping[str, str] | None = None,
        *,
        request_context: Mapping[str, Any] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Run one inbound frame through ``gateway.request``.

        ``headers`` mirrors ``request_context.headers`` of the browser frame:
        USER handlers validate credentials from it.

        Returns ``(visited, params)``. ``visited=True`` means the frame was
        answered locally and the native dispatch must be skipped; otherwise the
        returned params continue to the existing path unchanged.
        """

        platform = self._started and self.browser.is_platform_frame(method, params)
        # Host methods are answered by the Gateway even without USER handlers (S_10 section 3).
        host_method = method in HOST_METHODS or method == RESULT_METHOD
        host = self._started and (host_method or self.browser.is_presentation_mount(method, params))
        if not self.active and not platform and not host:
            return False, dict(params)
        connection_id = await self._connection_id(ws)
        if not connection_id:
            return False, dict(params)
        connection_context = getattr(ws, "_jiuwen_connection_context", None)
        request = GatewayRequestInput(
            method=method,
            params=MappingProxyType(dict(params)),
            session_id=_session_of(params),
            connection_id=connection_id,
            user_id=self._user_id(ws),
            channel_id=self._channel_id(),
            headers=_normalized_headers(headers if headers is not None else (request_context or {}).get("headers")),
            request_context=MappingProxyType(dict(request_context or {})),
            request_id=req_id,
            routing=self._routing_identity(ws),
            entry="ws_frame",
            connection_context=(
                MappingProxyType(dict(connection_context))
                if isinstance(connection_context, Mapping)
                else MappingProxyType({})
            ),
        )
        if platform:
            # Host lifecycle frames carry no user input and bypass request policy (S_09).
            payload = await self.browser.platform_frame(request, self._session_context(request))
            await self._respond(ws, req_id, ok=True, payload=payload)
            return True, dict(params)
        try:
            if self.browser.enabled:
                await self.browser.connect(ws, connection_id)
            result = await asyncio.wait_for(
                self.bus.trigger(
                    Event(EVENT_GATEWAY_REQUEST, request),
                    self._session_context(request),
                ),
                timeout=REQUEST_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[GatewayExtensions] gateway.request timed out after %.1fs: method=%s ws_id=%s",
                REQUEST_TIMEOUT_S,
                method,
                connection_id,
            )
            return False, dict(params)
        except Exception as exc:  # noqa: BLE001 - a broken chain must not break the frame
            logger.warning("[GatewayExtensions] gateway.request failed: method=%s err=%s", method, exc)
            return False, dict(params)
        return await self._apply(ws, req_id, request, result)

    # ── trigger points: transport boundary ────────────────────────────────

    async def connect(
        self,
        ws: Any,
        *,
        session_id: str | None = None,
        user_id: str | None = None,
        app_id: str = "default",
        agent_mode: str = "agent",
        agent_id: str = "default",
        remote: str = "",
        path: str = "",
        query: Mapping[str, str] | None = None,
        auth_session_id: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> GatewayConnectOutput | None:
        """Run one registered connection through ``gateway.connect`` before ``connection.ack``."""

        if not self.active or not self.has_user_handler(EVENT_GATEWAY_CONNECT):
            return None
        connection_id = await self._connection_id(ws)
        if not connection_id:
            return None
        request = GatewayConnectInput(
            connection_id=connection_id,
            session_id=session_id,
            user_id=user_id if user_id is not None else self._user_id(ws),
            app_id=app_id,
            agent_mode=agent_mode,
            agent_id=agent_id,
            remote=remote,
            path=path,
            query=MappingProxyType(dict(query or {})),
            auth_session_id=auth_session_id,
            headers=_normalized_headers(headers),
        )
        verdict = await self._trigger_output(
            EVENT_GATEWAY_CONNECT,
            request,
            GatewayConnectOutput,
            CONNECT_TIMEOUT_S,
            {"connection_id": connection_id, "user_id": request.user_id, "path": path},
        )
        if verdict is not None and isinstance(verdict.context, Mapping):
            # Written once per connection; later ``gateway.request`` frames read it.
            setattr(ws, "_jiuwen_connection_context", dict(verdict.context))
        return verdict

    async def response(
        self,
        ws: Any,
        *,
        kind: str,
        request_id: str = "",
        method: str | None = None,
        session_id: str | None = None,
        ok: bool = True,
        payload: Mapping[str, Any] | None = None,
        error: str | None = None,
        code: str | None = None,
        stream_id: str | None = None,
        seq: int | None = None,
    ) -> GatewayResponseOutput | None:
        """Let extensions observe or rewrite one outbound ``res``/``event`` frame."""

        if not self.active or not self.has_user_handler(EVENT_GATEWAY_RESPONSE):
            return None
        connection_id = str(getattr(ws, "_jiuwen_ws_id", "") or "")
        if not connection_id:
            return None
        request = GatewayResponseInput(
            connection_id=connection_id,
            kind=kind,
            request_id=request_id,
            method=method,
            session_id=session_id,
            user_id=self._user_id(ws),
            ok=ok,
            payload=MappingProxyType(dict(payload or {})),
            error=error,
            code=code,
            stream_id=stream_id,
            seq=seq,
        )
        return await self._trigger_output(
            EVENT_GATEWAY_RESPONSE,
            request,
            GatewayResponseOutput,
            RESPONSE_TIMEOUT_S,
            {"connection_id": connection_id, "user_id": request.user_id, "kind": kind, "request_id": request_id},
        )

    async def frame(
        self,
        ws: Any,
        *,
        size_bytes: int,
        preview: str = "",
        remote: str = "",
    ) -> GatewayFrameOutput | None:
        """Run one raw frame through ``gateway.frame`` before JSON parsing."""

        if not self.active or not self.has_user_handler(EVENT_GATEWAY_FRAME):
            return None
        connection_id = str(getattr(ws, "_jiuwen_ws_id", "") or "")
        if not connection_id:
            return None
        request = GatewayFrameInput(
            connection_id=connection_id,
            size_bytes=int(size_bytes),
            preview=preview,
            remote=remote,
        )
        return await self._trigger_output(
            EVENT_GATEWAY_FRAME,
            request,
            GatewayFrameOutput,
            FRAME_TIMEOUT_S,
            {"connection_id": connection_id, "user_id": self._user_id(ws)},
        )

    async def stream(
        self,
        connection_id: str,
        *,
        event: str,
        payload: Mapping[str, Any] | None = None,
        session_id: str | None = None,
        done: bool = False,
        chunk_index: int = 0,
        method: str | None = None,
    ) -> GatewayStreamOutput | None:
        """Run one streamed chat chunk through ``gateway.stream``."""

        if not self.active or not self.has_user_handler(EVENT_GATEWAY_STREAM):
            return None
        if not str(connection_id or "").strip():
            # Frames routed outside a browser connection (HTTP/SSE projection)
            # have no connection to scope the event to.
            return None
        request = GatewayStreamInput(
            connection_id=str(connection_id or ""),
            session_id=session_id,
            event=event,
            chunk_index=int(chunk_index),
            delta=MappingProxyType(dict(payload or {})),
            done=bool(done),
            method=method,
        )
        metadata: dict[str, object] = {"connection_id": request.connection_id, "event": event}
        owner = self._connection_by_id(request.connection_id)
        if owner is not None:
            owner_id = self._user_id(owner)
            if owner_id:
                metadata["user_id"] = owner_id
        return await self._trigger_output(
            EVENT_GATEWAY_STREAM,
            request,
            GatewayStreamOutput,
            STREAM_TIMEOUT_S,
            metadata,
        )

    async def reconnect(
        self,
        ws: Any,
        *,
        previous_connection_id: str = "",
        user_id: str | None = None,
        session_id: str | None = None,
        path: str = "",
        query: Mapping[str, str] | None = None,
    ) -> GatewayReconnectOutput | None:
        """Run a rebinding connection through ``gateway.reconnect`` before registration."""

        if not self.active or not self.has_user_handler(EVENT_GATEWAY_RECONNECT):
            return None
        connection_id = await self._connection_id(ws)
        if not connection_id:
            return None
        request = GatewayReconnectInput(
            connection_id=connection_id,
            previous_connection_id=previous_connection_id,
            user_id=user_id if user_id is not None else self._user_id(ws),
            session_id=session_id,
            path=path,
            query=MappingProxyType(dict(query or {})),
        )
        return await self._trigger_output(
            EVENT_GATEWAY_RECONNECT,
            request,
            GatewayReconnectOutput,
            RECONNECT_TIMEOUT_S,
            {"connection_id": connection_id, "user_id": request.user_id, "session_id": session_id or ""},
        )

    async def heartbeat(self, request: GatewayHeartbeatInput) -> None:
        """Observe one heartbeat relay; the native broadcast is never affected."""

        if not self.active or not self.has_user_handler(EVENT_GATEWAY_HEARTBEAT):
            return
        try:
            await asyncio.wait_for(
                self.bus.trigger(
                    Event(EVENT_GATEWAY_HEARTBEAT, request),
                    SessionContext(
                        gateway_session_id(request.connection_id),
                        None,
                        {"connection_id": request.connection_id},
                    ),
                ),
                timeout=HEARTBEAT_TIMEOUT_S,
            )
        except Exception as exc:  # noqa: BLE001 - observation only
            logger.warning("[GatewayExtensions] gateway.heartbeat failed: %s", exc)

    async def _trigger_output(
        self,
        event_type: str,
        request: Any,
        expected: type,
        timeout: float,
        metadata: Mapping[str, object],
    ) -> Any:
        connection_id = str(getattr(request, "connection_id", "") or "")
        try:
            result = await asyncio.wait_for(
                self.bus.trigger(
                    Event(event_type, request),
                    SessionContext(gateway_session_id(connection_id), None, dict(metadata)),
                ),
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001 - fail open to the native path
            logger.warning("[GatewayExtensions] %s failed, keeping native path: %s", event_type, exc)
            return None
        return result if isinstance(result, expected) else None

    # ── Ops support ───────────────────────────────────────────────────────

    def connection_views(self, user_id: str | None = None) -> list[dict[str, Any]]:
        """Read-only snapshot of online connections, scoped to one user when given."""

        clients = getattr(self.channel, "clients", None)
        if not isinstance(clients, (set, frozenset, list, tuple)):
            return []
        views: list[dict[str, Any]] = []
        for ws in list(clients):
            if getattr(ws, "closed", False):
                continue
            connection_id = str(getattr(ws, "_jiuwen_ws_id", "") or "")
            if not connection_id:
                continue
            owner = self._user_id(ws)
            if user_id and owner != user_id:
                continue
            routing = getattr(ws, "_web_routing", None)
            routing = routing if isinstance(routing, Mapping) else {}
            views.append({
                "connection_id": connection_id,
                "user_id": owner,
                "session_id": getattr(ws, "_jiuwen_initial_sid", None),
                "app_id": routing.get("app_id") or getattr(ws, "_jiuwen_app_id", None),
                "agent_mode": routing.get("agent_mode"),
                "agent_id": routing.get("agent_id"),
            })
        return views

    def connection_identity(self, connection_id: str | None) -> dict[str, Any]:
        """Return the identity of an online connection; an unknown id is never given a caller's identity."""

        wanted = str(connection_id or "")
        ws = self._connection_by_id(wanted) if wanted else None
        if ws is None:
            return {
                "connection_id": wanted,
                "user_id": None,
                "claims": {},
                "found": False,
                "identity_source": "none",
            }
        claims = getattr(ws, "verified_claims", None)
        verified_user = getattr(ws, "verified_user_id", None)
        verified = isinstance(verified_user, str) and bool(verified_user.strip())
        return {
            "connection_id": wanted,
            "user_id": self._user_id(ws),
            "claims": dict(claims) if isinstance(claims, Mapping) else {},
            "found": True,
            "identity_source": "verified" if verified else "upstream-declared",
        }

    async def send_connection_event(
        self,
        connection_id: str,
        event: str,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Push one ``event`` frame to an online connection; ``res`` frames are not allowed."""

        ws = self._connection_by_id(connection_id)
        if ws is None or getattr(ws, "closed", False):
            return {"ok": False, "code": "CONNECTION_NOT_FOUND"}
        if not isinstance(event, str) or not event.strip():
            return {"ok": False, "code": "INVALID_EVENT"}
        try:
            body = dict(payload or {})
        except (TypeError, ValueError):
            return {"ok": False, "code": "INVALID_PAYLOAD"}
        try:
            encoded = json.dumps(body, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return {"ok": False, "code": "INVALID_PAYLOAD"}
        if len(encoded.encode("utf-8")) > MAX_OPS_EVENT_BYTES:
            return {"ok": False, "code": "PAYLOAD_TOO_LARGE"}
        sender = getattr(self.channel, "send_event", None)
        if not callable(sender):
            return {"ok": False, "code": "UNSUPPORTED"}
        await sender(ws, event.strip(), body)
        return {"ok": True, "code": None}

    async def close_connection(self, connection_id: str, code: int = 1000, reason: str = "") -> dict[str, Any]:
        """Close one online connection through an allowed close code."""

        ws = self._connection_by_id(connection_id)
        if ws is None or getattr(ws, "closed", False):
            return {"ok": False, "code": "CONNECTION_NOT_FOUND"}
        try:
            close_code = int(code)
        except (TypeError, ValueError):
            return {"ok": False, "code": "INVALID_CLOSE_CODE"}
        if close_code not in ALLOWED_CLOSE_CODES:
            return {"ok": False, "code": "INVALID_CLOSE_CODE"}
        close = getattr(ws, "close", None)
        if not callable(close):
            return {"ok": False, "code": "UNSUPPORTED"}
        logger.info(
            "[GatewayExtensions] ops.gateway.close connection_id=%s close_code=%s",
            connection_id,
            close_code,
        )
        await close(code=close_code, reason=str(reason or ""))
        return {"ok": True, "code": None}

    def _connection_by_id(self, connection_id: str | None) -> Any | None:
        key = str(connection_id or "").strip()
        if not key:
            return None
        lookup = getattr(self.channel, "ws_by_id", None)
        if callable(lookup):
            try:
                return lookup(key)
            except Exception:  # noqa: BLE001 - an unavailable registry means "not online"
                return None
        clients = getattr(self.channel, "clients", None)
        if isinstance(clients, (set, frozenset, list, tuple)):
            for ws in clients:
                if str(getattr(ws, "_jiuwen_ws_id", "") or "") == key:
                    return ws
        return None

    async def _apply(
        self,
        ws: Any,
        req_id: str,
        request: GatewayRequestInput,
        result: object,
    ) -> tuple[bool, dict[str, Any]]:
        params = dict(request.params)
        if not isinstance(result, GatewayRequestOutput):
            return False, params
        route = GatewayRoute.parse(result.route)
        if route is None or route is GatewayRoute.FORWARD:
            if isinstance(result.params, Mapping):
                return False, dict(result.params)
            return False, params
        if route is GatewayRoute.CONSUME:
            await self._respond(ws, req_id, ok=True, payload=result.response)
            return True, params
        if route is GatewayRoute.DENY:
            await self._respond(ws, req_id, ok=False, error=result.error)
            return True, params
        await self._answer_locally(ws, req_id, request)
        return True, params

    async def intercept_http(
        self,
        *,
        method: str,
        params: Mapping[str, Any],
        headers: Mapping[str, str] | None = None,
        session_id: str | None = None,
        request_id: str = "",
        routing: Mapping[str, str] | None = None,
        user_id: str | None = None,
        connection_id: str = "",
        channel_id: str = "web",
        outbound: Any = None,
    ) -> tuple[bool, dict[str, Any], str | None]:
        """Run one HTTP business dispatch through ``gateway.request`` (P4).

        Returns ``(handled, params, verified_user_id)``. ``handled=True`` means
        a synthetic response frame was injected into ``outbound`` and the
        native dispatch must be skipped. ``verified_user_id`` is set only when
        the handler returns ``identity_source="verified"`` and a non-empty
        principal; the dispatcher then overwrites ``X-User-Id``.
        """

        if not self.active:
            return False, dict(params), None
        request = GatewayRequestInput(
            method=method,
            params=MappingProxyType(dict(params)),
            session_id=session_id or _session_of(params),
            connection_id=connection_id,
            user_id=user_id,
            channel_id=channel_id or "web",
            headers=_normalized_headers(headers),
            transport="http",
            request_id=request_id,
            routing=_routing_mapping(routing),
            entry="http_dispatch",
        )
        try:
            result = await asyncio.wait_for(
                self.bus.trigger(
                    Event(EVENT_GATEWAY_REQUEST, request),
                    self._session_context(request),
                ),
                timeout=REQUEST_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[GatewayExtensions] gateway.request (http_dispatch) timed out after %.1fs: method=%s",
                REQUEST_TIMEOUT_S,
                method,
            )
            return False, dict(params), None
        except Exception as exc:  # noqa: BLE001 - HTTP falls back to the native path
            logger.warning("[GatewayExtensions] gateway.request (http_dispatch) failed: method=%s err=%s", method, exc)
            return False, dict(params), None
        return self._apply_http(outbound, request_id, request, result)

    def _apply_http(
        self,
        outbound: Any,
        request_id: str,
        request: GatewayRequestInput,
        result: object,
    ) -> tuple[bool, dict[str, Any], str | None]:
        params = dict(request.params)
        if not isinstance(result, GatewayRequestOutput):
            return False, params, None
        route = GatewayRoute.parse(result.route)
        if route is None or route is GatewayRoute.FORWARD:
            forwarded = dict(result.params) if isinstance(result.params, Mapping) else params
            return False, forwarded, _verified_identity(result)
        if route is GatewayRoute.CONSUME:
            injected = self._inject_http_frame(
                outbound, request_id=request_id, ok=True, payload=result.response,
            )
            return injected, params, None
        if route is GatewayRoute.DENY:
            injected = self._inject_http_frame(
                outbound, request_id=request_id, ok=False, error=result.error,
            )
            if not injected:
                # A denied request must never fall through to the native handler.
                logger.error(
                    "[GatewayExtensions] cannot answer denied http_dispatch request: method=%s request_id=%s",
                    request.method,
                    request_id,
                )
                raise GatewayHttpDenyInjectionError(
                    f"cannot answer denied http_dispatch request: method={request.method} request_id={request_id}",
                )
            return True, params, None
        # ``local`` has no HTTP native equivalent; keep the native dispatch.
        return False, params, None

    @staticmethod
    def _inject_http_frame(
        outbound: Any,
        *,
        request_id: str,
        ok: bool,
        payload: Mapping[str, Any] | None = None,
        error: Mapping[str, Any] | None = None,
    ) -> bool:
        """Write the synthetic ``res`` frame; ``False`` means the native path must run."""

        accept = getattr(outbound, "accept_frame", None)
        if not callable(accept):
            return False
        code: str | None = None
        message: str | None = None
        if isinstance(error, Mapping):
            raw_code = error.get("code")
            if isinstance(raw_code, str) and raw_code:
                code = raw_code
            raw_message = error.get("message")
            if isinstance(raw_message, str) and raw_message:
                message = raw_message
        frame: dict[str, Any] = {
            "type": "res",
            "id": request_id,
            "ok": ok,
            "payload": dict(payload or {}),
        }
        if not ok:
            frame["error"] = message or "request failed"
            if code:
                frame["code"] = code
        try:
            accepted = accept(frame)
        except Exception as exc:  # noqa: BLE001 - a broken outbound must not break the frame
            logger.warning("[GatewayExtensions] cannot inject http_dispatch response: %s", exc)
            return False
        return accepted is not False

    async def _answer_locally(
        self,
        ws: Any,
        req_id: str,
        request: GatewayRequestInput,
    ) -> None:
        """Answer a ``local`` route through the Gateway builtin router."""

        response = await self.router.execute(
            LocalRequest(
                method=request.method,
                params=request.params,
                connection_id=request.connection_id,
                session_id=request.session_id,
                user_id=request.user_id,
                headers=request.headers,
            )
        )
        await self._respond(
            ws,
            req_id,
            ok=response.ok,
            payload=response.payload,
            error=None if response.ok else response.error,
        )

    async def _respond(
        self,
        ws: Any,
        req_id: str,
        *,
        ok: bool,
        payload: Mapping[str, Any] | None = None,
        error: Mapping[str, Any] | None = None,
    ) -> None:
        send = getattr(self.channel, "send_response", None)
        if not callable(send):
            return
        code: str | None = None
        message: str | None = None
        if isinstance(error, Mapping):
            raw_code = error.get("code")
            if isinstance(raw_code, str) and raw_code:
                code = raw_code
            raw_message = error.get("message")
            if isinstance(raw_message, str) and raw_message:
                message = raw_message
        await send(ws, req_id, ok=ok, payload=dict(payload or {}), error=message, code=code)

    # ── trigger point: disconnect ─────────────────────────────────────────

    async def on_disconnect(self, ws: Any, session_ids: Any = None) -> None:
        """Drop connection-scoped state when the browser socket closes."""

        connection_id = str(getattr(ws, "_jiuwen_ws_id", "") or "")
        if not connection_id:
            return
        sessions: tuple[str, ...] = ()
        if isinstance(session_ids, (set, frozenset, list, tuple)):
            sessions = tuple(sorted(str(sid) for sid in session_ids if str(sid or "").strip()))
        routing = getattr(ws, "_web_routing", None)
        connected_at = getattr(ws, "_jiuwen_connected_at", None)
        lifetime_ms: int | None = None
        if isinstance(connected_at, (int, float)):
            lifetime_ms = max(0, int((time.monotonic() - connected_at) * 1000))
        close_code = getattr(ws, "_close_code", None)
        request = GatewayDisconnectInput(
            connection_id=connection_id,
            session_ids=sessions,
            user_id=self._user_id(ws),
            routing_key=MappingProxyType(dict(routing)) if isinstance(routing, Mapping) else MappingProxyType({}),
            close_code=close_code if isinstance(close_code, int) else None,
            reason=str(getattr(ws, "_close_reason", "") or ""),
            lifetime_ms=lifetime_ms,
        )
        try:
            await asyncio.wait_for(self.bus.trigger(
                Event(EVENT_GATEWAY_DISCONNECT, request),
                SessionContext(gateway_session_id(connection_id), None, {"connection_id": connection_id}),
            ), timeout=REQUEST_TIMEOUT_S)
        finally:
            self.browser.drop_connection(connection_id)
            self.store.drop_connection(connection_id)
            await self.webui.drop_connection(connection_id)

    # ── helpers ───────────────────────────────────────────────────────────

    async def _connection_id(self, ws: Any) -> str:
        ensure = getattr(self.channel, "ensure_ws_id", None)
        if callable(ensure):
            try:
                return str(await ensure(ws) or "")
            except Exception as exc:  # noqa: BLE001 - fall back to the cached id
                logger.warning("[GatewayExtensions] cannot allocate a connection id: %s", exc)
        return str(getattr(ws, "_jiuwen_ws_id", "") or "")

    def _user_id(self, ws: Any) -> str | None:
        resolve = getattr(self.channel, "connection_user_id", None)
        if not callable(resolve):
            return None
        value = resolve(ws)
        text = str(value).strip() if value is not None else ""
        return text or None

    def _channel_id(self) -> str:
        return str(getattr(self.channel, "channel_id", "web") or "web")

    def _routing_identity(self, ws: Any) -> Mapping[str, str]:
        """Read the trusted routing scope cached at connect time."""

        resolve = getattr(self.channel, "routing_identity", None)
        if callable(resolve):
            try:
                return _routing_mapping(resolve(ws))
            except Exception as exc:  # noqa: BLE001 - missing routing must not break the frame
                logger.warning("[GatewayExtensions] cannot read connection routing: %s", exc)
        return _routing_mapping(getattr(ws, "_web_routing", None))

    @staticmethod
    def _session_context(request: GatewayRequestInput) -> SessionContext:
        metadata: dict[str, object] = {
            "connection_id": request.connection_id,
            "channel_id": request.channel_id,
            "method": request.method,
            "request_id": request.request_id,
            "transport": request.transport,
            "entry": request.entry,
        }
        if request.user_id:
            metadata["user_id"] = request.user_id
        if request.session_id:
            metadata["session_id"] = request.session_id
        if request.routing:
            metadata["routing"] = dict(request.routing)
        return SessionContext(gateway_session_id(request.connection_id), None, metadata)


def _session_of(params: Mapping[str, Any]) -> str | None:
    value = params.get("session_id")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _normalized_headers(headers: Any) -> Mapping[str, str]:
    """Lower-case header names so lookups stay case-insensitive.

    Accepts any multi-dict with ``items()`` (Starlette ``Headers`` is not a
    ``Mapping`` on every supported version).
    """

    items = getattr(headers, "items", None)
    if not callable(items):
        return MappingProxyType({})
    normalized: dict[str, str] = {}
    for name, value in items():
        if isinstance(name, str) and isinstance(value, str):
            normalized[name.strip().lower()] = value
    return MappingProxyType(normalized)


def _text_mapping(values: Any) -> Mapping[str, str]:
    """Freeze a query mapping, keeping only text keys and values."""

    items = getattr(values, "items", None)
    if not callable(items):
        return MappingProxyType({})
    cleaned = {str(key): str(value) for key, value in items() if value is not None}
    return MappingProxyType(cleaned)


#: Routing dimensions that describe the tenant scope; ``user_id`` has its own field.
_ROUTING_FIELDS = ("group_id", "bot_id", "gateway_id")


def _routing_mapping(routing: Any) -> Mapping[str, str]:
    """Keep only the trusted routing fields, dropping ``user_id`` and empty values."""

    if not isinstance(routing, Mapping):
        return MappingProxyType({})
    cleaned: dict[str, str] = {}
    for field in _ROUTING_FIELDS:
        value = routing.get(field)
        text = value.strip() if isinstance(value, str) else ""
        if text:
            cleaned[field] = text
    return MappingProxyType(cleaned)


def _verified_identity(result: GatewayRequestOutput) -> str | None:
    """Return the principal a handler verified, or None to keep ``client_trust``."""

    source = str(result.identity_source or "").strip().lower()
    if source != "verified":
        return None
    value = result.user_id
    text = str(value).strip() if value is not None else ""
    return text or None


@dataclass(frozen=True, eq=False)
class PreparedPackage:
    """A validated package whose handlers can be registered (see :meth:`GatewayRuntime.prepare`).

    Identity-compared; the runtime that prepared it commits it at most once, and shutdown ends it.
    """

    package: LoadedPackage
    activation: _Activation


def _count(counter: dict[str, int], key: str, delta: int) -> None:
    remaining = counter.get(key, 0) + delta
    if remaining > 0:
        counter[key] = remaining
    else:
        counter.pop(key, None)


class _Activation:
    """One publication of a package: its generation, Ops and in-flight handler calls.

    It is the only record of activation identity: the browser bridge reads generations
    from it, and Ops handed to its handlers stay tied to it, so data and host calls stop
    once it is released (S_01 invariant 12). Its modules leave ``sys.modules`` once it is
    released and none of its handlers still runs (invariant 11).
    """

    def __init__(self, package: LoadedPackage, generation: str, *, application: bool,
                 ops_owner: weakref.WeakKeyDictionary[Any, _Activation], inflight: dict[str, int]) -> None:
        self.package = package
        self.package_id = package.package_id
        self.generation = generation
        self.application = application
        # Handler ids on the bus, set when the activation is committed.
        self.registered: tuple[str, ...] = ()
        self._ops_owner = ops_owner
        self._inflight = inflight
        self._running = 0
        self._streams: set[Any] = set()
        self._released = False
        self._purged = False

    @property
    def released(self) -> bool:
        return self._released

    def enter(self, ops: Any) -> None:
        self._ops_owner[ops] = self
        self._running += 1
        _count(self._inflight, self.package_id, 1)

    def leave(self) -> None:
        self._running -= 1
        _count(self._inflight, self.package_id, -1)
        self._purge_when_idle()

    def hold_result(self, result: Any) -> None:
        from agent_gateway.extensions_v2.business_streams import result_stream

        stream = result_stream(result)
        if stream is None or stream._closed or stream in self._streams:
            return
        self._streams.add(stream)

        async def finished() -> None:
            self._streams.remove(stream)
            self._purge_when_idle()

        stream._finalizers.append(finished)

    def release(self) -> None:
        self._released = True
        self._purge_when_idle()

    def _purge_when_idle(self) -> None:
        if self._released and self._running == 0 and not self._streams and not self._purged:
            self._purged = True
            release_package_modules(self.package)


async def _pass_on(event: Any, ops: Any, event_next: Any) -> Any:
    """Placeholder registered by :meth:`GatewayRuntime.prepare` to check a handler can be registered."""

    del ops
    return await event_next(event)


def _async_handler(handler: Callable[..., Any], activation: _Activation) -> Callable[..., Awaitable[Any]]:
    """Return a handler the event bus can await, counted against its activation."""

    @functools.wraps(handler)
    async def adapter(event: Any, ops: Any, event_next: Any) -> Any:
        if activation.released:
            # A chain matched before the release still holds this handler: pass the event on instead.
            return await event_next(event)
        activation.enter(ops)
        try:
            from agent_gateway.extensions_v2.business_models import EVENT_CONTRACTS
            from agent_gateway.extensions_v2.business_runtime import run_business_handler

            if event.event_type in EVENT_CONTRACTS:
                result = await run_business_handler(handler, activation, event, ops, event_next)
                activation.hold_result(result)
                return result
            result = handler(event, ops, event_next)
            if inspect.isawaitable(result):
                result = await result
            activation.hold_result(result)
            return result
        finally:
            activation.leave()

    return adapter


def _host_version() -> str | None:
    """Host version recorded in the install report."""

    try:
        from importlib.metadata import version

        return version("agent-gateway")
    except Exception:  # noqa: BLE001 - a source checkout may not be installed
        return None
