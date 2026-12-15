from typing import Any

import pytest

from agent_gateway.common.cron_team_completion import (
    apply_cron_team_round_event,
    cron_team_round_should_end,
    new_cron_team_round_state,
)


def _workflow(run_id: str, status: str) -> dict[str, Any]:
    return {"event_type": "workflow.updated", "workflow": {"id": run_id, "status": status}}


@pytest.mark.parametrize("chunk_complete", [False, True])
@pytest.mark.parametrize("last_status", ["completed", "failed", "stopped", "paused"])
def test_parallel_workflows_require_a_fresh_final_after_the_last_run(
    chunk_complete: bool,
    last_status: str,
) -> None:
    state = new_cron_team_round_state()
    for event in (
        _workflow("greeting", "running"),
        _workflow("slides", "running"),
        _workflow("greeting", "completed"),
        {"event_type": "chat.final", "content": "Greeting ready."},
        _workflow("slides", last_status),
    ):
        apply_cron_team_round_event(state, event)
        assert not cron_team_round_should_end(state, chunk_complete=chunk_complete)

    apply_cron_team_round_event(state, {"event_type": "chat.final", "content": "Round summary."})
    assert cron_team_round_should_end(state, chunk_complete=chunk_complete)


@pytest.mark.parametrize(
    ("start", "finish"),
    [
        (
            {"event_type": "team.task", "event": {"type": "team.task.created", "task_id": "slides"}},
            {"event_type": "team.task", "event": {"type": "team.task.cancelled", "task_id": "slides"}},
        ),
        (
            {"event_type": "team.member", "event": {
                "type": "team.member.status_changed", "member_id": "designer", "new_status": "busy",
            }},
            {"event_type": "team.member", "event": {
                "type": "team.member.status_changed", "member_id": "designer", "new_status": "idle",
            }},
        ),
        (
            {"event_type": "chat.tool_call", "tool_call_id": "render"},
            {"event_type": "chat.tool_result", "tool_call_id": "render"},
        ),
        (_workflow("slides", "running"), _workflow("slides", "completed")),
    ],
    ids=["task", "member", "leader-tool", "resumed-workflow"],
)
def test_new_work_invalidates_previous_workflow_final(start: dict[str, Any], finish: dict[str, Any]) -> None:
    state = new_cron_team_round_state()
    apply_cron_team_round_event(state, _workflow("greeting", "completed"))
    apply_cron_team_round_event(state, _workflow("slides", "paused"))
    apply_cron_team_round_event(state, {"event_type": "chat.final", "content": "Greeting ready."})
    assert cron_team_round_should_end(state)

    for event in (start, {"event_type": "chat.final", "content": "Working on slides."}, finish):
        apply_cron_team_round_event(state, event)
        assert not cron_team_round_should_end(state)

    apply_cron_team_round_event(state, {"event_type": "chat.final", "content": "Round summary."})
    assert cron_team_round_should_end(state)


@pytest.mark.parametrize("task_type", ["team.task.started", "team.task.claimed"])
def test_resumed_task_requires_completion_and_a_new_summary(task_type: str) -> None:
    state = new_cron_team_round_state()
    apply_cron_team_round_event(state, _workflow("greeting", "completed"))
    apply_cron_team_round_event(state, {"event_type": "chat.final", "content": "Greeting ready."})
    for event in (
        {
            "event_type": "team.task",
            "event": {"type": task_type, "task_id": "slides", "status": "in_progress"},
        },
        {"event_type": "chat.final", "content": "Slides still running."},
        {"event_type": "team.task", "event": {"type": "team.task.completed", "task_id": "slides"}},
    ):
        apply_cron_team_round_event(state, event)
        assert not cron_team_round_should_end(state)

    apply_cron_team_round_event(state, {"event_type": "chat.final", "content": "Greeting and slides ready."})
    assert cron_team_round_should_end(state)


@pytest.mark.parametrize("task_type", ["team.task.created", "team.task.started", "team.task.claimed"])
def test_paused_workflow_is_not_blocked_by_its_mirrored_tasks_and_members(task_type: str) -> None:
    state = new_cron_team_round_state()
    for event in (
        _workflow("slides", "running"),
        {
            "event_type": "team.task",
            "event": {"type": task_type, "task_id": "phase", "workflow_run_id": "slides"},
        },
        {
            "event_type": "team.member",
            "event": {
                "type": "team.member.status_changed",
                "member_id": "worker",
                "new_status": "busy",
                "workflow_run_id": "slides",
            },
        },
        _workflow("greeting", "completed"),
        _workflow("slides", "paused"),
        {"event_type": "chat.final", "content": "Greeting ready. Slides paused."},
    ):
        apply_cron_team_round_event(state, event)
    assert cron_team_round_should_end(state)


def test_explicit_team_completion_overrides_stale_workflow_state() -> None:
    state = new_cron_team_round_state()
    apply_cron_team_round_event(state, _workflow("slides", "running"))
    apply_cron_team_round_event(state, {"event_type": "chat.final", "content": "Round summary."})
    assert not cron_team_round_should_end(state)
    apply_cron_team_round_event(state, {"event_type": "team.completed"})
    assert cron_team_round_should_end(state)
