# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compatibility alias for southbound AgentServer client contract."""

import sys

from agent_gateway.southbound import client

sys.modules[__name__] = client
