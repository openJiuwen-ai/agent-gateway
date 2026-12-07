"""Placement of Gateway work on the AgentOS workspace's owning node."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import ssl
from dataclasses import dataclass

import httpx

from agent_gateway.common.agentos_runtime import is_agentos_runtime
from agent_gateway.enterprise.edition import is_enterprise


class WorkspaceOwnershipUnavailable(RuntimeError):
    """The workspace authority could not supply a trustworthy answer."""


def _enabled(name: str) -> bool:
    value = os.getenv(name, "").strip().lower()
    if value in {"", "0", "false", "no", "off"}:
        return False
    if value in {"1", "true", "yes", "on"}:
        return True
    raise ValueError(f"Invalid boolean setting for {name}")


def workspace_affinity_enabled() -> bool:
    if not _enabled("AGENTOS_WORKSPACE_AFFINITY"):
        return False
    if not is_agentos_runtime() or is_enterprise():
        raise ValueError("AGENTOS_WORKSPACE_AFFINITY requires the AgentOS appliance runtime")
    return True


@dataclass(frozen=True)
class WorkspaceOwnership:
    node_ip: ipaddress.IPv4Address | ipaddress.IPv6Address
    api_url: str
    tls_context: ssl.SSLContext
    transport: httpx.AsyncBaseTransport | None = None

    async def owns(self, owner: str) -> bool:
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}", owner) or ".." in owner:
            return False
        try:
            async with asyncio.timeout(3), httpx.AsyncClient(
                verify=self.tls_context, transport=self.transport, trust_env=False,
            ) as client:
                response = await client.get(f"{self.api_url}/v1/workspaces/{owner}")
            if response.status_code == 404:
                return False
            response.raise_for_status()
            record = response.json()
            if not isinstance(record, dict) or record.get("owner") != owner:
                raise WorkspaceOwnershipUnavailable("Invalid workspace ownership record")
            if record.get("state") != "ready":
                return False
            remote_ip = record.get("node_ip")
            if not isinstance(remote_ip, str):
                raise WorkspaceOwnershipUnavailable("Workspace ownership record has no node IP")
            return ipaddress.ip_address(remote_ip) == self.node_ip
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError) as exc:
            raise WorkspaceOwnershipUnavailable("Workspace ownership lookup failed") from exc


def workspace_ownership_from_env(
    *, transport: httpx.AsyncBaseTransport | None = None,
) -> WorkspaceOwnership | None:
    if not workspace_affinity_enabled():
        return None
    try:
        node_ip = ipaddress.ip_address(os.environ.get("AGENTOS_NODE_IP", "").strip())
    except ValueError as exc:
        raise ValueError("A valid AGENTOS_NODE_IP is required for workspace affinity") from exc
    port = int(os.getenv("AGENTOS_WORKSPACE_API_PORT", "18889"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid AGENTOS_WORKSPACE_API_PORT")
    use_tls = _enabled("AGENTOS_WORKSPACE_API_TLS")
    if use_tls:
        ca = os.getenv("AGENTOS_WORKSPACE_API_TLS_CA")
        cert = os.getenv("AGENTOS_WORKSPACE_API_TLS_CERT")
        key = os.getenv("AGENTOS_WORKSPACE_API_TLS_KEY")
        if not ca or not cert or not key:
            raise ValueError("AGENTOS_WORKSPACE_API_TLS requires CA, CERT and KEY")
        context = ssl.create_default_context(cafile=ca)
        context.load_cert_chain(cert, key)
    else:
        context = ssl.create_default_context()
    url = f"{'https' if use_tls else 'http'}://127.0.0.1:{port}"
    return WorkspaceOwnership(node_ip, url, context, transport)
