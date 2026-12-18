# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""models.list 用的登录模型列表：上游卡住时也立即返回，后台更新后再通知。"""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from agent_gateway.auth import account_kit, apig, model_catalog, remote_config
from agent_gateway.auth import session_store as store_mod
from agent_gateway.auth.account_kit import AccountKitFlow, Credential, LoginOutcome, OAuthConfig, OAuthError
from agent_gateway.auth.service import REFRESH_AHEAD_S, REFRESH_RETRY_AFTER_FAILURE_S, AuthService

WAIT_S = 5.0


class FakeFlow:
    """续期桩：``gate`` 没放行就一直卡着，模拟登录服务没响应。"""

    def __init__(self) -> None:
        self.calls = 0
        self.gate = threading.Event()
        self.gate.set()
        self.error: OAuthError | None = None
        self.rejected = False

    def refresh(self, credential: Credential) -> Credential | None:
        self.calls += 1
        assert self.gate.wait(WAIT_S)
        if self.error is not None:
            raise self.error
        if self.rejected:
            return None
        return Credential("id-new", credential.refresh_token, time.time() + 3600)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(store_mod, "auth_dir", lambda: tmp_path)
    monkeypatch.setattr(model_catalog, "_memo", None)
    monkeypatch.setattr(model_catalog, "_last_discovery_failure_at", 0.0)
    monkeypatch.setattr(model_catalog, "_syncing", set())
    monkeypatch.setattr(model_catalog, "_updated_listeners", [])
    monkeypatch.setattr(model_catalog, "login_model_settings", lambda config=None: {})
    monkeypatch.setattr(remote_config, "config_url", lambda: "https://config.example.com")
    remote_config.set_config_for_test(remote_config.parse_config({
        "is_effective": True,
        "huaweiaccount_login": {},
        "gateway": {"base_url": "https://apig.example.com"},
    }))

    fetches: list[str] = []

    def fetch_models(id_token, _config):
        fetches.append(id_token)
        return [{"id": "glm-5"}]

    monkeypatch.setattr(apig, "fetch_models", fetch_models)
    flow = FakeFlow()
    store = store_mod.AuthSessionStore()
    service = AuthService(flow=flow, store=store)
    monkeypatch.setattr(model_catalog, "get_auth_service", lambda: service)

    def login(ttl_s: float) -> str:
        credential = Credential("id-old", "rt", time.time() + ttl_s)
        return store.create(LoginOutcome(credential=credential, user_id="u", user_name="u")).session_id

    def cache(age_s: float) -> None:
        (tmp_path / "model_catalog.json").write_text(
            json.dumps({"fetched_at": time.time() - age_s, "models": [{"model_name": "glm-5"}]}), encoding="utf-8",
        )

    updated = threading.Event()
    model_catalog.register_updated_listener(updated.set)
    yield SimpleNamespace(
        flow=flow, service=service, store=store, login=login, cache=cache, fetches=fetches, updated=updated,
    )
    flow.gate.set()
    _wait_idle()
    remote_config.set_config_for_test(None)


def _wait_idle() -> None:
    deadline = time.monotonic() + WAIT_S
    while any(t.name == "auth-catalog-sync" for t in threading.enumerate()):
        assert time.monotonic() < deadline, "后台同步没有结束"
        time.sleep(0.005)


def _names(session_id: str | None) -> list[str]:
    return [
        entry["model_client_config"]["model_name"]
        for entry in model_catalog.list_login_model_entries_nowait(session_id)
    ]


@pytest.mark.parametrize("ttl_s", [REFRESH_AHEAD_S / 2, -10], ids=["expiring", "expired"])
def test_hanging_refresh_does_not_block_the_list(env, ttl_s):
    session_id = env.login(ttl_s)
    env.cache(60)
    env.flow.gate.clear()

    # gate 没放行时同步续期会一直卡住，能返回就说明没有等网络
    assert _names(session_id) == ["glm-5"]
    assert _names(session_id) == ["glm-5"]

    env.flow.gate.set()
    _wait_idle()
    assert env.flow.calls == 1, "同一会话的后台同步只跑一个"
    assert env.store.get(session_id).credential.id_token == "id-new"
    assert not env.updated.is_set(), "列表没变就不用通知"


def test_hanging_catalog_does_not_block_the_list(env, monkeypatch):
    session_id = env.login(3600)
    env.cache(model_catalog._CACHE_TTL_S + 1)
    release = threading.Event()

    def fetch_models(_id_token, _config):
        assert release.wait(WAIT_S)
        return [{"id": "glm-6"}]

    monkeypatch.setattr(apig, "fetch_models", fetch_models)
    assert _names(session_id) == ["glm-5"], "目录过期时先用旧的"

    release.set()
    assert env.updated.wait(WAIT_S)
    assert _names(session_id) == ["glm-6"]


def test_first_login_lists_models_after_the_notification(env):
    session_id = env.login(3600)
    assert _names(session_id) == []
    assert env.updated.wait(WAIT_S)
    assert _names(session_id) == ["glm-5"]
    assert env.fetches == ["id-old"]


def test_missing_remote_config_is_fetched_in_background(env, monkeypatch):
    session_id = env.login(3600)
    env.cache(60)
    config = remote_config.get_config()
    remote_config.set_config_for_test(None)
    release = threading.Event()

    def fetch(_url, _cached):
        assert release.wait(WAIT_S)
        remote_config.set_config_for_test(config)
        return config

    monkeypatch.setattr(remote_config, "_fetch", fetch)
    assert _names(session_id) == []
    release.set()
    assert env.updated.wait(WAIT_S)
    assert _names(session_id) == ["glm-5"]


def test_login_service_outage_keeps_the_models_and_cools_down(env):
    session_id = env.login(-10)
    env.cache(60)
    env.flow.error = OAuthError("504", "oauth_token_exchange_failed", retryable=True)

    for _ in range(3):
        assert _names(session_id) == ["glm-5"], "登录服务暂时不可用，不能把用户选好的免费模型拿掉"
        _wait_idle()
    assert env.flow.calls == 1, "冷却期内读列表不再去续"
    assert not env.updated.is_set()


def test_rejected_refresh_removes_the_models(env):
    session_id = env.login(-10)
    env.cache(60)
    env.flow.rejected = True

    assert _names(session_id) == ["glm-5"]
    assert env.updated.wait(WAIT_S)
    assert _names(session_id) == []


def test_listing_without_a_session_is_empty_and_offline(env):
    env.cache(60)
    assert _names(None) == []
    assert _names("unknown") == []
    assert env.flow.calls == 0 and env.fetches == []


def test_failing_listener_does_not_block_the_others(env):
    session_id = env.login(3600)
    order: list[str] = []

    def broken() -> None:
        order.append("broken")
        raise RuntimeError("boom")

    model_catalog._updated_listeners.insert(0, broken)
    _names(session_id)
    assert env.updated.wait(WAIT_S)
    assert order == ["broken"]


def test_unregistered_listener_is_not_called(env):
    calls: list[int] = []
    unregister = model_catalog.register_updated_listener(lambda: calls.append(1))
    unregister()
    unregister()
    _names(env.login(3600))
    assert env.updated.wait(WAIT_S)
    assert calls == []


def test_cooldown_only_applies_while_the_token_is_still_valid(env):
    env.flow.error = OAuthError("504", retryable=True)
    valid = env.store.get(env.login(REFRESH_AHEAD_S / 2))
    assert env.service.try_refresh(valid).credential.id_token == "id-old"
    assert env.service.try_refresh(valid).credential.id_token == "id-old"
    assert env.flow.calls == 1

    # 过期后发消息必须能立刻重试，登录服务一恢复就能用
    env.store.update_credential(valid.session_id, Credential("id-old", "rt", time.time() - 10))
    assert env.service.try_refresh(valid) is None
    env.flow.error = None
    assert env.service.try_refresh(valid).credential.id_token == "id-new"
    assert env.flow.calls == 3


def test_refresh_is_retried_after_the_cooldown(env):
    env.flow.error = OAuthError("504", retryable=True)
    session = env.store.get(env.login(REFRESH_AHEAD_S / 2))
    env.service.try_refresh(session)
    assert not env.service.refresh_due(session)

    failure = env.service._refresh_failures[session.session_id]
    env.service._refresh_failures[session.session_id] = type(failure)(
        failure.at - REFRESH_RETRY_AFTER_FAILURE_S - 1, failure.rejected,
    )
    env.flow.error = None
    assert env.service.refresh_due(session)
    assert env.service.try_refresh(session).credential.id_token == "id-new"


def _token_response(monkeypatch, status: int | Exception) -> AccountKitFlow:
    def request(*_args, **_kwargs):
        if isinstance(status, Exception):
            raise status
        return SimpleNamespace(status_code=status, json=lambda: {"error": "invalid_grant"})

    monkeypatch.setattr(account_kit, "requests_request", request)
    return AccountKitFlow(OAuthConfig("client", "http://localhost/cb", "openid", "https://auth.example.com/token"))


@pytest.mark.parametrize("status", [429, 500, 504, TimeoutError("hang")], ids=str)
def test_refresh_raises_when_the_login_service_is_unavailable(monkeypatch, status):
    with pytest.raises(OAuthError) as caught:
        _token_response(monkeypatch, status).refresh(Credential("id", "rt"))
    assert caught.value.retryable


@pytest.mark.parametrize("status", [400, 401])
def test_refresh_returns_none_when_the_token_is_rejected(monkeypatch, status):
    assert _token_response(monkeypatch, status).refresh(Credential("id", "rt")) is None


def test_refresh_without_the_exchange_url_is_not_a_rejection():
    """配置没拉到就不知道去哪换 token，说明不了 refresh_token 失效。"""
    flow = AccountKitFlow(OAuthConfig("client", "http://localhost/cb", "openid", ""))
    with pytest.raises(OAuthError) as caught:
        flow.refresh(Credential("id", "rt"))
    assert caught.value.retryable
