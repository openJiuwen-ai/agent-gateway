# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""固定对照输入集（一期实现计划 §8.4）。

各里程碑的特征测试都从这里取用例：先在改动前按矩阵写好测试并跑通，再改代码，
同一组测试必须继续通过。这里只放输入和期望，不放被测代码的引用。
"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Mapping

IAM_USER_ID = "d8e63255-9dfd-4aa0-8b59-2b9096442154"
USERNAME = "alice"
TOKEN = "t"

# ---------------------------------------------------------------- AgentOS ----

AGENTOS_CHANNELS = ("web", "tui", "file-api", "web-proxy")

#: 声明身份的八种形态：名称 -> (path, headers)
AGENTOS_DECLARED: dict[str, tuple[str, dict[str, str]]] = {
    "none": ("/ws?token=t", {}),
    "query_alice": ("/ws?token=t&user_id=alice", {}),
    "header_alice": ("/ws?token=t", {"X-User-Id": "alice"}),
    "both_alice": ("/ws?token=t&user_id=alice", {"X-User-Id": "alice"}),
    "query_uuid": (f"/ws?token=t&user_id={IAM_USER_ID}", {}),
    "header_bob": ("/ws?token=t", {"X-User-Id": "bob"}),
    "query_repeated": ("/ws?token=t&user_id=bob&user_id=alice", {}),
    "header_repeated": ("/ws?token=t", {"X-User-Id": "alice", "x-user-id": "bob"}),
}

#: 每种形态里 query 与头各自声明的值；"repeated" 表示同一来源出现两个值
_DECLARED_VALUES: dict[str, tuple[str, str]] = {
    "none": ("", ""),
    "query_alice": ("alice", ""),
    "header_alice": ("", "alice"),
    "both_alice": ("alice", "alice"),
    "query_uuid": (IAM_USER_ID, ""),
    "header_bob": ("", "bob"),
    "query_repeated": ("repeated", ""),
    "header_repeated": ("", "repeated"),
}

#: IAM 的几种应答
IAM_VALID = "valid"
IAM_NO_USERNAME = "no_username"
IAM_EMPTY_USER_ID = "empty_user_id"
IAM_INVALID_TOKEN = "invalid_token"
IAM_FORBIDDEN = "forbidden"
IAM_TIMEOUT = "timeout"

IAM_FAILURES: dict[str, tuple[str, str]] = {
    IAM_INVALID_TOKEN: ("Token 无效或已过期", "INVALID_TOKEN"),
    IAM_FORBIDDEN: ("无权访问登录服务", "IAM_FORBIDDEN"),
}


@dataclass(frozen=True)
class AgentOsCase:
    """一条 AgentOS 对照输入。"""

    auth_on: bool
    channel: str
    declared: str = "none"
    iam: str = IAM_VALID
    allow_query_token: bool = True

    @property
    def path(self) -> str:
        return AGENTOS_DECLARED[self.declared][0]

    @property
    def headers(self) -> dict[str, str]:
        return dict(AGENTOS_DECLARED[self.declared][1])


@dataclass(frozen=True)
class ExpectedResult:
    """期望的既有 ``AuthResult``。``raises`` 不为空时表示异常原样向上抛。"""

    success: bool
    user_id: str = ""
    error: str = ""
    extensions: Mapping[str, Any] = field(default_factory=dict)
    raises: tuple[str, str] | None = None

    def extension_view(self) -> dict[str, Any]:
        """归一后放行结果会多一个 ``identity_source`` 审计键；对照时忽略它。"""
        return {k: v for k, v in self.extensions.items() if k != "identity_source"}


def agentos_expected(case: AgentOsCase) -> ExpectedResult:
    """按既有规则给出期望值（``ManagedRouter.authenticate_http``，基线 ``c32fb2312``）。"""
    if case.iam == IAM_TIMEOUT:
        return ExpectedResult(success=False, raises=("TimeoutError", "iam timeout"))
    if not case.auth_on:
        # 鉴权关闭：X-User-Id 头回落，不看 query；Web 再用 ?user_id= 覆盖
        header_values = {k.lower(): str(v or "") for k, v in case.headers.items()}
        user_id = str(header_values.get("x-user-id", "") or "").strip()
        if case.channel == "web":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(case.path).query)
            query_user_id = str((query.get("user_id") or [""])[0] or "").strip()
            if query_user_id:
                user_id = query_user_id
        return ExpectedResult(success=True, user_id=user_id)
    if case.iam in IAM_FAILURES:
        error, code = IAM_FAILURES[case.iam]
        return ExpectedResult(
            success=False, error=error, extensions={"error_code": code}
        )
    # IAM 校验通过
    extensions: dict[str, Any] = {
        "username": None if case.iam == IAM_NO_USERNAME else USERNAME,
        "role": "user",
        "auth_method": "token",
    }
    declared_query, declared_header = _DECLARED_VALUES[case.declared]
    if case.channel in ("web", "tui"):
        # Web、TUI 做声明对账：每个来源至多一个值，且都须等于 token 的 username
        if "repeated" in (declared_query, declared_header):
            return ExpectedResult(
                success=False,
                error="user_id 声明不唯一",
                extensions={"error_code": "AMBIGUOUS_USER_ID"},
            )
        declared = {v for v in (declared_query, declared_header) if v}
        username = "" if case.iam == IAM_NO_USERNAME else USERNAME
        if not declared <= {username}:
            return ExpectedResult(
                success=False,
                error="user_id 与 token 不匹配",
                extensions={"error_code": "USER_MISMATCH"},
            )
        if case.channel == "web":
            extensions["connection_user_id"] = username if declared else ""
    if case.channel == "web" and case.iam == IAM_EMPTY_USER_ID:
        return ExpectedResult(success=False, error="authenticated user identity is missing")
    user_id = "" if case.iam == IAM_EMPTY_USER_ID else IAM_USER_ID
    return ExpectedResult(success=True, user_id=user_id, extensions=extensions)


AGENTOS_CASES: tuple[AgentOsCase, ...] = tuple(
    AgentOsCase(auth_on=auth_on, channel=channel, declared=declared)
    for auth_on in (True, False)
    for channel in AGENTOS_CHANNELS
    for declared in AGENTOS_DECLARED
)

AGENTOS_IAM_CASES: tuple[AgentOsCase, ...] = tuple(
    AgentOsCase(auth_on=True, channel=channel, declared=declared, iam=iam)
    for channel in AGENTOS_CHANNELS
    for declared in ("none", "query_alice", "header_bob")
    for iam in (IAM_NO_USERNAME, IAM_EMPTY_USER_ID, IAM_INVALID_TOKEN, IAM_FORBIDDEN, IAM_TIMEOUT)
)

AGENTOS_TOKEN_CASES: tuple[AgentOsCase, ...] = tuple(
    AgentOsCase(auth_on=True, channel="web", allow_query_token=allow)
    for allow in (True, False)
)


def case_id(case: AgentOsCase) -> str:
    parts = [f"auth={'on' if case.auth_on else 'off'}", case.channel, case.declared]
    if case.iam != IAM_VALID:
        parts.append(case.iam)
    if not case.allow_query_token:
        parts.append("no_query_token")
    return ",".join(parts)
