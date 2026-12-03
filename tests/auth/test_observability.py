# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""测试门禁决策日志 observability.py，以及包的统一导出"""

import logging

import pytest

import agent_gateway.extensions.auth as auth_package
from agent_gateway.extensions.auth.observability import (
    PREFIX,
    REDACT_KEYS,
    format_auth,
    log_decision,
)

_OBS_LOGGER = "agent_gateway.extensions.auth.observability"


class TestFormatAuth:

    def test_prefix_and_primary_key_order(self):
        """固定键按既定顺序先输出，与传入顺序无关"""
        line = format_auth(
            "decision",
            code="USER_MISMATCH",
            outcome="deny",
            channel="web",
            entry="ws_handshake",
        )
        assert PREFIX == "[AuthGate]"
        assert line == (
            "[AuthGate] decision entry=ws_handshake channel=web outcome=deny "
            "code=USER_MISMATCH"
        )

    def test_empty_values_omitted(self):
        """None 与空串不输出"""
        line = format_auth("decision", entry="ws_frame", scenario="", identity_source=None)
        assert line == "[AuthGate] decision entry=ws_frame"

    def test_other_keys_follow_primary_keys(self):
        """不在固定键里的字段按传入顺序跟在后面"""
        line = format_auth("x", method="chat.send", outcome="allow")
        assert line == "[AuthGate] x outcome=allow method=chat.send"

    def test_bool_and_whitespace_cleanup(self):
        """布尔写成 true/false，竖线和换行替换成空格"""
        line = format_auth("x", slow=True, note="a|b\nc\td")
        assert line == "[AuthGate] x slow=true note=a b c d"

    def test_equals_sign_is_neutralized(self):
        """值里的等号不能伪装成一个额外的字段"""
        line = format_auth("x", channel="web outcome=deny", note="a  b")
        assert line == "[AuthGate] x channel=web outcome_deny note=a b"

    def test_event_name_is_cleaned(self):
        """事件名里的换行也被替换"""
        assert format_auth("de\ncision") == "[AuthGate] de cision"

    @pytest.mark.parametrize("key", sorted(REDACT_KEYS))
    def test_redacts_sensitive_keys(self, key):
        """敏感键无论值是什么都不输出"""
        line = format_auth("x", **{key: "s3cret-value"})
        assert line == "[AuthGate] x"

    @pytest.mark.parametrize("key", ["Authorization", "TOKEN", "Cookie"])
    def test_redaction_is_case_insensitive(self, key):
        """脱敏不分大小写"""
        assert "s3cret" not in format_auth("x", **{key: "s3cret"})


class TestRedactKeys:

    def test_covers_credentials_and_containers(self):
        """脱敏键包含凭据、请求正文与请求头容器"""
        for key in ("token", "authorization", "cookie", "credentials", "headers", "query"):
            assert key in REDACT_KEYS


class TestLogDecision:

    def test_allow_logs_info(self, caplog):
        """放行用 INFO"""
        logger = logging.getLogger(_OBS_LOGGER)
        with caplog.at_level(logging.DEBUG, logger=_OBS_LOGGER):
            log_decision(
                logger,
                entry="ws_handshake",
                scenario="agentos",
                channel="web",
                outcome="allow",
                identity_source="verified",
            )
        record = caplog.records[-1]
        assert record.levelno == logging.INFO
        assert record.getMessage() == (
            "[AuthGate] decision entry=ws_handshake scenario=agentos channel=web "
            "outcome=allow identity_source=verified"
        )

    @pytest.mark.parametrize("outcome", ["deny", "error"])
    def test_non_allow_logs_warning(self, caplog, outcome):
        """放行以外一律 WARNING"""
        logger = logging.getLogger(_OBS_LOGGER)
        with caplog.at_level(logging.DEBUG, logger=_OBS_LOGGER):
            log_decision(
                logger,
                entry="http_request",
                scenario="agentos",
                channel="web",
                outcome=outcome,
                code="USER_MISMATCH",
            )
        record = caplog.records[-1]
        assert record.levelno == logging.WARNING
        assert record.getMessage() == (
            "[AuthGate] decision entry=http_request scenario=agentos channel=web "
            f"outcome={outcome} code=USER_MISMATCH"
        )

    def test_skips_formatting_when_level_is_disabled(self, monkeypatch):
        """日志级别关闭时不做格式化"""
        calls = []

        def spy(*args, **kwargs):
            calls.append((args, kwargs))
            return "should not be used"

        monkeypatch.setattr("agent_gateway.extensions.auth.observability.format_auth", spy)
        logger = logging.Logger("disabled", level=logging.WARNING)
        log_decision(
            logger, entry="ws_handshake", scenario="agentos", channel="web", outcome="allow"
        )
        assert calls == []


class TestPackageExports:

    @pytest.mark.parametrize(
        "name",
        [
            "AuthMethod",
            "IdentityContract",
            "IdentitySource",
            "GateAuthenticator",
            "GateDecision",
            "GateEntry",
            "GateOutcome",
            "GateRequest",
            "UnifiedGate",
            "AuthorizationDecision",
            "AuthorizationRequest",
            "Authorizer",
            "Outcome",
        ],
    )
    def test_contract_is_exported(self, name):
        """契约类型都能从包的顶层导入"""
        assert name in auth_package.__all__
        assert getattr(auth_package, name) is not None

    def test_existing_exports_are_kept(self):
        """既有的八个导出不变"""
        for name in (
            "AuthContext",
            "AuthResult",
            "CredentialAuthenticator",
            "KeyRegistry",
            "KeyRegistryEntry",
            "SshKeyIssuer",
            "AgentOSSshKeyIssuer",
            "SshPublicKeyAuthenticator",
        ):
            assert name in auth_package.__all__
