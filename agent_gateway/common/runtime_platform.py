# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runtime information supplied by the application launcher."""

import os

HARMONY_RUNTIME_ENV = "JIUWEN_HARMONY_RUNTIME"


def is_harmony_managed() -> bool:
    """Only the HarmonyOS launcher can take over workspace ownership."""
    return os.getenv(HARMONY_RUNTIME_ENV) == "1"


def get_runtime_platform() -> str:
    """Retain the platform name used by older login and config clients."""
    if is_harmony_managed():
        return "harmony"
    return os.getenv("JIUWENSWARM_RUNTIME_PLATFORM", "").strip().lower() or "default"
