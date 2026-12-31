# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Follow a request from Gateway to AgentServer.

Startup assembles a client in orchestration/assembly.py. For chat, start
at SouthboundAgentClient in client.py for business dispatch. Follow the
default path into orchestration/ for the call sequence, control/ for targets
and resources, and data/ for network I/O.
"""
