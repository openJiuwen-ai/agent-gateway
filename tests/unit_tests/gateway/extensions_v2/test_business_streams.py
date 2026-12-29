# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_gateway.extensions_v2.business_models import (
    BusinessContext,
    DispatchInput,
    EventStreamResult,
    FileInput,
    FileOperation,
    FileRead,
    Rejected,
)
from agent_gateway.extensions_v2.business_runtime import current_invocation, invoke_business, run_business_handler
from agent_gateway.extensions_v2.business_streams import wrap_stream


def test_standalone_stream_does_not_load_business_dispatch():
    script = """
import asyncio
import sys
from agent_gateway.extensions_v2.business_streams import wrap_stream

async def source():
    yield 'chunk'

async def consume():
    return [item async for item in wrap_stream(source())]

assert asyncio.run(consume()) == ['chunk']
assert 'agent_gateway.extensions_v2.business_runtime' not in sys.modules
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


async def test_wrapper_closes_declared_source_on_early_stop():
    closed = []

    async def source():
        try:
            yield 1
            yield 2
        finally:
            closed.append("source")

    managed = wrap_stream(source())

    async def transform():
        async for value in managed:
            yield value * 10

    wrapped = wrap_stream(transform(), sources=(managed,))
    iterator = wrapped.__aiter__()
    assert await anext(iterator) == 10
    await iterator.aclose()
    assert closed == ["source"]
    await wrapped._finish()
    assert closed == ["source"]


async def test_stream_rejects_second_consumer():
    import pytest

    async def source():
        yield 1

    managed = wrap_stream(source())
    assert [value async for value in managed] == [1]
    with pytest.raises(RuntimeError, match="already consumed"):
        managed.__aiter__()


class ClosingSource:
    def __init__(self, name, closed, *, fail=False):
        self.name = name
        self.closed = closed
        self.fail = fail

    async def __aiter__(self):
        yield self.name

    async def aclose(self):
        self.closed.append(self.name)
        if self.fail:
            raise RuntimeError("close failed")


def business_runtime(handler):
    async def trigger(event, session, *, trigger_context):
        return await handler(trigger_context)

    return SimpleNamespace(config=SimpleNamespace(enabled=True), _started=True, bus=SimpleNamespace(trigger=trigger))


@pytest.mark.parametrize("file_result", [False, True])
async def test_invocation_transfers_dependency_closure_and_closes_discarded_wrappers(file_result):
    closed = []
    context = BusinessContext("http", "request")
    value = FileInput(context, FileOperation.READ, "/file") if file_result else DispatchInput(context, "stream", {})
    event_type = "gateway.southbound_file" if file_result else "gateway.southbound_dispatch"
    result_type = FileRead if file_result else EventStreamResult
    scopes = []

    async def native(value):
        return result_type(wrap_stream(ClosingSource("native", closed)))

    async def handler(invocation):
        scopes.append(invocation)
        result = await invocation.execute(value)
        source = result.content if file_result else result.stream
        middle = wrap_stream(ClosingSource("middle", closed), sources=(source,))
        wrap_stream(ClosingSource("discarded", closed), sources=(middle,))
        wrap_stream(ClosingSource("unrelated", closed))
        return result_type(wrap_stream(ClosingSource("final", closed), sources=(middle,)))

    result = await invoke_business(event_type, value, native, runtime=business_runtime(handler))
    assert set(closed) == {"discarded", "unrelated"}
    assert scopes[0].streams == []
    assert current_invocation() is None
    stream = result.content if file_result else result.stream
    assert [item async for item in stream] == ["final"]
    assert set(closed) == {"discarded", "unrelated", "final", "middle", "native"}
    assert len(closed) == 5


@pytest.mark.parametrize("outcome", ["reject", "invalid", "raise", "handler_failure"])
async def test_invocation_closes_discarded_native_stream_even_on_failure(outcome):
    closed = []
    value = DispatchInput(BusinessContext("http", "request"), "stream", {})

    async def native(value):
        return EventStreamResult(wrap_stream(ClosingSource("native", closed)))

    async def handler(invocation):
        await invocation.execute(value)
        wrap_stream(ClosingSource("bad", closed, fail=True))
        wrap_stream(ClosingSource("other", closed))
        if outcome == "raise":
            raise ValueError("handler failed")
        if outcome == "handler_failure":
            async def failing_handler(event, ops, event_next):
                raise ValueError("handler failed")

            return await run_business_handler(
                failing_handler, object(), SimpleNamespace(event_type=invocation.event_type, event_input=value), object(), None,
            )
        return Rejected("DENIED") if outcome == "reject" else object()

    if outcome == "raise":
        with pytest.raises(ValueError, match="handler failed"):
            await invoke_business("gateway.southbound_dispatch", value, native, runtime=business_runtime(handler))
    else:
        result = await invoke_business("gateway.southbound_dispatch", value, native, runtime=business_runtime(handler))
        assert isinstance(result, Rejected)
    assert set(closed) == {"native", "bad", "other"}
    assert current_invocation() is None


async def test_invocation_transfers_native_stream_when_extensions_disabled():
    closed = []
    value = DispatchInput(BusinessContext("http", "request"), "stream", {})

    async def native(value):
        return EventStreamResult(wrap_stream(ClosingSource("native", closed)))

    runtime = SimpleNamespace(config=SimpleNamespace(enabled=False))
    result = await invoke_business("gateway.southbound_dispatch", value, native, runtime=runtime)
    assert closed == []
    assert [item async for item in result.stream] == ["native"]
    assert closed == ["native"]


async def test_nested_cleanup_cancellation_restores_outer_stream_owner():
    closed = []
    runtime = SimpleNamespace(config=SimpleNamespace(enabled=False))
    event_type = "gateway.southbound_dispatch"
    value = DispatchInput(BusinessContext("http", "request"), "stream", {})

    class CancellingSource(ClosingSource):
        async def aclose(self):
            await super().aclose()
            raise asyncio.CancelledError

    async def inner(current):
        wrap_stream(ClosingSource("inner", closed))
        wrap_stream(CancellingSource("cancel", closed))
        return Rejected("DENIED")

    async def outer(current):
        owner = current_invocation()
        wrap_stream(ClosingSource("before", closed))
        with pytest.raises(asyncio.CancelledError):
            await invoke_business(event_type, current, inner, runtime=runtime)
        assert current_invocation() is owner
        assert closed == ["cancel", "inner"]
        wrap_stream(ClosingSource("after", closed))
        return EventStreamResult(wrap_stream(ClosingSource("returned", closed)))

    result = await invoke_business(event_type, value, outer, runtime=runtime)
    assert current_invocation() is None
    assert closed == ["cancel", "inner", "after", "before"]
    await result.stream.aclose()
    assert closed[-1] == "returned"


async def test_child_task_cannot_register_streams_after_invocation_ends():
    closed = []
    resume = asyncio.Event()
    runtime = SimpleNamespace(config=SimpleNamespace(enabled=False))
    value = DispatchInput(BusinessContext("http", "request"), "stream", {})

    async def late_stream():
        await resume.wait()
        return wrap_stream(ClosingSource("late", closed))

    async def native(current):
        nonlocal owner, task
        owner = current_invocation()
        task = asyncio.create_task(late_stream())
        wrap_stream(ClosingSource("discarded", closed))
        return Rejected("DENIED")

    owner = task = None
    await invoke_business("gateway.southbound_dispatch", value, native, runtime=runtime)
    resume.set()
    stream = await task
    assert not owner.active and not owner.streams
    assert closed == ["discarded"]
    await stream.aclose()
    assert closed == ["discarded", "late"]


async def test_stream_cleanup_failure_does_not_skip_dependencies_or_finalizers():
    closed = []
    first = wrap_stream(ClosingSource("first", closed, fail=True))
    second = wrap_stream(ClosingSource("second", closed))
    wrapper = wrap_stream(ClosingSource("wrapper", closed, fail=True), sources=(first, second))

    async def failing_finalizer():
        closed.append("bad finalizer")
        raise RuntimeError("finalizer failed")

    async def finalizer():
        closed.append("finalizer")

    wrapper._finalizers.extend((failing_finalizer, finalizer))
    with pytest.raises(RuntimeError, match="close failed"):
        await wrapper._finish()
    assert closed == ["wrapper", "first", "second", "bad finalizer", "finalizer"]
    await wrapper._finish()
    assert len(closed) == 5


async def test_separate_iterator_finally_runs_immediately_on_early_close():
    closed = []

    class Source:
        async def __aiter__(self):
            try:
                yield 1
                yield 2
            finally:
                closed.append("iterator")

        async def aclose(self):
            closed.append("source")

    managed = wrap_stream(Source())
    iterator = aiter(managed)
    assert await anext(iterator) == 1
    await iterator.aclose()
    assert closed == ["iterator", "source"]
    await managed._finish()
    assert closed == ["iterator", "source"]


async def test_iterator_identical_to_source_is_closed_only_once():
    closed = []

    class Source:
        def __aiter__(self):
            return self

        async def __anext__(self):
            return 1

        async def aclose(self):
            closed.append("source")

    managed = wrap_stream(Source())
    iterator = aiter(managed)
    assert await anext(iterator) == 1
    await iterator.aclose()
    assert closed == ["source"]


@pytest.mark.parametrize("claimed", [False, True])
async def test_discarded_stream_cannot_start_or_create_source_iterator(claimed):
    events = []

    class Source:
        def __aiter__(self):
            events.append("iterator created")
            return self

        async def __anext__(self):
            events.append("consumed")
            return 1

        async def aclose(self):
            events.append("closed")

    managed = wrap_stream(Source())
    iterator = aiter(managed) if claimed else None
    await managed._finish()
    assert events == ["closed"]
    if claimed:
        with pytest.raises(RuntimeError, match="closed"):
            await anext(iterator)
    else:
        with pytest.raises(RuntimeError, match="closed"):
            aiter(managed)
    assert events == ["closed"]


@pytest.mark.parametrize("file_result", [False, True])
@pytest.mark.parametrize("mode", [
    "drain", "unconsumed", "replace", "raise", "repeat", "dependency", "stream_error",
    "during_handler", "early_close", "close_error",
])
async def test_loaded_activation_drains_result_streams(tmp_path, file_result, mode):
    import json

    from agent_gateway.extensions_v2.config import GatewayExtensionConfig
    from agent_gateway.extensions_v2.loader import load_gateway_package
    from agent_gateway.extensions_v2.runtime import GatewayRuntime

    event_type = "gateway.southbound_file" if file_result else "gateway.southbound_dispatch"
    root = tmp_path / "source"
    root.mkdir()
    (root / "manifest.json").write_text(json.dumps({
        "schemaVersion": 1, "package_type": "extension",
        "package": {"id": "test.streamdrain", "version": "1.0.0", "domain": "gateway"},
        "extensions": [{"id": "drain", "runtime": "backend", "module": "extension.py"}],
    }), encoding="utf-8")
    entry = '''
from agent_gateway.extensions_v2.business_models import FileRead
from agent_gateway.extensions_v2.business_streams import wrap_stream
MODE = None
OPS = []
CLOSED = []
CALLS = []
class Source:
    def __init__(self, name):
        self.name = name
    async def __aiter__(self):
        yield self.name
        if MODE == "stream_error":
            raise ValueError("stream failed")
    async def aclose(self):
        CLOSED.append(self.name)
        if MODE == "close_error":
            raise ValueError("close failed")
class Extension:
    def register(self, registrar):
        async def inner(event, ops, next_handler):
            OPS.append(ops)
            CALLS.append("inner")
            result = await next_handler(event)
            if MODE == "repeat":
                assert await next_handler(event) is result
            return result
        async def outer(event, ops, next_handler):
            OPS.append(ops)
            CALLS.append("outer")
            result = await next_handler(event)
            if MODE == "raise":
                raise ValueError("handler failed")
            if MODE in ("replace", "dependency"):
                source = result.content if isinstance(result, FileRead) else result.stream
                dependencies = (source,) if MODE == "dependency" else ()
                return type(result)(wrap_stream(Source("replacement"), sources=dependencies))
            return result
        registrar.register_event_handler(EVENT_TYPE, outer, {}, "user")
        registrar.register_event_handler(EVENT_TYPE, inner, {}, "user")
def create_extension():
    return Extension()
'''
    (root / "extension.py").write_text("EVENT_TYPE = " + repr(event_type) + "\n" + entry, encoding="utf-8")
    runtime = GatewayRuntime(channel=SimpleNamespace(), config=GatewayExtensionConfig(
        enabled=True, install_dir=tmp_path / "pkgs", data_dir=tmp_path / "data",
        recovery_data_dir=tmp_path / "recovery",
    ))
    await runtime.start()
    package = load_gateway_package(root)
    runtime.publish(package)
    activation = runtime.current_activation(package.package_id)
    module = sys.modules[package.handlers[0].handler.__module__]
    module.MODE = mode
    calls = []
    result_type = FileRead if file_result else EventStreamResult
    value = FileInput(BusinessContext("http", "request"), FileOperation.READ, "/file") if file_result else DispatchInput(
        BusinessContext("http", "request"), "stream", {},
    )

    async def native(value):
        calls.append(value)
        if mode == "during_handler":
            runtime.unpublish(package.package_id)
            assert activation._running == 2
            assert not activation._purged
        return result_type(wrap_stream(module.Source("native")))

    try:
        result = await invoke_business(event_type, value, native, runtime=runtime)
        assert len(calls) == 1
        assert module.CALLS == ["outer", "inner"]
        assert activation._running == 0
        assert runtime.inflight_count(package.package_id) == 0
        assert len(activation._streams) == (0 if mode == "raise" else 2 if mode == "dependency" else 1)
        if mode != "during_handler":
            assert runtime.stop_package(package.package_id)
        assert activation.released
        assert not runtime.has_user_handler(event_type)
        for ops in module.OPS:
            caller = runtime.caller_for(ops)
            assert caller is not None
            assert not caller.current()
        if mode == "raise":
            assert isinstance(result, Rejected)
            assert activation._purged
        else:
            assert not activation._purged
            assert all(name in sys.modules for name in package.module_names)
            stream = result.content if file_result else result.stream
            if mode == "unconsumed":
                await stream.aclose()
            elif mode == "early_close":
                iterator = aiter(stream)
                assert await anext(iterator) == "native"
                await iterator.aclose()
            elif mode == "close_error":
                with pytest.raises(ValueError, match="close failed"):
                    await stream.aclose()
            elif mode == "stream_error":
                with pytest.raises(ValueError, match="stream failed"):
                    _ = [item async for item in stream]
            else:
                expected = "replacement" if mode in ("replace", "dependency") else "native"
                assert [item async for item in stream] == [expected]
            await stream.aclose()
            assert activation._purged
            assert not activation._streams
        assert all(name not in sys.modules for name in package.module_names)
        expected_closed = ["native", "replacement"] if mode == "replace" else ["replacement", "native"] if mode == "dependency" else ["native"]
        assert module.CLOSED == expected_closed
    finally:
        await runtime.shutdown()
