# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Native fallbacks shared by the Gateway business-boundary entry points.

``gateway.identity_resolve`` and ``gateway.admission_decide`` are invoked from
several protocol entry points (Web HTTP, Web WS, A2A ingress, IM inbound), and
each one hands the extension chain the same two native hooks: an
``identity_verify`` service and an admission fallback. Their contracts are
identical - only the principal lookup and the entry point's label differ - so
they live here instead of being repeated per entry point.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from agent_gateway.extensions_v2.business_models import (
    AdmissionInput,
    Admitted,
    AnonymousPrincipal,
    IdentityVerifyInput,
    Rejected,
    ResolvedPrincipal,
    VerifiedEvidence,
)

__all__ = ["make_identity_verify", "make_native_admission"]

Principal = ResolvedPrincipal | AnonymousPrincipal | Rejected


def make_identity_verify(
    *,
    provider: str,
    resolve: Callable[[], Awaitable[Principal]],
) -> Callable[[IdentityVerifyInput], Awaitable[VerifiedEvidence | Rejected]]:
    """Build the ``identity_verify`` service of one ``gateway.identity_resolve``.

    Only the provider the invocation started with may be verified, a credential
    reference never belongs to this invocation, and a verified principal becomes
    ``VerifiedEvidence``. ``resolve`` supplies the entry point's own principal:
    already resolved, cached, or freshly resolved - that decision stays with the
    caller.
    """

    async def identity_verify(value: IdentityVerifyInput) -> VerifiedEvidence | Rejected:
        if value.provider != provider:
            return Rejected("NOT_SUPPORTED", "identity provider is not configured for this request")
        if value.credential_ref is not None:
            return Rejected("FORBIDDEN", "credential reference does not belong to this invocation")
        principal = await resolve()
        if isinstance(principal, Rejected):
            return principal
        if not isinstance(principal, ResolvedPrincipal):
            return Rejected("UNAUTHENTICATED", "current request has no verified identity")
        return VerifiedEvidence(
            provider=value.provider, subject=principal.principal_id,
            claims=principal.attributes, provenance=principal.provenance,
        )

    return identity_verify


def make_native_admission(
    *,
    intent: str,
    attributes: Mapping[str, Any],
    label: str,
) -> Callable[[AdmissionInput], Awaitable[Admitted | Rejected]]:
    """Build the native ``gateway.admission_decide`` fallback of one entry point.

    The native gate already ran with ``intent`` / ``attributes``; an extension
    may only re-run it with the same input. ``attributes`` is compared by value,
    so a caller that snapshots it before the invocation keeps that stricter
    behaviour by passing the snapshot.
    """

    async def native_admission(value: AdmissionInput) -> Admitted | Rejected:
        if value.intent != intent or value.attributes != attributes:
            return Rejected("NOT_SUPPORTED", f"native {label} admission does not support input changes")
        return Admitted()

    return native_admission
