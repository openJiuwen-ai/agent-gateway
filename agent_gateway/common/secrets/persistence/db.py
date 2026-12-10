"""DB medium adapter stub (enterprise integration pending)."""

from __future__ import annotations

from typing import NoReturn

from agent_gateway.common.secrets.registry import StorageLocation


class DbMediumAdapter:
    @staticmethod
    def _raise_unavailable(loc: StorageLocation) -> NoReturn:
        raise NotImplementedError(
            f"medium=db is not available yet (path={loc.path!r}); "
            "integrate PersistenceGateway db adapter"
        )

    def read_raw(self, loc: StorageLocation) -> str:
        self._raise_unavailable(loc)

    def write_raw(self, loc: StorageLocation, raw: str) -> None:
        self._raise_unavailable(loc)

    def delete_raw(self, loc: StorageLocation) -> None:
        self._raise_unavailable(loc)
