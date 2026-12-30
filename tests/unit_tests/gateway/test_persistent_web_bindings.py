"""Exercise owner RPCs against the same saved config and live manager used at startup."""

import asyncio
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.channel_manager.web import persistent_bindings
from agent_gateway.channel_manager.web.persistent_bindings import BindingError, register_persistent_bindings
from agent_gateway.channel_manager.web.app_web_handlers import _normalize_feishu_conf
from agent_gateway.common import config


BINDING_PLATFORMS = [
    ("feishu", "app_id", "app_secret"),
    ("dingtalk", "client_id", "client_secret"),
]


@pytest.fixture
def owner(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("channels: {}\n")
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", path)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    methods = {}

    def register(name, handler, *, local_only):
        assert local_only
        methods[name] = handler

    channel = SimpleNamespace(register_method=register, send_response=AsyncMock())
    cm = ChannelManager(SimpleNamespace())
    async def respond(envelope):
        payload = {"agent_id": "mate"}
        if envelope.method == "jiuwenmate.dingtalk_auth.disconnect":
            payload = {"dingtalk_auth": {"status": "not_connected"}}
        return SimpleNamespace(ok=True, payload=payload)

    service = SimpleNamespace(send_request=AsyncMock(side_effect=respond))
    # Channel sync is best-effort fanout to AgentServer. Unit tests must not
    # depend on it: a live schedule can race send_request mocks and, under CI
    # asyncio timing, surface as ok=False owner RPC failures.
    def skip_schedule_channel_config(*_args, **_kwargs):
        return None

    async def skip_channel_sync(*_args, **_kwargs):
        return True

    from agent_gateway.channel_manager.web import (
        channel_sync,
        persistent_bindings as persistent_bindings_mod,
        welink_bindings as welink_bindings_mod,
    )

    monkeypatch.setattr(channel_sync, "schedule_channel_config", skip_schedule_channel_config)
    monkeypatch.setattr(channel_sync, "sync_channel_config", skip_channel_sync)
    monkeypatch.setattr(
        persistent_bindings_mod, "schedule_channel_config", skip_schedule_channel_config
    )
    monkeypatch.setattr(
        welink_bindings_mod, "schedule_channel_config", skip_schedule_channel_config
    )
    settings = register_persistent_bindings(channel, lambda: cm, lambda: service, _normalize_feishu_conf, MagicMock())

    async def rpc(method, params):
        await methods[method](None, "req", params, None)
        return channel.send_response.await_args.kwargs

    async def invoke(method, params):
        return await rpc("channel." + method, params)

    return SimpleNamespace(
        invoke=invoke, rpc=rpc, cm=cm, service=service, settings=settings, path=path,
        send_response=channel.send_response,
    )


@pytest.fixture
def colleagues(owner):
    connections = {}

    async def respond(envelope):
        config_id = envelope.params.get("config_id")
        if envelope.method == "jiuwenmate.connection.attach":
            payload = {"agent_id": config_id}
        elif envelope.method == "jiuwenmate.colleague.connections":
            payload = {"connections": connections.get(config_id, [])}
        elif envelope.method == "jiuwenmate.dingtalk_auth.disconnect":
            payload = {"dingtalk_auth": {"status": "not_connected"}}
        else:
            payload = {}
        return SimpleNamespace(ok=True, payload=payload)

    owner.service.send_request.side_effect = respond
    owner.connections = connections
    return owner


@pytest.mark.asyncio
@pytest.mark.parametrize("platform,id_key,secret_key", BINDING_PLATFORMS)
async def test_owner_bind_settings_unbind(owner, platform, id_key, secret_key):
    params = {"config_id": "colleague", id_key: "bot", secret_key: "secret"}
    result = await owner.invoke(platform + ".bind_agent", params)
    assert result == {"ok": True, "payload": {"binding": {id_key: "bot", "persistent_agent_id": "mate"}}}
    attach = owner.service.send_request.await_args_list[0].args[0]
    assert attach.method == "jiuwenmate.connection.attach"
    assert attach.params == {"config_id": "colleague", "channel": platform, "connection_key": "bot"}
    stored = yaml.safe_load(owner.path.read_text())["channels"][platform]
    assert stored == owner.cm.get_conf(platform)
    assert stored["apps"][0][secret_key] == "secret"
    assert stored["apps"][0]["persistent_agent_id"] == "mate"
    view = await owner.settings(owner.cm, platform, {"apps": []})
    assert view["apps"] == []
    assert owner.cm.get_conf(platform)["apps"][0][secret_key] == "secret"
    if platform == "feishu":
        assert owner.service.send_request.await_args.args[0].method == "jiuwenmate.feishu.prepare"
        listing = await owner.invoke("feishu.get_bindings", {})
        assert listing["payload"] == {"agent_ids": ["mate"]}
        revoked = await owner.invoke("feishu.revoke", {"persistent_agent_id": "mate"})
        assert revoked["payload"] == {"revoked": True}
        assert not owner.cm.get_conf(platform)["apps"][0]["enabled"]

    assert (await owner.invoke(platform + ".unbind_agent", {id_key: "bot"}))["payload"] == {"unbound": True}
    assert not yaml.safe_load(owner.path.read_text())["channels"][platform]["apps"]
    assert not owner.cm.get_conf(platform)["apps"]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["revoke", "save_apps"])
async def test_feishu_settings_reload_resolves_saved_app_credentials(owner, monkeypatch, operation):
    monkeypatch.setenv("SWARM_TEST_FEISHU_SECRET", "resolved-secret")
    monkeypatch.setenv("SWARM_TEST_OTHER_FEISHU_ID", "other-bot")
    monkeypatch.setenv("SWARM_TEST_OTHER_FEISHU_SECRET", "other-secret")
    apps = [
        {
            "app_id": "bot", "app_secret": "${SWARM_TEST_FEISHU_SECRET}",
            **({"persistent_agent_id": "mate"} if operation == "revoke" else {}),
        },
        {
            "app_id": "${SWARM_TEST_OTHER_FEISHU_ID}",
            "app_secret": "${SWARM_TEST_OTHER_FEISHU_SECRET}",
            "persistent_agent_id": "other-mate",
        },
    ]
    owner.path.write_text(yaml.safe_dump({"channels": {"feishu": {"apps": apps}}}))
    await owner.cm.set_conf("feishu", config.resolve_env_vars({"apps": apps}))
    owner.cm._on_config_updated = AsyncMock()

    if operation == "revoke":
        result = await owner.invoke("feishu.revoke", {"persistent_agent_id": "mate"})
        assert result == {"ok": True, "payload": {"revoked": True}}
    else:
        await owner.settings(owner.cm, "feishu", {
            "apps": [{"app_id": apps[0]["app_id"], "name": "renamed"}],
        })

    owner.cm._on_config_updated.assert_awaited_once()
    runtime = owner.cm._on_config_updated.await_args.args[0]["feishu"]["apps"]
    assert [app["app_id"] for app in runtime] == ["bot", "other-bot"]
    assert [app["app_secret"] for app in runtime] == ["resolved-secret", "other-secret"]
    if operation == "revoke":
        assert runtime[0]["enabled"] is False
    else:
        assert runtime[0]["name"] == "renamed"
    stored = yaml.safe_load(owner.path.read_text())["channels"]["feishu"]["apps"]
    assert [app["app_id"] for app in stored] == [app["app_id"] for app in apps]
    assert [app["app_secret"] for app in stored] == [app["app_secret"] for app in apps]
    assert [call.args[0].params for call in owner.service.send_request.await_args_list] == (
        [{"agent_id": "mate"}] if operation == "revoke" else []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("platform,id_key,secret_key", BINDING_PLATFORMS)
async def test_personal_and_employee_settings_reject_each_others_app(owner, monkeypatch, platform, id_key, secret_key):
    monkeypatch.setenv("SWARM_TEST_PERSONAL_BOT", "personal")
    personal = {id_key: "${SWARM_TEST_PERSONAL_BOT}", secret_key: "personal-secret", "allow_from": []}
    await owner.settings(owner.cm, platform, {"apps": [personal]})
    before = owner.path.read_bytes()
    result = await owner.invoke(platform + ".bind_agent", {
        "config_id": "mate", id_key: "personal", secret_key: "other-secret",
    })
    assert result["code"] == "CHANNEL_USED_IN_PERSONAL_EDITION"
    assert owner.path.read_bytes() == before
    assert (await owner.invoke(platform + ".bind_agent", {
        "config_id": "mate", id_key: "employee", secret_key: "employee-secret",
    }))["ok"]
    before = owner.path.read_bytes()
    with pytest.raises(BindingError) as error:
        await owner.settings(owner.cm, platform, {
            "apps": [{id_key: "employee", secret_key: "other-secret", "allow_from": []}],
        })
    assert error.value.code == "CHANNEL_BOUND_TO_EMPLOYEE"
    assert owner.path.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("platform,id_key,secret_key", BINDING_PLATFORMS)
async def test_personal_replacement_and_employee_unbind_keep_the_other_app(owner, platform, id_key, secret_key):
    binding = {"config_id": "mate", id_key: "employee", secret_key: "employee-secret"}
    personal = {id_key: "personal", secret_key: "personal-secret", "allow_from": []}
    assert (await owner.invoke(platform + ".bind_agent", binding))["ok"]
    view = await owner.settings(owner.cm, platform, {"apps": [personal]})
    assert [app[id_key] for app in view["apps"]] == ["personal"]
    assert {app[id_key] for app in owner.cm.get_conf(platform)["apps"]} == {"personal", "employee"}
    assert (await owner.invoke(platform + ".unbind_agent", {
        id_key: "employee", "persistent_agent_id": "previous-owner",
    }))["ok"]
    assert {app[id_key] for app in owner.cm.get_conf(platform)["apps"]} == {"personal", "employee"}
    assert (await owner.invoke(platform + ".unbind_agent", {
        id_key: "employee", "persistent_agent_id": "mate",
    }))["ok"]
    assert [app[id_key] for app in owner.cm.get_conf(platform)["apps"]] == ["personal"]


@pytest.mark.asyncio
@pytest.mark.parametrize("platform,id_key,secret_key", BINDING_PLATFORMS)
async def test_concurrent_personal_save_and_employee_bind_have_one_owner(owner, platform, id_key, secret_key):
    personal = {id_key: "shared", secret_key: "personal-secret", "allow_from": []}
    employee = {"config_id": "mate", id_key: "shared", secret_key: "employee-secret"}
    save_result, bind_result = await asyncio.gather(
        owner.settings(owner.cm, platform, {"apps": [personal]}),
        owner.invoke(platform + ".bind_agent", employee),
        return_exceptions=True,
    )
    apps = yaml.safe_load(owner.path.read_text())["channels"][platform]["apps"]
    assert apps == owner.cm.get_conf(platform)["apps"]
    assert len(apps) == 1
    if bind_result["ok"]:
        assert isinstance(save_result, BindingError) and save_result.code == "CHANNEL_BOUND_TO_EMPLOYEE"
        assert apps[0]["persistent_agent_id"] == "mate"
        assert apps[0][secret_key] == "employee-secret"
    else:
        assert isinstance(save_result, dict)
        assert bind_result["code"] == "CHANNEL_USED_IN_PERSONAL_EDITION"
        assert not apps[0].get("persistent_agent_id")
        assert apps[0][secret_key] == "personal-secret"


@pytest.mark.asyncio
@pytest.mark.parametrize("response,code", [
    (SimpleNamespace(ok=False, payload={"code": "CONFLICT", "error": "busy"}), "CONFLICT"),
    (SimpleNamespace(ok=True, payload={}), "SERVICE_UNAVAILABLE"),
])
async def test_attach_failure_never_writes_or_restarts(owner, response, code):
    owner.service.send_request.side_effect = None
    owner.service.send_request.return_value = response
    result = await owner.invoke("dingtalk.bind_agent", {
        "client_id": "bot", "client_secret": "secret", "config_id": "mate",
    })
    assert not result["ok"] and result["code"] == code
    assert yaml.safe_load(owner.path.read_text())["channels"] == {}
    assert owner.cm.get_conf("dingtalk") == {}


@pytest.mark.asyncio
async def test_saved_binding_retries_failed_restart(owner):
    owner.cm._on_config_updated = AsyncMock(side_effect=RuntimeError("restart"))
    params = {"client_id": "bot", "client_secret": "secret", "config_id": "mate"}
    result = await owner.invoke("dingtalk.bind_agent", params)
    assert result["code"] == "CHANNEL_APPLY_FAILED"
    assert yaml.safe_load(owner.path.read_text())["channels"]["dingtalk"]["apps"][0]["client_id"] == "bot"
    owner.cm._on_config_updated = AsyncMock()
    assert (await owner.invoke("dingtalk.bind_agent", params))["ok"]
    owner.cm._on_config_updated.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("platform,id_key,secret_key", BINDING_PLATFORMS)
async def test_unbind_retries_restart_when_the_saved_binding_is_already_gone(owner, platform, id_key, secret_key):
    bound = await owner.invoke(platform + ".bind_agent", {
        id_key: "bot", secret_key: "secret", "config_id": "colleague",
    })
    assert bound["ok"]
    owner.cm._on_config_updated = AsyncMock(side_effect=RuntimeError("restart"))
    result = await owner.invoke(platform + ".unbind_agent", {id_key: "bot"})
    assert result["code"] == "CHANNEL_APPLY_FAILED"
    assert not yaml.safe_load(owner.path.read_text())["channels"][platform]["apps"]
    assert owner.cm.get_conf(platform)["apps"][0][id_key] == "bot"

    owner.cm._on_config_updated = AsyncMock()
    result = await owner.invoke(platform + ".unbind_agent", {id_key: "bot"})
    assert result["ok"]
    assert not owner.cm.get_conf(platform)["apps"]
    owner.cm._on_config_updated.assert_awaited_once()


@pytest.mark.asyncio
async def test_dingtalk_unbind_revokes_disabled_owner_before_reloading_without_the_app_lock(owner, monkeypatch):
    apps = [{"client_id": "${SWARM_TEST_BOT}", "persistent_agent_id": "mate", "enabled": False, "allow_from": []}]
    owner.path.write_text(yaml.safe_dump({"channels": {"dingtalk": {"apps": apps}}}))
    monkeypatch.setenv("SWARM_TEST_BOT", "bot")
    held = False

    @asynccontextmanager
    async def binding_lock(platform, app_id):
        nonlocal held
        assert (platform, app_id) == ("dingtalk", "bot")
        held = True
        try:
            yield
        finally:
            held = False

    async def disconnect(envelope):
        assert held
        assert envelope.method == "jiuwenmate.dingtalk_auth.disconnect"
        assert envelope.params == {"agent_id": "mate", "connection_key": "bot"}
        assert yaml.safe_load(owner.path.read_text())["channels"]["dingtalk"]["apps"] == apps
        return SimpleNamespace(ok=True, payload={"dingtalk_auth": {"status": "not_connected"}})

    async def reload(config):
        assert not held
        assert config["dingtalk"]["apps"] == []

    monkeypatch.setattr(persistent_bindings, "im_binding_lock", binding_lock)
    owner.service.send_request.side_effect = disconnect
    owner.cm._on_config_updated = AsyncMock(side_effect=reload)
    result = await owner.invoke("dingtalk.unbind_agent", {"client_id": "bot"})
    assert result["ok"]
    owner.service.send_request.assert_awaited_once()
    owner.cm._on_config_updated.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("platform,id_key,secret_key", BINDING_PLATFORMS)
async def test_effective_app_id_stays_with_its_owner_until_unbound(colleagues, monkeypatch, platform, id_key, secret_key):
    monkeypatch.setenv("SWARM_TEST_APP_ID", "bot")
    monkeypatch.setenv("SWARM_TEST_APP_OWNER", "first")
    monkeypatch.setenv("SWARM_TEST_ORDINARY_SECRET", "ordinary-secret")
    monkeypatch.delenv("SWARM_TEST_UNSET_APP_ID", raising=False)
    apps = [
        {id_key: "${SWARM_TEST_APP_ID}", secret_key: "original-secret", "allow_from": [],
         "enabled": False, "persistent_agent_id": "${SWARM_TEST_APP_OWNER}"},
        {id_key: "ordinary", secret_key: "${SWARM_TEST_ORDINARY_SECRET}", "allow_from": []},
    ]
    colleagues.path.write_text(yaml.safe_dump({"channels": {platform: {"apps": apps}}}))
    initial = colleagues.path.read_bytes()
    bind = platform + ".bind_agent"
    params = {id_key: "${SWARM_TEST_APP_ID}", secret_key: "replacement", "config_id": "second"}

    conflict = await colleagues.invoke(bind, params)
    assert conflict["code"] == "CHANNEL_ALREADY_BOUND"
    empty = await colleagues.invoke(bind, {**params, id_key: "${SWARM_TEST_UNSET_APP_ID}"})
    assert empty["code"] == "BAD_REQUEST"
    assert colleagues.path.read_bytes() == initial
    assert colleagues.cm.get_conf(platform) == {}

    saved = await colleagues.invoke(bind, {**params, "config_id": "first"})
    assert saved["payload"]["binding"] == {id_key: "bot", "persistent_agent_id": "first"}
    runtime = colleagues.cm.get_conf(platform)["apps"]
    stored = yaml.safe_load(colleagues.path.read_text())["channels"][platform]["apps"]
    assert [app[id_key] for app in runtime] == ["bot", "ordinary"]
    assert runtime[1][secret_key] == "ordinary-secret"
    assert stored[0][id_key] == "${SWARM_TEST_APP_ID}"
    assert stored[1][secret_key] == "${SWARM_TEST_ORDINARY_SECRET}"
    assert (await colleagues.invoke(platform + ".unbind_agent", {id_key: "bot"}))["ok"]
    assert (await colleagues.invoke(bind, params))["payload"]["binding"]["persistent_agent_id"] == "second"


@pytest.mark.asyncio
@pytest.mark.parametrize("platform,id_key,secret_key", BINDING_PLATFORMS)
async def test_concurrent_bindings_check_the_saved_owner_with_a_stale_preflight(
    colleagues, monkeypatch, platform, id_key, secret_key,
):
    colleagues.path.write_text("channels: null\n")
    monkeypatch.setattr(persistent_bindings, "get_config_raw", lambda: {"channels": {}})
    params = {id_key: "bot", secret_key: "secret"}
    results = await asyncio.gather(*[
        colleagues.invoke(platform + ".bind_agent", {**params, "config_id": config_id})
        for config_id in ("first", "second")
    ])
    assert sum(result["ok"] for result in results) == 1
    rejected = next(result for result in results if not result["ok"])
    assert rejected["code"] == "CHANNEL_ALREADY_BOUND"
    apps = yaml.safe_load(colleagues.path.read_text())["channels"][platform]["apps"]
    assert len(apps) == 1
    assert apps[0]["persistent_agent_id"] == next(
        result["payload"]["binding"]["persistent_agent_id"] for result in results if result["ok"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("platform,id_key,secret_key", BINDING_PLATFORMS)
async def test_legacy_app_owner_can_migrate_to_its_canonical_id(colleagues, platform, id_key, secret_key):
    apps = [{id_key: "bot", secret_key: "secret", "persistent_agent_id": "legacy", "allow_from": []}]
    colleagues.path.write_text(yaml.safe_dump({"channels": {platform: {"apps": apps}}}))
    colleagues.connections["first"] = [
        {"agent_id": "legacy", "channel": platform, "connection_key": "bot"},
    ]
    params = {id_key: "bot", secret_key: "secret", "config_id": "first"}

    saved = await colleagues.invoke(platform + ".bind_agent", params)
    assert saved["payload"]["binding"]["persistent_agent_id"] == "first"
    assert colleagues.cm.get_conf(platform)["apps"][0]["persistent_agent_id"] == "first"


@pytest.mark.asyncio
@pytest.mark.parametrize("platform,id_key,secret_key", BINDING_PLATFORMS)
@pytest.mark.parametrize("operation", ["disconnect", "unbind", "purge"])
async def test_removal_releases_the_saved_binding_after_a_failed_bind_reload(
    colleagues, platform, id_key, secret_key, operation,
):
    colleagues.cm._on_config_updated = AsyncMock(side_effect=RuntimeError("restart"))
    params = {id_key: "bot", secret_key: "secret", "config_id": "first"}
    result = await colleagues.invoke(platform + ".bind_agent", params)
    assert result["code"] == "CHANNEL_APPLY_FAILED"
    assert yaml.safe_load(colleagues.path.read_text())["channels"][platform]["apps"]
    assert colleagues.cm.get_conf(platform) == {}

    colleagues.cm._on_config_updated = AsyncMock()
    if operation == "disconnect":
        result = await colleagues.invoke(platform + ".unbind_agent", {id_key: "bot"})
    else:
        result = await colleagues.rpc("jiuwenmate.colleague.delete", {"agent_id": "first", "mode": operation})
    assert result["ok"]
    assert not yaml.safe_load(colleagues.path.read_text())["channels"][platform]["apps"]
    assert (await colleagues.invoke(platform + ".bind_agent", {**params, "config_id": "second"}))["ok"]


@pytest.mark.asyncio
async def test_http_binding_never_forwards_owner_credentials_to_chat(owner):
    from agent_gateway.channel_manager.web.invoke import dispatch_web_request

    handler = AsyncMock()
    channel = SimpleNamespace(
        _method_handlers={"channel.feishu.bind_agent": handler},
        _local_only_methods={"channel.feishu.bind_agent"},
        invoke_method_handler=AsyncMock(),
        _on_message_cb=AsyncMock(),
    )
    await dispatch_web_request(
        channel, method="channel.feishu.bind_agent", request_id="req", params={"app_secret": "secret"},
        session_id="session", user_message=SimpleNamespace(metadata={}), outbound=None,
    )
    channel.invoke_method_handler.assert_awaited_once()
    channel._on_message_cb.assert_not_awaited()


@pytest.mark.asyncio
async def test_enterprise_owner_web_cannot_change_centrally_managed_config(owner, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    result = await owner.invoke("dingtalk.bind_agent", {
        "client_id": "bot", "client_secret": "secret", "config_id": "mate",
    })
    assert result["code"] == "FORBIDDEN"
    owner.service.send_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_import_under_a_stubbed_edition_check_does_not_lock_welink_owner_methods(owner):
    # welink_bindings 到注册处理函数时才被导入。导入那一刻别的用例可能正替换着
    # agent_gateway.enterprise.is_enterprise，替换结束后 WeLink 接口必须恢复按环境判断。
    # 在同一个模块对象上重新执行模块代码，相当于在这个时刻导入它。
    import importlib
    from agent_gateway.channel_manager.web import welink_bindings

    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
            importlib.reload(welink_bindings)
        methods = {}
        channel = SimpleNamespace(
            register_method=lambda name, handler, **_: methods.setdefault(name, handler),
            send_response=AsyncMock(),
        )
        welink_bindings.register_welink_bindings(
            channel, lambda: owner.cm, owner.service.send_request, asyncio.Lock(), asyncio.Lock(), None,
        )

        await methods["channel.welink.get_bindings"](None, "req", {}, None)

        assert channel.send_response.await_args.kwargs["ok"] is True
    finally:
        # 再执行一次，不把替换期间的执行结果留给后面的用例。
        importlib.reload(welink_bindings)


@pytest.mark.asyncio
async def test_welink_status_revoke_and_colleague_delete_keep_shared_reader(owner):
    section = {
        "account": "reader", "reader_credential_dir": "/reader", "cli_authorized": True,
        "bindings": [
            {"persistent_agent_id": "mate", "config_id": "colleague", "assistant_credential_id": "ak1",
             "assistant_secret": "secret1", "credential_dir": "/assistant1"},
            {"persistent_agent_id": "other", "config_id": "second", "assistant_credential_id": "ak2",
             "assistant_secret": "secret2", "credential_dir": "/assistant2"},
        ],
    }
    owner.path.write_text(yaml.safe_dump({"channels": {"welink": section}}))
    await owner.cm.set_conf("welink", section)
    listing = await owner.invoke("welink.get_bindings", {"config_id": "second"})
    assert listing.get("ok") is True, listing
    assert listing["payload"]["persistent_agent_id"] == "other"
    assert "secret2" not in str(listing)
    revoked = await owner.invoke("welink.revoke", {"config_id": "second"})
    assert revoked == {"ok": True, "payload": {"revoked": True}}
    assert [item["persistent_agent_id"] for item in owner.cm.get_conf("welink")["bindings"]] == ["mate"]

    removed = await owner.rpc("jiuwenmate.colleague.delete", {"agent_id": "colleague", "mode": "purge"})
    assert removed == {"ok": True, "payload": {"deleted": True}}
    saved = yaml.safe_load(owner.path.read_text())["channels"]["welink"]
    assert saved == owner.cm.get_conf("welink")
    assert saved["bindings"] == [] and saved["reader_credential_dir"] == "/reader"
    assert owner.service.send_request.await_args.args[0].method == "jiuwenmate.colleague.remove"


@pytest.fixture
async def assistant_scan(colleagues, monkeypatch):
    from agent_gateway.channel_manager.im_platforms.welink import welink_assistant_login as login

    def fetch(method, *_args):
        if method == "POST":
            return 200, {"code": 200, "data": {"qrcode": "qr", "accessToken": "token", "weUrl": "welink://qr"}}
        if barrier is not None:
            barrier.wait(5)
        return 200, {"code": 200, "data": {"status": 2, "ak": "test-id", "sk": "test-secret"}}

    barrier = None
    manager = login.AssistantLoginManager(fetch=fetch)
    monkeypatch.setattr(login, "ASSISTANT_LOGIN_MANAGER", manager)
    monkeypatch.setattr(login, "mac_address", lambda: "test")
    start = {"config_id": "mate", "account": "reader"}
    result = await colleagues.invoke("welink.assistant_login_start", start)
    session = manager.get(result["payload"]["session_id"])
    colleagues.send_response.reset_mock()

    async def poll():
        return await colleagues.invoke("welink.assistant_login_status", {"session_id": session.session_id})

    def overlap():
        nonlocal barrier
        barrier = threading.Barrier(2)

    return SimpleNamespace(session=session, poll=poll, overlap=overlap, start=start)


@pytest.mark.asyncio
async def test_assistant_scan_persists_and_reveals_credentials_once(assistant_scan, colleagues, monkeypatch):
    from agent_gateway.channel_manager.web import welink_bindings

    # Both refreshes must return to the handlers before the first attach can complete.
    assistant_scan.overlap()
    refreshed = asyncio.Barrier(2)

    async def refresh(*args):
        result = await asyncio.to_thread(*args)
        await refreshed.wait()
        return result

    apply = AsyncMock(wraps=colleagues.cm.set_conf)
    monkeypatch.setattr(colleagues.cm, "set_conf", apply)
    with monkeypatch.context() as patch:
        patch.setattr(welink_bindings, "asyncio", SimpleNamespace(to_thread=refresh))
        async with asyncio.timeout(10):
            await asyncio.gather(assistant_scan.poll(), assistant_scan.poll())

    responses = [call.kwargs["payload"] for call in colleagues.send_response.await_args_list]
    assert [item["status"] for item in responses] == ["success", "success"]
    assert [item["assistant_secret"] for item in responses if "assistant_secret" in item] == ["test-secret"]
    assert assistant_scan.session.credentials() == ("", "")
    assert (await assistant_scan.poll())["payload"] == assistant_scan.session.snapshot()
    assert [call.args[0].method for call in colleagues.service.send_request.await_args_list] == [
        "jiuwenmate.colleague.connections", "jiuwenmate.connection.attach",
    ]
    apply.assert_awaited_once()
    stored = yaml.safe_load(colleagues.path.read_text())["channels"]["welink"]
    assert stored == colleagues.cm.get_conf("welink")
    assert stored["bindings"][0]["assistant_secret"] == "test-secret"


@pytest.mark.asyncio
async def test_assistant_scan_cannot_bypass_edition_or_failed_attach(assistant_scan, colleagues, monkeypatch):
    before = colleagues.path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setenv("JIUWENSWARM_EDITION", "enterprise")
        assert (await assistant_scan.poll())["code"] == "FORBIDDEN"
    assert assistant_scan.session.snapshot()["status"] == "pending"
    colleagues.service.send_request.assert_not_awaited()

    colleagues.service.send_request.side_effect = [
        SimpleNamespace(ok=True, payload={"connections": []}),
        SimpleNamespace(ok=False, payload={"error": "test-secret"}),
    ]
    refused = await assistant_scan.poll()
    assert refused["payload"]["status"] == "failed" and "test-secret" not in str(refused)
    assert assistant_scan.session.credentials() == ("", "")
    assert colleagues.path.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True], ids=["failed", "cancelled"])
async def test_assistant_scan_does_not_replay_a_partial_save(assistant_scan, colleagues, monkeypatch, caplog, cancel):
    applying = asyncio.Event()

    async def interrupt(*_args):
        applying.set()
        if cancel:
            await asyncio.Event().wait()
        raise ValueError("test-secret")

    monkeypatch.setattr(colleagues.cm, "set_conf", interrupt)
    async with asyncio.timeout(5):
        task = asyncio.create_task(assistant_scan.poll())
        await applying.wait()
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert (await task)["payload"]["status"] == "failed"
    assert assistant_scan.session.credentials() == ("", "")
    assert "test-secret" not in caplog.text
    assert "test-secret" not in str(colleagues.send_response.await_args_list)
    stored = yaml.safe_load(colleagues.path.read_text())["channels"]["welink"]
    assert stored["bindings"][0]["assistant_secret"] == "test-secret"
    repeated = await assistant_scan.poll()
    assert repeated["payload"]["status"] == "failed" and "test-secret" not in str(repeated)
    assert colleagues.service.send_request.await_count == 2
    retry = await colleagues.invoke("welink.assistant_login_start", assistant_scan.start)
    assert retry["payload"]["session_id"] != assistant_scan.session.session_id


@pytest.mark.asyncio
async def test_welink_manual_credential_attaches_runtime_agent_and_hides_secret(owner):
    saved = await owner.invoke("welink.assistant_credential_save", {
        "config_id": "colleague", "account": "reader", "assistant_credential_id": "ak",
        "assistant_secret": "private-test-secret",
    })
    assert saved.get("ok") is True, saved
    assert "private-test-secret" not in str(saved)
    # Ignore unrelated fanout RPCs (e.g. channel_config.sync) if a schedule leaks.
    methods = [
        call.args[0].method
        for call in owner.service.send_request.await_args_list
        if call.args[0].method in {
            "jiuwenmate.colleague.connections",
            "jiuwenmate.connection.attach",
        }
    ]
    assert methods == [
        "jiuwenmate.colleague.connections", "jiuwenmate.connection.attach",
    ]
    binding = owner.cm.get_conf("welink")["bindings"][0]
    assert binding["persistent_agent_id"] == "mate" and binding["config_id"] == "colleague"
    assert binding["assistant_secret"] == "private-test-secret"


def test_public_colleague_methods_forward_but_owner_and_internal_operations_stay_local():
    from e2a.message import ReqMethod
    from agent_gateway.channel_manager.web.app_web_handlers import (
        _FORWARD_REQ_METHODS, _FORWARD_NO_LOCAL_HANDLER_METHODS, _JIUWENMATE_FORWARD_METHODS,
    )
    for name in _JIUWENMATE_FORWARD_METHODS:
        assert ReqMethod(name).value == name
        assert name in _FORWARD_REQ_METHODS and name in _FORWARD_NO_LOCAL_HANDLER_METHODS
    for name in ("jiuwenmate.colleague.delete", "jiuwenmate.connection.attach", "jiuwenmate.colleague.remove",
                 "jiuwenmate.welink.inbound", "jiuwenmate.dingtalk.inbound", "jiuwenmate.feishu.inbound"):
        assert name not in _FORWARD_REQ_METHODS and name not in _FORWARD_NO_LOCAL_HANDLER_METHODS
