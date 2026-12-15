# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Transport-independent message normalization contracts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class BusinessContext:
    protocol: str
    phase: str
    principal_id: str | None = None
    tenant_id: str | None = None
    session_id: str | None = None
    provenance: str = "anonymous"
    attributes: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Rejected:
    code: str
    message: str = ""


@dataclass(frozen=True, slots=True)
class Dropped:
    reason: str = ""


@dataclass(frozen=True, slots=True)
class DirectResponse:
    value: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class BusinessMessage:
    text: str = ""
    parts: tuple[Any, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class NormalizeInput:
    context: BusinessContext
    message: BusinessMessage


@dataclass(frozen=True, slots=True)
class NormalizedMessages:
    messages: tuple[BusinessMessage, ...]


EVENT_MESSAGE_NORMALIZE = "gateway.message_normalize"
# Event type -> (input model, allowed result types) used by business event validation.
EVENT_CONTRACTS = {
    EVENT_MESSAGE_NORMALIZE: (NormalizeInput, (NormalizedMessages, Rejected, Dropped, DirectResponse)),
}
