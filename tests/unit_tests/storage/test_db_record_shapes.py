# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Check row decoding against SQLite-backed SQLAlchemy query results."""

import pytest
from sqlalchemy import Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from agent_gateway.storage.backends.db.reader import row_to_dict


class Base(DeclarativeBase):
    pass


class ConfigRecord(Base):
    __tablename__ = "config_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    settings: Mapped[str] = mapped_column(String)
    note: Mapped[str] = mapped_column(String)


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            db.add(ConfigRecord(id=1, settings='[{"label":"配置"}]', note="{unfinished"))
            db.commit()
            yield db
    finally:
        engine.dispose()


def test_projected_row_uses_query_alias_and_keeps_malformed_json_text(session):
    row = session.execute(select(ConfigRecord.settings.label("values"), ConfigRecord.note)).one()

    assert row_to_dict(row) == {"values": [{"label": "配置"}], "note": "{unfinished"}


def test_loaded_entity_omits_orm_state_and_preserves_original_column_value(session):
    record = session.scalars(select(ConfigRecord)).one()
    decoded = row_to_dict(record)

    assert decoded == {"id": 1, "settings": [{"label": "配置"}], "note": "{unfinished"}
    decoded["settings"][0]["label"] = "changed"
    assert record.settings == '[{"label":"配置"}]'
    assert not session.is_modified(record)
