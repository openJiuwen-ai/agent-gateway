# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""企业专属表统一 Repository：dict record ↔ PersistentStore，不判断 edition。"""

from __future__ import annotations

from typing import Any

from agent_gateway.config.enterprise.catalog import (
    EnterpriseRecordSpec,
    get_enterprise_record_spec,
)
from agent_gateway.storage.protocols.persistent import PersistentStore
from agent_gateway.storage.revision import POLL_REVISION_TABLES, revision_of


class EnterpriseRecordRepository:
    """企业配置 / 模板 / 密钥等表的通用 CRUD。

    record 即业务 dict（与 EE ``DBHandler`` 行形状对齐）；不引入领域 dataclass。
    ``instance_id`` / ``scope_field`` 保留兼容；默认无 scope（每网关独立 DB）。
    """

    def __init__(
        self,
        store: PersistentStore,
        store_name: str,
        *,
        instance_id: str = "",
        spec: EnterpriseRecordSpec | None = None,
    ) -> None:
        self._store = store
        self._store_name = store_name
        # 保留构造参数以兼容旧调用方；scope_field 为 None 时不参与读写。
        self._instance_id = str(instance_id or "").strip()
        self._spec = spec if spec is not None else get_enterprise_record_spec(store_name)

    @property
    def store_name(self) -> str:
        return self._store_name

    @property
    def key_fields(self) -> tuple[str, ...]:
        return self._spec.key_fields

    def _scope_filters(self) -> dict[str, Any]:
        field = self._spec.scope_field
        if not field or not self._instance_id:
            return {}
        return {field: self._instance_id}

    def identity(self, key_parts: dict[str, Any] | None = None) -> dict[str, Any]:
        """组装 get / update / delete 主键：scope + 业务 key_fields。"""
        identity = dict(self._scope_filters())
        parts = dict(key_parts or {})
        for field in self._spec.key_fields:
            if field not in parts:
                raise ValueError(f"{self._store_name}: missing key field {field!r}")
            identity[field] = parts[field]
        return identity

    def _identity_from_record(self, record: dict[str, Any]) -> dict[str, Any]:
        parts = {field: record[field] for field in self._spec.key_fields if field in record}
        if len(parts) != len(self._spec.key_fields):
            missing = [f for f in self._spec.key_fields if f not in record]
            raise ValueError(
                f"{self._store_name}: record missing key fields {missing}"
            )
        return self.identity(parts)

    def _with_scope(self, record: dict[str, Any]) -> dict[str, Any]:
        row = dict(record)
        field = self._spec.scope_field
        if field and self._instance_id:
            row.setdefault(field, self._instance_id)
        return row

    async def get(
        self,
        key_parts: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any] | None:
        parts = dict(key_parts or {})
        parts.update(kwargs)
        return await self._store.get(self._store_name, self.identity(parts))

    async def list(
        self,
        *,
        filters: dict[str, Any] | None = None,
        order_by: str = "",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        merged = dict(self._scope_filters())
        if filters:
            merged.update(filters)
        return await self._store.list(
            self._store_name,
            filters=merged or None,
            order_by=order_by,
            limit=limit,
            offset=offset,
        )

    async def create(self, record: dict[str, Any]) -> dict[str, Any]:
        return await self._store.create(self._store_name, self._with_scope(record))

    async def update(
        self,
        key_parts: dict[str, Any],
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        # 不允许改 scope / 业务主键
        protected = set(self._spec.key_fields)
        if self._spec.scope_field:
            protected.add(self._spec.scope_field)
        safe = {key: value for key, value in updates.items() if key not in protected}
        return await self._store.update(
            self._store_name,
            self.identity(key_parts),
            safe,
        )

    async def upsert(self, record: dict[str, Any]) -> dict[str, Any]:
        """按业务主键有则浅合并更新，无则插入。

        轮询表带上刚读到的 revision。版本不符时失败，不覆盖已提交的行。
        """
        return await self._upsert_once(record)

    async def _upsert_once(self, record: dict[str, Any]) -> dict[str, Any]:
        row = self._with_scope(record)
        key = self._identity_from_record(row)
        existing = await self._store.get(self._store_name, key)
        if existing is None:
            return await self._store.create(self._store_name, row)
        updates = {
            key_: value
            for key_, value in row.items()
            if key_ not in key and key_ != "id" and key_ != "revision"
        }
        if self._store_name in POLL_REVISION_TABLES:
            expected = revision_of(existing)
            if expected is None:
                raise ValueError(
                    f"{self._store_name} update requires the revision read with this change"
                )
            updates["revision"] = expected
        updated = await self._store.update(self._store_name, key, updates)
        if updated is not None:
            return updated
        # 读到之后行被删掉。不能把未落库的请求体当成保存结果。
        recreate = dict(row)
        recreate.pop("id", None)
        if self._store_name in POLL_REVISION_TABLES:
            recreate.pop("revision", None)
        return await self._store.create(self._store_name, recreate)

    async def delete(
        self,
        key_parts: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> bool:
        parts = dict(key_parts or {})
        parts.update(kwargs)
        return await self._store.delete(self._store_name, self.identity(parts))

    async def get_by_row_id(self, row_id: int) -> dict[str, Any] | None:
        """按自增 ``id`` 取行（若有 scope_field 则校验，默认无）。"""
        row = await self._store.get(self._store_name, {"id": int(row_id)})
        if row is None:
            return None
        scope = self._scope_filters()
        for key, value in scope.items():
            if row.get(key) != value:
                return None
        return row

    async def update_by_row_id(
        self,
        row_id: int,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        if await self.get_by_row_id(row_id) is None:
            return None
        return await self._store.update(
            self._store_name,
            {"id": int(row_id)},
            dict(updates),
        )

    async def delete_by_row_id(self, row_id: int) -> bool:
        if await self.get_by_row_id(row_id) is None:
            return False
        return await self._store.delete(self._store_name, {"id": int(row_id)})


__all__ = ["EnterpriseRecordRepository"]
