# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from pathlib import Path

import pytest

from agent_gateway.common import attachment_safety

_BIDI_CONTROLS = "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"


def test_attachment_safety_source_has_no_literal_bidi_controls() -> None:
    source = Path(attachment_safety.__file__).read_text(encoding="utf-8")
    assert not set(_BIDI_CONTROLS).intersection(source)


@pytest.mark.parametrize("control", _BIDI_CONTROLS)
def test_safe_upload_filename_strips_bidi_controls(control: str) -> None:
    assert attachment_safety.safe_upload_filename(f"报告{control}.pdf", fallback="x") == "报告.pdf"
