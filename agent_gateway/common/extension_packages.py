# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Consume a prepared package snapshot without depending on the application launcher."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from openjiuwen.core.extension.conflicts import ConflictDiagnostics
from openjiuwen.core.extension.install_state import InstallState
from openjiuwen.core.extension.package_manager import PackageManager
from openjiuwen.core.extension.schema.manifest import Manifest

STATE_VERSION = 2


def state_path(install_dir: Path) -> Path:
    """Keep the existing ledger location even for a custom package store."""
    return Path(install_dir).expanduser().resolve().parent / "extension" / "system_plugin_install_state.json"


def builtin_ids(data: Mapping[str, Any]) -> frozenset[str]:
    """Conflicting packages still reserve their IDs, including all bundle members."""
    ids = {key for issue in data.get("builtin_conflicts", ()) for key in issue["ids"]}
    for item in data.get("builtins", ()):
        ids.add(item["package_id"])
        ids.update(member["package_id"] for member in item.get("members", ()))
    return frozenset(ids)


def reserved_ids(install_dir: Path) -> frozenset[str]:
    path = state_path(install_dir)
    return builtin_ids(InstallState(path).read()) if path.is_file() else frozenset()


def masked_packages(data: Mapping[str, Any]) -> dict[str, str]:
    """Map an installed ordinary ID to the built-in ID hiding that package."""
    reserved = builtin_ids(data)
    blocked = {row["package_id"]: row["package_id"] for row in data.get("packages", ()) if row["package_id"] in reserved}
    for bundle in data.get("bundles", ()):
        for key in (bundle["bundle_id"], *(member["package_id"] for member in bundle.get("members", ()))):
            if key in reserved:
                blocked[bundle["bundle_id"]] = key
                break
    return blocked


def collision_message(package_id: str, locale: str = "zh") -> str:
    if locale.startswith("en"):
        return (f'Plugin ID "{package_id}" is used by a built-in system plugin. '
                'Change package.id in manifest.json before reinstalling.')
    return f"插件 ID “{package_id}” 已被内置系统插件使用，请修改 manifest.json 中的 package.id 后重新安装。"


class BuiltinPackageError(ValueError):
    """A management operation attempted to use an application-owned identity."""

    def __init__(self, package_id: str) -> None:
        self.package_id = package_id
        self.detail_key = "connectorMarket.systemPlugin.builtinId"
        self.detail_params = {"id": package_id}
        super().__init__(collision_message(package_id))


def check_ids(ids: Collection[str], reserved: Collection[str]) -> None:
    for package_id in ids:
        if package_id in reserved:
            raise BuiltinPackageError(package_id)


def bundle_blocked(bundle: Any, reserved: Collection[str]) -> bool:
    return bundle.bundle_id in reserved or any(member.package_id in reserved for member in bundle.members)


def save_records(data: dict[str, Any], packages: Mapping[str, Any], bundles: Mapping[str, Any]) -> None:
    """Replace only the record arrays and maintain the version preference atomically."""
    data["packages"] = [asdict(packages[key]) for key in sorted(packages)]
    if bundles:
        data["bundles"] = [asdict(bundles[key]) for key in sorted(bundles)]
    else:
        data.pop("bundles", None)
    if data.get("schema_version") != STATE_VERSION:
        return
    last = data.setdefault("last_active_version", {})
    existing = {(record.package_id, record.version) for record in packages.values()}
    for package_id, version in list(last.items()):
        if (package_id, version) not in existing:
            del last[package_id]
    for record in packages.values():
        if record.enabled and record.active and record.status == "active":
            last[record.package_id] = record.version


def builtin_members(data: Mapping[str, Any]) -> Iterator[tuple[Path, Mapping[str, Any]]]:
    """Yield standalone roots and bundle members, never the container itself."""
    for item in data.get("builtins", ()):
        root = Path(item["install_path"])
        if item.get("members"):
            for member in item["members"]:
                yield root / member["path"], member
        else:
            yield root, item


class PreparedPackages:
    """Bind both hosts to one launcher's decisions. Legacy hosts opt in via migration."""

    def __init__(self, install_dir: Path) -> None:
        self.directory = Path(install_dir).expanduser().resolve()
        self.state = InstallState(state_path(self.directory))
        data = self.state.read() if self.state.path.is_file() else {}
        self.prepared = data.get("schema_version") == STATE_VERSION
        self.reserved = builtin_ids(data)
        self.roots = tuple(builtin_members(data))
        self.builtin_dir = Path(data["builtin_install_dir"]) if self.roots else None

    def diagnostics(self, report_path: Path) -> ConflictDiagnostics:
        return ConflictDiagnostics(report_path, install_state=self.state if self.prepared else None)

    def bind(self, manager: PackageManager) -> None:
        """Register only this startup's read-only backend roots, including peer dependencies."""
        if not self.prepared:
            return
        manager.switches = self
        for root, item in self.roots:
            if item["domain"] in {"gateway", "agentserver"}:
                manager.register_managed_root(
                    item["package_id"], item["version"], root,
                    match_domain=False, read_only_store=self.builtin_dir,
                )

    def selected(self, roots: Sequence[Path]) -> tuple[Path, ...]:
        """Select the previous version before Core applies its highest-version rule."""
        if not self.prepared:
            return tuple(roots)
        data = self.state.read()
        choices = dict(data.get("last_active_version", {}))
        for item in data.get("packages", ()):
            if item["enabled"] and item["active"]:
                choices[item["package_id"]] = item["version"]
        blocked = masked_packages(data)
        claimed = {
            member["package_id"] for bundle in data.get("bundles", ())
            if bundle.get("active") and bundle["bundle_id"] not in blocked
            for member in bundle.get("member_records", ()) if member.get("active")
        }
        result = []
        for root in roots:
            if root.parent.parent == self.directory:
                package_id = root.parent.name
                if package_id in self.reserved or package_id in claimed or choices.get(package_id, root.name) != root.name:
                    continue
            result.append(root)
        return tuple(result)

    def record_startup(self, domain: str, reports: Sequence[Any], active: Sequence[Any]) -> None:
        """Keep an enabled selection on load failure so the next launch can retry it."""
        if not self.prepared:
            return
        loaded = {Path(record.root).resolve() for record in active}
        failed = {
            report.package_id: report.error.message for report in reports
            if report.status == "FAILED" and report.error is not None
        }

        def change(data: dict[str, Any]) -> bool:
            changed = False
            for row in data.get("packages", ()):
                if row["domain"] != domain or row["package_id"] in self.reserved or not row["enabled"]:
                    continue
                if row.get("status") == "uninstalling":
                    continue
                if Path(row["install_path"]) in loaded:
                    row.update(active=True, status="active", error="")
                elif row["package_id"] in failed and row["active"]:
                    row.update(active=False, status="failed", error=failed[row["package_id"]])
                else:
                    continue
                changed = True
            return changed

        self.state.update(change)

    def install_enabled(self, root: Path, manifest: Manifest) -> bool:
        """An explicit reinstall of an existing standalone version requests activation."""
        if root.resolve() == self.directory / manifest.package_id / manifest.version:
            return True
        return self.enabled(root, manifest)

    def enabled(self, root: Path, manifest: Manifest) -> bool:
        """Uploaded copies default to on. A conflict choice applies only to its staged copy."""
        if not self.prepared:
            return manifest.enable
        root = root.resolve()
        data = self.state.read()
        for rows in data.get("conflicts", {}).get("candidates", {}).values():
            for row in rows:
                if Path(row["root"]) == root and row["package_id"] == manifest.package_id:
                    return row.get("disabled") != "1"
        row = self._record(data, root, manifest)
        return row.get("enabled", True) if row is not None else True

    def _record(self, data: dict[str, Any], root: Path, manifest: Manifest) -> dict[str, Any] | None:
        if root == self.directory / manifest.package_id / manifest.version:
            for item in data.get("packages", ()):
                if item["package_id"] == manifest.package_id and item["version"] == manifest.version:
                    return item
        for bundle in data.get("bundles", ()):
            base = self.directory / bundle["bundle_id"] / bundle["version"]
            for member in bundle.get("member_records", ()):
                path = Path(member.get("root") or base / "plugins" / member["package_id"])
                if path == root and member["package_id"] == manifest.package_id and member["version"] == manifest.version:
                    return member
        return None

    def set_enabled(self, root: Path, manifest: Manifest, enabled: bool) -> None:
        """Commit only the verified copy. Preserve the last selected version when switching off."""
        check_ids((manifest.package_id,), self.reserved)

        def change(data: dict[str, Any]) -> None:
            record = self._record(data, root, manifest)
            if record is None:
                if root != self.directory / manifest.package_id / manifest.version:
                    raise ValueError("unknown managed package root")
                record = {
                    "package_id": manifest.package_id, "version": manifest.version, "domain": manifest.domain,
                    "origin": "user", "install_path": str(root),
                }
                data.setdefault("packages", []).append(record)
            record.update(enabled=enabled, active=enabled, status="active" if enabled else "disabled", error="")
            if root.parent.parent == self.directory:
                data.setdefault("last_active_version", {})[manifest.package_id] = manifest.version

        self.state.update(change)
