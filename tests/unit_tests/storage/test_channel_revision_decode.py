# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Channel configuration remains readable when a revision is out of range."""

import json

import pytest

from agent_gateway.config.channel.codec import DbRowChannelCodec


@pytest.mark.parametrize("number", ["1e400", "-1e400"])
def test_unrepresentable_revision_keeps_channel_configuration_readable(number):
    record = json.loads(
        '{"channel_id":"web","config":{"enabled":false},"revision":' + number + '}'
    )

    config = DbRowChannelCodec.from_record(record)

    assert config.revision is None
    assert config.channel_id == "web"
    assert config.body == {"enabled": False}
