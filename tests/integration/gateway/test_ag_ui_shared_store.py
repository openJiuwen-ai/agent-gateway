# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Opt-in AG-UI contract against disposable databases.

Provide AG_UI_TEST_MARIADB_URL (mysql+aiomysql://...) and/or
AG_UI_TEST_POSTGRESQL_URL (postgresql+asyncpg://...). Pre-create an isolated
database named ag_ui_test or ag_ui_test_<suffix>. Tests create only AG-UI
tables and use unique thread IDs, leaving rows in the disposable database.
"""

import os
import re

import pytest
import pytest_asyncio

pytest.importorskip("openjiuwen_runtime.foundation.db")
from openjiuwen_runtime.foundation.db import MySQLHandler, PostgreSQLHandler
from sqlalchemy.engine import make_url

from tests.unit_tests.gateway.test_ag_ui_db_store import DbStoreContract, connected_handlers


@pytest.mark.asyncio
@pytest.mark.integration
class TestEnterpriseDbStore(DbStoreContract):
    @pytest_asyncio.fixture(params=["mariadb", "postgresql"])
    async def handlers(self, request, monkeypatch):
        variable = f"AG_UI_TEST_{request.param.upper()}_URL"
        value = os.getenv(variable)
        if not value:
            pytest.skip(f"Set {variable} to run against a disposable test database")
        url = make_url(value)
        if not re.fullmatch(r"ag_ui_test(?:_[a-z0-9_]+)?", url.database or ""):
            pytest.fail(f"{variable} must target a dedicated ag_ui_test database")
        if not url.host or not url.username:
            pytest.fail(f"{variable} must explicitly specify the test host and user")
        mysql = request.param == "mariadb"
        assert url.drivername == ("mysql+aiomysql" if mysql else "postgresql+asyncpg")
        handler = MySQLHandler if mysql else PostgreSQLHandler

        def factory():
            return handler(
                host=url.host, port=url.port or (3306 if mysql else 5432),
                database=url.database, user=url.username, password=url.password or "",
            )

        async with connected_handlers(factory, monkeypatch) as pair:
            yield pair
