# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Application adapter supplying configuration and login lookups to cron rules."""

from __future__ import annotations

from typing import Any

from agent_gateway.cron.domain.models import resolve_cron_model as _resolve_domain_model


def resolve_cron_model(
    raw: Any,
    zen_entries: list[dict[str, Any]] | None = None,
) -> tuple[str | None, str]:
    """Resolve model names while keeping optional lookups lazy and isolated."""
    def config_entry(name: str) -> dict[str, Any] | None:
        from agent_gateway.common.config import get_model_config

        return get_model_config(name)

    def resolve_env(value: str) -> Any:
        from agent_gateway.common.config import resolve_env_vars

        return resolve_env_vars(value)

    def login_models() -> Any:
        from agent_gateway.auth.model_catalog import get_models

        return get_models(allow_refresh=False)

    def bare_login_name(value: str) -> str:
        from agent_gateway.auth.login_credentials import bare_model_name

        return bare_model_name(value)

    def config_names() -> list[str]:
        from agent_gateway.common.config import get_model_names

        return get_model_names()

    return _resolve_domain_model(
        raw,
        zen_entries,
        get_config_entry=config_entry,
        resolve_env=resolve_env,
        get_login_models=login_models,
        bare_login_model_name=bare_login_name,
        get_config_names=config_names,
    )


def validate_cron_model(
    raw: Any,
    zen_entries: list[dict[str, Any]] | None = None,
) -> str | None:
    """Validate a model name and return its canonical name."""
    canonical, _source = resolve_cron_model(raw, zen_entries=zen_entries)
    return canonical
