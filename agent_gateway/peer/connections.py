# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-node generation fences and bounded asynchronous receive dispatch."""
import asyncio
import logging
from dataclasses import dataclass, field

from agent_gateway.extensions.sdk.peer import NotPublished

log = logging.getLogger(__name__)


@dataclass(eq=False)
class Link:
    node: str
    socket: object
    size: int
    generation: int
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    live: bool = False


class LinkManager:
    def __init__(self, scope, parts, owner):
        self.scope, self.owner = scope, owner
        self.driver, self.auth = parts["driver"], parts["link_auth"]
        self.links, self.jobs = {}, set()
        self.serial = 0
        self.connected = asyncio.Event()

    async def start(self) -> None:
        await self.driver.start(self, self.auth)

    def opened(self, node, socket, size) -> Link:
        if node in self.links or node not in self.scope.nodes or self.owner.closed:
            raise PermissionError("Duplicate or unauthorized link")
        self.serial += 1
        link = Link(node, socket, size, self.serial)
        self.links[node] = link
        return link

    def ready(self, link) -> None:
        if (self.owner.closed or self.links.get(link.node) is not link
                or link.live or link.socket.closed):
            return
        link.live = True
        self.connected.set()
        self.owner.notify(link.node, link.generation, True)

    def get(self, node) -> Link:
        link = self.links.get(node)
        if self.owner.closed or not link or not link.live or link.socket.closed:
            raise NotPublished("No live link to target")
        return link

    def check(self, link) -> None:
        if self.get(link.node) is not link:
            raise NotPublished("Stale link generation")

    def lost(self, link) -> None:
        if self.links.get(link.node) is link:
            self.links.pop(link.node)
            link.live = False
            self.owner.pending.lost(link)
            if not any(x.live for x in self.links.values()):
                self.connected.clear()
            self.owner.notify(link.node, link.generation, False)

    async def write(self, link, body: bytes, validate) -> None:
        if len(body) > link.size:
            raise ValueError("Frame exceeds negotiated limit")
        async with link.lock:
            self.check(link)
            validate()
            try:
                await self.driver.write(link.socket, body)
            except NotPublished:
                raise
            except Exception as exc:
                raise ConnectionError("Write outcome unknown") from exc

    def received(self, link, data: bytes) -> bool:
        if self.owner.closed or len(data) > link.size or len(self.jobs) >= self.scope.limit:
            return False
        job = asyncio.create_task(self.owner.incoming(link, data))
        self.jobs.add(job)
        job.add_done_callback(self.finished)
        return True

    def finished(self, job) -> None:
        self.jobs.discard(job)
        if not job.cancelled() and job.exception():
            self.owner.rejected += 1
            log.warning("Rejected peer frame (%s)", type(job.exception()).__name__)

    async def close(self) -> None:
        links = list(self.links.values())
        for link in links:
            self.lost(link)
        jobs = list(self.jobs)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await asyncio.gather(*(x.socket.close(code=1001) for x in links), return_exceptions=True)
        await self.driver.stop()
