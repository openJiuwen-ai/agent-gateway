# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""openjiwen / openjiuwen_runtime 日志引导（gateway 自包含版本）。

与母仓 ``jiuwenswarm.common.utils.configure_*`` 语义一致；gateway 包不依赖
jiuwenswarm，独立安装时同样把第三方日志钉到平铺根目录的 logs/，避免相对 cwd 落盘。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Optional

from agent_gateway.common.log_sanitize import SensitiveDataFilter
from agent_gateway.common.paths import (
    get_config_dir,
    get_default_logs_dir,
    get_gateway_logs_dir,
    get_runtime_log_file,
)

logger = logging.getLogger(__name__)
_RUNTIME_LOGGER_NAMES = ("openjiuwen_runtime", "e2a")
_core_lock = threading.RLock()
_core_configured = False


def ensure_openjiuwen_core_logging() -> None:
    """Configure once, before SDK-dependent extensions or optional account APIs."""
    global _core_configured
    with _core_lock:
        if not _core_configured:
            configure_openjiuwen_core_logging(suppress_level=logging.CRITICAL)
            _core_configured = True


def configure_openjiuwen_runtime_logging(*, console_only: bool = False) -> None:
    """Configure console output and share a process log between Runtime SDK and E2A."""
    try:
        from openjiuwen_runtime.foundation.log import setup_logging

        if console_only:
            setup_logging(log_file="disabled")
            return
    except Exception as exc:  # noqa: BLE001
        logger.warning("openjiuwen runtime logging bootstrap failed: %s", exc)
        return

    runtime_logger, e2a_logger = map(logging.getLogger, _RUNTIME_LOGGER_NAMES)
    level = logging.INFO
    try:
        for previous in runtime_logger.handlers[:]:
            if previous.get_name() == f"{runtime_logger.name}.file":
                runtime_logger.removeHandler(previous)
                e2a_logger.removeHandler(previous)
                previous.close()

        from agent_gateway.common.logging_setup import (
            _load_logging_config_from_yaml,
            _resolve_log_rotation,
            configured_log_level,
        )
        from openjiuwen.core.common.logging import LogManager

        section = _load_logging_config_from_yaml()
        level = configured_log_level("gateway", "runtime", section=section)
        max_bytes, backup_count = _resolve_log_rotation(section)
        setup_logging(log_file="disabled")
        handler = LogManager.attach_file_handler(
            runtime_logger,
            get_runtime_log_file(),
            level=level,
            max_bytes=max_bytes,
            backup_count=backup_count,
            lock_on_log_file=True,
            privacy_filter=SensitiveDataFilter(),
            owner_only=True,
        )
        e2a_logger.addHandler(handler)
    except Exception as exc:  # noqa: BLE001
        logger.warning("openjiuwen runtime logging could not attach the Core handler: %s", exc)
        try:
            _configure_runtime_sdk_file_logging(level)
        except Exception as fallback_exc:  # noqa: BLE001
            logger.warning("openjiuwen runtime SDK file logging fallback failed: %s", fallback_exc)
            return

    for source in (runtime_logger, e2a_logger):
        if level != logging.NOTSET and level < source.getEffectiveLevel():
            source.setLevel(level)


def _configure_runtime_sdk_file_logging(level: int) -> None:
    from openjiuwen_runtime.foundation.log import setup_logging

    # The SDK rotates its own file independently of writers using Core.
    log_file = (get_default_logs_dir() / "runtime" / "openjiuwen_runtime.log").resolve()
    setup_logging(log_file=str(log_file))
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename) == log_file:
            handler.setLevel(level)
            handler.addFilter(lambda record: record.name.partition(".")[0] in _RUNTIME_LOGGER_NAMES)
            handler.addFilter(SensitiveDataFilter())


def _configure_core_log_config(config: dict[str, Any]) -> None:
    from openjiuwen.core.common.logging import LogManager
    from openjiuwen.core.common.logging.log_config import configure_log_config

    # Core introduced active-file locking with the shared file-handler API.
    if config["backend"] == "default" and callable(getattr(LogManager, "create_file_handler", None)):
        config = {**config, "lock_on_log_file": True}
    configure_log_config(config)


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
            from openjiuwen.core.common.logging.log_config import LogConfig

            config = LogConfig(str(_logging_yaml)).get_snapshot()
            _configure_core_log_config(config)
            user_managed = True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "openjiwen core logging: failed to load %s; using built-in config: %s",
                _logging_yaml,
                exc,
            )
    if not user_managed:
        try:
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
            }
            _configure_core_log_config(built_in_config)
        except Exception as exc:  # noqa: BLE001
            logger.warning("openjiwen core logging bootstrap failed: %s", exc)
        if suppress_level is not None:
            from openjiuwen.core.common.logging import LogManager

            for core_logger in LogManager.get_all_loggers().values():
                core_logger.set_level(suppress_level)
    return user_managed
