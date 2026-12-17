# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Select the same system plugin copies for conflict checks in both hosts."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from openjiuwen.core.extension.bundle import bundle_version_dir
from openjiuwen.core.extension.conflicts import ConflictDiagnostics
from openjiuwen.core.extension.errors import ExtensionFailure
from openjiuwen.core.extension.manifest import load_manifest
from openjiuwen.core.extension.package_manager import PackageManager
from openjiuwen.core.extension.schema.manifest import Manifest

from agent_gateway.common.extension_packages import PreparedPackages, bundle_blocked
from openjiuwen.core.extension.versions import parse_version


class ConflictChoiceError(ValueError):
    """A localized choice error safe to display without exposing SDK or file details."""


def conflict_failure_message(locale: str, *, query: bool) -> str:
    """Keep unexpected failures distinct from an empty or successfully resolved snapshot."""
    if query:
        return ("Could not check plugin conflicts. Please try again." if locale == "en"
                else "暂时无法查询插件冲突，请重试。")
    return ("Could not resolve this plugin conflict. Please try again." if locale == "en"
            else "未能处理这个插件冲突，请重试。")


@dataclass(frozen=True, slots=True)
class ConflictSelection:
    """Manifests and exact action targets from the same scan."""

    manifests: list[Manifest]
    roots: dict[str, Path]
    bundles: dict[str, dict[str, str | bool]]


def select_conflict_packages(
    manager: PackageManager, diagnostics: ConflictDiagnostics, *,
    accepted: Collection[Path], active: Sequence[Any], packages: Collection[Any], bundles: Collection[Any],
    starting: bool, extra_roots: Sequence[Path] = (), enabling: tuple[str, str] | None = None,
) -> ConflictSelection:
    """Resolve the startup snapshot, shared ledger and explicit operations without rescanning disk."""
    install_dir = manager.store.resolve()
    policy = manager.switches if isinstance(manager.switches, PreparedPackages) else None
    reserved = policy.reserved if policy else frozenset()
    roots = set(accepted)
    effective: dict[str, Path] = {}
    inactive: set[Path] = set()
    for record in packages:
        if record.package_id in reserved or record.domain not in {"agentserver", "gateway"}:
            continue
        expected = install_dir / record.package_id / record.version
        root = Path(record.install_path or expected).resolve()
        if root != expected or not root.is_relative_to(install_dir):
            continue
        if record.status == "uninstalling":
            roots.discard(root)
            continue
        roots.add(root)
        if not starting:
            if record.active and record.enabled and record.status == "active":
                effective[record.package_id] = root
            else:
                inactive.add(root)
    for bundle in bundles:
        if bundle_blocked(bundle, reserved):
            continue
        container = bundle_version_dir(install_dir, bundle.bundle_id, bundle.version)
        for member in bundle.member_records:
            root = Path(member.root or container / "plugins" / member.package_id).resolve()
            if not root.is_relative_to(container) or not root.is_relative_to(install_dir):
                continue
            if not bundle.active or not member.active:
                roots.discard(root)
                continue
            roots.add(root)
            if starting or (member.enabled and member.status == "active"):
                effective[member.package_id] = root
            else:
                inactive.add(root)
    for record in active:
        root = Path(record.root).resolve()
        effective[record.package_id] = root
        inactive.discard(root)

    if policy and starting:
        roots = set(policy.selected(tuple(roots)))
    candidates: set[Path] = set()
    pending: dict[str, str] = {}
    if not starting:
        for domain in ("agentserver", "gateway"):
            candidates.update(root for _, root in diagnostics.candidates(domain))
        candidates.update(Path(root).resolve() for root in extra_roots)
        pending = {row["package_id"]: row["version"] for row in diagnostics.pending_enables().values()}
        if enabling is not None:
            pending[enabling[0]] = enabling[1]

    # Read candidates first. An enabled replacement shadows the running copy
    # during this trial, but a disabled upload must not replace that copy.
    selected: dict[str, tuple[Manifest, Path]] = {}
    domains: dict[str, set[str | None]] = {}
    replacing: set[str] = set()
    for root in [*sorted(candidates), *sorted(roots - candidates)]:
        try:
            manifest = manager.read_manifest(root, require_domain=True)
            manager.validate_manifest(manifest, match_domain=False)
        except ExtensionFailure:
            continue
        key = manifest.package_id
        if manifest.is_bundle or (key in reserved and not manager.is_read_only(key)):
            continue
        installed_copy = root not in candidates and root.parent.parent == install_dir
        if installed_copy and (key != root.parent.name or manifest.version != root.name):
            continue
        if key in pending:
            # A standalone and a bundle member may share the same id/version.
            if manifest.version != pending[key] or root != install_dir / key / pending[key]:
                continue
            manifest = replace(manifest, enable=True)
        elif root in candidates:
            if policy and root in extra_roots and root.parent.parent == install_dir:
                # An explicit install of an existing copy requests activation, even if currently off.
                manifest = replace(manifest, enable=policy.install_enabled(root, manifest))
            if not manifest.enable and key in effective:
                continue
            replacing.add(key)
        elif key in effective and root != effective[key]:
            continue
        elif key in replacing:
            # The candidate takes precedence, but the installed copy still
            # counts here so a replacement cannot take over another host's ID.
            domains.setdefault(key, set()).add(manifest.domain)
            continue
        elif root in inactive:
            manifest = replace(manifest, enable=False)
        # The filters above exclude copies shadowed by an explicit target or
        # a running instance. Without either, even inactive copies compete
        # for the same ID. Version alone cannot decide which domain owns it.
        domains.setdefault(key, set()).add(manifest.domain)
        previous = selected.get(key)
        if previous is None or parse_version(manifest.version) > parse_version(previous[0].version):
            selected[key] = manifest, root
    selected = {key: value for key, value in selected.items() if len(domains[key]) == 1}
    targets = {key: root for key, (_, root) in selected.items()}
    return ConflictSelection(
        [manifest for manifest, _ in selected.values()], targets,
        _conflict_bundles(bundles, diagnostics, targets, install_dir=install_dir, staged=bool(candidates)),
    )


def _conflict_bundles(
    bundles: Collection[Any], diagnostics: ConflictDiagnostics, roots: Mapping[str, Path], *,
    install_dir: Path, staged: bool,
) -> dict[str, dict[str, str | bool]]:
    """Match selected copies by path, never just by a shared member id.

    Both products use the same ledger format. A staged enable operates on an
    existing bundle, whereas discarding a new upload only cancels that upload.
    """
    if not roots:
        return {}
    selected: dict[str, tuple[Path, bool]] = {}
    for bundle in bundles:
        container = bundle_version_dir(install_dir, bundle.bundle_id, bundle.version).resolve()
        if not container.is_relative_to(install_dir):
            continue
        for member in bundle.member_records:
            root = roots.get(member.package_id)
            if root is not None and root.is_relative_to(container):
                selected[member.package_id] = (container, False)
    for domain in (("agentserver", "gateway") if staged else ()):
        for container, metadata in diagnostics.candidate_containers(domain):
            for package_id, root in roots.items():
                if root != container and root.is_relative_to(container):
                    selected[package_id] = (container, metadata.get("workflow") != "enable_bundle")

    result = {}
    for container, is_candidate in set(selected.values()):
        try:
            manifest = load_manifest(container, require_domain=False)
        except ExtensionFailure:
            continue
        if not manifest.is_bundle:
            continue
        for package_id, owner in selected.items():
            if owner == (container, is_candidate):
                result[package_id] = {
                    "id": manifest.package_id, "name": manifest.display_name or manifest.package_id,
                    **({"name_en": manifest.display_name_en} if manifest.display_name_en else {}),
                    "version": manifest.version, "staged": is_candidate,
                }
    return result
