"""Translate the new user input or complete tool batch to generic E2A params."""

from __future__ import annotations

from typing import Any

from ag_ui.core import RunAgentInput
from pydantic import ValidationError

from agent_gateway.extensions_v2.business_models import BusinessMessage, NormalizedMessages

from .store import AGUIError


def validate_run(run: RunAgentInput) -> None:
    if not run.thread_id.strip() or not run.run_id.strip():
        raise AGUIError("threadId and runId must be non-empty")
    if run.protocol_version not in (None, "1.0"):
        raise AGUIError("only AG-UI 1.0 is supported", "UNSUPPORTED_PROTOCOL")
    if run.resume:
        raise AGUIError("interrupt/resume is not supported", "UNSUPPORTED_RESUME")
    ids = [m.id for m in run.messages]
    if any(not value.strip() for value in ids) or len(ids) != len(set(ids)):
        raise AGUIError("message IDs must be non-empty and unique")
    names = [tool.name for tool in run.tools or []]
    if any(not name.strip() for name in names) or len(names) != len(set(names)):
        raise AGUIError("tool names must be non-empty and unique")


def input_message(run: RunAgentInput) -> BusinessMessage:
    """Expose the complete wire input before conversion to host parameters."""
    raw = run.model_dump(by_alias=True, exclude_unset=True)
    for name in run.model_fields_set:
        field = type(run).model_fields[name]
        alias = field.alias or name
        if alias not in raw:
            raw[alias] = getattr(run, name)
    last = run.messages[-1] if run.messages else None
    content = getattr(last, "content", "")
    return BusinessMessage(
        text=content if isinstance(content, str) else "",
        parts=tuple(part.model_dump(by_alias=True) for part in content) if isinstance(content, list) else (),
        metadata={"run": raw},
    )


def _validated_run(raw: Any) -> RunAgentInput:
    """Parse a run payload, reporting malformed content as a client error.

    The overlay path lets an extension rewrite the user message, so the raw
    payload may no longer match the AG-UI schema.  Surfacing that as 400 keeps
    a bad handler result from being reported as an internal gateway failure.
    """
    try:
        return RunAgentInput.model_validate(raw)
    except ValidationError as exc:
        raise AGUIError("invalid run payload", "BAD_REQUEST") from exc


def _text_parts(parts: tuple[dict[str, Any], ...]) -> list[dict[str, Any]]:
    """Reject non-text parts before they are folded into the wire content.

    Overlay input bypasses ``assemble_input``, so validate it against the same
    text-only contract instead of letting unsupported parts reach the run.
    """
    for part in parts:
        if not isinstance(part, dict) or part.get("type") != "text" or not isinstance(part.get("text"), str):
            raise AGUIError("only normalized text parts are supported", "NOT_SUPPORTED")
    return list(parts)


def normalize_input(
    message: BusinessMessage,
    thread: dict[str, Any],
) -> NormalizedMessages:
    """Convert AG-UI messages, preserving the complete pending-tool contract."""
    raw_run = message.metadata.get("run") if isinstance(message.metadata, dict) else None
    if not isinstance(raw_run, dict):
        # 扩展可以构造任意 BusinessMessage；缺少 run 元数据属于客户端错误，
        # 不能以 KeyError 形式变成 500。
        raise AGUIError("normalization input missing run payload", "BAD_REQUEST")
    run = _validated_run(raw_run)
    if run.messages and run.messages[-1].role == "user":
        original = run.messages[-1].content
        native_text = original if isinstance(original, str) else ""
        native_parts = tuple(
            part.model_dump(by_alias=True) for part in original
        ) if isinstance(original, list) else ()
        # 原生路径传入的消息与原始 run 一致时不做改写，保留既有的校验顺序与
        # 错误契约（例如非文本 parts 仍由历史校验之后的 user 文本检查拒绝）。
        if message.text != native_text or tuple(message.parts) != native_parts:
            # 与 assemble_input 保持一致：text 在前、parts 随后拼接，避免同一个
            # BusinessMessage 在原生路径和扩展接管路径下得到不同的用户文本。
            overlay: str | list[dict[str, Any]] | None = None
            if message.text and message.parts:
                overlay = [{"type": "text", "text": message.text}, *_text_parts(message.parts)]
            elif message.parts:
                overlay = _text_parts(message.parts)
            elif message.text:
                overlay = message.text
            else:
                # 原始用户文本非空而改写结果为空时，明确覆盖为空内容，
                # 交给后续非空校验以 EMPTY_INPUT 拒绝，避免静默保留原始输入。
                overlay = ""
            if isinstance(overlay, str):
                run.messages[-1].content = overlay
            elif overlay is not None:
                raw = {**raw_run, "messages": [
                    *raw_run["messages"][:-1],
                    {**raw_run["messages"][-1], "content": overlay},
                ]}
                run = _validated_run(raw)
    validate_run(run)
    synced = thread["messages"]
    if len(run.messages) < len(synced):
        raise AGUIError("client history is missing messages", "HISTORY_MISMATCH", 409)
    for old, supplied in zip(synced, run.messages):
        if old["id"] != supplied.id or old["role"] != supplied.role:
            raise AGUIError("client history IDs or order changed", "HISTORY_MISMATCH", 409)
    tail = list(run.messages[len(synced):])
    user = tail.pop() if tail and tail[-1].role == "user" else None
    if user is not None:
        if isinstance(user.content, str):
            text = user.content
        elif all(part.type == "text" for part in user.content):
            text = "".join(part.text for part in user.content)
        else:
            raise AGUIError("only text user messages are supported")
        if not text.strip():
            raise AGUIError("only non-empty text user messages are supported", "EMPTY_INPUT")
    if any(message.role != "tool" for message in tail):
        raise AGUIError("expected one text user message or a complete tool result batch")
    if tail and user is not None:
        raise AGUIError("submit tool results alone; send new user input in a later run",
                        "UNSUPPORTED_MIXED_INPUT")
    pending = {call["id"] for call in thread["pending"]}
    result_ids = [message.tool_call_id for message in tail]
    duplicates = len(result_ids) != len(set(result_ids))
    # 终端短路同样不能消费宿主仍在等待的工具批：网关无法通知宿主取消中断，
    # 只接受完整一批，由调用方在有 pending 时拒绝短路。
    if duplicates or set(result_ids) != pending:
        raise AGUIError("tool results must match the entire pending batch", "TOOL_RESULTS_MISMATCH", 409)
    if pending and "state" not in run.model_fields_set:
        raise AGUIError("tool results require the current application state")
    if not tail and user is None:
        raise AGUIError("a run requires new input; state-only runs are not supported")
    messages = []
    if tail:
        calls = {call["id"]: call for call in thread["pending"]}
        interrupt_ids = [call.get("interrupt_id") for call in thread["pending"]]
        if (len(calls) != len(thread["pending"])
                or any(not isinstance(value, str) or not value.strip() for value in interrupt_ids)
                or len(interrupt_ids) != len(set(interrupt_ids))):
            raise AGUIError("pending tools lack valid interrupt mappings; start a new thread",
                            "HISTORY_INCOMPLETE", 409)
        answers = []
        for message in tail:
            if isinstance(message.content, str):
                content = [{"type": "text", "text": message.content}]
            else:
                # The native wire format currently supported here is text content.
                # Reject unsupported parts rather than losing their meaning.
                if any(part.type != "text" for part in message.content):
                    raise AGUIError("only text tool results are supported")
                content = [part.model_dump(by_alias=True, exclude_none=True) for part in message.content]
            if message.error:
                content.append({"type": "text", "text": message.error})
            answers.append({
                "interrupt_id": calls[message.tool_call_id]["interrupt_id"],
                "request_id": message.tool_call_id,
                "result": {"content": content, "is_error": bool(message.error)},
            })
        messages.append(BusinessMessage(parts=tuple(answers), metadata={"source": "client_tool_interrupt"}))
    if user is not None:
        messages.append(BusinessMessage(text=text))
    return NormalizedMessages(tuple(messages))


def assemble_input(run: RunAgentInput, thread: dict[str, Any], normalized: NormalizedMessages) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Consume the final normalized batch in one host dispatch, in message order."""
    if not normalized.messages:
        raise AGUIError("normalization produced no input", "EMPTY_INPUT")
    params: dict[str, Any] = {
        "client_tools": [tool.model_dump(by_alias=True) for tool in run.tools or []],
    }
    texts = []
    answers = []
    for message in normalized.messages:
        if message.metadata.get("source") == "client_tool_interrupt":
            answers.extend(message.parts)
            continue
        text = message.text
        for part in message.parts:
            if not isinstance(part, dict) or part.get("type") != "text" or not isinstance(part.get("text"), str):
                raise AGUIError("only normalized text parts are supported", "NOT_SUPPORTED")
            text += part["text"]
        if not text.strip():
            raise AGUIError("normalized messages require text", "EMPTY_INPUT")
        texts.append(text)
    if answers and texts:
        raise AGUIError("submit tool results alone", "UNSUPPORTED_MIXED_INPUT")
    # 扩展改写可能丢弃或替换工具结果；扩展路径不经过 normalize_input，必须在
    # 这里对齐 thread 的待办批，否则宿主挂起的中断得不到应答而线程已清空 pending。
    pending_ids = {call["id"] for call in thread["pending"]}
    if pending_ids:
        answer_ids = {answer.get("request_id") for answer in answers}
        if texts or len(answers) != len(pending_ids) or answer_ids != pending_ids:
            raise AGUIError(
                "extension tool answers must match the entire pending batch",
                "TOOL_RESULTS_MISMATCH", 409,
            )
    elif answers:
        raise AGUIError(
            "extension returned tool answers without a pending batch",
            "TOOL_RESULTS_MISMATCH", 409,
        )
    if answers:
        params.update(source="client_tool_interrupt", answers=answers)
    else:
        params["query"] = "\n".join(texts)
    context: dict[str, Any] = {}
    for external, internal in (("state", "state"), ("context", "context"),
                               ("forwarded_props", "metadata")):
        if external in run.model_fields_set:
            value = getattr(run, external)
            context[internal] = [item.model_dump(by_alias=True) for item in value] if external == "context" and value is not None else value
    params["run_context"] = context
    added = [{"id": message.id, "role": message.role, "request_id": thread["request_id"]}
             for message in run.messages[len(thread["messages"]):]]
    for ref, message in zip(added, run.messages[len(thread["messages"]):]):
        if message.role == "tool":
            ref["tool_call_id"] = message.tool_call_id
    return params, added


def prepare_input(run: RunAgentInput, thread: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    return assemble_input(run, thread, normalize_input(input_message(run), thread))
