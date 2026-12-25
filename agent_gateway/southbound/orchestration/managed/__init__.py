# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway-managed instances used by the ADX client.

AdxRouterClient inherits the send methods in router.py from ManagedRouter
and overrides _resolve_agent. AgentManager tracks active references. The
client borrows a WebSocket by sandbox ID and releases its instance reference
when the request ends.
"""
