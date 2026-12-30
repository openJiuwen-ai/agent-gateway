# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway 日志初始化（``gateway.common.paths.setup_logger`` 的 Gateway 版本）。

默认输出目录为 ``~/.jiuwenswarm/logs/gateway/agent_gateway/``。
``AGENTOS_GATEWAY_LOG_DIR`` 可为 ``gateway.log`` 指定目录。
级别优先取自 ``config-gateway.yaml`` 的 ``logging`` 段，缺失项由共享配置补齐。
根 logger 取所有 handler 的最低阈值，各 handler 分别过滤日志。
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace
from logging.handlers import QueueHandler
from pathlib import Path
from typing import Any, Optional

from e2a.logging_config import (
    LOG_CONFIG_OP_DELETE,
    LOG_CONFIG_OP_FIELD,
    LOGGING_LEVEL_FIELDS,
)
from agent_gateway.common.log_sanitize import (
    JsonOnlyFormatter,
    SensitiveDataFilter,
    install_source_record_masking,
)
from agent_gateway.common.paths import (
    get_config_file,
    get_agent_gateway_logs_dir,
    get_gateway_log_dir,
    get_user_workspace_dir,
    parse_logging_section,
)
from agent_gateway.common.runtime_log_filter import install_runtime_log_filter

logger = logging.getLogger(__name__)


@dataclass
class LoggingLevels:
    """Container for logging level configuration."""
    console: int
    gateway: int
    channel: int
    agent_server: int
    full: int
    # permissions.log has a level of its own when config.yaml writes one; otherwise it follows agent_server.
    permissions: int
    permissions_own: bool = False

    @property
    def logger(self) -> int:
        """Allow records at the lowest threshold of any installed handler."""
        return min(self.console, self.gateway, self.channel, self.agent_server, self.full, self.permissions)


def _parse_log_level(name: Any, default: int = logging.INFO) -> int:
    if type(name) is int:
        return name
    if isinstance(name, str):
        level = logging.getLevelName(name.strip().upper())
        if isinstance(level, int):
            return level
    return default


def _log_component_from_logger_name(name: str) -> str:
    """按 ``logging.getLogger(__name__)`` 的 logger 名划分 gateway / channel / agent_server / permissions（含 security）。"""
    if name.startswith("jiuwenswarm.channels"):
        return "channel"
    if name.startswith("jiuwenswarm.agents.harness.common.rails.permissions"):
        return "permissions"
    if name.startswith("openjiuwen.harness.security") or name.startswith("openjiuwen.harness.rails.security"):
        return "permissions"
    if name.startswith("jiuwenswarm.agents") or name.startswith("jiuwenswarm.server"):
        return "agent_server"
    return "gateway"


class _ComponentNameFilter(logging.Filter):
    """仅放行指定组件（由 logger 名判定）的日志记录。"""

    def __init__(self, component: str) -> None:
        super().__init__()
        self.component = component

    def filter(self, record: logging.LogRecord) -> bool:
        return _log_component_from_logger_name(record.name) == self.component


class _ExcludeComponentFilter(logging.Filter):
    """仅拦截指定组件（由 logger 名判定）的日志记录，其余全部放行。"""

    def __init__(self, component: str) -> None:
        super().__init__()
        self.component = component

    def filter(self, record: logging.LogRecord) -> bool:
        return _log_component_from_logger_name(record.name) != self.component


class _CompositeFilter(logging.Filter):
    """组合多个过滤器，任一通过即放行"""

    def __init__(self, filters: list[logging.Filter]) -> None:
        super().__init__()
        self.filters = filters

    def filter(self, record: logging.LogRecord) -> bool:
        return any(f.filter(record) for f in self.filters)


def _load_logging_config_from_yaml() -> dict[str, Any]:
    """读取配置中的 logging 段（无则空）。

    级别可以在两个文件里：网关自己的 config-gateway.yaml，和与母仓共用的 config.yaml。
    前面的文件里写了的，不再看后面的文件。写成一段的键，段里面的各项分别比较。
    """
    files: list[Path] = []
    for config in (get_config_file(), get_user_workspace_dir() / "config" / "config.yaml"):
        if config not in files:
            files.append(config)
    merged: dict[str, Any] = {}
    for config in reversed(files):
        try:
            content = config.read_text(encoding="utf-8") if config.is_file() else ""
            # Logging reads values only. Round-trip comment preservation makes
            # importing this module parse the entire config on the Front startup path.
            settings = parse_logging_section(content)
        except Exception as e:  # noqa: BLE001 - the other file still names the levels it holds
            logger.warning("load logging config failed, file=%s, caused by=%s", config, e)
            continue
        # Normalize aliases per file so the Gateway config's precedence also
        # applies when it and the shared config use different spellings.
        gateway = settings.get("gateway")
        scoped = dict(gateway) if isinstance(gateway, Mapping) else {}
        file_levels = dict(scoped["files"]) if isinstance(scoped.get("files"), Mapping) else {}
        for name in ("gateway", "channel", "agent_server", "permissions", "full", "runtime"):
            value = _file_level(scoped, name)
            if value is None:
                value = _legacy_file_level(settings, name)
            if value is not None:
                file_levels[name] = value
                file_levels.pop(f"{name}.log", None)
        scoped["files"] = file_levels
        settings["gateway"] = scoped
        for key, value in settings.items():
            previous = merged.get(key)
            if isinstance(value, dict) and isinstance(previous, dict):
                combined = {**previous, **value}
                if isinstance(previous.get("files"), dict) and isinstance(value.get("files"), dict):
                    combined["files"] = {**previous["files"], **value["files"]}
                merged[key] = combined
            else:
                merged[key] = value
    return merged


def _file_level(section: Mapping[str, Any], name: str) -> Any:
    for entries in (section.get("files"), section):
        if isinstance(entries, Mapping):
            for key in (f"{name}.log", name):
                value = entries.get(key)
                if value is not None:
                    return value
    return None


def _legacy_file_level(section: Mapping[str, Any], name: str) -> Any:
    if name in ("agent_server", "permissions"):
        server = section.get("server")
        if isinstance(server, Mapping) and server.get(name) is not None:
            return server[name]
    if name == "runtime":
        runtime = section.get("runtime")
        return runtime.get("openjiuwen_runtime") if isinstance(runtime, Mapping) else None
    value = section.get(name)
    if isinstance(value, Mapping):
        return value.get(name) if name == "channel" else None
    return value


def configured_log_level(directory: str, name: str, *, section: dict[str, Any] | None = None) -> int:
    """Resolve a log threshold against its service and the global default."""
    section = _load_logging_config_from_yaml() if section is None else section
    default = _parse_log_level(section.get("level"))
    entry = section.get(directory)
    if not isinstance(entry, Mapping):
        return default
    return _parse_log_level(_file_level(entry, name), _parse_log_level(entry.get("level"), default))


def _resolve_log_rotation(section: dict[str, Any]) -> tuple[int, int]:
    from openjiuwen.core.common.logging import LogManager

    rotation = LogManager.resolve_file_rotation(section, "gateway", warn=logger.warning)
    return rotation["max_bytes"], rotation["backup_count"]


def _resolve_logging_levels(
    log_level_override: Optional[str],
    *,
    section: dict[str, Any] | None = None,
) -> LoggingLevels:
    """返回日志级别配置。"""
    cfg = _load_logging_config_from_yaml() if section is None else section
    base = _parse_log_level(cfg.get("level"))
    gateway_section = cfg.get("gateway")
    scoped = gateway_section if isinstance(gateway_section, Mapping) else {}
    service_level = _parse_log_level(scoped.get("level"), base)

    def _written(key: str) -> Any:
        value = _file_level(scoped, key)
        if value is not None:
            return value
        return _legacy_file_level(cfg, key)

    console = _parse_log_level(os.getenv("LOG_LEVEL"), _parse_log_level(cfg.get("console_level"), base))
    gateway = _parse_log_level(_written("gateway"), service_level)
    channel = _parse_log_level(_written("channel"), service_level)
    agent_server = _parse_log_level(_written("agent_server"), service_level)
    permissions_own = _written("permissions") is not None
    permissions = _parse_log_level(_written("permissions"), agent_server)
    full = _parse_log_level(_written("full"), service_level)

    if log_level_override is not None:
        v = _parse_log_level(log_level_override)
        console = gateway = channel = agent_server = full = v
        # The management payload can set the base level while permissions stays in YAML.
        if not permissions_own:
            permissions = v

    return LoggingLevels(console, gateway, channel, agent_server, full, permissions, permissions_own)


def _reconfigure_stdio_utf8() -> None:
    """把 ``sys.stdout`` / ``sys.stderr`` 原地重配置为 UTF-8。

    Windows 控制台默认编码常为 cp1252，无法编码中文日志消息（例如扩展加载器的
    ``[ExtensionLoader] 开始搜索扩展路径``），会导致 ``logging.StreamHandler.emit``
    抛出 ``UnicodeEncodeError``；随后的 ``logging.handleError`` 想把异常栈打印到
    ``sys.stderr``，又因同一编码问题二次失败，连锁中断启动。这里在日志体系初始化前
    把标准流原地改为 UTF-8 + ``backslashreplace``，覆盖 emit / handleError / print 三个路径。
    """
    for _stream in (sys.stdout, sys.stderr):
        _reconfigure = getattr(_stream, "reconfigure", None)
        if not callable(_reconfigure):
            continue
        try:
            _reconfigure(encoding="utf-8", errors="backslashreplace")
        except (ValueError, OSError, RuntimeError):
            # 流已被使用 / 不支持重配置：忽略，保留原流，避免影响启动。
            pass


_GATEWAY_LOGGING_CONFIGURED_ATTR = "_gateway_logging_configured"
_EXPLICIT_LOG_DIRECTORY_ATTR = "_agent_gateway_explicit_log_directory"
_CONFIGURED_LOG_DIRECTORY_ATTR = "_agent_gateway_configured_log_directory"


def _is_gateway_logging_configured(target: logging.Logger) -> bool:
    """幂等标记放在 logger 实例上，模块 reload 后仍能生效。"""
    return bool(getattr(target, _GATEWAY_LOGGING_CONFIGURED_ATTR, False))


def _mark_gateway_logging_configured(target: logging.Logger) -> None:
    setattr(target, _GATEWAY_LOGGING_CONFIGURED_ATTR, True)


def setup_gateway_logger(
    log_level: Optional[str] = None,
    *,
    log_directory: Path | None = None,
    console_only: bool = False,
) -> logging.Logger:
    """配置 ``gateway`` 根日志：控制台 + 分组件文件 + 汇总 full.log。

    文件、目录、级别语义与母仓 ``setup_logger`` 保持一致；区别是本函数只负责
    ``gateway`` 这一棵 logger 树，不再向上挂到 ``jiuwenswarm``。

    幂等。共同安装场景下母仓 ``setup_logger`` 已把 ``gateway`` logger 挂到
    ``jiuwenswarm`` 根并装好 handler，此时直接复用，避免同一批日志重复落盘；
    独立安装（无母仓 handler）时由本函数完成配置。
    入口模块加载时可先配置控制台，进程启动时再挂载 Core 文件 handler。
    """
    root = logging.getLogger("gateway")
    host_logging_configured = bool(logging.getLogger("jiuwenswarm").handlers)
    if log_directory is not None:
        requested_directory = log_directory.resolve()
        configured_directory = getattr(root, _EXPLICIT_LOG_DIRECTORY_ATTR, None)
        if configured_directory is None:
            configured_directory = getattr(root, _CONFIGURED_LOG_DIRECTORY_ATTR, None)
        if configured_directory is not None:
            if configured_directory == requested_directory:
                return root
            raise RuntimeError(
                "gateway logging already configured with log directory "
                f"{configured_directory}; requested log directory {requested_directory}"
            )
        if _is_gateway_logging_configured(root):
            raise RuntimeError(
                f"gateway logging already configured with log directory "
                f"{configured_directory or 'managed by the parent process'}; "
                f"requested log directory {requested_directory}"
            )
    else:
        if _is_gateway_logging_configured(root):
            return root

        if host_logging_configured:
            _mark_gateway_logging_configured(root)
            return root

    install_runtime_log_filter()
    _reconfigure_stdio_utf8()
    section = _load_logging_config_from_yaml()
    levels = _resolve_logging_levels(log_level, section=section)
    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    privacy_filter = SensitiveDataFilter()

    file_handlers = []
    logs_root = None
    if not console_only:
        file_handlers, logs_root = _create_gateway_file_handlers(
            log_directory, section, levels, formatter, privacy_filter,
        )

    root.setLevel(levels.logger if file_handlers else levels.console)
    root.propagate = False
    if not host_logging_configured:
        package_logger = logging.getLogger("agent_gateway")
        # Standalone Gateway overrides the parent set by Logger.manager.
        # Package records stop at gateway before reaching Python's root handlers.
        package_logger.parent = root
        package_logger.setLevel(logging.NOTSET)
        package_logger.propagate = True
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()
    for handler in file_handlers:
        root.addHandler(handler)
    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(levels.console)
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(privacy_filter)
    root.addHandler(stream_handler)

    install_source_record_masking()
    if logs_root is not None:
        setattr(root, _CONFIGURED_LOG_DIRECTORY_ATTR, logs_root.resolve())
        if log_directory is not None:
            setattr(root, _EXPLICIT_LOG_DIRECTORY_ATTR, requested_directory)
        _mark_gateway_logging_configured(root)
    return root


def _create_gateway_file_handlers(
    log_directory: Path | None,
    section: dict[str, Any],
    levels: LoggingLevels,
    formatter: logging.Formatter,
    privacy_filter: SensitiveDataFilter,
) -> tuple[list[logging.FileHandler], Path | None]:
    from openjiuwen.core.common.logging import LogManager

    if not callable(getattr(LogManager, "create_file_handler", None)) or not callable(
        getattr(LogManager, "resolve_file_rotation", None)
    ):
        logger.warning("Agent Core does not provide the Gateway file logging API. Using console logging.")
        return [], None

    logs_root = log_directory if log_directory is not None else get_agent_gateway_logs_dir()
    logs_root.mkdir(parents=True, exist_ok=True)
    max_bytes, backup_count = _resolve_log_rotation(section)
    handlers = []

    def _add_rotating(
        stack: ExitStack,
        filename: str,
        level: int,
        name_filter: Optional[logging.Filter] = None,
        custom_formatter: Optional[logging.Formatter] = None,
        target_dir: Optional[Path] = None,
    ) -> None:
        base_dir = target_dir if target_dir is not None else logs_root
        h = LogManager.create_file_handler(
            base_dir / filename,
            level=level,
            max_bytes=max_bytes,
            backup_count=backup_count,
            lock_on_log_file=True,
            formatter=custom_formatter if custom_formatter is not None else formatter,
            owner_only=True,
        )
        stack.callback(h.close)
        if name_filter is not None:
            h.addFilter(name_filter)
        h.addFilter(privacy_filter)
        handlers.append(h)

    gateway_log_dir = get_gateway_log_dir() if log_directory is None else None
    if gateway_log_dir is not None:
        try:
            gateway_log_dir.mkdir(parents=True, exist_ok=True)
            probe = gateway_log_dir / ".write_probe"
            probe.touch()
            probe.unlink()
        except OSError as exc:
            print(
                f"[gateway] gateway log dir {gateway_log_dir} is not writable ({exc}); "
                f"falling back to {logs_root}",
                file=sys.stderr,
            )
            gateway_log_dir = None

    with ExitStack() as stack:
        _add_rotating(
            stack, "gateway.log", levels.gateway, _ComponentNameFilter("gateway"),
            target_dir=gateway_log_dir,
        )
        _add_rotating(stack, "channel.log", levels.channel, _ComponentNameFilter("channel"))
        _add_rotating(
            stack, "agent_server.log", levels.agent_server,
            _CompositeFilter([_ComponentNameFilter("agent_server"), _ComponentNameFilter("permissions")]),
        )
        _add_rotating(stack, "full.log", levels.full, _ExcludeComponentFilter("gateway"))
        _add_rotating(
            stack, "permissions.log", levels.permissions,
            _ComponentNameFilter("permissions"), JsonOnlyFormatter(),
        )
        stack.pop_all()
    return handlers, logs_root


_FILE_LEVEL_ATTR_BY_NAME: dict[str, str] = {
    "gateway.log": "gateway",
    "gateway.json": "gateway",
    "channel.log": "channel",
    "channel.json": "channel",
    "agent_server.log": "agent_server",
    "agent_server.json": "agent_server",
    "full.log": "full",
    "full.json": "full",
    "permissions.log": "permissions",
}


def update_gateway_log_levels(
    log_level: Optional[str] = None,
    *,
    console_level: Optional[str] = None,
    gateway: Optional[str] = None,
    channel: Optional[str] = None,
    agent_server: Optional[str] = None,
    full: Optional[str] = None,
    permissions: Optional[str] = None,
) -> logging.Logger:
    """运行时动态更新 gateway 根日志及各 handler 的级别，无需重建 handler。

    Handler 分类只用标准库基类（QueueHandler / FileHandler / StreamHandler）加
    文件名映射，不依赖装配侧的 handler 子类——独立安装（gateway 自有装配）与
    共同安装（复用母仓 ``jiuwenswarm`` 树装配）两种形态下同样正确。
    """
    levels = _resolve_logging_levels(log_level)
    overrides = {
        "console": console_level,
        "gateway": gateway,
        "channel": channel,
        "agent_server": agent_server,
        "full": full,
        "permissions": permissions,
    }
    for attr, value in overrides.items():
        if value is not None:
            levels = replace(levels, **{attr: _parse_log_level(value, getattr(levels, attr))})
    if permissions is None and not levels.permissions_own:
        # permissions.log has no level of its own: it follows agent_server, also when that is changed here.
        levels = replace(levels, permissions=levels.agent_server)
    root = logging.getLogger("gateway")
    if not root.handlers and logging.getLogger("jiuwenswarm").handlers:
        # 共同安装形态：setup_gateway_logger 复用母仓装配，handlers 在母仓树上。
        root = logging.getLogger("jiuwenswarm")

    def update_handler(h: logging.Handler) -> None:
        if isinstance(h, QueueHandler):
            # fan-out 包装（母仓 _QueuedHandler 形态）经 .handlers 递归更新；
            # 标准单体 QueueHandler 无内嵌 handler，跳过。
            targets = getattr(h, "handlers", None)
            if targets:
                for target in targets:
                    update_handler(target)
                h.setLevel(min(target.level for target in targets))
        elif isinstance(h, logging.FileHandler):
            attr = _FILE_LEVEL_ATTR_BY_NAME.get(Path(h.baseFilename).name)
            if attr is not None:
                h.setLevel(getattr(levels, attr))
        elif isinstance(h, logging.StreamHandler):
            h.setLevel(levels.console)

    root.setLevel(levels.logger)
    for h in root.handlers:
        update_handler(h)
    return root


def logging_config_row_to_dict(obj: dict[str, Any] | Any) -> dict[str, Any]:
    """DB 行 / WS payload → logging 配置字典（字段名收口在 e2a）。"""
    if isinstance(obj, dict):
        get = obj.get
    else:

        def get(key: str, default: Any = None) -> Any:
            return getattr(obj, key, default)
    return {
        key: get(key, "INFO" if key == "level" else None)
        for key in LOGGING_LEVEL_FIELDS
    }


def apply_logging_config_payload(payload: dict[str, Any] | None) -> None:
    """DB 行 / WS payload → :func:`update_gateway_log_levels` 调用。"""
    if not payload or payload.get(LOG_CONFIG_OP_FIELD) == LOG_CONFIG_OP_DELETE:
        update_gateway_log_levels()
        return
    kwargs: dict[str, Any] = {}
    if payload.get("level") is not None:
        kwargs["log_level"] = str(payload["level"])
    for key in (*LOGGING_LEVEL_FIELDS, "permissions"):
        if key == "level":
            continue
        if payload.get(key) is not None:
            kwargs[key] = str(payload[key])
    update_gateway_log_levels(**kwargs)


__all__ = [
    "apply_logging_config_payload",
    "logging_config_row_to_dict",
    "setup_gateway_logger",
    "update_gateway_log_levels",
]
