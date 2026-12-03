# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Certificate-file TLS for Gateway listeners and outbound links.

Every link reads file paths from
``AGENT_GATEWAY_<LINK>_TLS_*``.  Nothing set keeps the plaintext behaviour;
partial or invalid settings raise :class:`LinkTLSError` so startup stops
instead of quietly falling back to plaintext.

Listeners (``web``: 19000 and its web-proxy ports):
``CERT_FILE`` + ``KEY_FILE`` serve TLS; ``CA_FILE`` also verifies client
certificates, required unless ``CLIENT_AUTH=optional``.

Outbound links (``adx``, ``agent_server``, ``etcd``, ``registry``,
``auth_service``): the configured URL scheme decides TLS.  ``CA_FILE``
replaces the default trust store and ``CERT_FILE`` + ``KEY_FILE`` present a
client certificate; either one set for a plaintext URL is an error.
"""

from __future__ import annotations

import ipaddress
import os
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

SERVER_LINKS = frozenset({"web"})
CLIENT_LINKS = frozenset({"adx", "agent_server", "etcd", "registry", "auth_service"})

_SECURE_SCHEMES = frozenset({"https", "wss"})
_WILDCARD_HOSTS = frozenset({"", "0.0.0.0", "::"})
# TLS 1.3 suites are all AEAD; this limits TLS 1.2 to ECDHE with AES-GCM/ChaCha20.
_CIPHERS = "@SECLEVEL=2:ECDHE+AESGCM:ECDHE+CHACHA20:!aNULL:!eNULL"


class LinkTLSError(ValueError):
    """TLS settings that must stop startup."""


def _prefix(link: str, allowed: frozenset[str]) -> str:
    if link not in allowed:
        raise ValueError(f"unknown TLS link: {link!r}")
    return f"AGENT_GATEWAY_{link.upper()}_TLS"


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def server_tls_enabled(link: str) -> bool:
    """Whether listener *link* serves TLS; startup has already rejected partial settings."""
    prefix = _prefix(link, SERVER_LINKS)
    return bool(_env(f"{prefix}_CERT_FILE") and _env(f"{prefix}_KEY_FILE"))


@dataclass(frozen=True)
class ServerTLS:
    link: str
    cert_file: str = ""
    key_file: str = ""
    ca_file: str = ""
    # Only read when ca_file is set; anything but "optional" requires a certificate.
    client_auth: str = "required"

    @classmethod
    def from_env(cls, link: str) -> "ServerTLS":
        prefix = _prefix(link, SERVER_LINKS)
        cert, key, ca = (_env(f"{prefix}_{name}") for name in ("CERT_FILE", "KEY_FILE", "CA_FILE"))
        client_auth = _env(f"{prefix}_CLIENT_AUTH").lower()
        if bool(cert) != bool(key):
            raise LinkTLSError(f"set both {prefix}_CERT_FILE and {prefix}_KEY_FILE, or neither")
        if (ca or client_auth) and not cert:
            raise LinkTLSError(
                f"{prefix}_CA_FILE/{prefix}_CLIENT_AUTH need {prefix}_CERT_FILE and {prefix}_KEY_FILE"
            )
        if client_auth not in ("", "optional", "required"):
            raise LinkTLSError(f"{prefix}_CLIENT_AUTH must be optional or required")
        if client_auth and not ca:
            raise LinkTLSError(f"{prefix}_CLIENT_AUTH needs {prefix}_CA_FILE")
        return cls(link, cert, key, ca, client_auth or "required")

    @property
    def enabled(self) -> bool:
        return bool(self.cert_file)

    def ssl_context(self, *, host: str, verify_clients: bool = True) -> ssl.SSLContext | None:
        """Context for a listener bound to *host*; ``None`` keeps it plaintext.

        ``verify_clients=False`` keeps the same certificate but serves one-way
        TLS. Browser-facing web-proxy ports use this even when 19000 requires
        client certificates.
        """
        if not self.enabled:
            return None
        prefix = _prefix(self.link, SERVER_LINKS)
        bound = host.strip().strip("[]")
        _check_certificate(
            f"{prefix}_CERT_FILE", self.cert_file, "server",
            host=None if bound in _WILDCARD_HOSTS else bound,
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        _harden(context)
        _load_key_pair(context, prefix, self.cert_file, self.key_file)
        if verify_clients and self.ca_file:
            _load_trust(context, f"{prefix}_CA_FILE", self.ca_file)
            context.verify_mode = (
                ssl.CERT_OPTIONAL if self.client_auth == "optional" else ssl.CERT_REQUIRED
            )
        return context


@dataclass(frozen=True)
class ClientTLS:
    link: str
    ca_file: str = ""
    cert_file: str = ""
    key_file: str = ""

    @classmethod
    def from_env(cls, link: str) -> "ClientTLS":
        prefix = _prefix(link, CLIENT_LINKS)
        ca, cert, key = (_env(f"{prefix}_{name}") for name in ("CA_FILE", "CERT_FILE", "KEY_FILE"))
        if bool(cert) != bool(key):
            raise LinkTLSError(f"set both {prefix}_CERT_FILE and {prefix}_KEY_FILE, or neither")
        return cls(link, ca, cert, key)

    @property
    def configured(self) -> bool:
        return bool(self.ca_file or self.cert_file)

    def ssl_context(self, *urls: str) -> ssl.SSLContext | None:
        """Context for connections to *urls*; ``None`` keeps library defaults.

        Configured material requires every URL to be https:// or wss://, so a
        plaintext connection is never mistaken for a protected one.
        """
        if not self.configured:
            return None
        prefix = _prefix(self.link, CLIENT_LINKS)
        for url in urls:
            try:
                endpoint = urlsplit(str(url))
                host, port = endpoint.hostname, endpoint.port
            except ValueError as exc:
                raise LinkTLSError(f"{prefix}_* is set but the endpoint URL is invalid") from exc
            if endpoint.scheme not in _SECURE_SCHEMES:
                origin = urlunsplit((endpoint.scheme, endpoint.netloc.rsplit("@", 1)[-1], "", "", ""))
                raise LinkTLSError(f"{prefix}_* is set but {origin or '<endpoint>'} is not https:// or wss://")
            if not host or port == 0:
                raise LinkTLSError(f"{prefix}_* is set but the endpoint host or port is invalid")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        _harden(context)
        context.hostname_checks_common_name = False
        if self.ca_file:
            _load_trust(context, f"{prefix}_CA_FILE", self.ca_file)
        else:
            context.load_default_certs()
        if self.cert_file:
            _check_certificate(f"{prefix}_CERT_FILE", self.cert_file, "client")
            _load_key_pair(context, prefix, self.cert_file, self.key_file)
        return context


def _harden(context: ssl.SSLContext) -> None:
    try:
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.set_ciphers(_CIPHERS)
        # Python enables compression protection by default; renegotiation is
        # not needed by these request/response links and is disabled explicitly.
        context.options |= getattr(ssl, "OP_NO_COMPRESSION", 0)
        context.options |= getattr(ssl, "OP_NO_RENEGOTIATION", 0)
    except (ValueError, ssl.SSLError) as exc:
        raise LinkTLSError(f"TLS 1.2+ with ECDHE/AEAD ciphers is unavailable: {exc}") from exc


def _read(var: str, path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except (OSError, ValueError) as exc:
        detail = getattr(exc, "strerror", None) or str(exc)
        raise LinkTLSError(f"{var}={path} cannot be read: {detail}") from exc


def _load_trust(context: ssl.SSLContext, var: str, path: str) -> None:
    _read(var, path)
    try:
        context.load_verify_locations(cafile=path)
    except (OSError, ssl.SSLError) as exc:
        raise LinkTLSError(f"{var}={path} is not a usable CA bundle: {exc}") from exc


def _load_key_pair(context: ssl.SSLContext, prefix: str, cert_file: str, key_file: str) -> None:
    _read(f"{prefix}_KEY_FILE", key_file)

    def refuse_password() -> bytes:
        # OpenSSL would otherwise prompt on the terminal and block startup.
        raise LinkTLSError(f"{prefix}_KEY_FILE={key_file} is encrypted; provide a decrypted key")

    try:
        context.load_cert_chain(cert_file, key_file, password=refuse_password)
    except (OSError, ssl.SSLError) as exc:
        raise LinkTLSError(
            f"{prefix}_CERT_FILE/{prefix}_KEY_FILE cannot be loaded "
            f"(mismatched or too weak key?): {exc}"
        ) from exc


def _check_certificate(var: str, path: str, purpose: str, *, host: str | None = None) -> None:
    """Reject a certificate that peers would refuse: expired, wrong EKU or SAN."""
    from cryptography import x509
    from cryptography.x509.oid import ExtendedKeyUsageOID

    data = _read(var, path)
    try:
        cert = x509.load_pem_x509_certificate(data)
    except ValueError as exc:
        raise LinkTLSError(f"{var}={path} is not a PEM certificate") from exc
    now = datetime.now(timezone.utc)
    not_before = getattr(cert, "not_valid_before_utc", None)
    not_after = getattr(cert, "not_valid_after_utc", None)
    if not_before is None or not_after is None:
        # cryptography < 42 exposes only the naive UTC properties.
        not_before = cert.not_valid_before.replace(tzinfo=timezone.utc)
        not_after = cert.not_valid_after.replace(tzinfo=timezone.utc)
    if not not_before <= now <= not_after:
        raise LinkTLSError(
            f"{var}={path} is not valid now (valid {not_before:%Y-%m-%d} "
            f"to {not_after:%Y-%m-%d})"
        )
    usage = ExtendedKeyUsageOID.SERVER_AUTH if purpose == "server" else ExtendedKeyUsageOID.CLIENT_AUTH
    extended_key_usage = _extension(cert, x509.ExtendedKeyUsage)
    # RFC 5280: an absent EKU extension means the certificate is not restricted.
    if extended_key_usage is not None and usage not in extended_key_usage:
        raise LinkTLSError(f"{var}={path} lacks the {purpose}Auth extended key usage")
    if purpose == "server" and not _extension(cert, x509.SubjectAlternativeName):
        raise LinkTLSError(f"{var}={path} has no subjectAltName")
    if host is not None and not _san_covers(cert, host):
        raise LinkTLSError(f"{var}={path} subjectAltName does not cover listen address {host}")


def _extension(cert: Any, kind: type) -> Any:
    from cryptography import x509

    try:
        return cert.extensions.get_extension_for_class(kind).value
    except x509.ExtensionNotFound:
        return None


def _san_covers(cert: Any, host: str) -> bool:
    """Match the way TLS clients check names: subjectAltName only, no CN."""
    from cryptography import x509

    names = _extension(cert, x509.SubjectAlternativeName)
    if names is None:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        wanted = host.lower().rstrip(".")
        return any(_dns_matches(name, wanted) for name in names.get_values_for_type(x509.DNSName))
    return address in names.get_values_for_type(x509.IPAddress)


def _dns_matches(pattern: str, host: str) -> bool:
    pattern = pattern.lower().rstrip(".")
    if pattern.startswith("*."):
        label, _, rest = host.partition(".")
        return bool(label) and rest == pattern[2:]
    return pattern == host
