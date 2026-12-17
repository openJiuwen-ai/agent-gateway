# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared filtering of thinking blocks and placeholders in IM responses."""

import re


_THINK_BLOCK_RE: re.Pattern[str] = re.compile(
    r"<think>[\s\S]*?</think>",
    re.IGNORECASE,
)
_TRAILING_THINK_RE: re.Pattern[str] = re.compile(
    r"<think>[\s\S]*$",
    re.IGNORECASE,
)
_THINKING_PLACEHOLDER_RE: re.Pattern[str] = re.compile(r"[.\uFF0E\u3002\u2026\s]+")


def strip_think_tags(text: object) -> str:
    """Remove complete and trailing unclosed think blocks from response text."""
    if not isinstance(text, str):
        return ""
    text = _THINK_BLOCK_RE.sub("", text)
    return _TRAILING_THINK_RE.sub("", text)


def is_thinking_only_content(text: object) -> bool:
    """Return whether a response is empty, non-text, or only placeholder dots."""
    if not isinstance(text, str):
        return True
    stripped = text.strip()
    return not stripped or _THINKING_PLACEHOLDER_RE.fullmatch(stripped) is not None
