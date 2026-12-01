"""Regression coverage for AgentServer-to-Gateway cron push routing."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.constants import E2A_RESPONSE_STATUS_SUCCEEDED
from e2a.models import E2AResponse

from agent_gateway.message_handler.message_handler import MessageHandler

@pytest.fixture(autouse=True)
def session_metadata_provider(monkeypatch):
    lookup = AsyncMock(return_value={})
    monkeypatch.setattr(
        "agent_gateway.common.external_providers.provider",
        lambda _: SimpleNamespace(get_session_metadata_async=lookup),
    )
    return lookup



class _CapturingCronController:
    def __init__(self) -> None:
        self.create_params: dict | None = None
        self.update_patch: dict | None = None
        self.list_kwargs: dict | None = None
        self.user_id = ""
        self.list_jobs_result: list[dict] = []

    async def create_job(self, params: dict) -> dict:
        self.create_params = dict(params)
        return {"id": "job-1"}

    async def get_job(self, job_id: str, **_kwargs) -> dict:
        return {"id": job_id, "user_id": self.user_id}

    async def update_job(self, job_id: str, patch: dict, **_kwargs) -> dict:
        _ = job_id
        self.update_patch = dict(patch)
        return {"id": "job-1"}

    async def list_jobs(self, **kwargs) -> list[dict]:
        self.list_kwargs = dict(kwargs)
        return list(self.list_jobs_result)


class _RunNowCronController:
    def __init__(self) -> None:
        self.run_calls = 0
        self.user_id = ""

    async def run_now(self, job_id: str, **_kwargs) -> str:
        _ = job_id
        self.run_calls += 1
        return "job-1:1710000000"

    async def get_job(self, job_id: str, **_kwargs) -> dict:
        return {"id": job_id, "user_id": self.user_id}


class _CapturingAgentClient:
    def __init__(self) -> None:
        self.envs: list[object] = []

    async def send_request(self, env: object) -> object:
        self.envs.append(env)
        return SimpleNamespace(ok=True, payload={})


class _PushCapableAgentOSClient:
    """Minimal routed client: AgentOS forwards server-push via this callback."""

    def __init__(self) -> None:
        self.push_handler = None

    def set_server_push_handler(self, handler) -> None:
        self.push_handler = handler


def _agentos_client_type() -> type:
    client_type = type("AgentOSRouterClient", (), {})
    client_type.__module__ = "agent_gateway.extensions.agentos.routing"
    return client_type


def _cron_push_wire(
    *,
    request_id: str,
    body: dict,
    metadata: dict,
    session_id: str = "sess-1",
) -> dict:
    return E2AResponse(
        response_id=request_id,
        request_id=request_id,
        is_final=True,
        status=E2A_RESPONSE_STATUS_SUCCEEDED,
        response_kind="cron",
        body=body,
        channel="web",
        session_id=session_id,
        metadata=metadata,
    ).to_dict()


def _bare_handler(agent_client: object, controller: _CapturingCronController) -> MessageHandler:
    """Avoid singleton initialization; cron push only needs these fields."""
    handler = object.__new__(MessageHandler)
    handler.agent_client = agent_client
    handler._cron_controller = controller
    handler._stream_modes = {}
    handler._stream_user_ids = {}
    handler._stream_sessions = {}
    handler._stream_metadata = {}
    handler._non_stream_chat_messages = {}

    async def _publish(_message) -> None:
        return None

    handler.publish_robot_messages = _publish
    return handler


@pytest.mark.asyncio
async def test_single_user_cron_push_marks_project_binding_verified() -> None:
    """Agent tool project binding is verified remotely for both routing modes."""
    controller = _CapturingCronController()
    handler = _bare_handler(object(), controller)

    await handler._handle_cron_push_payload(
        payload={"action": "create", "data": {"name": "job"}},
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        metadata=None,
    )

    assert controller.create_params is not None
    assert controller.create_params["_agentos_project_binding_verified"] is True


@pytest.mark.asyncio
async def test_agentos_cron_push_marks_remote_project_binding_verified() -> None:
    controller = _CapturingCronController()
    handler = _bare_handler(_agentos_client_type()(), controller)

    await handler._handle_cron_push_payload(
        payload={"action": "update", "data": {"job_id": "job-1", "patch": {}}},
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        metadata=None,
    )

    assert controller.update_patch == {"_agentos_project_binding_verified": True}


@pytest.mark.asyncio
async def test_cron_push_create_replaces_default_tenant_with_chat_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """对话工具把空身份 normalize 成 default 时，Gateway 用原始 chat routing 盖回。"""
    controller = _CapturingCronController()
    handler = _bare_handler(object(), controller)
    handler._stream_metadata["req-1"] = {
        "user_id": "u-1",
        "routing": {
            "group_id": "g-real",
            "bot_id": "06b75225-753d-40be-b23c-a13de9038734",
        },
    }
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)

    await handler._handle_cron_push_payload(
        payload={
            "action": "create",
            "data": {
                "name": "job",
                "group_id": "default",
                "bot_id": "default",
                "user_id": "forged-tool-user",
            },
        },
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        metadata=None,
        user_id="u-1",
    )

    assert controller.create_params is not None
    assert controller.create_params["user_id"] == "u-1"
    assert controller.create_params["group_id"] == "g-real"
    assert (
        controller.create_params["bot_id"]
        == "06b75225-753d-40be-b23c-a13de9038734"
    )


@pytest.mark.asyncio
async def test_cron_push_create_overwrites_forged_tenant_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """create 必须硬覆盖 LLM 幻觉的他人 group/bot，禁止跨租户落库。"""
    controller = _CapturingCronController()
    handler = _bare_handler(object(), controller)
    handler._stream_metadata["req-1"] = {
        "user_id": "u-1",
        "routing": {
            "group_id": "g-real",
            "bot_id": "06b75225-753d-40be-b23c-a13de9038734",
        },
    }
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)

    await handler._handle_cron_push_payload(
        payload={
            "action": "create",
            "data": {
                "name": "job",
                "group_id": "g-other-tenant",
                "bot_id": "b-other-tenant",
                "user_id": "forged-tool-user",
            },
        },
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        metadata=None,
        user_id="u-1",
    )

    assert controller.create_params is not None
    assert controller.create_params["user_id"] == "u-1"
    assert controller.create_params["group_id"] == "g-real"
    assert (
        controller.create_params["bot_id"]
        == "06b75225-753d-40be-b23c-a13de9038734"
    )


@pytest.mark.asyncio
async def test_cron_push_list_fills_tenant_from_chat_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """cron_list_jobs 工具参数为空时，须用 chat routing 的 group/bot 筛选企业任务。"""
    controller = _CapturingCronController()
    controller.list_jobs_result = [
        {
            "id": "job-舆情",
            "user_id": "zxy",
            "group_id": "255e57a7-8968-43d2-a9d0-b6b96394cfaf",
            "bot_id": "06b75225-753d-40be-b23c-a13de9038734",
            "name": "市场舆情追踪",
        }
    ]
    handler = _bare_handler(object(), controller)
    handler._stream_metadata["req-list"] = {
        "user_id": "zxy",
        "routing": {
            "group_id": "255e57a7-8968-43d2-a9d0-b6b96394cfaf",
            "bot_id": "06b75225-753d-40be-b23c-a13de9038734",
        },
    }
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    handler._push_cron_command_ack = AsyncMock()

    await handler._handle_cron_push_payload(
        payload={"action": "list", "data": {}, "command_id": "cmd-list-1"},
        request_id="req-list",
        channel_id="web",
        session_id="web_sess_1",
        metadata=None,
        user_id="zxy",
    )

    assert controller.list_kwargs is not None
    assert controller.list_kwargs["user_id"] == "zxy"
    assert (
        controller.list_kwargs["group_id"]
        == "255e57a7-8968-43d2-a9d0-b6b96394cfaf"
    )
    assert (
        controller.list_kwargs["bot_id"]
        == "06b75225-753d-40be-b23c-a13de9038734"
    )


@pytest.mark.asyncio
async def test_cron_push_list_fills_tenant_from_wire_owner_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stream metadata 无 routing 时，用 Agent push 的 owner group/bot 筛企业任务。"""
    controller = _CapturingCronController()
    controller.list_jobs_result = [{"id": "job-1", "user_id": "zxy", "name": "x"}]
    handler = _bare_handler(object(), controller)
    handler._stream_user_ids["req-wire"] = "zxy"
    handler._push_cron_command_ack = AsyncMock()
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)

    wire = _cron_push_wire(
        request_id="req-wire",
        metadata={
            "_jiuwenswarm_cron_owner_user_id": "zxy",
            "_jiuwenswarm_cron_owner_group_id": "g-from-wire",
            "_jiuwenswarm_cron_owner_bot_id": "b-from-wire",
        },
        body={"action": "list", "status": "ok", "data": {}, "command_id": "c1"},
    )
    await handler._handle_agent_server_push(wire)

    assert controller.list_kwargs is not None
    assert controller.list_kwargs["group_id"] == "g-from-wire"
    assert controller.list_kwargs["bot_id"] == "b-from-wire"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create", "update"])
@pytest.mark.parametrize("is_stream", [True, False])
async def test_cron_push_uses_original_request_login_session(action, is_stream) -> None:
    controller = _CapturingCronController()
    controller.user_id = "route-user"
    handler = _bare_handler(object(), controller)
    metadata = {"auth_session": "huawei-login-session"}
    if is_stream:
        handler._stream_metadata["req-1"] = metadata
    else:
        handler._non_stream_chat_messages["req-1"] = SimpleNamespace(metadata=metadata)
    data = {"_auth_session": "forged-tool-session"}
    if action == "update":
        data = {"job_id": "job-1", "patch": data}

    await handler._handle_cron_push_payload(
        payload={"action": action, "data": data},
        request_id="req-1",
        channel_id="web",
        session_id="chat-session",
        metadata={"auth_session": "forged-response-session"},
        user_id="route-user",
    )

    forwarded = controller.create_params if action == "create" else controller.update_patch
    assert forwarded["_auth_session"] == "huawei-login-session"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create", "update"])
async def test_cron_push_without_request_login_rejects_supplied_session(action) -> None:
    controller = _CapturingCronController()
    handler = _bare_handler(object(), controller)
    data = {"_auth_session": "forged-tool-session"}
    if action == "update":
        data = {"job_id": "job-1", "patch": data}

    await handler._handle_cron_push_payload(
        payload={"action": action, "data": data},
        request_id="req-1",
        channel_id="web",
        session_id="chat-session",
        metadata={"auth_session": "forged-response-session"},
    )

    forwarded = controller.create_params if action == "create" else controller.update_patch
    assert "_auth_session" not in forwarded


@pytest.mark.asyncio
async def test_dialogue_cron_push_persists_free_model_account_binding(tmp_path, monkeypatch) -> None:
    from agent_gateway.auth import model_catalog as _model_catalog
    from agent_gateway.auth.model_catalog import LoginModel
    from agent_gateway.cron.controller import CronController
    from agent_gateway.cron.store import CronJobStore

    monkeypatch.setattr("agent_gateway.common.config.get_model_config", lambda *a, **k: None)
    monkeypatch.setattr("agent_gateway.common.config.get_model_names", lambda: [])
    monkeypatch.setattr(
        _model_catalog,
        "get_models",
        lambda *a, **k: [LoginModel(model_name="GLM-5.2", display_name="GLM-5.2")],
    )

    def live_session(session_id, allow_refresh=True):
        assert session_id == "huawei-login-session"
        return SimpleNamespace(user_id="huawei-openid")

    credential_ref = "0123456789abcdef0123456789abcdef"

    def credential_ref_for_user(user_id):
        assert user_id == "huawei-openid"
        return credential_ref

    monkeypatch.setattr("agent_gateway.auth.service.live_session", live_session)
    monkeypatch.setattr(
        "agent_gateway.auth.login_credentials.credential_ref_for_user",
        credential_ref_for_user,
    )
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    controller = CronController(
        store=store,
        scheduler=SimpleNamespace(
            reload=AsyncMock(), project_execution_allowed=AsyncMock(return_value=True)
        ),
    )
    handler = _bare_handler(_agentos_client_type()(), controller)
    handler._stream_metadata["req-1"] = {"auth_session": "huawei-login-session"}

    await handler._handle_cron_push_payload(
        payload={
            "action": "create",
            "data": {
                "name": "reminder",
                "cron_expr": "0 0 12 * * ? *",
                "timezone": "Asia/Shanghai",
                "description": "rest",
                "targets": "web",
                "model_name": "GLM-5.2",
            },
        },
        request_id="req-1",
        channel_id="web",
        session_id="chat-session",
        metadata=None,
        user_id="route-user",
    )

    jobs = await store.list_jobs()
    assert len(jobs) == 1
    assert jobs[0].model_name == "GLM-5.2"
    assert jobs[0].user_id == "route-user"
    assert jobs[0].credential_ref == credential_ref


@pytest.mark.asyncio
async def test_cron_push_run_now_acks_run_id_back_to_agent() -> None:
    """Gateway 处理 run_now 后把 run_id 经 E2A（cron.run_now.ack）回传 AgentServer。"""
    controller = _RunNowCronController()
    controller.user_id = "user-a"
    client = _CapturingAgentClient()
    handler = _bare_handler(client, controller)

    await handler._handle_cron_push_payload(
        payload={"action": "run_now", "data": {"job_id": "job-1"}},
        request_id="req-run-1",
        channel_id="web",
        session_id="sess-1",
        metadata=None,
    )

    assert controller.run_calls == 1
    assert len(client.envs) == 1
    env = client.envs[0]
    assert env.method == "cron.run_now.ack"
    assert env.params["ack_request_id"] == "req-run-1"
    assert env.params["job_id"] == "job-1"
    assert env.params["run_id"] == "job-1:1710000000"


@pytest.mark.asyncio
async def test_cron_push_run_now_ack_keeps_agentos_user_route() -> None:
    controller = _RunNowCronController()
    controller.user_id = "user-a"
    client = _CapturingAgentClient()
    handler = _bare_handler(client, controller)

    await handler._handle_cron_push_payload(
        payload={"action": "run_now", "data": {"job_id": "job-1"}},
        request_id="req-run-1",
        channel_id="web",
        session_id="sess-1",
        metadata=None,
        user_id="user-a",
    )

    assert client.envs[0].user_id == "user-a"


@pytest.mark.asyncio
async def test_agentos_cron_push_rejects_other_users_job() -> None:
    controller = _CapturingCronController()
    controller.user_id = "user-b"
    handler = _bare_handler(_agentos_client_type()(), controller)

    await handler._handle_cron_push_payload(
        payload={
            "action": "update",
            "data": {"job_id": "job-b", "patch": {"name": "bad"}},
        },
        request_id="req-a",
        channel_id="web",
        session_id="sess-a",
        metadata=None,
        user_id="user-a",
    )

    assert controller.update_patch is None


@pytest.mark.asyncio
async def test_late_cron_push_keeps_authenticated_owner_after_stream_cleanup() -> None:
    """A delayed server-push must not create an invisible ownerless job."""
    controller = _CapturingCronController()
    handler = _bare_handler(_agentos_client_type()(), controller)

    wire = _cron_push_wire(
        request_id="req-late",
        metadata={"_jiuwenswarm_cron_owner_user_id": "user-a"},
        body={"action": "create", "status": "ok", "data": {"name": "job"}},
    )
    await handler._handle_agent_server_push(wire)

    assert controller.create_params is not None
    assert controller.create_params["user_id"] == "user-a"
    assert controller.create_params["_agentos_project_binding_verified"] is True


@pytest.mark.asyncio
async def test_cron_command_id_survives_wire_projection_for_gateway_ack() -> None:
    controller = _CapturingCronController()
    handler = _bare_handler(_agentos_client_type()(), controller)
    acknowledgements: list[tuple[str, object]] = []

    async def _ack(
        *, command_id: str, data: object, user_id=None, session_id=None, **_kwargs
    ) -> None:
        acknowledgements.append((command_id, data))

    handler._push_cron_command_ack = _ack
    wire = _cron_push_wire(
        request_id="req-list",
        metadata={"_jiuwenswarm_cron_owner_user_id": "user-a"},
        body={"command_id": "cmd-1", "action": "list", "status": "ok", "data": {}},
    )

    async def _list_jobs(**kwargs) -> list[dict]:
        assert kwargs.get("user_id") == "user-a"
        return []

    controller.list_jobs = _list_jobs
    await handler._handle_agent_server_push(wire)

    assert acknowledgements == [("cmd-1", [])]


def test_message_handler_registers_push_callback_for_agentos_router() -> None:
    """AgentOSRouterClient is not a local WS client but supports server-push."""
    client = _PushCapableAgentOSClient()
    handler = object.__new__(MessageHandler)
    handler.agent_client = client

    handler._register_agent_server_push_handler()

    assert client.push_handler == handler._handle_agent_server_push


@pytest.mark.asyncio
async def test_cron_push_rejects_followup_in_persisted_execution_session(
    session_metadata_provider,
) -> None:
    controller = _CapturingCronController()
    handler = _bare_handler(object(), controller)
    handler._push_cron_command_ack = AsyncMock()
    handler._stream_sessions["followup"] = "web_cron_execution"
    session_metadata_provider.return_value = {"cron_id": "parent-job"}

    await handler._handle_cron_push_payload(
        payload={"action": "create", "command_id": "command", "data": {"name": "nested"}},
        request_id="followup",
        channel_id="web",
        session_id="different-session",
        metadata=None,
        user_id="user",
    )

    session_metadata_provider.assert_awaited_once_with(
        "web_cron_execution", enable_writeback=False, user_id="user", metadata=None,
    )
    assert controller.create_params is None
    assert "unavailable" in handler._push_cron_command_ack.call_args.kwargs["data"]["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_route_keys", [("group_id", "bot_id"), ("group_id",), ("bot_id",), ()])
@pytest.mark.parametrize("is_cron_session", [False, True])
async def test_enterprise_cron_create_routes_session_metadata(
    tmp_path, monkeypatch: pytest.MonkeyPatch, chat_route_keys: tuple[str, ...], is_cron_session: bool,
) -> None:
    from e2a.message import ReqMethod
    from e2a.provider_domains import PROVIDER_DOMAIN_SESSION_METADATA

    from agent_gateway.cron.controller import CronController
    from agent_gateway.cron.store import CronJobStore
    from agent_gateway.extensions.runtime_management_extension.invoke_ids import (
        apply_invoke_ids_to_envelope,
    )
    from agent_gateway.routing import session_metadata_remote
    from agent_gateway.extensions.runtime_management_extension.runtime_routed_client import (
        identity_from_envelope,
    )

    session_id = "web_session"
    session_route = ("group-1", "bot-1", "user-1")
    group_id, bot_id, user_id = session_route
    expected_metadata = {"cron_id": "parent-job"} if is_cron_session else {}

    async def read_session_metadata(envelope):
        apply_invoke_ids_to_envelope(envelope)
        sid, gid, bid, _, uid = identity_from_envelope(envelope)
        assert sid == session_id
        assert (gid, bid, uid) == session_route
        assert envelope.method == ReqMethod.SESSION_GET_METADATA.value
        assert envelope.params["enable_writeback"] is False
        return SimpleNamespace(ok=True, payload=expected_metadata)

    read = AsyncMock(side_effect=read_session_metadata)
    client = SimpleNamespace(send_request=read)
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    scheduler = SimpleNamespace(
        reload=AsyncMock(),
        project_execution_allowed=AsyncMock(return_value=True),
    )
    handler = _bare_handler(client, CronController(store=store, scheduler=scheduler))
    handler._push_cron_command_ack = AsyncMock()
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        "agent_gateway.cron.enterprise_model.resolve_enterprise_cron_model",
        AsyncMock(return_value="test-model"),
    )
    monkeypatch.setattr(session_metadata_remote, "_agent_client", client)
    provider = session_metadata_remote.SessionMetadataRemoteProvider()
    monkeypatch.setattr(
        "agent_gateway.common.external_providers.provider",
        lambda domain: {PROVIDER_DOMAIN_SESSION_METADATA: provider}[domain],
    )

    params = {
        "name": "Test schedule",
        "description": "Local test reminder",
        "cron_expr": "0 0 9 * * ? *",
        "targets": "web",
    }
    params.update(group_id="tool-group", bot_id="tool-bot", user_id="tool-user")
    tenant = {"group_id": group_id, "bot_id": bot_id}
    if chat_route_keys:
        handler._stream_metadata["req-create"] = {
            "user_id": user_id,
            "routing": {key: tenant[key] for key in chat_route_keys},
        }
    push_route = {key: value for key, value in tenant.items() if key not in chat_route_keys}
    if len(chat_route_keys) == len(tenant):
        push_route = {"group_id": "stale-group", "bot_id": "stale-bot"}

    wire = _cron_push_wire(
        request_id="req-create",
        session_id=session_id,
        body={"action": "create", "data": params, "command_id": "cmd-create"},
        metadata={
            "_jiuwenswarm_cron_owner_user_id": user_id,
            **{f"_jiuwenswarm_cron_owner_{key}": f" {value} " for key, value in push_route.items()},
        },
    )
    await handler._handle_agent_server_push(wire)

    read.assert_awaited_once()
    ack = handler._push_cron_command_ack.call_args.kwargs
    assert (ack["group_id"], ack["bot_id"], ack["user_id"]) == session_route
    result = ack["data"]
    if is_cron_session:
        assert result == {"error": "Cron commands are unavailable in cron execution sessions"}
        assert await store.list_jobs() == []
    else:
        assert "error" not in result
        job = await store.get_job(result["id"])
        assert job is not None
        assert (job.group_id, job.bot_id, job.user_id) == session_route


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chat_route", "owner_route", "owner_user", "expected_ack_route"),
    [
        ({}, {}, "user-1", (None, None, "user-1")),
        (
            {"group_id": "group-1"},
            {"group_id": "stale-group", "bot_id": "stale-bot"},
            "user-1",
            ("group-1", None, "user-1"),
        ),
        ({"group_id": "group-1", "bot_id": "bot-1"}, {}, None, ("group-1", "bot-1", None)),
    ],
)
async def test_enterprise_cron_create_requires_complete_trusted_identity(
    monkeypatch, chat_route, owner_route, owner_user, expected_ack_route,
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    controller = _CapturingCronController()
    handler = _bare_handler(object(), controller)
    handler._stream_metadata["req-create"] = {"routing": chat_route}
    handler._push_cron_command_ack = AsyncMock()

    await handler._handle_cron_push_payload(
        payload={
            "action": "create",
            "command_id": "cmd-create",
            "data": {"group_id": "tool-group", "bot_id": "tool-bot", "user_id": "tool-user"},
        },
        request_id="req-create",
        channel_id="web",
        session_id=None,
        metadata=None,
        user_id=owner_user,
        owner_routing=owner_route,
    )

    assert controller.create_params is None
    ack = handler._push_cron_command_ack.call_args.kwargs
    assert (ack["group_id"], ack["bot_id"], ack["user_id"]) == expected_ack_route
    assert ack["data"] == {"error": "enterprise cron requires group_id, bot_id and user_id"}
