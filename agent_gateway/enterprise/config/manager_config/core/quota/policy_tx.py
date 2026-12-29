# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""团队策略语句在共享团队库连接线程上的执行入口。

``team_quota`` 与 ``team_swarmflow`` 的 upsert / delete 都在 actor 的连接线程上
用一个事务执行一条语句。这里只保留一份执行骨架：语句与绑定参数仍由各服务提供，
事务外的处理（``DataError`` 转换、审计日志）也留在各服务内。
"""

from __future__ import annotations

from typing import Any

from agent_gateway.enterprise.db.team_store_actor import run_tx


def run_policy_statement(actor: Any, statement: Any, params: Any) -> None:
    """在 actor 的连接线程上用一个事务执行一条策略语句。

    Args:
        actor: 已启动的团队库 actor，语句在它的连接线程上执行。
        statement: 可直接交给 ``conn.execute`` 的语句对象。
        params: 绑定参数。
    """

    async def _op() -> None:
        async def _tx(conn: Any) -> None:
            await conn.execute(statement, params)

        await run_tx(actor.handler, _tx)

    actor.call(_op)
