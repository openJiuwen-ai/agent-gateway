# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compatibility alias for southbound client mode and registration policy."""

import sys

from agent_gateway.southbound import selection

sys.modules[__name__] = selection
