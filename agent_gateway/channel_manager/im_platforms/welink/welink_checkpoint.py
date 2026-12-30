# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Publish a complete WeLink JSON checkpoint without exposing a partial file."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep
from typing import Any


def _replace(staged: Path, path: Path) -> None:
    # On Windows a reader can briefly deny replacement even after our own stream closes.
    for delay in (0.001, 0.002, 0.004):
        try:
            staged.replace(path)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32):
                raise
            sleep(delay)
    staged.replace(path)


def write_checkpoint(path: Path, value: Any, *, sync: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            staged = Path(stream.name)
            if sync:
                json.dump(value, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            else:
                # Keep the cursor and membership maps on the single-write path.
                stream.write(json.dumps(value, ensure_ascii=False))
        _replace(staged, path)
    except BaseException:
        if staged is not None:
            staged.unlink(missing_ok=True)
        raise
