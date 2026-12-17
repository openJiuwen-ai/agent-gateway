# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Consumer-owned streams and explicit wrapper dependencies."""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from typing import Any


class ManagedStream:
    """Single-consumer stream; wrapper completion closes its source dependencies."""

    def __init__(self, source: AsyncIterable[Any], *, dependencies: tuple[ManagedStream, ...] = ()) -> None:
        self._source = source
        self._iterator: AsyncIterator[Any] | None = None
        self._dependencies = dependencies
        self._claimed = False
        self._closed = False
        self._finalizers: list[Callable[[], Awaitable[None]]] = []

    def __aiter__(self) -> AsyncIterator[Any]:
        if self._claimed:
            raise RuntimeError("business stream already consumed")
        if self._closed:
            raise RuntimeError("business stream is closed")
        self._claimed = True
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[Any]:
        if self._closed:
            raise RuntimeError("business stream is closed")
        try:
            self._iterator = aiter(self._source)
            while True:
                try:
                    item = await anext(self._iterator)
                except StopAsyncIteration:
                    break
                yield item
        finally:
            await self._finish()

    async def aclose(self) -> None:
        """Close an unconsumed or partially consumed result stream."""
        await self._finish()

    async def _finish(self, *, protected: frozenset[ManagedStream] = frozenset()) -> None:
        if self._closed or self in protected:
            return
        self._closed = True
        errors: list[BaseException] = []
        sources = [self._source]
        if self._iterator is not None and self._iterator is not self._source:
            sources.insert(0, self._iterator)
        for source in sources:
            close = getattr(source, "aclose", None)
            if close is not None:
                try:
                    await close()
                except BaseException as error:
                    errors.append(error)
        for dependency in self._dependencies:
            try:
                await dependency._finish(protected=protected)
            except BaseException as error:
                errors.append(error)
        for finalizer in self._finalizers:
            try:
                await finalizer()
            except BaseException as error:
                errors.append(error)
        if errors:
            raise errors[0]


def result_stream(result: Any) -> ManagedStream | None:
    """Return the managed stream owned by a business result."""
    from agent_gateway.extensions_v2.business_models import EventStreamResult, FileRead

    stream = None
    if isinstance(result, EventStreamResult):
        stream = result.stream
    elif isinstance(result, FileRead):
        stream = result.content
    return stream if isinstance(stream, ManagedStream) else None


async def release_invocation_streams(invocation: Any, result: Any) -> None:
    """Transfer the returned dependency closure and close all discarded streams."""
    root = result_stream(result)
    retained: set[ManagedStream] = set()
    pending = [root] if isinstance(root, ManagedStream) else []
    while pending:
        stream = pending.pop()
        if stream not in retained:
            retained.add(stream)
            pending.extend(stream._dependencies)
    protected = frozenset(retained)
    errors: list[BaseException] = []
    try:
        for stream in reversed(invocation.streams):
            try:
                await stream._finish(protected=protected)
            except BaseException as error:
                errors.append(error)
    finally:
        invocation.streams.clear()
    for error in errors:
        if not isinstance(error, Exception):
            raise error


def wrap_stream(source: AsyncIterable[Any], *, sources: tuple[ManagedStream, ...] = ()) -> ManagedStream:
    """Declare consumed source streams when creating a transformed stream."""
    from agent_gateway.extensions_v2.business_runtime import current_invocation

    stream = ManagedStream(source, dependencies=sources)
    invocation = current_invocation()
    if invocation is not None and invocation.active:
        invocation.streams.append(stream)
    return stream
