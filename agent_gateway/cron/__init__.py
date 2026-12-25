"""Cron job scheduling for Gateway.

This package provides:
- CronJob models and persistence (local cron_jobs.json, etcd, or enterprise DB)
- An asyncio scheduler that wakes the agent before push time and pushes results to channels
"""

from typing import TYPE_CHECKING, Any

from .domain.models import CronJob, CronTarget, CronTargetChannel
from .storage.store import CronJobStore, FileCronJobStore
from .storage.store_base import CronJobStoreBackend

if TYPE_CHECKING:
    from .controller import CronController
    from .factory import create_gateway_cron_store
    from .scheduler import CronSchedulerService

__all__ = [
    "CronJob",
    "CronTarget",
    "CronTargetChannel",
    "CronJobStore",
    "CronJobStoreBackend",
    "FileCronJobStore",
    "CronSchedulerService",
    "CronController",
    "create_gateway_cron_store",
]


def __getattr__(name: str) -> Any:
    if name == "CronController":
        from .controller import CronController

        return CronController
    if name == "CronSchedulerService":
        from .scheduler import CronSchedulerService

        return CronSchedulerService
    if name == "create_gateway_cron_store":
        from .factory import create_gateway_cron_store

        return create_gateway_cron_store
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))

