# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""XiaoYi Formatter - 消息格式化和发送模块。
基于 TypeScript formatter.ts 实现。
"""

import json
from typing import Any

from e2a.message import EventType


# ==================== A2A Protocol Builders ====================

def _build_agent_response_wrapper(
    agent_id: str,
    session_id: str,
    task_id: str,
    response_body: dict[str, Any],
) -> dict[str, Any]:
    """
    构建 agent_response 包装消息（A2A 格式）。

    Args:
        agent_id: Agent ID
        session_id: Session ID
        task_id: Task ID
        response_body: JSON-RPC 响应体

    Returns:
        dict: agent_response 包装的消息
    """
    return {
        "msgType": "agent_response",
        "agentId": agent_id,
        "sessionId": session_id,
        "taskId": task_id,
        "msgDetail": json.dumps(response_body, ensure_ascii=False),
    }


def _build_json_rpc_response(
    message_id: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    """
    构建 JSON-RPC 2.0 响应。

    Args:
        message_id: 消息 ID
        result: 结果对象

    Returns:
        dict: JSON-RPC 2.0 响应
    """
    return {
        "jsonrpc": "2.0",
        "id": message_id,
        "result": result,
    }


def build_status_update_response(
    task_id: str,
    text: str,
    state: str,
) -> dict[str, Any]:
    """
    构建 A2A status-update 事件。

    Args:
        task_id: Task ID
        text: 状态文本
        state: 状态值

    Returns:
        dict: status-update 事件
    """
    return {
        "taskId": task_id,
        "kind": "status-update",
        "final": False,
        "status": {
            "message": {
                "role": "agent",
                "parts": [
                    {
                        "kind": "text",
                        "text": text,
                    },
                ],
            },
            "state": state,
        },
    }


def build_clear_context_response() -> dict[str, Any]:
    """
    构建 clearContext 响应。

    Returns:
        dict: clearContext 响应
    """
    return {
        "status": {
            "state": "cleared",
        },
        "error": {
            "code": 0,
            "message": "",
        },
    }


def build_tasks_cancel_response(task_id: str) -> dict[str, Any]:
    """
    构建 tasks/cancel 响应。

    Args:
        task_id: Task ID

    Returns:
        dict: tasks/cancel 响应
    """
    return {
        "id": task_id,
        "status": {
            "state": "canceled",
        },
        "error": {
            "code": 0,
            "message": "",
        },
    }


# ==================== Message Part Builders ====================

def build_text_part(text: str) -> dict[str, Any]:
    """
    构建文本消息部分。

    Args:
        text: 文本内容

    Returns:
        dict: 文本消息部分
    """
    return {
        "kind": "text",
        "text": text,
    }


def build_reasoning_text_part(text: str) -> dict[str, Any]:
    """
    构建推理文本消息部分（reasoningText）。

    Args:
        text: 推理文本内容

    Returns:
        dict: 推理文本消息部分
    """
    return {
        "kind": "reasoningText",
        "reasoningText": text,
    }


def build_command_part(command: dict[str, Any]) -> dict[str, Any]:
    """
    构建命令消息部分。

    Args:
        command: 命令对象

    Returns:
        dict: 命令消息部分
    """
    return {
        "kind": "data",
        "data": {
            "commands": [command],
        },
    }


# ==================== Event Type Utilities ====================

def should_send_as_status_update(event_type: EventType | None) -> bool:
    """
    判断是否应该作为 status update 发送。

    Args:
        event_type: 事件类型

    Returns:
        bool: 是否应该作为 status update 发送
    """
    if event_type is None:
        return False

    # Status update 用于以下事件：
    # - CHAT_TOOL_CALL: 工具调用
    # - CHAT_TOOL_RESULT: 工具结果
    # - CHAT_PROCESSING_STATUS: 处理状态
    status_events = {
        EventType.CHAT_TOOL_CALL,
        EventType.CHAT_TOOL_RESULT,
        EventType.CHAT_PROCESSING_STATUS,
    }

    return event_type in status_events


def get_status_state_for_event(event_type: EventType | None, payload: dict | None = None) -> str:
    """
    根据事件类型获取状态值。

    Args:
        event_type: 事件类型
        payload: 消息载荷

    Returns:
        str: 状态值
    """
    if event_type is None:
        return "unknown"

    if event_type == EventType.CHAT_PROCESSING_STATUS:
        if payload and isinstance(payload, dict):
            is_processing = payload.get("is_processing", True)
            return "working" if is_processing else "completed"
        return "working"

    status_map = {
        EventType.CHAT_TOOL_CALL: "working",
        EventType.CHAT_TOOL_RESULT: "working",
        EventType.CHAT_FINAL: "completed",
        EventType.CHAT_ERROR: "failed",
    }

    return status_map.get(event_type, "unknown")


def get_status_text_for_event(event_type: EventType | None, payload: dict | None = None) -> str:
    """
    根据事件类型获取状态文本。

    Args:
        event_type: 事件类型
        payload: 消息载荷

    Returns:
        str: 状态文本
    """
    if event_type is None:
        return "处理中"

    if payload and isinstance(payload, dict):
        if event_type == EventType.CHAT_TOOL_CALL:
            tool_call = payload.get("tool_call", {})
            if isinstance(tool_call, dict):
                tool_name = tool_call.get("name", "")
                if tool_name:
                    return f"正在使用工具：{tool_name}"
            return "正在使用工具..."
        if event_type == EventType.CHAT_TOOL_RESULT:
            tool_name = payload.get("tool_name", "")
            if tool_name:
                return f"工具 {tool_name} 执行完成"
            return "工具执行完成"
        if event_type == EventType.CHAT_PROCESSING_STATUS:
            is_processing = payload.get("is_processing", True)
            if is_processing:
                return "任务正在处理中，请稍后~"
            return "任务处理已完成~"
        content = payload.get("content", "")
        if isinstance(content, str) and content:
            return content
        if isinstance(content, dict):
            return content.get("output", "处理中")

    status_text_map = {
        EventType.CHAT_TOOL_CALL: "正在使用工具...",
        EventType.CHAT_TOOL_RESULT: "工具执行完成",
        EventType.CHAT_PROCESSING_STATUS: "任务正在处理中",
        EventType.CHAT_FINAL: "任务已完成",
        EventType.CHAT_ERROR: "处理失败，请稍后重试",
        EventType.CHAT_INTERRUPT_RESULT: "任务已中断",
    }

    return status_text_map.get(event_type, "处理中")
