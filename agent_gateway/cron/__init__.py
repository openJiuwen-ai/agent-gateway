"""Cron job scheduling for Gateway.

This package provides:
- CronJob models and persistence (local cron_jobs.json, etcd, or enterprise DB)
- An asyncio scheduler that wakes the agent before push time and pushes results to channels
"""

from agent_gateway.runtime.cron.models import CronJob, CronTarget, CronTargetChannel
from agent_gateway.runtime.cron.store import CronJobStore, FileCronJobStore
from agent_gateway.runtime.cron.store_base import CronJobStoreBackend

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

