# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""openjiwen / openjiuwen_runtime 日志引导（gateway 自包含版本）。

与母仓 ``jiuwenswarm.common.utils.configure_*`` 语义一致；gateway 包不依赖
jiuwenswarm，独立安装时同样把第三方日志钉到平铺根目录的 logs/，避免相对 cwd 落盘。
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Optional

from agent_gateway.common.paths import (
    get_config_dir,
    get_gateway_logs_dir,
    get_run_dir,
    get_runtime_logs_dir,
)

logger = logging.getLogger(__name__)
_core_lock = threading.RLock()
_core_configured = False


def ensure_openjiuwen_core_logging() -> None:
    """Configure once, before SDK-dependent extensions or optional account APIs."""
    global _core_configured
    with _core_lock:
        if not _core_configured:
            configure_openjiuwen_core_logging(suppress_level=logging.CRITICAL)
            _core_configured = True


def configure_openjiuwen_runtime_logging() -> None:
    """把 openjiuwen_runtime foundation 文件日志钉到 logs/runtime。

    SDK 自带 logging.yaml 的 file handler filename 相对进程 cwd 解析，须在
    首次 ``get_logger()`` 之前调用；入口进程应在模块顶部调用。
    失败仅告警，不抛出。
    """
    try:
        from openjiuwen_runtime.foundation.log import setup_logging

        log_file = get_runtime_logs_dir() / "openjiuwen_runtime.log"
        setup_logging(log_file=str(log_file))
        # The package decides the level of its own log; the level configured for this file is set afterwards.
        from agent_gateway.common.logging_setup import configured_log_level

        _set_runtime_file_level(log_file, configured_log_level("runtime", "openjiuwen_runtime"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("openjiuwen runtime logging bootstrap failed: %s", exc)


def _set_runtime_file_level(log_file: Path, level: int) -> None:
    """Set the level of the file handler on the root logger that writes ``log_file``."""
    target = os.path.normcase(os.path.abspath(os.fspath(log_file)))
    for handler in logging.getLogger().handlers:
        base = getattr(handler, "baseFilename", None)
        if base and os.path.normcase(os.path.abspath(base)) == target:
            handler.setLevel(level)


def configure_openjiuwen_core_logging(*, suppress_level: Optional[int] = None) -> bool:
    """把 openjiwen core LogManager 日志配置到网关进程：只输出到控制台，不建日志文件。

    默认 ``log_path`` 相对进程 cwd 解析，须在任何 ``LogManager.get_logger()``
    之前调用：``config/logging.yaml`` 存在则整份加载，否则按备用 dict
    配置（openjiuwen 自己的日志只输出到控制台；interface、prompt_builder、performance
    三个类别不建文件）。
    失败仅告警，不抛出。

    Args:
        suppress_level: 用户未自管 ``logging.yaml`` 时，将全部 openjiwen core
            logger 级别压至该值；``None`` 表示不压制。

    Returns:
        True 表示已应用用户自管的 ``logging.yaml``；yaml 缺失、加载失败
        回退内置配置或整体失败时为 False。
    """
    user_managed = False
    _logging_yaml = get_config_dir() / "logging.yaml"
    if _logging_yaml.exists():
        try:
            from openjiuwen.core.common.logging.log_config import configure_log

            configure_log(str(_logging_yaml))
            user_managed = True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "openjiwen core logging: failed to load %s; using built-in config: %s",
                _logging_yaml,
                exc,
            )
    if not user_managed:
        try:
            from openjiuwen.core.common.logging.log_config import configure_log_config

            # 本引导先于 openjiwen 导入执行：reset 后的业务 logger 均在之后才创建，
            # 压制意图必须进全局配置快照（level 供 reset 后新建 logger 继承），
            # 仅 set_level 存量 logger 压不住后续创建的。
            built_in_config = {
                "backend": "default",
                "level": logging.getLevelName(
                    suppress_level if suppress_level is not None else logging.INFO
                ),
                "log_path": f"{get_gateway_logs_dir()}/",
                "log_file": "jiuwen.log",
                "output": ["console"],
                "structured_output_format": "json",
                "interface_log_file": "interface/jiuwen_interface.log",
                "prompt_builder_interface_log_file": "interface/jiuwen_prompt_builder_interface.log",
                "performance_log_file": "performance/jiuwen_performance.log",
                "interface_output": [],
                "performance_output": [],
                # Rotation lock files of these logs go to the run directory of the data root.
                "lock_path": f"{get_run_dir()}/",
            }
            try:
                configure_log_config(built_in_config)
            except Exception:  # noqa: BLE001 - an older openjiuwen does not know the lock_path key
                configure_log_config({
                    key: value for key, value in built_in_config.items() if key != "lock_path"
                })
        except Exception as exc:  # noqa: BLE001
            logger.warning("openjiwen core logging bootstrap failed: %s", exc)
        if suppress_level is not None:
            from openjiuwen.core.common.logging import LogManager

            for core_logger in LogManager.get_all_loggers().values():
                core_logger.set_level(suppress_level)
    return user_managed
