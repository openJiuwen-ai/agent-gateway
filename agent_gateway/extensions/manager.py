from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from typing import Any

from agent_gateway.southbound.orchestration.mode import AgentClientModeError, read_agent_client_mode
from agent_gateway.common.config import get_config
from agent_gateway.common.paths import get_application_plugins_dir, logger
from agent_gateway.common.security.link_tls import LinkTLSError
from agent_gateway.extensions.loader import ExtensionLoader
from agent_gateway.extensions.registry import ExtensionRegistry
from agent_gateway.extensions.sdk.peer import PeerBindingError

_DEFAULT_PACKAGE_EXTENSION_DIR = ("agent_gateway", "extensions")
_DEFAULT_EXTENSION_DIR = "/".join(_DEFAULT_PACKAGE_EXTENSION_DIR)


def _is_default_package_extension_dir(path: Path) -> bool:
    parts = tuple(part.lower() for part in path.parts if part not in ("", "."))
    return parts == _DEFAULT_PACKAGE_EXTENSION_DIR


def _extension_search_path_candidates(path_value: str) -> list[Path]:
    path = Path(path_value)
    if path.is_absolute():
        return [path]

    candidates = [path.resolve()]
    if _is_default_package_extension_dir(path):
        candidates.append(Path(__file__).resolve().parent)
    elif path.parts == ("jiuwenswarm", "extensions"):
        # Resolve the explicitly configured Swarm package without importing it.
        # Standalone Gateway deployments need not install Swarm.
        spec = importlib.util.find_spec("jiuwenswarm")
        if spec is not None and spec.submodule_search_locations:
            candidates.extend(Path(root) / "extensions" for root in spec.submodule_search_locations)
    return candidates


def _split_extension_dirs(value: str) -> list[str]:
    # 按需求使用 ';' 分割
    return [p.strip() for p in value.split(";") if p.strip()]


def _dedupe_extension_dirs(paths: list[str]) -> list[str]:
    seen: set[tuple[str, ...]] = set()
    result: list[str] = []
    for path in paths:
        key = tuple(part.lower() for part in Path(path).parts if part not in ("", "."))
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return result


def _extension_dir_paths_from_config(cfg: dict) -> list[str]:
    """读取扩展搜索目录配置。

    - ``extensions.extension_dirs``：额外搜索目录，';' 分割（支持绝对路径）；
    - ``extensions.include_package_extensions``：是否包含包内默认目录
      ``agent_gateway/extensions``（默认 true）。独立部署可置 false，
      仅经显式目录加载所需扩展。
    """
    ext = cfg.get("extensions")
    dirs = ext.get("extension_dirs") if isinstance(ext, dict) else None
    include_pkg = ext.get("include_package_extensions", True) if isinstance(ext, dict) else True
    paths = _split_extension_dirs(dirs) if isinstance(dirs, str) else []
    if include_pkg is not False:
        paths.append(_DEFAULT_EXTENSION_DIR)
    return _dedupe_extension_dirs(paths)


def _enabled_extension_filter(cfg: dict) -> set[str] | None:
    """读取 ``extensions.enabled`` 显式启用清单；缺省/非列表返回 None（全载）。"""
    ext = cfg.get("extensions")
    enabled = ext.get("enabled") if isinstance(ext, dict) else None
    if not isinstance(enabled, list):
        return None
    return {str(name).strip() for name in enabled if str(name).strip()}


class ExtensionManager:
    def __init__(
        self,
        registry: ExtensionRegistry,
    ):
        self.registry = registry
        self.loader = ExtensionLoader(registry)
        self._loaded_extensions: list[Any] = []
        self.basic_peer = None
        self._peer_enabled = False
        self._setup_search_paths()

    def _setup_search_paths(self) -> None:
        seen: set[str] = set()
        user_plugin_dir = get_application_plugins_dir()
        user_plugin_dir.mkdir(parents=True, exist_ok=True)
        extension_dirs = _extension_dir_paths_from_config(get_config())
        for path in [str(user_plugin_dir), *extension_dirs]:
            for p in _extension_search_path_candidates(path):
                if not p.exists():
                    continue
                key = str(p.resolve()).lower()
                if key in seen:
                    continue
                seen.add(key)
                self.loader.add_search_path(p)

    async def load_all_extensions(
        self,
        *,
        include_transport_extensions: bool = True,
    ) -> None:
        roots = self.loader.discover_extension_roots()
        config = get_config() or {}
        enabled = _enabled_extension_filter(config)
        extensions = config.get("extensions")
        direct = extensions.get("peer_bindings", {}) if isinstance(extensions, dict) else {}
        if not isinstance(direct, dict):
            raise PeerBindingError("extensions.peer_bindings must be a mapping")
        from agent_gateway.peer.basic.config import select_opa

        mode, basic = select_opa(config, direct)
        self._peer_enabled = bool(direct)
        selected = []
        logger.info("[ExtensionManager] 发现扩展路径: %s", roots)
        for path in roots:
            manifest = {}
            try:
                manifest = self.loader.load_manifest(path)
                if enabled is not None:
                    name = str(
                        manifest.get("name") or path.name
                    ).strip()
                    if name not in enabled:
                        logger.info(
                            "[ExtensionManager] 清单外扩展跳过: %s (name=%s)", path, name
                        )
                        continue
                if (
                    not include_transport_extensions
                    and manifest.get("requires_transport") is True
                ):
                    logger.info(
                        "[ExtensionManager] Runtime 直连跳过 transport 扩展: %s",
                        path,
                    )
                    continue
                # A pre-migration external mailbox would start a second listener.
                if manifest.get("id") == "opa-basic":
                    logger.warning("Ignoring obsolete opa-basic extension; use extensions.basic_peer")
                    continue
                if manifest.get("package_type") == "peer":
                    if self._peer_enabled:
                        try:
                            await self.loader.load_extension(path, manifest=manifest)
                        except Exception as exc:
                            raise PeerBindingError(f"Failed to load peer provider {path.name}") from exc
                    continue
                selected.append((path, manifest))
            except PeerBindingError:
                raise
            except Exception as exc:
                if read_agent_client_mode() == "runtime" and path.name == "runtime_management_extension":
                    raise AgentClientModeError(f"Selected runtime extension failed to load: {path}") from exc
                logger.error("[ExtensionManager] Cannot read extension %s: %s", path, exc)

        if mode == "plugin" and sum(m.get("id") == "opa" for _, m in selected) != 1:
            raise PeerBindingError("Expected exactly one enabled OPA application")
        if direct:
            self.registry.prepare_peer_bindings(direct)
        for path, manifest in selected:
            try:
                loaded = await self.loader.load_extension(path, manifest=manifest)
                if loaded:
                    logger.info("[ExtensionManager] 加载 %s", loaded)
                    if isinstance(loaded, list):
                        self._loaded_extensions.extend(loaded)
                    else:
                        self._loaded_extensions.append(loaded)
            except (PeerBindingError, AgentClientModeError):
                # 南向客户端冲突不是可选扩展故障，不能吞掉后继续启动。
                raise
            except LinkTLSError:
                # 证书配置错误必须停止启动，不能吞掉后退回明文。
                raise
            except Exception as e:
                if mode == "plugin" and manifest.get("id") == "opa":
                    raise PeerBindingError("Configured OPA application failed to load") from e
                if any(spec["owner"] == manifest.get("id") for spec in direct.values()):
                    raise PeerBindingError(f"Peer application failed to load: {path.name}") from e
                if read_agent_client_mode() == "runtime" and (
                    path.name == "runtime_management_extension"
                    or manifest.get("id") == "openjiuwen_runtime_management"
                ):
                    raise AgentClientModeError(
                        f"Selected runtime extension failed to load: {path}"
                    ) from e
                logger.error("[ExtensionManager] 加载扩展 %s 失败: %s", path, e)

        if self._peer_enabled:
            self.registry.check_peer_bindings()
        if mode == "plugin" and self.registry.get_application_plugin("opa") is None:
            raise PeerBindingError("OPA application did not register")
        if basic is not None:
            from agent_gateway.peer.basic.application import BasicPeer

            if self.basic_peer is not None:
                raise PeerBindingError("Basic peer already active")
            try:
                mailbox = await asyncio.to_thread(BasicPeer, basic)
                await mailbox.start()
                self.basic_peer = mailbox
            except Exception as exc:
                raise PeerBindingError("Cannot start built-in OPA basic peer") from exc

    async def shutdown_all_extensions(self) -> None:
        if self.basic_peer is not None:
            mailbox, self.basic_peer = self.basic_peer, None
            try:
                await mailbox.close()
            except Exception:
                logger.exception("Cannot close basic peer")
        for ext in self._loaded_extensions:
            try:
                if hasattr(ext, "shutdown"):
                    await ext.shutdown()
            except Exception as e:
                logger.warning("[ExtensionManager] 关闭扩展失败: %s, error=%s", ext, e)
        self._loaded_extensions.clear()
        if self._peer_enabled:
            await self.registry.close_peers()

    def list_extensions(self) -> list[dict]:
        return [
            {"id": p.metadata.id, "name": p.metadata.name, "version": p.metadata.version}
            for p in self._loaded_extensions
            if hasattr(p, "metadata")
        ]
