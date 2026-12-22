# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""定时任务运行记录接入归档组件：写盘成功之后，记录才从调度器的内存里移除。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_gateway.archive.types import ArchiveRecord

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_gateway.cron.scheduler import CronSchedulerService


class CronRunArchiveSource:
    """调度器在归档组件里的接入方。

    判断哪条记录可以沉淀、生成快照和执行释放都由调度器完成，这里只做转发，
    归档组件不需要了解定时任务的业务。
    """

    namespace = "cron.run"

    def __init__(self, scheduler: CronSchedulerService) -> None:
        self._scheduler = scheduler

    def collect(
        self, now: float, *, final: bool = False
    ) -> Iterable[tuple[str, ArchiveRecord]]:
        for run_id, reason in self._scheduler.archivable_runs(now, final=final):
            record = self._scheduler.build_run_archive_record(run_id, reason)
            if record is not None:
                yield run_id, record

    def release(self, record_id: str, content_hash: str) -> bool:
        return self._scheduler.release_archived_run(record_id, content_hash)

    def on_backpressure(self) -> None:
        self._scheduler.set_archive_backpressure(True)

    def on_backpressure_released(self) -> None:
        self._scheduler.set_archive_backpressure(False)
