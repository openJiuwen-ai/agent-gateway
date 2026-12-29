# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""无 {session_id} 占位符的 team.* 南向组装：信封亲和号不回填进 REST query/body。

前端团队面板的删除/停止/建团/模板/绑定等请求携带当前 UI 亲和会话号（信封顶层
session_id）；该值可能指向已删除的共享会话。AgentServer 团队控制面的会话存活
guard 不认信封亲和号，但网关若把信封号回填进 params，会被当成显式业务
session_id 触发误拦（#B_20261222 网页停止/删除团队失败）。
"""

from __future__ import annotations

import pytest
from e2a.models import E2AEnvelope

from agent_gateway.southbound.data import rest_map
from agent_gateway.southbound.data.rest_map import assemble_rest_request


_TEAM_NO_SESSION_PLACEHOLDER_CASES = [
    ("team.delete", "DELETE", "/teams/team-a"),
    ("team.create", "POST", "/teams"),
    ("team.get", "GET", "/teams/current"),
    ("team.stop", "POST", "/teams/actions/stop"),
    ("team.quota.get", "GET", "/teams/quota"),
    ("team.member.join", "POST", "/teams/members/join"),
    ("team.member.leave", "POST", "/teams/members/leave"),
    ("team.members.list", "GET", "/teams/members"),
    ("team.templates.list", "GET", "/teams/templates"),
    ("team.bindings.list", "GET", "/teams/bindings"),
    ("team.binding.create", "POST", "/teams/bindings"),
    ("team.binding.generate", "POST", "/teams/bindings/actions/generate"),
    ("team.mq.publish", "POST", "/teams/mq/publish"),
]


@pytest.fixture(autouse=True)
def _enterprise_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    """team.create 等 7 个团队控制面方法只在企业版注册路由，这里统一按企业版覆盖全部团队路由。"""
    monkeypatch.setattr(rest_map, "is_enterprise", lambda: True)


@pytest.mark.parametrize(
    ("method", "verb", "path"),
    _TEAM_NO_SESSION_PLACEHOLDER_CASES,
)
def test_team_route_without_session_placeholder_ignores_envelope_affinity_session(
    method: str, verb: str, path: str
) -> None:
    """无 {session_id} 占位符的 team.* 路由：信封亲和号不落入 query/body；头仍透传。"""
    params: dict[str, object] = {"user_id": "demo-user", "group_id": "demo-group"}
    if method == "team.delete":
        params["team_name"] = "team-a"
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method=method,
            session_id="shared_user_demo",
            params=params,
        ),
        base_url="http://agentserver.test:8766",
    )
    assert sent.verb == verb
    assert sent.url == "http://agentserver.test:8766/api/v1" + path
    if sent.json_body is not None:
        assert "session_id" not in sent.json_body
    if sent.query is not None:
        assert "session_id" not in sent.query
    # 与目录态 team.list（连头一起剥）不同：管理面保留 X-Session-Id 头，
    # AgentServer 侧信封 session_id 仍供日志与内部路由使用。
    assert sent.headers.get("X-Session-Id") == "shared_user_demo"


def test_team_members_list_keeps_explicit_business_session_id() -> None:
    """params 显式业务 session_id 是合法查询参数，必须原样保留。"""
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="team.members.list",
            session_id="shared_user_demo",
            params={"session_id": "web_abc"},
        ),
        base_url="http://agentserver.test:8766",
    )
    assert sent.verb == "GET"
    assert sent.url == "http://agentserver.test:8766/api/v1/teams/members"
    assert sent.query is not None
    assert sent.query.get("session_id") == "web_abc"


def test_team_no_session_placeholder_routes_assemble_without_envelope_session() -> None:
    """上述 team.* 路由都不含 {session_id} 占位符：无信封号也能组装。"""
    base_params: dict[str, object] = {"team_name": "team-a"}
    for method, _, _ in _TEAM_NO_SESSION_PLACEHOLDER_CASES:
        sent = assemble_rest_request(
            E2AEnvelope(
                request_id="req-guard",
                channel="web",
                method=method,
                params=dict(base_params),
            ),
            base_url="http://agentserver.test:8766",
        )
        # 组装成功（占位符可满足或无占位符）即说明路由形态未被破坏。
        assert sent.url.startswith("http://agentserver.test:8766/api/v1/")


def test_non_team_route_still_fills_envelope_session_id() -> None:
    """豁免仅限无 {session_id} 占位符的 team.* 路由；非 team 路由仍正常回填。"""
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="project.create",
            session_id="shared_user_demo",
            params={"name": "demo"},
        ),
        base_url="http://agentserver.test:8766",
    )
    assert sent.verb == "POST"
    assert sent.url == "http://agentserver.test:8766/api/v1/projects"
    assert sent.json_body is not None
    assert sent.json_body.get("session_id") == "shared_user_demo"
