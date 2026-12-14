# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""归档存储接口。归档组件和运维命令只依赖这个接口，不依赖具体的后端。"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Protocol

from agent_gateway.archive.types import (
    ArchiveFilter,
    ArchiveRecord,
    ArchiveStats,
    ArchiveVerifyReport,
)


class ArchiveStoreBackend(Protocol):
    """归档记录的存储后端。首版只有 JSON 文件后端。

    接口是同步的：``append`` 只由归档组件的写入线程调用，其余方法在线程池里调用。

    对所有后端的要求：

    - 持久化：``append`` 成功返回之前，这一批记录已经持久化，进程崩溃或断电之后仍然能读到。
    - 整批成功或整批不写：一批记录要么全部写入，要么全部不写入；失败后重试整批，
      不能产生重复的记录。
    - 只追加：记录写入后不修改，删除只通过 ``purge`` 进行。
    """

    def append(self, records: Sequence[ArchiveRecord]) -> None:
        """整批写入。失败时抛出异常，并且这一批不留下部分数据。"""
        ...

    def query(self, flt: ArchiveFilter | None = None) -> Iterator[ArchiveRecord]:
        """按条件筛选记录。同一编号有多条时只返回最后一条。"""
        ...

    def purge(self, flt: ArchiveFilter | None = None) -> int:
        """删除符合条件的记录，返回删除的条数。"""
        ...

    def stats(self, *, with_records: bool = False) -> ArchiveStats:
        """占用情况。``with_records`` 为真时另外统计各命名空间的记录数，需要读完整个文件。"""
        ...

    def verify(self, *, repair: bool = False) -> ArchiveVerifyReport:
        """逐条校验记录。``repair`` 为真时截掉不完整的尾行。"""
        ...

    def close(self) -> None:
        """释放写入方占用的资源。"""
        ...
