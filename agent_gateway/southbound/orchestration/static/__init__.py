# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fixed-address WebSocket requests for personal and direct enterprise deployments.

StaticRouter checks the target and source. StaticAgentClient prepares the
request and calls StaticWebSocketTransport. Only the personal deployment
can supply a local restart callback during built-in client assembly.
"""
