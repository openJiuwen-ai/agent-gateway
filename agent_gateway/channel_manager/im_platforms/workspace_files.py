# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve file references for a single chat.final fallback delivery."""

import asyncio
import os
from collections.abc import Iterable
from itertools import chain


def resolve_workspace_files(
    workspace_dir: str, *, paths: Iterable[str], filenames: Iterable[str]
) -> list[str]:
    """Return existing workspace files in path-first order, once per real path."""
    candidates = _workspace_candidates(workspace_dir, paths, filenames)
    return _resolve_candidates(workspace_dir, candidates) if candidates else []


async def resolve_workspace_files_async(
    workspace_dir: str, *, paths: Iterable[str], filenames: Iterable[str], require_directory: bool = False,
) -> list[str]:
    """Keep plain replies local and run all filesystem probes for a reply in one worker."""
    candidates = _workspace_candidates(workspace_dir, paths, filenames)
    if not candidates:
        return []
    return await asyncio.to_thread(
        _resolve_candidates, workspace_dir, candidates, require_directory=require_directory,
    )


def _workspace_candidates(
    workspace_dir: str, paths: Iterable[str], filenames: Iterable[str],
) -> dict[str, None]:
    if not workspace_dir:
        return {}

    # Quoted names can only address direct children, never a drive or a subpath.
    children = (
        os.path.join(workspace_dir, name)
        for name in filenames
        if "/" not in name and "\\" not in name and not os.path.splitdrive(name)[0]
    )
    return dict.fromkeys(chain(paths, children))


def _resolve_candidates(
    workspace_dir: str, candidates: Iterable[str], *, require_directory: bool = False,
) -> list[str]:
    if require_directory and not os.path.isdir(workspace_dir):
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
