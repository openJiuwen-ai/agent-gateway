from __future__ import annotations

import json
from datetime import date
from importlib import metadata
from pathlib import Path

_DISTRIBUTION_NAMES = ("openjiuwen-agent-gateway", "agent-gateway")
_BUILD_METADATA_PATH = Path(__file__).resolve().parents[1] / "resources" / "build-metadata.json"
_PYPROJECT_PATH = Path(__file__).resolve().parents[2] / "pyproject.toml"


def get_runtime_build_date() -> str:
    """Read the immutable packaging date; old packages and source have no date."""
    try:
        payload = json.loads(_BUILD_METADATA_PATH.read_text(encoding="utf-8"))
        value = payload.get("build_date") if isinstance(payload, dict) else None
        if not isinstance(value, str) or len(value) != 10:
            return ""
        return date.fromisoformat(value).isoformat()
    except (OSError, ValueError):
        return ""


def _read_source_version() -> str:
    """Fallback for source checkouts without installed distribution metadata."""
    try:
        import tomllib

        payload = tomllib.loads(_PYPROJECT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    project = payload.get("project")
    version = project.get("version") if isinstance(project, dict) else None
    return version.strip() if isinstance(version, str) else ""


def get_runtime_version() -> str:
    """Return the installed Gateway distribution version, else the source version."""
    for name in _DISTRIBUTION_NAMES:
        try:
            installed = metadata.version(name).strip()
        except (metadata.PackageNotFoundError, ValueError):
            continue
        if installed:
            return installed
    return _read_source_version() or "unknown"


def get_runtime_version_label() -> str:
    """Return a language-neutral version and packaging date for diagnostics."""
    version = get_runtime_version()
    build_date = get_runtime_build_date()
    return f"{version} · {build_date}" if build_date else version


__version__ = get_runtime_version()
