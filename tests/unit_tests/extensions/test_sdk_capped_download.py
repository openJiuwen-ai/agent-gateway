# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import hashlib
import io
import zipfile
from dataclasses import replace
from functools import partial
from types import SimpleNamespace

import httpx
import pytest

from agent_gateway.extensions.sdk import connector_source, skill_source

_HTTPS_URL = "https://example.invalid/package.zip"
_HTTP_URL = "http://example.invalid/package.zip"


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks
        self.read_count = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read_count += 1
            yield chunk


def _zip_bytes(payload: str = "ok") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("package.txt", payload)
    return buffer.getvalue()


def _source_kit(kind: str, url: str = _HTTPS_URL):
    if kind == "skill":
        return (
            skill_source.ArtifactDescriptor("source", "package", "1", url),
            skill_source.SkillSourceProvider,
            skill_source.DownloadPolicy,
            skill_source.SkillDownloadError,
        )
    return (
        connector_source.ConnectorArtifactDescriptor("source", "package", "1", url),
        connector_source.ConnectorSourceProvider,
        connector_source.DownloadPolicy,
        connector_source.ConnectorDownloadError,
    )


@pytest.fixture(params=["skill", "connector"])
def source(request, monkeypatch):
    descriptor, provider, policy, error = _source_kit(request.param)

    async def download(stream, headers, limit, sha256=None, *, allow_insecure_http=False):
        transport = httpx.MockTransport(lambda _: httpx.Response(200, headers=headers, stream=stream))
        monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport))
        settings = SimpleNamespace(allow_insecure_http=allow_insecure_http, verify_ssl=True)
        return await provider.download_artifact(
            settings, replace(descriptor, content_sha256=sha256), policy(max_bytes=limit)
        )

    return download, error


@pytest.mark.asyncio
async def test_download_accepts_exact_size_limit(source):
    download, _ = source
    body = _zip_bytes()
    stream = _Chunks(body[:3], body[3:])
    assert await download(stream, {"content-length": str(len(body))}, len(body), hashlib.sha256(body).hexdigest()) == body


@pytest.mark.asyncio
async def test_download_rejects_declared_size_before_reading(source):
    download, error = source
    stream = _Chunks(b"unused")
    with pytest.raises(error) as exc_info:
        await download(stream, {"content-length": "11"}, 10)
    assert exc_info.value.code == "content_too_large"
    assert stream.read_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, {"content-length": "unknown"}, {"content-length": "1"}])
async def test_download_stops_when_stream_exceeds_limit(source, headers):
    download, error = source
    stream = _Chunks(b"ab", b"c", b"must not be read")
    with pytest.raises(error) as exc_info:
        await download(stream, headers, 2)
    assert exc_info.value.code == "content_too_large"
    assert stream.read_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["skill", "connector"])
async def test_download_rejects_http_when_insecure_disabled(kind):
    descriptor, provider, policy, error = _source_kit(kind, _HTTP_URL)
    settings = SimpleNamespace(allow_insecure_http=False, verify_ssl=True)
    with pytest.raises(error) as exc_info:
        await provider.download_artifact(settings, descriptor, policy())
    assert exc_info.value.code == "invalid_download_url"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["skill", "connector"])
@pytest.mark.parametrize("url", [_HTTP_URL, _HTTPS_URL])
async def test_download_allows_http_when_insecure_enabled(kind, url, monkeypatch):
    descriptor, provider, policy, _ = _source_kit(kind, url)
    body = _zip_bytes()
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            headers={"content-length": str(len(body))},
            stream=_Chunks(body),
        )
    )
    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport))
    settings = SimpleNamespace(allow_insecure_http=True, verify_ssl=True)
    assert await provider.download_artifact(settings, descriptor, policy(max_bytes=len(body))) == body
