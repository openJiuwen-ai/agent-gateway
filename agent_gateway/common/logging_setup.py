# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway 日志初始化（``gateway.common.paths.setup_logger`` 的 Gateway 版本）。

输出目录为 ``~/.jiuwenswarm/logs/gateway/agent_gateway/``；``gateway.log`` 可通过
``AGENTOS_GATEWAY_LOG_DIR`` 独立存放。级别取自共享 ``config.yaml`` 的
``logging`` 段。handler / 级别 / 过滤器的定义与母仓逐行一致，仅根 logger
从 ``jiuwenswarm`` 换成 ``gateway``。已知偏差：根级别聚合把 ``console``
一并纳入（母仓不含）——否则 ``console_level`` 单独下调时记录会在根
logger 的 ``isEnabledFor`` 阶段被拦，控制台阈值字段对用户失效。
"""

from __future__ import annotations

import datetime
import logging
import os
import re
import shutil
import sys
from dataclasses import dataclass, replace
from logging.handlers import BaseRotatingHandler, QueueHandler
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

# 单文件轮转阈值与保留份数（与母仓一致）
_LOG_FILE_MAX_BYTES = 20 * 1024 * 1024
_LOG_FILE_BACKUP_COUNT = 20

# Linux 上日志仅允许所有者读写：服务常以 root 启动，umask 派生的 0644
# 会让本机任意用户读到业务日志。Windows ACL / macOS 权限语义不同，不在本次收紧范围。
_LOG_FILE_MODE = 0o600
_LOG_PERMISSIONS_RESTRICTED = sys.platform.startswith("linux")


def _restrict_log_permissions(path: Path | str) -> None:
    """Best-effort chmod on Linux; a permission failure must not break logging."""
    if not _LOG_PERMISSIONS_RESTRICTED:
        return
    try:
        os.chmod(path, _LOG_FILE_MODE)
    except OSError as exc:
        logger.warning(
            "Failed to set %s permissions to %#o: %s",
            path, _LOG_FILE_MODE, exc,
        )


@dataclass
class LoggingLevels:
    """Container for logging level configuration."""
    logger: int
    console: int
    gateway: int
    channel: int
    agent_server: int
    full: int
    # permissions.log has a level of its own when config.yaml writes one; otherwise it follows agent_server.
    permissions: int
    permissions_own: bool = False


class SafeRotatingFileHandler(BaseRotatingHandler):
    """Safe rotating file handler"""

    def __init__(self, filename, maxBytes=0, backupCount=0, encoding=None,
                 delay=False, errors=None):
        """Initialize the handler."""
        super().__init__(filename, 'a', encoding, errors)
        self.max_bytes = maxBytes
        self.backup_count = backupCount
        self._current_filename = filename

        if delay:
            self.stream = None

        if _LOG_PERMISSIONS_RESTRICTED:
            # Upgrade path: older releases honoured umask (0644); tighten the
            # active log and rotated backups as soon as the handler starts.
            self._restrict_existing_files()

    def _restrict_existing_files(self) -> None:
        """Tighten the active log and rotated backups left by older releases."""
        base_path = Path(self.baseFilename)
        if base_path.exists():
            _restrict_log_permissions(base_path)
        try:
            backups = base_path.parent.glob(f"{base_path.stem}_*{base_path.suffix}")
            for backup in backups:
                if backup.is_file() and backup != base_path:
                    _restrict_log_permissions(backup)
        except OSError:
            pass

    def _open(self):
        # Create with 0600 from the start (umask must not widen it), then
        # tighten a file inherited from an older release.
        if _LOG_PERMISSIONS_RESTRICTED:
            os.close(
                os.open(
                    self.baseFilename,
                    os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                    _LOG_FILE_MODE,
                )
            )
        stream = super()._open()
        _restrict_log_permissions(self.baseFilename)
        return stream

    def shouldRollover(self, record):
        """
        Determine if rollover should occur.

        Returns True if the log file size exceeds maxBytes.
        """
        if self.stream is None:
            return False
        if self.max_bytes > 0:
            msg = "%s\n" % self.format(record)
            self.stream.seek(0, 2)  # Seek to end of file
            if self.stream.tell() + len(msg) >= self.max_bytes:
                return True
        return False

    def doRollover(self):
        """
        Perform log rotation to keep app.log as the active log file.
        """
        base_path = Path(self.baseFilename)

        timestamp = datetime.datetime.now(tz=datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_filename = base_path.parent / f"{base_path.stem}_{timestamp}{base_path.suffix}"

        try:
            if base_path.exists():
                # copy2 preserves the source mode; tighten first so a log
                # inherited from an older release cannot seed a 0644 backup.
                _restrict_log_permissions(base_path)
                shutil.copy2(base_path, backup_filename)
                _restrict_log_permissions(backup_filename)
        except OSError as e:
            print(f"WARNING: Could not copy log file to backup: {e}", file=sys.stderr)

        # Clean up old backup files
        self._cleanup_old_backups()

        try:
            if self.stream:
                self.stream.seek(0)  # Seek to beginning
                self.stream.truncate(0)  # Truncate to 0 bytes
        except OSError as e:
            print(f"WARNING: Could not truncate log file: {e}", file=sys.stderr)

    def _cleanup_old_backups(self):
        """
        Remove old backup files if they exceed backupCount.

        Backup files are sorted by modification time (oldest first).
        """
        if self.backup_count <= 0:
            return

        try:
            base_path = Path(self.baseFilename)
            log_dir = base_path.parent

            backup_files = []
            for f in log_dir.glob(f"{base_path.stem}_*{base_path.suffix}"):
                if f.is_file() and f != base_path:
                    backup_files.append(f)

            # Sort by modification time (oldest first)
            backup_files.sort(key=lambda x: x.stat().st_mtime)

            # Remove excess files
            files_to_delete = len(backup_files) - self.backup_count
            if files_to_delete > 0:
                for f in backup_files[:files_to_delete]:
                    try:
                        f.unlink()
                    except OSError as e:
                        print(f"WARNING: Could not delete old log file {f}: {e}", file=sys.stderr)
        except Exception as e:
            print(f"WARNING: Error during backup cleanup: {e}", file=sys.stderr)


def _parse_log_level(name: str, default: int = logging.INFO) -> int:
    """Parse level name to logging module constant."""
    if not name or not isinstance(name, str):
        return default
    return getattr(logging, name.strip().upper(), default)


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
        for key, value in settings.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = {**merged[key], **value}
            else:
                merged[key] = value
    return merged


def configured_log_level(directory: str, name: str) -> int:
    """logging 段里一个日志的级别：写在 directory 那一段里的用它，没写用 level。"""
    section = _load_logging_config_from_yaml()
    default = _parse_log_level(str(section.get("level", "INFO")))
    entry = section.get(directory)
    if isinstance(entry, dict) and entry.get(name) is not None:
        return _parse_log_level(str(entry.get(name)), default)
    return default


def _resolve_logging_levels(
    log_level_override: Optional[str],
) -> LoggingLevels:
    """返回日志级别配置。"""
    cfg = _load_logging_config_from_yaml()
    base = _parse_log_level(str(cfg.get("level", "INFO")))

    def _written(key: str, section: str | None = None) -> Any:
        """一个级别的值：可以在 logging 段的最外面，也可以在它所在的目录那一段里。"""
        entry = cfg.get(section) if section is not None else None
        if isinstance(entry, dict) and entry.get(key) is not None:
            return entry.get(key)
        value = cfg.get(key)
        if isinstance(value, dict):
            # gateway、channel 既是目录那一段的名字，又是级别的键名。写成目录那一段时，
            # 这个日志的级别写在段里面，键名不变。
            return value.get(key)
        return value

    def _coerce(key: str, section: str | None = None) -> int:
        value = _written(key, section)
        if value is not None:
            return _parse_log_level(str(value), base)
        return base

    console = _coerce("console_level")
    env_console = os.getenv("LOG_LEVEL")
    if env_console:
        console = _parse_log_level(env_console, console)

    gateway = _coerce("gateway")
    channel = _coerce("channel")
    agent_server = _coerce("agent_server", "server")
    permissions_own = _written("permissions", "server") is not None
    permissions = _coerce("permissions", "server") if permissions_own else agent_server
    full = _coerce("full")

    if log_level_override is not None:
        v = _parse_log_level(log_level_override)
        console = gateway = channel = agent_server = full = permissions = v
        permissions_own = False
        logger_level = v
    else:
        # console 纳入根闸：console_level 单独下调必须可见（用户可见字段语义），
        # 各文件 handler 仍按自身级别过滤，文件日志不会因此变详细。
        # 与母仓实现的偏差点，见模块头注释。
        logger_level = min(gateway, channel, agent_server, full, console)

    return LoggingLevels(logger_level, console, gateway, channel, agent_server, full, permissions, permissions_own)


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
) -> logging.Logger:
    """配置 ``gateway`` 根日志：控制台 + 分组件文件 + 汇总 full.log。

    文件、目录、级别语义与母仓 ``setup_logger`` 保持一致；区别是本函数只负责
    ``gateway`` 这一棵 logger 树，不再向上挂到 ``jiuwenswarm``。

    幂等。共同安装场景下母仓 ``setup_logger`` 已把 ``gateway`` logger 挂到
    ``jiuwenswarm`` 根并装好 handler，此时直接复用，避免同一批日志重复落盘；
    独立安装（无母仓 handler）时由本函数完成配置。
    """
    root = logging.getLogger("gateway")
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

        if logging.getLogger("jiuwenswarm").handlers:
            _mark_gateway_logging_configured(root)
            return root

    install_runtime_log_filter()
    _reconfigure_stdio_utf8()
    logs_root = log_directory if log_directory is not None else get_agent_gateway_logs_dir()
    logs_root.mkdir(parents=True, exist_ok=True)

    levels = _resolve_logging_levels(log_level)
    root.setLevel(levels.logger)
    root.propagate = False
    for handler in root.handlers[:]:
        handler.close()
        root.removeHandler(handler)

    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    privacy_filter = SensitiveDataFilter()

    def _add_rotating(
        filename: str,
        level: int,
        name_filter: Optional[logging.Filter] = None,
        custom_formatter: Optional[logging.Formatter] = None,
        target_dir: Optional[Path] = None,
    ) -> None:
        base_dir = target_dir if target_dir is not None else logs_root
        h = SafeRotatingFileHandler(
            filename=base_dir / filename,
            maxBytes=_LOG_FILE_MAX_BYTES,
            backupCount=_LOG_FILE_BACKUP_COUNT,
            encoding="utf-8",
        )
        h.setLevel(level)
        h.setFormatter(custom_formatter if custom_formatter is not None else formatter)
        if name_filter is not None:
            h.addFilter(name_filter)
        h.addFilter(privacy_filter)
        root.addHandler(h)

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

    _add_rotating(
        "gateway.log", levels.gateway, _ComponentNameFilter("gateway"),
        target_dir=gateway_log_dir,
    )
    _add_rotating("channel.log", levels.channel, _ComponentNameFilter("channel"))
    _add_rotating(
        "agent_server.log", levels.agent_server,
        _CompositeFilter([_ComponentNameFilter("agent_server"), _ComponentNameFilter("permissions")]),
    )
    _add_rotating("full.log", levels.full, _ExcludeComponentFilter("gateway"))
    _add_rotating(
        "permissions.log", levels.permissions,
        _ComponentNameFilter("permissions"), JsonOnlyFormatter(),
    )

    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(levels.console)
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(privacy_filter)
    root.addHandler(stream_handler)

    install_source_record_masking()
    setattr(root, _CONFIGURED_LOG_DIRECTORY_ATTR, logs_root.resolve())
    if log_directory is not None:
        setattr(root, _EXPLICIT_LOG_DIRECTORY_ATTR, requested_directory)
    _mark_gateway_logging_configured(root)
    return root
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
    # console 一并纳入根闸：console_level 单独下调必须可见，各文件 handler
    # 仍按自身级别过滤（与 _resolve_logging_levels 内聚合口径一致）。
    levels = replace(
        levels,
        logger=min(
            levels.gateway,
            levels.channel,
            levels.agent_server,
            levels.full,
            levels.console,
        ),
    )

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
    for key in LOGGING_LEVEL_FIELDS:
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
