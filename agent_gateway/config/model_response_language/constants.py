# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""模型回复语言取值。不复用界面语言 ``zh|en`` 校验。"""

from __future__ import annotations

DEFAULT_USER_ID = "__default__"
MODEL_RESPONSE_LANGUAGE_STORE = "model_response_language_preference"
MODEL_RESPONSE_LANGUAGE_VALUES = frozenset({"auto", "zh", "en"})


def normalize_model_response_language(raw: object) -> str | None:
    """合法 ``auto|zh|en`` 返回原 token；缺省或非法返回 ``None``（调用方视为缺行）。"""
    if not isinstance(raw, str):
        return None
    token = raw.strip().lower()
    if token not in MODEL_RESPONSE_LANGUAGE_VALUES:
        return None
    return token
