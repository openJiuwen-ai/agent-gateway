# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""敏感信息脱敏。个人版和企业版共用同一条替换链路，配置来源按版本分叉。

个人版读 config.yaml 的 sensitive_mask；企业版由管理端下发到 Gateway 本地库
（``content_masking_config``），删除下发配置后回退 config.yaml。
开关关闭时原文直出。开启后作用于网页出站展示副本（聊天流式帧、历史记录等），
不改历史文件，也不改送给模型的上下文。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from agent_gateway.common.config import get_config, update_config
from agent_gateway.enterprise.edition import is_enterprise
from agent_gateway.storage.revision import revision_of

logger = logging.getLogger(__name__)

_MAX_RULES = 32
_MAX_TITLE = 64
_MAX_PATTERN = 256
_TEXT_KEYS = ("content", "reasoning_content", "result", "raw_output", "summary", "error")
_TAIL_FIELDS = ("stream_source_id", "member_name", "member_action", "source_channel", "role")
_MAX_WALK_DEPTH = 8
_USER_ROLES = frozenset({"user", "human"})
_STREAM_EVENTS = frozenset({"chat.delta", "chat.reasoning"})
_COMPLETE_EVENTS = frozenset({"chat.final", "chat.tool_result", "chat.tool_update"})
_UNSAFE_PATTERN = re.compile(r"\(\.[*+]\)[*+{]")
_QUANTIFIER_CHARS = frozenset("*+?{")
_STREAMS: dict[tuple[str, str, str], Any] = {}
_COMPILED: tuple[tuple[str, ...], list[str]] | None = None
_IMPORT_WARNED = False
# 企业版：管理端下发的整段配置。None 表示无下发配置，回退 config.yaml。
_ENTERPRISE_CONFIG: dict[str, Any] | None = None
_ENTERPRISE_AUTHORITATIVE = False


def _has_nested_quantifier(pattern: str) -> bool:
    """分组内任意深度含量词、且该分组自身又被量词修饰时返回 True。

    管理端下发额外收紧，用于拒绝 ``(a+)+`` / ``((a|b)+)+`` 这类会触发
    灾难性回溯的嵌套量词（个人版存量规则不受影响）。只做括号栈扫描：
    跳过转义字符与字符类，``(?:`` / ``(?=`` 等分组前缀的 ``?`` 不算量词。
    """
    stack: list[bool] = []
    escaped = False
    in_class = False
    class_first = False
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\":
            escaped = True
            index += 1
            continue
        if in_class:
            if class_first and char in ("^", "]"):
                class_first = False
                index += 1
                continue
            class_first = False
            if char == "]":
                in_class = False
            index += 1
            continue
        if char == "[":
            in_class = True
            class_first = True
            index += 1
            continue
        if char == "(":
            stack.append(False)
            # (?: / (?= / (?! / (?<= / (?<! / (?P<...> 等分组前缀不是量词
            index += 2 if index + 1 < length and pattern[index + 1] == "?" else 1
            continue
        if char == ")":
            if stack:
                inner_has_quantifier = stack.pop()
                quantified = index + 1 < length and pattern[index + 1] in _QUANTIFIER_CHARS
                if quantified:
                    if inner_has_quantifier:
                        return True
                    if stack:
                        stack[-1] = True
            index += 1
            continue
        if char in _QUANTIFIER_CHARS and stack:
            stack[-1] = True
        index += 1
    return False


class SensitiveMaskConfigReadOnly(PermissionError):
    """企业版内容脱敏配置由管理端管控，本端只读。"""


def _load_mask_types() -> tuple[Any, Any] | None:
    global _IMPORT_WARNED
    try:
        from security_mask.stream_mask import StreamSensitiveMask, mask_complete
    except ImportError:
        if not _IMPORT_WARNED:
            logger.warning("[sensitive_mask] security_mask 未安装，网页脱敏不生效")
            _IMPORT_WARNED = True
        return None
    return StreamSensitiveMask, mask_complete


def _section() -> dict[str, Any]:
    if is_enterprise() and _ENTERPRISE_AUTHORITATIVE:
        return _ENTERPRISE_CONFIG or {"enabled": False, "rules": []}
    raw = get_config()
    section = raw.get("sensitive_mask") if isinstance(raw, dict) else None
    if not isinstance(section, dict):
        return {"enabled": False, "rules": []}
    return section


def _coerce_rules(rules: Any) -> list[dict[str, str]]:
    """把 DB JSON / config.yaml 规则统一成 ``[{title, pattern}]``。"""
    if isinstance(rules, str):
        try:
            rules = json.loads(rules)
        except (TypeError, ValueError):
            logger.warning("[sensitive_mask] rules JSON 解析失败，按无规则处理")
            return []
    if rules is None:
        return []
    if not isinstance(rules, list):
        logger.warning("[sensitive_mask] rules 不是列表，按无规则处理")
        return []
    out: list[dict[str, str]] = []
    for item in rules:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        pattern = str(item.get("pattern") or "").strip()
        if not pattern:
            continue
        out.append({"title": title, "pattern": pattern})
    return out


def _rules_from_section(section: dict[str, Any]) -> list[dict[str, str]]:
    return _coerce_rules(section.get("rules"))


def apply_content_masking_row(row: dict[str, Any] | None) -> None:
    """企业版：应用管理端下发的内容脱敏配置；``None`` 表示回退 config.yaml。"""
    global _ENTERPRISE_CONFIG, _ENTERPRISE_AUTHORITATIVE
    if not is_enterprise():
        return
    if row is None:
        _ENTERPRISE_CONFIG = None
        _ENTERPRISE_AUTHORITATIVE = False
        message = "[sensitive_mask] 管理端配置已清除，回退 config.yaml"
    else:
        _ENTERPRISE_CONFIG = {
            "enabled": bool(row.get("enabled", False)),
            "rules": _coerce_rules(row.get("rules")),
        }
        _ENTERPRISE_AUTHORITATIVE = True
        message = "[sensitive_mask] 管理端配置已生效 enabled=%s rules=%d" % (
            _ENTERPRISE_CONFIG["enabled"],
            len(_ENTERPRISE_CONFIG["rules"]),
        )
    reset_sensitive_mask_state()
    logger.info(message)


def select_content_masking_row(rows: list[Any] | None) -> dict[str, Any] | None:
    """单文档表取行：多行时按 revision 取最大并告警（自愈前先保证行为确定）。"""
    normalized = [dict(row) for row in (rows or []) if isinstance(row, dict)]
    if not normalized:
        return None
    if len(normalized) > 1:
        normalized.sort(key=lambda row: revision_of(row) or 0, reverse=True)
        logger.warning(
            "[sensitive_mask] content_masking_config 期望单行，实际 %d 行，取 revision 最大行",
            len(normalized),
        )
    return normalized[0]


async def reload_content_masking_from_db() -> None:
    """企业版启动冷加载：从 Gateway 本地库读入管理端下发配置。

    启动时 Web 通道可能先于 config_poll 首轮就绪，这里在监听前同步加载一次，
    避免重启后首个会话按未下发状态出站。
    """
    if not is_enterprise():
        return
    try:
        rows: list[Any]
        from agent_gateway.config.enterprise.access import (
            get_enterprise_record_repository,
        )

        repo = get_enterprise_record_repository("content_masking_config")
        if repo is not None:
            rows = await repo.list(limit=50)
        else:
            from agent_gateway.storage.access import get_persistent_store

            store = get_persistent_store()
            if store is None:
                logger.info("[sensitive_mask] 冷加载跳过：PersistentStore 未装配")
                return
            await store.ensure_ready()
            rows = await store.list("content_masking_config")
    except Exception:  # noqa: BLE001 - 冷加载失败不阻断 Gateway 启动，poll 会重试
        logger.warning("[sensitive_mask] 启动冷加载内容脱敏配置失败", exc_info=True)
        return
    apply_content_masking_row(select_content_masking_row(rows))


def get_sensitive_mask_config() -> dict[str, Any]:
    section = _section()
    enabled = bool(section.get("enabled"))
    return {"enabled": enabled, "rules": _rules_from_section(section)}


def validate_sensitive_mask_rules(
    rules: list[Any],
    *,
    strict: bool = False,
) -> list[dict[str, str]]:
    if len(rules) > _MAX_RULES:
        raise ValueError(f"规则不能超过 {_MAX_RULES} 条")
    cleaned: list[dict[str, str]] = []
    for item in rules:
        if not isinstance(item, dict):
            raise TypeError("每条规则必须包含 title 和 pattern")
        title = str(item.get("title") or "").strip()
        pattern = str(item.get("pattern") or "").strip()
        if not title:
            raise ValueError("规则名称不能为空")
        if len(title) > _MAX_TITLE:
            raise ValueError(f"规则名称不能超过 {_MAX_TITLE} 个字符")
        if not pattern or len(pattern) > _MAX_PATTERN:
            raise ValueError(f"正则长度必须在 1 到 {_MAX_PATTERN} 之间")
        if _UNSAFE_PATTERN.search(pattern) or (
            strict and _has_nested_quantifier(pattern)
        ):
            raise ValueError(f"正则可能卡死，已拒绝: {title}")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"正则无法编译（{title}）: {exc}") from exc
        cleaned.append({"title": title, "pattern": pattern})
    return cleaned


def set_sensitive_mask_config(enabled: bool, rules: list[Any]) -> dict[str, Any]:
    if is_enterprise():
        # 企业版 config.yaml 是只读挂载，且该配置由管理端统一管控。
        raise SensitiveMaskConfigReadOnly("内容脱敏配置由管理端下发，本端不支持修改")
    cleaned = validate_sensitive_mask_rules(rules)

    def _mutate(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            data = {}
        data["sensitive_mask"] = {"enabled": bool(enabled), "rules": cleaned}
        return data

    update_config(_mutate)
    reset_sensitive_mask_state()
    return {"enabled": bool(enabled), "rules": cleaned}


def reset_sensitive_mask_state() -> None:
    global _COMPILED
    _STREAMS.clear()
    _COMPILED = None


def _active_patterns() -> list[str] | None:
    """开关关闭时返回 None，调用方原文直出。"""
    global _COMPILED
    section = _section()
    if not section.get("enabled"):
        if _STREAMS or _COMPILED is not None:
            _STREAMS.clear()
            _COMPILED = None
        return None
    rules = _rules_from_section(section)
    fingerprint = tuple(item["pattern"] for item in rules)
    if _COMPILED is not None and _COMPILED[0] == fingerprint:
        return _COMPILED[1]
    usable: list[str] = []
    for item in rules:
        pattern = item["pattern"]
        if len(pattern) > _MAX_PATTERN or _UNSAFE_PATTERN.search(pattern):
            logger.warning("[sensitive_mask] 跳过非法正则 title=%s", item["title"])
            continue
        try:
            re.compile(pattern)
        except re.error:
            logger.warning("[sensitive_mask] 跳过无法编译的正则 title=%s", item["title"])
            continue
        usable.append(pattern)
    _STREAMS.clear()
    _COMPILED = (fingerprint, usable)
    return usable


def _mask_string(text: str, patterns: list[str], mask_complete: Any) -> str:
    try:
        return mask_complete(text, patterns)
    except re.error:
        logger.warning("[sensitive_mask] 替换失败，本段原文直出", exc_info=True)
        return text


def mask_permission_question(text: str) -> str:
    """对定稿后的权限审批文案做一次整段脱敏。

    复用 ``sensitive_mask`` 开关与 rules；关闭、无规则或库未安装时原文返回。
    """
    if not isinstance(text, str) or not text:
        return text
    patterns = _active_patterns()
    if not patterns:
        return text
    loaded = _load_mask_types()
    if loaded is None:
        return text
    _, mask_complete = loaded
    return _mask_string(text, patterns, mask_complete)


def _mask_value(value: Any, patterns: list[str], mask_complete: Any, depth: int = 0) -> Any:
    """替换字符串，并走进字典和列表。返回新对象，不改调用方手里的原对象。"""
    if isinstance(value, str):
        if not value:
            return value
        return _mask_string(value, patterns, mask_complete)
    if depth >= _MAX_WALK_DEPTH:
        return value
    if isinstance(value, list):
        return [_mask_value(item, patterns, mask_complete, depth + 1) for item in value]
    if isinstance(value, dict):
        return {
            key: _mask_value(item, patterns, mask_complete, depth + 1)
            for key, item in value.items()
        }
    return value


def _mask_known_fields(payload: dict[str, Any], patterns: list[str], mask_complete: Any) -> None:
    for key in _TEXT_KEYS:
        if key not in payload:
            continue
        payload[key] = _mask_value(payload[key], patterns, mask_complete)


def mask_history_message(
    message: dict[str, Any],
    patterns: list[str] | None = None,
) -> dict[str, Any]:
    """返回脱敏后的副本。用户自己发的内容不改。"""
    if patterns is None:
        patterns = _active_patterns()
    if not patterns:
        return message
    role = str(message.get("role") or "").strip().lower()
    if role in _USER_ROLES:
        return message
    loaded = _load_mask_types()
    if loaded is None:
        return message
    _, mask_complete = loaded
    copied = dict(message)
    _mask_known_fields(copied, patterns, mask_complete)
    return copied


def mask_history_records(records: list[Any]) -> list[Any]:
    patterns = _active_patterns()
    if not patterns:
        return records
    out: list[Any] = []
    for item in records:
        if isinstance(item, dict):
            out.append(mask_history_message(item, patterns))
        else:
            out.append(item)
    return out


def _stream_key(
    payload: dict[str, Any],
    event_name: str,
    request_id: str,
    stream_scope: str = "",
) -> tuple[str, str, str]:
    rid = str(payload.get("request_id") or request_id or payload.get("session_id") or "")
    return str(stream_scope or ""), rid, event_name


def _drop_streams(stream_scope: str, request_id: str) -> None:
    scope = str(stream_scope or "")
    if not request_id:
        stale = [key for key in _STREAMS if key[0] == scope and key[1] == ""]
    else:
        stale = [key for key in _STREAMS if key[0] == scope and key[1] == request_id]
    for key in stale:
        _STREAMS.pop(key, None)


def pop_final_tail_frames(
    payload: dict[str, Any],
    request_id: str = "",
    stream_scope: str = "",
) -> list[dict[str, Any]]:
    """流式收尾时把待匹配段吐成先于 chat.final 发送的帧。

    已经流过正文时，chat.final 的 content 经常是空的，页面沿用前面的 delta。
    若不在这里把尾巴发出去，末尾没有分割字符的敏感内容会一直留在缓冲里。
    ``stream_scope`` 区分同一请求分发到的不同连接，各自收各自的尾巴。
    """
    if not _active_patterns():
        return []
    session_id = str(payload.get("session_id") or "")
    rid = str(payload.get("request_id") or request_id or session_id)
    scope = str(stream_scope or "")
    frames: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for event_name in ("chat.delta", "chat.reasoning"):
        for key_id in (rid, session_id):
            if not key_id:
                continue
            key = (scope, key_id, event_name)
            if key in seen:
                continue
            seen.add(key)
            masker = _STREAMS.pop(key, None)
            if masker is None:
                continue
            try:
                text = masker.finish()
            except re.error:
                logger.warning("[sensitive_mask] 收尾替换失败", exc_info=True)
                continue
            if not text:
                continue
            tail_payload: dict[str, Any] = {"content": text, "request_id": rid or key_id}
            if session_id:
                tail_payload["session_id"] = session_id
            for field in _TAIL_FIELDS:
                field_value = payload.get(field)
                if isinstance(field_value, str) and field_value:
                    tail_payload[field] = field_value
            frames.append({"type": "event", "event": event_name, "payload": tail_payload})
    return frames


def apply_web_event_mask(
    event_name: str,
    payload: dict[str, Any],
    request_id: str = "",
    stream_scope: str = "",
) -> None:
    """就地替换网页帧里要展示的文本。开关关闭时什么都不做。

    调用方传入的 payload 必须是连接私有的副本：同一帧会分发给多个连接，
    共享 dict 会被反复脱敏。``stream_scope`` 用于隔离各连接的流式缓冲。
    """
    watched = _STREAM_EVENTS | _COMPLETE_EVENTS | {"history.message"}
    if event_name not in watched:
        return
    patterns = _active_patterns()
    if not patterns:
        return
    loaded = _load_mask_types()
    if loaded is None:
        return
    stream_cls, mask_complete = loaded

    if event_name in _STREAM_EVENTS:
        text = payload.get("content")
        if not isinstance(text, str) or text == "":
            return
        key = _stream_key(payload, event_name, request_id, stream_scope)
        masker = _STREAMS.get(key)
        if masker is None:
            if len(_STREAMS) > 128:
                _STREAMS.pop(next(iter(_STREAMS)))
            masker = stream_cls(patterns)
            _STREAMS[key] = masker
        try:
            payload["content"] = masker.push(text)
        except re.error:
            logger.warning("[sensitive_mask] 流式替换失败，本段原文直出", exc_info=True)
        return

    if event_name == "chat.final":
        _mask_known_fields(payload, patterns, mask_complete)
        _drop_streams(
            stream_scope,
            str(payload.get("request_id") or request_id or payload.get("session_id") or ""),
        )
        return

    if event_name in _COMPLETE_EVENTS:
        _mask_known_fields(payload, patterns, mask_complete)
        nested = payload.get("tool_result")
        if isinstance(nested, dict):
            payload["tool_result"] = _mask_value(nested, patterns, mask_complete)
        return

    message = payload.get("message")
    if isinstance(message, dict):
        payload["message"] = mask_history_message(message, patterns)


__all__ = [
    "SensitiveMaskConfigReadOnly",
    "apply_content_masking_row",
    "apply_web_event_mask",
    "get_sensitive_mask_config",
    "mask_history_message",
    "mask_history_records",
    "mask_permission_question",
    "pop_final_tail_frames",
    "reload_content_masking_from_db",
    "reset_sensitive_mask_state",
    "select_content_masking_row",
    "set_sensitive_mask_config",
    "validate_sensitive_mask_rules",
]
