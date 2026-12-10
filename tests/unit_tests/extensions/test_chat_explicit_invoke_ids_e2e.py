# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""聊天 HTTP 入口到 Runtime 发送：显式 service_id / agent_id 必须参与派生。

只测 apply_invoke_ids 会漏掉独立 Gateway。这里从 ChatSendBody（POST
/chat/completions 的请求体）走到 Message→E2A，再走 RuntimeRoutedAgentClient
发给 Agent 之前的真实 prepare_envelope。
"""

from __future__ import annotations

import asyncio
import hashlib

import pytest
from e2a.message import Message, ReqMethod

from agent_gateway.channel_manager.web.web_http_routes import ChatSendBody, _body_dict
from agent_gateway.extensions.runtime_management_extension import (
    runtime_routed_client as runtime_client_module,
)
from agent_gateway.extensions.runtime_management_extension.runtime_routed_client import (
    RuntimeRoutedAgentClient,
)
from agent_gateway.message_handler.message_handler import MessageHandler
from agent_gateway.southbound.control.runtime import RouteResult


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


class _Route:
    async def route(self, **kwargs):
        return RouteResult(
            pod_sse_url="http://pod:8766/api/v1/sse",
            pod_id="pod-1",
            request_id=kwargs["request_id"],
        )

    async def touch(self, **kwargs):
        return True


class _Http:
    def __init__(self) -> None:
        self.envelopes = []

    async def send_request(self, envelope, *, base_url=None, timeout=None):
        self.envelopes.append(envelope)
        return type("_Response", (), {"ok": True, "payload": {}, "request_id": envelope.request_id})()


def _chat_message(body: dict) -> Message:
    parsed = _body_dict(ChatSendBody.model_validate(body))
    return Message(
        id=body["request_id"],
        type="req",
        channel_id="web",
        session_id=parsed["session_id"],
        params=parsed,
        timestamp=0.0,
        ok=True,
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        user_id="user",
        metadata={
            "user_id": "user",
            "routing": {"group_id": "grp", "bot_id": "bot", "user_id": "user"},
        },
    )


@pytest.fixture()
def client(monkeypatch):
    async def _authorize(_envelope):
        return ("grp", "bot", "user")

    monkeypatch.setattr(runtime_client_module, "authorize_agent", _authorize)
    route, http = _Route(), _Http()
    routed = RuntimeRoutedAgentClient(route_client=route, http_client=http)
    routed._connected = True
    return routed, http


def test_chat_completions_body_keeps_explicit_ids_in_params():
    params = _body_dict(ChatSendBody.model_validate({
        "session_id": "web_explicit",
        "query": "只回复 OK。",
        "enable_streaming": True,
        "service_id": "issue6696-18g-fcab7df8-service",
        "agent_id": "issue6696-18g-fcab7df8-agent",
    }))
    assert params["service_id"] == "issue6696-18g-fcab7df8-service"
    assert params["agent_id"] == "issue6696-18g-fcab7df8-agent"


def test_gateway_send_path_derives_explicit_ids_and_shared_workspace(client):
    routed, http = client
    explicit_msg = _chat_message({
        "request_id": "issue6696-18g-fcab7df8-explicit",
        "session_id": "web_explicit",
        "query": "只回复 OK。",
        "enable_streaming": True,
        "service_id": "issue6696-18g-fcab7df8-service",
        "agent_id": "issue6696-18g-fcab7df8-agent",
    })
    default_msg = _chat_message({
        "request_id": "issue6696-18g-fcab7df8-default",
        "session_id": "web_default",
        "query": "只回复 OK。",
        "enable_streaming": True,
    })
    explicit = MessageHandler.message_to_e2a(explicit_msg)
    default = MessageHandler.message_to_e2a(default_msg)
    assert not getattr(explicit, "service_id", None)
    assert not getattr(explicit, "agent_id", None)
    assert "service_id" in explicit.params
    assert "service_id" not in default.params

    asyncio.run(routed.send_request(explicit))
    asyncio.run(routed.send_request(default))

    assert explicit.service_id == _md5("issue6696-18g-fcab7df8-service")
    assert explicit.agent_id == _md5("issue6696-18g-fcab7df8-agent")
    assert default.service_id == _md5("grpbot")
    assert default.agent_id == _md5("grpbotuser")
    assert explicit.workspace_key == default.workspace_key == _md5("grpbotuser")
    assert http.envelopes[0].service_id == explicit.service_id
    assert http.envelopes[1].agent_id == default.agent_id
