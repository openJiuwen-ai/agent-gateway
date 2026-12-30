# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real symlinks for extension tests that require them."""

import os
from pathlib import Path

import pytest


def create_symlink_or_skip(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink creation privilege is unavailable (WinError 1314)")
        raise
