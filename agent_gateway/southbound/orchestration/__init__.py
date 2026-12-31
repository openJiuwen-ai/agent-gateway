# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Select a client at startup and coordinate each request.

See mode.py for selection rules and assembly.py for construction. Follow
_send_request_stream_native in static/client.py, managed/router.py or
delegated/router.py to see when the client selects a target, calls the
transport and releases request resources.
"""
