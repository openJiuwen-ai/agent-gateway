"""DingTalk cron originating-session binding (Issue #2449)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from agent_gateway.cron.dingtalk_routing import (
    build_dingtalk_cron_session_id_from_context,
    encode_dingtalk_cron_session_id,
    is_usable_dingtalk_staff_id,
    parse_dingtalk_cron_session_id,
    resolve_dingtalk_push_metadata,
)
from agent_gateway.cron.models import CronRunState
from agent_gateway.cron.scheduler import CronSchedulerService
from agent_gateway.cron.store import CronJobStore


def test_encode_parse_roundtrip_private() -> None:
    sid = encode_dingtalk_cron_session_id(
        sender_id="01686816272323644702",
        conversation_id="conv-a",
        conversation_type="1",
    )
    assert sid == "dingtalk::conv-a::01686816272323644702::1"
    assert parse_dingtalk_cron_session_id(sid) == {
        "dingtalk_sender_id": "01686816272323644702",
        "dingtalk_chat_id": "conv-a",
        "conversation_id": "conv-a",
        "conversation_type": "1",
    }


def test_encode_parse_roundtrip_group() -> None:
    sid = encode_dingtalk_cron_session_id(
        sender_id="01686816272323644702",
        conversation_id="group-1",
        conversation_type="2",
    )
    parsed = parse_dingtalk_cron_session_id(sid)
    assert parsed is not None
    assert parsed["conversation_type"] == "2"
    assert parsed["conversation_id"] == "group-1"


def test_internal_gateway_session_id_is_not_staff_id() -> None:
    assert not is_usable_dingtalk_staff_id("dingtalk_19fb740bf54_5d52cf")
    assert parse_dingtalk_cron_session_id("dingtalk_19fb740bf54_5d52cf") is None
    assert resolve_dingtalk_push_metadata("dingtalk_19fb740bf54_5d52cf") is None


def test_plain_staff_id_resolves_to_private_chat() -> None:
    assert resolve_dingtalk_push_metadata("01686816272323644702") == {
        "dingtalk_sender_id": "01686816272323644702",
        "conversation_type": "1",
    }


def test_build_from_context_ignores_internal_session_fallback() -> None:
    assert (
        build_dingtalk_cron_session_id_from_context(
            session_id="dingtalk_19fb740bf54_5d52cf",
            metadata={"conversation_id": "conv-a", "conversation_type": "1"},
        )
        is None
    )


def test_build_from_context_prefers_metadata_sender() -> None:
    sid = build_dingtalk_cron_session_id_from_context(
        session_id="dingtalk_19fb740bf54_5d52cf",
        metadata={
            "dingtalk_sender_id": "01686816272323644702",
            "conversation_id": "conv-a",
            "conversation_type": "1",
        },
    )
    assert sid == "dingtalk::conv-a::01686816272323644702::1"


class FakeMessageHandler:
    def __init__(self) -> None:
        self.published = []

    async def publish_robot_messages(self, msg):
        self.published.append(msg)


@pytest.mark.asyncio
async def test_reopened_group_job_keeps_original_recipient_after_private_message(tmp_path):
    from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect import DingTalkChannel

    path = tmp_path / "cron_jobs.json"
    binding = build_dingtalk_cron_session_id_from_context(
        session_id="dingtalk_internal",
        metadata={
            "dingtalk_chat_id": "origin-group",
            "dingtalk_sender_id": "creator",
            "conversation_type": "2",
        },
    )
    saved = await CronJobStore(path=path).create_job(
        name="group reminder", cron_expr="0 0 9 * * ? *", timezone="Asia/Shanghai",
        description="daily report", targets="dingtalk", session_id=binding,
    )
    reopened = CronJobStore(path=path)
    job = await reopened.get_job(saved.id)
    assert job is not None
    handler = FakeMessageHandler()
    scheduler = CronSchedulerService(store=reopened, agent_client=object(), message_handler=handler)
    run = CronRunState(
        job_id=job.id, run_id=f"{job.id}:1", wake_at_iso="t", push_at_iso="t",
        targets="dingtalk", session_id=job.session_id, status="succeeded", result_text="report",
    )
    latest = {"channels": {"dingtalk": {
        "last_sender_id": "other-user", "last_conversation_id": "private-chat",
        "last_conversation_type": "1",
    }}}
    with patch("agent_gateway.common.config.get_config_raw", return_value=latest):
        await scheduler._push_to_targets(job, run, text="report", is_placeholder=False)

    message, = handler.published
    channel = object.__new__(DingTalkChannel)
    assert channel._extract_receive_info(message) == ("origin-group", "2", "origin-group")


@pytest.mark.asyncio
async def test_push_prefers_bound_dingtalk_session_over_last_star(tmp_path) -> None:
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    job = await store.create_job(
        name="t1",
        cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai",
        description="reminder",
        targets="dingtalk",
        session_id="dingtalk::conv-a::01686816272323644702::1",
    )
    handler = FakeMessageHandler()
    svc = CronSchedulerService(
        store=store,
        agent_client=object(),
        message_handler=handler,
    )
    state = CronRunState(
        job_id=job.id,
        run_id=f"{job.id}:1",
        wake_at_iso="t",
        push_at_iso="t",
        targets="dingtalk",
        session_id=job.session_id,
        status="succeeded",
        result_text="hello from T1",
    )

    fake_cfg = {
        "channels": {
            "dingtalk": {
                "last_sender_id": "user-b",
                "last_conversation_id": "conv-b-group",
                "last_conversation_type": "2",
            }
        }
    }
    with patch("agent_gateway.common.config.get_config_raw", return_value=fake_cfg):
        await svc._push_to_targets(job, state, text="hello from T1", is_placeholder=False)

    assert len(handler.published) == 1
    msg = handler.published[0]
    assert msg.metadata["dingtalk_sender_id"] == "01686816272323644702"
    assert msg.metadata["conversation_id"] == "conv-a"
    assert msg.metadata["conversation_type"] == "1"


@pytest.mark.asyncio
async def test_push_internal_session_id_falls_back_to_last_star(tmp_path) -> None:
    """Regression: dingtalk_… must not become userIds (staffId.notExisted)."""
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    job = await store.create_job(
        name="t1",
        cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai",
        description="reminder",
        targets="dingtalk",
        session_id="dingtalk_19fb740bf54_5d52cf",
    )
    handler = FakeMessageHandler()
    svc = CronSchedulerService(
        store=store,
        agent_client=object(),
        message_handler=handler,
    )
    state = CronRunState(
        job_id=job.id,
        run_id=f"{job.id}:1",
        wake_at_iso="t",
        push_at_iso="t",
        targets="dingtalk",
        session_id=job.session_id,
        status="succeeded",
        result_text="hello",
    )
    fake_cfg = {
        "channels": {
            "dingtalk": {
                "last_sender_id": "01686816272323644702",
                "last_conversation_id": "cid-group",
                "last_conversation_type": "2",
            }
        }
    }
    with patch("agent_gateway.common.config.get_config_raw", return_value=fake_cfg):
        await svc._push_to_targets(job, state, text="hello", is_placeholder=False)

    msg = handler.published[0]
    assert msg.metadata["dingtalk_sender_id"] == "01686816272323644702"
    assert msg.metadata["conversation_id"] == "cid-group"
    assert msg.metadata["conversation_type"] == "2"
    assert msg.metadata["dingtalk_sender_id"] != "dingtalk_19fb740bf54_5d52cf"
