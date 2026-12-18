"""Shared ingress authentication validation and ASGI enforcement."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from agent_gateway.enterprise.capabilities.audit.audit_emit import emit_audit_evt, emit_audit_ua
from agent_gateway.extensions_v2.business_models import (
    Admitted,
    AdmissionInput,
    AnonymousPrincipal,
    BusinessContext,
    IdentityInput,
    IdentityVerifyInput,
    VerifiedEvidence,
    Rejected,
    ResolvedPrincipal,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business


def hash_credential(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{16,512}", value):
        raise ValueError(
            "credential must contain 16 to 512 printable ASCII characters without spaces"
        )
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def validate_security(config: Any) -> None:
    if config.auth_type not in {"none", "bearer", "api_key"}:
        raise ValueError("auth_type must be none, bearer, or api_key")
    if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", config.api_key_header):
        raise ValueError("api_key_header must be a valid HTTP header name")
    if config.api_key_header.lower() in {
        "authorization",
        "host",
        "content-length",
        "content-type",
        "connection",
        "transfer-encoding",
        "cookie",
        "set-cookie",
        "accept",
        "origin",
    }:
        raise ValueError("api_key_header must be a dedicated credential header")
    if not isinstance(config.card_auth_required, bool):
        raise ValueError("card_auth_required must be a boolean")
    if config.credential_hash and not re.fullmatch(
        r"[0-9a-f]{64}", config.credential_hash
    ):
        raise ValueError("Invalid stored ingress credential digest")
    if config.auth_type != "none" and not config.credential_hash:
        raise ValueError("A credential is required when authentication is enabled")
    if config.card_auth_required and config.auth_type == "none":
        raise ValueError("Card authentication requires an authentication method")


def agent_card_security(config: Any) -> dict[str, Any]:
    if config.auth_type == "none":
        return {}
    from a2a.types import SecurityScheme

    scheme = (
        SecurityScheme(http_auth_security_scheme={"scheme": "bearer"})
        if config.auth_type == "bearer"
        else SecurityScheme(
            api_key_security_scheme={
                "location": "header",
                "name": config.api_key_header,
            }
        )
    )
    return {
        "security_schemes": {"ingress": scheme},
        "security_requirements": [{"schemes": {"ingress": {"list": []}}}],
    }


class A2AAuthenticationMiddleware:
    """Check headers before routing or reading request bodies, including streams."""

    def __init__(self, app: Any, *, config: Any) -> None:
        validate_security(config)
        self.app = app
        self.config = config

    async def __call__(self, scope, receive, send) -> None:
        config = self.config
        # Public discovery cards bypass both identity and business admission.
        public_card = (
            not config.card_auth_required
            and scope.get("path") == config.card_path
            and scope.get("method") in {"GET", "HEAD"}
        )
        if scope["type"] != "http" or public_card:
            await self.app(scope, receive, send)
            return

        async def resolve_identity(value: IdentityInput):
            allowed_hint_keys = {"credential_header"} if value.provider == "api_key" else set()
            if value.hint.keys() - allowed_hint_keys:
                return Rejected("NOT_SUPPORTED", "native A2A identity does not support these hints")
            if value.provider == "none":
                return AnonymousPrincipal()
            if value.provider not in {"bearer", "api_key"}:
                return Rejected("UNAUTHORIZED", "Unauthorized")
            header = (
                "authorization"
                if value.provider == "bearer"
                else value.hint.get("credential_header", config.api_key_header)
            )
            if not isinstance(header, str) or not header.isascii():
                return Rejected("UNAUTHORIZED", "Unauthorized")
            values = [
                credential
                for key, credential in scope.get("headers", [])
                if key.lower() == header.lower().encode("ascii")
            ]
            credential = b""
            if len(values) == 1:
                credential = values[0]
                if value.provider == "bearer":
                    scheme, separator, credential = credential.partition(b" ")
                    if not separator or scheme.lower() != b"bearer":
                        credential = b""
            try:
                digest = hash_credential(credential.decode("ascii"))
            except ValueError:
                digest = ""
            if credential and hmac.compare_digest(digest, config.credential_hash):
                emit_audit_ua(
                    SUBMDL="gateway",
                    PROC="a2a_authenticate",
                    UA="credential_match",
                    path=str(scope.get("path") or ""),
                )
                # A shared ingress credential identifies its provider, not a user.
                return ResolvedPrincipal(
                    principal_id=f"a2a:credential:{value.provider}",
                    provenance="credential",
                    attributes={"provider": value.provider},
                )
            emit_audit_evt(
                SUBMDL="gateway",
                PROC="a2a_authenticate",
                MSG="Unauthorized",
                EVT="a2a_auth_failed",
                RSPCD="401",
                level="ERROR",
                path=str(scope.get("path") or ""),
            )
            return Rejected("UNAUTHORIZED", "Unauthorized")

        context = BusinessContext(protocol="a2a", phase="ingress")
        identity_input = IdentityInput(
            context=context,
            provider=config.auth_type,
            hint={"credential_header": config.api_key_header} if config.auth_type == "api_key" else {},
        )
        verified = None

        async def identity_verify(value: IdentityVerifyInput):
            if value.provider != config.auth_type:
                return Rejected("NOT_SUPPORTED", "identity provider is not configured for this request")
            if value.credential_ref is not None:
                return Rejected("FORBIDDEN", "credential reference does not belong to this invocation")
            nonlocal verified
            if verified is None:
                verified = await resolve_identity(identity_input)
            if isinstance(verified, Rejected):
                return verified
            if not isinstance(verified, ResolvedPrincipal):
                return Rejected("UNAUTHENTICATED", "current request has no verified identity")
            return VerifiedEvidence(
                provider=value.provider, subject=verified.principal_id,
                claims=verified.attributes, provenance=verified.provenance,
            )

        async def native_identity(value):
            if verified is not None and value.provider == identity_input.provider and value.hint == identity_input.hint:
                return verified
            return await resolve_identity(value)

        identity = await invoke_business(
            "gateway.identity_resolve", identity_input, native_identity,
            services={"identity_verify": identity_verify},
        )
        if isinstance(identity, Rejected):
            await self._reject(identity, scope, receive, send)
            return
        if isinstance(identity, ResolvedPrincipal):
            context = BusinessContext(
                protocol="a2a",
                phase="ingress",
                principal_id=identity.principal_id,
                tenant_id=identity.tenant_id,
                provenance=identity.provenance,
                attributes=identity.attributes,
            )
        elif isinstance(identity, AnonymousPrincipal):
            context = BusinessContext(
                protocol="a2a", phase="ingress", attributes=identity.attributes,
            )
        else:
            await self._reject(
                Rejected("FORBIDDEN", "invalid identity result"), scope, receive, send
            )
            return
        scope["a2a.principal"] = identity

        admission_input = AdmissionInput(context=context, intent="a2a.ingress")
        admission_attributes = dict(admission_input.attributes)

        async def admit(value: AdmissionInput):
            if value.intent != admission_input.intent or value.attributes != admission_attributes:
                return Rejected("NOT_SUPPORTED", "native A2A admission does not support input changes")
            return Admitted()

        admission = await invoke_business(
            "gateway.admission_decide",
            admission_input,
            admit,
        )
        if isinstance(admission, Rejected):
            await self._reject(admission, scope, receive, send)
            return
        if not isinstance(admission, Admitted):
            await self._reject(
                Rejected("FORBIDDEN", "invalid admission decision"), scope, receive, send
            )
            return
        scope["a2a.admission"] = admission
        await self.app(scope, receive, send)

    async def _reject(self, result: Rejected, scope, receive, send) -> None:
        from starlette.responses import JSONResponse

        status_code = 401 if result.code in {"UNAUTHORIZED", "401"} else 403
        headers = {"Cache-Control": "no-store"}
        if status_code == 401:
            headers["WWW-Authenticate"] = (
                "Bearer" if self.config.auth_type == "bearer" else 'ApiKey realm="a2a"'
            )
        response = JSONResponse(
            {"error": result.message or ("Unauthorized" if status_code == 401 else "Forbidden")},
            status_code=status_code,
            headers=headers,
        )
        await response(scope, receive, send)
