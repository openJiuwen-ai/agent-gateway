# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""接入方接口：每类要沉淀的内存数据实现它，归档组件按约定调用。"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from agent_gateway.archive.types import ArchiveRecord


class ArchiveSource(Protocol):
    """一类可以沉淀的内存数据。

    三个方法都在事件循环上调用，所以读写业务内存不需要加锁。
    """

    namespace: str

    def collect(
        self, now: float, *, final: bool = False
    ) -> Iterable[tuple[str, ArchiveRecord]]:
        """给出当前可以沉淀的记录：记录编号和它的快照。

        每次扫描都会重新调用，所以仍在等待写盘的记录也会被再次给出。
        ``final`` 为真表示进程即将退出，接入方可以把平时还要保留一段时间的记录一并给出。
        """
        ...

    def release(self, record_id: str, content_hash: str) -> bool:
        """内存中的记录内容仍与快照一致时移除它，返回是否已移除。

        内容已经变化，或者这条记录又会被用到时，不移除并返回 False。
        """
        ...

    def on_backpressure(self) -> None:
        """等待写盘的记录已经积压到预算上限，写入暂时进行不下去。

        接入方自行决定如何减慢新增，例如暂停启动新的任务。
        """
        ...

    def on_backpressure_released(self) -> None:
        """积压已经消化，可以恢复在 ``on_backpressure`` 里减慢的新增。"""
        ...
