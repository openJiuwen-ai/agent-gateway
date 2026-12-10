# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""IM消息管道模块，处理入站和出站消息."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_gateway.common.config import _parse_custom_headers

if TYPE_CHECKING:
    from agent_gateway.im_pipeline.im_inbound import IMPlatformAdapter


@dataclass(frozen=True)
class ResolvedIMModelSettings:
    """Normalized ``react`` model settings shared by IM inbound/outbound pipelines."""

    model_name: str
    api_key: str
    api_base: str
    client_provider: str
    verify_ssl: bool
    ssl_cert: Any
    custom_headers: dict[str, Any] | None
    model_client_raw: dict[str, Any]
    model_config_raw: dict[str, Any]


def load_react_model_raw_config(
    model_name_override: str | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Read ``(model_name, model_client_config, model_config_obj)`` from ``react``."""
    try:
        from agent_gateway.common.config import get_config

        cfg = get_config() or {}
    except Exception:  # noqa: BLE001 - broken config falls back to env/defaults
        cfg = {}
    react = cfg.get("react") if isinstance(cfg, Mapping) else None
    react_map = react if isinstance(react, Mapping) else {}
    mcc_raw = react_map.get("model_client_config")
    mco_raw = react_map.get("model_config_obj")
    mcc = dict(mcc_raw) if isinstance(mcc_raw, Mapping) else {}
    mco = dict(mco_raw) if isinstance(mco_raw, Mapping) else {}
    name = str(
        (model_name_override or "").strip()
        or react_map.get("model_name", "")
        or mcc.get("model_name", "")
        or os.getenv("MODEL_NAME", "").strip()
        or "gpt-4o"
    ).strip() or "gpt-4o"
    return name, mcc, mco


def resolve_im_model_settings(
    *,
    model_name: str,
    model_client_raw: Mapping[str, Any] | None,
    model_config_raw: Mapping[str, Any] | None,
    provider_env_fallback: bool = True,
) -> ResolvedIMModelSettings:
    """Normalize API credentials, base URL, provider, SSL, and custom headers."""
    mcc = dict(model_client_raw or {})
    mco = dict(model_config_raw or {})
    api_key = str(mcc.get("api_key") or os.getenv("API_KEY") or "").strip()
    api_base = str(mcc.get("api_base") or os.getenv("API_BASE") or "").strip()
    if api_base.endswith("/chat/completions"):
        api_base = api_base.rsplit("/chat/completions", 1)[0]
    if provider_env_fallback:
        client_provider = str(
            mcc.get("client_provider") or os.getenv("MODEL_PROVIDER", "OpenAI")
        )
    else:
        client_provider = str(mcc.get("client_provider", "OpenAI"))
    custom_headers = _parse_custom_headers(
        mcc.get("custom_headers") or os.getenv("CUSTOM_HEADERS")
    )
    return ResolvedIMModelSettings(
        model_name=model_name,
        api_key=api_key,
        api_base=api_base,
        client_provider=client_provider,
        verify_ssl=mcc.get("verify_ssl", True),
        ssl_cert=mcc.get("ssl_cert", None),
        custom_headers=custom_headers,
        model_client_raw=mcc,
        model_config_raw=mco,
    )


def build_im_llm_model(
    llm_types: tuple[type, type, type],
    settings: ResolvedIMModelSettings,
    *,
    temperature: float,
    top_p: float,
    build_request_kwargs: Callable[..., Mapping[str, Any]],
    client_id: str | None = None,
    timeout: float | None = None,
) -> Any:
    """Construct an openjiuwen ``Model`` from normalized IM model settings."""
    model_cls, model_client_cfg_cls, model_req_cfg_cls = llm_types
    reasoning_mcc = {
        **settings.model_client_raw,
        "client_provider": settings.client_provider,
        "api_base": settings.api_base,
    }
    runtime_model_config = {
        **settings.model_config_raw,
        "temperature": temperature,
        "top_p": top_p,
    }
    model_cfg = model_req_cfg_cls(
        **build_request_kwargs(
            model_client_config=reasoning_mcc,
            model_config_obj=runtime_model_config,
            model_name=settings.model_name,
        )
    )
    client_kwargs: dict[str, Any] = {
        "client_provider": settings.client_provider,
        "api_key": settings.api_key,
        "api_base": settings.api_base,
        "verify_ssl": settings.verify_ssl,
        "ssl_cert": settings.ssl_cert,
        "custom_headers": settings.custom_headers,
    }
    if client_id is not None:
        client_kwargs["client_id"] = client_id
    if timeout is not None:
        client_kwargs["timeout"] = timeout
    model_client_cfg = model_client_cfg_cls(**client_kwargs)
    return model_cls(
        model_config=model_cfg,
        model_client_config=model_client_cfg,
    )


class IMAdapterRegistry:
    """Shared ``channel_id -> IMPlatformAdapter`` registry for IM pipelines."""

    def __init__(self, adapters: Mapping[str, IMPlatformAdapter] | None = None) -> None:
        self._adapters: dict[str, IMPlatformAdapter] = dict(adapters or {})

    def register_adapter(self, channel_id: str, adapter: IMPlatformAdapter) -> None:
        self._adapters[channel_id] = adapter

    def unregister_adapter(self, channel_id: str) -> None:
        self._adapters.pop(channel_id, None)


__all__ = [
    "IMAdapterRegistry",
    "ResolvedIMModelSettings",
    "build_im_llm_model",
    "load_react_model_raw_config",
    "resolve_im_model_settings",
]
