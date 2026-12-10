# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Loopback AgentServer fixtures with independent request and fragment timestamps."""

import argparse
import asyncio
import json
from pathlib import Path
from time import monotonic_ns

import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.websockets import WebSocketDisconnect

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.wire_codec import encode_agent_chunk_for_wire, encode_agent_response_for_wire

from .measure import segment


def write_record(records, record: dict) -> None:
    records.write(json.dumps(record, separators=(",", ":")) + "\n")


def bench_tag(params: dict) -> str:
    query = params.get("query") or params.get("content") or ""
    if isinstance(query, str) and query.startswith("gwperf:"):
        return query.split(":", 2)[1]
    return ""


def build_mock(chunks: int, size: int, interval: float, first_delay: float, origin: str, adx_users: int,
               records) -> FastAPI:
    app = FastAPI()
    targets = {f"default-perf-user-{index}+jiuwenswarm": index for index in range(adx_users)}

    async def build_stream(tag, request_id, channel, session, target, received, transport, user=""):
        events = []
        complete = False
        try:
            if first_delay:
                await asyncio.sleep(first_delay)
            for index in range(chunks):
                if index and interval:
                    await asyncio.sleep(interval)
                payload = {"event_type": "chat.delta", "content": segment(tag, index, size),
                           "request_id": request_id, "session_id": session}
                chunk = AgentResponseChunk(request_id=request_id, channel_id=channel, payload=payload)
                wire = encode_agent_chunk_for_wire(chunk, response_id=request_id, sequence=index)
                if transport == "http":
                    wire = {"request_id": request_id, "channel_id": channel, "payload": payload,
                            "is_complete": False}
                encoded = json.dumps(wire, separators=(",", ":"))
                events.append(monotonic_ns())
                yield encoded
            if transport == "http":
                yield json.dumps({"request_id": request_id, "channel_id": channel, "is_complete": False,
                                  "payload": {"event_type": "chat.final", "request_id": request_id,
                                              "session_id": session}}, separators=(",", ":"))
            payload = {"event_type": "chat.processing_status", "request_id": request_id,
                       "session_id": session, "is_processing": False, "is_complete": True}
            chunk = AgentResponseChunk(request_id=request_id, channel_id=channel, payload=payload, is_complete=True)
            wire = encode_agent_chunk_for_wire(chunk, response_id=request_id, sequence=chunks)
            if transport == "http":
                wire = {"request_id": request_id, "channel_id": channel, "payload": payload, "is_complete": True}
            terminal = json.dumps(wire, separators=(",", ":"))
            terminal_ns = monotonic_ns()
            yield terminal
            complete = True
        finally:
            write_record(records, {"tag": tag, "session": session, "target": target, "received_ns": received,
                                   "user": user, "events": events, "transport": transport, "complete": complete,
                                   "terminal_ns": terminal_ns if complete else None})

    @app.get("/ready")
    async def ready():
        return {"ready": True}

    async def accept_ws(socket: WebSocket, target: int):
        await socket.accept()
        await socket.send_json({"type": "event", "event": "connection.ack",
                                "payload": {"status": "ready", "readiness": "AGENT_READY"}})
        tasks = set()

        async def reply(envelope, received):
            request_id = envelope.get("request_id", "")
            channel = envelope.get("channel") or envelope.get("channel_id") or "web"
            params = envelope.get("params") or {}
            tag = bench_tag(params) if envelope.get("method") == "chat.send" else ""
            if tag:
                session = envelope.get("session_id") or params["session_id"]
                async for encoded in build_stream(tag, request_id, channel, session, target, received, "ws"):
                    await socket.send_text(encoded)
            else:
                result = AgentResponse(request_id=request_id, channel_id=channel, ok=True, payload={"ready": True})
                await socket.send_json(encode_agent_response_for_wire(result, response_id=request_id))

        def completed(task):
            tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                write_record(records, {"mock_error": type(task.exception()).__name__})

        try:
            while True:
                raw = await socket.receive_text()
                received = monotonic_ns()
                if len(tasks) >= 2048:
                    write_record(records, {"mock_error": "too_many_tasks"})
                    return
                task = asyncio.create_task(reply(json.loads(raw), received))
                tasks.add(task)
                task.add_done_callback(completed)
        except WebSocketDisconnect:
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @app.websocket("/")
    async def fixed(socket: WebSocket):
        await accept_ws(socket, 0)

    @app.websocket("/{instance_id}/{port}")
    async def target_ws(socket: WebSocket, instance_id: str, port: int):
        if instance_id not in targets or port != 18092:
            await socket.close()
            return
        write_record(records, {"adx_connection_ns": monotonic_ns(), "target": targets[instance_id]})
        await accept_ws(socket, targets[instance_id])

    @app.get("/api/instances")
    async def adx_instance(instance_id: str):
        if instance_id not in targets:
            return []
        return [{"id": instance_id, "tenant_id": "perf", "status": "running",
                 "runtime_id": instance_id, "node_ip": "127.0.0.1", "sandbox_ip": "127.0.0.1"}]

    @app.post("/api/environment/v1/environments")
    async def adx_create():
        write_record(records, {"mock_error": "unexpected_adx_create"})
        return JSONResponse({"message": "only pre-existing ADX targets are allowed"}, status_code=409)

    @app.put("/api/environment/v1/environments/{instance_id}/network")
    async def adx_network(instance_id: str):
        if instance_id not in targets:
            return JSONResponse({}, status_code=404)
        return {}

    @app.post("/api/v1/chat/completions")
    async def pod_chat(request: Request):
        raw = await request.body()
        received = monotonic_ns()
        params = json.loads(raw)
        tag = bench_tag(params)
        if not tag:
            return JSONResponse({"error": "invalid benchmark query"}, status_code=400)
        request_id = request.headers.get("x-request-id")
        if not request_id:
            return JSONResponse({"error": "missing x-request-id header"}, status_code=400)
        session = request.headers.get("x-session-id") or params.get("session_id")
        if not session:
            return JSONResponse({"error": "missing session_id"}, status_code=400)
        user = request.headers.get("x-user-id", "")

        async def stream():
            async for encoded in build_stream(tag, request_id, "web", session, 0, received, "http", user):
                yield f"data: {encoded}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/api/v1/events/stream")
    async def pod_events():
        async def stream():
            yield 'data: {"event_type":"gateway.push_ready"}\n\n'
            while True:
                yield ": keepalive\n\n"
                await asyncio.sleep(15)
        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/api/v1/health")
    async def health():
        return {"ok": True, "data": {"status": "ready"}}

    @app.get("/v1/auth/user-session")
    async def identity(request: Request):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not token.startswith("perf-user-") or not token[10:].isdigit():
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return {"user_id": token, "orgs": [{"group_id": "perf-group"}]}

    @app.post("/api/session/route")
    async def route():
        return {"ok": True, "rawdata": {"pod_sse_url": origin, "pod_id": "perf-pod"}}

    @app.post("/api/session/touch")
    async def touch():
        return {"ok": True, "rawdata": {"touched": True}}

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--chunks", type=int, required=True)
    parser.add_argument("--chunk-size", type=int, required=True)
    parser.add_argument("--interval-ms", type=float, required=True)
    parser.add_argument("--first-delay-ms", type=float, required=True)
    parser.add_argument("--adx-users", type=int, default=0)
    parser.add_argument("--records", type=Path, required=True)
    args = parser.parse_args()
    origin = f"http://127.0.0.1:{args.port}"
    with args.records.open("a", encoding="utf-8", buffering=1) as records:
        uvicorn.run(build_mock(args.chunks, args.chunk_size, args.interval_ms / 1000, args.first_delay_ms / 1000,
                               origin, args.adx_users, records), host="127.0.0.1", port=args.port,
                    access_log=False, log_level="warning", ws_per_message_deflate=False,
                    timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
