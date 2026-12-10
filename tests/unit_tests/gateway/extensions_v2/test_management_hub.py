# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for SkillHub URL and host allowlist validation."""

from __future__ import annotations

import pytest

from agent_gateway.extensions_v2.management import hub


def test_hub_base_url_enforces_scheme_host_and_non_loopback_https(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP", raising=False)
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://hub.example.com/api/")
    assert hub.hub_base_url() == "https://hub.example.com/api"

    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "http://127.0.0.1:8080/")
    assert hub.hub_base_url() == "http://127.0.0.1:8080"

    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "ftp://hub.example.com")
    with pytest.raises(hub.HubUnavailable, match="must use HTTP or HTTPS"):
        hub.hub_base_url()

    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https:///missing-host")
    with pytest.raises(hub.HubUnavailable, match="has no host"):
        hub.hub_base_url()

    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "http://hub.example.com")
    with pytest.raises(hub.HubUnavailable, match="must use HTTPS outside loopback"):
        hub.hub_base_url()

    monkeypatch.setenv("TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP", "true")
    assert hub.hub_base_url() == "http://hub.example.com"


def test_assert_download_url_allowed_enforces_https_and_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP", raising=False)
    monkeypatch.delenv("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS", raising=False)

    hub._assert_download_url_allowed(
        "https://openjiuwen-market.obs.cn-north-4.myhuaweicloud.com/pkg.zip"
    )
    hub._assert_download_url_allowed("http://localhost:9000/pkg.zip")

    with pytest.raises(hub.HubDownloadError, match="must use HTTP or HTTPS"):
        hub._assert_download_url_allowed("file:///tmp/pkg.zip")

    with pytest.raises(hub.HubDownloadError, match="has no host"):
        hub._assert_download_url_allowed("https:///pkg.zip")

    with pytest.raises(hub.HubDownloadError, match="must use HTTPS outside loopback"):
        hub._assert_download_url_allowed(
            "http://openjiuwen-market.obs.cn-north-4.myhuaweicloud.com/pkg.zip"
        )

    with pytest.raises(hub.HubDownloadError, match="not allowlisted"):
        hub._assert_download_url_allowed("https://untrusted.example.com/pkg.zip")
