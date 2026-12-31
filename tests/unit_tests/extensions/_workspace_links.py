# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real directory redirects for managed workspace tests."""

import os
from pathlib import Path


def link_workspace_directory(link: Path, target: Path) -> None:
    """Link to an existing directory, including on Windows without symlink privilege."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt" or getattr(exc, "winerror", None) != 1314:
            raise
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    assert link.samefile(target)
