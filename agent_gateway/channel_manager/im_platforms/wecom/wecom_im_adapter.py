# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""企业微信平台的 IMPlatformAdapter 实现，处理企业微信特定的用户信息获取、历史消息加载和元数据构建."""

from __future__ import annotations

from typing import Any

from agent_gateway.channel_manager.im_platforms.platform_adapter.base import (
    IMPlatformAdapterBase,
)


class WecomIMPlatformAdapter(IMPlatformAdapterBase):
    channel_id = "wecom"
    _history_user_id_field = "user_id"
    _reply_candidate_key = "reply_candidate_wecom_user_id"

    def __init__(self, *, api_client: Any = None, my_user_id: str = "", bot_name: str = "") -> None:
        super().__init__(api_client=api_client)
        self._my_user_id = my_user_id
        self._bot_name = bot_name

    def get_principal_user_id(self) -> str:
        return (self._my_user_id or "").strip()

    @staticmethod
    def get_user_name_by_user_id(user_id: str) -> str:
        if not user_id:
            return ""

        if user_id.startswith("bot"):
            return "bot"

        # 企微暂无用户名 API，返回 user_id 作为兜底显示名
        return user_id

    def resolve_user_display_name(self, user_id: str) -> str:
        return self.get_user_name_by_user_id(user_id).strip()

    def get_bot_mention_tokens(self) -> list[str]:
        bot_name = (self._bot_name or "").strip()
        return [f"@{bot_name}"] if bot_name else []

    # --- 出站能力 ---

    @property
    def platform_name(self) -> str:
        return "企业微信"

    @property
    def reply_user_id_key(self) -> str:
        return "reply_wecom_user_id"

    @property
    def use_keyword_override(self) -> bool:
        return True

    def get_candidate_user_id(self, metadata: dict[str, Any]) -> str:
        candidate = str(metadata.get("reply_candidate_wecom_user_id") or "").strip()
        if candidate:
            return candidate
        # 回退：通过自身的 build_relevance_metadata 补全候选用户
        patch = self.build_relevance_metadata(
            metadata,
            sender_user_id=metadata.get("im_sender_user_id", ""),
            relevant=True,
        )
        if patch:
            candidate = str(patch.get("reply_candidate_wecom_user_id") or "").strip()
            if candidate:
                metadata.update(patch)
        return candidate

    @staticmethod
    def resolve_user_id_by_name(name: str) -> str:
        """根据用户名在群聊历史中查找对应的 user_id。"""
        return IMPlatformAdapterBase._lookup_interaction_user_id(
            name,
            log_tag="WecomIMAdapter",
        )
