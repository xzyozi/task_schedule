"""
既存 DB のテーブルに、後から追加した列を補う簡易な移行処理。

Base.metadata.create_all() は既存テーブルに列を追加しないため、
起動時に不足している列だけを ALTER TABLE で追加する（TSK-BD-001 4.1 節「既存 DB の移行」）。
"""

from typing import Dict

from sqlalchemy import Table, inspect, text
from sqlalchemy.engine import Engine

from util import logger_util

from . import models

logger = logger_util.get_logger(__name__)

# 追加対象の列と、既存行に入れる既定値（SQL リテラル）。
# FALSE は PostgreSQL と SQLite（3.23 以降）の両方で使える。
_JOB_DEFINITION_COLUMNS: Dict[str, str] = {
    "source": "'user'",
    "is_paused": "FALSE",
    "paused_until": "NULL",
}


# workflows テーブルの追加列。既存の実行時刻を変えないよう、既存行は UTC にする（TSK-DD-001）
_WORKFLOW_COLUMNS: Dict[str, str] = {
    "timezone": "'UTC'",
}


def ensure_job_definition_columns(engine: Engine) -> None:
    """job_definitions テーブルに不足している列を追加する。"""
    _ensure_columns(engine, models.JobDefinition.__table__, _JOB_DEFINITION_COLUMNS)


def ensure_workflow_columns(engine: Engine) -> None:
    """workflows テーブルに不足している列を追加する。"""
    _ensure_columns(engine, models.Workflow.__table__, _WORKFLOW_COLUMNS)


def _ensure_columns(engine: Engine, table: Table, defaults: Dict[str, str]) -> None:
    inspector = inspect(engine)
    if not inspector.has_table(table.name):
        return

    existing = {column["name"] for column in inspector.get_columns(table.name)}
    missing = [name for name in defaults if name not in existing]
    if not missing:
        return

    with engine.begin() as connection:
        for name in missing:
            column = table.columns[name]
            column_type = column.type.compile(dialect=engine.dialect)
            default = defaults[name]
            not_null = "" if column.nullable else " NOT NULL"
            statement = f"ALTER TABLE {table.name} ADD COLUMN {name} {column_type} DEFAULT {default}{not_null}"
            connection.execute(text(statement))
            logger.info(f"Added missing column '{name}' to table '{table.name}'.")
