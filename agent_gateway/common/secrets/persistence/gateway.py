"""L4: persistence gateway."""

from __future__ import annotations

from typing import Protocol

from agent_gateway.common.secrets.persistence.db import DbMediumAdapter
from agent_gateway.common.secrets.persistence.default_file import (
    DefaultFileStorageBackend,
)
from agent_gateway.common.secrets.persistence.env import EnvMediumAdapter
from agent_gateway.common.secrets.persistence.file import FileMediumAdapter
from agent_gateway.common.secrets.registry import (
    DefaultLocation,
    StorageLocation,
    StorageTarget,
)


class MediumAdapter(Protocol):
    def read_raw(self, loc: StorageLocation) -> str: ...
    def write_raw(self, loc: StorageLocation, raw: str) -> None: ...
    def delete_raw(self, loc: StorageLocation) -> None: ...


class PersistenceGateway:
    def __init__(
        self,
        *,
        env_adapter: EnvMediumAdapter,
        file_adapter: FileMediumAdapter,
        db_adapter: DbMediumAdapter | None = None,
        default_backend: DefaultFileStorageBackend,
    ) -> None:
        self._default = default_backend
        self._adapters: dict[str, MediumAdapter] = {
            "env": env_adapter,
            "file": file_adapter,
            "db": db_adapter or DbMediumAdapter(),
        }

    def read(self, target: StorageTarget) -> str:
        if isinstance(target, DefaultLocation):
            return self._default.read(target.logical_key)
        return self._read_location(target)

    def write(self, target: StorageTarget, raw: str) -> None:
        if isinstance(target, DefaultLocation):
            self._default.write(target.logical_key, raw)
            return
        self._write_location(target, raw)

    def delete(self, target: StorageTarget) -> None:
        if isinstance(target, DefaultLocation):
            self._default.delete(target.logical_key)
            return
        self._delete_location(target)

    def _adapter_for(self, loc: StorageLocation) -> MediumAdapter:
        adapter = self._adapters.get(loc.medium)
        if adapter is None:
            raise ValueError(f"unknown medium: {loc.medium}")
        return adapter

    def _read_location(self, loc: StorageLocation) -> str:
        return self._adapter_for(loc).read_raw(loc)

    def _write_location(self, loc: StorageLocation, raw: str) -> None:
        self._adapter_for(loc).write_raw(loc, raw)

    def _delete_location(self, loc: StorageLocation) -> None:
        self._adapter_for(loc).delete_raw(loc)
