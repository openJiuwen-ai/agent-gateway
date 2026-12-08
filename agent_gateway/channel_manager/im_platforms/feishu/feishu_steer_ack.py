# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""飞书渠道中途输入（steer）回执。

执行机对已并入当前运行的补充输入只回 ``runtime.accepted`` 事件，不带任何
正文分片；渠道侧若按空内容丢弃，发送方无法确认消息是否送达。本模块提供
判定与回执卡片构造，供渠道发送入口使用。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)

#: 执行机标记「输入已并入当前运行」的边界值
#:
#: 契约来源：执行机在 ``runtime.accepted`` 上以 ``payload.input_boundary`` 区分
#: 输入落点，``stream`` 表示并入进行中的流式运行（steer）。该字段由上游定义、
#: 本仓无法编译期校验，故读入侧统一做规范化＋未知值留痕：
#: - 大小写/首尾空白容错（上游不同语言实现序列化口径不一）；
#: - 未知非空边界（既非 stream、也非空）按「非 steer」处理并 WARNING 一次，
#:   既不静默失效，也禁止把未来新增边界误判成 steer 而多发回执。
STEER_INPUT_BOUNDARY = "stream"

STEER_ACK_TEXT = "已收到，已并入当前执行中的任务，完成后一并回复。"


def _normalize_boundary(raw: Any) -> str:
    """规范化 ``input_boundary``：只接受字符串，去首尾空白并小写。"""
    if not isinstance(raw, str):
        return ""
    return raw.strip().lower()


def is_steer_ack(event_name: str, payload: Mapping[str, Any] | None) -> bool:
    """判断事件是否为 steer 中途输入的回执。

    普通请求的 ``runtime.accepted`` 不带 ``input_boundary``，不应触发回执；
    未知非空边界按非 steer 处理并留 WARNING（契约漂移可见，不静默吞）。
    """
    if event_name != "runtime.accepted":
        return False
    if not isinstance(payload, Mapping):
        return False
    boundary = _normalize_boundary(payload.get("input_boundary"))
    if not boundary:
        return False
    if boundary == STEER_INPUT_BOUNDARY:
        return True
    logger.warning(
        "[steer-ack] unknown input_boundary=%r (expected %r); "
        "treated as non-steer, no ack sent",
        payload.get("input_boundary"), STEER_INPUT_BOUNDARY,
    )
    return False


def build_steer_ack_card(text: str = STEER_ACK_TEXT) -> str:
    """构造 steer 回执卡片（飞书 interactive 消息体 JSON）。"""
    card = {
        "config": {"wide_screen_mode": True},
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": text}},
        ],
    }
    return json.dumps(card, ensure_ascii=False)
