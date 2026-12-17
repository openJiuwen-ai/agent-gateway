# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""暂停后重新启用推进 next_run_at：不补发旧趟，也不依赖时间阈值。"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from tests.unit_tests.gateway._cron_controller_stub import (
    cron_job_params as _job_params,
    make_cron_controller as _make_controller,
)


@pytest.mark.asyncio
async def test_reenable_advances_stale_next_run_at(tmp_path):
    """暂停→启用切换（库调度模式）：先重算 next_run_at 再 reload。"""
    controller, _store = _make_controller(tmp_path)
    created = await controller.create_job(_job_params(name="five", cron_expr="0 */5 * * * ? *"))
    job_id = created["id"]
    await controller.update_job(job_id, {"enabled": False})

    with patch(
        "agent_gateway.cron.db_schedule.should_use_db_schedule",
        return_value=True,
    ) as use_db, patch(
        "agent_gateway.cron.db_schedule.refresh_job_next_run_at",
        new_callable=AsyncMock,
    ) as refresh:
        updated = await controller.update_job(job_id, {"enabled": True})

    use_db.assert_called_once()
    refresh.assert_awaited_once()
    assert refresh.await_args.args[0].id == job_id
    assert updated["enabled"] is True


@pytest.mark.asyncio
async def test_enable_without_transition_skips_refresh(tmp_path):
    """未发生 暂停→启用 切换时不重算（重复启用、停用均不触发）。"""
    controller, _store = _make_controller(tmp_path)
    created = await controller.create_job(_job_params(name="five", cron_expr="0 */5 * * * ? *"))
    job_id = created["id"]

    with patch(
        "agent_gateway.cron.db_schedule.should_use_db_schedule",
        return_value=True,
    ), patch(
        "agent_gateway.cron.db_schedule.refresh_job_next_run_at",
        new_callable=AsyncMock,
    ) as refresh:
        # 已启用的任务再次置 enabled：无切换，不重算
        await controller.update_job(job_id, {"enabled": True})
        refresh.assert_not_awaited()
        # 停用：不重算
        await controller.update_job(job_id, {"enabled": False})
        refresh.assert_not_awaited()
