# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import hashlib
import io
import zipfile
import zlib
from dataclasses import replace
from functools import partial
from types import SimpleNamespace

import httpx
import pytest

from agent_gateway.extensions.sdk import connector_source, skill_source
from agent_gateway.extensions.sdk.base import _ArtifactSourceProviderBase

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
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        info = zipfile.ZipInfo("package.txt", date_time=(2026, 1, 1, 0, 0, 0))
        archive.writestr(info, payload)
    return buffer.getvalue()


def _corrupt_zip_crc(valid_zip: bytes) -> bytes:
    """Flip a payload byte without breaking ZIP structure so ZipFile.testzip() fails."""
    with zipfile.ZipFile(io.BytesIO(valid_zip), "r") as archive:
        info = archive.infolist()[0]
        raw = archive.read(info.filename)
    assert raw
    tampered = bytes([raw[0] ^ 0xFF]) + raw[1:]
    assert zlib.crc32(tampered) != info.CRC
    idx = valid_zip.find(raw)
    assert idx != -1
    return valid_zip[:idx] + tampered + valid_zip[idx + len(raw) :]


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


def test_source_providers_inherit_shared_artifact_methods_directly():
    assert issubclass(skill_source.SkillSourceProvider, _ArtifactSourceProviderBase)
    assert issubclass(
        connector_source.ConnectorSourceProvider, _ArtifactSourceProviderBase
    )
    assert (
        skill_source.SkillSourceProvider.download_artifact
        is connector_source.ConnectorSourceProvider.download_artifact
    )
    assert (
        skill_source.SkillSourceProvider.verify_artifact
        is connector_source.ConnectorSourceProvider.verify_artifact
    )


class _ConcreteSkillProvider(skill_source.SkillSourceProvider):
    source_id = "hub-skill"
    provider_type = "stub"
    display_name = "Stub Skill"
    capabilities = frozenset({"search", "get_artifact"})

    async def search(self, request, context):
        raise NotImplementedError

    async def get_artifact(self, skill_ref, version_id, context):
        raise NotImplementedError


class _ConcreteConnectorProvider(connector_source.ConnectorSourceProvider):
    source_id = "hub-connector"
    provider_type = "stub"
    display_name = "Stub Connector"
    capabilities = frozenset({"search", "get_artifact"})

    async def search(self, request, context):
        raise NotImplementedError

    async def get_artifact(self, connector_ref, version_id, context):
        raise NotImplementedError


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_cls", "descriptor_cls", "verify_error", "expected_kind"),
    [
        (
            _ConcreteSkillProvider,
            skill_source.ArtifactDescriptor,
            skill_source.SkillArtifactVerificationError,
            "skill",
        ),
        (
            _ConcreteConnectorProvider,
            connector_source.ConnectorArtifactDescriptor,
            connector_source.ConnectorArtifactVerificationError,
            "connector",
        ),
    ],
)
async def test_concrete_source_provider_inherits_download_and_verify_defaults(
    provider_cls, descriptor_cls, verify_error, expected_kind, monkeypatch
):
    provider = provider_cls()
    body = _zip_bytes("concrete")
    descriptor = descriptor_cls(
        provider.source_id,
        "package",
        "1",
        _HTTPS_URL,
        content_sha256=hashlib.sha256(body).hexdigest(),
    )
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, stream=_Chunks(body))
    )
    monkeypatch.setattr(
        httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport)
    )

    assert await provider.start() is None
    assert await provider.download_artifact(descriptor) == body
    assert await provider.verify_artifact(descriptor, body) is None
    with pytest.raises(verify_error) as exc_info:
        await provider.verify_artifact(replace(descriptor, signature="sig-1"), body)
    assert exc_info.value.code == "artifact_signature_unsupported"
    assert f"{expected_kind} source {provider.source_id}" in str(exc_info.value)
    assert await provider.close() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_module", "provider_cls", "descriptor_cls"),
    [
        (skill_source, _ConcreteSkillProvider, skill_source.ArtifactDescriptor),
        (
            connector_source,
            _ConcreteConnectorProvider,
            connector_source.ConnectorArtifactDescriptor,
        ),
    ],
)
async def test_patching_source_module_httpx_async_client_reaches_shared_download(
    source_module, provider_cls, descriptor_cls, monkeypatch
):
    provider = provider_cls()
    body = _zip_bytes("patched")
    descriptor = descriptor_cls(
        provider.source_id,
        "package",
        "1",
        _HTTPS_URL,
    )
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, stream=_Chunks(body))
    )
    monkeypatch.setattr(
        source_module.httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=transport),
    )

    assert await provider.download_artifact(descriptor) == body


@pytest.fixture(params=["skill", "connector"])
def source(request, monkeypatch):
    descriptor, provider, policy, error = _source_kit(request.param)

    async def download(stream, headers, limit, sha256=None, *, allow_insecure_http=False):
        transport = httpx.MockTransport(lambda _: httpx.Response(200, headers=headers, stream=stream))
        monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport))
        settings = SimpleNamespace(
            allow_insecure_http=allow_insecure_http,
            verify_ssl=True,
            _download_policy_cls=policy,
            _download_error_cls=error,
        )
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
    settings = SimpleNamespace(
        allow_insecure_http=False,
        verify_ssl=True,
        _download_policy_cls=policy,
        _download_error_cls=error,
    )
    with pytest.raises(error) as exc_info:
        await provider.download_artifact(settings, descriptor)
    assert exc_info.value.code == "invalid_download_url"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["skill", "connector"])
@pytest.mark.parametrize("url", [_HTTP_URL, _HTTPS_URL])
async def test_download_allows_http_when_insecure_enabled(kind, url, monkeypatch):
    descriptor, provider, policy, error = _source_kit(kind, url)
    body = _zip_bytes()
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            headers={"content-length": str(len(body))},
            stream=_Chunks(body),
        )
    )
    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport))
    settings = SimpleNamespace(
        allow_insecure_http=True,
        verify_ssl=True,
        _download_policy_cls=policy,
        _download_error_cls=error,
    )
    assert await provider.download_artifact(settings, descriptor, policy(max_bytes=len(body))) == body


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["skill", "connector"])
async def test_download_rejects_userinfo_in_url(kind):
    descriptor, provider, policy, error = _source_kit(
        kind, "https://user:secret@example.invalid/package.zip"
    )
    settings = SimpleNamespace(
        allow_insecure_http=False,
        verify_ssl=True,
        _download_policy_cls=policy,
        _download_error_cls=error,
    )
    with pytest.raises(error) as exc_info:
        await provider.download_artifact(settings, descriptor, policy())
    assert exc_info.value.code == "invalid_download_url"
    assert str(exc_info.value) == "下载 URL 不能包含用户信息"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["skill", "connector"])
@pytest.mark.parametrize("timeout_seconds", [None, 0.0, 10.0])
async def test_download_clamps_default_and_short_policy_timeouts(
    kind, timeout_seconds, monkeypatch
):
    descriptor, provider, policy, error = _source_kit(kind)
    body = _zip_bytes()
    observed_timeouts: list[object] = []

    class _Client(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            observed_timeouts.append(kwargs.get("timeout"))
            kwargs["transport"] = httpx.MockTransport(
                lambda _: httpx.Response(200, stream=_Chunks(body))
            )
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    settings = SimpleNamespace(
        allow_insecure_http=False,
        verify_ssl=True,
        _download_policy_cls=policy,
        _download_error_cls=error,
    )
    selected_policy = None if timeout_seconds is None else policy(timeout_seconds=timeout_seconds)
    assert await provider.download_artifact(settings, descriptor, selected_policy) == body
    assert observed_timeouts == [60.0 if timeout_seconds in (None, 0.0) else 30.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["skill", "connector"])
async def test_download_rejects_redirect_and_http_error(kind, monkeypatch):
    descriptor, provider, policy, error = _source_kit(kind)
    settings = SimpleNamespace(
        allow_insecure_http=False,
        verify_ssl=True,
        _download_policy_cls=policy,
        _download_error_cls=error,
    )

    redirect_transport = httpx.MockTransport(
        lambda _: httpx.Response(302, headers={"Location": "https://other.invalid/p.zip"})
    )
    monkeypatch.setattr(
        httpx, "AsyncClient", partial(httpx.AsyncClient, transport=redirect_transport)
    )
    with pytest.raises(error) as redirect_exc:
        await provider.download_artifact(settings, descriptor, policy())
    assert redirect_exc.value.code == "redirect_forbidden"

    fail_transport = httpx.MockTransport(lambda _: httpx.Response(503))
    monkeypatch.setattr(
        httpx, "AsyncClient", partial(httpx.AsyncClient, transport=fail_transport)
    )
    with pytest.raises(error) as http_exc:
        await provider.download_artifact(settings, descriptor, policy())
    assert http_exc.value.code == "network_error"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "sha256", "expected_code"),
    [
        pytest.param(b"", None, "empty_content", id="empty_content"),
        pytest.param(b"not-a-zip", None, "not_zip", id="not_zip"),
        pytest.param(b"PK\x03\x04broken", None, "invalid_zip", id="invalid_zip"),
        pytest.param(
            _zip_bytes("ok"), "0" * 64, "checksum_mismatch", id="checksum_mismatch"
        ),
        pytest.param(
            _corrupt_zip_crc(_zip_bytes("stored-payload")),
            None,
            "zip_corrupt",
            id="zip_corrupt",
        ),
    ],
)
async def test_download_validates_zip_and_checksum(source, payload, sha256, expected_code):
    download, error = source
    with pytest.raises(error) as exc_info:
        await download(_Chunks(payload), {}, max(len(payload), 16), sha256)
    assert exc_info.value.code == expected_code


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "verify_error", "expected_kind"),
    [
        ("skill", skill_source.SkillArtifactVerificationError, "skill"),
        ("connector", connector_source.ConnectorArtifactVerificationError, "connector"),
    ],
)
async def test_verify_artifact_default_skips_unsigned_and_rejects_signed(
    kind, verify_error, expected_kind
):
    descriptor, provider, _, _ = _source_kit(kind)
    owner = SimpleNamespace(
        source_id="hub-main",
        _source_kind=provider._source_kind,
        _verify_error_cls=provider._verify_error_cls,
    )

    assert await provider.verify_artifact(owner, descriptor, b"payload") is None
    assert (
        await provider.verify_artifact(
            owner, replace(descriptor, signature="   "), b"payload"
        )
        is None
    )

    with pytest.raises(verify_error) as exc_info:
        await provider.verify_artifact(
            owner, replace(descriptor, signature="sig-1"), b"payload"
        )
    assert exc_info.value.code == "artifact_signature_unsupported"
    assert f"{expected_kind} source hub-main received a signed artifact" in str(
        exc_info.value
    )
