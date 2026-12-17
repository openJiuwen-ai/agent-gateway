# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Manager 下发的集群默认模型回复语言 → Gateway ``__default__`` 行。"""

from __future__ import annotations

import logging
from typing import Any

from agent_gateway.config.model_response_language import (
    get_model_response_language_service,
)

logger = logging.getLogger(__name__)


class ModelResponseLanguageDefaultService:
    async def upsert(self, *, model_response_language: str, **_fields: Any) -> dict[str, Any]:
        saved = await get_model_response_language_service().upsert_default(
            model_response_language,
        )
        logger.info(
            "[ManagerConfigReceiver] model_response_language default upserted language=%s",
            saved,
        )
        return {
            "model_response_language": saved,
            "user_id": "__default__",
        }
