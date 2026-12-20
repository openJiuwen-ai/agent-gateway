# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""单文档 overlay 共用：一份 YAML 段 / 一行企业表。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from agent_gateway.storage.protocols.persistent import PersistentStore
from agent_gateway.storage.revision import (
    ExpectedRevision,
    POLL_REVISION_TABLES,
    RevisionConflictError,
    retry_on_revision_conflict,
    revision_of,
)


def utc_now() -> datetime:
    """Gateway-local UTC clock (avoid missing ``infrastructure.utils`` on develop)."""
    return datetime.now(timezone.utc)


@dataclass
class SectionDocument:
    """整段配置。``body`` 即业务使用的 dict。"""

    body: dict[str, Any] = field(default_factory=dict)
    source: str = "local"
    revision: int = 1


class SectionDocumentCodec(Protocol):
    def identity(self, instance_id: str = "") -> dict[str, Any]:
        """get / update / delete 主键；YAML 单文档通常为 ``{}``。"""

    def retry_replace_on_conflict(self) -> bool:
        """整段替换遇到快照冲突时是否允许重读后重试。"""

    def from_record(self, record: dict[str, Any]) -> SectionDocument:
        ...

    def to_record(
        self, document: SectionDocument, *, instance_id: str = ""
    ) -> dict[str, Any]:
        ...

    def to_updates(self, document: SectionDocument) -> dict[str, Any]:
        ...


class YamlSectionCodec:
    """personal：YAML 段整份即 record（无主键字段）。"""

    @staticmethod
    def identity(instance_id: str = "") -> dict[str, Any]:
        return {}

    @staticmethod
    def retry_replace_on_conflict() -> bool:
        return True

    @staticmethod
    def from_record(record: dict[str, Any]) -> SectionDocument:
        body = {
            key: value
            for key, value in dict(record).items()
            if key not in ("id", "source", "revision")
        }
        return SectionDocument(body=body)

    @staticmethod
    def to_record(
        document: SectionDocument, *, instance_id: str = ""
    ) -> dict[str, Any]:
        return dict(document.body)

    @staticmethod
    def to_updates(document: SectionDocument) -> dict[str, Any]:
        return dict(document.body)


class DbBodySectionCodec:
    """enterprise：``body`` JSON 列 + ``source`` / ``revision``。"""

    @staticmethod
    def identity(instance_id: str = "") -> dict[str, Any]:
        _ = instance_id
        return {}

    @staticmethod
    def retry_replace_on_conflict() -> bool:
        return False

    @staticmethod
    def from_record(record: dict[str, Any]) -> SectionDocument:
        raw = record.get("body")
        body = dict(raw) if isinstance(raw, dict) else {}
        return SectionDocument(
            body=body,
            source=str(record.get("source") or "local"),
            revision=int(record.get("revision") or 1),
        )

    @staticmethod
    def to_record(
        document: SectionDocument, *, instance_id: str = ""
    ) -> dict[str, Any]:
        _ = instance_id
        now = utc_now()
        return {
            "body": dict(document.body),
            "source": document.source or "local",
            "revision": int(document.revision or 1),
            "created_at": now,
            "updated_at": now,
        }

    @staticmethod
    def to_updates(document: SectionDocument) -> dict[str, Any]:
        return {
            "body": dict(document.body),
            "source": document.source or "local",
            "revision": int(document.revision or 1),
            "updated_at": utc_now(),
        }


class DbFlatSectionCodec:
    """enterprise：字段即列（logging_config）。"""

    def __init__(self, fields: tuple[str, ...]) -> None:
        self._fields = fields

    @staticmethod
    def identity(instance_id: str = "") -> dict[str, Any]:
        _ = instance_id
        return {}

    @staticmethod
    def retry_replace_on_conflict() -> bool:
        return False

    def from_record(self, record: dict[str, Any]) -> SectionDocument:
        body = {
            key: record.get(key)
            for key in self._fields
            if key in record and record.get(key) is not None
        }
        return SectionDocument(body=body)

    def to_record(
        self, document: SectionDocument, *, instance_id: str = ""
    ) -> dict[str, Any]:
        _ = instance_id
        now = utc_now()
        row: dict[str, Any] = {
            key: document.body.get(key) for key in self._fields if key in document.body
        }
        if "level" not in row:
            row["level"] = document.body.get("level") or "INFO"
        row["created_at"] = now
        row["updated_at"] = now
        return row

    def to_updates(
        self, document: SectionDocument, *, clear_absent: bool = False
    ) -> dict[str, Any]:
        if clear_absent:
            # 整段替换：列上有、这次 body 里没有的字段写成空，避免旧值留下。
            updates = {
                key: document.body.get(key) if key in document.body else None
                for key in self._fields
            }
            if not updates.get("level"):
                updates["level"] = "INFO"
        else:
            updates = {
                key: document.body.get(key)
                for key in self._fields
                if key in document.body
            }
        updates["updated_at"] = utc_now()
        return updates


class SectionDocumentRepository:
    """单文档 name 的领域读写；不判断 edition。"""

    def __init__(
        self,
        store: PersistentStore,
        codec: SectionDocumentCodec,
        store_name: str,
        *,
        instance_id: str = "",
    ) -> None:
        self._store = store
        self._codec = codec
        self._store_name = store_name
        self._instance_id = str(instance_id or "").strip()

    def _identity(self) -> dict[str, Any]:
        return self._codec.identity(self._instance_id)

    def _row_key(self, row: dict[str, Any]) -> dict[str, Any]:
        identity = self._identity()
        if identity:
            return identity
        if "id" in row:
            return {"id": row["id"]}
        # 无主键的 YAML 段用完整快照定位，避免空 key 匹配任意文档。
        return dict(row)

    async def _load_row(self) -> dict[str, Any] | None:
        identity = self._identity()
        if identity:
            return await self._store.get(self._store_name, identity)
        rows = await self._store.list(self._store_name, limit=1)
        return rows[0] if rows else None

    async def get(self) -> SectionDocument | None:
        row = await self._load_row()
        if row is None:
            return None
        return self._codec.from_record(row)

    async def get_body(self) -> dict[str, Any]:
        document = await self.get()
        return dict(document.body) if document else {}

    async def upsert_body(
        self,
        body: dict[str, Any],
        *,
        source: str = "manager",
    ) -> SectionDocument:
        """Replace the section body and advance its document revision."""
        return await self._edit(
            lambda existing: self._document(dict(body), existing, source=source)
        )

    @staticmethod
    def _document(
        body: dict[str, Any],
        existing: SectionDocument | None,
        *,
        source: str | None = None,
    ) -> SectionDocument:
        return SectionDocument(
            body=body,
            source=(
                source
                if source is not None
                else (existing.source if existing else "local")
            ),
            revision=(int(existing.revision) + 1 if existing else 1),
        )

    async def replace(self, body: dict[str, Any]) -> SectionDocument:
        """整段替换。

        YAML 浅 update 不删键，故有旧文档时先 delete 再 create。
        企业扁平行按读到的 revision 更新，并把这次没提交的列写成空。
        """

        return await self._edit(
            lambda existing: self._document(dict(body), existing), replace=True
        )

    async def _create(self, document: SectionDocument) -> SectionDocument:
        row = await self._store.create(
            self._store_name,
            self._codec.to_record(document, instance_id=self._instance_id),
        )
        return self._codec.from_record(row)

    async def merge(self, updates: dict[str, Any]) -> SectionDocument:
        return await self.mutate(lambda body: body.update(updates))

    async def mutate(
        self, mutate_fn: Callable[[dict[str, Any]], None]
    ) -> SectionDocument:
        def edit(existing: SectionDocument | None) -> SectionDocument:
            body = dict(existing.body) if existing else {}
            mutate_fn(body)
            return self._document(body, existing)

        return await self._edit(edit)

    async def _edit(
        self,
        edit: Callable[[SectionDocument | None], SectionDocument],
        *,
        replace: bool = False,
    ) -> SectionDocument:
        async def once() -> SectionDocument:
            row = await self._load_row()
            if row is None and not replace:
                # 首次写入前复查，若已有并发插入，基于新行计算正文和版本。
                row = await self._load_row()
            if row is None:
                return await self._create(edit(None))
            document = edit(self._codec.from_record(row))
            expected = revision_of(row)
            if replace and expected is None:
                deleted = await self._store.delete(
                    self._store_name,
                    self._row_key(row),
                    expected=row,
                )
                if not deleted:
                    raise RevisionConflictError(f"{self._store_name} changed before replacement")
                return await self._create(document)
            return await self._update_snapshot(
                document, row, expected_revision=expected, clear_absent=replace
            )

        # 日志 YAML 与数据库共用名称，由 codec 声明替换冲突是否允许重试。
        if (
            replace
            and self._store_name in POLL_REVISION_TABLES
            and not self._codec.retry_replace_on_conflict()
        ):
            return await once()
        return await retry_on_revision_conflict(once)

    async def _update_snapshot(
        self,
        document: SectionDocument,
        row: dict[str, Any],
        *,
        expected_revision: int | None,
        clear_absent: bool = False,
        create_if_missing: bool = False,
    ) -> SectionDocument:
        if clear_absent and isinstance(self._codec, DbFlatSectionCodec):
            updates = self._codec.to_updates(document, clear_absent=True)
        else:
            updates = self._codec.to_updates(document)
        guarded = (
            expected_revision is not None and self._store_name in POLL_REVISION_TABLES
        )
        if guarded:
            updates["revision"] = ExpectedRevision(expected_revision)
        saved = await self._store.update(self._store_name, self._row_key(row), updates)
        if saved is not None:
            return self._codec.from_record(saved)
        if create_if_missing and not guarded:
            return await self._create(document)
        # 原行已被删除，不能把基于旧行生成的正文套用到另一行。
        raise RevisionConflictError(
            f"{self._store_name} revision conflict during upsert"
        )

    async def upsert(
        self,
        document: SectionDocument,
        *,
        expected_revision: int | None = None,
        clear_absent: bool = False,
    ) -> SectionDocument:
        existing_row = await self._load_row()
        if existing_row is None:
            return await self._create(document)
        return await self._update_snapshot(
            document,
            existing_row,
            expected_revision=expected_revision,
            clear_absent=clear_absent,
            create_if_missing=True,
        )

    async def delete(self) -> bool:
        identity = self._identity()
        if identity:
            return await self._store.delete(self._store_name, identity)
        row = await self._load_row()
        if row is None:
            return False
        return await self._store.delete(self._store_name, self._row_key(row))


__all__ = [
    "DbBodySectionCodec",
    "DbFlatSectionCodec",
    "SectionDocument",
    "SectionDocumentCodec",
    "SectionDocumentRepository",
    "YamlSectionCodec",
]
