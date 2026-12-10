# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from datetime import datetime, timedelta, timezone

import pytest

from agent_gateway.storage.backends.db import datetime_codec as codec


@pytest.mark.parametrize("value, utc", [
    ("2026-01-01T00:15:00.123456+05:30", datetime(2025, 12, 31, 18, 45, 0, 123456)),
    (datetime(2025, 12, 31, 23, 45, tzinfo=timezone(-timedelta(hours=4))),
     datetime(2026, 1, 1, 3, 45)),
    (datetime(2026, 4, 1, 10, 20), datetime(2026, 4, 1, 10, 20)),
])
def test_dialects_preserve_same_utc_instant(value, utc):
    mysql = codec.mysql_datetime_for_write(value)
    postgres = codec.pg_datetime_for_write(value)
    assert mysql == utc
    assert mysql.tzinfo is None
    assert postgres == utc.replace(tzinfo=timezone.utc)
    assert postgres.utcoffset() == timedelta(0)
    expected = utc.isoformat(sep=" ")
    assert codec.mysql_datetime_for_read(mysql) == expected
    assert codec.pg_datetime_for_read(postgres) == expected


@pytest.mark.parametrize("write,read", [
    (codec.mysql_datetime_for_write, codec.mysql_datetime_for_read),
    (codec.pg_datetime_for_write, codec.pg_datetime_for_read),
])
def test_absent_timestamp_stays_distinct_from_invalid_timestamp(write, read):
    for missing in (None, " ", ""):
        assert read(write(missing)) is None
    for convert in (write, read):
        with pytest.raises(ValueError):
            convert("2026-02-30")
