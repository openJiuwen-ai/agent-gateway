# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import json

import pytest

from agent_gateway.config.channel.codec import DbRowChannelCodec
from agent_gateway.storage.revision import revision_of


@pytest.mark.parametrize("raw", ["1e400", "-1e400"])
def test_non_finite_float_revision_reads_as_none(raw):
    row = json.loads(f'{{"channel_id": "web", "revision": {raw}}}')

    assert revision_of(row) is None


@pytest.mark.parametrize("raw", ["1e400", "-1e400"])
def test_channel_row_with_non_finite_revision_keeps_other_fields(raw):
    row = json.loads(
        '{"channel_id": "web", "channel_name": "Web", "channel_type": "web",'
        f' "bot_id": "bot-1", "config": {{"send_file_allowed": true}}, "status": "active", "revision": {raw}}}'
    )

    config = DbRowChannelCodec.from_record(row)

    assert config.channel_id == "web"
    assert config.channel_name == "Web"
    assert config.bot_id == "bot-1"
    assert config.body == {"send_file_allowed": True}
    assert config.revision is None
