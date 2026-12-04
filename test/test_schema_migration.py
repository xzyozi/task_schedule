"""既存 DB への列追加のテスト（Issue #48、TSK-BD-001 4.1 節「既存 DB の移行」）。"""

from typing import Any, Dict, Generator, Set

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from modules.scheduler import schema_migration

# 列を追加する前の job_definitions テーブル
LEGACY_TABLE = """
CREATE TABLE job_definitions (
    id VARCHAR NOT NULL PRIMARY KEY,
    name VARCHAR NOT NULL,
    description VARCHAR,
    is_enabled BOOLEAN NOT NULL,
    task_type VARCHAR NOT NULL,
    task_parameters JSON NOT NULL,
    trigger_type VARCHAR NOT NULL,
    trigger_config JSON NOT NULL,
    max_instances INTEGER NOT NULL,
    coalesce BOOLEAN NOT NULL,
    misfire_grace_time INTEGER
)
"""

NEW_COLUMNS = {"source", "is_paused", "paused_until"}


@pytest.fixture
def legacy_engine() -> Generator[Engine, None, None]:
    engine = create_engine("sqlite:///:memory:", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.begin() as connection:
        connection.execute(text(LEGACY_TABLE))
        connection.execute(
            text(
                "INSERT INTO job_definitions "
                "(id, name, is_enabled, task_type, task_parameters, trigger_type, trigger_config, "
                "max_instances, coalesce) "
                "VALUES ('old_job', 'old_job', 1, 'shell', '{}', 'interval', '{}', 1, 1)"
            )
        )
    yield engine
    engine.dispose()


def _columns(engine: Engine) -> Set[str]:
    return {column["name"] for column in inspect(engine).get_columns("job_definitions")}


def _old_row(engine: Engine) -> Dict[str, Any]:
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT source, is_paused, paused_until FROM job_definitions WHERE id = 'old_job'")
        ).one()
    return {"source": row[0], "is_paused": row[1], "paused_until": row[2]}


def test_adds_missing_columns_with_defaults_to_existing_rows(legacy_engine: Engine) -> None:
    assert NEW_COLUMNS.isdisjoint(_columns(legacy_engine))

    schema_migration.ensure_job_definition_columns(legacy_engine)

    assert NEW_COLUMNS <= _columns(legacy_engine)
    row = _old_row(legacy_engine)
    assert row["source"] == "user"
    assert not row["is_paused"]
    assert row["paused_until"] is None


def test_running_twice_changes_nothing(legacy_engine: Engine) -> None:
    schema_migration.ensure_job_definition_columns(legacy_engine)
    first = (_columns(legacy_engine), _old_row(legacy_engine))

    schema_migration.ensure_job_definition_columns(legacy_engine)

    assert (_columns(legacy_engine), _old_row(legacy_engine)) == first


def test_does_nothing_when_table_does_not_exist() -> None:
    engine = create_engine("sqlite:///:memory:")

    schema_migration.ensure_job_definition_columns(engine)

    assert inspect(engine).get_table_names() == []
    engine.dispose()
