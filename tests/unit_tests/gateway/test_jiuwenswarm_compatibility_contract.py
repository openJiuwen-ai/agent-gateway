# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compatibility baseline for JiuwenSwarm's Gateway references and entrypoints."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

import pytest


_REPO_ROOT = Path(__file__).resolve().parents[3]
_GATEWAY_PACKAGE_ROOT = _REPO_ROOT / "agent_gateway"
_UPDATE_SNAPSHOTS_ENV = "UPDATE_JIUWENSWARM_COMPAT_SNAPSHOTS"

_ENTRY_POINT_SNAPSHOT = {
    "agent-gateway": "agent_gateway.app_gateway:main",
    "agent-gateway-acp": "agent_gateway.channel_manager.protocol.acp.acp_connect:main",
}

_APP_GATEWAY_ALIAS_SNAPSHOT = {
    "GatewayServer": "agent_gateway.routing.protocol_runtime.ProtocolRuntime",
    "GatewayServerConfig": "agent_gateway.routing.protocol_runtime.ProtocolRuntimeConfig",
}

# 上游已移除测试侧对已删除模块的引用，当前无允许缺失项。
_ALLOWED_MISSING_MODULES_SNAPSHOT: dict[str, str] = {}

_ENTRYPOINT_PROBE = """
import json
import sys
from importlib.metadata import EntryPoint

name, target, alias_names_json = sys.argv[1:4]
entrypoint = EntryPoint(name=name, value=target, group="console_scripts").load()
assert callable(entrypoint), target

if name == "agent-gateway":
    from agent_gateway import app_gateway

    aliases = {
        alias: f"{getattr(app_gateway, alias).__module__}.{getattr(app_gateway, alias).__qualname__}"
        for alias in json.loads(alias_names_json)
    }
    print("ALIAS_SNAPSHOT=" + json.dumps(aliases, sort_keys=True), flush=True)

sys.argv = [name, "--help"]
entrypoint()
"""


@dataclass(frozen=True)
class _ImportReference:
    scope: str
    path: str
    line: int
    module: str


def _assert_snapshot(name: str, actual: object, *, details: str = "") -> None:
    if os.environ.get(_UPDATE_SNAPSHOTS_ENV) == "1":
        _replace_snapshot(name, actual)
        globals()[name] = actual
        return

    expected = globals()[name]
    assert actual == expected, (
        f"{name} changed.\n"
        f"Expected: {expected!r}\n"
        f"Actual:   {actual!r}\n"
        f"{details}\n"
        f"Set {_UPDATE_SNAPSHOTS_ENV}=1 to update the committed snapshot after review."
    )


def _replace_snapshot(name: str, value: object) -> None:
    path = Path(__file__).resolve()
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    assignment = next(
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
    )
    lines = source.splitlines(keepends=True)
    replacement = f"{name} = {json.dumps(value, indent=4, ensure_ascii=False)}\n"
    lines[assignment.lineno - 1:assignment.end_lineno] = [replacement]
    path.write_text("".join(lines), encoding="utf-8")


def _read_project_scripts(repo_root: Path) -> dict[str, str]:
    with (repo_root / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)["project"]["scripts"]


def _require_jiuwenswarm_repo() -> Path:
    value = os.environ.get("JIUWENSWARM_REPO")
    if not value:
        pytest.skip("JIUWENSWARM_REPO is not set; skipping jiuwenswarm compatibility checks")
    repo_root = Path(value).expanduser().resolve()
    assert (repo_root / "jiuwenswarm").is_dir(), f"Invalid JIUWENSWARM_REPO: {repo_root}"
    assert (repo_root / "tests").is_dir(), f"Invalid JIUWENSWARM_REPO: {repo_root}"
    return repo_root


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "JIUWENSWARM_HOME": str(tmp_path / "home"),
            "JIUWENSWARM_DATA_DIR": str(tmp_path / "data"),
            "JIUWENSWARM_GATEWAY_CONFIG_DIR": str(tmp_path / "gateway-config"),
            "AGENTOS_GATEWAY_LOG_DIR": str(tmp_path / "logs"),
            "PYTHONPATH": os.pathsep.join(
                part for part in (str(_REPO_ROOT), env.get("PYTHONPATH")) if part
            ),
        }
    )
    return env


def _app_gateway_alias_names() -> list[str]:
    path = _REPO_ROOT / "agent_gateway" / "app_gateway.py"
    tree = ast.parse(path.read_bytes(), filename=str(path))
    return sorted(
        {
            target.id
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Name)
            for target in node.targets
            if isinstance(target, ast.Name) and target.id.startswith("Gateway")
        }
    )


def _importlib_bindings(tree: ast.Module) -> tuple[set[str], set[str]]:
    modules: set[str] = set()
    functions: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name == "importlib" or alias.name.startswith("importlib.")
            )
        elif isinstance(node, ast.ImportFrom) and node.module == "importlib":
            functions.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name in {"import_module", "__import__"}
            )
    return modules, functions


def _direct_imports(
    node: ast.AST,
    importlib_modules: set[str],
    importlib_functions: set[str],
) -> list[str]:
    if isinstance(node, ast.Import):
        modules = [alias.name for alias in node.names]
    elif isinstance(node, ast.ImportFrom) and node.module:
        modules = [node.module]
    elif (
        isinstance(node, ast.Call)
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        function = node.func
        is_importlib_call = (
            isinstance(function, ast.Name)
            and (function.id in importlib_functions or function.id == "__import__")
        ) or (
            isinstance(function, ast.Attribute)
            and function.attr in {"import_module", "__import__"}
            and isinstance(function.value, ast.Name)
            and function.value.id in importlib_modules
        )
        modules = [node.args[0].value] if is_importlib_call else []
    else:
        modules = []
    return [
        module
        for module in modules
        if module == "agent_gateway" or module.startswith("agent_gateway.")
    ]


def _references_for_file(path: Path, scope: str, repo_root: Path) -> list[_ImportReference]:
    tree = ast.parse(path.read_bytes(), filename=str(path))
    importlib_modules, importlib_functions = _importlib_bindings(tree)
    relative_path = path.relative_to(repo_root).as_posix()
    return [
        _ImportReference(scope, relative_path, node.lineno, module)
        for node in ast.walk(tree)
        for module in _direct_imports(node, importlib_modules, importlib_functions)
    ]


def _module_exists(module: str) -> bool:
    relative_path = Path(*module.split(".")[1:])
    module_path = _GATEWAY_PACKAGE_ROOT / relative_path
    return module_path.with_suffix(".py").is_file() or (module_path / "__init__.py").is_file()


def _has_python_command(tree: ast.Module, *arguments: str) -> bool:
    for node in ast.walk(tree):
        if not isinstance(node, (ast.List, ast.Tuple)) or len(node.elts) != len(arguments) + 1:
            continue
        first = node.elts[0]
        if (
            isinstance(first, ast.Name)
            and first.id == "python"
            and all(
                isinstance(element, ast.Constant) and element.value == argument
                for element, argument in zip(node.elts[1:], arguments, strict=True)
            )
        ):
            return True
    return False


def test_entrypoint_and_legacy_alias_snapshots(tmp_path: Path) -> None:
    scripts = _read_project_scripts(_REPO_ROOT)
    _assert_snapshot("_ENTRY_POINT_SNAPSHOT", scripts)

    alias_names = _app_gateway_alias_names()
    actual_aliases: dict[str, str] | None = None
    for name, target in scripts.items():
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                _ENTRYPOINT_PROBE,
                name,
                target,
                json.dumps(alias_names),
            ],
            cwd=_REPO_ROOT,
            env=_isolated_env(tmp_path / name),
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )
        output = result.stdout + result.stderr
        assert result.returncode == 0, f"{name} entrypoint load/--help failed:\n{output}"
        assert "usage:" in output.lower(), f"{name} --help did not print usage:\n{output}"

        if name == "agent-gateway":
            alias_lines = [
                line
                for line in result.stdout.splitlines()
                if line.startswith("ALIAS_SNAPSHOT=")
            ]
            assert len(alias_lines) == 1, f"Missing Gateway alias snapshot:\n{output}"
            actual_aliases = json.loads(alias_lines[0].removeprefix("ALIAS_SNAPSHOT="))

    assert actual_aliases is not None, "agent-gateway entrypoint did not report legacy aliases"
    _assert_snapshot("_APP_GATEWAY_ALIAS_SNAPSHOT", actual_aliases)


def test_jiuwenswarm_process_entry_contract() -> None:
    repo_root = _require_jiuwenswarm_repo()
    swarm_scripts = _read_project_scripts(repo_root)
    gateway_scripts = _read_project_scripts(_REPO_ROOT)

    # Swarm can prepare application-owned packages before delegating to the same Gateway.
    wrapper = "jiuwenswarm.channels.desktop.gateway_entry"
    gateway_entry = swarm_scripts.get("jiuwenswarm-gateway")
    assert gateway_entry in {gateway_scripts["agent-gateway"], f"{wrapper}:main"}
    # ACP 入口可直接指向 agent_gateway，也可经 jiuwenswarm 包装层（如 acp.provider）
    # 转发；包装层必须仍 import agent_gateway 的 ACP 实现，保持引用面兼容。
    acp_entry = swarm_scripts.get("jiuwenswarm-acp", "")
    if acp_entry != gateway_scripts["agent-gateway-acp"]:
        acp_module = acp_entry.split(":", 1)[0]
        acp_path = repo_root / (acp_module.replace(".", "/") + ".py")
        acp_tree = ast.parse(acp_path.read_bytes(), filename=str(acp_path))
        assert any(
            isinstance(node, ast.ImportFrom)
            and node.module == "agent_gateway.channel_manager.protocol.acp.acp_connect"
            for node in ast.walk(acp_tree)
        ), "jiuwenswarm-acp wrapper must import agent_gateway ACP implementation"

    app_path = repo_root / "jiuwenswarm" / "app.py"
    app_tree = ast.parse(app_path.read_bytes(), filename=str(app_path))
    if gateway_entry == f"{wrapper}:main":
        assert _has_python_command(app_tree, "-m", wrapper)
    else:
        assert _has_python_command(app_tree, "-m", "agent_gateway.app_gateway") or _has_python_command(
            app_tree, "-m", wrapper,
        )
    assert _has_python_command(app_tree, "--desktop-run-gateway")

    desktop_path = repo_root / "jiuwenswarm" / "channels" / "desktop" / "gateway_entry.py"
    desktop_tree = ast.parse(desktop_path.read_bytes(), filename=str(desktop_path))
    assert any(
        isinstance(node, ast.ImportFrom)
        and node.module == "agent_gateway.app_gateway"
        and any(alias.name == "main" and alias.asname == "gateway_main" for alias in node.names)
        for node in ast.walk(desktop_tree)
    ), "desktop gateway_entry.py must wrap agent_gateway.app_gateway:main"
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "gateway_main"
        and not node.args
        and not node.keywords
        for node in ast.walk(desktop_tree)
    ), "desktop gateway_entry.py must invoke the wrapped Gateway main"
    if gateway_entry == f"{wrapper}:main":
        main = next(node for node in desktop_tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
        calls = [
            statement.value.func.id for statement in main.body
            if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call)
            and isinstance(statement.value.func, ast.Name)
        ]
        assert calls.index("prepare_for_launch") < calls.index("gateway_main")


def test_jiuwenswarm_import_references_match_allowlist() -> None:
    repo_root = _require_jiuwenswarm_repo()
    package_root = repo_root / "jiuwenswarm"
    production_references = [
        reference
        for path in sorted(package_root.rglob("*.py"))
        if "tests" not in path.relative_to(package_root).parts
        for reference in _references_for_file(path, "production", repo_root)
    ]
    test_references = [
        reference
        for path in sorted((repo_root / "tests").rglob("*.py"))
        for reference in _references_for_file(path, "tests", repo_root)
    ]
    assert production_references, f"No production imports found under {package_root}"

    references = production_references + test_references
    missing_references = [reference for reference in references if not _module_exists(reference.module)]
    production_missing = sorted(
        {reference.module for reference in missing_references if reference.scope == "production"}
    )
    assert not production_missing, (
        "jiuwenswarm production imports missing agent_gateway modules: "
        f"{production_missing}. The baseline must not capture production breakage."
    )

    actual_allowlist = {
        module: _ALLOWED_MISSING_MODULES_SNAPSHOT.get(
            module,
            "New missing module captured by explicit snapshot update; review before committing.",
        )
        for module in sorted({reference.module for reference in missing_references})
    }
    details = "\n".join(
        f"  {reference.path}:{reference.line} ({reference.scope}) -> {reference.module}"
        for reference in missing_references
    )
    _assert_snapshot(
        "_ALLOWED_MISSING_MODULES_SNAPSHOT",
        actual_allowlist,
        details=f"Missing references:\n{details}",
    )
