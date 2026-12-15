# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A2A registration and dispatch over a real loopback HTTP connection."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from agent_gateway.enterprise.capabilities.a2a_manager.outbound.discovery import (
    A2AOutboundDiscoveryService,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.dispatcher import (
    A2AOutboundDispatcher,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.registry import (
    A2AOutboundRegistry,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.repository import (
    A2A_OUTBOUND_AGENT_STORE_NAME,
    A2A_OUTBOUND_DISPATCH_STORE_NAME,
    A2AOutboundRepository,
)
from agent_gateway.storage.backends.file_persistent import FilePersistentBackend
from agent_gateway.storage.registry.store_registry import FileLayout, StoreLayout, StoreRegistry


pytestmark = pytest.mark.integration


@pytest.fixture
def loopback_agent():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, result):
            encoded = json.dumps(result).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self):
            calls.append(("GET", self.path, None))
            if self.path != "/.well-known/agent-card.json":
                self.send_error(404)
                return
            self.respond({
                "name": "Loopback Agent",
                "description": "A fixture for the outbound HTTP contract",
                "version": "1.0",
                "supportedInterfaces": [{
                    "url": f"http://127.0.0.1:{self.server.server_port}/rpc",
                    "protocolBinding": "JSONRPC",
                    "protocolVersion": "1.0",
                }],
                "capabilities": {},
                "defaultInputModes": ["text/plain"],
                "defaultOutputModes": ["text/plain"],
                "skills": [],
            })

        def do_POST(self):
            length = int(self.headers["Content-Length"])
            request = json.loads(self.rfile.read(length))
            method = request["method"]
            calls.append((method, self.path, request["params"]))
            if self.path != "/rpc" or method not in {"SendMessage", "GetTask", "CancelTask"}:
                self.send_error(400)
                return
            state = {
                "SendMessage": "TASK_STATE_WORKING",
                "GetTask": "TASK_STATE_COMPLETED",
                "CancelTask": "TASK_STATE_CANCELED",
            }[method]
            task = {"id": "remote-task", "contextId": "remote-context", "status": {"state": state}}
            result = {"task": task} if method == "SendMessage" else task
            self.respond({"jsonrpc": "2.0", "id": request["id"], "result": result})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize(
    ("operation", "method", "terminal"),
    [("query_dispatch", "GetTask", "completed"), ("cancel_dispatch", "CancelTask", "canceled")],
)
async def test_discover_register_dispatch_and_settle(loopback_agent, tmp_path, operation, method, terminal):
    base_url, calls = loopback_agent
    layouts = StoreRegistry()
    for name, key in (
        (A2A_OUTBOUND_AGENT_STORE_NAME, "agent_id"),
        (A2A_OUTBOUND_DISPATCH_STORE_NAME, "dispatch_id"),
    ):
        layouts.register(name, StoreLayout(file=FileLayout(
            path=str(tmp_path / f"{key}.json"), format="json", key_fields=(key,),
        )))
    repository = A2AOutboundRepository(FilePersistentBackend(registry=layouts))
    discovery = A2AOutboundDiscoveryService(allow_loopback=True, allow_http=True)
    registry = A2AOutboundRegistry(repository, discovery_service=discovery)
    preview = await registry.discover(base_url)
    saved = await registry.register({"discovery_id": preview["discovery_id"]})
    dispatcher = A2AOutboundDispatcher(repository, discovery_service=discovery)
    sent = await dispatcher.dispatch(
        agent_id=saved["agent_id"], task="A sample request",
        mode="async", source_session_id="session-1",
    )
    assert sent["status"] == "working"
    result = await getattr(dispatcher, operation)(sent["dispatch_id"], source_session_id="session-1")
    assert result["status"] == terminal
    record = await repository.get_dispatch(sent["dispatch_id"])
    assert record.is_terminal
    assert record.status.value == terminal
    assert record.remote_task_id == "remote-task"
    assert record.remote_context_id == "remote-context"
    assert [(verb, path) for verb, path, _ in calls] == [
        ("GET", "/.well-known/agent-card.json"), ("SendMessage", "/rpc"), (method, "/rpc"),
    ]
    assert calls[1][2]["message"]["parts"] == [{"text": "A sample request"}]
    assert calls[2][2]["id"] == "remote-task"
