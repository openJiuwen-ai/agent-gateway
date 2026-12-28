# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Public business-boundary contracts. Transport resources never belong here."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


def _mapping() -> Mapping[str, Any]:
    return {}


@dataclass(frozen=True, slots=True)
class BusinessContext:
    protocol: str
    phase: str
    principal_id: str | None = None
    tenant_id: str | None = None
    session_id: str | None = None
    provenance: str = "anonymous"
    attributes: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class Rejected:
    code: str
    message: str = ""


@dataclass(frozen=True, slots=True)
class ResourceQuery:
    limit: int = 100


@dataclass(frozen=True, slots=True)
class ConnectionQuery(ResourceQuery):
    connection_id: str | None = None
    session_id: str | None = None


@dataclass(frozen=True, slots=True)
class SessionQuery(ResourceQuery):
    connection_id: str | None = None
    session_id: str | None = None


@dataclass(frozen=True, slots=True)
class RecipientQuery(ResourceQuery):
    connection_id: str | None = None
    session_id: str | None = None
    protocol: str | None = None


@dataclass(frozen=True, slots=True)
class TargetQuery(ResourceQuery):
    instance_id: str | None = None


@dataclass(frozen=True, slots=True)
class ConnectionResourceView:
    connection_id: str
    session_id: str | None = None
    app_id: str | None = None
    agent_mode: str | None = None
    agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class SessionResourceView:
    session_id: str
    connection_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RecipientResourceView:
    protocol: str
    recipient_id: str
    session_id: str | None = None


@dataclass(frozen=True, slots=True)
class TargetResourceView:
    instance_id: str
    agent_type: str
    status: str


@dataclass(frozen=True, slots=True)
class ConnectionPage:
    items: tuple[ConnectionResourceView, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class SessionPage:
    items: tuple[SessionResourceView, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class RecipientPage:
    items: tuple[RecipientResourceView, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class TargetPage:
    items: tuple[TargetResourceView, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class Dropped:
    reason: str = ""


@dataclass(frozen=True, slots=True)
class DirectResponse:
    value: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class DirectValue:
    value: Any


@dataclass(frozen=True, slots=True)
class AdmissionInput:
    context: BusinessContext
    intent: str
    attributes: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class Admitted:
    attributes: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class IdentityInput:
    context: BusinessContext
    provider: str
    hint: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class IdentityVerifyInput:
    context: BusinessContext
    provider: str
    credential_ref: str | None = None


@dataclass(frozen=True, slots=True)
class VerifiedEvidence:
    provider: str
    subject: str
    claims: Mapping[str, Any] = field(default_factory=_mapping)
    provenance: str = "verified"


@dataclass(frozen=True, slots=True)
class ResolvedPrincipal:
    principal_id: str
    tenant_id: str | None = None
    provenance: str = "extension"
    attributes: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class AnonymousPrincipal:
    attributes: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class SessionBindInput:
    context: BusinessContext
    intent: str
    session_id: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class BoundSession:
    session_id: str
    created: bool = False
    metadata: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class BusinessMessage:
    text: str = ""
    parts: tuple[Any, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class NormalizeInput:
    context: BusinessContext
    message: BusinessMessage


@dataclass(frozen=True, slots=True)
class NormalizedMessages:
    messages: tuple[BusinessMessage, ...]


@dataclass(frozen=True, slots=True)
class AuthorizationInput:
    context: BusinessContext
    action: str
    resource: Mapping[str, Any]
    attributes: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class Authorized:
    reason: str = ""


@dataclass(frozen=True, slots=True)
class MethodRouteInput:
    context: BusinessContext
    method: str
    params: Mapping[str, Any]
    envelope: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class LocalRoute:
    method: str
    params: Mapping[str, Any]
    executor: str


@dataclass(frozen=True, slots=True)
class SouthboundRoute:
    method: str
    params: Mapping[str, Any]
    continue_local: bool = False


@dataclass(frozen=True, slots=True)
class TargetSpec:
    instance_id: str | None = None
    service_url: str | None = None
    transport: str | None = None
    credential_ref: str | None = None
    attributes: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class TargetRef:
    token: str


@dataclass(frozen=True, slots=True)
class TargetInput:
    context: BusinessContext
    purpose: str
    target: TargetSpec | None = None
    create: bool = True


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    target: TargetSpec
    reference: TargetRef


@dataclass(frozen=True, slots=True)
class DispatchInput:
    context: BusinessContext
    method: str
    params: Mapping[str, Any]
    mode: str = "unary"
    target: TargetSpec | None = None
    timeout: float | None = None
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class UnaryResult:
    value: Any


@dataclass(frozen=True, slots=True)
class EventStreamResult:
    stream: Any


@dataclass(frozen=True, slots=True)
class CancelInput:
    context: BusinessContext
    source: str
    run_id: str | None = None
    request_id: str | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Cancelled:
    targets: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class AlreadyTerminal:
    run_id: str | None = None


@dataclass(frozen=True, slots=True)
class CancelNotFound:
    run_id: str | None = None


class FileOperation(StrEnum):
    STAT = "stat"
    LIST = "list"
    UPLOAD = "upload"
    DOWNLOAD = "download"
    READ = "read"
    WRITE = "write"
    DELETE = "delete"


@dataclass(frozen=True, slots=True)
class FileInput:
    context: BusinessContext
    operation: FileOperation | str
    path: str
    content: Any = None
    options: Mapping[str, Any] = field(default_factory=_mapping)
    target: TargetSpec | None = None


@dataclass(frozen=True, slots=True)
class FileStat:
    metadata: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class FileEntries:
    entries: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, slots=True)
class FileRead:
    content: Any
    metadata: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class FileWritten:
    path: str
    metadata: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class FileMutation:
    path: str
    operation: FileOperation | str


@dataclass(frozen=True, slots=True)
class SignedAccess:
    url: str
    metadata: Mapping[str, Any] = field(default_factory=_mapping)


class ControlOperation(StrEnum):
    AGENT_LIST = "3rdagent.list"
    AGENT_SWITCH = "3rdagent.switch"
    PATH_SELECT_DIRECTORY = "path.select_directory"
    WORKSPACE_ENTRIES_DELETE = "workspace.entries.delete"
    BROWSER_RUNTIME_RESTART = "browser.runtime_restart"


@dataclass(frozen=True, slots=True)
class ControlInput:
    context: BusinessContext
    operation: ControlOperation | str
    args: Mapping[str, Any] = field(default_factory=_mapping)
    target: TargetSpec | None = None


@dataclass(frozen=True, slots=True)
class ControlValue:
    value: Any


@dataclass(frozen=True, slots=True)
class ControlApplied:
    state: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class RecipientSpec:
    protocol: str
    recipient_id: str
    thread_id: str | None = None
    attributes: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class ProjectInput:
    context: BusinessContext
    event: str
    payload: Any
    recipient: RecipientSpec


@dataclass(frozen=True, slots=True)
class ProtocolFrame:
    event: str
    payload: Any


@dataclass(frozen=True, slots=True)
class ProjectedFrames:
    frames: tuple[ProtocolFrame, ...]


@dataclass(frozen=True, slots=True)
class DeliveryInput:
    context: BusinessContext
    event: str
    payload: Any
    targets: tuple[RecipientSpec, ...] = ()
    options: Mapping[str, Any] = field(default_factory=_mapping)


@dataclass(frozen=True, slots=True)
class DeliveryReceipt:
    sent: int = 0
    failures: tuple[Rejected, ...] = ()


@dataclass(frozen=True, slots=True)
class DeliveryPlan:
    targets: tuple[RecipientSpec, ...]
    deduplication_key: str | None = None


AdmissionResult = Admitted | Rejected
IdentityResult = ResolvedPrincipal | AnonymousPrincipal | Rejected
SessionBindResult = BoundSession | Rejected
NormalizeResult = NormalizedMessages | DirectResponse | Dropped | Rejected
AuthorizationResult = Authorized | Rejected
MethodRouteResult = LocalRoute | SouthboundRoute | DirectValue | Rejected
TargetResult = ResolvedTarget | Rejected
DispatchResult = UnaryResult | EventStreamResult | Rejected
CancelResult = Cancelled | AlreadyTerminal | CancelNotFound | Rejected
FileResult = FileStat | FileEntries | FileRead | FileWritten | FileMutation | SignedAccess | Rejected
ControlResult = ControlValue | ControlApplied | Rejected
ProjectResult = ProjectedFrames | Dropped | Rejected
DeliveryResult = DeliveryPlan | Dropped | Rejected

EVENT_MESSAGE_NORMALIZE = "gateway.message_normalize"
# Event type -> (input model, allowed result types) used by business event validation.
EVENT_CONTRACTS = {
    "gateway.admission_decide": (AdmissionInput, (Admitted, Rejected)),
    "gateway.identity_resolve": (IdentityInput, (ResolvedPrincipal, AnonymousPrincipal, Rejected)),
    "gateway.session_bind_decide": (SessionBindInput, (BoundSession, Rejected)),
    EVENT_MESSAGE_NORMALIZE: (NormalizeInput, (NormalizedMessages, DirectResponse, Dropped, Rejected)),
    "gateway.authorization_decide": (AuthorizationInput, (Authorized, Rejected)),
    "gateway.method_route": (MethodRouteInput, (LocalRoute, SouthboundRoute, DirectValue, Rejected)),
    "gateway.southbound_target": (TargetInput, (ResolvedTarget, Rejected)),
    "gateway.southbound_dispatch": (DispatchInput, (UnaryResult, EventStreamResult, Rejected)),
    "gateway.southbound_cancel": (CancelInput, (Cancelled, AlreadyTerminal, CancelNotFound, Rejected)),
    "gateway.southbound_file": (
        FileInput,
        (FileStat, FileEntries, FileRead, FileWritten, FileMutation, SignedAccess, Rejected),
    ),
    "gateway.southbound_control": (ControlInput, (ControlValue, ControlApplied, Rejected)),
    "gateway.event_project": (ProjectInput, (ProjectedFrames, Dropped, Rejected)),
    "gateway.delivery_decide": (DeliveryInput, (DeliveryPlan, Dropped, Rejected)),
}
