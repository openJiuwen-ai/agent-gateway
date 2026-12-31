# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""独立 Tk 对话框子进程入口（支持冻结包 ``exe -m`` 分发）。"""

from __future__ import annotations

import json
import os
import sys
from contextlib import suppress
from typing import Any

REQUEST_ENV_KEY = "JIUWEN_NATIVE_PICKER_REQUEST"


def _choose_paths(request: dict[str, Any]) -> list[str]:
    import tkinter as tk
    from tkinter import filedialog

    mode = request.get("mode")
    root = tk.Tk()
    root.withdraw()
    try:
        with suppress(Exception):
            root.attributes("-topmost", True)
        with suppress(Exception):
            root.lift()
            root.focus_force()
        initial_dir = str(request.get("initial_dir") or "")
        title = str(request.get("title") or "")
        filetypes = [tuple(item) for item in request.get("filetypes") or ()]
        if mode == "directory":
            selected = filedialog.askdirectory(
                parent=root, initialdir=initial_dir, mustexist=True, title=title,
            )
        elif mode == "single_path":
            kwargs: dict[str, Any] = {}
            if filetypes:
                kwargs["filetypes"] = filetypes
            selected = filedialog.askopenfilename(
                parent=root, initialdir=initial_dir, title=title, **kwargs,
            )
        elif mode == "attachments":
            kwargs = {}
            if filetypes:
                kwargs["filetypes"] = filetypes
            ask = (
                filedialog.askopenfilenames
                if request.get("allow_multiple")
                else filedialog.askopenfilename
            )
            selected = ask(parent=root, initialdir=initial_dir, title=title, **kwargs)
        else:
            raise ValueError(f"unsupported tk picker mode: {mode!r}")
    finally:
        with suppress(Exception):
            root.destroy()

    if isinstance(selected, (list, tuple)):
        return [str(item) for item in selected if item]
    return [str(selected)] if selected else []


def main() -> int:
    try:
        request = json.loads(os.environ.get(REQUEST_ENV_KEY) or "{}")
        if not isinstance(request, dict):
            raise ValueError("picker request must be an object")
        paths = _choose_paths(request)
    except Exception as exc:  # noqa: BLE001 - parent maps non-zero exit to unavailable
        sys.stderr.write(f"tk picker failed: {type(exc).__name__}\n")
        sys.stderr.flush()
        return 2
    sys.stdout.write(json.dumps({"cancelled": not paths, "paths": paths}, ensure_ascii=False))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
