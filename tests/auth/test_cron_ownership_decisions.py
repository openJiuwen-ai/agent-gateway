# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""测试 M4 Web cron 归属检查的决策化。

六个处理函数的对外行为由 ``tests/unit_tests/gateway/test_app_web_handlers.py`` 回归；
这里看 ``CronOwnershipChecker`` 的结论本身。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_gateway.channel_manager.web.cron_access import (
    OWNED_OPERATION,
    CronOwnershipChecker,
    owned_job_or_none,
    ownership_request,
)
from agent_gateway.extensions.auth.authorization import Outcome


class _Controller:
    """记录 get_job 收到的筛选参数的控制器替身。"""

    def __init__(self, job) -> None:
        self._job = job
        self.calls: list[tuple[str, dict]] = []

    async def get_job(self, job_id, **kwargs):
        self.calls.append((job_id, kwargs))
        return self._job


def _request(job_id="j1", *, owner="alice", tenant=None, project_id=...):
    return ownership_request(
        job_id=job_id,
        operation=OWNED_OPERATION,
        owner=owner,
        tenant_ids=tenant or {"user_id": "alice", "group_id": "g1", "bot_id": "b1"},
        project_id=None if project_id is ... else project_id,
    )


class TestDecisions:

    @pytest.mark.asyncio
    async def test_owner_gets_the_job(self):
        """本人的任务：放行，payload 是任务记录"""
        job = {"job_id": "j1", "user_id": "alice"}
        decision = await CronOwnershipChecker(_Controller(job)).evaluate(_request())
        assert decision.outcome is Outcome.ALLOW
        assert decision.reason == "owned"
        assert decision.payload is job
        assert owned_job_or_none(decision) is job

    @pytest.mark.asyncio
    async def test_other_users_job_is_denied(self):
        """别人的任务：拒绝，对外与不存在相同"""
        controller = _Controller({"job_id": "j1", "user_id": "bob"})
        decision = await CronOwnershipChecker(controller).evaluate(_request())
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "not_owned"
        assert owned_job_or_none(decision) is None

    @pytest.mark.asyncio
    async def test_missing_job_is_denied(self):
        """控制器没找到任务：拒绝"""
        decision = await CronOwnershipChecker(_Controller(None)).evaluate(_request())
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "not_found"
        assert owned_job_or_none(decision) is None

    @pytest.mark.parametrize("owner", ["", "  "], ids=["empty", "blank"])
    @pytest.mark.asyncio
    async def test_anonymous_connection_skips_the_owner_check(self, owner):
        """没登录时用户为空，不核对任务上的用户，与个人版旧数据一致"""
        job = {"job_id": "j1", "user_id": "bob"}
        decision = await CronOwnershipChecker(_Controller(job)).evaluate(_request(owner=owner))
        assert decision.outcome is Outcome.ALLOW
        assert decision.payload is job

    @pytest.mark.asyncio
    async def test_object_job_records_are_supported(self):
        """任务记录是对象而不是字典时同样核对"""
        job = SimpleNamespace(job_id="j1", user_id="bob")
        decision = await CronOwnershipChecker(_Controller(job)).evaluate(_request())
        assert decision.outcome is Outcome.DENY
        assert decision.reason == "not_owned"

    def test_checker_satisfies_the_protocol(self):
        checker = CronOwnershipChecker(_Controller(None))
        assert checker.name == "web.cron_ownership"
        assert callable(checker.evaluate)


class TestControllerQuery:

    @pytest.mark.parametrize(
        "project_id, expected",
        [(..., None), ("", ""), ("p1", "p1")],
        ids=["absent", "explicit_empty", "real"],
    )
    @pytest.mark.asyncio
    async def test_project_filter_follows_presence(self, project_id, expected):
        """请求里写了 project_id（含空串）才按它核对；没写传 None"""
        controller = _Controller({"job_id": "j1", "user_id": "alice"})
        await CronOwnershipChecker(controller).evaluate(_request(project_id=project_id))
        assert controller.calls == [(
            "j1",
            {
                "project_id": expected,
                "user_id": "alice",
                "group_id": "g1",
                "bot_id": "b1",
            },
        )]

    @pytest.mark.asyncio
    async def test_tenant_ids_reach_the_controller(self):
        """用户、群、机器人三个身份原样传给控制器；缺的给空串"""
        controller = _Controller({"job_id": "j1", "user_id": "alice"})
        await CronOwnershipChecker(controller).evaluate(
            _request(tenant={"user_id": "alice", "group_id": "", "bot_id": "b9"})
        )
        assert controller.calls[0][1] == {
            "project_id": None, "user_id": "alice", "group_id": "", "bot_id": "b9",
        }

    @pytest.mark.asyncio
    async def test_no_caching_between_checks(self):
        """每次检查都查一次控制器"""
        controller = _Controller({"job_id": "j1", "user_id": "alice"})
        checker = CronOwnershipChecker(controller)
        await checker.evaluate(_request())
        await checker.evaluate(_request())
        assert len(controller.calls) == 2


class TestRequest:

    def test_request_shape(self):
        """操作、资源、作用域与主体"""
        request = _request(job_id="j9", project_id="p1")
        assert request.operation == "cron.job.owned"
        assert request.resource == ("cron_job", "j9")
        assert request.scope == {
            "user_id": "alice", "group_id": "g1", "bot_id": "b1", "project_id": "p1",
        }
        assert request.principal.user_id == "alice"
        assert request.principal.scope == {"group_id": "g1", "bot_id": "b1"}
        assert request.principal.identity_source.value == "upstream-declared"

    def test_anonymous_principal_has_no_identity(self):
        """没登录时主体没有身份"""
        request = _request(owner="")
        assert request.principal.user_id is None
        assert request.principal.identity_source is None
