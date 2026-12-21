from __future__ import annotations

from importlib import metadata

from agent_gateway.common import version


def test_runtime_version_prefers_pypi_distribution_name(monkeypatch) -> None:
    def installed(name: str) -> str:
        if name == "openjiuwen-agent-gateway":
            return "0.1.2"
        if name == "agent-gateway":
            return "0.0.1"
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(version.metadata, "version", installed)
    assert version.get_runtime_version() == "0.1.2"


def test_runtime_version_falls_back_to_git_checkout_distribution_name(monkeypatch) -> None:
    def installed(name: str) -> str:
        if name == "agent-gateway":
            return "0.0.1"
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(version.metadata, "version", installed)
    assert version.get_runtime_version() == "0.0.1"
