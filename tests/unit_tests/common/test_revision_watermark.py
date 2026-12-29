# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Versioned downlink frames must be admitted monotonically, per key."""

from __future__ import annotations

import pytest

from agent_gateway.common.revision_watermark import (
    RevisionWatermark,
    normalize_revision,
    read_revision,
)

_KEY = ("status", "chat.processing_status", "sess-1", "web")


class TestNormalizeRevision:
    @pytest.mark.parametrize("value", [0, 1, 42, 3.0, 0.0])
    def test_accepts_non_negative_whole_numbers(self, value: float) -> None:
        assert normalize_revision(value) == int(value)

    @pytest.mark.parametrize("value", [True, False, -1, -0.5, 1.5, "5", None, {}, [], float("nan")])
    def test_rejects_everything_else(self, value: object) -> None:
        assert normalize_revision(value) is None


class TestAdmit:
    def test_first_frame_always_admitted(self) -> None:
        assert RevisionWatermark().admit(_KEY, 7) is True

    def test_repeated_revision_dropped(self) -> None:
        watermark = RevisionWatermark()
        assert watermark.admit(_KEY, 5) is True
        assert watermark.admit(_KEY, 5) is False
        assert watermark.admit(_KEY, 5) is False

    def test_older_revision_dropped_newer_admitted(self) -> None:
        watermark = RevisionWatermark()
        assert watermark.admit(_KEY, 5) is True
        assert watermark.admit(_KEY, 4) is False
        assert watermark.admit(_KEY, 6) is True
        assert watermark.peek(_KEY) == 6

    def test_gaps_are_fine(self) -> None:
        watermark = RevisionWatermark()
        assert watermark.admit(_KEY, 5) is True
        assert watermark.admit(_KEY, 9) is True

    def test_missing_revision_admitted_without_advancing(self) -> None:
        watermark = RevisionWatermark()
        assert watermark.admit(_KEY, 5) is True
        assert watermark.admit(_KEY, None) is True
        assert watermark.admit(_KEY, None) is True
        assert watermark.peek(_KEY) == 5
        # 未被无版本帧污染：4 仍然被判定为旧帧。
        assert watermark.admit(_KEY, 4) is False

    def test_distinct_keys_are_independent(self) -> None:
        watermark = RevisionWatermark()
        other_scope = ("status", "chat.processing_status", "sess-1", "feishu")
        other_event = ("status", "runtime.snapshot", "sess-1", "web")
        assert watermark.admit(_KEY, 10) is True
        assert watermark.admit(other_scope, 1) is True
        assert watermark.admit(other_event, 1) is True

    def test_capacity_evicts_least_recently_used(self) -> None:
        watermark = RevisionWatermark(capacity=2)
        assert watermark.admit(("a",), 1) is True
        assert watermark.admit(("b",), 1) is True
        assert watermark.admit(("c",), 1) is True
        assert len(watermark) == 2
        assert watermark.peek(("a",)) is None
        # 被淘汰的 key 重新变成首次，不残留旧水位。
        assert watermark.admit(("a",), 1) is True

    def test_capacity_must_be_positive(self) -> None:
        with pytest.raises(ValueError):
            RevisionWatermark(capacity=0)

    def test_clear_drops_every_watermark(self) -> None:
        watermark = RevisionWatermark()
        watermark.admit(_KEY, 3)
        watermark.clear()
        assert len(watermark) == 0
        assert watermark.admit(_KEY, 1) is True


class TestReadRevision:
    def test_prefers_canonical_field(self) -> None:
        payload = {"runtime_state_revision": 12, "revision": 3}
        assert read_revision(payload) == 12

    def test_falls_back_to_bare_alias(self) -> None:
        assert read_revision({"revision": 3}) == 3

    def test_falls_back_to_metadata_copy(self) -> None:
        assert read_revision({}, {"runtime_state_revision": 8}) == 8

    def test_payload_wins_over_metadata(self) -> None:
        assert read_revision({"runtime_state_revision": 9}, {"runtime_state_revision": 4}) == 9

    def test_goal_revision_is_not_a_session_revision(self) -> None:
        assert read_revision({"goal_revision": 4}) is None

    def test_non_numeric_bare_alias_is_ignored(self) -> None:
        assert read_revision({"revision": "deadbeef"}) is None
        assert read_revision({}, None) is None
