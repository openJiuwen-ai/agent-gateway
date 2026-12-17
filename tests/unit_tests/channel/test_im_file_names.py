# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import pytest

from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_file_service import (
    DingTalkFileService,
)
from agent_gateway.channel_manager.im_platforms.file_types import safe_local_filename
from agent_gateway.channel_manager.im_platforms.wecom.wecom_file_service import (
    WecomFileService,
)


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("report.pdf", "report.pdf"),
        ("报告 1.pdf", "报告 1.pdf"),
        ('a<b>c:d"e/f\\g|h?i*j\x00k\x1fl', "a_b_c_d_e_f_g_h_i_j_k_l"),
        ("a" * 100, "a" * 100),
        ("a" * 101, "a" * 100),
        ("", ""),
    ],
)
def test_safe_local_filename_preserves_existing_sanitization(filename, expected) -> None:
    assert safe_local_filename(filename) == expected


@pytest.mark.parametrize(
    "service",
    [DingTalkFileService, WecomFileService],
)
def test_im_file_services_use_shared_filename_sanitizer(service) -> None:
    filename = 'report<final>:part?.pdf'

    assert service._safe_filename(filename) == safe_local_filename(filename)
