# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway facade for the shared extension install store.

Gateway packages live in the same ``extension_pkgs`` tree as AgentServer
packages; this facade only touches entries whose manifest says
``package.domain: gateway``. Discovery, version selection and ordering come
from agent-core's shared install report; publishing and releasing handlers stay
on the Gateway runtime, so a package never needs a second ``ops.build``.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.extension import ActivationReport, ExtensionFailure
from openjiuwen.core.extension.data.files import run_file_operation
from openjiuwen.core.extension.conflicts import (
    ConflictIssue, StartupConflictPendingError, detect_conflicts,
)
from openjiuwen.core.extension.errors import OperationError, operation_error
from openjiuwen.core.extension.install_report import PackageInstallReport, PackageOperationToken
from openjiuwen.core.extension.manifest import has_manifest
from openjiuwen.core.extension.package_manager import PackageManager
from openjiuwen.core.extension.schema.manifest import Manifest, PackageDependency
from openjiuwen.core.extension.schema.records import ActivePackageRecord
from openjiuwen.core.extension.selection import build_startup_plan, evaluate_reload, resolve_install_set

from agent_gateway.common.extension_conflicts import ConflictChoiceError, select_conflict_packages
from agent_gateway.common.extension_packages import PreparedPackages, check_ids
from agent_gateway.common.system_plugin_recovery import SystemPluginRecovery
from agent_gateway.extensions_v2.host_version import host_version
from agent_gateway.extensions_v2.loader import (
    ensure_package_supports_host,
    load_gateway_package,
    package_supports_host,
)
from agent_gateway.extensions_v2.manifest import DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY
from agent_gateway.extensions_v2.management.install_state import ExtensionInstallRecord, ExtensionInstallState

if TYPE_CHECKING:
    from agent_gateway.extensions_v2.runtime import GatewayRuntime

logger = logging.getLogger(__name__)

_DELETE_ATTEMPTS = 3
_DELETE_BACKOFF_SECONDS = 0.2


@dataclass(frozen=True, slots=True)
class InstalledPackage:
    """The host-facing fields of one installed version directory."""

    package_id: str
    version: str
    domain: str
    root: Path


class GatewayPackageManager:
    """Install, reload and release Gateway packages in the shared store."""

    def __init__(
        self,
        runtime: GatewayRuntime,
        install_dir: Path,
        *,
        report_path: Path | None = None,
        poll_interval: float = 0.5,
        dependency_timeout: float = 300.0,
        lock_timeout: float = 5.0,
        on_released: Callable[[str], None] | None = None,
        recovery_data_dir: Path | None = None,
    ) -> None:
        self._runtime = runtime
        self.install_dir = Path(install_dir).expanduser().resolve()
        # Same domain whitelist as AgentServer: the shared startup plan must
        # discover both hosts, and packages with a missing or unknown
        # ``package.domain`` are rejected instead of entering the shared order.
        # Gateway ownership is checked explicitly before any mutation.
        self._store = PackageManager(self.install_dir, allowed_domains=(DOMAIN_GATEWAY, DOMAIN_AGENT_SERVER))
        # Unconstrained reader for ``source_domain``: callers decide what to do with foreign domains.
        self._inspection = PackageManager(self.install_dir)
        self._report = (
            PackageInstallReport(
                Path(report_path),
                poll_interval=poll_interval,
                dependency_timeout=dependency_timeout,
                lock_timeout=lock_timeout,
                conflict_detection=True,
            )
            if report_path is not None
            else None
        )
        if self._report is not None:
            self._store.install_report = self._report
        self._lock = asyncio.Lock()
        self._on_released = on_released
        if recovery_data_dir is None:
            recovery_data_dir = runtime.config.recovery_data_dir
        self._recovery_data_dir = recovery_data_dir
        self._inited = False
        self._stopping = False
        self._startup_loaded = False
        self._startup_sync_pending = False
        self._startup_roots: tuple[Path, ...] | None = None
        self.prepared_packages = PreparedPackages(self.install_dir)
        self.prepared_packages.bind(self._store)
        self._inspection.switches = self._store.switches
        self._diagnostics = self.prepared_packages.diagnostics(Path(report_path)) if report_path is not None else None
        self._conflict_retry_task: asyncio.Task[None] | None = None
        self._accepted_roots: set[Path] = set()
        self._conflict_roots: dict[str, Path] = {}
        self._peer_startup_members: dict[tuple[str, str], Path] = {}

    # ── lifecycle ─────────────────────────────────────────────────────────

    async def init(self, *, host_version: str | None = None) -> None:
        """Open the shared report once for this process."""

        del host_version
        if self._inited or self._report is None:
            self._inited = True
            return
        await self._report.open(self._store.store, domain=DOMAIN_GATEWAY)
        self._inited = True
        self._diagnostics.set_host_version(DOMAIN_GATEWAY, _host_version(), install_dir=self.install_dir)
        await self._report.reconcile_packages(self._runtime.active_package_records())

    async def load_installed(self) -> list[ActivationReport]:
        """Use the prepared switches and roots even when the host has no shared report."""

        if self._startup_loaded or (self._report is None and not self.prepared_packages.prepared):
            return []
        if self._diagnostics is not None:
            self._diagnostics.set_startup_pending(DOMAIN_GATEWAY, True)
        # Snapshot the roots present when the host starts: a directory left
        # behind by an interrupted copy/unpack must not be reported as an
        # accepted package before its install operation succeeds.
        roots = self._startup_roots
        if roots is None:
            roots = tuple(root.resolve() for root in self._store.list_installed())
            self._startup_roots = roots
            self._accepted_roots.update(roots)
        self._prefer_managed_roots()
        if self._report is None:
            local_reports = await self._load_local_packages()
            self._startup_loaded = True
            return local_reports
        if self._scan_conflicts():
            self._start_conflict_retry()
            return []
        plan = await self._report.prepare_startup(
            self._store, self.prepared_packages.selected(tuple(root for root in roots if root in self._accepted_roots)),
        )
        # Only the shared plan needs the other host's bundle roots. Do not
        # expose them as locally managed packages or retain stale registrations.
        for (package_id, version), member in self._peer_startup_members.items():
            self.unregister_managed_root(package_id, version, root=member)
        self._peer_startup_members.clear()
        reports: list[ActivationReport] = []
        for manifest in plan.ordered:
            if manifest.domain != DOMAIN_GATEWAY:
                continue
            root = self._store.version_dir(manifest.package_id, manifest.version)
            if not has_manifest(root):
                root = self._find_root(manifest.package_id, manifest.version) or root
            if root.resolve() not in self._accepted_roots:
                logger.warning(
                    "[GatewayExtensions] skip %s %s: root outside the startup snapshot",
                    manifest.package_id,
                    manifest.version,
                )
                continue
            reports.append(await self._install_manifest(manifest, root, startup=True))
        await asyncio.to_thread(self._record_startup_copies)
        await asyncio.to_thread(
            self.prepared_packages.record_startup, DOMAIN_GATEWAY, reports, self._runtime.active_package_records(),
        )
        await self._report.mark_started()
        self._startup_loaded = True
        self._diagnostics.set_startup_pending(DOMAIN_GATEWAY, False)
        self._startup_sync_pending = self._diagnostics.startup_pending()
        if (self._diagnostics.candidates(DOMAIN_GATEWAY) or self._diagnostics.startup_pending()
                or self._diagnostics.pending_enables().get(DOMAIN_GATEWAY)):
            self._start_conflict_retry()
        return reports

    async def _load_local_packages(self) -> list[ActivationReport]:
        """Without a report only local Gateway dependencies can be confirmed."""
        manifests = []
        for root in self.prepared_packages.selected(sorted(self._accepted_roots)):
            try:
                self._store.require_managed_root(root)
                manifest = self._store.read_manifest(root)
                if manifest.is_bundle or manifest.domain != DOMAIN_GATEWAY:
                    continue
                if self._store.version_dir(manifest.package_id, manifest.version) != root:
                    continue
                manifests.append(manifest)
            except ExtensionFailure as exc:
                logger.warning("[GatewayExtensions] skipping package %s: %s", root, exc)

        plan = build_startup_plan(manifests, (), conflict_detection=True)
        reports = [_failure(item.package_id, "install", item.error) for item in plan.rejected]
        for manifest in plan.ordered:
            # The plan cannot predict a provider failing while its module is imported.
            if manifest.requires_packages:
                ready = resolve_install_set((manifest,), self._runtime.active_package_records(), _host_version())
                if ready.rejected:
                    reports.append(_failure(manifest.package_id, "install", ready.rejected[0].error))
                    continue
            root = self._store.version_dir(manifest.package_id, manifest.version)
            reports.append(await self._publish_manifest(manifest, root, "install"))
        await asyncio.to_thread(
            self.prepared_packages.record_startup, DOMAIN_GATEWAY, reports, self._runtime.active_package_records(),
        )
        return reports

    def _record_startup_copies(self) -> None:
        """Keep accepted standalone copies visible to the shared management entry.

        Without an installation row the first member reconciliation would
        release a freshly loaded startup copy and ignore a later enable.
        """
        state = ExtensionInstallState.for_install_dir(self.install_dir)
        known = {(item.package_id, item.version) for item in state.packages()}
        missing = []
        for package_id, root in self._conflict_roots.items():
            if (root not in self._accepted_roots or root.parent != self.install_dir / package_id
                    or (package_id, root.name) in known):
                continue
            try:
                manifest = self._store.read_manifest(root, require_domain=True)
            except ExtensionFailure:
                continue
            if manifest.domain != DOMAIN_GATEWAY:
                continue
            active = self._runtime.active_record(package_id)
            if manifest.enable and (active is None or Path(active.root).resolve() != root):
                continue
            missing.append(ExtensionInstallRecord(
                package_id, manifest.version, "user", install_path=str(root), domain=DOMAIN_GATEWAY,
                active=manifest.enable, enabled=manifest.enable, status="active" if manifest.enable else "disabled",
            ))
        state.upsert_many(missing)

    @property
    def local_startup_pending(self) -> bool:
        return self._startup_roots is not None and not self._startup_loaded

    @property
    def startup_pending(self) -> bool:
        """Keep container recovery behind the same startup conflict barrier."""
        return self.local_startup_pending or (
            self._diagnostics is not None and self._diagnostics.startup_pending()
        )

    def ensure_install_allowed(self) -> None:
        """Reject new work until both hosts finish their startup conflict flow."""
        if self.startup_pending:
            raise StartupConflictPendingError()

    def _scan_conflicts(
        self, extra_roots: Sequence[Path] = (), *, resolved_issue_id: str | None = None,
    ) -> tuple[ConflictIssue, ...]:
        if self._diagnostics is None:
            return ()
        starting = self.startup_pending
        packages, bundles = ExtensionInstallState.for_install_dir(self.install_dir).record_snapshot()
        selection = select_conflict_packages(
            self._store, self._diagnostics, accepted=self._accepted_roots,
            active=self._runtime.active_package_records(), packages=packages, bundles=bundles,
            starting=starting, extra_roots=extra_roots,
        )
        self._conflict_roots = selection.roots
        manifests = selection.manifests
        versions = self._diagnostics.host_versions()
        versions[DOMAIN_GATEWAY] = _host_version()
        if starting and not versions.get(DOMAIN_AGENT_SERVER):
            # Both hosts use the workswarm distribution. A source checkout
            # without metadata must let AgentServer supply its own version.
            try:
                versions[DOMAIN_AGENT_SERVER] = metadata.version("workswarm").strip()
            except (metadata.PackageNotFoundError, ValueError):
                manifests = [
                    replace(item, requires_host=None) if item.domain == DOMAIN_AGENT_SERVER else item
                    for item in manifests
                ]
        # Before publishing the shared startup order, also catch a broken
        # dependency on the other host. Otherwise Gateway could wait for an
        # AgentServer package whose own startup is paused at the dialog.
        issues = detect_conflicts(
            manifests, versions, domain=None if starting else DOMAIN_GATEWAY,
            bundles=selection.bundles,
        )
        if not extra_roots:
            self._diagnostics.replace_domain(DOMAIN_GATEWAY, issues, resolved_issue_id=resolved_issue_id)
        return issues

    def _start_conflict_retry(self) -> None:
        if self._stopping:
            return
        if self._conflict_retry_task is None or self._conflict_retry_task.done():
            self._conflict_retry_task = asyncio.create_task(self._retry_conflicts())

    async def _stop_conflict_retry(self) -> None:
        """Drain recovery while its report and runtime handlers are still available."""
        task = self._conflict_retry_task
        if not self._stopping:
            self._stopping = True
            if task is not None:
                task.cancel()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
            self._conflict_retry_task = None

    async def _retry_conflicts(self) -> None:
        delay = 1
        while not self._stopping:
            await asyncio.sleep(delay)
            try:
                async with self._lock:
                    if self._scan_conflicts():
                        delay = 1
                        continue
                    if await self._resume_conflicts_locked():
                        return
                delay = 1
            except Exception:  # A failed scan or resume must not orphan a durable request.
                delay = min(delay * 2, 30)
                logger.warning("[GatewayExtensions] conflict recovery failed, retrying in %ss",
                               delay, exc_info=True)

    async def conflict_snapshot(self, locale: str = "zh") -> list[dict[str, Any]]:
        """Refresh this host and read both hosts' durable pending issues."""
        if self._diagnostics is None:
            return []
        async with self._lock:
            if not self._scan_conflicts():
                await self._resume_conflicts_locked()
        return self._diagnostics.public_issues(locale)

    async def resolve_conflict(
        self, issue_id: str, package_id: str, locale: str = "zh", *, action: str = "disable",
    ) -> dict[str, Any]:
        """Apply a Gateway-owned choice only when the stable issue is current."""
        if self._diagnostics is None:
            raise ConflictChoiceError(
                "Conflict status is unavailable. Please try again."
                if locale.startswith("en") else "暂时无法读取冲突状态，请重试。"
            )
        check_ids((package_id,), self.prepared_packages.reserved)
        async with self._lock:
            issues = self._scan_conflicts()
            issue = next((item for item in issues if item.issue_id == issue_id), None)
            root = self._conflict_roots.get(package_id)
            if issue is None or package_id not in issue.options or root is None:
                raise ConflictChoiceError(
                    "This conflict changed. Choose again."
                    if locale.startswith("en") else "冲突内容已变化，请重新选择。"
                )
            if action not in {"disable", "uninstall"}:
                raise ConflictChoiceError(
                    "Invalid conflict action."
                    if locale.startswith("en") else "冲突处理方式无效。"
                )
            manifest = self._store.read_manifest(root, require_domain=True)
            if manifest.domain != DOMAIN_GATEWAY or manifest.package_id != package_id:
                raise ConflictChoiceError(
                    "This conflict changed. Choose again."
                    if locale.startswith("en") else "冲突内容已变化，请重新选择。"
                )
            if action == "uninstall":
                cancelled_packages = []
                candidate = None if self.startup_pending else self._diagnostics.candidate_container(
                    DOMAIN_GATEWAY, package_id,
                )
                if candidate is not None:
                    manifest = self._store.read_manifest(candidate, require_domain=False)
                    cancelled_packages.append({"package_id": manifest.package_id, "version": manifest.version})
                    self._diagnostics.clear_candidates(DOMAIN_GATEWAY, roots=[candidate], cancelled=True)
                else:
                    if root != self.install_dir / package_id / manifest.version:
                        raise ConflictChoiceError(
                            "Remove the containing bundle from Extensions."
                            if locale.startswith("en") else "请在扩展页面卸载该插件所属的组合包。"
                        )
                    active = self._runtime.active_record(package_id)
                    if active is not None and Path(active.root).resolve() == root:
                        report = await self._uninstall_version(package_id, manifest.version)
                    else:
                        # A standalone copy and an active bundle member may
                        # share id and version. Never remove the member here.
                        report = await self.remove_standalone_copy(package_id, manifest.version)
                    if report.status != "SUCCESS":
                        raise ConflictChoiceError(
                            "Could not uninstall this plugin. Please try again."
                            if locale.startswith("en") else "未能卸载这个插件，请重试。"
                        )
                    self._accepted_roots.discard(Path(root).resolve())
                    ExtensionInstallState.for_install_dir(self.install_dir).remove(package_id, manifest.version)
                    existing_pending = self._diagnostics.pending_enables().get(DOMAIN_GATEWAY, {})
                    if not self.startup_pending or existing_pending.get("version") == manifest.version:
                        self._diagnostics.clear_pending_enable(DOMAIN_GATEWAY, package_id)
                if not self._scan_conflicts(resolved_issue_id=issue_id):
                    await self._resume_conflicts_locked()
                return {"resolved": True, "conflicts": self._diagnostics.public_issues(locale),
                        "cancelled_packages": cancelled_packages}
            cancelled_enable = (not self.startup_pending and
                                self._diagnostics.clear_pending_enable(DOMAIN_GATEWAY, package_id))
            staged_choice = cancelled_enable or (not self.startup_pending and self._diagnostics.disable_candidate(
                DOMAIN_GATEWAY, package_id,
            ))
            if not staged_choice:
                if self._store.version_dir(package_id, manifest.version).resolve() != root:
                    raise ConflictChoiceError(
                        "This conflict changed. Choose again."
                        if locale.startswith("en") else "冲突内容已变化，请重新选择。"
                    )
                report = await self._set_enabled_reported(root, manifest, False)
                if report.status != "SUCCESS":
                    raise ConflictChoiceError(
                        "Could not disable this plugin. Please try again."
                        if locale.startswith("en") else "未能关闭这个插件，请重试。"
                    )
                state = ExtensionInstallState.for_install_dir(self.install_dir)
                claim = state.active_instance(package_id)
                if claim is not None and claim.version == manifest.version:
                    state.disable_instance(
                        package_id, kind=claim.kind, version=claim.version,
                        bundle_id=claim.bundle_id, bundle_version=claim.bundle_version,
                    )
            remaining = self._scan_conflicts(resolved_issue_id=issue_id)
            if not remaining:
                await self._resume_conflicts_locked()
        return {"resolved": True, "conflicts": self._diagnostics.public_issues(locale)}

    async def _resume_conflicts_locked(self) -> bool:
        """Resume paused work while the caller holds ``self._lock``.

        Return False if work must wait for another pass. Exceptions propagate
        to the caller. A failed enable raises ValueError and leaves the request
        pending for retry. Clear it only after recording success or confirming
        that the original target is stale.
        """
        if self.local_startup_pending:
            await self.load_installed()
            self._startup_sync_pending = True
        if self._diagnostics is None:
            return True
        if self.startup_pending:
            self._start_conflict_retry()
            return False
        if self._startup_sync_pending:
            self._runtime.request_member_sync()
            self._startup_sync_pending = False
        # Candidates from an interrupted earlier install were excluded from
        # startup. Recheck them only after both hosts finish startup.
        if self._scan_conflicts():
            self._start_conflict_retry()
            return False
        pending = self._diagnostics.pending_enables().get(DOMAIN_GATEWAY)
        if pending:
            package_id, version = pending["package_id"], pending["version"]
            state = ExtensionInstallState.for_install_dir(self.install_dir)
            record = state.get(package_id, version)
            root = (self.install_dir / package_id / version).resolve()
            unavailable = record is None or record.domain != DOMAIN_GATEWAY or record.status == "uninstalling"
            if unavailable or self._conflict_roots.get(package_id) != root or not has_manifest(root):
                # An uninstall while the app was closed can invalidate this
                # request. Do not replay it against a different version or
                # prevent subsequent queries from returning the other issues.
                logger.info("[GatewayExtensions] ignoring stale enable for %s@%s", package_id, version)
            else:
                self._accepted_roots.add(root)
                report = await self._enable_version_locked(package_id, version)
                if report.status != "SUCCESS":
                    raise ValueError("The plugin could not be enabled after resolving its conflict.")
                from agent_gateway.extensions_v2.management.install_state import ActiveInstance

                state.mark(package_id, version=version, active=True, enabled=True, status="active")
                state.switch_active_instance(ActiveInstance(package_id, version, "standalone"))
            self._diagnostics.clear_pending_enable(DOMAIN_GATEWAY, package_id)
            if self._scan_conflicts():
                return False
        candidates = self._diagnostics.candidates(DOMAIN_GATEWAY)
        if candidates:
            roots = [root for _, root in candidates]
            await self._install_batch(roots, resume=True)
            self._diagnostics.clear_candidates(DOMAIN_GATEWAY, roots=roots)
        return True

    async def begin_shutdown(self) -> None:
        """Stop conflict recovery before the runtime releases handlers."""

        report = None if self._stopping else self._report
        await self._stop_conflict_retry()
        if report is not None:
            await report.mark_stopping()

    async def close(self) -> None:
        """Release the process lock held by the shared report."""

        await self._stop_conflict_retry()
        if self._report is None:
            return
        await self._report.close()

    # ── queries (no locking: read-only snapshot) ──────────────────────────

    def installed(self) -> list[InstalledPackage]:
        """Every installed package in the shared store, both domains."""

        found: list[InstalledPackage] = []
        # Before the startup plan has been read (for example a manager created
        # outside the runtime) the store is the only source of truth; after it
        # the snapshot filters directories that never completed an install.
        roots = (
            sorted(self._accepted_roots)
            if self._startup_roots is not None or self._startup_loaded
            else self._store.list_installed()
        )
        for root in roots:
            if not root.is_dir() or not has_manifest(root):
                continue
            try:
                manifest = self._store.read_manifest(root, require_domain=False)
            except ExtensionFailure:
                continue
            found.append(
                InstalledPackage(
                    manifest.package_id,
                    manifest.version,
                    _domain_of(manifest),
                    root,
                )
            )
        return found

    def gateway_installed(self, package_id: str | None = None) -> list[InstalledPackage]:
        """Installed Gateway packages, optionally one package id."""

        return [
            package
            for package in self.installed()
            if package.domain == DOMAIN_GATEWAY and package.package_id not in self.prepared_packages.reserved
            and (package_id is None or package.package_id == package_id)
        ]

    def active_records(self) -> tuple[Any, ...]:
        """Facts of the packages currently published on this runtime."""

        return self._runtime.active_package_records()

    def register_managed_root(self, package_id: str, version: str, root: Path) -> Path:
        """Let Core load one package root that lives inside a bundle copy."""

        registered = self._store.register_managed_root(package_id, version, root)
        # A member claim must resolve to this root, not to a same-version
        # standalone copy that the startup snapshot also accepted.
        self._accepted_roots.add(registered.resolve())
        self._accepted_roots.discard(
            (Path(self.install_dir) / package_id / version).resolve()
        )
        return registered

    def register_peer_startup_root(self, package_id: str, version: str, root: Path) -> None:
        """Make AgentServer members available to the shared startup plan only."""

        registered = self._store.register_managed_root(package_id, version, root, match_domain=False)
        self._peer_startup_members[package_id, version] = registered

    def accept_version(self, package_id: str, version: str) -> None:
        """Accept a standalone copy the AgentServer wrote after this host's startup snapshot."""

        # A standalone claim must not resolve to the member root registered for
        # the same id/version. Unregistering it makes version_dir() and
        # _find_root() agree on the standard copy.
        managed = self._store.version_dir(package_id, version)
        if self._store.is_managed_root(managed):
            self._store.unregister_managed_root(package_id, version)
            self._accepted_roots.discard(managed.resolve())
        root = self.install_dir / package_id / version
        if root.is_dir() and has_manifest(root):
            self._accepted_roots.add(root.resolve())

    def unregister_managed_root(
        self, package_id: str, version: str, *, root: Path | None = None,
    ) -> None:
        candidate = (
            Path(root).expanduser().resolve()
            if root is not None
            else self._store.version_dir(package_id, version)
        )
        managed = self._store.is_managed_root(candidate)
        self._store.unregister_managed_root(package_id, version, root=root)
        if managed:
            self._accepted_roots.discard(candidate)

    def _prefer_managed_roots(self) -> None:
        """Keep one accepted root per id/version, preferring a registered member.

        The startup snapshot accepts standard copies and registered member
        roots. When both exist for the same id/version, the member claim must
        resolve to the member root, never to the standalone copy.
        """

        managed: dict[tuple[str, str], Path] = {}
        for root in self._accepted_roots:
            if not self._store.is_managed_root(root):
                continue
            try:
                manifest = self._store.read_manifest(root, require_domain=False)
            except ExtensionFailure:
                continue
            managed[(manifest.package_id, manifest.version)] = root
        if not managed:
            return
        for root in list(self._accepted_roots):
            if self._store.is_managed_root(root):
                continue
            try:
                manifest = self._store.read_manifest(root, require_domain=False)
            except ExtensionFailure:
                continue
            if (manifest.package_id, manifest.version) in managed:
                self._accepted_roots.discard(root)

    def owns(self, package_id: str) -> bool:
        """True when ``package_id`` has a Gateway copy in the shared store."""

        if package_id in self.prepared_packages.reserved:
            return False
        return bool(self.gateway_installed(package_id)) or self._runtime.active_record(package_id) is not None

    def source_domain(self, path: Path) -> str | None:
        """Read the host declared by a zip or directory source; None when invalid."""

        try:
            with self._inspection.open_source(Path(path)) as opened:
                return _domain_of(opened.manifest)
        except ExtensionFailure:
            return None

    def owns_source(self, path: Path) -> bool:
        """True when the source declares an installable Gateway package."""

        return self.source_domain(path) == DOMAIN_GATEWAY

    async def get_source_domain(self, path: Path) -> str:
        """Declared host of a source; invalid sources raise instead of guessing."""

        def read() -> str:
            with self._inspection.open_source(Path(path)) as opened:
                return _domain_of(opened.manifest)

        return await asyncio.to_thread(read)

    async def get_package_domain(self, package_id: str) -> str | None:
        """Host that owns ``package_id``, preferring the shared report."""

        if package_id in self.prepared_packages.reserved:
            return None
        if self._report is not None:
            states = await self._report.read_packages(package_id)
            state = states.get(package_id)
            if state is not None and state.domain:
                return state.domain.strip().lower()
        for package in self.installed():
            if package.package_id == package_id:
                return package.domain
        if self._runtime.active_record(package_id) is not None:
            return DOMAIN_GATEWAY
        return None

    def query(self, package_id: str | None = None) -> dict[str, Any]:
        """Return Gateway package facts in the AgentServer query shape."""

        active = [
            record
            for record in self._runtime.active_package_records()
            if (package_id is None or record.package_id == package_id) and record.package_id not in self.prepared_packages.reserved
        ]
        installed = self.gateway_installed(package_id)
        records = [
            {
                "package_id": record.package_id,
                "version": record.version,
                "root": str(record.root),
                "generation": record.generation,
                "requires_packages": [
                    {"package_id": item.package_id, "version": item.version}
                    for item in record.requires_packages
                ],
                "domain": record.domain,
            }
            for record in active
        ]
        installed_packages = [
            {
                "package_id": package.package_id,
                "version": package.version,
                "domain": package.domain,
                "install_path": str(package.root),
            }
            for package in installed
        ]
        return {
            "active": records,
            "package_ids": [record["package_id"] for record in records],
            "installed": [str(package.root) for package in installed],
            "installed_packages": installed_packages,
            "inflight": {
                record.package_id: self._runtime.inflight_count(record.package_id)
                for record in active
                if self._runtime.inflight_count(record.package_id)
            },
            "published": {
                record.package_id: self._runtime.published_handlers(record.package_id)
                for record in active
            },
        }

    # ── mutations ─────────────────────────────────────────────────────────

    async def install(self, paths: Sequence[Path]) -> list[ActivationReport]:
        """Copy each Gateway source into the shared store and publish it."""

        async with self._lock:
            self.ensure_install_allowed()
            if self._report is None:
                reports = [await self._legacy_install_path(Path(path)) for path in paths]
            else:
                reports = await self._install_batch(paths)
        _record_recovery_change(
            self.install_dir,
            self._recovery_data_dir,
            "install",
            reports,
        )
        return reports

    async def reload(self, package_id: str) -> ActivationReport:
        """Re-read the installed copy and republish its handlers."""

        check_ids((package_id,), self.prepared_packages.reserved)
        async with self._lock:
            if self._report is None:
                return await self._legacy_reload(package_id)
            return await self._reload_reported(package_id)

    async def enable_version(
        self, package_id: str, version: str, *, source: Path | None = None,
        skip_dependencies: bool = False,
    ) -> ActivationReport:
        """Load one stored version and keep every other version on disk, unloaded.

        ``source`` installs a package copy that is not in the store yet; a stored
        version is re-activated in place. The target is persisted as enabled and
        the previously active version as disabled. Bundle members pass
        ``skip_dependencies`` for ordinary dependencies checked by the container.
        Built-in dependencies still require the shared runtime report.
        """

        check_ids((package_id,), self.prepared_packages.reserved)
        async with self._lock:
            if source is not None:
                self.ensure_install_allowed()
            report = await self._enable_version_locked(
                package_id, version, source=source, skip_dependencies=skip_dependencies,
            )
        _record_recovery_change(
            self.install_dir, self._recovery_data_dir, "enable", (report,),
        )
        return report

    async def _enable_version_locked(
        self, package_id: str, version: str, *, source: Path | None = None,
        skip_dependencies: bool = False,
    ) -> ActivationReport:
        """``enable_version`` body; callers already hold ``self._lock``."""

        active = self._runtime.active_record(package_id)
        if active is not None and active.version == version and source is None:
            return _success(package_id, "enable", active=active)
        root = self._find_root(package_id, version)
        if source is None and root is not None:
            # Refuse an incompatible stored copy before the running version is disabled.
            try:
                ensure_package_supports_host(root)
            except ExtensionFailure as exc:
                return _failure(package_id, "enable", exc.as_error())
            except Exception:
                # A malformed manifest is reported by the normal load below.
                pass
        previous = active.version if active is not None else ""
        if previous:
            report = await self._disable_version(package_id, previous)
            if report.status != "SUCCESS":
                return report
        if source is not None:
            if self._report is None:
                report = await self._legacy_install_path(Path(source), for_enable=True)
            else:
                reports = await self._install_batch([Path(source)])
                report = reports[0] if reports else _failure(
                    package_id,
                    "install",
                    operation_error(
                        StatusCode.EXTENSION_LOAD_FAILED,
                        package_id=package_id,
                        reason="package did not start",
                    ),
                )
        elif root is not None:
            if self._report is None:
                report = await self._legacy_install_path(root, for_enable=True)
            else:
                report = await self._set_enabled_reported(
                    root,
                    self._store.read_manifest(root, require_domain=True),
                    True,
                    skip_dependencies=skip_dependencies,
                )
        else:
            report = _failure(
                package_id,
                "install",
                operation_error(
                    StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED,
                    package_id=package_id,
                    reason=f"install store has no {package_id} {version}",
                ),
            )
        if report.status != "SUCCESS":
            if previous:
                await self._restore_version(
                    package_id, previous, skip_dependencies=skip_dependencies,
                )
            return report
        if self._report is not None and self._runtime.active_record(package_id) is None:
            stored = self._find_root(package_id, version)
            if stored is not None:
                report = await self._set_enabled_reported(
                    stored,
                    self._store.read_manifest(stored, require_domain=True),
                    True,
                    skip_dependencies=skip_dependencies,
                )
                if report.status != "SUCCESS":
                    if previous:
                        await self._restore_version(
                            package_id, previous, skip_dependencies=skip_dependencies,
                        )
                    return report
        return report

    async def _disable_version(self, package_id: str, version: str) -> ActivationReport:
        """Release the handlers of one stored version without deleting its copy."""

        root = self._find_root(package_id, version)
        if root is None:
            self._runtime.unpublish(package_id)
            return _success(package_id, "disable", active=None)
        manifest = self._store.read_manifest(root, require_domain=True)
        # Releasing a managed version is not an individual switch change. The peer
        # owns the bundle choice, including members disabled by conflict resolution.
        keep_switch = self.prepared_packages.prepared and self._store.is_managed_root(root)
        if self._report is not None:
            return await _run_to_end(self._set_enabled_reported(root, manifest, False, keep_switch=keep_switch))
        if keep_switch:
            self._release_handlers(package_id)
            return _success(package_id, "disable", active=None)
        return await self._disable(root, manifest)

    async def _restore_version(
        self, package_id: str, version: str, *, skip_dependencies: bool = False,
    ) -> None:
        """Best-effort return to the version that was active before a failed switch."""

        try:
            root = self._find_root(package_id, version)
            if root is None:
                return
            manifest = self._store.read_manifest(root, require_domain=True)
            if self._report is None:
                await self._legacy_install_path(root, for_enable=True)
            else:
                await self._set_enabled_reported(
                    root, manifest, True, skip_dependencies=skip_dependencies,
                )
        except Exception:  # noqa: BLE001 - keep the original switch failure
            logger.warning("[GatewayExtensions] failed to restore %s@%s", package_id, version, exc_info=True)

    async def set_enabled(self, package_id: str, enabled: bool) -> ActivationReport:
        """Keep an installed Gateway package while changing its loading state."""

        check_ids((package_id,), self.prepared_packages.reserved)
        async with self._lock:
            root = self._highest(package_id, compatible_only=enabled)
            if root is None:
                if enabled:
                    installed = self.gateway_installed(package_id)
                    if installed:
                        # Installed but excluded by this host: report why instead of "not installed".
                        newest = max(installed, key=lambda package: _version_key(package.version)).root
                        try:
                            ensure_package_supports_host(newest)
                        except ExtensionFailure as exc:
                            return _failure(package_id, "enable", exc.as_error())
                        except Exception:  # noqa: BLE001 - a malformed manifest is reported by the load below
                            pass
                return _failure(
                    package_id,
                    "enable" if enabled else "disable",
                    operation_error(StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED, package_id=package_id),
                )
            try:
                manifest = self._store.read_manifest(root, require_domain=True)
                if manifest.domain != DOMAIN_GATEWAY:
                    raise ExtensionFailure(StatusCode.EXTENSION_DOMAIN_MISMATCH, package_id=package_id)
                active = self._runtime.active_record(package_id)
                if enabled and active is not None and active.version == manifest.version:
                    # Re-enabling the running version is a no-op. Admitting it again to the
                    # shared install report would fail with EXTENSION_PACKAGE_EXISTS and
                    # turn a repeated toggle into a user-visible error. A newer installed
                    # version still has to go through the normal activation path.
                    return _success(package_id, "enable", active=active)
                if self._report is not None:
                    report = await _run_to_end(self._set_enabled_reported(root, manifest, enabled))
                elif enabled:
                    report = await self._enable(root, manifest)
                else:
                    report = await self._disable(root, manifest)
            except ExtensionFailure as exc:
                report = _failure(package_id, "enable" if enabled else "disable", exc.as_error())
            except Exception as exc:  # noqa: BLE001 - report malformed or failed Gateway loads
                logger.exception("[GatewayExtensions] cannot change enabled state for %s", package_id)
                report = _failure(
                    package_id,
                    "enable" if enabled else "disable",
                    operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
                )
        if report.status == "SUCCESS":
            _record_recovery_change(
                self.install_dir,
                self._recovery_data_dir,
                "enable" if enabled else "disable",
                (report,),
            )
        return report

    async def disable_version(self, package_id: str, version: str) -> ActivationReport:
        """Release one stored version without deleting its copy."""

        check_ids((package_id,), self.prepared_packages.reserved)
        async with self._lock:
            return await self._disable_version(package_id, version)

    async def uninstall(self, package_id: str, version: str = "") -> ActivationReport:
        """Release the handlers and delete one version or every installed copy.

        Refused with ``EXTENSION_PACKAGE_BUSY`` while a handler or data call of
        the package is in flight, so data is never deleted under a running call.
        """

        check_ids((package_id,), self.prepared_packages.reserved)
        async with self._lock:
            if version:
                report = await self._uninstall_version(package_id, version)
            elif self._report is None:
                report = await self._legacy_uninstall(package_id)
            else:
                report = await self._uninstall_reported(package_id)
        if report.status == "SUCCESS":
            _record_recovery_change(
                self.install_dir,
                self._recovery_data_dir,
                "uninstall",
                (report,),
            )
        return report

    async def remove_standalone_copy(self, package_id: str, version: str) -> ActivationReport:
        """Delete a standalone copy that this host is not running.

        The loaded instance of the same id may be a bundle member, so the
        runtime is left untouched and ``remove_installed`` is not used: core
        resolves it through ``version_dir`` and would target the managed root.
        """

        root = Path(self.install_dir) / package_id / version
        if not root.exists() and not root.is_symlink():
            return _success(
                package_id, "uninstall", active=self._runtime.active_record(package_id),
            )
        if self._report is None:
            try:
                await asyncio.to_thread(
                    self._remove_standalone_directory, package_id, version,
                )
            except ExtensionFailure as exc:
                return _failure(package_id, "uninstall", exc.as_error())
            except OSError as exc:
                return _failure(
                    package_id,
                    "uninstall",
                    operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
                )
            return _success(
                package_id, "uninstall", active=self._runtime.active_record(package_id),
            )
        try:
            manifest = self._store.read_manifest(root, require_domain=False)
        except ExtensionFailure as exc:
            return _failure(package_id, "uninstall", exc.as_error())
        service = self._report
        token: PackageOperationToken | None = None
        report: ActivationReport | None = None
        try:
            token = await service.begin_operation(
                manifest, "uninstall", retained_active=self._runtime.active_record(package_id), removal_root=root,
            )
            await service.validate_operation(token, manifest, "uninstall")
            with service.operation_scope(token):
                await run_file_operation(
                    lambda: self._remove_standalone_directory(package_id, version)
                )
            report = _success(
                package_id, "uninstall", active=self._runtime.active_record(package_id),
            )
        except ExtensionFailure as exc:
            report = _failure(package_id, "uninstall", exc.as_error())
        except Exception as exc:  # noqa: BLE001 - a local failure is a report, not a crash
            logger.exception("[GatewayExtensions] cannot remove the copy of %s/%s", package_id, version)
            report = _failure(
                package_id,
                "uninstall",
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
            )
        finally:
            if token is not None:
                await _finish_operation(
                    service,
                    token,
                    report=report,
                    active=self._runtime.active_record(package_id),
                    cleanup_pending=False,
                )
        return report or _failure(
            package_id,
            "uninstall",
            operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason="package copy was not removed"),
        )

    async def remove_bundle_version(self, bundle_id: str, version: str) -> str:
        """Delete one released bundle copy; return an error message or ``""``."""

        try:
            await asyncio.to_thread(
                self._remove_standalone_directory, bundle_id, version,
            )
        except ExtensionFailure as exc:
            return exc.message
        except OSError as exc:
            return str(exc)
        return ""

    async def _uninstall_version(self, package_id: str, version: str) -> ActivationReport:
        """Delete one version copy; every other stored version keeps its files."""

        root = self._find_root(package_id, version)
        if root is None:
            return _failure(
                package_id,
                "uninstall",
                operation_error(
                    StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED,
                    package_id=package_id,
                    reason=f"install store has no {package_id} {version}",
                ),
            )
        active = self._runtime.active_record(package_id)
        is_active = active is not None and active.version == version
        if self._report is None:
            return await self._legacy_uninstall_version(package_id, version, is_active)
        return await self._reported_uninstall_version(
            package_id, version, self._store.read_manifest(root, require_domain=False), is_active,
        )

    async def _legacy_uninstall_version(
        self, package_id: str, version: str, is_active: bool,
    ) -> ActivationReport:
        try:
            if is_active:
                self._runtime.require_idle(package_id)
                await self._close_splashes(package_id)
                self._runtime.stop_package(package_id)
            await asyncio.to_thread(self._remove_with_retry, package_id, version, missing_ok=True)
        except ExtensionFailure as exc:
            return _failure(package_id, "uninstall", exc.as_error())
        if is_active and self._on_released is not None:
            try:
                self._on_released(package_id)
            except Exception:  # noqa: BLE001 - view cleanup must not fail management
                logger.exception("[GatewayExtensions] release cleanup failed for %s", package_id)
        return _success(
            package_id, "uninstall", active=self._runtime.active_record(package_id),
        )

    async def _reported_uninstall_version(
        self,
        package_id: str,
        version: str,
        manifest: Manifest,
        is_active: bool,
    ) -> ActivationReport:
        service = self._report
        assert service is not None
        if is_active and self._runtime.inflight_count(package_id) > 0:
            return _failure(
                package_id,
                "uninstall",
                operation_error(
                    StatusCode.EXTENSION_PACKAGE_BUSY,
                    package_id=package_id,
                    reason="package handlers are still running",
                ),
            )
        token: PackageOperationToken | None = None
        report: ActivationReport | None = None
        try:
            token = await service.begin_operation(
                manifest, "uninstall", retained_active=None if is_active else self._runtime.active_record(package_id),
            )
            await service.validate_operation(token, manifest, "uninstall")
            if is_active:
                await self._close_splashes(package_id)
                self._runtime.stop_package(package_id)
            with service.operation_scope(token):
                await run_file_operation(
                    lambda: self._remove_with_retry(package_id, version, missing_ok=True)
                )
            if is_active and self._on_released is not None:
                try:
                    self._on_released(package_id)
                except Exception:  # noqa: BLE001 - view cleanup must not fail management
                    logger.exception("[GatewayExtensions] release cleanup failed for %s", package_id)
            report = _success(
                package_id, "uninstall", active=self._runtime.active_record(package_id),
            )
        except ExtensionFailure as exc:
            report = _failure(package_id, "uninstall", exc.as_error())
        except Exception as exc:  # noqa: BLE001 - a local failure is a report, not a crash
            logger.exception("[GatewayExtensions] cannot uninstall %s/%s", package_id, version)
            report = _failure(
                package_id,
                "uninstall",
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
            )
        finally:
            if token is not None:
                await _finish_operation(
                    service,
                    token,
                    report=report,
                    active=self._runtime.active_record(package_id),
                    cleanup_pending=False,
                )
        return report or _failure(
            package_id,
            "uninstall",
            operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason="package was not removed"),
        )

    # ── shared-report install ─────────────────────────────────────────────

    async def _install_batch(self, paths: Sequence[Path], *, resume: bool = False) -> list[ActivationReport]:
        assert self._report is not None
        if not resume:
            self.ensure_install_allowed()
        reports: list[ActivationReport] = []
        opened_sources = []
        parsed: list[tuple[Manifest, Path]] = []
        try:
            for path in paths:
                source = Path(path)
                try:
                    opened = await asyncio.to_thread(self._inspection.open_source, source)
                except ExtensionFailure as exc:
                    reports.append(_failure(source.stem, "install", exc.as_error()))
                    continue
                if _domain_of(opened.manifest) != DOMAIN_GATEWAY:
                    reports.append(
                        _failure(
                            opened.manifest.package_id,
                            "install",
                            operation_error(
                                StatusCode.EXTENSION_DOMAIN_MISMATCH,
                                reason=f"package belongs to {_domain_of(opened.manifest)!r}",
                            ),
                        )
                    )
                    opened.close()
                    continue
                opened_sources.append(opened)
                check_ids((opened.manifest.package_id,), self.prepared_packages.reserved)
                parsed.append((opened.manifest, opened.root))

            if not parsed:
                return reports

            if not resume:
                self.ensure_install_allowed()

            if not resume and len({manifest.package_id for manifest, _ in parsed}) == len(parsed):
                existing = self._diagnostics.candidates(DOMAIN_GATEWAY) if self._diagnostics else ()
                issues = self._scan_conflicts(tuple(root for _, root in parsed))
                if issues or existing:
                    self._diagnostics.stage(DOMAIN_GATEWAY, parsed)
                    self._scan_conflicts()
                    self._start_conflict_retry()
                    return reports

            switches: list[tuple[Manifest, Path]] = []
            candidates: list[tuple[Manifest, Path]] = []
            counts: dict[str, int] = {}
            for manifest, _ in parsed:
                counts[manifest.package_id] = counts.get(manifest.package_id, 0) + 1
            for manifest, root in parsed:
                if counts[manifest.package_id] > 1:
                    candidates.append((manifest, root))
                    continue
                active = self._runtime.active_record(manifest.package_id)
                if active is not None and active.version == manifest.version:
                    error = operation_error(
                        StatusCode.EXTENSION_PACKAGE_EXISTS,
                        package_id=manifest.package_id,
                        display_name=manifest.display_name or manifest.package_id,
                    )
                    await self._reject(manifest, error)
                    reports.append(_failure(manifest.package_id, "install", error))
                    continue
                if (self.install_dir / manifest.package_id / manifest.version).is_dir():
                    # Keep the stored copy; Core refuses to overwrite it.
                    candidates.append((manifest, root))
                    continue
                if active is not None and not manifest.enable:
                    # A disabled additional version is storage only. Admitting
                    # an activation would replace/reject the existing active
                    # report row. The immutable copy keeps that row and runtime
                    # untouched, as the AgentServer container path does.
                    try:
                        copied = await run_file_operation(
                            lambda: self._inspection.copy_into_store(root, manifest)
                        )
                        self._accepted_roots.add(copied.resolve())
                        reports.append(_success(manifest.package_id, "install", active=active))
                    except ExtensionFailure as exc:
                        reports.append(_failure(manifest.package_id, "install", exc.as_error()))
                    continue
                if active is not None and active.version != manifest.version and manifest.enable:
                    switches.append((manifest, root))
                else:
                    candidates.append((manifest, root))

            for manifest, root in switches:
                reports.append(
                    await self._enable_version_locked(
                        manifest.package_id,
                        manifest.version,
                        source=root,
                    )
                )

            if not candidates:
                return reports

            states = tuple((await self._report.read_packages()).values())
            resolved = resolve_install_set(
                [manifest for manifest, _ in candidates],
                self._runtime.active_package_records(),
                _host_version(),
                external_packages=states,
                conflict_detection=True,
            )
            if resolved.fatal is not None:
                for manifest, _ in candidates:
                    await self._reject(manifest, resolved.fatal)
                    reports.append(_failure(manifest.package_id, "install", resolved.fatal))
                return reports

            sources = {manifest.package_id: root for manifest, root in candidates}
            failed: set[str] = set()
            for rejection in resolved.rejected:
                manifest = next(item for item, _ in candidates if item.package_id == rejection.package_id)
                await self._reject(manifest, rejection.error)
                failed.add(rejection.package_id)
                reports.append(_failure(rejection.package_id, "install", rejection.error))

            for manifest in resolved.ordered:
                blocked = sorted(
                    item.package_id for item in manifest.requires_packages if manifest.enable and item.package_id in failed
                )
                if blocked:
                    failed.add(manifest.package_id)
                    error = operation_error(
                        StatusCode.EXTENSION_DEPENDENCY_NOT_MET,
                        package_id=manifest.package_id,
                        reason=f"dependency {', '.join(blocked)} failed in this batch",
                    )
                    await self._reject(manifest, error)
                    reports.append(_failure(manifest.package_id, "install", error))
                    continue
                report = await self._install_manifest(manifest, sources[manifest.package_id])
                if report.status != "SUCCESS":
                    failed.add(manifest.package_id)
                reports.append(report)
            return reports
        finally:
            for opened in opened_sources:
                opened.close()

    async def discard_stale_report_row(self, package_id: str) -> None:
        """Drop a shared report row left by a copy deleted outside the manager.

        The report keeps ``active_version`` for this process, so the next install
        admission is rejected as ``EXTENSION_PACKAGE_EXISTS`` even though this
        host runs nothing for the id. Only rows owned by this process with no
        live runtime copy are removed.
        """

        service = self._report
        if service is None:
            return
        try:
            states = await service.read_packages(package_id)
        except Exception:  # noqa: BLE001 - a broken report must not break the sync
            logger.warning("[GatewayExtensions] install report unavailable", exc_info=True)
            return
        state = states.get(package_id)
        if state is None or state.active_version is None or state.process_id != service.process_id:
            return
        active = self._runtime.active_record(package_id)
        if active is not None and Path(active.root).is_dir():
            return
        if active is not None:
            try:
                self._runtime.unpublish(package_id)
            except Exception:  # noqa: BLE001 - a busy instance keeps its row for a retry
                logger.warning("[GatewayExtensions] %s is busy; keep its report row", package_id)
                return
        stale = Manifest(
            schema_version=1,
            package_id=package_id,
            version=state.active_version,
            display_name=None,
            description=None,
            requires_host=None,
            requires_packages=tuple(
                PackageDependency(dependency_id, specifier)
                for dependency_id, specifier in (state.requires or {}).items()
            ),
            extensions=(),
            domain=state.domain,
        )
        try:
            token = await service.begin_operation(stale, "uninstall")
        except ExtensionFailure:
            logger.warning(
                "[GatewayExtensions] could not clean the report row of %s",
                package_id, exc_info=True,
            )
            return
        try:
            await service.validate_operation(token, stale, "uninstall")
            report = ActivationReport("", package_id, "uninstall", "SUCCESS", None, None)
        except ExtensionFailure as exc:
            report = ActivationReport(
                "", package_id, "uninstall", "FAILED", None, None, exc.as_error(),
            )
        await _finish_operation(service, token, report=report, active=None, cleanup_pending=False)

    async def _install_manifest(
        self, manifest: Manifest, source_root: Path, *, startup: bool = False,
    ) -> ActivationReport:
        assert self._report is not None
        service = self._report
        token: PackageOperationToken | None = None
        report: ActivationReport | None = None
        created = False
        cleanup_pending = False
        try:
            if _domain_of(manifest) != DOMAIN_GATEWAY:
                raise ExtensionFailure(
                    StatusCode.EXTENSION_DOMAIN_MISMATCH,
                    reason=f"package {manifest.package_id} belongs to {_domain_of(manifest)!r}",
                )
            self._store.validate_manifest(manifest, match_domain=False)
            await self.discard_stale_report_row(manifest.package_id)
            token = await service.begin_operation(
                manifest, "install", startup=startup, skip_dependencies=not manifest.enable,
            )
            await service.wait_for_dependencies(token)
            await service.validate_operation(token, manifest, "install")
            with service.operation_scope(token):
                root = await run_file_operation(
                    lambda: self._store.copy_into_store(source_root, manifest)
                )
            created = root != Path(source_root).resolve()
            report = (
                await self._publish_manifest(manifest, root, "install")
                if manifest.enable else _success(manifest.package_id, "install", active=None)
            )
            if report.status == "SUCCESS" and created and self.prepared_packages.prepared:
                report = await self._save_switch(
                    report, lambda: self.prepared_packages.set_enabled(root, manifest, manifest.enable),
                    published=manifest.enable,
                )
            if report.status == "SUCCESS":
                self._accepted_roots.add(root.resolve())
            if report.status != "SUCCESS" and created and self._runtime.active_record(
                manifest.package_id
            ) is None:
                with service.operation_scope(token):
                    try:
                        await run_file_operation(
                            lambda: self._store.remove_installed(
                                manifest.package_id, manifest.version, missing_ok=True
                            )
                        )
                    except ExtensionFailure:
                        cleanup_pending = True
        except ExtensionFailure as exc:
            report = _failure(manifest.package_id, "install", exc.as_error())
        except Exception as exc:  # noqa: BLE001 - a local failure is a report, not a crash
            logger.exception("[GatewayExtensions] cannot install %s", manifest.package_id)
            report = _failure(
                manifest.package_id,
                "install",
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
            )
        finally:
            if token is not None:
                await _finish_operation(
                    service,
                    token,
                    report=report,
                    active=self._runtime.active_record(manifest.package_id),
                    cleanup_pending=cleanup_pending,
                )
        return report or _failure(
            manifest.package_id,
            "install",
            operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason="package did not start"),
        )

    async def _save_switch(
        self, report: ActivationReport, save: Callable[[], None], *, published: bool,
    ) -> ActivationReport:
        """Undo only the activation created by this operation if saving the switch fails."""
        try:
            await run_file_operation(save)
            return report
        except ExtensionFailure as exc:
            error = exc.as_error()
        except Exception as exc:  # noqa: BLE001 - file and lock errors must settle the same operation
            logger.exception("[GatewayExtensions] cannot save the switch for %s", report.package_id)
            error = operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc))
        if published:
            self._release_handlers(report.package_id)
        return _failure(report.package_id, report.operation, error)

    def _release_handlers(self, package_id: str) -> None:
        """Release the handlers and their browser views before committing the report."""
        released = self._runtime.unpublish(package_id)
        if released and self._on_released is not None:
            try:
                self._on_released(package_id)
            except Exception:  # noqa: BLE001 - view cleanup must not fail management
                logger.exception("[GatewayExtensions] release cleanup failed for %s", package_id)

    async def _set_enabled_reported(
        self, root: Path, manifest: Manifest, enabled: bool, *,
        skip_dependencies: bool = False, keep_switch: bool = False,
    ) -> ActivationReport:
        assert self._report is not None
        service = self._report
        package_id = manifest.package_id
        operation = "enable" if enabled else "disable"
        admission = "install" if enabled else "uninstall"
        target = replace(manifest, enable=True) if enabled else manifest
        if enabled:
            await self.discard_stale_report_row(package_id)
            # The container checks ordinary claims only. Core must verify built-in providers
            # against the live report, including the owning process and the required version.
            if any(dep.package_id in self.prepared_packages.reserved for dep in target.requires_packages):
                skip_dependencies = False
        token: PackageOperationToken | None = None
        report: ActivationReport | None = None
        try:
            token = await service.begin_operation(
                target, admission, skip_dependencies=skip_dependencies,
            )
            if enabled:
                await service.wait_for_dependencies(token)
            await service.validate_operation(token, target, admission)
            # Legacy loaders read the file. Migrated loaders can wait for a successful activation.
            deferred = enabled and self.prepared_packages.prepared
            if not deferred and not keep_switch:
                with service.operation_scope(token):
                    await run_file_operation(
                        lambda: self._store.set_enabled(package_id, manifest.version, enabled)
                    )
            if enabled:
                active = self._runtime.active_record(package_id)
                report = (
                    _success(package_id, operation, active=active)
                    if active is not None
                    else await self._publish_manifest(target, root, operation)
                )
                if deferred and report.status == "SUCCESS":
                    with service.operation_scope(token):
                        report = await self._save_switch(
                            report, lambda: self._store.set_enabled(package_id, manifest.version, True),
                            published=active is None,
                        )
                elif not deferred and report.status != "SUCCESS":
                    with service.operation_scope(token):
                        await run_file_operation(
                            lambda: self._store.set_enabled(package_id, manifest.version, manifest.enable)
                        )
            else:
                self._release_handlers(package_id)
                report = _success(package_id, operation, active=None)
        except ExtensionFailure as exc:
            report = _failure(package_id, operation, exc.as_error())
        except Exception as exc:  # noqa: BLE001 - settle the token even on local I/O failures
            logger.exception("[GatewayExtensions] cannot %s %s", operation, package_id)
            report = _failure(
                package_id, operation,
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
            )
        finally:
            if token is not None:
                await _finish_operation(
                    service,
                    token,
                    report=None if report is None else replace(report, operation=admission),
                    active=self._runtime.active_record(package_id),
                    cleanup_pending=False,
                )
        return report or _failure(
            package_id, operation,
            operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason="enabled state did not change"),
        )

    async def _reload_reported(self, package_id: str) -> ActivationReport:
        assert self._report is not None
        service = self._report
        record = self._runtime.active_record(package_id)
        if record is None:
            return _failure(
                package_id,
                "reload",
                operation_error(
                    StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED,
                    package_id=package_id,
                    reason="package is not active; cannot reload",
                ),
            )
        root = self._store.version_dir(package_id, record.version)
        if not has_manifest(root):
            root = record.root
        try:
            manifest = self._store.read_manifest(root, require_domain=False)
        except ExtensionFailure as exc:
            return _failure(package_id, "reload", exc.as_error())
        if _domain_of(manifest) != DOMAIN_GATEWAY:
            return _failure(
                package_id,
                "reload",
                operation_error(
                    StatusCode.EXTENSION_MANIFEST_INVALID,
                    reason="package.domain must be gateway",
                ),
            )

        states = tuple((await service.read_packages()).values())
        error = evaluate_reload(
            self._runtime.active_package_records(),
            package_id,
            manifest,
            external_packages=states,
        )
        if error is not None:
            return _failure(package_id, "reload", error)

        token: PackageOperationToken | None = None
        report: ActivationReport | None = None
        try:
            token = await service.begin_operation(manifest, "reload")
            await service.wait_for_dependencies(token)
            await service.validate_operation(token, manifest, "reload")
            report = await self._publish_manifest(manifest, root, "reload")
        except ExtensionFailure as exc:
            report = _failure(package_id, "reload", exc.as_error())
        except Exception as exc:  # noqa: BLE001 - a local failure is a report, not a crash
            logger.exception("[GatewayExtensions] cannot reload %s", package_id)
            report = _failure(
                package_id,
                "reload",
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
            )
        finally:
            if token is not None:
                await _finish_operation(
                    service,
                    token,
                    report=report,
                    active=self._runtime.active_record(package_id),
                    cleanup_pending=False,
                )
        return report or _failure(
            package_id,
            "reload",
            operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason="package did not start"),
        )

    async def _uninstall_reported(self, package_id: str) -> ActivationReport:
        assert self._report is not None
        service = self._report
        record = self._runtime.active_record(package_id)
        try:
            versions = self._store.managed_versions(
                package_id,
                known_versions=tuple(item.version for item in self.gateway_installed(package_id)),
            )
        except ExtensionFailure as exc:
            return _failure(package_id, "uninstall", exc.as_error())
        if record is None and not versions:
            return _failure(
                package_id,
                "uninstall",
                operation_error(StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED, package_id=package_id),
            )
        if self._runtime.inflight_count(package_id) > 0:
            return _failure(
                package_id,
                "uninstall",
                operation_error(
                    StatusCode.EXTENSION_PACKAGE_BUSY,
                    package_id=package_id,
                    reason="package handlers are still running",
                ),
            )

        manifest = self._manifest_for(package_id, record, versions)
        if manifest is None:
            return _failure(
                package_id,
                "uninstall",
                operation_error(StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED, package_id=package_id),
            )

        token: PackageOperationToken | None = None
        try:
            token = await service.begin_operation(manifest, "uninstall")
            await service.validate_operation(token, manifest, "uninstall")
        except ExtensionFailure as exc:
            # Nothing changed yet: the copies stay and the token is released as failed.
            report = _failure(package_id, "uninstall", exc.as_error())
            if token is not None:
                await _finish_operation(
                    service,
                    token,
                    report=report,
                    active=record,
                    cleanup_pending=bool(self.gateway_installed(package_id)),
                )
            return report
        # Closing the splash is the commit point: browsers already show it gone, so the
        # uninstall runs to its end even if the caller is cancelled (S_01 section 3.2).
        return await _run_to_end(
            self._finish_reported_uninstall(service, token, package_id, versions)
        )

    async def _finish_reported_uninstall(
        self,
        service: PackageInstallReport,
        token: PackageOperationToken,
        package_id: str,
        versions: Sequence[str],
    ) -> ActivationReport:
        """Run the committed part of an uninstall and settle the report token."""

        report: ActivationReport | None = None
        failure: OperationError | None = None
        try:
            await self._close_splashes(package_id)
            self._runtime.stop_package(package_id)
            # Data goes first: if it cannot be removed the copies stay, so a repeated
            # uninstall can retry instead of reporting "not installed".
            try:
                await self._runtime.cleanup_package_data(package_id)
            except Exception as exc:  # noqa: BLE001 - keep the copies so a retry can remove them
                raise ExtensionFailure(
                    StatusCode.EXTENSION_DATA_WRITE_FAILED, reason=str(exc)
                ) from exc
            for version in versions:
                try:
                    with service.operation_scope(token):
                        await run_file_operation(
                            lambda version=version: self._remove_with_retry(
                                package_id, version, missing_ok=True
                            )
                        )
                except ExtensionFailure as exc:
                    failure = exc.as_error()
                    logger.warning(
                        "[GatewayExtensions] cannot delete %s/%s: %s",
                        package_id,
                        version,
                        exc,
                    )
            if failure is None and self._on_released is not None:
                try:
                    self._on_released(package_id)
                except Exception:  # noqa: BLE001 - view cleanup must not fail management
                    logger.exception("[GatewayExtensions] release cleanup failed for %s", package_id)
            report = (
                _success(package_id, "uninstall", active=None)
                if failure is None
                else _failure(package_id, "uninstall", failure)
            )
        except ExtensionFailure as exc:
            failure = exc.as_error()
            report = _failure(package_id, "uninstall", failure)
        except Exception as exc:  # noqa: BLE001 - a local failure is a report, not a crash
            logger.exception("[GatewayExtensions] cannot uninstall %s", package_id)
            report = _failure(
                package_id,
                "uninstall",
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
            )
        finally:
            remaining = bool(self.gateway_installed(package_id))
            await _finish_operation(
                service,
                token,
                report=report,
                active=self._runtime.active_record(package_id),
                cleanup_pending=(report is None or report.status != "SUCCESS") and remaining,
            )
        return report or _failure(
            package_id,
            "uninstall",
            operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason="package was not removed"),
        )

    async def _switch(self, package: Any) -> None:
        """Replace the running version by ``package``, or leave it running (S_01 section 3.2).

        Preparing validates the new version and checks that its handlers can be registered;
        it does not await, so a failure there changes nothing. Closing the running splash is
        the commit point: it already changes what browsers show, so from there the switch
        runs to its end (commit, or abort when the commit fails or the runtime stopped) even
        if the caller is cancelled, and the cancellation is raised afterwards.
        """

        prepared = self._runtime.prepare(package)
        await _run_to_end(self._finish_switch(prepared))

    async def _finish_switch(self, prepared: Any) -> None:
        try:
            await self._close_splashes(prepared.package.package_id)
            self._runtime.commit(prepared)
        except BaseException:
            self._runtime.abort(prepared)
            raise

    async def _close_splashes(self, package_id: str) -> None:
        """Tell a package its playing splash ends before its handlers go away (S_10 section 5)."""

        if self._runtime.is_active_package(package_id):
            await self._runtime.browser.close_splashes(package_id, "removed")

    async def _publish_manifest(
        self, manifest: Manifest, root: Path, operation: str,
    ) -> ActivationReport:
        """Load and publish one store copy; failures keep the previous activation."""

        previous = self._runtime.active_record(manifest.package_id)
        try:
            if self.prepared_packages.prepared:
                await self._switch(load_gateway_package(root, enabled=manifest.enable))
            else:
                await self._switch(load_gateway_package(root))
        except ExtensionFailure as exc:
            return _failure(manifest.package_id, operation, exc.as_error())
        except Exception as exc:  # noqa: BLE001 - one bad package must surface as a report
            logger.exception(
                "[GatewayExtensions] cannot %s %s", operation, manifest.package_id
            )
            return _failure(
                manifest.package_id,
                operation,
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
            )
        active = self._runtime.active_record(manifest.package_id)
        return _success(
            manifest.package_id,
            operation,
            active=active,
            previous_generation=None if previous is None else previous.generation,
        )

    async def _reject(self, manifest: Manifest, error: OperationError) -> None:
        assert self._report is not None
        try:
            await self._report.reject_package(manifest, error)
        except ExtensionFailure:
            logger.exception("[GatewayExtensions] cannot record rejection for %s", manifest.package_id)

    # ── legacy behaviour when no shared report is configured ──────────────

    async def _legacy_install_path(
        self, path: Path, *, for_enable: bool = False,
    ) -> ActivationReport:
        package_id = ""
        try:
            with self._inspection.open_source(path) as opened:
                package_id = opened.manifest.package_id
                check_ids((package_id,), self.prepared_packages.reserved)
                if _domain_of(opened.manifest) != DOMAIN_GATEWAY:
                    return _failure(
                        package_id,
                        "install",
                        operation_error(
                            StatusCode.EXTENSION_DOMAIN_MISMATCH,
                            reason=f"package belongs to {_domain_of(opened.manifest)!r}",
                        ),
                    )
                active = self._runtime.active_record(opened.manifest.package_id)
                if (
                    not for_enable
                    and active is not None
                    and active.version == opened.manifest.version
                ):
                    return _failure(
                        package_id,
                        "install",
                        operation_error(
                            StatusCode.EXTENSION_PACKAGE_EXISTS,
                            package_id=package_id,
                            display_name=opened.manifest.display_name or package_id,
                        ),
                    )
                root = self._store.copy_into_store(opened.root, opened.manifest)
                manifest = opened.manifest
            if for_enable and not manifest.enable:
                # An explicitly enabled copy may still carry the previous disable on disk.
                report = await self._enable(root, manifest)
                self._accepted_roots.add(root.resolve())
                return report
        except ExtensionFailure as exc:
            return _failure(package_id or path.stem, "install", exc.as_error())
        except Exception as exc:  # noqa: BLE001 - report, never raise to the frame
            logger.exception("[GatewayExtensions] cannot install %s", path)
            return _failure(
                package_id or path.stem,
                "install",
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
            )
        previous = self._runtime.active_record(package_id)
        if not manifest.enable:
            # A disabled copy is kept but never published.
            if self._runtime.is_active_package(package_id):
                await self._disable(root, manifest)
            self._accepted_roots.add(root.resolve())
            return _success(package_id, "install", active=None)
        package = None
        try:
            package = load_gateway_package(root, enabled=manifest.enable if self.prepared_packages.prepared else None)
            await self._switch(package)
        except BaseException as exc:
            # The copy stays only if the switch committed (a cancellation after the commit
            # point still completes it); otherwise it must not be enabled at the next start.
            current = self._runtime.current_activation(package_id)
            if package is None or current is None or current.package is not package:
                try:
                    self._store.remove_installed(package_id, root.name)
                except ExtensionFailure:
                    logger.exception("[GatewayExtensions] cannot roll back %s", root)
            if not isinstance(exc, Exception):
                raise
            logger.exception("[GatewayExtensions] cannot publish %s", package_id)
            return _failure(
                package_id,
                "install",
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
            )
        self._accepted_roots.add(root.resolve())
        return _success(
            package_id,
            "install",
            active=self._runtime.active_record(package_id),
            previous_generation=None if previous is None else previous.generation,
        )

    async def _legacy_reload(self, package_id: str) -> ActivationReport:
        record = self._runtime.active_record(package_id)
        root = self._store.version_dir(package_id, record.version) if record is not None else None
        if root is None or not has_manifest(root):
            root = self._highest(package_id)
        if root is None:
            return _failure(
                package_id,
                "reload",
                operation_error(StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED, package_id=package_id),
            )
        previous = record
        try:
            manifest = self._store.read_manifest(root, require_domain=True)
            if manifest.domain != DOMAIN_GATEWAY:
                raise ExtensionFailure(StatusCode.EXTENSION_DOMAIN_MISMATCH, package_id=package_id)
            if not manifest.enable:
                return _success(package_id, "reload", active=None)
            enabled = manifest.enable if self.prepared_packages.prepared else None
            await self._switch(load_gateway_package(root, enabled=enabled))
        except Exception as exc:  # noqa: BLE001 - one bad package must surface as a report
            logger.exception("[GatewayExtensions] cannot reload %s", package_id)
            return _failure(
                package_id,
                "reload",
                operation_error(StatusCode.EXTENSION_LOAD_FAILED, reason=str(exc)),
            )
        return _success(
            package_id,
            "reload",
            active=self._runtime.active_record(package_id),
            previous_generation=None if previous is None else previous.generation,
        )

    async def _legacy_uninstall(self, package_id: str) -> ActivationReport:
        try:
            # A busy package keeps everything; nothing has changed yet.
            self._runtime.require_idle(package_id)
        except ExtensionFailure as exc:
            return _failure(package_id, "uninstall", exc.as_error())
        # Closing the splash is the commit point: from there the uninstall runs to its end
        # even if the caller is cancelled (S_01 section 3.2).
        return await _run_to_end(self._legacy_finish_uninstall(package_id))

    async def _legacy_finish_uninstall(self, package_id: str) -> ActivationReport:
        versions = self.gateway_installed(package_id)
        try:
            # The check repeats right before unpublishing because closing the splash
            # awaits (a call started meanwhile still keeps the package, though its
            # splash has closed).
            await self._close_splashes(package_id)
            released = self._runtime.stop_package(package_id)
        except ExtensionFailure as exc:
            return _failure(package_id, "uninstall", exc.as_error())
        if not versions and not released:
            return _failure(
                package_id,
                "uninstall",
                operation_error(StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED, package_id=package_id),
            )
        try:
            # Data goes first: if it cannot be removed the copies stay, so
            # a repeated uninstall can retry instead of reporting "not installed".
            await self._runtime.cleanup_package_data(package_id)
        except Exception as exc:  # noqa: BLE001 - surface as a report and keep the copies
            logger.warning("[GatewayExtensions] cannot delete data of %s: %s", package_id, exc)
            return _failure(
                package_id,
                "uninstall",
                operation_error(StatusCode.EXTENSION_DATA_WRITE_FAILED, reason=str(exc)),
            )
        failure: OperationError | None = None
        for package in versions:
            try:
                await asyncio.to_thread(self._remove_with_retry, package.package_id, package.version)
            except ExtensionFailure as exc:
                failure = exc.as_error()
                logger.warning("[GatewayExtensions] cannot delete %s: %s", package.root, exc)
        if self._on_released is not None:
            try:
                self._on_released(package_id)
            except Exception:  # noqa: BLE001 - view cleanup must not fail management
                logger.exception("[GatewayExtensions] release cleanup failed for %s", package_id)
        if failure is not None:
            return _failure(package_id, "uninstall", failure)
        return _success(package_id, "uninstall", active=None)

    # ── internals ─────────────────────────────────────────────────────────

    def _highest(self, package_id: str, *, compatible_only: bool = True) -> Path | None:
        versions = [
            package for package in self.gateway_installed(package_id)
            if not compatible_only or package_supports_host(package.root)
        ]
        if not versions:
            return None
        if self.prepared_packages.prepared:
            chosen = self.prepared_packages.selected([package.root for package in versions])
            if len(chosen) == 1:
                return chosen[0]
        return max(versions, key=lambda package: _version_key(package.version)).root

    async def _enable(self, root: Path, manifest: Manifest) -> ActivationReport:
        """Persist true, then publish the selected version; undo on failure."""
        package_id = manifest.package_id
        active = self._runtime.active_record(package_id)
        self._store.set_enabled(package_id, manifest.version, True)
        if active is not None:
            return _success(package_id, "enable", active=active)
        package = None
        try:
            package = load_gateway_package(root, enabled=True if self.prepared_packages.prepared else None)
            await self._switch(package)
        except BaseException as exc:
            current = self._runtime.current_activation(package_id)
            if package is None or current is None or current.package is not package:
                self._store.set_enabled(package_id, manifest.version, False)
            if not isinstance(exc, Exception):
                raise
            raise ExtensionFailure(
                StatusCode.EXTENSION_LOAD_FAILED,
                package_id=package_id,
                reason=str(exc),
                cause=exc,
            ) from exc
        return _success(package_id, "enable", active=self._runtime.active_record(package_id))

    async def _disable(self, root: Path, manifest: Manifest) -> ActivationReport:
        """Unpublish the selected package without deleting its install copy."""
        del root
        package_id = manifest.package_id
        released = self._runtime.unpublish(package_id)
        self._store.set_enabled(package_id, manifest.version, False)
        if released and self._on_released is not None:
            try:
                self._on_released(package_id)
            except Exception:  # noqa: BLE001 - view cleanup must not fail management
                logger.exception("[GatewayExtensions] release cleanup failed for %s", package_id)
        return _success(package_id, "disable", active=None)

    def _find_root(self, package_id: str, version: str) -> Path | None:
        managed = self._store.version_dir(package_id, version)
        if self._store.is_managed_root(managed):
            # The id/version claim belongs to a bundle member registered for
            # this host. A broken member must fail instead of silently loading
            # a same-version standalone copy.
            if managed.is_dir() and has_manifest(managed):
                return managed
            return None
        for package in self.gateway_installed(package_id):
            if package.version == version:
                return package.root
        return None

    def _manifest_for(
        self,
        package_id: str,
        record: ActivePackageRecord | None,
        versions: Sequence[str],
    ) -> Manifest | None:
        if record is not None:
            return Manifest(
                schema_version=1,
                package_id=record.package_id,
                version=record.version,
                display_name=None,
                description=None,
                requires_host=None,
                requires_packages=record.requires_packages,
                extensions=(),
                domain=record.domain,
            )
        roots = [
            item.root for item in self.gateway_installed(package_id) if item.version in versions
        ]
        for root in reversed(roots):
            try:
                return self._store.read_manifest(root, require_domain=False)
            except ExtensionFailure:
                continue
        if versions:
            return Manifest(
                schema_version=1,
                package_id=package_id,
                version=sorted(versions, key=_version_key)[-1],
                display_name=None,
                description=None,
                requires_host=None,
                requires_packages=(),
                extensions=(),
                domain=DOMAIN_GATEWAY,
            )
        return None

    def _remove_standalone_directory(self, package_id: str, version: str) -> None:
        """Delete exactly ``<store>/<id>/<version>``, never a registered member root."""

        for part in (package_id, version):
            invalid_name = not part or part in {".", ".."}
            if invalid_name or "/" in part or "\\" in part:
                raise ExtensionFailure(
                    StatusCode.EXTENSION_INSTALL_COPY_FAILED,
                    reason="refusing to delete a package path with invalid components",
                )
        store = Path(self.install_dir).resolve()
        package_dir = store / package_id
        target = package_dir / version
        unsafe = (
            target.parent.parent != store
            or package_dir.is_symlink()
            or target.is_symlink()
        )
        if unsafe:
            raise ExtensionFailure(
                StatusCode.EXTENSION_INSTALL_COPY_FAILED,
                reason="refusing to delete a path outside the install store",
            )
        if not target.exists():
            return
        if not target.is_dir() or not has_manifest(target):
            raise ExtensionFailure(
                StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED,
                package_id=package_id,
                reason=f"install store has no {package_id} {version}",
            )
        for entry in target.rglob("*"):
            if entry.is_symlink():
                raise ExtensionFailure(
                    StatusCode.EXTENSION_INSTALL_COPY_FAILED,
                    reason=f"symbolic links are not allowed in a package: {entry}",
                )
        for attempt in range(1, _DELETE_ATTEMPTS + 1):
            try:
                shutil.rmtree(target)
                break
            except FileNotFoundError:
                break
            except OSError:
                if attempt == _DELETE_ATTEMPTS:
                    raise
                time.sleep(_DELETE_BACKOFF_SECONDS * attempt)
        try:
            package_dir.rmdir()
        except OSError:
            pass

    def _remove_with_retry(
        self, package_id: str, version: str, *, missing_ok: bool = False,
    ) -> None:
        """Delete one copy, retrying transient file locks held by other processes."""

        for attempt in range(1, _DELETE_ATTEMPTS + 1):
            try:
                if missing_ok:
                    self._store.remove_installed(package_id, version, missing_ok=True)
                else:
                    self._store.remove_installed(package_id, version)
                return
            except ExtensionFailure:
                if attempt == _DELETE_ATTEMPTS:
                    raise
                time.sleep(_DELETE_BACKOFF_SECONDS * attempt)


async def _run_to_end(operation: Awaitable[Any]) -> Any:
    """Await ``operation`` past every cancellation of the caller, then re-raise the first one.

    Used after a management operation's commit point, where stopping halfway would leave
    browsers and packages in a state no version describes. Like agent-core's
    ``run_file_operation``, it keeps waiting until the task has really finished (a repeated
    cancellation must not detach it) and reads its result so a failure is logged, not lost.
    """

    task = asyncio.ensure_future(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError as cancelled:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:  # noqa: BLE001 - read below; the cancellation is what propagates
                break
        if not task.cancelled() and task.exception() is not None:
            logger.error(
                "[GatewayExtensions] management operation failed after its caller was cancelled",
                exc_info=task.exception(),
            )
        raise cancelled


async def _finish_operation(
    service: PackageInstallReport,
    token: PackageOperationToken,
    *,
    report: ActivationReport | None,
    active: ActivePackageRecord | None,
    cleanup_pending: bool,
) -> None:
    """Commit a completed package result without hiding that local result."""

    try:
        await service.finish_operation(
            token,
            report=report,
            active=active,
            cleanup_pending=cleanup_pending,
        )
    except ExtensionFailure:
        logger.exception("could not commit package operation result")


def _success(
    package_id: str,
    operation: str,
    *,
    active: ActivePackageRecord | None,
    previous_generation: int | None = None,
) -> ActivationReport:
    return ActivationReport(
        plan_id="",
        package_id=package_id,
        operation=operation,
        status="SUCCESS",
        previous_generation=previous_generation,
        current_generation=None if active is None else active.generation,
    )


def _failure(package_id: str, operation: str, error: OperationError) -> ActivationReport:
    return ActivationReport(
        plan_id="",
        package_id=package_id,
        operation=operation,
        status="FAILED",
        previous_generation=None,
        current_generation=None,
        error=error,
    )


def _domain_of(manifest: Manifest) -> str:
    value = (manifest.domain or "").strip().lower()
    return value or DOMAIN_AGENT_SERVER


def _version_key(version: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return (0,)


def _record_recovery_change(
    install_dir: Path,
    data_dir: Path | None,
    action: str,
    reports: Sequence[ActivationReport],
) -> None:
    """Persist successful transitions without affecting Gateway package results."""
    package_ids = [report.package_id for report in reports if report.status == "SUCCESS"]
    if not package_ids:
        return
    try:
        SystemPluginRecovery(install_dir, data_dir).record(action, package_ids)
    except Exception:  # noqa: BLE001 - recovery history must not break a successful operation
        logger.warning("[GatewayExtensions] could not record system plugin recovery history", exc_info=True)


def _host_version() -> str | None:
    """Running JiuwenSwarm host version, for Core's requires.host checks."""

    return host_version()
