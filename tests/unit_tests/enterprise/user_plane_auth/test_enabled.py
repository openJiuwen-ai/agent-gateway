# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""用户面认证的启用判定、入口阶段的 bot_id 要求和启动校验。"""

from __future__ import annotations

import pytest

from agent_gateway.enterprise.user_plane_auth.enabled import (
    UserPlaneConfigurationError,
    bot_id_required,
    user_plane_enabled,
    user_plane_gates_method,
    validate_user_plane_configuration,
)
from agent_gateway.enterprise.user_plane_auth.settings import UserPlaneSettings

_COMPLETE = {
    "GATEWAY_IDENTITY_CENTER_URL": "https://identity.example",
    "GATEWAY_MANAGER_DB_TYPE": "postgresql",
    "GATEWAY_MANAGER_DB_HOST": "manager-db",
    "GATEWAY_MANAGER_DB_PORT": "5432",
    "GATEWAY_MANAGER_DB_USER": "gateway",
    "GATEWAY_MANAGER_DB_PASSWORD": "secret",
    "GATEWAY_MANAGER_DB_NAME": "manager",
}


def _environment(monkeypatch: pytest.MonkeyPatch, *, edition: str, mode: str) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", mode)


class TestUserPlaneEnabled:
    """企业版且 runtime 模式才是用户面场景。"""

    def test_enterprise_runtime_mode_is_enabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _environment(monkeypatch, edition="enterprise", mode="runtime")
        assert user_plane_enabled() is True

    def test_mode_is_compared_without_case_or_blanks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _environment(monkeypatch, edition="Enterprise", mode="  Runtime ")
        assert user_plane_enabled() is True

    @pytest.mark.parametrize("mode", ["", "websocket", "agentos"])
    def test_enterprise_other_modes_keep_the_existing_auth(self, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
        _environment(monkeypatch, edition="enterprise", mode=mode)
        assert user_plane_enabled() is False

    def test_personal_edition_never_enables_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _environment(monkeypatch, edition="", mode="runtime")
        assert user_plane_enabled() is False


class TestGatedMethods:
    """就绪探针不读取用户身份，与 health 一样不经过门禁。"""

    def test_the_connection_status_method_is_open(self) -> None:
        assert user_plane_gates_method("connection.status") is False

    @pytest.mark.parametrize("method", ["session.list", "chat.send", "cron.job.list"])
    def test_other_methods_are_gated(self, method: str) -> None:
        assert user_plane_gates_method(method) is True


class TestBotIdRequired:
    """必须带 bot_id 的入口与 user-backend 相同。"""

    @pytest.mark.parametrize(
        "path",
        [
            "/api/v1/sessions",
            "api/v1/sessions",
            "/api/v1/chat/",
            "/api/v1/chat/abort",
            "/api/v1/sessions/s-1/history",
        ],
    )
    def test_chat_and_session_operations_require_it(self, path: str) -> None:
        assert bot_id_required(path) is True

    @pytest.mark.parametrize("path", ["", "/api/v1/models", "/api/v1/agents", "/ws"])
    def test_other_http_paths_do_not(self, path: str) -> None:
        assert bot_id_required(path) is False

    @pytest.mark.parametrize("path", ["/ws", "/ws/chat", "", "/ws/git/extra"])
    def test_websockets_other_than_the_git_path_require_it(self, path: str) -> None:
        assert bot_id_required(path, websocket=True) is True

    def test_the_git_path_does_not(self) -> None:
        assert bot_id_required("/ws/git", websocket=True) is False


class TestStartupValidation:
    def test_disabled_deployment_starts_without_any_configuration(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _environment(monkeypatch, edition="enterprise", mode="websocket")
        for name in _COMPLETE:
            monkeypatch.delenv(name, raising=False)
        validate_user_plane_configuration(UserPlaneSettings())

    def test_enabled_deployment_reports_every_missing_item(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _environment(monkeypatch, edition="enterprise", mode="runtime")
        for name in _COMPLETE:
            monkeypatch.delenv(name, raising=False)
        with pytest.raises(UserPlaneConfigurationError) as caught:
            validate_user_plane_configuration(UserPlaneSettings())
        assert "GATEWAY_IDENTITY_CENTER_URL" in str(caught.value)
        assert "GATEWAY_MANAGER_DB_TYPE" in str(caught.value)

    def test_enabled_deployment_reports_a_partly_configured_database(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _environment(monkeypatch, edition="enterprise", mode="runtime")
        for name, value in _COMPLETE.items():
            monkeypatch.setenv(name, value)
        monkeypatch.delenv("GATEWAY_MANAGER_DB_PORT")
        with pytest.raises(UserPlaneConfigurationError) as caught:
            validate_user_plane_configuration(UserPlaneSettings())
        assert "GATEWAY_MANAGER_DB_PORT" in str(caught.value)
        assert "GATEWAY_IDENTITY_CENTER_URL" not in str(caught.value)

    def test_enabled_deployment_starts_with_complete_configuration(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _environment(monkeypatch, edition="enterprise", mode="runtime")
        for name, value in _COMPLETE.items():
            monkeypatch.setenv(name, value)
        validate_user_plane_configuration()
