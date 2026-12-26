# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compatibility alias for agent_gateway.southbound.assembly."""

import sys

from agent_gateway.southbound import assembly

sys.modules[__name__] = assembly
