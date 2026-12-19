# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""归档记录的数据结构和内容哈希，与存储后端无关。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import date
from typing import Any

ARCHIVE_SCHEMA_VERSION = 1

# 这三个字段在记录排队之后才确定，重试时写入时间还会变，所以不计入内容哈希。
_HASH_EXCLUDED_FIELDS = frozenset({"archived_at", "instance_id", "content_hash"})
_REQUIRED_FIELDS = ("namespace", "record_id", "status", "occurred_at")


class ArchiveFormatError(ValueError):
    """归档记录缺字段，或者不是一条合法的记录。"""


@dataclass(frozen=True)
class ArchiveRecord:
    """一条归档记录：信封字段对所有接入方相同，业务内容放在 ``payload`` 里。"""

    namespace: str
    record_id: str
    status: str
    occurred_at: float
    payload: Mapping[str, Any] = field(default_factory=dict)
    schema_version: int = ARCHIVE_SCHEMA_VERSION
    owner_user_id: str = ""
    owner_app_id: str = ""
    owner_group_id: str = ""
    owner_bot_id: str = ""
    session_id: str = ""
    body_text: str | None = None
    body_truncated: bool = False
    body_original_bytes: int = 0
    archived_at: float = 0.0
    instance_id: str = ""
    content_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {item.name: getattr(self, item.name) for item in fields(self)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ArchiveRecord:
        if not isinstance(data, Mapping):
            raise ArchiveFormatError("archive record must be a JSON object")
        missing = [name for name in _REQUIRED_FIELDS if name not in data]
        if missing:
            raise ArchiveFormatError(
                "archive record is missing field(s): " + ", ".join(missing)
            )
        known = {item.name for item in fields(cls)}
        return cls(**{key: value for key, value in data.items() if key in known})


@dataclass(frozen=True)
class ArchiveFilter:
    """查询和清理的条件。不设置的条件不参与筛选。"""

    namespace: str | None = None
    # 业务时间的范围：含下限，不含上限。
    occurred_after: float | None = None
    occurred_before: float | None = None
    owner_user_id: str | None = None
    status: str | None = None
    # 只看在这一天（UTC）之前写入的文件。
    written_before: date | None = None

    @property
    def selects_records(self) -> bool:
        """是否带有需要逐条读取才能判断的条件。"""
        return any(
            value is not None
            for value in (
                self.occurred_after,
                self.occurred_before,
                self.owner_user_id,
                self.status,
            )
        )

    def matches(self, record: ArchiveRecord) -> bool:
        if self.namespace is not None and record.namespace != self.namespace:
            return False
        if self.occurred_after is not None and record.occurred_at < self.occurred_after:
            return False
        if self.occurred_before is not None and record.occurred_at >= self.occurred_before:
            return False
        if self.owner_user_id is not None and record.owner_user_id != self.owner_user_id:
            return False
        if self.status is not None and record.status != self.status:
            return False
        return True


@dataclass(frozen=True)
class ArchiveStats:
    """归档存储的占用情况。"""

    location: str
    files: int
    bytes: int
    records_by_namespace: Mapping[str, int] = field(default_factory=dict)
    oldest: float | None = None
    newest: float | None = None


@dataclass(frozen=True)
class ArchiveProblem:
    """校验发现的一处问题。"""

    path: str
    line: int
    message: str


@dataclass(frozen=True)
class ArchiveVerifyReport:
    """校验结果。"""

    files: int
    records: int
    problems: tuple[ArchiveProblem, ...] = ()
    repaired_tails: int = 0
    # 文件正在被写入（当天的文件），不完整的尾行留给写入方下次打开时处理。
    unrepaired_tails: tuple[str, ...] = ()


def canonical_json(data: Any) -> str:
    """内容哈希和文件后端共用的序列化规则：键按字母排序，不留空白。"""
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def content_hash(record: ArchiveRecord) -> str:
    """由记录的业务内容计算哈希。写入之前和释放之前各算一次，两次相同才释放。"""
    business = {
        key: value
        for key, value in record.to_dict().items()
        if key not in _HASH_EXCLUDED_FIELDS
    }
    return hashlib.sha256(canonical_json(business).encode("utf-8")).hexdigest()


def truncate_body(text: str | None, max_bytes: int) -> tuple[str | None, bool, int]:
    """正文超过上限时在字符边界上截断。

    返回 ``(正文, 是否截断, 原始字节数)``。
    """
    if text is None:
        return None, False, 0
    original = len(text.encode("utf-8"))
    if original <= max_bytes:
        return text, False, original
    cut = text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
    return cut, True, original


def finalize(
    record: ArchiveRecord,
    *,
    body_max_bytes: int,
    archived_at: float = 0.0,
    instance_id: str = "",
) -> ArchiveRecord:
    """补齐写入时才确定的字段：按上限截断正文，填入写入时间和实例编号，最后计算内容哈希。"""
    body, truncated, original = truncate_body(record.body_text, body_max_bytes)
    prepared = replace(
        record,
        body_text=body,
        body_truncated=truncated,
        body_original_bytes=original,
        archived_at=archived_at or record.archived_at,
        instance_id=instance_id or record.instance_id,
        content_hash="",
    )
    return replace(prepared, content_hash=content_hash(prepared))
