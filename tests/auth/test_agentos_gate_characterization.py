# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentOS 场景的特征测试：按固定输入矩阵调用真实的 ``authenticate_http``。

先在改动前跑通，证明期望值就是既有行为；M1 把逻辑接到统一门禁后面之后，
同一组测试必须继续通过。用例来自 ``tests/auth/unification_cases.py``。
"""

from __future__ import annotations

import asyncio

import pytest

from agent_gateway.extensions.auth.credential_authenticator import AuthResult
from tests.auth import unification_cases as cases
from tests.unit_tests.extensions.test_agentos_router import FakeAdxControlClient, _router_client

REMOTE = "client.example:1000"


class _FakeIam:
    """按用例指定的应答返回结果的 IAM 替身；记录收到的上下文。"""

    def __init__(self, response: str) -> None:
        self.response = response
        self.contexts: list = []

    async def authenticate(self, context) -> AuthResult:
        self.contexts.append(context)
        response = self.response
        if response == cases.IAM_TIMEOUT:
            raise asyncio.TimeoutError("iam timeout")
        if response in cases.IAM_FAILURES:
            error, code = cases.IAM_FAILURES[response]
            return AuthResult(success=False, error=error, extensions={"error_code": code})
        username = None if response == cases.IAM_NO_USERNAME else cases.USERNAME
        user_id = "" if response == cases.IAM_EMPTY_USER_ID else cases.IAM_USER_ID
        return AuthResult(
            success=True,
            user_id=user_id,
            extensions={"username": username, "role": "user", "auth_method": "token"},
        )


async def _authenticate(case: cases.AgentOsCase, iam, *, path=None, headers=None):
    client = _router_client(FakeAdxControlClient(), auth_client=iam)
    try:
        return await client.authenticate_http(
            path=case.path if path is None else path,
            headers=case.headers if headers is None else headers,
            remote=REMOTE,
            channel=case.channel,
            allow_query_token=case.allow_query_token,
        )
    finally:
        await client.shutdown()


def _assert_matches(result: AuthResult, expected: cases.ExpectedResult) -> None:
    assert result.success is expected.success
    assert result.user_id == expected.user_id
    assert result.error == expected.error
    legacy_extensions = {k: v for k, v in result.extensions.items() if k != "identity_source"}
    assert legacy_extensions == expected.extension_view()


@pytest.mark.parametrize(
    "case",
    cases.AGENTOS_CASES + cases.AGENTOS_IAM_CASES,
    ids=cases.case_id,
)
@pytest.mark.asyncio
async def test_authenticate_http_matches_the_recorded_behaviour(case: cases.AgentOsCase) -> None:
    """鉴权开关 × 渠道 × 声明形态 × IAM 应答，结果与记录的既有行为逐字段相同"""
    iam = _FakeIam(case.iam) if case.auth_on else None
    expected = cases.agentos_expected(case)
    if expected.raises is not None:
        exc_type = {"TimeoutError": asyncio.TimeoutError}[expected.raises[0]]
        with pytest.raises(exc_type, match=expected.raises[1]):
            await _authenticate(case, iam)
        return
    result = await _authenticate(case, iam)
    _assert_matches(result, expected)


@pytest.mark.parametrize("case", cases.AGENTOS_TOKEN_CASES, ids=cases.case_id)
@pytest.mark.asyncio
async def test_token_source_follows_allow_query_token(case: cases.AgentOsCase) -> None:
    """query 里的 token 只在允许时提取；下载地址要先截掉 query"""
    iam = _FakeIam(cases.IAM_VALID)
    await _authenticate(case, iam)
    expected_token = cases.TOKEN if case.allow_query_token else ""
    assert iam.contexts[0].credentials == {"token": expected_token}


@pytest.mark.parametrize(
    "path, headers, expected_token",
    [
        ("/ws?token=q", {}, "q"),
        ("/ws", {"Authorization": "Bearer h"}, "h"),
        ("/ws?token=q", {"Authorization": "Bearer h"}, "q"),
        ("/ws", {"X-Token": "x"}, "x"),
        ("/ws", {}, ""),
    ],
)
@pytest.mark.asyncio
async def test_credential_extraction_order_is_unchanged(path, headers, expected_token) -> None:
    """凭据顺序仍是 ?token= → Authorization: Bearer → X-Token"""
    case = cases.AgentOsCase(auth_on=True, channel="web")
    iam = _FakeIam(cases.IAM_VALID)
    await _authenticate(case, iam, path=path, headers=headers)
    assert iam.contexts[0].credentials == {"token": expected_token}


@pytest.mark.asyncio
async def test_context_handed_to_the_verifier_is_unchanged() -> None:
    """IAM 收到的上下文与归一前相同：渠道、凭据、头、来源地址"""
    case = cases.AgentOsCase(auth_on=True, channel="tui", declared="header_alice")
    iam = _FakeIam(cases.IAM_VALID)
    await _authenticate(case, iam)
    context = iam.contexts[0]
    assert context.channel_type == "tui"
    assert context.credentials == {"token": cases.TOKEN}
    assert context.headers == case.headers
    assert context.remote_addr == REMOTE
