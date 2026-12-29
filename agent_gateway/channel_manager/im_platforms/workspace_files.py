# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve file references for a single chat.final fallback delivery."""

import os
from collections.abc import Iterable
from itertools import chain


def resolve_workspace_files(
    workspace_dir: str, *, paths: Iterable[str], filenames: Iterable[str]
) -> list[str]:
    """Return existing workspace files in path-first order, once per real path."""
    if not workspace_dir:
        return []

    # Quoted names can only address direct children, never a drive or a subpath.
    children = (
        os.path.join(workspace_dir, name)
        for name in filenames
        if "/" not in name and "\\" not in name and not os.path.splitdrive(name)[0]
    )
    candidates = dict.fromkeys(chain(paths, children))
    if not candidates:
        return []

    try:
        root = os.path.normcase(os.path.realpath(workspace_dir))
    except (OSError, RuntimeError, ValueError):
        return []

    # Resolve distinct spellings before collapsing aliases. Do not reuse file
    # existence or symlink targets across replies.
    files: dict[str, None] = {}
    for candidate in candidates:
        try:
            resolved = os.path.realpath(candidate)
            if resolved in files or os.path.normcase(os.path.commonpath((root, resolved))) != root:
                continue
            if os.path.isfile(resolved):
                files[resolved] = None
        except (OSError, RuntimeError, ValueError):
            continue
    return list(files)
