# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runtime selects the Pod. Gateway sends the request to it.

For routed chat, DelegatedRouter in router.py obtains the Pod address and
keeps the session binding alive while streaming over HTTP/SSE.
"""
