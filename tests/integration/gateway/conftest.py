# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared fixtures for gateway integration tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests._support.tls_pki import TlsPki


@pytest.fixture
def pki(tmp_path: Path) -> TlsPki:
    return TlsPki(tmp_path)
