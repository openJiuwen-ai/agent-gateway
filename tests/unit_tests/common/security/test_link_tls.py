# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Environment contract and certificate checks of ``link_tls``."""

from __future__ import annotations

import ipaddress
import ssl
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from agent_gateway.common.security.link_tls import (
    ClientTLS,
    LinkTLSError,
    ServerTLS,
    server_tls_enabled,
)
from tests._support.tls_pki import CLIENT_AUTH, SERVER_AUTH, Issued, TlsPki

_LINKS = ("WEB", "ADX", "AGENT_SERVER", "ETCD", "REGISTRY", "AUTH_SERVICE")
_FIELDS = ("CERT_FILE", "KEY_FILE", "CA_FILE", "CLIENT_AUTH")
_TEST_NET_IP = str(ipaddress.ip_address(0xC000020A))


@pytest.fixture(autouse=True)
def _no_tls_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for link in _LINKS:
        for name in _FIELDS:
            monkeypatch.delenv(f"AGENT_GATEWAY_{link}_TLS_{name}", raising=False)


@pytest.fixture
def pki(tmp_path: Path) -> TlsPki:
    return TlsPki(tmp_path)


def _set(monkeypatch: pytest.MonkeyPatch, link: str, **values: str) -> None:
    for name, value in values.items():
        monkeypatch.setenv(f"AGENT_GATEWAY_{link}_TLS_{name.upper()}", value)


def test_unset_links_keep_plaintext() -> None:
    assert ServerTLS.from_env("web").ssl_context(host="127.0.0.1") is None
    assert ClientTLS.from_env("etcd").ssl_context("http://127.0.0.1:32379") is None


def test_unknown_link_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="unknown TLS link"):
        ServerTLS.from_env("etcd")


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (("cert_file",), "set both"),
        (("key_file",), "set both"),
        (("ca_file",), "need AGENT_GATEWAY_WEB_TLS_CERT_FILE"),
        (("cert_file", "key_file", "client_auth"), "needs AGENT_GATEWAY_WEB_TLS_CA_FILE"),
    ],
)
def test_partial_listener_settings_stop_startup(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, fields: tuple[str, ...], message: str,
) -> None:
    server = pki.issue("server")
    values = {"cert_file": server.cert, "key_file": server.key, "ca_file": pki.ca, "client_auth": "optional"}
    _set(monkeypatch, "WEB", **{name: values[name] for name in fields})
    with pytest.raises(LinkTLSError, match=message):
        ServerTLS.from_env("web")


def test_invalid_client_auth_value(monkeypatch: pytest.MonkeyPatch, pki: TlsPki) -> None:
    server = pki.issue("server")
    _set(monkeypatch, "WEB", cert_file=server.cert, key_file=server.key, ca_file=pki.ca, client_auth="none")
    with pytest.raises(LinkTLSError, match="optional or required"):
        ServerTLS.from_env("web")


@pytest.mark.parametrize(
    ("ca", "client_auth", "verify_mode"),
    [
        (False, "", ssl.CERT_NONE),
        (True, "", ssl.CERT_REQUIRED),
        (True, "required", ssl.CERT_REQUIRED),
        (True, "optional", ssl.CERT_OPTIONAL),
    ],
)
def test_listener_client_certificate_modes(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, ca: bool, client_auth: str, verify_mode: ssl.VerifyMode,
) -> None:
    server = pki.issue("server")
    _set(monkeypatch, "WEB", cert_file=server.cert, key_file=server.key)
    if ca:
        _set(monkeypatch, "WEB", ca_file=pki.ca)
    if client_auth:
        _set(monkeypatch, "WEB", client_auth=client_auth)
    context = ServerTLS.from_env("web").ssl_context(host="127.0.0.1")
    assert context is not None
    assert context.verify_mode == verify_mode
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert server_tls_enabled("web")


def test_one_way_listener_context_does_not_require_client_certificate(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki,
) -> None:
    server = pki.issue("server")
    _set(monkeypatch, "WEB", cert_file=server.cert, key_file=server.key, ca_file=pki.ca)
    context = ServerTLS.from_env("web").ssl_context(host="127.0.0.1", verify_clients=False)
    assert context is not None
    assert context.verify_mode == ssl.CERT_NONE
    if hasattr(ssl, "OP_NO_RENEGOTIATION"):
        assert context.options & ssl.OP_NO_RENEGOTIATION
    if hasattr(ssl, "OP_NO_COMPRESSION"):
        assert context.options & ssl.OP_NO_COMPRESSION


def _encrypted_copy(key_path: str, target: Path) -> str:
    key = serialization.load_pem_private_key(Path(key_path).read_bytes(), None)
    target.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"secret"),
    ))
    return str(target)


def _bad_listener_material(case: str, pki: TlsPki, tmp_path: Path) -> Issued:
    good = pki.issue("good")
    if case == "expired":
        return pki.issue("expired", expired=True)
    if case == "san_without_listen_ip":
        # Clients do not map 127.0.0.1 to a "localhost" name; neither does the check.
        return pki.issue("named", hosts=("localhost",))
    if case == "no_san":
        return pki.issue("cn-only", hosts=())
    if case == "client_only_usage":
        return pki.issue("client", usages=(CLIENT_AUTH,))
    if case == "mismatched_key":
        return Issued(good.cert, pki.issue("other").key)
    if case == "encrypted_key":
        return Issued(good.cert, _encrypted_copy(good.key, tmp_path / "encrypted.key"))
    return Issued(str(tmp_path / "missing.pem"), good.key)


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("expired", "not valid now"),
        ("san_without_listen_ip", "does not cover listen address 127.0.0.1"),
        ("no_san", "has no subjectAltName"),
        ("client_only_usage", "lacks the serverAuth"),
        ("mismatched_key", "cannot be loaded"),
        ("encrypted_key", "is encrypted"),
        ("missing_file", "cannot be read"),
    ],
)
def test_listener_certificate_rejected_before_serving(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, tmp_path: Path, case: str, message: str,
) -> None:
    material = _bad_listener_material(case, pki, tmp_path)
    _set(monkeypatch, "WEB", cert_file=material.cert, key_file=material.key)
    with pytest.raises(LinkTLSError, match=message):
        ServerTLS.from_env("web").ssl_context(host="127.0.0.1")


def test_missing_eku_is_unrestricted(monkeypatch: pytest.MonkeyPatch, pki: TlsPki) -> None:
    server = pki.issue("no-eku", usages=())
    _set(monkeypatch, "WEB", cert_file=server.cert, key_file=server.key)
    assert ServerTLS.from_env("web").ssl_context(host="127.0.0.1") is not None


def test_wildcard_listen_cannot_be_matched_against_names(monkeypatch: pytest.MonkeyPatch, pki: TlsPki) -> None:
    server = pki.issue("node", hosts=(_TEST_NET_IP,))
    _set(monkeypatch, "WEB", cert_file=server.cert, key_file=server.key)
    assert ServerTLS.from_env("web").ssl_context(host="0.0.0.0") is not None
    assert ServerTLS.from_env("web").ssl_context(host=_TEST_NET_IP) is not None
    cn_only = pki.issue("cn-only", hosts=())
    _set(monkeypatch, "WEB", cert_file=cn_only.cert, key_file=cn_only.key)
    with pytest.raises(LinkTLSError, match="has no subjectAltName"):
        ServerTLS.from_env("web").ssl_context(host="0.0.0.0")


@pytest.mark.parametrize("url", ["http://127.0.0.1:32379", "ws://127.0.0.1:8080/agent/ws", "127.0.0.1:32379"])
def test_client_material_rejects_plaintext_urls(monkeypatch: pytest.MonkeyPatch, pki: TlsPki, url: str) -> None:
    _set(monkeypatch, "ETCD", ca_file=pki.ca)
    with pytest.raises(LinkTLSError, match="is not https:// or wss://"):
        ClientTLS.from_env("etcd").ssl_context("https://127.0.0.1:32379", url)


def test_client_context_verifies_peer_and_presents_certificate(monkeypatch: pytest.MonkeyPatch, pki: TlsPki) -> None:
    client = pki.issue("gateway-client", usages=(CLIENT_AUTH,))
    _set(monkeypatch, "REGISTRY", ca_file=pki.ca, cert_file=client.cert, key_file=client.key)
    context = ClientTLS.from_env("registry").ssl_context(f"https://{_TEST_NET_IP}:4003")
    assert context is not None
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert not context.hostname_checks_common_name
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert ClientTLS.from_env("registry").ssl_context(f"wss://{_TEST_NET_IP}:4003") is not None


def test_client_certificate_needs_key_and_client_usage(monkeypatch: pytest.MonkeyPatch, pki: TlsPki) -> None:
    client = pki.issue("server-only", usages=(SERVER_AUTH,))
    _set(monkeypatch, "ADX", cert_file=client.cert)
    with pytest.raises(LinkTLSError, match="set both"):
        ClientTLS.from_env("adx")
    _set(monkeypatch, "ADX", key_file=client.key)
    with pytest.raises(LinkTLSError, match="lacks the clientAuth"):
        ClientTLS.from_env("adx").ssl_context("https://adx.example")


@pytest.mark.parametrize("url", ["https://", "https://host:0", "https://host:bad", "https://[invalid]"])
def test_configured_client_rejects_malformed_endpoint(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, url: str,
) -> None:
    _set(monkeypatch, "ADX", ca_file=pki.ca)
    with pytest.raises(LinkTLSError, match="endpoint"):
        ClientTLS.from_env("adx").ssl_context(url)


def test_invalid_endpoint_does_not_log_credentials(monkeypatch: pytest.MonkeyPatch, pki: TlsPki) -> None:
    _set(monkeypatch, "ADX", ca_file=pki.ca)
    with pytest.raises(LinkTLSError) as caught:
        ClientTLS.from_env("adx").ssl_context("http://user:secret@127.0.0.1:8080/?token=secret")
    assert "secret" not in str(caught.value)
