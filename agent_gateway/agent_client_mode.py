# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compatibility alias for southbound client mode and registration policy."""

import sys

from agent_gateway.southbound.orchestration import mode

sys.modules[__name__] = mode
