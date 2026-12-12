# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-owned application settings: splash preferences, the appearance layer order and host methods (S_10).

The splash order and the appearance layer order are cross-package settings, so they belong to the
host and not to any package store. The host methods are answered by a BUILTIN
``gateway.request`` handler: USER request policies decide first, so a package
that requires a login also guards these methods (S_01 section 6).
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from agent_gateway.extensions_v2.models import GatewayRequestInput, GatewayRequestOutput, GatewayRoute

if TYPE_CHECKING:
    from agent_gateway.extensions_v2.runtime import GatewayRuntime

logger = logging.getLogger(__name__)

HOST_DIR = "host"
SPLASH_FILE = "splash.json"
APPEARANCE_FILE = "appearance.json"
RECORD_VERSION = 1
METHOD_SPLASH_SETTINGS = "webui.splash.settings"
METHOD_SPLASH_UPDATE = "webui.splash.settings.update"
METHOD_UPLOAD_BEGIN = "webui.upload.begin"
HOST_METHODS = frozenset({METHOD_SPLASH_SETTINGS, METHOD_SPLASH_UPDATE, METHOD_UPLOAD_BEGIN})
CODE_BAD_REQUEST = "BAD_REQUEST"
CODE_SETTINGS_WRITE_FAILED = "SETTINGS_WRITE_FAILED"


class HostRequestError(ValueError):
    """A host method refused its parameters; ``code`` goes to the deny error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _ids(value: Any) -> list[str] | None:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        return None
    return value if len(set(value)) == len(value) else None


def _replace_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Replace a host record atomically; raises ``OSError`` and leaves the old file on failure."""
    directory = path.parent
    if directory.is_symlink():
        raise OSError("host settings directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / f".{path.name}.{uuid4().hex}.tmp"
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


class _HostOrderRecord:
    """Shared version-1 JSON persistence and package install-order bookkeeping."""

    _record_label: str = "host settings"

    def __init__(self, data_dir: Path, filename: str) -> None:
        self.path = Path(data_dir) / HOST_DIR / filename
        self.installed: list[str] = []

    def _read_versioned_record(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("version") != RECORD_VERSION:
                raise ValueError(f"unexpected {self._record_label}")
            return raw
        except (OSError, UnicodeError, ValueError) as exc:
            logger.warning("[GatewayExtensions] ignore %s %s: %s", self._record_label, self.path, exc)
            return None

    def _payload(self) -> dict[str, Any]:
        return {"version": RECORD_VERSION, "installed": self.installed}

    def _save(self) -> None:
        """Persist bookkeeping; a failure is logged and retried by the next write."""
        try:
            _replace_json(self.path, self._payload())
        except OSError as exc:
            logger.warning("[GatewayExtensions] cannot save %s %s: %s", self._record_label, self.path, exc)

    def note_installed(self, package_id: str) -> None:
        """Append a package the first time it is published."""
        if package_id not in self.installed:
            self.installed.append(package_id)
            self._save()


class AppearanceOrder(_HostOrderRecord):
    """Install order of application packages: the layer order of appearance parts (S_08 section 5).

    A package is appended when it is first published, so a later install is a higher layer; reloads,
    upgrades and restarts keep its place, and uninstalling forgets it.
    """

    _record_label = "appearance order"

    def __init__(self, data_dir: Path) -> None:
        super().__init__(data_dir, APPEARANCE_FILE)

    def load(self) -> None:
        """Read the saved record; an unreadable record counts as empty."""
        self.installed = []
        raw = self._read_versioned_record()
        if raw is None:
            return
        installed = _ids(raw.get("installed"))
        if installed is None:
            logger.warning("[GatewayExtensions] ignore appearance order %s: unexpected appearance order", self.path)
            return
        self.installed = installed

    def forget(self, package_id: str) -> None:
        """Drop an uninstalled package."""
        if package_id in self.installed:
            self.installed = [item for item in self.installed if item != package_id]
            self._save()

    def rank(self, package_id: str) -> int:
        """Layer of a package: higher is above; packages missing from the record lie below all others."""
        try:
            return self.installed.index(package_id)
        except ValueError:
            return -1


class SplashPreferences(_HostOrderRecord):
    """Install order, user order and disabled splash providers (S_10 section 4)."""

    _record_label = "splash preferences"

    def __init__(self, data_dir: Path) -> None:
        super().__init__(data_dir, SPLASH_FILE)
        self.order: list[str] | None = None
        self.disabled: list[str] = []

    @property
    def customized(self) -> bool:
        """Whether the user saved an order."""
        return self.order is not None

    def load(self) -> None:
        """Read the saved record; an unreadable record counts as empty."""
        self.installed, self.order, self.disabled = [], None, []
        raw = self._read_versioned_record()
        if raw is None:
            return
        installed = _ids(raw.get("installed"))
        disabled = _ids(raw.get("disabled"))
        order = raw.get("order")
        if installed is None or disabled is None or (order is not None and _ids(order) is None):
            logger.warning("[GatewayExtensions] ignore splash preferences %s: unexpected splash preferences", self.path)
            return
        self.installed, self.order, self.disabled = installed, order, disabled

    def _payload(self) -> dict[str, Any]:
        return {"version": RECORD_VERSION, "installed": self.installed, "order": self.order, "disabled": self.disabled}

    def _write(self, installed: list[str], order: list[str] | None, disabled: list[str]) -> None:
        """Replace the saved record atomically; raises ``OSError`` and leaves the old file on failure."""
        _replace_json(
            self.path, {"version": RECORD_VERSION, "installed": installed, "order": order, "disabled": disabled}
        )

    def forget(self, package_id: str) -> None:
        """Drop an uninstalled package from every record."""
        changed = package_id in self.installed or package_id in self.disabled or package_id in (self.order or ())
        if not changed:
            return
        self.installed = [item for item in self.installed if item != package_id]
        self.disabled = [item for item in self.disabled if item != package_id]
        if self.order is not None:
            self.order = [item for item in self.order if item != package_id]
        self._save()

    def ordered(self, active: Iterable[str]) -> list[str]:
        """Active providers in effective order: user order first, then install order."""
        remaining = list(active)
        rank = {package_id: index for index, package_id in enumerate(self.installed)}
        remaining.sort(key=lambda package_id: rank.get(package_id, len(rank)))
        if self.order is None:
            return remaining
        first = [package_id for package_id in self.order if package_id in remaining]
        return first + [package_id for package_id in remaining if package_id not in first]

    def enabled(self, package_id: str) -> bool:
        return package_id not in self.disabled

    def update(self, params: Mapping[str, Any], active: list[str]) -> set[str]:
        """Apply a validated update and return the providers it newly disabled."""
        if not params or set(params) - {"order", "disabled"}:
            raise HostRequestError(CODE_BAD_REQUEST, "update accepts order and disabled")
        order = self.order
        if "order" in params:
            order = params["order"]
            if order is not None and (_ids(order) is None or set(order) - set(active)):
                raise HostRequestError(CODE_BAD_REQUEST, "order lists unique active splash providers")
        disabled = self.disabled
        if "disabled" in params:
            chosen = _ids(params["disabled"])
            if chosen is None or set(chosen) - set(active):
                raise HostRequestError(CODE_BAD_REQUEST, "disabled lists unique active splash providers")
            # Inactive packages keep their record until they are uninstalled.
            disabled = [item for item in self.disabled if item not in active] + chosen
        newly = set(disabled) - set(self.disabled)
        order = list(order) if order is not None else None
        disabled = list(disabled)
        # A user choice counts only once it is saved; on failure the previous state stays in effect.
        try:
            self._write(self.installed, order, disabled)
        except OSError as exc:
            logger.warning("[GatewayExtensions] cannot save splash preferences %s: %s", self.path, exc)
            raise HostRequestError(CODE_SETTINGS_WRITE_FAILED, "splash settings could not be saved") from exc
        self.order, self.disabled = order, disabled
        return newly


def _empty(params: Mapping[str, Any]) -> None:
    if params:
        raise HostRequestError(CODE_BAD_REQUEST, "this method takes no parameters")


def splash_settings(runtime: GatewayRuntime) -> dict[str, Any]:
    """Every splash provider in effective order, with its enabled flag (S_10 section 3.2)."""
    browser = runtime.browser
    preferences = browser.splash_preferences
    providers = []
    for provider in browser.splash_providers(include_disabled=True):
        package_id = provider["package_id"]
        providers.append({**provider, "title": browser.package_title(package_id),
                          "enabled": preferences.enabled(package_id)})
    return {"providers": providers, "customized": preferences.customized}


async def answer_host_method(runtime: GatewayRuntime, request: GatewayRequestInput) -> dict[str, Any]:
    """Answer one host method or raise :class:`HostRequestError`."""
    params = dict(request.params)
    browser = runtime.browser
    if request.method == METHOD_SPLASH_SETTINGS:
        _empty(params)
        return splash_settings(runtime)
    if request.method == METHOD_SPLASH_UPDATE:
        active = [provider["package_id"] for provider in browser.splash_providers(include_disabled=True)]
        newly = browser.splash_preferences.update(params, active)
        for package_id in sorted(newly):
            await browser.close_splashes(package_id, "disabled")
        return splash_settings(runtime)
    return await browser.transfers.begin_upload(request)


def build_host_request_handler(runtime: GatewayRuntime):
    """BUILTIN ``gateway.request`` handler for host methods, registered after the gate."""

    async def host_request(event, ops, next_handler):
        del ops
        request = event.event_input
        if (not isinstance(request, GatewayRequestInput) or request.transport != "websocket"
                or request.method not in HOST_METHODS):
            return await next_handler(event)
        try:
            response = await answer_host_method(runtime, request)
        except HostRequestError as exc:
            return GatewayRequestOutput(handled=True, route=GatewayRoute.DENY.value,
                                        error={"code": exc.code, "message": str(exc)})
        return GatewayRequestOutput(handled=True, route=GatewayRoute.CONSUME.value, response=response)

    return host_request
