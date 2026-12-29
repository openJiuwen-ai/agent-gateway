# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import dataclasses
from typing import get_args

import pytest

from agent_gateway.extensions_v2.business_models import (
    EVENT_CONTRACTS,
    EVENT_MESSAGE_NORMALIZE,
    EVENT_SOUTHBOUND_CONTROL,
    AdmissionInput,
    Admitted,
    AnonymousPrincipal,
    AuthorizationInput,
    Authorized,
    BoundSession,
    BusinessContext,
    CancelInput,
    CancelNotFound,
    Cancelled,
    ControlApplied,
    ControlInput,
    ControlValue,
    DeliveryInput,
    DeliveryPlan,
    DirectResponse,
    DirectValue,
    DispatchInput,
    Dropped,
    EventStreamResult,
    FileInput,
    FileOperation,
    IdentityInput,
    LocalRoute,
    MethodRouteInput,
    NormalizeInput,
    NormalizedMessages,
    ProjectInput,
    ProjectedFrames,
    Rejected,
    ResolvedPrincipal,
    ResolvedTarget,
    SessionBindInput,
    SignedAccess,
    SouthboundRoute,
    TargetInput,
    UnaryResult,
    AlreadyTerminal,
    ConnectionPage,
    ConnectionQuery,
    FileEntries,
    FileMutation,
    FileRead,
    FileStat,
    FileWritten,
    ResourceQuery,
    TargetQuery,
)

EXPECTED_EVENTS = {
    "gateway.admission_decide",
    "gateway.identity_resolve",
    "gateway.session_bind_decide",
    EVENT_MESSAGE_NORMALIZE,
    "gateway.authorization_decide",
    "gateway.method_route",
    "gateway.southbound_target",
    "gateway.southbound_dispatch",
    "gateway.southbound_cancel",
    "gateway.southbound_file",
    EVENT_SOUTHBOUND_CONTROL,
    "gateway.event_project",
    "gateway.delivery_decide",
}


def test_event_contracts_cover_all_boundaries():
    assert set(EVENT_CONTRACTS) == EXPECTED_EVENTS
    for input_model, result_types in EVENT_CONTRACTS.values():
        assert isinstance(input_model, type)
        assert all(isinstance(result_type, type) for result_type in result_types)


def test_message_normalize_contract_is_unchanged():
    input_model, result_types = EVENT_CONTRACTS[EVENT_MESSAGE_NORMALIZE]
    assert input_model is NormalizeInput
    assert set(result_types) == {NormalizedMessages, DirectResponse, Dropped, Rejected}


def test_southbound_control_uses_event_constant():
    assert EVENT_SOUTHBOUND_CONTROL == "gateway.southbound_control"
    assert EVENT_SOUTHBOUND_CONTROL in EVENT_CONTRACTS


def test_file_operation_reuses_southbound_contract_enum():
    from agent_gateway.southbound.contracts import FileOperation as SouthboundFileOperation

    assert FileOperation is SouthboundFileOperation
    assert {operation.value for operation in FileOperation} == {
        "stat", "list", "upload", "download", "read", "write", "delete",
    }


@pytest.mark.parametrize(
    ("event_type", "input_model"),
    [
        ("gateway.admission_decide", AdmissionInput),
        ("gateway.identity_resolve", IdentityInput),
        ("gateway.session_bind_decide", SessionBindInput),
        ("gateway.authorization_decide", AuthorizationInput),
        ("gateway.method_route", MethodRouteInput),
        ("gateway.southbound_target", TargetInput),
        ("gateway.southbound_dispatch", DispatchInput),
        ("gateway.southbound_cancel", CancelInput),
        ("gateway.southbound_file", FileInput),
        (EVENT_SOUTHBOUND_CONTROL, ControlInput),
        ("gateway.event_project", ProjectInput),
        ("gateway.delivery_decide", DeliveryInput),
    ],
)
def test_event_input_models_are_bound(event_type, input_model):
    assert EVENT_CONTRACTS[event_type][0] is input_model


def test_result_types_match_boundary_expectations():
    expected = {
        "gateway.admission_decide": {Admitted, Rejected},
        "gateway.identity_resolve": {ResolvedPrincipal, AnonymousPrincipal, Rejected},
        "gateway.session_bind_decide": {BoundSession, Rejected},
        "gateway.authorization_decide": {Authorized, Rejected},
        "gateway.method_route": {LocalRoute, SouthboundRoute, DirectValue, Rejected},
        "gateway.southbound_target": {ResolvedTarget, Rejected},
        "gateway.southbound_dispatch": {UnaryResult, EventStreamResult, Rejected},
        "gateway.southbound_cancel": {Cancelled, AlreadyTerminal, CancelNotFound, Rejected},
        "gateway.southbound_file": {
            FileStat, FileEntries, FileRead, FileWritten, FileMutation, SignedAccess, Rejected,
        },
        EVENT_SOUTHBOUND_CONTROL: {ControlValue, ControlApplied, Rejected},
        "gateway.event_project": {ProjectedFrames, Dropped, Rejected},
        "gateway.delivery_decide": {DeliveryPlan, Dropped, Rejected},
    }
    for event_type, result_types in expected.items():
        assert set(EVENT_CONTRACTS[event_type][1]) == result_types


def test_contract_dataclasses_are_frozen():
    principal = ResolvedPrincipal(principal_id="user-1")
    with pytest.raises(dataclasses.FrozenInstanceError):
        principal.principal_id = "user-2"


def test_direct_response_text_and_method_route_payload_are_separate():
    response = DirectResponse("answer", reason="extension")
    assert response.value == "answer"
    payload = DirectValue({"event": "done"})
    assert payload.value == {"event": "done"}


def test_resource_queries_are_distinct_contracts():
    assert ConnectionQuery is not ResourceQuery
    assert TargetQuery is not ConnectionQuery
    assert issubclass(ConnectionQuery, ResourceQuery)
    assert {field.name for field in dataclasses.fields(ConnectionQuery)} == {
        "limit", "connection_id", "session_id",
    }
    assert {field.name for field in dataclasses.fields(TargetQuery)} == {"limit", "instance_id"}
    assert ConnectionQuery().limit == 100
    assert TargetQuery(instance_id="instance-1").instance_id == "instance-1"
    with pytest.raises(TypeError):
        TargetQuery(session_id="s")
    assert ConnectionPage(items=()).next_cursor is None


def test_business_context_defaults_are_independent():
    first = BusinessContext("web", "inbound")
    second = BusinessContext("web", "inbound")
    assert first.attributes == {}
    assert first.attributes is not second.attributes


def test_result_union_contains_declared_types():
    from agent_gateway.extensions_v2 import business_models

    assert set(get_args(business_models.FileResult)) == {
        FileStat, FileEntries, FileRead, FileWritten, FileMutation, SignedAccess, Rejected,
    }
