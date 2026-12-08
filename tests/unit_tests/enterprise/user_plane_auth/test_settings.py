# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户面认证的配置读取与完整性校验。"""

from __future__ import annotations

import pytest

from agent_gateway.enterprise.user_plane_auth.settings import (
    UserPlaneSettings,
    get_user_plane_settings,
)

_MYSQL = {
    "GATEWAY_MANAGER_DB_TYPE": "mysql",
    "GATEWAY_MANAGER_DB_HOST": "manager-db.internal",
    "GATEWAY_MANAGER_DB_PORT": "3306",
    "GATEWAY_MANAGER_DB_USER": "gateway_reader",
    "GATEWAY_MANAGER_DB_PASSWORD": "secret",
    "GATEWAY_MANAGER_DB_NAME": "manager",
}
_COMPLETE = {**_MYSQL, "GATEWAY_IDENTITY_CENTER_URL": "https://identity.example"}


def _settings(monkeypatch, values: dict[str, str]) -> UserPlaneSettings:
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return get_user_plane_settings()


class TestDefaults:

    def test_timeouts_match_the_user_backend(self):
        """超时的默认值与 user-backend 现在使用的值相同"""
        settings = UserPlaneSettings()
        assert settings.identity_center_url == ""
        assert settings.identity_center_timeout_s == 15.0
        assert settings.identity_center_connect_timeout_s == 5.0
        assert settings.manager_db_query_timeout_s == 5.0
        assert settings.manager_pg_schema == "public"

    @pytest.mark.parametrize("name", ["GATEWAY_IDENTITY_CENTER_TIMEOUT", "GATEWAY_MANAGER_DB_QUERY_TIMEOUT"])
    def test_timeouts_must_be_positive(self, monkeypatch, name):
        monkeypatch.setenv(name, "0")
        with pytest.raises(ValueError):
            get_user_plane_settings()


class TestMissingConfiguration:

    def test_nothing_configured(self):
        missing = UserPlaneSettings().missing_configuration()
        assert missing == ["GATEWAY_IDENTITY_CENTER_URL", "GATEWAY_MANAGER_DB_TYPE"]

    def test_network_database_is_complete(self, monkeypatch):
        values = {"GATEWAY_IDENTITY_CENTER_URL": "https://identity.example"}
        settings = _settings(monkeypatch, {**values, **_MYSQL})
        assert settings.missing_configuration() == []
        assert settings.manager_db_port == 3306

    def test_network_database_reports_each_missing_field(self, monkeypatch):
        values = dict(_MYSQL)
        values["GATEWAY_IDENTITY_CENTER_URL"] = "https://identity.example"
        values.pop("GATEWAY_MANAGER_DB_PASSWORD")
        values["GATEWAY_MANAGER_DB_HOST"] = ""
        settings = _settings(monkeypatch, values)
        assert settings.missing_configuration() == [
            "GATEWAY_MANAGER_DB_HOST",
            "GATEWAY_MANAGER_DB_PASSWORD",
        ]

    def test_sqlite_needs_a_path(self, monkeypatch):
        settings = _settings(
            monkeypatch,
            {"GATEWAY_IDENTITY_CENTER_URL": "https://identity.example", "GATEWAY_MANAGER_DB_TYPE": "sqlite"},
        )
        assert settings.missing_configuration() == ["GATEWAY_MANAGER_DB_SQLITE_PATH"]

    def test_unsupported_database_type(self, monkeypatch):
        settings = _settings(
            monkeypatch,
            {"GATEWAY_IDENTITY_CENTER_URL": "https://identity.example", "GATEWAY_MANAGER_DB_TYPE": "redis"},
        )
        assert settings.missing_configuration() == [
            "GATEWAY_MANAGER_DB_TYPE (unsupported value: redis)"
        ]

    @pytest.mark.parametrize("alias", ["mariadb", "postgres", "pg"])
    def test_database_type_aliases_are_accepted(self, monkeypatch, alias):
        """建句柄时认识的类型别名，在校验配置时同样有效。"""
        settings = _settings(monkeypatch, {**_COMPLETE, "GATEWAY_MANAGER_DB_TYPE": alias})
        assert settings.missing_configuration() == []

    @pytest.mark.parametrize("name", ["mysql", "mariadb", "postgresql", "postgres", "pg"])
    def test_every_type_that_can_build_a_handler_passes_validation(self, monkeypatch, name):
        from agent_gateway.enterprise.user_plane_auth.grants import create_manager_handler

        settings = _settings(monkeypatch, {**_COMPLETE, "GATEWAY_MANAGER_DB_TYPE": name})
        assert settings.missing_configuration() == []
        assert create_manager_handler(settings) is not None

    @pytest.mark.parametrize("name", ["gaussdb", "opengauss", "oracle"])
    def test_every_type_that_cannot_build_a_handler_fails_validation(self, name):
        from agent_gateway.enterprise.user_plane_auth.grants import (
            GrantsUnavailable,
            create_manager_handler,
        )

        settings = UserPlaneSettings(
            identity_center_url="https://identity.example",
            manager_db_type=name, manager_db_host="manager-db.internal", manager_db_port=3306,
            manager_db_user="reader", manager_db_password="secret", manager_db_name="manager",
        )
        assert settings.missing_configuration() == [
            f"GATEWAY_MANAGER_DB_TYPE (unsupported value: {name})"
        ]
        with pytest.raises(GrantsUnavailable):
            create_manager_handler(settings)

    def test_blank_url_counts_as_missing(self, monkeypatch):
        settings = _settings(monkeypatch, {"GATEWAY_IDENTITY_CENTER_URL": "   "})
        assert "GATEWAY_IDENTITY_CENTER_URL" in settings.missing_configuration()


class TestIdentityCenterTimeouts:

    def test_connect_timeout_may_not_exceed_the_request_timeout(self, monkeypatch):
        """读超时不是总超时：连接超时更大时，一次调用可以远超读超时才结束"""
        settings = _settings(
            monkeypatch,
            {
                "GATEWAY_IDENTITY_CENTER_URL": "https://identity.example",
                **_MYSQL,
                "GATEWAY_IDENTITY_CENTER_TIMEOUT": "5",
                "GATEWAY_IDENTITY_CENTER_CONNECT_TIMEOUT": "30",
            },
        )
        assert settings.missing_configuration() == [
            "GATEWAY_IDENTITY_CENTER_CONNECT_TIMEOUT (must not exceed GATEWAY_IDENTITY_CENTER_TIMEOUT)"
        ]

    def test_equal_timeouts_are_accepted(self, monkeypatch):
        settings = _settings(
            monkeypatch,
            {
                "GATEWAY_IDENTITY_CENTER_URL": "https://identity.example",
                **_MYSQL,
                "GATEWAY_IDENTITY_CENTER_TIMEOUT": "5",
                "GATEWAY_IDENTITY_CENTER_CONNECT_TIMEOUT": "5",
            },
        )
        assert settings.missing_configuration() == []


class TestReadFromEnvironment:

    def test_process_environment_wins_and_is_read_every_time(self, monkeypatch):
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "https://first.example")
        assert get_user_plane_settings().identity_center_url == "https://first.example"
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "https://second.example")
        assert get_user_plane_settings().identity_center_url == "https://second.example"

    def test_empty_port_is_treated_as_unset(self, monkeypatch):
        """部署工具注入空值时不能让整数字段的校验失败"""
        values = dict(_MYSQL)
        values["GATEWAY_MANAGER_DB_PORT"] = ""
        settings = _settings(monkeypatch, values)
        assert settings.manager_db_port is None
        assert "GATEWAY_MANAGER_DB_PORT" in settings.missing_configuration()
