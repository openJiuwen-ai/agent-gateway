"""Contract tests for the shared request-scoped outbound release.

The HTTP handlers used to repeat the same ``finally`` release block. The shared
helper must keep the observable behaviour identical:

* a missing outbound is a no-op;
* a successful release awaits ``unregister_request_outbound`` exactly once;
* a failing release never masks the response and logs one DEBUG record with
  ``exc_info`` on the caller's logger;
* ``BaseException`` (cancellation) still propagates.

The release log call is asserted through a recording logger: a real record's
``exc_info`` depends on the global ``LogRecordFactory`` (``log_sanitize`` moves
the traceback into ``exc_text``), which other tests in the suite install.
"""

from __future__ import annotations

import ast
import asyncio
import base64
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_gateway.channel_manager.web import web_http_outbound_release
from agent_gateway.channel_manager.web.http_routes import workspace as workspace_routes
from agent_gateway.channel_manager.web.web_http_outbound_release import release_request_outbound

_RELEASE_PATH = Path(web_http_outbound_release.__file__)
_ROUTES_PATH = _RELEASE_PATH.with_name("web_http_routes.py")
_WORKSPACE_PATH = _RELEASE_PATH.parent / "http_routes" / "workspace.py"
_RELEASE_LOG = "[WebHTTP] unregister_request_outbound failed"
_RELEASE_CALL = ("DEBUG", _RELEASE_LOG, {"exc_info": True})


class _Channel:
    def __init__(self, *, error: BaseException | None = None) -> None:
        self.released: list[Any] = []
        self._error = error

    async def unregister_request_outbound(self, outbound: Any) -> None:
        self.released.append(outbound)
        if self._error is not None:
            raise self._error


class _Outbound:
    def __init__(self, frame: dict[str, Any] | None = None) -> None:
        self._frame = frame

    async def wait_response(
        self, request_id: str, timeout: float | None = None, **kwargs: Any
    ) -> Any:
        return self._frame


class _RecordingLogger:
    """Stand-in for a handler's module logger."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def debug(self, message: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("DEBUG", message, kwargs))

    def info(self, message: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("INFO", message, kwargs))

    def warning(self, message: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("WARNING", message, kwargs))

    def error(self, message: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("ERROR", message, kwargs))

    def exception(self, message: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("ERROR", message, kwargs))


def _calls(tree: ast.AST, name: str) -> list[ast.Call]:
    """Both bare ``name(...)`` and ``obj.name(...)`` calls."""
    found: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == name:
            found.append(node)
        elif isinstance(func, ast.Attribute) and func.attr == name:
            found.append(node)
    return found


def _assert_shared_release_call(call: ast.Call) -> None:
    assert len(call.args) == 2
    assert [keyword.arg for keyword in call.keywords] == ["caller_logger"]


def _workspace_request(query: dict[str, str]) -> Any:
    return SimpleNamespace(
        headers={"x-request-id": "req-1"},
        query_params=query,
        url=SimpleNamespace(path="/api/v1/workspace/download"),
        client=SimpleNamespace(host="127.0.0.1"),
    )


def _download_frame(content: bytes = b"hi") -> dict[str, Any]:
    return {
        "type": "res",
        "ok": True,
        "payload": {
            "content_b64": base64.b64encode(content).decode("ascii"),
            "filename": "a.txt",
            "content_type": "text/plain",
        },
    }


def _patch_workspace_dispatch(monkeypatch: pytest.MonkeyPatch, outbound: _Outbound) -> None:
    async def _dispatch(*args: Any, **kwargs: Any) -> tuple[Any, str, str]:
        return outbound, "rid-1", "sid-1"

    monkeypatch.setattr(workspace_routes, "dispatch_http_request", _dispatch)
    monkeypatch.setattr(workspace_routes, "resolve_web_http_unary_timeout", lambda: 1.0)


async def test_release_skips_a_missing_outbound() -> None:
    channel = _Channel()
    caller_logger = _RecordingLogger("tests.web_http_outbound_release")
    await release_request_outbound(channel, None, caller_logger=caller_logger)
    assert channel.released == []
    assert caller_logger.calls == []


async def test_release_awaits_unregister_once() -> None:
    channel = _Channel()
    outbound = object()
    caller_logger = _RecordingLogger("tests.web_http_outbound_release")
    await release_request_outbound(channel, outbound, caller_logger=caller_logger)
    assert channel.released == [outbound]
    assert caller_logger.calls == []


async def test_release_swallows_failure_and_logs_on_the_caller_logger() -> None:
    channel = _Channel(error=RuntimeError("release boom"))
    outbound = object()
    caller_logger = _RecordingLogger("tests.web_http_outbound_release")
    await release_request_outbound(channel, outbound, caller_logger=caller_logger)
    assert channel.released == [outbound]
    assert caller_logger.calls == [_RELEASE_CALL]


async def test_release_propagates_base_exception() -> None:
    channel = _Channel(error=asyncio.CancelledError())
    caller_logger = _RecordingLogger("tests.web_http_outbound_release")
    with pytest.raises(asyncio.CancelledError):
        await release_request_outbound(channel, object(), caller_logger=caller_logger)
    assert caller_logger.calls == []


def test_routes_release_through_the_shared_helper() -> None:
    tree = ast.parse(_ROUTES_PATH.read_text(encoding="utf-8"))
    shared = _calls(tree, "release_request_outbound")
    assert len(shared) == 3
    for call in shared:
        _assert_shared_release_call(call)
    # ``_session_live`` keeps its own release: it builds its own outbound and
    # logs a different message, so it must not be folded into the helper.
    assert len(_calls(tree, "unregister_request_outbound")) == 1


def test_workspace_release_through_the_shared_helper() -> None:
    tree = ast.parse(_WORKSPACE_PATH.read_text(encoding="utf-8"))
    shared = _calls(tree, "release_request_outbound")
    assert len(shared) == 1
    _assert_shared_release_call(shared[0])
    assert _calls(tree, "unregister_request_outbound") == []


def test_release_module_stays_stdlib_only() -> None:
    """Route tests stub ``web_http_dispatch`` and load this module directly."""
    tree = ast.parse(_RELEASE_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "logging", "typing"}


async def test_workspace_download_releases_the_outbound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = _Channel()
    outbound = _Outbound(_download_frame())
    caller_logger = _RecordingLogger(workspace_routes.logger.name)
    _patch_workspace_dispatch(monkeypatch, outbound)
    monkeypatch.setattr(workspace_routes, "logger", caller_logger)

    response = await workspace_routes.workspace_download_response(
        _workspace_request({"relative_path": "a.txt"}), channel,
    )

    assert response.status_code == 200
    assert response.body == b"hi"
    assert channel.released == [outbound]
    assert caller_logger.calls == []


async def test_workspace_download_survives_a_failing_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = _Channel(error=RuntimeError("release boom"))
    outbound = _Outbound(_download_frame())
    caller_logger = _RecordingLogger(workspace_routes.logger.name)
    _patch_workspace_dispatch(monkeypatch, outbound)
    monkeypatch.setattr(workspace_routes, "logger", caller_logger)

    response = await workspace_routes.workspace_download_response(
        _workspace_request({"relative_path": "a.txt"}), channel,
    )

    assert response.status_code == 200
    assert response.body == b"hi"
    assert channel.released == [outbound]
    assert caller_logger.calls == [_RELEASE_CALL]
