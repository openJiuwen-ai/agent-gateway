# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""登录后自动获得的模型目录。

**模型列表不是配置出来的，是发现出来的**——拿登录用户的 id_token 请求 APIG 的
模型列表接口，把这个账号当前能用的模型抓回来，缓存到本地，再翻译成 jiuwenswarm
``models.defaults`` 的条目形状。

与用户自配模型的关系：**并存，不互斥**。用户在配置页填的模型仍然从 config.yaml 读；
登录送的模型是运行时叠加上去的一层，永远不写进 config.yaml——它们的凭据会过期，
而且账号变了模型也该跟着变。写入侧由 :func:`is_login_model` 挡住。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from agent_gateway.auth.remote_config import get_config as get_remote_config
from agent_gateway.auth.service import (
    AuthService,
    ModelAuthRequired,
    get_auth_service,
    live_session,
    resolve_id_token,
)

logger = logging.getLogger(__name__)

#: 登录模型条目上的来源标记。写配置时据此过滤，前端据此置灰编辑。
LOGIN_MODEL_SOURCE = "huawei-maas-login"
#: 用户给登录模型的设置，在 config.yaml 的 ``models.login_model_settings.<模型名>`` 下。
#: 模型条目本身不落盘（见模块说明），用户能改的那部分单独存，造条目时再合进去。
LOGIN_MODEL_SETTINGS_KEY = "login_model_settings"

_CACHE_FILE_NAME = "model_catalog.json"
_CACHE_TTL_S = 30 * 60.0

_lock = threading.RLock()
_memo: dict[str, Any] | None = None
#: 上一次向APIG发现模型失败的时间。
_last_discovery_failure_at: float = 0.0
#: 发现失败后的冷却期。APIG 不通时，不冷却的话每次 models.list 都要再撞一次
_DISCOVERY_RETRY_AFTER_FAILURE_S = 30.0
#: 正在后台同步的会话，同一会话同时只跑一个
_syncing: set[str] = set()
_updated_listeners: list[Callable[[], None]] = []


def model_whitelist(allow_refresh: bool = True) -> set[str] | None:
    config = get_remote_config(allow_refresh)
    if config is None or not config.models.whitelist:
        return None
    return set(config.models.whitelist)


def _blocked_models(allow_refresh: bool = True) -> set[str]:
    config = get_remote_config(allow_refresh)
    return set(config.models.blocklist) if config is not None else set()


@dataclass
class LoginModel:

    model_name: str
    display_name: str
    description: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_name": self.model_name,
            "display_name": self.display_name,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LoginModel":
        return cls(
            model_name=str(data.get("model_name") or ""),
            display_name=str(data.get("display_name") or data.get("model_name") or ""),
            description=str(data.get("description") or ""),
        )


def _cache_path() -> Path:
    from agent_gateway.auth.session_store import auth_dir

    return auth_dir() / _CACHE_FILE_NAME


def _read_cache() -> dict[str, Any]:
    path = _cache_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        logger.warning("[Auth] 模型缓存不可用: %s", exc)
        return {}
    return data if isinstance(data, dict) else {}


def _write_cache(models: list[LoginModel], user_id: str) -> None:
    payload = {
        "v": 1,
        "user_id": user_id,
        "fetched_at": time.time(),
        "models": [model.to_dict() for model in models],
    }
    try:
        path = _cache_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("[Auth] 模型缓存写入失败（仅内存生效）: %s", exc)


def clear_cache() -> None:
    global _memo, _last_discovery_failure_at
    with _lock:
        _memo = None
        _last_discovery_failure_at = 0.0
        path = _cache_path()
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:  # pragma: no cover — 平台差异
            logger.debug("[Auth] 删除 %s 失败: %s", path.name, exc)


def discover_models(session_id: str | None = None, *, service: AuthService | None = None) -> list[LoginModel]:
    """拿登录用户的 id_token 请求 APIG 模型列表"""
    from agent_gateway.auth.apig import ApigError, fetch_models, resolve_apig_config

    config = resolve_apig_config()
    if config is None:
        return []
    try:
        token = resolve_id_token(session_id, service=service)
        items = fetch_models(token, config)
    except ApigError as exc:
        logger.warning("[Auth] APIG 模型列表获取失败 code=%s: %s", exc.code, exc)
        return []
    logger.info("[Auth] 从 APIG 发现 %d 个模型", len(items))
    return _to_login_models(items)


def _to_login_models(items: list[dict[str, Any]]) -> list[LoginModel]:
    # 这里已经在发现流程里（配置刚被读过），直接用缓存那份，别再触发一次拉取
    whitelist = model_whitelist(allow_refresh=False)
    blocked = _blocked_models(allow_refresh=False)
    models: list[LoginModel] = []
    seen: set[str] = set()
    for item in items:
        model_name = str(item.get("id") or item.get("name") or "").strip()
        if not model_name or model_name in seen:
            continue
        lowered = model_name.lower()
        if lowered in blocked:
            continue
        display_name = str(item.get("name") or model_name).strip() or model_name
        if whitelist is not None and lowered not in whitelist and display_name.lower() not in whitelist:
            continue
        seen.add(model_name)
        models.append(
            LoginModel(
                model_name=model_name,
                display_name=display_name,
                description=str(item.get("description") or item.get("desc") or ""),
                raw=item,
            )
        )
    return models


def refresh(session_id: str | None = None, *, service: AuthService | None = None) -> list[LoginModel]:
    global _memo, _last_discovery_failure_at
    try:
        models = discover_models(session_id, service=service)
    except ModelAuthRequired as error:
        # 没登录不算 APIG 失败：登录之后应该立刻能发现，不能被冷却挡住
        logger.info("[Auth] 跳过模型发现：%s（%s）", error, error.reason)
        return []
    if not models:
        with _lock:
            _last_discovery_failure_at = time.time()
        return []
    auth_service = service if service is not None else get_auth_service()
    session = auth_service.resolve_session(session_id)
    with _lock:
        _last_discovery_failure_at = 0.0
        _write_cache(models, session.user_id if session else "")
        try:
            mtime = _cache_path().stat().st_mtime_ns
        except OSError:
            mtime = None
        _memo = {"models": models, "fetched_at": time.time(), "mtime": mtime}
    return models


def _discovery_cooling() -> bool:
    with _lock:
        return time.time() - _last_discovery_failure_at < _DISCOVERY_RETRY_AFTER_FAILURE_S


def _load_cached() -> tuple[list[LoginModel], bool]:
    """本地缓存的目录和它是否还新鲜，不发网络请求。"""
    global _memo

    # 多进程：Gateway 登录后写缓存，AgentServer 另一个进程要读到。所以 memo 除了
    # 看 TTL，还要看缓存文件 mtime 变没变——文件更新了就重新读，不然登录前启动的
    # 进程会一直用空列表。
    try:
        disk_mtime = _cache_path().stat().st_mtime_ns
    except OSError:
        disk_mtime = None
    with _lock:
        memo = _memo
    if (
        memo
        and time.time() - memo["fetched_at"] < _CACHE_TTL_S
        and memo.get("mtime") == disk_mtime
    ):
        return list(memo["models"]), True

    cached = _read_cache()
    models = [LoginModel.from_dict(item) for item in cached.get("models") or []]
    models = [model for model in models if model.model_name]
    fetched_at = float(cached.get("fetched_at") or 0.0)
    fresh = bool(models) and time.time() - fetched_at < _CACHE_TTL_S
    if fresh:
        with _lock:
            _memo = {"models": models, "fetched_at": fetched_at, "mtime": disk_mtime}
    return list(models), fresh


def get_models(
    session_id: str | None = None, allow_refresh: bool = True, *, service: AuthService | None = None,
) -> list[LoginModel]:
    """当前可用的登录模型。缓存优先，过期后台式刷新（失败继续用旧的）。

    未登录时返回空列表——这个函数在很多热路径上被调用，不该抛异常。

    **活动没在跑就一个都不给**，哪怕本地还留着上次的目录缓存：配置拉不到（或
    ``is_effective=false``）时登录接口已经 404、界面也不显示入口，模型下拉里却还列着
    一批选了就 401 的模型，是自相矛盾的。这一条同时管住了所有下游——models.list、
    模型缓存、请求级凭据透传都从这里取。
    """
    config = get_remote_config(allow_refresh)
    if config is None or not config.is_effective:
        return []
    cached_models, fresh = _load_cached()
    if fresh or not allow_refresh or _discovery_cooling():
        return cached_models
    return refresh(session_id, service=service) or cached_models


def register_updated_listener(listener: Callable[[], None]) -> Callable[[], None]:
    """后台同步改变了可列出的登录模型时回调，返回注销函数。

    回调跑在后台线程上，要回事件循环的自己用 ``call_soon_threadsafe``。
    """
    with _lock:
        _updated_listeners.append(listener)

    def unregister() -> None:
        with _lock:
            if listener in _updated_listeners:
                _updated_listeners.remove(listener)

    return unregister


def _listable_models(session_id: str, service: AuthService) -> list[LoginModel]:
    if service.listable_session(session_id) is None:
        return []
    return get_models(session_id, allow_refresh=False, service=service)


def _sync_needed(session_id: str, service: AuthService) -> bool:
    session = service.resolve_session(session_id)
    if session is None:
        return False
    config = get_remote_config(False)
    if config is None:
        return True
    if not config.is_effective:
        return False
    if service.refresh_due(session):
        return True
    # 过期的 token 拉不了目录，等冷却过了先续期
    return not session.credential.is_expired() and not _load_cached()[1] and not _discovery_cooling()


def _sync_in_background(session_id: str, service: AuthService, listed: list[LoginModel]) -> None:
    """后台补拉配置、续 token、刷新目录；结果和 ``listed`` 不一样时通知监听方。"""
    with _lock:
        if session_id in _syncing:
            return
        _syncing.add(session_id)

    def _run() -> None:
        current = listed
        try:
            config = get_remote_config()
            if config is not None and config.is_effective:
                try:
                    live_session(session_id, service=service)
                    get_models(session_id, service=service)
                except ModelAuthRequired as exc:
                    logger.info("[Auth] 后台同步登录模型跳过：%s（%s）", exc, exc.reason)
            current = _listable_models(session_id, service)
        except Exception:  # noqa: BLE001 — 后台线程没人接异常，下次读列表会再试
            logger.warning("[Auth] 后台同步登录模型异常", exc_info=True)
        finally:
            with _lock:
                _syncing.discard(session_id)
                listeners = list(_updated_listeners)
        if [m.to_dict() for m in current] == [m.to_dict() for m in listed]:
            return
        for listener in listeners:
            try:
                listener()
            except Exception:  # noqa: BLE001 — 一个监听方出错不影响其他监听方
                logger.warning("[Auth] 登录模型更新通知失败", exc_info=True)

    threading.Thread(target=_run, name="auth-catalog-sync", daemon=True).start()


def login_model_settings(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    if config is None:
        from agent_gateway.common.config import get_config

        try:
            config = get_config()
        except Exception:  # noqa: BLE001 — 读不到配置就按没设置处理，不能挡住模型
            logger.debug("[Auth] 读取登录模型设置失败", exc_info=True)
            return {}
    models = config.get("models") if isinstance(config, Mapping) else None
    settings = models.get(LOGIN_MODEL_SETTINGS_KEY) if isinstance(models, Mapping) else None
    return dict(settings) if isinstance(settings, Mapping) else {}


def _login_model_config_obj(model_name: str, settings: Mapping[str, Any]) -> dict[str, Any]:
    from agent_gateway.common.context_window import parse_positive_int

    config_obj: dict[str, Any] = {"temperature": 0.95}
    own = settings.get(model_name)
    context_window = parse_positive_int(own.get("context_window")) if isinstance(own, Mapping) else None
    if context_window is not None:
        config_obj["context_window"] = context_window
    return config_obj


def build_model_entry(
    *,
    model_name: str,
    api_base: str,
    api_key: str,
    display_name: str = "",
    description: str = "",
    settings: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """按给定的接入点和 api_key 造一个登录模型条目。

    两个调用方：:func:`list_login_model_entries`（Gateway 列表展示，``api_key`` 为空）和
    AgentServer 侧的请求级登录模型（``api_key`` 是凭据句柄占位值，SDK 拼成
    ``Authorization: Bearer <占位值>``，发请求时由钩子换成真 token，见 ``login_credentials``）。
    两处都不放真 id_token。条目形状必须一致，否则同一个模型"列表里能看到、真跑起来配置不一样"。

    ``source`` 标记让写入侧能把这些条目过滤掉，不落进 config.yaml。用户能改的部分
    （上下文长度）从 ``settings`` 合进来，不传就现读 config.yaml。列表展示和请求级构建
    各自现读一次，是最终一致而非同一时刻的同一份快照：保存改动后各路径下次读到的即新值。
    """
    if settings is None:
        settings = login_model_settings()
    return {
        "model_client_config": {
            "model_name": model_name,
            "api_base": api_base,
            "api_key": api_key,
            "client_provider": "OpenAI",
        },
        "model_config_obj": _login_model_config_obj(model_name, settings),
        "alias": display_name if display_name and display_name != model_name else "",
        # 必须是 True。这个字段不是"我是那个默认模型"的意思，而是"进不进聊天窗口的
        # 模型下拉"——前端按 `is_default !== false` 过滤（sessionStore.ts）。写 False
        # 会让登录模型只在配置页看得到、聊天里选不了。
        # 它同时让 interface_deep 用纯 model_name 注册一个缓存 key，按名字可寻址。
        # 不会抢走默认模型：配置的模型排在前面，默认取的是第一个。
        "is_default": True,
        "source": LOGIN_MODEL_SOURCE,
        "read_only": True,
        "description": description,
        # 前端据此把条目归到「免费模型」分组，字段沿用已有的：is_free
        "is_free": True,
    }


def list_login_model_entries(
    session_id: str | None = None, allow_refresh: bool = True
) -> list[dict[str, Any]]:
    """登录模型的 ``models.defaults`` 条目列表；未登录 / 未接 APIG 返回空。

    ``session_id`` 决定用**谁的**凭据，必须一路传到底。不传就是没登录，返回空——
    不会退回「本机唯一登录会话」，否则没带会话的请求会用上别人的 id_token。

    ``allow_refresh=False`` 给**请求处理路径**用：既不为过期的目录、也不为快过期的
    id_token 去发同步 HTTP（token 改在后台续），模型解析是逐请求同步执行的
    """
    from agent_gateway.auth.apig import resolve_apig_config

    config = resolve_apig_config()
    if config is None:
        return []
    try:
        # 只用来确认这个会话登录着、凭据还能用；token 本身不放进条目
        resolve_id_token(session_id, allow_refresh)
    except ModelAuthRequired as exc:
        logger.debug("[Auth] 登录模型凭据不可用: %s", exc)
        return []
    return _build_entries(get_models(session_id, allow_refresh), config.invoke_base_url)


def list_login_model_entries_nowait(session_id: str | None) -> list[dict[str, Any]]:
    """和 :func:`list_login_model_entries` 一样，但绝不等网络，给 ``models.list`` 用。

    自配模型和登录模型在同一个响应里，这里一等，登录服务或 APIG 卡住时整个列表都会超时。
    所以立即返回本地已有的目录；配置、token、目录该更新的放到后台，结果有变化时通知
    :func:`register_updated_listener` 登记的监听方重新拉列表。
    """
    from agent_gateway.auth.apig import resolve_apig_config

    if not session_id:
        return []
    service = get_auth_service()
    # 先判断再取列表：反过来的话，目录恰好在两步之间写好，就既没列出来也没人通知
    sync_needed = _sync_needed(session_id, service)
    models = _listable_models(session_id, service)
    if sync_needed:
        _sync_in_background(session_id, service, models)
    config = resolve_apig_config(allow_refresh=False)
    return _build_entries(models, config.invoke_base_url) if config is not None else []


def _build_entries(models: list[LoginModel], api_base: str) -> list[dict[str, Any]]:
    settings = login_model_settings()
    return [
        build_model_entry(
            model_name=model.model_name,
            # 走APIG的推理路径
            api_base=api_base,
            # **不放真 token。** 这些条目只用于列表展示（models.list），推理时 AgentServer
            # 用 Gateway 随请求带下来的凭据现造模型
            api_key="",
            display_name=model.display_name,
            description=model.description,
            settings=settings,
        )
        for model in models
    ]


def is_login_model(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("source") == LOGIN_MODEL_SOURCE:
        return True
    return str(entry.get("model_source") or "") == LOGIN_MODEL_SOURCE
