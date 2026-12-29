# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Routing contract for one southbound send attempt."""

from typing import AsyncContextManager, Protocol, TypeVar

RequestT = TypeVar("RequestT", contravariant=True)
SelectionT = TypeVar("SelectionT", covariant=True)


class RoutePolicy(Protocol[RequestT, SelectionT]):
    def resolve(self, request: RequestT) -> AsyncContextManager[SelectionT]:
        """Keep the selection valid through the response or the entire stream.

        Honor a supplied origin or reject the request. Never start an instance
        when the request forbids creation. If entry fails, undo partial acquisition.
        On exit, release only this attempt's holds, including on error or cancellation.
        """
        ...
