# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``ops.data``: the calling package's private data directory.

The directory shares the package store's lifecycle: it survives reload,
upgrade and restart, and is removed when the package is uninstalled.
Files a package places under ``public/`` can be addressed with
``ops.ui.asset_url(path, source="data")``.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from functools import partial
from pathlib import Path
from typing import Protocol

from openjiuwen.core.events import EventHandler, EventHandlerOps
from openjiuwen.core.extension.data.files import run_file_operation

from agent_gateway.extensions_v2.handler_ops import make_namespace_ops_build_handler


class _Runtime(Protocol):
    """The slice of the Gateway runtime that ``ops.data`` depends on."""

    def is_active_package(self, package_id: str) -> bool: ...

    def package_data_call(
        self,
        package_id: str,
        ops: EventHandlerOps,
    ) -> AbstractContextManager[None]: ...

    def package_data_dir(self, package_id: str) -> Path: ...


def build_data_ops_build_handler(runtime: _Runtime) -> EventHandler:
    """Return the ``ops.build`` BUILTIN that registers ``ops.data.root``."""

    async def data_root(ops: EventHandlerOps) -> Path:
        """Create and return the calling package's data directory.

        Like store calls, this is refused once the activation that issued
        ``ops`` has been released, and uninstall waits for it to finish.
        """
        package_id = ops.package_metadata.package_id if ops.package_metadata else ""
        if not package_id or not runtime.is_active_package(package_id):
            raise ValueError("ops.data requires an active Gateway package")
        with runtime.package_data_call(package_id, ops):
            directory = runtime.package_data_dir(package_id)
            # Keep the data-call lease until the worker exits, even if its caller is cancelled.
            await run_file_operation(partial(directory.mkdir, parents=True, exist_ok=True))
            # Re-check after creation so a concurrent swap to a symlink is refused.
            return runtime.package_data_dir(package_id)

    return make_namespace_ops_build_handler("data", {"root": data_root})
