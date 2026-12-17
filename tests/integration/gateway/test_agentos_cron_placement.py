import asyncio
import json
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from tests.unit_tests.gateway.test_cron_etcd_store import _store
from tests.unit_tests.gateway.test_cron_scheduler import FakeAgentClient, _create_one_job, _make_scheduler


@pytest.mark.asyncio
async def test_two_gateways_dispatch_one_scheduled_chat(monkeypatch, workspace_node_ips):
    class WorkspaceAPI(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/v1/workspaces/wang":
                self.send_error(404)
                return
            data = json.dumps({"owner": "wang", "state": "ready", "node_ip": workspace_node_ips["node_b"]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), WorkspaceAPI) as server:
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            monkeypatch.setenv("AGENTOS_WORKSPACE_API_PORT", str(server.server_port))
            monkeypatch.setenv("AGENTOS_WORKSPACE_API_TLS", "false")
            monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
            monkeypatch.setenv("AGENTOS_WORKSPACE_AFFINITY", "true")
            monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
            store_a, shared_etcd = _store()
            store_b, _ = _store(shared_etcd)
            job = await _create_one_job(store_b, targets="web", user_id="wang")
            clients = [FakeAgentClient(), FakeAgentClient()]
            schedulers = []
            clock = datetime.fromisoformat("2026-12-04T08:00:00+08:00").timestamp()
            for node, store, client in zip(("node_a", "node_b"), (store_a, store_b), clients):
                monkeypatch.setenv("AGENTOS_NODE_IP", workspace_node_ips[node])
                schedulers.append(_make_scheduler(store, agent_client=client, now_fn=lambda: clock))
            await asyncio.gather(*(scheduler.reload() for scheduler in schedulers))
            wakes = [[event for _, _, event in scheduler.events if event.kind == "wake" and event.job_id == job.id]
                     for scheduler in schedulers]
            assert [len(events) for events in wakes] == [0, 1]
            for scheduler in schedulers:
                await scheduler.handle_event(wakes[1][0])
            await schedulers[1].run_tasks[wakes[1][0].run_id]
            assert [[req.method for req in client.stream_requests] for client in clients] == [[], ["chat.send"]]
            assert [[req.method for req in client.unary_requests if req.method == "session.create"]
                    for client in clients] == [[], ["session.create"]]
        finally:
            await asyncio.to_thread(server.shutdown)
            server_thread.join()
