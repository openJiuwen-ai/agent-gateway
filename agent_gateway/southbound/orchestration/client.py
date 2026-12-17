# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compatibility alias for southbound client assembly."""

import sys

from agent_gateway.southbound.orchestration import assembly

sys.modules[__name__] = assembly
