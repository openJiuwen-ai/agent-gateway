import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


def test_bootstrap_import_does_not_prepare_workspace(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import agent_gateway.startup.bootstrap"],
        env=dict(os.environ, JIUWENSWARM_HOME=str(tmp_path),
                 JIUWENSWARM_DATA_DIR=str(tmp_path / "data")),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "data").exists()


def test_early_environment_loads_selected_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway import dotenv_early
    from agent_gateway.startup.bootstrap import initialize_early_environment

    monkeypatch.setattr(dotenv_early, "_parsed_dotenv", None)
    monkeypatch.setattr(dotenv_early, "_component_name", "agent-gateway")
    env_file = tmp_path / "bootstrap.env"
    workspace = tmp_path / "chosen"
    env_file.write_text(f"JIUWENSWARM_DATA_DIR={workspace}\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["agent-gateway", "--dotenv", str(env_file)])
    stages = []
    initialize_early_environment(stages.append)
    assert os.environ["JIUWENSWARM_DATA_DIR"] == str(workspace)
    assert stages == ["dotenv_parsed"]


@pytest.mark.parametrize(
    "marker",
    [None, "AGENT_GATEWAY_RUNTIME_WORKSPACE_READY", "JIUWENSWARM_RUNTIME_WORKSPACE_READY"],
    ids=["unprepared", "new-name", "legacy-name"],
)
def test_workspace_preparation_respects_parent_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    marker: str | None,
) -> None:
    from agent_gateway.common import paths
    from agent_gateway.startup.bootstrap import prepare_group_workspace

    for name in ("AGENT_GATEWAY_RUNTIME_WORKSPACE_READY", "JIUWENSWARM_RUNTIME_WORKSPACE_READY"):
        monkeypatch.delenv(name, raising=False)
    if marker is not None:
        monkeypatch.setenv(marker, "1")
    prepared = marker is not None
    target = tmp_path / "initialized"
    package = tmp_path / "openjiuwen"
    descriptions = package / "agent_teams" / "tools" / "locales" / "descs" / "en"
    nested = descriptions / "nested"
    nested.mkdir(parents=True)
    (nested / "tool.md").write_text("current", encoding="utf-8")
    stale = descriptions / "tool.md"
    stale.write_text("stale", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "openjiuwen", SimpleNamespace(__file__=str(package / "__init__.py")))

    def prepare(*, cleanup_stale_descs: bool) -> None:
        assert cleanup_stale_descs is False
        target.write_text("prepared", encoding="utf-8")

    monkeypatch.setattr(paths, "prepare_runtime_workspace", prepare)
    stages = []
    prepare_group_workspace(stages.append)
    assert target.exists() is (not prepared)
    assert not stale.exists()
    assert stages == ["runtime_workspace_ready"]


def test_group_environment_preserves_explicit_capabilities(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.common import paths
    from agent_gateway.startup.bootstrap import apply_group_environment

    env_file = tmp_path / "runtime.env"
    env_file.write_text("VISION_ENABLED=false\nAUDIO_ENABLED=true\nVIDEO_ENABLED=false\n", encoding="utf-8")
    monkeypatch.setattr(paths, "get_env_file", lambda: env_file)
    for name in ("FREE_SEARCH_DDG_ENABLED", "FREE_SEARCH_BING_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    for name in ("VISION_ENABLED", "AUDIO_ENABLED", "VIDEO_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    original = env_file.read_bytes()
    stages = []
    apply_group_environment(stages.append)
    assert os.environ["VISION_ENABLED"] == "false"
    assert os.environ["AUDIO_ENABLED"] == "true"
    assert os.environ["VIDEO_ENABLED"] == "false"
    assert env_file.read_bytes() == original
    assert os.environ["FREE_SEARCH_DDG_ENABLED"] == "false"
    assert os.environ["FREE_SEARCH_BING_ENABLED"] == "false"
    assert stages == ["runtime_environment_applied"]


@pytest.mark.parametrize(
    ("base_level", "gateway_levels", "file_level"),
    [
        ("INFO", "    level: ERROR\n    files:\n      runtime.log: WARNING\n", "WARNING"),
        ("WARNING", "", "WARNING"),
        ("INFO", "    level: ERROR\n    files:\n      runtime.log: INFO\n", "INFO"),
    ],
)
def test_process_logging_writes_in_selected_workspace(
    tmp_path: Path, base_level: str, gateway_levels: str, file_level: str,
) -> None:
    config = tmp_path / "data" / "config"
    config.mkdir(parents=True)
    (config / "config.yaml").write_text(
        f"logging:\n  level: {base_level}\n  gateway:\n    dir: gateway-custom\n    max_bytes: 4096\n"
        f"    backup_count: 3\n{gateway_levels}"
        "  runtime:\n    dir: old-runtime\n    level: ERROR\n    max_bytes: 150\n    backup_count: 7\n"
        "    files:\n      openjiuwen_runtime.log: CRITICAL\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-c", "\n".join([
            "from pathlib import Path",
            "from agent_gateway.startup.bootstrap import configure_process_file_logging, configure_process_logging",
            "import logging",
            "stages = []",
            "configure_process_logging(stages.append)",
            "gateway = logging.getLogger('gateway')",
            "assert not any(isinstance(h, logging.FileHandler) for h in gateway.handlers)",
            "gateway.error('console-only-startup')",
            "configure_process_file_logging()",
            "logging.getLogger('gateway').error('startup-log-contract')",
            "from openjiuwen_runtime.foundation.log import get_logger",
            "get_logger('openjiuwen_runtime.test').info('runtime-filtered')",
            "get_logger('openjiuwen_runtime.test').warning('runtime-log-contract')",
            "from e2a import AgentResponse, encode_agent_response_for_wire",
            "response = AgentResponse(request_id='e2a-probe', channel_id='web', ok=True, payload={'content': 'probe'})",
            "encode_agent_response_for_wire(response, response_id='reply')",
            "e2a = logging.getLogger('e2a.wire_codec')",
            "e2a.warning('e2a-file-warning')",
            "logging.getLogger('other_library').warning('unrelated warning')",
            "from openjiuwen.core.common.logging.default.default_impl import SafeRotatingFileHandler",
            "(handler,) = logging.getLogger('openjiuwen_runtime').handlers",
            "assert logging.getLogger('e2a').handlers == [handler]",
            "assert isinstance(handler, SafeRotatingFileHandler)",
            "assert (handler.maxBytes, handler.backupCount) == (4096, 3)",
            "assert any(isinstance(h, SafeRotatingFileHandler) for h in gateway.handlers)",
            "assert stages == ['third_party_logging_pinned', 'logging_ready']",
            "from agent_gateway.common.paths import get_agent_gateway_logs_dir, get_runtime_log_file",
            "from agent_gateway.common.paths import get_user_workspace_dir",
            "assert 'startup-log-contract' in (get_agent_gateway_logs_dir() / 'gateway.log').read_text()",
            "runtime_file = get_runtime_log_file()",
            "assert runtime_file.parent.name == 'gateway' and runtime_file.parent.parent.name == 'gateway-custom'",
            "text = runtime_file.read_text(encoding='utf-8')",
            "assert 'runtime-log-contract' in text and 'unrelated warning' not in text",
            "assert text.count('e2a-file-warning') == 1",
            f"assert ('runtime-filtered' in text) == {file_level == 'INFO'}",
            f"assert ('[E2A][wire][out] unary request_id=e2a-probe' in text) == {file_level == 'INFO'}",
            "assert not (get_user_workspace_dir() / 'old-runtime').exists()",
            "from agent_gateway.common.paths import get_run_dir",
            "assert not list(runtime_file.parent.glob('*.lock'))",
            "assert not list((get_run_dir().parent / 'log-locks').glob('*.lock'))",
            "assert not list(get_run_dir().rglob('*.log*.lock'))",
        ])],
        env=dict(os.environ, JIUWENSWARM_HOME=str(tmp_path),
                 JIUWENSWARM_DATA_DIR=str(tmp_path / "data"), AGENTOS_GATEWAY_LOG_DIR=""),
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "console-only-startup" in result.stderr
    assert "[E2A][wire][out] unary request_id=e2a-probe" in result.stdout


def test_runtime_logging_falls_back_to_the_sdk_file_when_core_attach_fails(tmp_path: Path) -> None:
    data = tmp_path / "data"
    config = data / "config"
    config.mkdir(parents=True)
    (config / "config.yaml").write_text(
        "logging:\n  gateway:\n    files:\n      runtime.log: WARNING\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-c", "\n".join([
            "import logging",
            "from unittest.mock import patch",
            "from agent_gateway.startup.bootstrap import configure_process_file_logging, configure_process_logging",
            "from openjiuwen.core.common.logging import LogManager",
            "configure_process_logging(lambda stage: None)",
            "with patch.object(LogManager, 'attach_file_handler', side_effect=PermissionError('blocked')):",
            "    configure_process_file_logging()",
            "from openjiuwen_runtime.foundation.log import get_logger",
            "runtime = get_logger('openjiuwen_runtime.test')",
            "runtime.info('runtime below threshold')",
            "runtime.warning('runtime fallback marker')",
            "logging.getLogger('e2a.wire_codec').warning('e2a fallback marker')",
            "logging.getLogger('unrelated').warning('unrelated warning')",
        ])],
        env=dict(os.environ, JIUWENSWARM_HOME=str(tmp_path), JIUWENSWARM_DATA_DIR=str(data)),
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    fallback = data / "logs" / "runtime" / "openjiuwen_runtime.log"
    text = fallback.read_text(encoding="utf-8")
    assert "runtime fallback marker" in text
    assert "e2a fallback marker" in text
    assert "runtime below threshold" not in text
    assert "unrelated warning" not in text


def test_entrypoint_preserves_startup_phase_order(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", "\n".join([
            "from agent_gateway.app_gateway import _STARTUP_IMPORT_PHASES",
            "assert [name for name, timestamp in _STARTUP_IMPORT_PHASES] == [",
            "'entry', 'dotenv_parsed', 'third_party_logging_pinned',",
            "'logging_ready', 'runtime_workspace_ready',",
            "'openjiuwen_and_channel_base_imported', 'gateway_core_imports_loaded',",
            "'logging_configured', 'runtime_environment_applied']",
        ])],
        env=dict(os.environ, JIUWENSWARM_HOME=str(tmp_path),
                 JIUWENSWARM_DATA_DIR=str(tmp_path / "data")),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
