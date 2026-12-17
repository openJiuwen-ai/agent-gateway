# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Prepare copied extension state before either product host opens the SDK report."""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import portalocker
import yaml

logger = logging.getLogger(__name__)

_PATH_FIELDS = frozenset({"install_path", "root", "manifest_path"})


def _relocate_paths(value: Any, old: Path, new: Path, key: str = "") -> Any:
    if isinstance(value, dict):
        return {name: _relocate_paths(item, old, new, name) for name, item in value.items()}
    if isinstance(value, list):
        return [_relocate_paths(item, old, new, key) for item in value]
    if key not in _PATH_FIELDS or not isinstance(value, str) or not value:
        return value
    path = Path(value)
    if not path.is_absolute():
        return value
    try:
        relative = path.resolve().relative_to(old)
    except ValueError:
        return value
    return str(new / relative)


def _workspace_read_lock(path: Path) -> portalocker.Lock:
    """Share Core's per-file lock only while reading, never during migration."""
    lock = path.with_name(path.name + ".lock")
    if path.is_symlink() or lock.is_symlink():
        raise ValueError("extension state and lock must not be symbolic links")
    return portalocker.Lock(str(lock), mode="a+b", timeout=5, check_interval=0.05)


def _read_document(path: Path) -> dict[str, Any] | None:
    """Skip malformed copies. A temporary I/O failure must not commit a partial migration."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError:
        logger.warning("Ignoring malformed extension state during migration: %s", path, exc_info=True)
        return None
    if not isinstance(document, dict):
        logger.warning("Ignoring non-object extension state during migration: %s", path)
        return None
    return document


def _write_json(path: Path, value: Any) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def prepare_copied_extension_workspace(install_dir: Path, report_path: Path) -> bool:
    """Move inherited paths to this workspace, without importing plugin code.

    The SDK owns its report and will rebuild an orphan report. Hosts must run
    this before opening it: only hosts know which product records must survive
    a copied workspace. The diagnostic lock serializes both hosts; the marker
    inside the existing snapshot makes the conversion safe to retry after a
    crash while the old report is still present.
    """
    install_dir = Path(install_dir).expanduser().resolve()
    report_path = Path(report_path).expanduser()
    if report_path.is_symlink():
        raise ValueError("extension report must not be a symbolic link")
    report_path = report_path.resolve()
    diagnostics = report_path.with_name(report_path.stem + "-conflicts.json")
    from agent_gateway.common.extension_packages import STATE_VERSION, state_path

    ledger = state_path(install_dir)
    old = None
    if report_path.is_file():
        try:
            with _workspace_read_lock(report_path):
                raw = report_path.read_text(encoding="utf-8")
            report = yaml.safe_load(raw)
        except (OSError, UnicodeError, yaml.YAMLError):
            # Preserve recovery access to a broken report. Core validates
            # its own file when the installation service opens.
            return False
        old_value = report.get("install_dir") if isinstance(report, dict) else None
        if not isinstance(old_value, str) or not Path(old_value).is_absolute():
            return False
        old = Path(old_value).resolve()
        if old == install_dir:
            return False
    elif not diagnostics.is_file() and not ledger.is_file():
        # Opening recovery in a pristine workspace must not create state.
        return False
    diagnostics.parent.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(str(diagnostics) + ".lock", mode="a+b", timeout=5):
        if diagnostics.is_symlink():
            raise ValueError("extension diagnostics must not be a symbolic link")
        # A host ahead of us may have migrated the ledger while the SDK report
        # still points to the old workspace. Only trust the marker read here.
        inherited: dict[str, Any] = {}
        if ledger.is_file():
            with _workspace_read_lock(ledger):
                inherited = _read_document(ledger) or {}
        migrated = inherited.get("schema_version") == STATE_VERSION
        snapshot = inherited.get("conflicts", {}) if migrated else _read_document(diagnostics) or {}
        marker = snapshot.get("workspace_install_dir")
        if isinstance(marker, str) and Path(marker).is_absolute():
            # A copy may omit the SDK's temporary report. A previous product
            # migration can also be newer than a report not yet rebuilt.
            old = Path(marker).resolve()
        if old is None or old == install_dir:
            return False
        # Do not rewrite records while an existing host owns this report.
        owners = report_path.with_suffix(".locks")
        with ExitStack() as stack:
            if owners.is_dir():
                for owner in owners.glob("*.lock"):
                    stack.enter_context(portalocker.Lock(
                        str(owner), mode="a+b", timeout=0,
                        flags=portalocker.LockFlags.EXCLUSIVE | portalocker.LockFlags.NON_BLOCKING,
                    ))
            # The two hosts historically locate their installation ledger
            # relative to the package root; recovery history follows data_dir.
            ledger_dirs = {report_path.parent, install_dir.parent / "extension"}
            documents = [(directory / "system_plugin_install_state.json", "system_plugin_install_state.json.lock")
                         for directory in ledger_dirs]
            documents.append((report_path.parent / "system_plugin_recovery.json", "system_plugin_recovery.lock"))
            for path, lockname in documents:
                if not path.is_file():
                    continue
                if path.parent != report_path.parent and path.parent.resolve().parent != install_dir.parent:
                    raise ValueError("extension ledger directory is outside the current workspace")
                if path.is_symlink():
                    raise ValueError("extension state file must not be a symbolic link")
                with portalocker.Lock(str(path.parent / lockname), mode="a+b", timeout=5):
                    document = _read_document(path)
                    if document is not None:
                        if migrated and path == ledger:
                            document["conflicts"] = {"domains": {}, "workspace_install_dir": str(install_dir)}
                            document.pop("startup_id", None)
                            document.pop("builtins", None)
                            document.pop("builtin_conflicts", None)
                        _write_json(path, _relocate_paths(document, old, install_dir))
            # Pending operations belong to the source processes, not the new user.
            for filename in ("system_plugin_recovery_endpoint.json", "system_plugin_recovery_restart.json"):
                (report_path.parent / filename).unlink(missing_ok=True)
            staging = report_path.parent / "conflict-staging"
            if staging.is_symlink():
                staging.unlink()
            elif staging.is_dir():
                if staging.resolve().parent != report_path.parent:
                    raise ValueError("conflict staging directory is outside extension data")
                shutil.rmtree(staging)
            if not migrated:
                _write_json(diagnostics, {"domains": {}, "workspace_install_dir": str(install_dir)})
    return True
