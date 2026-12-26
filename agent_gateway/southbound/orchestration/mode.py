# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compatibility alias for agent_gateway.southbound.selection."""

import sys

from agent_gateway.southbound import selection

sys.modules[__name__] = selection
