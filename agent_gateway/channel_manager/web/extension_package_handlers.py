# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Forward V2 package-management requests to the AgentServer.

The AgentServer owns install, uninstall, reload, enablement and every catalog
view for both package domains. The Gateway forwards each management frame
unchanged, then reconciles its own domain members from the shared records so
Gateway packages load or unload exactly as they do at install time. Management
frames never enter the extension bus, so an extension cannot intercept its own
uninstall. Queries are the exception: the AgentServer answers for its own
domain only, so the Gateway merges its local snapshot into every query
response and answers a Gateway package query locally.

The authentication gate applies to every inbound frame, including management
frames: a request without an ``authorization`` header is answered with
``AUTH_REQUIRED`` by the BUILTIN gate before it reaches this module. Before a
login-owning package is published the gate stays inert, so management remains
reachable and the first login package can be installed.
"""

from __future__ import annotations

import asyncio
import logging
import math
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from e2a.message import ReqMethod
from openjiuwen.core.events import PackageInstallOutcome
from openjiuwen.core.extension.conflicts import ConflictDiagnostics, StartupConflictPendingError

from agent_gateway.common.extension_conflicts import ConflictChoiceError, conflict_failure_message
from agent_gateway.common.extension_packages import PreparedPackages, collision_message
from agent_gateway.extensions_v2.management.install_state import (
    ExtensionBundleRecord,
    ExtensionInstallRecord,
    ExtensionInstallState,
)
from agent_gateway.extensions_v2.manifest import DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY, has_manifest
from agent_gateway.routing.e2a_proxy import proxy_unary_request

_SYNC_METHODS = frozenset(
    {
        ReqMethod.EXTENSIONS_V2_IMPORT,
        ReqMethod.EXTENSIONS_V2_INSTALL,
        ReqMethod.EXTENSIONS_V2_UNINSTALL,
        ReqMethod.EXTENSIONS_V2_RELOAD,
        ReqMethod.EXTENSIONS_V2_SET_ENABLED,
    }
)

logger = logging.getLogger(__name__)


def register_extension_package_handlers(channel: Any, resolve_client: Callable[[], Any]) -> None:
    """Forward every management frame and sync this host from shared records."""

    def create_handler(method: ReqMethod) -> Callable[..., Awaitable[None]]:
        async def handler(
            ws: Any,
            req_id: str,
            params: dict[str, Any],
            session_id: str | None,
            user_id: str | None = None,
        ) -> None:
            inspecting = method == ReqMethod.EXTENSIONS_V2_IMPORT and params.get("inspect") is True
            if method in (ReqMethod.EXTENSIONS_V2_IMPORT, ReqMethod.EXTENSIONS_V2_INSTALL) and not inspecting:
                from agent_gateway.extensions_v2.assembly import get_gateway_runtime

                runtime = get_gateway_runtime()
                if runtime is not None:
                    try:
                        runtime.packages.ensure_install_allowed()
                    except StartupConflictPendingError as exc:
                        locale = "en" if params.get("locale") == "en" else "zh"
                        await channel.send_response(ws, req_id, ok=False, error=exc.message(locale))
                        return
            # Install/import (and enabling a container) may return pending
            # members; load this domain while the AgentServer works, then once
            # more before the response is sent.
            enabling = method == ReqMethod.EXTENSIONS_V2_SET_ENABLED and params.get("enable") is True
            if method in (ReqMethod.EXTENSIONS_V2_IMPORT, ReqMethod.EXTENSIONS_V2_INSTALL) or enabling:
                await _forward_with_member_sync(
                    channel=channel,
                    resolve_client=resolve_client,
                    ws=ws,
                    req_id=req_id,
                    params=params,
                    session_id=session_id,
                    user_id=user_id,
                    method=method,
                )
                return
            if method == ReqMethod.EXTENSIONS_V2_QUERY:
                await _forward_query_with_local_state(
                    channel=channel,
                    resolve_client=resolve_client,
                    ws=ws,
                    req_id=req_id,
                    params=params,
                    session_id=session_id,
                    user_id=user_id,
                )
                return
            if method == ReqMethod.EXTENSIONS_V2_SET_ENABLED and params.get("issue_id"):
                if await _resolve_gateway_conflict(channel, ws, req_id, params):
                    return
            if method == ReqMethod.EXTENSIONS_V2_CATALOG:
                await _forward_catalog_with_local_state(
                    channel=channel,
                    resolve_client=resolve_client,
                    ws=ws,
                    req_id=req_id,
                    params=params,
                    session_id=session_id,
                    user_id=user_id,
                )
                return
            # The AgentServer owns package management for both domains.
            await proxy_unary_request(
                channel=channel,
                agent_client=resolve_client(),
                ws=ws,
                req_id=req_id,
                params=params,
                session_id=session_id,
                user_id=user_id,
                req_method=method,
                label=method.value,
                timeout_seconds=_request_timeout(),
                drop_params=("session_id",),
                preserve_error_payload=True,
                on_done=(
                    _management_on_done(method, params) if method in _SYNC_METHODS else None
                ),
                transform_payload=_refresh_management_payload if method in _SYNC_METHODS else None,
            )

        return handler

    for method in (
        ReqMethod.EXTENSIONS_V2_QUERY,
        ReqMethod.EXTENSIONS_V2_CATALOG,
        ReqMethod.EXTENSIONS_V2_SHOW,
        ReqMethod.EXTENSIONS_V2_IMPORT,
        ReqMethod.EXTENSIONS_V2_INSTALL,
        ReqMethod.EXTENSIONS_V2_UNINSTALL,
        ReqMethod.EXTENSIONS_V2_RELOAD,
        ReqMethod.EXTENSIONS_V2_SET_ENABLED,
        ReqMethod.EXTENSIONS_V2_FILE_LIST,
        ReqMethod.EXTENSIONS_V2_FILE_READ,
    ):
        channel.register_method(method.value, create_handler(method))


_SYNC_POLL_SECONDS = 0.5
# Runtime enable waits for one actual loader acknowledgement only. The shared
# report's longer dependency window is reserved for cross-process startup.
_ENABLE_ACK_TIMEOUT = 30.0


async def _sync_gateway_members() -> None:
    """Load or unload this host's members without failing the management frame."""

    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    runtime = get_gateway_runtime()
    if runtime is None or not runtime.config.enabled:
        return
    try:
        await runtime.sync_container_members()
    except Exception:  # noqa: BLE001 - the AgentServer response stays authoritative
        logger.warning("[GatewayExtensions] member sync after management failed", exc_info=True)


async def _sync_after_management(ok: bool, payload: dict[str, Any]) -> None:
    """Reconcile this host from shared records after every management response.

    A failed install or version switch rolls the records back on the AgentServer;
    the Gateway must also release anything it loaded from the temporary claims.
    """

    if ok and payload.get("pending_conflict"):
        return
    await _sync_gateway_members()


def _management_on_done(
    method: ReqMethod,
    params: Mapping[str, Any],
) -> Callable[[bool, dict[str, Any]], Awaitable[None]]:
    """Reconcile first, then record the transitions this request really caused.

    The AgentServer answers Gateway-domain disable and uninstall without calling
    this host's manager, so only the request layer knows a user action took
    effect. Capture the state before forwarding: sync still engineers every
    other change (startup convergence, version switches, bundle members), and
    those must not turn into disable or uninstall records.
    """

    package_id = params.get("package_id")
    if not isinstance(package_id, str) or not package_id:
        return _sync_after_management
    if method == ReqMethod.EXTENSIONS_V2_SET_ENABLED and params.get("enable") is False:
        action: str | None = "disable"
    elif method == ReqMethod.EXTENSIONS_V2_UNINSTALL:
        action = "uninstall"
    else:
        return _sync_after_management
    before = _gateway_package_state(package_id)

    async def followup(ok: bool, payload: dict[str, Any]) -> None:
        await _sync_after_management(ok, payload)
        if not ok:
            return
        after = _gateway_package_state(package_id)
        changed = _left_running(before, after) if action == "disable" else _copy_removed(before, after)
        if changed:
            await _record_recovery_change(action, package_id)

    return followup


_PackageState = tuple[str | None, str | None, frozenset[str]]


def _gateway_package_state(package_id: str) -> _PackageState:
    """Return the loaded version, the standard-copy version and installed versions.

    The middle element is the version this host loaded from the standard
    ``install_dir/<package_id>/<version>`` directory. Only that copy is
    uninstalled through the manager, which records the change itself; every
    other removed copy is deleted file-only.
    """

    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    runtime = get_gateway_runtime()
    if runtime is None or not runtime.config.enabled:
        return None, None, frozenset()
    loaded: str | None = None
    managed: str | None = None
    try:
        standard_root = Path(runtime.config.install_dir) / package_id
        for record in runtime.packages.active_records():
            if record.package_id != package_id:
                continue
            version = str(record.version)
            if loaded is None:
                loaded = version
            root = getattr(record, "root", None)
            if root is not None and Path(root).resolve() == (standard_root / version).resolve():
                managed = version
    except Exception:  # noqa: BLE001 - an unreadable snapshot records nothing
        logger.warning("[GatewayExtensions] could not read the loaded %s state", package_id, exc_info=True)
    versions: set[str] = set()
    try:
        for entry in (Path(runtime.config.install_dir) / package_id).iterdir():
            if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith("."):
                versions.add(entry.name)
    except FileNotFoundError:
        # A cancelled candidate never had an installed directory. The last
        # installed copy can also disappear between the before/after checks.
        pass
    except OSError:
        logger.warning("[GatewayExtensions] could not read the installed %s versions", package_id, exc_info=True)
    return loaded, managed, frozenset(versions)


def _left_running(before: _PackageState, after: _PackageState) -> bool:
    """Whether a disable request stopped a package that was running before it."""

    return before[0] is not None and after[0] is None


def _copy_removed(before: _PackageState, after: _PackageState) -> bool:
    """Whether an uninstall request deleted a copy the manager did not record.

    ``manager.uninstall`` records the copy it unloads, but only when that copy
    is the one loaded from the standard directory. A stopped version, another
    version of a multi-version install, a bundle member and a copy shadowed by
    another loaded root are all removed file-only, so this layer must record
    them. Recording the standard copy again would duplicate the manager record.
    """

    removed = before[2] - after[2]
    if not removed:
        return False
    managed = {before[1]} if before[1] in removed else set()
    return bool(removed - managed)


async def _record_recovery_change(action: str, package_id: str) -> None:
    """Append one recovery record without failing the management response."""

    from agent_gateway.common.system_plugin_recovery import SystemPluginRecovery
    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    runtime = get_gateway_runtime()
    if runtime is None or not runtime.config.enabled:
        return
    data_dir = getattr(runtime.config, "recovery_data_dir", None)
    try:
        recovery = SystemPluginRecovery(
            Path(runtime.config.install_dir),
            Path(data_dir) if data_dir else None,
        )
        await asyncio.to_thread(recovery.record, action, (package_id,))
    except Exception:  # noqa: BLE001 - recovery history must not break management
        logger.warning(
            "[GatewayExtensions] could not record recovery history for %s",
            package_id,
            exc_info=True,
        )


async def _forward_query_with_local_state(
    *,
    channel: Any,
    resolve_client: Callable[[], Any],
    ws: Any,
    req_id: str,
    params: dict[str, Any],
    session_id: str | None,
    user_id: str | None,
) -> None:
    """Answer one query with both this host's facts and the AgentServer's.

    The AgentServer scopes its own query to the AgentServer domain, so Gateway
    packages reach the front end only when this host merges its snapshot into
    the response. A query for one Gateway package is answered locally: the
    AgentServer rejects it as a domain mismatch instead of returning an empty
    state. Every other failure keeps the AgentServer response as authoritative.
    """

    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    runtime = get_gateway_runtime()
    if params.get("conflicts") is True and runtime is not None and runtime.config.report_path is not None:
        locale = params.get("locale", "zh")
        if locale not in ("zh", "en") or set(params) - {"conflicts", "locale"}:
            await channel.send_response(ws, req_id, ok=False, error="Invalid conflict query", code="INVALID_PARAMS")
            return
        try:
            snapshot = await runtime.packages.conflict_snapshot(locale)
            diagnostics = _conflict_diagnostics(runtime)
            cancelled = diagnostics.cancelled_operations()
        except Exception:  # Keep diagnostics failures out of the generic RPC error response.
            logger.warning("[GatewayExtensions] conflict query failed", exc_info=True)
            await channel.send_response(ws, req_id, ok=False, error=conflict_failure_message(locale, query=True))
            return
        await channel.send_response(ws, req_id, ok=True, payload={
            "conflicts": snapshot, "cancelled_operations": cancelled,
        })
        return
    manager = None
    install_dir: Path | None = None
    if runtime is not None and runtime.config.enabled and params.get("conflicts") is not True:
        try:
            manager = runtime.packages
        except Exception:  # noqa: BLE001 - the AgentServer response stays authoritative
            logger.warning("[GatewayExtensions] local package manager unavailable", exc_info=True)
        raw_install_dir = getattr(runtime.config, "install_dir", None)
        if raw_install_dir:
            install_dir = Path(raw_install_dir)
    package_id = params.get("package_id")
    if not isinstance(package_id, str) or not package_id:
        package_id = None
    state: dict[str, Any] | None = None
    records: dict[str, ExtensionInstallRecord] = {}
    if manager is not None:
        state, records = await asyncio.to_thread(
            _read_local_query_state, manager, install_dir, package_id,
            "en" if params.get("locale") == "en" else "zh",
        )
    if manager is not None and package_id is not None:
        try:
            local_only = await manager.get_package_domain(package_id) == DOMAIN_GATEWAY
        except Exception:  # noqa: BLE001 - forward when the domain cannot be confirmed
            logger.warning(
                "[GatewayExtensions] could not resolve %s domain", package_id, exc_info=True,
            )
            local_only = False
        if local_only:
            if state is None:
                await channel.send_response(
                    ws,
                    req_id,
                    ok=False,
                    error="Gateway package state is unavailable",
                    code="SERVICE_UNAVAILABLE",
                )
                return
            await channel.send_response(
                ws,
                req_id,
                ok=True,
                payload={"state": _merge_query_states(state, {}, records)},
            )
            return

    await proxy_unary_request(
        channel=channel,
        agent_client=resolve_client(),
        ws=ws,
        req_id=req_id,
        params=params,
        session_id=session_id,
        user_id=user_id,
        req_method=ReqMethod.EXTENSIONS_V2_QUERY,
        label=ReqMethod.EXTENSIONS_V2_QUERY.value,
        timeout_seconds=_request_timeout(),
        drop_params=("session_id",),
        preserve_error_payload=True,
        transform_payload=(
            _merge_remote_query(state, records) if manager is not None else None
        ),
    )


def _conflict_diagnostics(runtime: Any) -> ConflictDiagnostics:
    """Reuse the runtime's ledger selection, including hosts with a standalone report."""
    policy = getattr(runtime.packages, "prepared_packages", None)
    if isinstance(policy, PreparedPackages) and policy.prepared:
        return policy.diagnostics(runtime.config.report_path)
    return ConflictDiagnostics(runtime.config.report_path)


async def _resolve_gateway_conflict(
    channel: Any, ws: Any, req_id: str, params: dict[str, Any],
) -> bool:
    """Handle a selected Gateway package locally; forward AgentServer choices."""
    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    runtime = get_gateway_runtime()
    if runtime is None or runtime.config.report_path is None:
        return False
    package_id = params.get("package_id")
    issue_id = params.get("issue_id")
    if not isinstance(package_id, str) or not isinstance(issue_id, str):
        return False
    locale = params.get("locale", "zh")
    try:
        result = await _gateway_conflict_result(runtime, params, package_id, issue_id, locale)
    except ConflictChoiceError as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc))
    except Exception:  # Includes failures while establishing which host owns the selected copy.
        logger.warning("[GatewayExtensions] conflict resolution failed", exc_info=True)
        await channel.send_response(ws, req_id, ok=False, error=conflict_failure_message(locale, query=False))
    else:
        if result is None:
            return False
        await channel.send_response(ws, req_id, ok=True, payload=result)
    return True


async def _gateway_conflict_result(
    runtime: Any, params: dict[str, Any], package_id: str, issue_id: str, locale: str,
) -> dict[str, Any] | None:
    """Only an explicit handoff to AgentServer returns None."""
    manager = runtime.packages
    diagnostics = _conflict_diagnostics(runtime)
    if params.get("conflict_action") == "uninstall":
        # The selected copy can be a standalone package and a member with
        # the same id/version can still be running. Use the scoped issue,
        # never the presence of an unrelated bundle in the installation log.
        if any(issue.issue_id == issue_id and package_id in issue.bundles for issue in diagnostics.issues()):
            return None
    # An AgentServer installation may stage a new version of a Gateway-owned
    # id. Its candidate, rather than the old installed copy, owns the choice.
    startup_pending = getattr(manager, "startup_pending", False)
    if not startup_pending and any(
        candidate_id == package_id for candidate_id, _ in diagnostics.candidates(DOMAIN_AGENT_SERVER)
    ):
        return None
    staged = () if startup_pending else diagnostics.candidates(DOMAIN_GATEWAY)
    pending_enable = diagnostics.pending_enables().get(DOMAIN_GATEWAY, {})
    gateway_choice = pending_enable.get("package_id") == package_id or any(
        candidate_id == package_id for candidate_id, _ in staged
    )
    if not gateway_choice:
        gateway_choice = await manager.get_package_domain(package_id) == DOMAIN_GATEWAY
    if not gateway_choice:
        return None
    if params.get("enable") is not False or locale not in ("zh", "en"):
        raise ConflictChoiceError("Invalid conflict selection." if locale == "en" else "冲突处理选项无效。")
    action = params.get("conflict_action", "disable")
    if action not in ("disable", "uninstall"):
        raise ConflictChoiceError("Invalid conflict action." if locale == "en" else "冲突处理方式无效。")
    return await manager.resolve_conflict(issue_id, package_id, locale, action=action)


def _merge_remote_query(
    local_state: Mapping[str, Any] | None,
    records: Mapping[str, ExtensionInstallRecord],
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Build the successful-response projection that adds this host's facts."""

    def merge(payload: dict[str, Any]) -> dict[str, Any]:
        remote = payload.get("state")
        if not isinstance(remote, Mapping) or local_state is None:
            return payload
        return {**payload, "state": _merge_query_states(local_state, remote, records)}

    return merge


async def _forward_catalog_with_local_state(
    *,
    channel: Any,
    resolve_client: Callable[[], Any],
    ws: Any,
    req_id: str,
    params: dict[str, Any],
    session_id: str | None,
    user_id: str | None,
) -> None:
    """Answer one catalog with this host's installed Gateway packages merged in.

    The AgentServer builds the "mine" catalog from its own runtime report and the
    shared install records. A Gateway package that only exists in the install
    directory, such as one copied in while the services restart, never reaches
    that report, so it would stay invisible although this host accepted it. The
    Gateway therefore projects its own snapshot into the same card shape.

    The personal scope (``mine``) appends this host's cards; the marketplace
    scope and requests without an explicit scope keep the AgentServer answer
    unchanged, matching the AgentServer's own default.
    """

    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    runtime = get_gateway_runtime()
    manager = None
    install_dir: Path | None = None
    if runtime is not None and runtime.config.enabled and _catalog_is_mine(params):
        try:
            manager = runtime.packages
        except Exception:  # noqa: BLE001 - the AgentServer response stays authoritative
            logger.warning("[GatewayExtensions] local package manager unavailable", exc_info=True)
        raw_install_dir = getattr(runtime.config, "install_dir", None)
        if raw_install_dir:
            install_dir = Path(raw_install_dir)
    snapshot = (
        await asyncio.to_thread(_read_local_catalog_snapshot, manager, install_dir)
        if manager is not None
        else None
    )

    await proxy_unary_request(
        channel=channel,
        agent_client=resolve_client(),
        ws=ws,
        req_id=req_id,
        params=params,
        session_id=session_id,
        user_id=user_id,
        req_method=ReqMethod.EXTENSIONS_V2_CATALOG,
        label=ReqMethod.EXTENSIONS_V2_CATALOG.value,
        timeout_seconds=_request_timeout(),
        drop_params=("session_id",),
        preserve_error_payload=True,
        transform_payload=_merge_remote_catalog(snapshot, params) if snapshot is not None else None,
    )


_CatalogSnapshot = tuple[
    dict[str, Any],
    dict[str, ExtensionInstallRecord],
    dict[str, dict[str, str]],
    set[Path],
    dict[str, dict[str, Any]],
]


def _preferred_records(packages: list[ExtensionInstallRecord]) -> dict[str, ExtensionInstallRecord]:
    """Aggregate one record per package, preferring the loaded version."""

    records: dict[str, ExtensionInstallRecord] = {}
    for record in packages:
        chosen = records.get(record.package_id)
        if chosen is None or (record.active and not chosen.active):
            records[record.package_id] = record
    return records


def _read_local_catalog_snapshot(
    manager: Any,
    install_dir: Path | None,
) -> _CatalogSnapshot:
    """Read this host's snapshot, install records, display names and member roots off the loop."""

    from agent_gateway.extensions_v2.manifest import read_manifest_document

    try:
        state = manager.query(None)
    except Exception:  # noqa: BLE001 - a local snapshot must not fail the catalog
        logger.warning("[GatewayExtensions] local package query failed", exc_info=True)
        return {}, {}, {}, set(), {}
    records: dict[str, ExtensionInstallRecord] = {}
    member_roots: set[Path] = set()
    if install_dir is not None:
        try:
            store = ExtensionInstallState.for_install_dir(install_dir)
            records = _preferred_records(store.packages())
            # Bundle members are projected inside their container by the
            # AgentServer; never append them as standalone cards here.
            member_roots = {
                Path(member.root).expanduser().resolve()
                for bundle in store.bundles()
                for member in bundle.member_records
                if member.root
            }
        except Exception:  # noqa: BLE001 - records only refine the reported status
            logger.warning("[GatewayExtensions] install records unavailable", exc_info=True)
    displays: dict[str, dict[str, str]] = {}
    meta: dict[str, dict[str, Any]] = {}
    paths: dict[str, Path] = {}
    # Cards show the loaded version, so read its manifest first; installed rows
    # are path-sorted and would otherwise pin meta to the oldest version copy.
    for item in (*_mapping_rows(state.get("active")), *_mapping_rows(state.get("installed_packages"))):
        package_id = str(item.get("package_id") or "")
        root = item.get("install_path") or item.get("root")
        if package_id and root:
            paths.setdefault(package_id, Path(str(root)))
    for package_id, root in paths.items():
        try:
            document = read_manifest_document(root)
        except Exception:  # noqa: BLE001 - the package id remains a usable label
            logger.warning("[GatewayExtensions] manifest unreadable for %s", package_id, exc_info=True)
            continue
        display = document.get("display")
        name = display.get("name") if isinstance(display, Mapping) else None
        displays[package_id] = _localized_text(name, package_id)
        meta[package_id] = {
            "category": _display_category(display),
            "update_time": _manifest_update_time(document, root),
        }
    return state, records, displays, member_roots, meta


def _localized_text(value: Any, fallback: str) -> dict[str, str]:
    """Render one manifest display field as the bilingual text cards expect."""

    if isinstance(value, str) and value.strip():
        return {"zh": value.strip(), "en": value.strip()}
    if isinstance(value, Mapping):
        zh = str(value.get("zh") or "").strip()
        en = str(value.get("en") or "").strip()
        return {"zh": zh or en or fallback, "en": en or zh or fallback}
    return {"zh": fallback, "en": fallback}


def _card_source(origin: str) -> str:
    """Map the shared install origin to the public catalogue source enum."""

    if origin == "hub":
        return "hub"
    if origin == "preset":
        return "builtin"
    return "local"


def _display_category(display: Any) -> str:
    """Read the optional display category from a manifest display block."""

    value = display.get("category") if isinstance(display, Mapping) else None
    return value.strip() if isinstance(value, str) else ""


def _manifest_update_time(document: Mapping[str, Any], root: Path) -> int:
    """Manifest content time, else the manifest file mtime, in Unix milliseconds."""

    parsed = _update_time_value(document.get("update_time"))
    if parsed:
        return parsed
    try:
        return (root / "manifest.json").stat().st_mtime_ns // 1_000_000
    except OSError:
        return 0


def _update_time_value(value: Any) -> int:
    """Normalize a manifest timestamp to Unix milliseconds, matching the AgentServer."""

    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        return _normalize_time_value(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        # Numeric strings follow the numeric magnitude rules; ISO strings do not.
        try:
            return _normalize_time_value(int(text))
        except ValueError:
            try:
                return _normalize_time_value(float(text))
            except ValueError:
                pass
        try:
            return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            return 0
    return 0


def _normalize_time_value(value: int | float) -> int:
    """Normalize seconds, milliseconds or nanoseconds to Unix milliseconds."""

    # json.load accepts NaN/Infinity; int() would raise and fail the whole catalogue.
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    number = int(value)
    if number <= 0:
        return 0
    if number < 10**12:
        return number * 1000
    if number > 10**15:
        return number // 1_000_000
    return number


_CATALOG_FILTER_KEYS = ("page", "page_size", "sort_by", "order", "installed")


def _catalog_request_is_filtered(params: Mapping[str, Any]) -> bool:
    """Whether the AgentServer's filtered or paged answer is authoritative."""

    for key in _CATALOG_FILTER_KEYS:
        if params.get(key) is not None:
            return True
    source = params.get("source")
    if isinstance(source, (list, tuple, set)):
        if any(str(item).strip() for item in source):
            return True
    elif isinstance(source, str) and source.strip():
        return True
    category = params.get("category")
    if isinstance(category, str) and category.strip().lower() not in {"", "all"}:
        return True
    query = params.get("query")
    return isinstance(query, str) and bool(query.strip())


def _catalog_is_mine(params: Mapping[str, Any]) -> bool:
    """Resolve ``scope`` and the 2.0 ``filter`` alias to the personal catalogue."""

    for key in ("scope", "filter"):
        value = str(params.get(key) or "").strip().lower()
        if value:
            return value in {"mine", "local"}
    return False


def _merge_remote_catalog(
    snapshot: _CatalogSnapshot,
    params: Mapping[str, Any] | None = None,
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Build the successful-response projection that appends this host's cards.

    Filtered or paged catalogues are answered by the AgentServer alone: it already
    lists Gateway packages from the shared install records.
    """

    local_state, records, displays, member_roots, meta = snapshot
    filtered = _catalog_request_is_filtered(params or {})

    def merge(payload: dict[str, Any]) -> dict[str, Any]:
        if filtered:
            return payload
        packages = payload.get("packages")
        if packages is None:
            packages = []
        if not isinstance(packages, list):
            return payload
        items = payload.get("items")
        aliases = [packages]
        if isinstance(items, list):
            aliases.append(items)
        existing = {
            str(item.get("id") or item.get("packageId") or "")
            for alias in aliases
            for item in alias
            if isinstance(item, Mapping)
        }
        added = [
            card
            for card in _gateway_catalog_cards(local_state, records, displays, member_roots, meta)
            if card["id"] not in existing
        ]
        if not added:
            return payload
        merged = {**payload, "packages": [*packages, *added]}
        if isinstance(items, list):
            merged["items"] = [*items, *added]
        total = payload.get("total")
        if isinstance(total, int) and not isinstance(total, bool):
            merged["total"] = total + len(added)
        return merged

    return merge


def _gateway_catalog_cards(
    state: Mapping[str, Any],
    records: Mapping[str, ExtensionInstallRecord],
    displays: Mapping[str, Mapping[str, str]],
    member_roots: set[Path] | None = None,
    meta: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Project installed Gateway packages into the AgentServer card shape."""

    meta = meta or {}
    active = {
        str(item.get("package_id")): item
        for item in _mapping_rows(state.get("active"))
        if item.get("package_id")
    }
    installed: dict[str, list[dict[str, Any]]] = {}
    for item in _mapping_rows(state.get("installed_packages")):
        package_id = str(item.get("package_id") or "")
        if package_id:
            installed.setdefault(package_id, []).append(item)
    cards: list[dict[str, Any]] = []
    for package_id in dict.fromkeys([*active, *installed]):
        resolved = _catalog_row(package_id, active, installed, member_roots)
        if resolved is None:
            continue
        row, active_now = resolved
        record = records.get(package_id)
        version = str(row.get("version") or (record.version if record is not None else ""))
        if active_now:
            enabled = True
        elif record is not None:
            enabled = bool(record.enabled) and record.status != "failed" and not record.error
        else:
            enabled = False
        name = displays.get(package_id) or _localized_text(None, package_id)
        origin = record.origin if record is not None else "user"
        detail = meta.get(package_id) or {}
        update_time = int(getattr(record, "update_time", 0) or 0) if record is not None else 0
        if update_time <= 0:
            value = detail.get("update_time")
            update_time = value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0
        cards.append({
            "id": package_id,
            "packageId": package_id,
            "assetId": record.asset_id if record is not None else "",
            "version": version,
            "installedVersion": version,
            "versions": [version] if version else [],
            "displayName": dict(name),
            "displayDescription": {"zh": "", "en": ""},
            "tags": [],
            "category": str(detail.get("category") or ""),
            "update_time": update_time,
            "avatar": None,
            "source": _card_source(origin),
            "origin": origin,
            "kind": "plugin",
            "membersCount": 1,
            "overallStatus": "enabled" if enabled else "disabled",
            "installed": True,
            "active": active_now,
            "enabled": enabled,
        })
    return cards


def _catalog_row(
    package_id: str,
    active: Mapping[str, dict[str, Any]],
    installed: Mapping[str, list[dict[str, Any]]],
    member_roots: set[Path] | None,
) -> tuple[dict[str, Any], bool] | None:
    """Return the first row outside bundle members, plus whether that row is active.

    A member copy and a standalone copy may share one package id; only when
    every reported root is a member does the id stay out of the local cards.
    """

    row = active.get(package_id)
    if row is not None and not _is_bundle_member_root(row, member_roots):
        return row, True
    for candidate in installed.get(package_id, []):
        if not _is_bundle_member_root(candidate, member_roots):
            return candidate, False
    return None


def _is_bundle_member_root(row: Mapping[str, Any], member_roots: set[Path] | None) -> bool:
    """Return whether a reported root is a bundle member projected inside its container."""

    if not member_roots:
        return False
    value = row.get("root") or row.get("install_path")
    if not value:
        return False
    try:
        return Path(str(value)).expanduser().resolve() in member_roots
    except (OSError, RuntimeError, ValueError):
        return False


def _read_local_query_state(
    manager: Any,
    install_dir: Path | None,
    package_id: str | None,
    locale: str = "zh",
) -> tuple[dict[str, Any] | None, dict[str, ExtensionInstallRecord]]:
    """Read this host's snapshot and install records off the event loop.

    ``None`` means the snapshot is unavailable; callers must not report that as
    an empty successful state.
    """

    try:
        state = manager.query(package_id)
    except Exception:  # noqa: BLE001 - a local snapshot must not fail the query
        logger.warning("[GatewayExtensions] local package query failed", exc_info=True)
        return None, {}
    records: dict[str, ExtensionInstallRecord] = {}
    if install_dir is not None:
        try:
            packages = ExtensionInstallState.for_install_dir(install_dir).packages()
            records = _preferred_records(packages)
            policy = getattr(manager, "prepared_packages", None)
            if policy is not None and policy.reserved:
                for row in packages:
                    if row.package_id not in policy.reserved or (package_id and row.package_id != package_id):
                        continue
                    if _add_ordinary_copy(state, install_dir, row):
                        records[row.package_id] = replace(
                            row, active=False, status="failed", error=collision_message(row.package_id, locale),
                        )
        except Exception:  # noqa: BLE001 - records only refine the reported status
            logger.warning("[GatewayExtensions] install records unavailable", exc_info=True)
    return state, records


def _add_ordinary_copy(state: dict[str, Any], install_dir: Path, row: ExtensionInstallRecord) -> bool:
    """Show a masked user copy without exposing the built-in instance with the same ID."""
    if row.domain != DOMAIN_GATEWAY or not row.install_path:
        return False
    root = Path(row.install_path).resolve()
    if root.parent.parent != install_dir.resolve() or root.parent.name != row.package_id or root.name != row.version:
        return False
    if not has_manifest(root):
        return False
    state["installed"].append(str(root))
    state["installed_packages"].append({
        "package_id": row.package_id, "version": row.version, "domain": DOMAIN_GATEWAY, "install_path": str(root),
    })
    return True


def _merge_query_states(
    local: Mapping[str, Any],
    remote: Mapping[str, Any],
    records: Mapping[str, ExtensionInstallRecord] | None = None,
) -> dict[str, Any]:
    """Merge each host's current facts; do not trust legacy cross-domain AgentServer rows."""

    remote = _agentserver_query_state(remote)
    local_packages = _gateway_query_packages(local, records)
    remote_packages = _mapping_rows(remote.get("packages"))
    packages = _unique_rows(local_packages, remote_packages, key=lambda item: str(item.get("package_id") or ""))
    active = _unique_rows(
        _mapping_rows(local.get("active")),
        _mapping_rows(remote.get("active")),
        key=lambda item: str(item.get("package_id") or item.get("root") or ""),
    )
    installed_packages = _unique_rows(
        _mapping_rows(local.get("installed_packages")),
        _mapping_rows(remote.get("installed_packages")),
        key=lambda item: "\0".join(
            str(item.get(name) or "") for name in ("package_id", "version", "install_path")
        ),
    )
    installed = list(dict.fromkeys([
        *[str(item) for item in local.get("installed") or [] if isinstance(item, (str, Path))],
        *[str(item) for item in remote.get("installed") or [] if isinstance(item, (str, Path))],
    ]))
    # package_ids reports successfully activated packages, so installed-but-inactive
    # ids must not leak in through the projected report rows.
    package_ids = list(dict.fromkeys([
        *[str(item) for item in local.get("package_ids") or [] if isinstance(item, str) and item],
        *[str(item) for item in remote.get("package_ids") or [] if isinstance(item, str) and item],
    ]))
    return {
        **dict(remote),
        "active": active,
        "installed": installed,
        "installed_packages": installed_packages,
        "inflight": {**_mapping_value(remote.get("inflight")), **_mapping_value(local.get("inflight"))},
        "published": {**_mapping_value(remote.get("published")), **_mapping_value(local.get("published"))},
        "packages": packages,
        "package_ids": package_ids,
    }


def _agentserver_query_state(state: Mapping[str, Any]) -> dict[str, Any]:
    """Remove Gateway-owned facts from a legacy shared AgentServer report."""

    gateway_ids: set[str] = set()
    gateway_paths: set[str] = set()
    for field in ("active", "installed_packages", "packages"):
        for item in _mapping_rows(state.get(field)):
            if str(item.get("domain") or "").strip().lower() != DOMAIN_GATEWAY:
                continue
            package_id = str(item.get("package_id") or "")
            if package_id:
                gateway_ids.add(package_id)
            path = str(item.get("install_path") or item.get("root") or "")
            if path:
                gateway_paths.add(path)

    def agent_rows(field: str) -> list[dict[str, Any]]:
        return [
            item for item in _mapping_rows(state.get(field))
            if str(item.get("package_id") or "") not in gateway_ids
            and str(item.get("domain") or "").strip().lower() != DOMAIN_GATEWAY
        ]

    return {
        **dict(state),
        "active": agent_rows("active"),
        "installed": [
            str(item) for item in state.get("installed") or []
            if isinstance(item, (str, Path)) and str(item) not in gateway_paths
        ],
        "installed_packages": agent_rows("installed_packages"),
        "inflight": {
            str(key): value for key, value in _mapping_value(state.get("inflight")).items()
            if str(key) not in gateway_ids
        },
        "published": {
            str(key): value for key, value in _mapping_value(state.get("published")).items()
            if str(key) not in gateway_ids
        },
        "packages": agent_rows("packages"),
        "package_ids": [
            str(item) for item in state.get("package_ids") or []
            if isinstance(item, str) and item and item not in gateway_ids
        ],
    }


def _gateway_query_packages(
    state: Mapping[str, Any],
    records: Mapping[str, ExtensionInstallRecord] | None = None,
) -> list[dict[str, Any]]:
    """Project Gateway runtime and installed rows into the shared query report shape.

    Report rows must not derive a failed status from "not active": an installed
    package that is disabled or waiting uses the install record's real status.
    """

    records = records or {}
    active = {
        str(item.get("package_id")): item
        for item in _mapping_rows(state.get("active"))
        if item.get("package_id")
    }
    identities = dict.fromkeys([
        *active,
        *[
            str(item.get("package_id"))
            for item in _mapping_rows(state.get("installed_packages"))
            if item.get("package_id")
        ],
    ])
    rows: list[dict[str, Any]] = []
    for package_id in identities:
        record = active.get(package_id)
        install = records.get(package_id)
        version = record.get("version") if record is not None else None
        requires = {}
        if record is not None:
            requires = {
                str(item.get("package_id")): str(item.get("version") or "")
                for item in _mapping_rows(record.get("requires_packages"))
                if item.get("package_id")
            }
        status = "success" if record is not None else "unknown"
        reason = None
        if install is not None:
            if record is not None:
                status = "success"
            elif install.error:
                status = "failed"
                reason = {"message": install.error}
            elif not install.enabled:
                status = "disabled"
            elif install.status == "active":
                # Stale "active" on a package the runtime did not load.
                status = "standby"
            else:
                status = install.status
        rows.append({
            "package_id": package_id,
            "domain": DOMAIN_GATEWAY,
            "process_id": None,
            "active_version": str(version) if version is not None else None,
            "requires": requires,
            "status": status,
            "reason": reason,
            "pending": None,
        })
    return rows


def _mapping_rows(value: Any) -> list[dict[str, Any]]:
    return [dict(item) for item in value or [] if isinstance(item, Mapping)]


def _mapping_value(value: Any) -> dict[str, Any]:
    return {str(key): item for key, item in value.items()} if isinstance(value, Mapping) else {}


def _unique_rows(
    first: list[dict[str, Any]],
    second: list[dict[str, Any]],
    *,
    key: Callable[[Mapping[str, Any]], str],
) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for item in (*first, *second):
        identity = key(item)
        if identity:
            merged.setdefault(identity, item)
    return list(merged.values())


async def _sync_after_rejection(ok: bool, payload: dict[str, Any]) -> None:
    if not ok:
        await _sync_after_management(ok, payload)


def _standalone_enable_reply(
    params: Mapping[str, Any],
) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None:
    """Pin the same standalone copy the AgentServer selects before it changes the claim."""
    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    runtime = get_gateway_runtime()
    package_id = params.get("package_id")
    if runtime is None or not runtime.config.enabled:
        return None
    if not isinstance(package_id, str) or params.get("version"):
        return None
    store = ExtensionInstallState.for_install_dir(runtime.config.install_dir)
    if store.get_bundle(package_id) is not None:
        return None
    target = store.get(package_id)
    if target is None or target.domain != DOMAIN_GATEWAY:
        return None
    timeout = min(_ENABLE_ACK_TIMEOUT, float(runtime.config.dependency_timeout))
    deadline = asyncio.get_running_loop().time() + timeout

    async def complete(payload: dict[str, Any]) -> dict[str, Any]:
        # Preflight did not publish a claim. No Gateway load can finish
        # before the user acts, so do not enter either synchronization path.
        if payload.get("pending_conflict"):
            return payload
        # A standalone enable always has one report. Preserve upstream errors.
        reports = payload.get("reports")
        if isinstance(reports, list) and len(reports) == 1:
            report = reports[0]
            if isinstance(report, dict) and report.get("package_id") == package_id and report.get("status") == "SUCCESS":
                error = await _standalone_enable_error(runtime, store, target, deadline)
                if error is not None:
                    return {**payload, "reports": [{**report, "status": "FAILED", "error": error}]}
                return payload
        await _sync_after_management(True, payload)
        return payload

    return complete


async def _standalone_enable_error(
    runtime: Any, store: ExtensionInstallState, target: ExtensionInstallRecord, deadline: float,
) -> dict[str, str] | None:
    """Wait for this copy's result; a timeout must not cancel shared runtime work."""
    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    if get_gateway_runtime() is not runtime:
        return {"code": "SERVICE_UNAVAILABLE", "message": "Gateway extension runtime stopped"}
    sync = runtime.request_member_sync()
    loop = asyncio.get_running_loop()
    while True:
        record = await asyncio.to_thread(store.get, target.package_id, target.version)
        if sync.cancelled() or get_gateway_runtime() is not runtime:
            return {"code": "SERVICE_UNAVAILABLE", "message": "Gateway extension runtime stopped"}
        outcome = next((
            item for item in (sync.result() if sync.done() else ())
            if isinstance(item, PackageInstallOutcome) and not item.container_id
            and (item.package_id, item.version) == (target.package_id, target.version)
        ), None)
        if record is not None and record.status == "failed":
            cause = record.error or (outcome.error if outcome is not None else "")
            return {"code": "EXTENSION_LOAD_FAILED", "message": cause or "package did not load"}
        selected = record is not None and record.active and record.enabled
        if not selected or record.status not in {"pending", "active"}:
            return {"code": "EXTENSION_LOAD_FAILED", "message": "Package is no longer selected for enablement"}
        if outcome is not None:
            if outcome.status == "failed":
                return {"code": "EXTENSION_LOAD_FAILED", "message": outcome.error or "package did not load"}
            if outcome.status == "success" and outcome.active and outcome.enabled:
                return None
        if record.status == "active":
            # The AgentServer can publish the claim before the Gateway has loaded it.
            active = runtime.active_record(target.package_id)
            root = Path(record.install_path) if record.install_path else runtime.config.install_dir / target.package_id / target.version
            if active is not None and active.version == target.version and Path(active.root).resolve() == root.resolve():
                return None
        remaining = deadline - loop.time()
        if remaining <= 0:
            return {
                "code": "EXTENSION_ENABLE_TIMEOUT",
                "message": f"Timed out waiting for {target.package_id}@{target.version} to finish enabling",
            }
        delay = min(remaining, _SYNC_POLL_SECONDS)
        if sync.done():
            await asyncio.sleep(delay)
        else:
            await asyncio.wait({sync}, timeout=delay)


async def _forward_with_member_sync(
    *,
    channel: Any,
    resolve_client: Callable[[], Any],
    ws: Any,
    req_id: str,
    params: dict[str, Any],
    session_id: str | None,
    user_id: str | None,
    method: ReqMethod,
) -> None:
    """Forward a container request and load this domain while the AgentServer works.

    The metadata flag asks the AgentServer to require this host's member
    results, so one container succeeds only when every member loaded.
    """

    enable_reply = (
        _standalone_enable_reply(params) if method == ReqMethod.EXTENSIONS_V2_SET_ENABLED else None
    )
    forwarded = proxy_unary_request(
        channel=channel,
        agent_client=resolve_client(),
        ws=ws,
        req_id=req_id,
        params=params,
        session_id=session_id,
        user_id=user_id,
        req_method=method,
        label=method.value,
        timeout_seconds=_request_timeout(),
        drop_params=("session_id",),
        preserve_error_payload=True,
        on_done=_sync_after_rejection if enable_reply else _sync_after_management,
        transform_payload=enable_reply or _refresh_management_payload,
        metadata={"extensions_v2_require_all_members": True},
    )
    if enable_reply is not None:
        await forwarded
        return
    task = asyncio.create_task(forwarded)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=_SYNC_POLL_SECONDS)
            if done:
                break
            await _sync_gateway_members()
        await task
    finally:
        active_error = sys.exc_info()[1]
        if not task.done():
            task.cancel()
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task_error = task.exception()
            if task_error is not None and task_error is not active_error:
                logger.warning(
                    "[GatewayExtensions] forwarded management task failed while draining",
                    exc_info=task_error,
                )


def _refresh_management_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Rewrite results after this host processed its domain's copies."""

    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    runtime = get_gateway_runtime()
    if runtime is None:
        return payload
    from agent_gateway.extensions_v2.management import containers

    store = ExtensionInstallState.for_install_dir(runtime.config.install_dir)
    refreshed = containers.adjust_management_reports(store, dict(payload))
    bundles = refreshed.get("bundles")
    index: dict[tuple[str, str], ExtensionBundleRecord] | None = None
    if isinstance(bundles, list) and any(isinstance(item, dict) for item in bundles):
        index = {}
        for record in store.bundles():
            index[record.bundle_id, record.version] = record
            # bundles() returns the newest version first, as required for unversioned projections.
            index.setdefault((record.bundle_id, ""), record)

    single = refreshed.get("bundle")
    if isinstance(single, dict):
        refreshed["bundle"] = _project_bundle(store, single, index)
    if isinstance(bundles, list):
        refreshed["bundles"] = [
            _project_bundle(store, item, index) if isinstance(item, dict) else item for item in bundles
        ]
    return refreshed


def _project_bundle(
    store: ExtensionInstallState,
    projection: dict[str, Any],
    index: Mapping[tuple[str, str], ExtensionBundleRecord] | None = None,
) -> dict[str, Any]:
    bundle_id = str(projection.get("bundleId") or "")
    version = str(projection.get("version") or "")
    record = store.get_bundle(bundle_id, version) if index is None else index.get((bundle_id, version))
    if record is None:
        return projection
    members: list[dict[str, Any]] = []
    records = {item.package_id: item for item in record.member_records}
    for member in record.members:
        member_record = records.get(member.package_id)
        members.append(
            {
                "packageId": member.package_id,
                "version": member.version,
                "domain": member.domain,
                "status": member_record.status if member_record is not None else "pending",
                "active": bool(member_record.active) if member_record is not None else False,
                "enabled": bool(member_record.enabled) if member_record is not None else False,
                "error": member_record.error if member_record is not None else "",
            }
        )
    from agent_gateway.extensions_v2.management import containers

    return {
        **projection,
        "overallStatus": (
            containers.frontend_status(store, record) if record.active else "disabled"
        ),
        "members": members,
    }


def _request_timeout() -> float:
    """Client and proxy wait at least the dependency window plus one margin."""

    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    runtime = get_gateway_runtime()
    if runtime is None:
        return 330.0
    return float(runtime.config.dependency_timeout) + 30.0
