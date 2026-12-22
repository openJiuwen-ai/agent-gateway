"""Contract tests for the native hooks shared by the business-boundary entry points.

``gateway.identity_resolve`` / ``gateway.admission_decide`` used to receive a
hand-written ``identity_verify`` service and admission fallback from every
protocol entry point (Web HTTP, Web WS, A2A ingress, IM inbound). The shared
factories must keep the observable behaviour identical:

* only the invocation's own provider may be verified, and a credential
  reference never belongs to the invocation;
* the entry point's principal decides the outcome: ``Rejected`` passes
  through, an anonymous principal is ``UNAUTHENTICATED``, a resolved principal
  becomes ``VerifiedEvidence``;
* the admission fallback admits only the input the native gate already ran
  with, and an entry point that snapshots the attributes keeps that stricter
  comparison.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from agent_gateway.extensions_v2 import native_hooks
from agent_gateway.extensions_v2.business_models import (
    AdmissionInput,
    Admitted,
    AnonymousPrincipal,
    BusinessContext,
    IdentityVerifyInput,
    Rejected,
    ResolvedPrincipal,
    VerifiedEvidence,
)
from agent_gateway.extensions_v2.native_hooks import (
    make_identity_verify,
    make_native_admission,
)

_MODULE_PATH = Path(native_hooks.__file__).resolve()
_PACKAGE_PATH = _MODULE_PATH.parent
_AGENT_GATEWAY_PATH = _PACKAGE_PATH.parent
_CONTEXT = BusinessContext("web-http", "identity")
_ADMISSION_CONTEXT = BusinessContext("web-http", "admission")

# Entry point -> (label, how the attributes reach the factory).
_ADMISSION_SITES = {
    "channel_manager/web/web_http_dispatch.py": ("HTTP", "snapshot"),
    "channel_manager/web/web_channel_app.py": ("WS", "live"),
    "channel_manager/protocol/a2a/security.py": ("A2A", "snapshot"),
    "channel_manager/im_platforms/inbound_dispatch.py": ("IM", "live"),
}
_IDENTITY_SITES = (
    "channel_manager/web/web_http_dispatch.py",
    "channel_manager/web/web_channel_app.py",
    "channel_manager/protocol/a2a/security.py",
)
# These two fallbacks ignore the input and always admit; they stay inline.
_UNGUARDED_SITES = (
    "channel_manager/protocol/web_proxy/web_proxy_connect.py",
    "channel_manager/protocol/ssh/server.py",
)


class _Resolver:
    """Stand-in for an entry point's principal lookup."""

    def __init__(self, *results: Any) -> None:
        self._results = list(results)
        self.calls = 0

    async def __call__(self) -> Any:
        self.calls += 1
        return self._results[min(self.calls - 1, len(self._results) - 1)]


def _verify_input(provider: str = "native", credential_ref: str | None = None) -> IdentityVerifyInput:
    return IdentityVerifyInput(context=_CONTEXT, provider=provider, credential_ref=credential_ref)


def _admission_input(intent: str = "chat", attributes: dict[str, Any] | None = None) -> AdmissionInput:
    return AdmissionInput(context=_ADMISSION_CONTEXT, intent=intent, attributes=attributes or {})


def _calls(tree: ast.AST, name: str) -> list[ast.Call]:
    """Both bare ``name(...)`` and ``obj.name(...)`` calls."""
    found: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == name:
            found.append(node)
        elif isinstance(func, ast.Attribute) and func.attr == name:
            found.append(node)
    return found


def _inline_defs(tree: ast.AST, name: str) -> list[ast.AsyncFunctionDef]:
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name
    ]


def _keyword(call: ast.Call, name: str) -> ast.expr:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    raise AssertionError(f"{name} keyword missing from {ast.dump(call)}")


def _tree(relative: str) -> ast.AST:
    return ast.parse((_AGENT_GATEWAY_PATH / relative).read_text(encoding="utf-8"))


async def test_identity_verify_rejects_another_provider() -> None:
    resolver = _Resolver(ResolvedPrincipal("u-1"))
    verify = make_identity_verify(provider="native", resolve=resolver)

    result = await verify(_verify_input(provider="other"))

    assert result == Rejected("NOT_SUPPORTED", "identity provider is not configured for this request")
    assert resolver.calls == 0


async def test_identity_verify_rejects_a_credential_reference() -> None:
    resolver = _Resolver(ResolvedPrincipal("u-1"))
    verify = make_identity_verify(provider="native", resolve=resolver)

    result = await verify(_verify_input(credential_ref="cred-1"))

    assert result == Rejected("FORBIDDEN", "credential reference does not belong to this invocation")
    assert resolver.calls == 0


async def test_identity_verify_passes_a_rejection_through() -> None:
    rejection = Rejected("UPSTREAM", "identity service unavailable")
    verify = make_identity_verify(provider="native", resolve=_Resolver(rejection))

    assert await verify(_verify_input()) is rejection


async def test_identity_verify_rejects_an_anonymous_principal() -> None:
    verify = make_identity_verify(provider="native", resolve=_Resolver(AnonymousPrincipal()))

    result = await verify(_verify_input())

    assert result == Rejected("UNAUTHENTICATED", "current request has no verified identity")


async def test_identity_verify_builds_evidence_from_the_resolved_principal() -> None:
    principal = ResolvedPrincipal(
        "u-1", provenance="native", attributes={"user_id": "u-1", "scope": {"read"}},
    )
    verify = make_identity_verify(provider="native", resolve=_Resolver(principal))

    result = await verify(_verify_input())

    assert result == VerifiedEvidence(
        provider="native",
        subject="u-1",
        claims={"user_id": "u-1", "scope": {"read"}},
        provenance="native",
    )


async def test_identity_verify_leaves_caching_to_the_caller() -> None:
    resolver = _Resolver(ResolvedPrincipal("u-1"), Rejected("UPSTREAM", "later"))
    verify = make_identity_verify(provider="native", resolve=resolver)

    first = await verify(_verify_input())
    second = await verify(_verify_input())

    assert isinstance(first, VerifiedEvidence)
    assert second == Rejected("UPSTREAM", "later")
    assert resolver.calls == 2


async def test_native_admission_admits_an_equal_input() -> None:
    admit = make_native_admission(intent="chat", attributes={"scope": ["read"]}, label="HTTP")

    result = await admit(_admission_input(attributes={"scope": ["read"]}))

    assert isinstance(result, Admitted)


@pytest.mark.parametrize("label", ["HTTP", "WS", "A2A", "IM"])
async def test_native_admission_rejects_a_changed_intent(label: str) -> None:
    admit = make_native_admission(intent="chat", attributes={}, label=label)

    result = await admit(_admission_input(intent="admin"))

    assert result == Rejected(
        "NOT_SUPPORTED", f"native {label} admission does not support input changes",
    )


async def test_native_admission_rejects_changed_attributes() -> None:
    admit = make_native_admission(intent="chat", attributes={"scope": ["read"]}, label="HTTP")

    result = await admit(_admission_input(attributes={"scope": ["write"]}))

    assert result == Rejected("NOT_SUPPORTED", "native HTTP admission does not support input changes")


async def test_native_admission_compares_the_attributes_it_was_given() -> None:
    """A snapshot keeps the original input; a live mapping follows the change."""
    live: dict[str, Any] = {"scope": ["read"]}
    strict = make_native_admission(intent="chat", attributes=dict(live), label="HTTP")
    loose = make_native_admission(intent="chat", attributes=live, label="WS")

    live["scope"] = ["write"]
    value = _admission_input(attributes=live)

    assert await strict(value) == Rejected(
        "NOT_SUPPORTED", "native HTTP admission does not support input changes",
    )
    assert isinstance(await loose(value), Admitted)


def test_identity_entry_points_build_the_shared_service() -> None:
    for relative in _IDENTITY_SITES:
        tree = _tree(relative)
        assert len(_calls(tree, "make_identity_verify")) == 1, relative
        assert _inline_defs(tree, "identity_verify") == [], relative
        # The entry point keeps its own principal lookup; only the contract moves.
        assert len(_inline_defs(tree, "_verified_principal")) == 1, relative


def test_admission_entry_points_build_the_shared_fallback() -> None:
    for relative, (label, attributes_kind) in _ADMISSION_SITES.items():
        tree = _tree(relative)
        calls = _calls(tree, "make_native_admission")
        assert len(calls) == 1, relative
        assert _inline_defs(tree, "native_admission") == [], relative
        assert _inline_defs(tree, "admit") == [], relative
        call = calls[0]
        assert _keyword(call, "label").value == label, relative
        intent = _keyword(call, "intent")
        assert isinstance(intent, ast.Attribute) and intent.attr == "intent", relative
        attributes = _keyword(call, "attributes")
        if attributes_kind == "snapshot":
            assert isinstance(attributes, ast.Name), relative
        else:
            assert isinstance(attributes, ast.Attribute) and attributes.attr == "attributes", relative


def test_unguarded_admissions_stay_inline() -> None:
    for relative in _UNGUARDED_SITES:
        tree = _tree(relative)
        assert _calls(tree, "make_native_admission") == [], relative
        assert len(_inline_defs(tree, "native_admission")) == 1, relative


def test_native_hooks_module_stays_light() -> None:
    tree = ast.parse(_MODULE_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported == {
        "__future__",
        "collections.abc",
        "typing",
        "agent_gateway.extensions_v2.business_models",
    }
