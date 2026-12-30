# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""models.list 用的登录模型列表：上游卡住时等待有上限，后台更新后再通知。"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_gateway.auth import account_kit, apig, model_catalog, remote_config
from agent_gateway.auth import session_store as store_mod
from agent_gateway.auth.account_kit import AccountKitFlow, Credential, LoginOutcome, OAuthConfig, OAuthError
from agent_gateway.auth.login_credentials import credential_ref_for_user
from agent_gateway.auth.passthrough import refreshed_credential_for_ref
from agent_gateway.auth.service import (
    REFRESH_AHEAD_S,
    REFRESH_RETRY_AFTER_FAILURE_S,
    AuthService,
    ModelAuthRequired,
    live_session,
)

WAIT_S = 5.0


class FakeFlow:
    """续期桩：``gate`` 没放行就一直卡着，模拟登录服务没响应。"""

    def __init__(self) -> None:
        self.calls = 0
        self.gate = threading.Event()
        self.gate.set()
        self.error: OAuthError | None = None
        self.rejected = False
        self.config = SimpleNamespace(account_center_url="", callback_url="")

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
    monkeypatch.setattr(model_catalog, "_syncing", {})
    monkeypatch.setattr(model_catalog, "_update_missed", False)
    monkeypatch.setattr(model_catalog, "_updated_listeners", [])
    monkeypatch.setattr(model_catalog, "login_model_settings", lambda config=None: {})
    config = remote_config.parse_config({
        "is_effective": True,
        "huaweiaccount_login": {},
        "gateway": {"base_url": "https://apig.example.com"},
    })
    config_loaded = threading.Event()
    config_loaded.set()
    release_config = threading.Event()

    def get_config(allow_refresh: bool = True) -> remote_config.RemoteConfig | None:
        if not config_loaded.is_set():
            if not allow_refresh:
                return None
            assert release_config.wait(WAIT_S)
            config_loaded.set()
        return config

    # 其他用例的预热请求可能还在途中，不共享进程级配置缓存和失败冷却。
    for consumer in (model_catalog, apig, account_kit):
        monkeypatch.setattr(consumer, "get_remote_config", get_config)
    monkeypatch.setattr(remote_config, "warm_up_in_background", lambda: None)

    fetches: list[str] = []

    def fetch_models(id_token, _config):
        fetches.append(id_token)
        return [{"id": "glm-5"}]

    monkeypatch.setattr(apig, "fetch_models", fetch_models)
    flow = FakeFlow()
    store = store_mod.AuthSessionStore()
    service = AuthService(flow=flow, store=store)
    monkeypatch.setattr(model_catalog, "get_auth_service", lambda: service)

    def login(ttl_s: float, user_id: str = "u") -> str:
        credential = Credential("id-old", "rt", time.time() + ttl_s)
        return store.create(LoginOutcome(credential=credential, user_id=user_id, user_name="u")).session_id

    def cache(age_s: float, user_id: str = "u", model: str = "glm-5") -> None:
        (tmp_path / "model_catalog.json").write_text(json.dumps({
            "user_id": user_id, "fetched_at": time.time() - age_s, "models": [{"model_name": model}],
        }), encoding="utf-8")

    updated = threading.Event()
    model_catalog.register_updated_listener(updated.set)
    yield SimpleNamespace(
        flow=flow, service=service, store=store, login=login, cache=cache, fetches=fetches, updated=updated,
        config_loaded=config_loaded, release_config=release_config,
    )
    release_config.set()
    flow.gate.set()
    _wait_idle()


def _wait_idle() -> None:
    deadline = time.monotonic() + WAIT_S
    while any(t.name == "auth-catalog-sync" for t in threading.enumerate()):
        assert time.monotonic() < deadline, "后台同步没有结束"
        time.sleep(0.005)


def _names(session_id: str | None) -> list[str]:
    return [
        entry["model_client_config"]["model_name"]
        for entry in model_catalog.list_login_model_entries_bounded(session_id)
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


def _cold_start(env) -> threading.Event:
    """进程刚启动：有登录会话和目录缓存，配置还没拉过。返回放行配置接口的开关。"""
    env.cache(60)
    env.config_loaded.clear()
    return env.release_config


def test_first_login_lists_models_in_the_first_response(env):
    session_id = env.login(3600)
    assert _names(session_id) == ["glm-5"]
    assert env.fetches == ["id-old"]


def test_cold_start_lists_models_in_the_first_response(env):
    """第一次就要列全：会话选的免费模型不在列表里，页面会换成别的模型并存下来。"""
    session_id = env.login(3600)
    _cold_start(env).set()
    assert _names(session_id) == ["glm-5"]


def test_concurrent_requests_wait_for_the_same_first_load(env, monkeypatch):
    session_id = env.login(3600)
    release = _cold_start(env)
    pending: Queue[threading.Event] = Queue()
    sync = model_catalog._sync_in_background

    def observe_sync(*args):
        done = sync(*args)
        pending.put(done)
        return done

    monkeypatch.setattr(model_catalog, "_sync_in_background", observe_sync)
    with ThreadPoolExecutor(2) as pool:
        lists = [pool.submit(_names, session_id) for _ in range(2)]
        try:
            first = pending.get(timeout=WAIT_S)
            assert pending.get(timeout=WAIT_S) is first
            assert not first.is_set()
        finally:
            release.set()
        assert [item.result(WAIT_S) for item in lists] == [["glm-5"]] * 2


def test_hanging_first_load_returns_after_the_limit(env, monkeypatch):
    monkeypatch.setattr(model_catalog, "_FIRST_LOAD_WAIT_S", 0.05)
    session_id = env.login(3600)
    release = _cold_start(env)
    assert _names(session_id) == []
    release.set()
    assert env.updated.wait(WAIT_S)
    assert _names(session_id) == ["glm-5"]


def test_cold_start_lists_the_local_catalog_when_only_the_refresh_hangs(env, monkeypatch):
    monkeypatch.setattr(model_catalog, "_FIRST_LOAD_WAIT_S", 0.3)
    session_id = env.login(-10)
    _cold_start(env).set()
    env.flow.gate.clear()
    assert _names(session_id) == ["glm-5"]


def test_failed_first_load_is_not_waited_for_again_while_cooling(env, monkeypatch):
    session_id = env.login(3600)
    calls: list[int] = []

    def fail(*_args):
        calls.append(1)
        return []

    monkeypatch.setattr(apig, "fetch_models", fail)
    assert _names(session_id) == []
    monkeypatch.setattr(model_catalog, "_sync_in_background", lambda *_args: pytest.fail("冷却期内不该再等"))
    assert _names(session_id) == []
    assert calls == [1]


def test_update_before_any_listener_is_delivered_on_registration(env, monkeypatch):
    """Worker 启动时先应答 models.list，几秒后才登记监听，中间的变化不能丢。"""
    monkeypatch.setattr(model_catalog, "_updated_listeners", [])
    _names(env.login(3600))
    _wait_idle()
    calls: list[int] = []
    model_catalog.register_updated_listener(lambda: calls.append(1))
    model_catalog.register_updated_listener(lambda: calls.append(2))
    assert calls == [1]


def test_login_service_outage_keeps_the_models_and_cools_down(env):
    session_id = env.login(-10)
    env.cache(60)
    env.flow.error = OAuthError("504", "oauth_token_exchange_failed")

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
    env.flow.error = OAuthError("504")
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
    env.flow.error = OAuthError("504")
    session = env.store.get(env.login(REFRESH_AHEAD_S / 2))
    env.service.try_refresh(session)
    assert not env.service.refresh_due(session)

    failure = env.service._refresh_failures[session.session_id]
    env.service._refresh_failures[session.session_id] = type(failure)(
        failure.at - REFRESH_RETRY_AFTER_FAILURE_S - 1, failure.rejected_token,
    )
    env.flow.error = None
    assert env.service.refresh_due(session)
    assert env.service.try_refresh(session).credential.id_token == "id-new"


def _token_response(monkeypatch, status: int | Exception, payload: dict | None = None) -> AccountKitFlow:
    def body():
        if payload is None:
            raise ValueError("not json")
        return payload

    def request(*_args, **_kwargs):
        if isinstance(status, Exception):
            raise status
        return SimpleNamespace(status_code=status, json=body)

    monkeypatch.setattr(account_kit, "requests_request", request)
    return AccountKitFlow(OAuthConfig("client", "http://localhost/cb", "openid", "https://auth.example.com/token"))


@pytest.mark.parametrize("status", [408, 429, 500, 504, TimeoutError("hang")], ids=str)
def test_refresh_raises_when_the_login_service_is_unavailable(monkeypatch, status):
    with pytest.raises(OAuthError) as caught:
        _token_response(monkeypatch, status).refresh(Credential("id", "rt"))
    assert not caught.value.credential_rejected


@pytest.mark.parametrize(("status", "payload"), [
    (200, None),                           # 响应体不是 JSON
    (200, {"access_token": "x"}),          # 没有 id_token
    (200, {"id_token": "h.bad.s"}),        # id_token 解不出账号
    (400, None),
    (400, {"message": "bad gateway"}),
    (401, {"error": "invalid_client"}),    # 交换服务自己的配置问题
    (403, {"error": "forbidden"}),         # 网关 / WAF 拦截
    (404, {"error": "not found"}),
], ids=str)
def test_refresh_does_not_take_unclear_responses_as_a_rejection(env, monkeypatch, status, payload):
    flow = _token_response(monkeypatch, status, payload)
    with pytest.raises(OAuthError) as caught:
        flow.refresh(Credential("id", "rt"))
    assert not caught.value.credential_rejected

    env.service._flow = flow
    session_id = env.login(-10)
    env.cache(60)
    assert env.service.try_refresh(env.store.get(session_id)) is None
    assert _names(session_id) == ["glm-5"], "证明不了登录失效，就不能拿掉免费模型"


@pytest.mark.parametrize("status", [400, 401])
def test_refresh_returns_none_when_the_token_is_rejected(monkeypatch, status):
    for error in ("invalid_grant", 1203):
        assert _token_response(monkeypatch, status, {"error": error}).refresh(Credential("id", "rt")) is None


def test_refresh_without_the_exchange_url_is_not_a_rejection():
    """配置没拉到就不知道去哪换 token，说明不了 refresh_token 失效。"""
    flow = AccountKitFlow(OAuthConfig("client", "http://localhost/cb", "openid", ""))
    with pytest.raises(OAuthError) as caught:
        flow.refresh(Credential("id", "rt"))
    assert not caught.value.credential_rejected


# --- 目录按账号隔离 ---


def test_each_account_only_lists_its_own_catalog(env, monkeypatch):
    """两个账号同时登录：互相看不到对方的目录，也不会把对方的缓存顶掉。"""
    catalogs = {"a": "model-a", "b": "model-b"}
    monkeypatch.setattr(apig, "fetch_models", lambda *_args: [{"id": catalogs[current]}])
    sessions = {}
    for current in ("a", "b"):
        sessions[current] = env.login(3600, user_id=current)
        assert _names(sessions[current]) == [catalogs[current]]
    monkeypatch.setattr(apig, "fetch_models", lambda *_args: pytest.fail("目录还新鲜，不该再拉"))
    for process in ("same", "restarted"):
        for user in ("a", "b"):
            assert _names(sessions[user]) == [catalogs[user]], process
        assert {m.model_name for m in model_catalog.get_models(allow_refresh=False)} == {"model-a", "model-b"}
        monkeypatch.setattr(model_catalog, "_memo", None)


def test_expired_catalog_of_another_account_is_not_listed(env):
    env.cache(model_catalog._CACHE_TTL_S + 1, user_id="a", model="model-a")
    assert _names(env.login(3600, user_id="b")) == ["glm-5"]


def test_logout_only_clears_its_own_catalog(env, monkeypatch):
    monkeypatch.setattr(apig, "fetch_models", lambda *_args: [{"id": current}])
    sessions = {}
    for current in ("a", "b"):
        sessions[current] = env.login(3600, user_id=current)
        _names(sessions[current])
    env.service.logout(sessions["a"])
    assert _names(sessions["a"]) == []
    monkeypatch.setattr(apig, "fetch_models", lambda *_args: pytest.fail("另一个账号退出不影响它的目录"))
    assert _names(sessions["b"]) == ["b"]


def test_late_result_of_a_logged_out_session_is_dropped(env, monkeypatch, tmp_path):
    started, release = threading.Event(), threading.Event()

    def fetch_models(*_args):
        started.set()
        assert release.wait(WAIT_S)
        return [{"id": "model-a"}]

    monkeypatch.setattr(apig, "fetch_models", fetch_models)
    session_id = env.login(3600, user_id="a")
    worker = threading.Thread(target=env.service.refresh_model_catalog, args=(session_id,))
    worker.start()
    assert started.wait(WAIT_S)
    env.service.logout(session_id)
    release.set()
    worker.join(WAIT_S)
    assert not (tmp_path / "model_catalog.json").exists()
    assert model_catalog.get_models(allow_refresh=False) == []


# --- 登录预取和读列表 ---


def _complete_login(env, monkeypatch) -> str:
    """从回调开始走一遍登录，返回会话 id；目录预取在后台线程里跑。"""
    outcome = LoginOutcome(credential=Credential("id-old", "rt", time.time() + 3600), user_id="u", user_name="u")
    monkeypatch.setattr(env.flow, "exchange_code", lambda *_args: outcome, raising=False)
    pending = SimpleNamespace(
        begin_callback=lambda _state: SimpleNamespace(code_verifier="v"), finish=lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(env.flow, "pending", pending, raising=False)
    return env.service.complete_callback("state", code="code").session_id


def test_list_during_the_login_prefetch_shares_its_request(env, monkeypatch):
    monkeypatch.setattr(model_catalog, "_FIRST_LOAD_WAIT_S", 0.05)
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def fetch_models(*_args):
        calls.append(1)
        started.set()
        assert release.wait(WAIT_S)
        return [{"id": "glm-5"}]

    monkeypatch.setattr(apig, "fetch_models", fetch_models)
    session_id = _complete_login(env, monkeypatch)
    assert started.wait(WAIT_S)
    assert _names(session_id) == []
    assert not env.updated.is_set()
    release.set()
    assert env.updated.wait(WAIT_S), "预取成功后要通知页面重新拉"
    assert _names(session_id) == ["glm-5"]
    assert calls == [1]


def test_login_prefetch_still_runs_after_a_list_request_was_rate_limited(env, monkeypatch):
    """列表先发请求并收到 429，登录预取不能跟着算失败。"""
    started, release = threading.Event(), threading.Event()
    responses = [[], [{"id": "glm-5"}]]

    def fetch_models(*_args):
        result = responses.pop(0)
        if not result:
            started.set()
            assert release.wait(WAIT_S)
        return result

    monkeypatch.setattr(apig, "fetch_models", fetch_models)
    monkeypatch.setattr(model_catalog, "_FIRST_LOAD_WAIT_S", 0.05)
    session_id = env.login(3600)
    assert _names(session_id) == []
    assert started.wait(WAIT_S)
    prefetch = threading.Thread(target=env.service.refresh_model_catalog, args=(session_id,))
    prefetch.start()
    release.set()
    prefetch.join(WAIT_S)
    assert env.updated.wait(WAIT_S)
    assert _names(session_id) == ["glm-5"]


# --- 暂时续不上和登录失效 ---


def test_outage_is_reported_as_unavailable_not_expired(env):
    session_id = env.login(-10)
    env.cache(60)
    env.flow.error = OAuthError("504")

    status = env.service.status(session_id)
    assert status["islogin"] and status["credentialUnavailable"]
    assert "expired" not in status, "页面收到 expired 会丢掉本地会话，逼用户重新登录"
    with pytest.raises(ModelAuthRequired) as caught:
        live_session(session_id, service=env.service)
    assert caught.value.reason == "login_unavailable"
    assert _names(session_id) == ["glm-5"]

    env.flow.error = None
    status = env.service.status(session_id)
    assert status["islogin"] and "credentialUnavailable" not in status


def test_rejection_is_reported_as_expired(env):
    session_id = env.login(-10)
    env.cache(60)
    env.flow.rejected = True

    status = env.service.status(session_id)
    assert not status["islogin"] and status["expired"]
    with pytest.raises(ModelAuthRequired) as caught:
        live_session(session_id, service=env.service)
    assert caught.value.reason == "session_expired"
    assert _names(session_id) == []


def test_outage_does_not_revoke_the_credential_in_use(env):
    """正在跑的任务靠这个句柄续期，撤销后登录服务恢复了也续不回来。"""
    session_id = env.login(-10)
    ref = credential_ref_for_user("u")
    env.flow.error = OAuthError("504")
    assert refreshed_credential_for_ref(ref, service=env.service) is None
    env.flow.error = None
    env.flow.rejected = True
    assert refreshed_credential_for_ref(ref, service=env.service) == {"credential_ref": ref, "revoked": True}
    env.service.logout(session_id)
    assert refreshed_credential_for_ref(ref, service=env.service) == {"credential_ref": ref, "revoked": True}


def test_outage_after_a_rejection_keeps_the_login_expired(env):
    session_id = env.login(-10)
    env.cache(60)
    env.flow.rejected = True
    assert env.service.status(session_id)["expired"]
    env.flow.rejected, env.flow.error = False, OAuthError("504")
    assert env.service.status(session_id)["expired"]
    assert _names(session_id) == []

    # 另一个进程续好了：凭据变了，之前的拒绝不再算数
    env.store.update_credential(session_id, Credential("id-other", "rt", time.time() - 10))
    assert _names(session_id) == ["glm-5"]


def test_losing_the_refresh_race_to_another_process_is_not_an_expired_login(env, monkeypatch):
    """另一个进程先用掉了 refresh_token，这边被拒绝，但会话里已经是新凭据。"""
    session_id = env.login(-10)

    def refresh(_credential):
        # 两次原子替换可能落在文件系统的同一时间刻度内。
        path = env.store._session_file()
        before = path.stat()
        store_mod.AuthSessionStore().update_credential(session_id, Credential("id-other", "rt2", time.time() + 3600))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return None

    monkeypatch.setattr(env.flow, "refresh", refresh)
    status = env.service.status(session_id)
    assert status["islogin"] and "expired" not in status
    assert model_catalog.live_session(session_id, service=env.service).credential.id_token == "id-other"


def test_logout_in_another_process_invalidates_the_cache_even_with_same_mtime(env, tmp_path):
    session_id = env.login(3600)
    archive = tmp_path / "sessions.json"
    before = archive.stat()
    store_mod.AuthSessionStore().remove(session_id)
    os.utime(archive, ns=(before.st_atime_ns, before.st_mtime_ns))

    assert env.service.resolve_session(session_id) is None
    assert env.store.get_by_user("u") is None
    assert env.store.list_sessions() == []


def test_archive_without_file_identity_does_not_reuse_cached_login(env, monkeypatch):
    session_id = env.login(3600)
    reader = store_mod.AuthSessionStore()
    archive = reader._session_file()
    path = Mock(wraps=archive)
    before = archive.stat()
    path.stat.return_value = SimpleNamespace(
        st_dev=before.st_dev, st_ino=0, st_mtime_ns=before.st_mtime_ns, st_size=before.st_size,
    )
    monkeypatch.setattr(reader, "_session_file", lambda: path)
    monkeypatch.setattr(store_mod, "os", Mock(wraps=os))
    store_mod.os.fstat.return_value = path.stat.return_value

    assert reader.get(session_id).user_id == "u"
    env.store.remove(session_id)
    assert reader.get(session_id) is None


def test_archive_replaced_between_stat_and_open_caches_the_file_read(env, monkeypatch):
    session_id = env.login(3600)
    reader = store_mod.AuthSessionStore()
    archive = reader._session_file()
    path = Mock(wraps=archive)
    # 第一次查询路径拿到旧标识，但打开文件时注销已经发布。
    path.stat.return_value = archive.stat()
    env.store.remove(session_id)
    monkeypatch.setattr(reader, "_session_file", lambda: path)
    decrypt = Mock(wraps=store_mod.decrypt_json)
    monkeypatch.setattr(store_mod, "decrypt_json", decrypt)

    assert reader.get(session_id) is None
    path.stat.return_value = archive.stat()
    assert reader.list_sessions() == []
    assert decrypt.call_count == (1 if archive.stat().st_ino else 2)


@pytest.mark.parametrize("denied", [False, True], ids=["invalid-json", "open-denied"])
def test_unreadable_archive_is_retried_on_replacement(env, tmp_path, monkeypatch, denied):
    archive = tmp_path / "sessions.json"
    archive.write_text("{", encoding="utf-8")
    before = archive.stat()
    reader = store_mod.AuthSessionStore()
    path = Mock(wraps=archive)
    if denied:
        path.open.side_effect = PermissionError("unavailable")
    monkeypatch.setattr(reader, "_session_file", lambda: path)
    logger = Mock()
    monkeypatch.setattr(store_mod, "logger", logger)

    assert reader.get("unknown") is None
    assert reader.any_session() is None
    assert reader.list_sessions() == []
    expected_reads = 1 if before.st_ino else 3
    assert path.open.call_count == logger.warning.call_count == expected_reads

    path.open.side_effect = None
    session_id = env.login(3600)
    os.utime(archive, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert reader.get(session_id).user_id == "u"
    assert path.open.call_count == expected_reads + 1


@pytest.mark.asyncio
async def test_gateway_tells_the_page_when_the_login_prefetch_finishes(env, monkeypatch):
    """预取在 Gateway 进程，列表由 AgentServer 应答：只有 Gateway 知道目录好了。"""
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    channel = WebChannel(WebChannelConfig(enabled=True, host="127.0.0.1", port=0), SimpleNamespace())
    events: asyncio.Queue[str] = asyncio.Queue()
    stopped = asyncio.Event()

    async def broadcast(event, _payload):
        await events.put(event)

    monkeypatch.setattr(channel, "broadcast_event", broadcast)
    monkeypatch.setattr(channel, "_bootstrap_extensions", lambda: asyncio.sleep(0))
    monkeypatch.setattr(channel, "_start_uvicorn_server", stopped.wait)
    before = len(model_catalog._updated_listeners)
    running = asyncio.create_task(channel.start())
    async with asyncio.timeout(WAIT_S):
        while len(model_catalog._updated_listeners) == before:
            await asyncio.sleep(0)
        await asyncio.to_thread(_complete_login, env, monkeypatch)
        assert await events.get() == "models.updated"
        stopped.set()
        await running
    assert len(model_catalog._updated_listeners) == before, "停止后要注销"
