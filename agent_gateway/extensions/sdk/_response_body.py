# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared artifact download, bounded body reading, and verification helpers for source SPIs."""

from __future__ import annotations

import hashlib
import io
import zipfile
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx


async def read_response_body_capped(
    response: httpx.Response,
    max_bytes: int,
    error_type: Callable[[str, str], Exception],
) -> bytes:
    """Read a response while preserving the caller's download error contract."""
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            declared = -1
        if declared > max_bytes:
            raise error_type("content_too_large", "下载内容超过来源允许的最大大小")

    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise error_type("content_too_large", "下载内容超过来源允许的最大大小")
        chunks.append(chunk)
    return b"".join(chunks)


async def download_source_artifact(
    *,
    descriptor: Any,
    policy: Any,
    allow_insecure_http: bool,
    verify_ssl: bool,
    error_type: Callable[[str, str], Exception],
) -> bytes:
    """Download and validate a ZIP artifact while preserving each SPI's error contract."""
    download_url = str(descriptor.download_url or "").strip()
    parsed = urlparse(download_url)
    allowed_schemes = {"https", "http"} if allow_insecure_http else {"https"}
    if parsed.scheme not in allowed_schemes or not parsed.hostname:
        raise error_type(
            "invalid_download_url",
            (
                "下载 URL 必须是 HTTPS 地址"
                if not allow_insecure_http
                else "下载 URL 必须是 HTTP 或 HTTPS 地址"
            ),
        )
    if parsed.username or parsed.password:
        raise error_type(
            "invalid_download_url",
            "下载 URL 不能包含用户信息",
        )

    timeout = max(
        30.0,
        policy.timeout_seconds or type(policy).timeout_seconds,
    )
    try:
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, verify=verify_ssl
        ) as client, client.stream("GET", download_url) as resp:
            if resp.is_redirect:
                raise error_type(
                    "redirect_forbidden",
                    "下载不支持自动跳转，请提供最终制品地址",
                )
            resp.raise_for_status()
            body = await read_response_body_capped(resp, policy.max_bytes, error_type)
    except httpx.HTTPError as exc:
        raise error_type(
            "network_error",
            f"下载网络失败: {exc}",
        ) from exc

    if not body:
        raise error_type("empty_content", "下载内容为空")
    if len(body) < 4 or not body.startswith(b"PK"):
        raise error_type("not_zip", "下载内容不是 ZIP 文件")

    expected_sha256 = str(descriptor.content_sha256 or "").strip().lower()
    if expected_sha256 and hashlib.sha256(body).hexdigest().lower() != expected_sha256:
        raise error_type(
            "checksum_mismatch",
            "下载文件校验失败（SHA256 不匹配）",
        )

    try:
        with zipfile.ZipFile(io.BytesIO(body), "r") as zf:
            if zf.testzip() is not None:
                raise error_type("zip_corrupt", "下载 ZIP 文件已损坏")
    except zipfile.BadZipFile as exc:
        raise error_type(
            "invalid_zip",
            "下载内容不是有效 ZIP 文件",
        ) from exc
    return body


def reject_unexpected_artifact_signature(
    *,
    descriptor: Any,
    source_id: str,
    source_kind: str,
    error_type: Callable[[str, str], Exception],
) -> None:
    """Skip unsigned artifacts or reject signed ones when no default verifier exists."""
    signature = str(descriptor.signature or "").strip()
    if not signature:
        return None

    raise error_type(
        "artifact_signature_unsupported",
        (
            f"{source_kind} source {source_id} received a signed artifact but "
            "the generic verify_artifact default has no signing contract; "
            "override verify_artifact on the Provider"
        ),
    )
