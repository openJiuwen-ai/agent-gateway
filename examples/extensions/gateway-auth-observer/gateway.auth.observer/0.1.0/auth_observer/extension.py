# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""鉴权观察包（#284 一期 M3）：只观察、不接管。

挂在 ``gateway.handshake`` 和 ``gateway.request``（``ws_frame``、``http_dispatch`` 两个入口）上，
每个入口记一行 ``[AuthObserver]`` 日志，然后原样交给下一个处理器。它永远不返回
``handled=True``，不绑定连接身份，不返回 ``identity_source="verified"``，也不做任何网络调用。

日志只记“有没有”，不记凭据和身份的值：握手路径去掉 query 后才记录；凭据只记是否存在；
query 只记是否有 ``user_id``；路由身份只记有哪些键。
"""

from __future__ import annotations

import logging

from agent_gateway.extensions_v2.models import (
    EVENT_GATEWAY_HANDSHAKE,
    EVENT_GATEWAY_REQUEST,
)

logger = logging.getLogger(__name__)


def _has(mapping: object, key: str) -> str:
    getter = getattr(mapping, "get", None)
    value = getter(key) if callable(getter) else None
    return "yes" if value else "no"


def _keys(mapping: object) -> str:
    try:
        return ",".join(sorted(dict(mapping or {}))) or "-"
    except (TypeError, ValueError):
        return "-"


def _path_only(path: object) -> str:
    # 握手路径带 query，query 里可能有 token；只记路径部分。
    return str(path or "").split("?", 1)[0]


class AuthObserver:
    """三个入口各记一行，然后 ``next_handler``。"""

    def register(self, registrar) -> None:
        registrar.register_event_handler(EVENT_GATEWAY_HANDSHAKE, self.on_handshake)
        registrar.register_event_handler(EVENT_GATEWAY_REQUEST, self.on_request)

    async def on_handshake(self, event, ops, next_handler):
        del ops
        request = event.event_input
        logger.info(
            "[AuthObserver] handshake channel=%s transport=%s path=%s "
            "has_authorization=%s has_x_token=%s has_query_user_id=%s",
            request.channel_id,
            request.transport,
            _path_only(request.path),
            _has(request.headers, "authorization"),
            _has(request.headers, "x-token"),
            _has(request.query, "user_id"),
        )
        return await next_handler(event)

    async def on_request(self, event, ops, next_handler):
        del ops
        request = event.event_input
        if request.entry == "ws_frame":
            logger.info(
                "[AuthObserver] ws_frame channel=%s method=%s has_user_id=%s "
                "has_authorization=%s routing_keys=%s",
                request.channel_id,
                request.method,
                "yes" if request.user_id else "no",
                _has(request.headers, "authorization"),
                _keys(request.routing),
            )
        elif request.entry == "http_dispatch":
            logger.info(
                "[AuthObserver] http_dispatch channel=%s method=%s has_user_id=%s "
                "routing_keys=%s",
                request.channel_id,
                request.method,
                "yes" if request.user_id else "no",
                _keys(request.routing),
            )
        # http_pre_route 不在本包范围：只透传。
        return await next_handler(event)


def create_extension() -> AuthObserver:
    return AuthObserver()
