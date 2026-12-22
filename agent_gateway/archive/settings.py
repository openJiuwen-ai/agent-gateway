# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""读取 ``gateway.archive`` 配置，写法与定时任务的 ``load_cron_store_settings`` 相同。"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SINGLE_INSTANCE_ID = "local"
DEFAULT_RETENTION_DAYS = 90
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off", ""})


@dataclass(frozen=True)
class ArchiveSettings:
    enabled: bool
    store_backend: str
    directory: Path
    scan_interval: float = 1.0
    flush_interval: float = 0.5
    batch_size: int = 64
    body_max_bytes: int = 65536
    file_max_bytes: int = 64 * 1024 * 1024
    # 等待写盘的记录最多积压多少，条数和字节数各有一个预算。
    max_pending_records: int = 20000
    max_pending_bytes: int = 128 * 1024 * 1024
    disk_soft_limit_bytes: int = 1024 * 1024 * 1024
    # 归档文件保留多少天：写入日期超过这么多天的文件自动删除，0 表示不自动删除。
    retention_days: int = DEFAULT_RETENTION_DAYS


def get_archive_directory() -> Path:
    """默认的归档目录，与定时任务定义的存储在同一个数据目录树下。"""
    from agent_gateway.common.paths import get_profile_data_dir

    return get_profile_data_dir() / "gateway" / "archive"


def load_archive_settings(config: dict[str, Any] | None = None) -> ArchiveSettings:
    cfg = config if isinstance(config, Mapping) else {}
    gateway = _as_mapping(cfg.get("gateway"))
    archive = _as_mapping(gateway.get("archive"))

    raw_directory = str(archive.get("dir") or "").strip()
    return ArchiveSettings(
        enabled=_as_bool(archive.get("enabled"), True, "enabled"),
        store_backend=str(archive.get("store_backend") or "file").strip().lower() or "file",
        directory=Path(raw_directory).expanduser() if raw_directory else get_archive_directory(),
        scan_interval=_as_number(archive, "scan_interval", default=1.0, minimum=0.01),
        flush_interval=_as_number(archive, "flush_interval", default=0.5, minimum=0.0),
        batch_size=_as_number(archive, "batch_size", default=64, integer=True),
        body_max_bytes=_as_number(archive, "body_max_bytes", default=65536, integer=True),
        file_max_bytes=_as_number(
            archive, "file_max_bytes", default=64 * 1024 * 1024, integer=True
        ),
        max_pending_records=_as_number(
            archive, "max_pending_records", default=20000, integer=True
        ),
        max_pending_bytes=_as_number(
            archive, "max_pending_bytes", default=128 * 1024 * 1024, integer=True
        ),
        disk_soft_limit_bytes=_as_number(
            archive, "disk_soft_limit_bytes", default=1024 * 1024 * 1024, integer=True
        ),
        retention_days=_as_number(
            archive, "retention_days", default=DEFAULT_RETENTION_DAYS, minimum=0, integer=True
        ),
    )


def resolve_archive_instance_id() -> str:
    """写入方放进归档目录的实例编号。单实例部署固定为 ``local``。"""
    from agent_gateway.extensions.redis.redis_runtime import get_gateway_instance_id

    instance_id = re.sub(r"[^A-Za-z0-9._-]+", "_", str(get_gateway_instance_id() or "").strip())
    return instance_id or SINGLE_INSTANCE_ID


def missing_instance_id_warning(config: dict[str, Any] | None = None) -> str | None:
    """多副本部署没有配置实例编号时返回提示文字，其余情况返回 None。

    这时网关会为每个进程生成一个随机编号，每次重启都会多出一个归档目录。
    """
    gateway = _as_mapping(_as_mapping(config).get("gateway"))
    mode = str(gateway.get("deployment_mode") or "standalone").strip().lower()
    if mode == "standalone" or str(gateway.get("instance_id") or "").strip():
        return None
    return (
        "gateway.instance_id is not configured; each gateway process writes archive files "
        f"under a random instance directory. Set gateway.instance_id for {mode} deployments."
    )


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_bool(value: Any, default: bool, key: str) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    logger.warning(
        "[Archive] gateway.archive.%s=%r is not a boolean; using %s", key, value, default
    )
    return default


def _as_number(
    section: Mapping[str, Any],
    key: str,
    *,
    default: float | int,
    minimum: float = 1,
    integer: bool = False,
) -> float | int:
    value = section.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        number: float | int = int(value) if integer else float(value)
    except (TypeError, ValueError):
        number = -1
    if number < minimum:
        logger.warning(
            "[Archive] gateway.archive.%s=%r is invalid; using %s", key, value, default
        )
        return default
    return number
