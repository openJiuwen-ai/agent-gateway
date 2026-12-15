# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Manage the isolated Gateway and downstream fixture subprocesses."""

import asyncio
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx


ROOT = Path(__file__).resolve().parents[2]


def ports():
    with socket.socket() as gateway, socket.socket() as mock, socket.socket() as internal:
        for listener in (gateway, mock, internal):
            listener.bind(("127.0.0.1", 0))
        return tuple(listener.getsockname()[1] for listener in (gateway, mock, internal))


def signal_group(process, number):
    try:
        os.killpg(process.pid, number)
    except ProcessLookupError:
        pass


def stop(process):
    if os.name != "posix":
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        return
    signal_group(process, signal.SIGTERM)
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        signal_group(process, signal.SIGKILL)
        process.wait()
    signal_group(process, signal.SIGKILL)


@contextmanager
def child(command, root, env, name):
    with (root / f"{name}.out").open("w") as output, (root / f"{name}.err").open("w") as errors:
        process = subprocess.Popen([sys.executable, "-m", *command], cwd=root, env=env,
                                   stdout=output, stderr=errors, start_new_session=True)
        try:
            yield process
        finally:
            stop(process)


async def wait_ready(url, process, status=200):
    async with httpx.AsyncClient(timeout=0.5, trust_env=False) as client:
        async with asyncio.timeout(30):
            while process.poll() is None:
                try:
                    if (await client.get(url)).status_code == status and process.poll() is None:
                        return
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.1)
    raise RuntimeError(f"process exited during readiness: {url}")


def tail(root, name):
    path = root / name
    if not path.exists():
        return ""
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 4000))
        return stream.read().decode(errors="replace").strip()


def enterprise_environment(root, origin):
    gateway_db = root / "gateway.db"
    manager_db = root / "manager.db"
    with sqlite3.connect(manager_db) as connection:
        connection.executescript("""
            CREATE TABLE user_access_instance_grant (
                cluster_id TEXT, subject_type TEXT, subject_id TEXT, login_policy TEXT,
                enabled BOOLEAN, expires_at DATETIME
            );
            INSERT INTO user_access_instance_grant VALUES ('perf', 'org', 'perf-group', 'allow', 1, NULL);
        """)
    return {
        "JIUWENSWARM_EDITION": "enterprise", "GATEWAY_AGENT_CLIENT_MODE": "runtime",
        "GATEWAY_EPHEMERAL_BACKEND": "memory", "GATEWAY_DB_TYPE": "sqlite", "GATEWAY_SQLITE_PATH": str(gateway_db),
        "GATEWAY_DB_HOST": "127.0.0.1",
        "GATEWAY_MANAGER_DB_TYPE": "sqlite", "GATEWAY_MANAGER_DB_SQLITE_PATH": str(manager_db),
        "GATEWAY_IDENTITY_CENTER_URL": origin, "GATEWAY_RUNTIME_MANAGER_URL": origin,
        "GATEWAY_RUNTIME_DEFAULT_HTTP_BASE": origin,
    }


async def seed_enterprise(root):
    from agent_gateway.config.enterprise.tables.application_config_models import CLUSTER_IDENTITY_TABLE_DEF
    from agent_gateway.config.enterprise.tables.instance_resource_models import INSTANCE_AGENT_RESOURCE_TABLE_DEF
    from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler

    handler = SQLiteHandler(str(root / "gateway.db"))
    await handler.init_database()
    await handler.connect()
    try:
        await handler.init_table(CLUSTER_IDENTITY_TABLE_DEF)
        await handler.init_table(INSTANCE_AGENT_RESOURCE_TABLE_DEF)
    finally:
        await handler.disconnect()
    with sqlite3.connect(root / "gateway.db") as connection:
        connection.execute("""
            INSERT INTO cluster_identity (cluster_id, cluster_name, namespace, revision, created_at, updated_at)
            VALUES ('perf', 'perf', 'default', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """)
        connection.execute("""
            INSERT INTO instance_agent_resource
                (resource_id, resource_name, ref_template_id, match_expr, enabled, created_at, updated_at)
            VALUES ('perf-bot', 'perf', 'perf-template', ?, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """, (json.dumps("group_id == 'perf-group'"),))


def agentos_environment(root, origin, users):
    config = root / "config"
    config.mkdir()
    workspaces = root / "users"
    for index in range(users):
        (workspaces / f"perf-user-{index}").mkdir(parents=True)
    (config / "config-gateway.yaml").write_text(json.dumps({"gateway": {
        "agent_client": {"type": "agentos_router"},
        "agentos": {"workspace_root": str(workspaces), "sandbox_idle_timeout_seconds": 0},
        "adx": {"ingress_url": origin, "allow_loopback_http": True, "tenant": "perf", "token_env": "PERF_ADX_TOKEN"},
    }}))
    return {"AGENT_GATEWAY_CONFIG_DIR": str(config), "PERF_ADX_TOKEN": "local-fixture-only"}


async def local_run(args, exercise):
    for attempt in range(3):
        try:
            return await local_run_once(args, exercise)
        except RuntimeError as error:
            if attempt == 2 or "address already in use" not in str(error).lower():
                raise


async def local_run_once(args, exercise):
    gateway_port, mock_port, internal_port = ports()
    origin = f"http://127.0.0.1:{mock_port}"
    gateway = f"http://127.0.0.1:{gateway_port}"
    with TemporaryDirectory(prefix="gateway-perf-") as directory:
        root = Path(directory)
        env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT") if key in os.environ}
        env.update(HOME=directory, AGENT_GATEWAY_HOME=directory, AGENT_GATEWAY_DATA_DIR=str(root / "workspace"),
                   JIUWENSWARM_CONFIG_URL="off", JIUWENSWARM_AGENT_PREWARM="0", PYTHONPATH=str(ROOT),
                   WEB_PORT=str(gateway_port), GATEWAY_PORT=str(internal_port), WEB_HOST="127.0.0.1",
                   GATEWAY_HOST="127.0.0.1",
                   AGENT_SERVER_URL=f"ws://127.0.0.1:{mock_port}")
        mock_args = ["scripts.gateway_perf.mock", "--port", str(mock_port), "--chunks", str(args.chunks),
                     "--chunk-size", str(args.chunk_size), "--interval-ms", str(args.interval_ms),
                     "--first-delay-ms", str(args.first_delay_ms),
                     "--adx-users", str(args.users if args.scenario == "agentos" else 0),
                     "--records", str(root / "records.jsonl")]
        gateway_args = ["agent_gateway.app_gateway"]
        if args.scenario == "enterprise":
            env.update(enterprise_environment(root, origin))
        if args.scenario == "agentos":
            env.update(agentos_environment(root, origin, args.users))
            gateway_args.append("--require-adx-router")
        try:
            if args.scenario == "enterprise":
                with child(["scripts.gateway_perf.local"], root, env, "seed") as initializer:
                    async with asyncio.timeout(15):
                        while initializer.poll() is None:
                            await asyncio.sleep(0.05)
                    if initializer.returncode:
                        raise RuntimeError("could not seed enterprise fixture")
            with child(mock_args, root, env, "mock") as mock_process:
                await wait_ready(f"{origin}/ready", mock_process)
                with child(gateway_args, root, env, "gateway") as gateway_process:
                    await wait_ready(f"{gateway}/__gateway_perf_ready__", gateway_process, status=404)
                    result = await exercise(gateway, gateway_process.pid, mock_process.pid)
                    if gateway_process.poll() is not None or mock_process.poll() is not None:
                        raise RuntimeError("benchmark subprocess exited before completion")
            with (root / "records.jsonl").open() as stream:
                rows = [json.loads(line) for line in stream if line.strip()]
            return result, rows
        except Exception as error:
            details = "\n".join(text for name in ("seed.err", "gateway.err", "gateway.out", "mock.err")
                                if (text := tail(root, name)))
            raise RuntimeError(f"local fixture failed: {type(error).__name__}: {error}\n{details}") from error


if __name__ == "__main__":
    asyncio.run(seed_enterprise(Path.cwd()))
