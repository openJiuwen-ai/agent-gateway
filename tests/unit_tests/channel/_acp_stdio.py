# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared ACP stdio capture doubles for channel unit tests."""

import json


class FakeStdoutBuffer:
    def __init__(self) -> None:
        self.parts: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.parts.append(data)

    def flush(self) -> None:
        return None

    def json_lines(self) -> list[dict]:
        raw = b"".join(self.parts).decode("utf-8")
        return [json.loads(line) for line in raw.splitlines() if line.strip()]


class FakeStdout:
    def __init__(self) -> None:
        self.buffer = FakeStdoutBuffer()
