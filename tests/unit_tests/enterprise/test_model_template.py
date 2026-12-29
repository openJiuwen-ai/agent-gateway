# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

import pytest

from agent_gateway.config.enterprise.tables.template_models import MODEL_TEMPLATE_TABLE_DEF
from agent_gateway.enterprise.config.manager_config.core.template.model_template import (
    _build_row_from_template,
)


def test_model_template_column_verifies_ssl_by_default():
    column = next(col for col in MODEL_TEMPLATE_TABLE_DEF.columns if col.name == "verify_ssl")
    assert column.default is True


@pytest.mark.parametrize(("settings", "expected"), [({}, True), ({"verify_ssl": False}, False)])
def test_model_template_verify_ssl(settings, expected):
    template = {
        "template_id": "tpl-1",
        "template_name": "test",
        "model_id": "test-model",
        "model_provider": "OpenAI",
        "api_base": "https://example.test/v1",
        "api_key": "",
        **settings,
    }
    assert _build_row_from_template(template, now=None)["verify_ssl"] is expected
