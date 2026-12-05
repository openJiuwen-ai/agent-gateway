# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""logging_config Codec。"""

from agent_gateway.config.logging.repository import LOGGING_STORED_FIELDS
from agent_gateway.config.section import DbFlatSectionCodec, YamlSectionCodec


def db_logging_codec() -> DbFlatSectionCodec:
    return DbFlatSectionCodec(LOGGING_STORED_FIELDS)


__all__ = ["DbFlatSectionCodec", "YamlSectionCodec", "db_logging_codec"]
