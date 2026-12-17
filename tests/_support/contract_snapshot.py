# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Contract baselines shared by unit and black-box tests.

Run with UPDATE_CONTRACT_BASELINES=1 only after reviewing an intentional
contract change. Normal test runs compare against the committed JSON files.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import UUID

BASELINE_DIR = Path(__file__).with_name("contract_baselines")


def _normalize_dynamic(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        normalized = {name: _normalize_dynamic(item, name) for name, item in value.items()}
        if key == "task" and "id" in normalized:
            normalized["id"] = "<generated-task>"
        return normalized
    if isinstance(value, list):
        return [_normalize_dynamic(item, key) for item in value]
    if key in {"taskId", "contextId"} and isinstance(value, str):
        try:
            UUID(value)
        except ValueError:
            return value
        return "<generated-id>"
    if key in {"timestamp", "ws_id", "connectionEpoch", "gatewayInstanceId"}:
        return "<dynamic>"
    if key == "session_id" and isinstance(value, str) and value.startswith("sess_"):
        return "<generated-session>"
    if key == "messageId" and isinstance(value, str):
        try:
            UUID(value)
        except ValueError:
            if "_thought_" not in value:
                return value
        return "<generated-message>"
    return value


def assert_contract_baseline(name: str, actual: Any) -> None:
    actual = _normalize_dynamic(actual)
    baseline = BASELINE_DIR / f"{name}.json"
    serialized = json.dumps(actual, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if os.environ.get("UPDATE_CONTRACT_BASELINES") == "1":
        BASELINE_DIR.mkdir(parents=True, exist_ok=True)
        baseline.write_text(serialized, encoding="utf-8")
        return
    assert baseline.exists(), f"Missing contract baseline: {baseline}"
    assert baseline.read_text(encoding="utf-8") == serialized, (
        f"Contract baseline changed: {baseline}. Review the behavior change before "
        "rerunning with UPDATE_CONTRACT_BASELINES=1."
    )
