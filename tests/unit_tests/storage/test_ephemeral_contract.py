# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""KV and hash contracts plus Redis adapter behavior at the client boundary."""

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import agent_gateway.storage as storage_pkg
from agent_gateway.storage import MemoryEphemeralBackend, RedisEphemeralBackend


class RedisClientDouble:
    """Minimal stateful implementation of the client's text interface."""

    def __init__(self):
        self.values = {}
        self.hashes = {}

    async def set(self, key, value, *, ttl_seconds=None):
        self.values[key] = value

    async def get(self, key):
        return self.values.get(key)

    async def delete(self, key):
        self.values.pop(key, None)

    async def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = value

    async def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def hdel(self, key, field):
        self.hashes.get(key, {}).pop(field, None)


@pytest.fixture(params=["memory", "redis"])
def stores(request):
    if request.param == "memory":
        return MemoryEphemeralBackend("one"), MemoryEphemeralBackend("two")
    client = RedisClientDouble()
    return (
        RedisEphemeralBackend("one", client=client),
        RedisEphemeralBackend("two", client=client),
    )


async def test_kv_overwrites_and_deletes_only_in_its_namespace(stores):
    first, second = stores
    assert await first.get("item") is None
    await first.set("item", "初始".encode())
    await second.set("item", b"other")
    assert await first.get("item") == "初始".encode()
    await first.set("item", b"")
    assert await first.get("item") == b""
    await first.delete("item")
    await first.delete("item")
    assert await first.get("item") is None
    assert await second.get("item") == b"other"


async def test_hash_update_and_delete_keep_other_fields_and_namespaces(stores):
    first, second = stores
    assert await first.hgetall("items") == {}
    await first.hset("items", "count", b"1")
    await first.hset("items", "name", b"alpha")
    await second.hset("items", "count", b"9")
    await first.hset("items", "count", b"2")
    snapshot = await first.hgetall("items")
    assert snapshot == {"count": b"2", "name": b"alpha"}
    snapshot.clear()

    await first.hdel("items", "absent")
    await first.hdel("items", "count")
    assert await first.hget("items", "count") is None
    assert await first.hgetall("items") == {"name": b"alpha"}
    assert await second.hgetall("items") == {"count": b"9"}
    await first.hdel("items", "name")
    assert await first.hgetall("items") == {}


async def test_redis_forwards_ttl_and_uses_prefix_and_namespace():
    client = SimpleNamespace(set=AsyncMock(), hset=AsyncMock())
    store = RedisEphemeralBackend(" blue ", client=client, key_prefix="gw:")
    await store.set("item", "缓存".encode(), ttl=30)
    await store.set("item", b"fresh")
    await store.hset("bucket", "item", "值".encode())
    first, second = client.set.await_args_list
    assert first.args == ("gw:blue:item", "缓存")
    assert first.kwargs == {"ttl_seconds": 30}
    assert second.kwargs == {"ttl_seconds": None}
    client.hset.assert_awaited_once_with("gw:blue:bucket", "item", "值")


async def test_redis_normalizes_text_and_byte_reads():
    client = SimpleNamespace(
        get=AsyncMock(side_effect=["缓存", b"raw", None]),
        hgetall=AsyncMock(return_value={"text": "值", "bytes": b"raw", "missing": None}),
    )
    store = RedisEphemeralBackend("cache", client=client)
    assert [await store.get("item") for _ in range(3)] == ["缓存".encode(), b"raw", None]
    assert await store.hgetall("items") == {"text": "值".encode(), "bytes": b"raw"}


async def test_redis_without_client_exposes_empty_state_and_noop_writes():
    store = RedisEphemeralBackend("")
    assert store.namespace == "default"
    assert not store.available
    await store.set("key", b"value", ttl=30)
    await store.hset("hash", "field", b"value")
    await store.delete("key")
    await store.hdel("hash", "field")
    assert await store.get("key") is None
    assert await store.hget("hash", "field") is None
    assert await store.hgetall("hash") == {}


async def test_memory_retains_bytes_even_with_a_ttl_argument():
    store = MemoryEphemeralBackend("cache")
    await store.set("key", b"\xff", ttl=1)
    assert await store.get("key") == b"\xff"


def _import_targets(node: ast.AST, package_parts: tuple[str, ...]) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []

    if node.level == 0:
        if node.module == "agent_gateway":
            return [f"agent_gateway.{alias.name}" for alias in node.names]
        return [node.module] if node.module else []

    base_parts = list(package_parts[: len(package_parts) - (node.level - 1)])
    if node.module:
        return [".".join([*base_parts, *node.module.split(".")])]
    return [".".join([*base_parts, alias.name]) for alias in node.names]


def test_import_targets_cover_relative_and_parent_module_forms():
    relative_module = ast.parse("from ..routing.keys import RoutingKey").body[0]
    relative_parent = ast.parse("from .. import routing").body[0]
    absolute_parent = ast.parse("from agent_gateway import routing").body[0]

    package = ("agent_gateway", "storage")
    assert _import_targets(relative_module, package) == ["agent_gateway.routing.keys"]
    assert _import_targets(relative_parent, package) == ["agent_gateway.routing"]
    assert _import_targets(absolute_parent, package) == ["agent_gateway.routing"]


def test_storage_package_does_not_import_upper_routing_or_channel_layers():
    storage_root = Path(storage_pkg.__file__).resolve().parent
    forbidden_prefixes = (
        "agent_gateway.routing",
        "agent_gateway.channel_manager",
        "agent_gateway.message_handler",
        "agent_gateway.application",
    )
    violations: list[str] = []
    for py_file in sorted(storage_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        rel_path = py_file.relative_to(storage_root)
        package_parts = ("agent_gateway", "storage", *rel_path.with_suffix("").parts[:-1])
        for node in ast.walk(tree):
            for target in _import_targets(node, package_parts):
                forbidden = any(
                    target == prefix or target.startswith(f"{prefix}.")
                    for prefix in forbidden_prefixes
                )
                if forbidden:
                    rel = rel_path.as_posix()
                    violations.append(f"{rel}:{node.lineno} -> {target}")
    assert violations == []
