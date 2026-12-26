"""Authenticated native HTTP streaming and browser upload admission."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import anyio
import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from starlette.requests import ClientDisconnect

from agent_gateway.channel_manager.web import container_file_http
from agent_gateway.routing import container_files
from tests.unit_tests.extensions.test_adx_control_files import _business_authenticator, _file_channel, _files


pytestmark = pytest.mark.asyncio
FILE = {'user_id': 'alice', 'path': '/home/agentos/a.txt'}


@pytest_asyncio.fixture
async def browser(monkeypatch):
    router, control = _files(monkeypatch, auth_client=_business_authenticator())
    await router.connect('')
    try:
        app = FastAPI()
        container_file_http.attach_container_file_routes(app, _file_channel(router))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://gateway',
                                     headers={'Authorization': 'Bearer business-test-token'}) as client:
            yield client, router, control
    finally:
        await router.shutdown()


@pytest.mark.parametrize("status,payload,code", [
    (404, {"error": {"code": "INSTANCE_NOT_FOUND"}}, "instance_not_found"),
    (404, {"error": "missing", "error_code": "INSTANCE_NOT_FOUND"}, "instance_not_found"),
    (409, {}, "CONFLICT"),
    (409, {"error": {"code": "FILE_BUSY"}}, "FILE_BUSY"),
    (413, {"error_code": "FILE_TOO_LARGE"}, "FILE_TOO_LARGE"),
])
async def test_native_file_errors_reach_browser(browser, status, payload, code):
    client, router, control = browser
    router.test_api.transfer_error = status, payload
    control.invoke.return_value = {"type": "file", "size": 3}
    response = await client.get("/file-api/raw-file", params=FILE)
    assert (response.status_code, response.json()["code"]) == (status, code)
    response = await client.post("/file-api/upload", data={"user_id": "alice"}, files={"file": ("a.txt", b"abc")})
    assert response.status_code == 200
    assert response.json()["errors"][0]["code"] == code


async def test_native_http_disconnect_releases_activity(browser):
    _, router, control = browser
    control.invoke.return_value = {'type': 'file', 'size': 6}
    response = await container_file_http._native_file_response(
        router, request=SimpleNamespace(headers={}, method='GET'), session_id='', **FILE,
    )
    with pytest.raises(ClientDisconnect):
        await response({'type': 'http', 'asgi': {'spec_version': '2.4'}}, AsyncMock(),
                       AsyncMock(side_effect=OSError('browser disconnected')))
    assert (await router._agent_manager.get_agent('alice', 'jiuwenswarm')).task_count == 0


@pytest.mark.parametrize('upstream_type, expected_type', [
    ('application/octet-stream', 'text/plain'), ('application/pdf', 'application/pdf'),
])
async def test_native_head_uses_business_auth_and_releases_stream(browser, upstream_type, expected_type):
    client, router, control = browser
    router.test_api.file_content_type = upstream_type
    control.invoke.return_value = {'type': 'file', 'size': 6}
    response = await client.head('/file-api/raw-file', params=FILE)
    assert response.status_code == 200 and response.content == b''
    assert response.headers['Content-Length'] == '6'
    assert response.headers['Content-Type'].split(';', 1)[0] == expected_type
    del client.headers['Authorization']
    assert (await client.head('/file-api/raw-file', params=FILE)).status_code == 401
    assert len(router.test_api.transfers) == 1
    assert (await router._agent_manager.get_agent('alice', 'jiuwenswarm')).task_count == 0


@pytest.mark.parametrize('method', ['GET', 'HEAD'])
@pytest.mark.parametrize('on_wire', [False, True])
async def test_native_unsatisfiable_range_keeps_status_and_content_range(browser, method, on_wire):
    client, router, control = browser
    control.invoke.return_value = {'type': 'file', 'size': 12 if on_wire else 6}
    response = await client.request(method, '/file-api/raw-file', headers={'Range': 'bytes=9-10'},
                                   params=FILE)
    assert response.status_code == 416 and response.content == b''
    assert response.headers['Content-Range'] == 'bytes */6'
    assert len(router.test_api.transfers) == int(on_wire)
    assert (await router._agent_manager.get_agent('alice', 'jiuwenswarm')).task_count == 0


@pytest.mark.parametrize('method', ['GET', 'HEAD'])
async def test_native_http_partial_range(browser, method):
    client, router, control = browser
    control.invoke.return_value = {'type': 'file', 'size': 6}
    response = await client.request(method, '/file-api/raw-file', params=FILE, headers={'Range': 'bytes=1-3'})
    assert response.status_code == 206
    assert response.headers['Content-Range'] == 'bytes 1-3/6'
    assert response.headers['Content-Length'] == '3'
    assert response.content == (b'bcd' if method == 'GET' else b'')
    assert (await router._agent_manager.get_agent('alice', 'jiuwenswarm')).task_count == 0


@pytest.mark.parametrize('failure', ['cancel_head', 'cancel_error', 'upstream_close'])
async def test_native_response_finalizes_transfer(failure):
    closed = []

    @asynccontextmanager
    async def open_file(**_kwargs):
        try:
            if failure == 'upstream_close':
                yield httpx.Response(416, headers={'Content-Range': 'bytes */6'})
            else:
                yield httpx.Response(200, content=b'data')
        finally:
            await anyio.sleep(0)
            closed.append(True)
            if failure == 'upstream_close':
                raise RuntimeError('upstream close failed')

    class Request:
        headers = {}

        @property
        def method(self):
            scope.cancel()
            if failure == 'cancel_error':
                raise RuntimeError('response cancelled')
            return 'HEAD'

    with anyio.CancelScope() as scope:
        response = container_file_http._native_file_response(
            SimpleNamespace(open_container_file=open_file), request=Request(), session_id='', **FILE,
        )
        if failure == 'cancel_error':
            with pytest.raises(RuntimeError, match='response cancelled'):
                await response
        elif failure == 'upstream_close':
            result = await response
            assert result.status_code == 416 and result.headers['Content-Range'] == 'bytes */6'
        else:
            assert (await response).status_code == 200
    assert closed == [True]


@pytest.mark.parametrize('streaming', [True, False])
async def test_browser_upload_enforces_size_per_file(browser, monkeypatch, streaming):
    client, router, control = browser
    monkeypatch.setattr(container_files, 'MAX_UPLOAD_FILE_SIZE', 5)
    monkeypatch.setattr(router, 'native_file_streaming', streaming)
    control.invoke.return_value = {'exit_code': 0}
    large = ('file', ('large.txt', b'123456'))
    expected_error = [{'filename': 'large.txt', 'error': 'upload exceeds 5 bytes'}]
    for files in ([large], [large, ('file', ('ok.txt', b'12345'))]):
        response = await client.post('/file-api/upload', data={'user_id': 'alice'}, files=files)
        assert response.status_code == 200 and response.json()['errors'] == expected_error
        if len(files) == 1:
            assert response.json()['files'] == [] and not router.test_api.creates
            control.invoke.assert_not_awaited()
        else:
            assert response.json()['files'][0]['size_bytes'] == 5
            assert [data for _, data in router.test_api.transfers] == [b'12345']


async def test_chunked_multipart_rejects_oversize_before_activation(browser, monkeypatch):
    client, router, control = browser
    monkeypatch.setattr(container_files, 'MAX_UPLOAD_FILE_SIZE', 5)
    multipart = client.build_request('POST', '/file-api/upload', data={'user_id': 'alice'},
                                     files={'file': ('large.txt', b'123456')})
    response = await client.post('/file-api/upload', content=aiter(multipart.stream),
                                 headers={'Content-Type': multipart.headers['Content-Type']})
    assert 'Content-Length' not in response.request.headers
    assert response.json()['errors'] == [{'filename': 'large.txt', 'error': 'upload exceeds 5 bytes'}]
    assert not router.test_api.creates and not router.test_api.transfers
    control.invoke.assert_not_awaited()


@pytest.mark.parametrize('result', ['missing_method', {}, None, {'size': -1}, {'size': '3'}, {'size': True}])
async def test_native_upload_reports_client_errors_per_file(browser, monkeypatch, result):
    client, router, _ = browser
    missing_method = result == 'missing_method'
    monkeypatch.setattr(router, 'upload_container_file_stream', None if missing_method else AsyncMock(return_value=result))
    expected = 'does not implement upload_container_file_stream' if missing_method else 'non-negative integer size'
    response = await client.post('/file-api/upload', data={'user_id': 'alice'}, files={'file': ('a.txt', b'abc')})
    body = response.json()
    assert response.status_code == 200 and body['files'] == []
    error, = body['errors']
    assert (error['filename'], error['code']) == ('a.txt', 'INTERNAL_ERROR') and expected in error['error']
    assert not router.test_api.transfers


async def test_multipart_upload_forwards_and_rejects_invalid_mode(browser, monkeypatch):
    client, router, control = browser
    control.invoke.return_value = {'exit_code': 0}
    files = {'file': ('empty.txt', b'')}
    with monkeypatch.context() as patch:
        stream, buffered = AsyncMock(), AsyncMock()
        patch.setattr(router, 'upload_container_file_stream', stream)
        patch.setattr(router, 'upload_container_file', buffered)
        for native in (True, False):
            patch.setattr(router, 'native_file_streaming', native)
            invalid = await client.post('/file-api/upload', data={'user_id': 'alice', 'mode': '999'}, files=files)
            assert invalid.json()['errors'][0]['code'] == 'BAD_REQUEST'
        stream.assert_not_awaited()
        buffered.assert_not_awaited()
    valid = await client.post('/file-api/upload', data={'user_id': 'alice', 'mode': '600'}, files=files)
    assert valid.json()['files'][0]['size_bytes'] == 0 and not valid.json()['errors']
    calls = [call.args[1:] for call in control.invoke.await_args_list]
    chmod = next(i for i, (action, args) in enumerate(calls) if action == 'cmd.run' and 'chmod -- 600 ' in args['cmd'])
    assert chmod < next(i for i, (action, _) in enumerate(calls) if action == 'file.rename')


async def test_mkdir_http_rejects_nul(browser):
    client, router, control = browser
    response = await client.post('/file-api/mkdir', params={'user_id': 'alice', 'path': '/home/agentos/bad\x00name'})
    assert response.status_code == 400 and response.json()['code'] == 'BAD_REQUEST'
    control.invoke.assert_not_awaited()


@pytest.mark.parametrize('entry', ['adx', 'verified'])
@pytest.mark.parametrize('decision', ['next', 'replace', 'reject', 'discard', 'wrap', 'path'])
@pytest.mark.parametrize('method,byte_range', [
    ('GET', ''), ('HEAD', ''), ('GET', 'bytes=1-3'), ('HEAD', 'bytes=99-'), ('GET', 'bytes=99-'),
])
async def test_download_business_boundary(monkeypatch, entry, decision, method, byte_range):
    import base64
    from dataclasses import replace
    from openjiuwen.core.events import Event, ExtensionEventBus, OPS_BUILD_EVENT_TYPE
    from agent_gateway.extensions_v2 import assembly, business_runtime
    from agent_gateway.extensions_v2.business_models import FileRead, Rejected
    from agent_gateway.extensions_v2.business_streams import ManagedStream, wrap_stream
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    calls, closed, sources = [], [], []

    @asynccontextmanager
    async def open_file(**kwargs):
        calls.append(kwargs)
        try:
            byte_range = kwargs.get('byte_range') or ''
            if not byte_range:
                yield httpx.Response(200, content=b'abcdef', headers={'Content-Length': '6'})
                return
            start_text, _, end_text = byte_range.removeprefix('bytes=').partition('-')
            start = int(start_text)
            if start >= 6:
                yield httpx.Response(416, headers={'Content-Range': 'bytes */6', 'Content-Length': '0'})
                return
            end = min(int(end_text) if end_text else 5, 5)
            chunk = b'abcdef'[start:end + 1]
            yield httpx.Response(206, content=chunk, headers={
                'Content-Range': f'bytes {start}-{end}/6', 'Content-Length': str(len(chunk)),
            })
        finally:
            closed.append(True)

    async def fetch(**kwargs):
        calls.append(kwargs)
        offset, limit = kwargs['params']['offset'], kwargs['params']['limit']
        data = b'abcdef'[offset:offset + limit]
        return True, {'data_base64': base64.b64encode(data).decode(), 'offset': offset,
                      'chunk_size': len(data), 'size': 6, 'name': 'a.html',
                      'mime_type': 'text/html', 'eof': offset + len(data) >= 6}

    monkeypatch.setattr('agent_gateway.routing.e2a_proxy.fetch_agent_unary', fetch)
    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, 'get_gateway_runtime', lambda: SimpleNamespace(
        bus=bus, config=SimpleNamespace(enabled=True), _started=True))

    async def handler(event, ops, next_handler):
        assert 'private-token' not in repr(event.event_input)
        assert event.event_input.context.principal_id == 'alice'
        if decision == 'replace':
            return FileRead(b'replaced', {'status_code': 202})
        if decision == 'reject':
            return Rejected('FORBIDDEN', 'blocked')
        if decision == 'path':
            return await next_handler(replace(event, event_input=replace(event.event_input, path='../secret')))
        result = await next_handler(event)
        if isinstance(result, FileRead) and isinstance(result.content, ManagedStream):
            sources.append(result.content)
        if decision == 'discard':
            return FileRead(b'discarded')
        if decision == 'wrap' and sources:
            async def transformed():
                async for chunk in result.content:
                    yield chunk.upper()
            return FileRead(wrap_stream(transformed(), sources=(result.content,)), result.metadata)
        return result

    bus.register_event_handler('gateway.southbound_file', handler, {})
    from starlette.requests import Request
    request = Request({'type': 'http', 'method': method, 'query_string': b'inline=1',
                       'headers': [(b'range', byte_range.encode())] if byte_range else []})
    app = FastAPI()

    @app.api_route('/download', methods=['GET', 'HEAD'])
    async def endpoint():
        if entry == 'adx':
            return await container_file_http._native_file_response(
                SimpleNamespace(open_container_file=open_file), request=request, session_id='session', **FILE)
        return await container_file_http.serve_verified_download(
            request, SimpleNamespace(agent_client=object(), channel_id='web'), 'alice', 'private-token',
            {'sid': 'session', 'path': '/sealed/a.html'})

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.request(method, '/download')
    if decision in ('replace', 'reject'):
        assert not calls
        assert response.status_code == (202 if decision == 'replace' else 403)
    elif decision == 'path':
        assert not calls
        assert response.status_code in (400, 403)
    elif decision == 'discard':
        assert response.content == (b'' if method == 'HEAD' else b'discarded')
    elif entry == 'verified':
        assert response.status_code == (416 if byte_range == 'bytes=99-' else 206 if byte_range else 200)
        if response.status_code != 416:
            assert response.headers['Content-Security-Policy'] == container_file_http._DOCUMENT_INLINE_CSP
            assert response.headers['Content-Disposition'] == "inline; filename*=UTF-8''a.html"
            if method == 'GET':
                expected = b'bcd' if byte_range else b'abcdef'
                assert response.content == (expected.upper() if decision == 'wrap' else expected)
    else:
        expected_status = 416 if byte_range == 'bytes=99-' else 206 if byte_range else 200
        assert response.status_code == expected_status
        if expected_status == 416:
            assert response.headers['Content-Range'] == 'bytes */6'
            assert response.content == b''
        elif method == 'GET':
            expected = b'bcd' if byte_range else b'abcdef'
            assert response.content == (expected.upper() if decision == 'wrap' else expected)
        if byte_range and expected_status == 206:
            assert response.headers['Content-Range'] == 'bytes 1-3/6'
            assert response.headers['Content-Length'] == '3'
    if entry == 'adx' and calls:
        assert closed == [True]
    assert all(source._closed for source in sources)
