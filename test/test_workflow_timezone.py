"""ワークフローのタイムゾーンのテスト（Issue #45、TSK-DD-001）。"""

from datetime import datetime, timezone
from typing import Any, Dict, Generator, Optional

from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.background import BackgroundScheduler
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from modules.scheduler import loader, models, scheduler_instance, schema_migration

# タイムゾーンの列を追加する前の workflows テーブル
LEGACY_WORKFLOWS_TABLE = """
CREATE TABLE workflows (
    id INTEGER NOT NULL PRIMARY KEY,
    name VARCHAR NOT NULL UNIQUE,
    description TEXT,
    schedule VARCHAR,
    is_enabled BOOLEAN NOT NULL,
    params_def JSON
)
"""


def _payload(name: str, **extra: Any) -> Dict[str, Any]:
    return {
        "name": name,
        "steps": [
            {"name": "step", "step_order": 1, "task_parameters": {"task_type": "shell", "command": "echo test"}},
        ],
        **extra,
    }


# --- 既存 DB への列の追加 ---


@pytest.fixture
def legacy_engine() -> Generator[Engine, None, None]:
    engine = create_engine("sqlite:///:memory:", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.begin() as connection:
        connection.execute(text(LEGACY_WORKFLOWS_TABLE))
        connection.execute(
            text("INSERT INTO workflows (id, name, schedule, is_enabled) VALUES (1, 'old_workflow', '0 9 * * *', 1)")
        )
    yield engine
    engine.dispose()


def _old_row_timezone(engine: Engine) -> Optional[str]:
    with engine.connect() as connection:
        return connection.execute(text("SELECT timezone FROM workflows WHERE id = 1")).scalar_one()


def test_migration_adds_the_timezone_column_and_fills_existing_rows_with_utc(legacy_engine: Engine) -> None:
    assert "timezone" not in {column["name"] for column in inspect(legacy_engine).get_columns("workflows")}

    schema_migration.ensure_workflow_columns(legacy_engine)

    assert "timezone" in {column["name"] for column in inspect(legacy_engine).get_columns("workflows")}
    assert _old_row_timezone(legacy_engine) == "UTC"


def test_migration_keeps_the_existing_schedule_and_running_twice_changes_nothing(legacy_engine: Engine) -> None:
    schema_migration.ensure_workflow_columns(legacy_engine)
    with legacy_engine.begin() as connection:
        connection.execute(text("UPDATE workflows SET timezone = 'Asia/Tokyo' WHERE id = 1"))

    schema_migration.ensure_workflow_columns(legacy_engine)

    assert _old_row_timezone(legacy_engine) == "Asia/Tokyo"
    with legacy_engine.connect() as connection:
        assert connection.execute(text("SELECT schedule FROM workflows WHERE id = 1")).scalar_one() == "0 9 * * *"


def test_migration_does_nothing_when_the_table_does_not_exist() -> None:
    engine = create_engine("sqlite:///:memory:")

    schema_migration.ensure_workflow_columns(engine)

    assert inspect(engine).get_table_names() == []
    engine.dispose()


def test_migrated_table_can_be_read_through_the_model(legacy_engine: Engine) -> None:
    schema_migration.ensure_workflow_columns(legacy_engine)

    from sqlalchemy.orm import Session

    with Session(legacy_engine) as session:
        workflow = session.get(models.Workflow, 1)
        assert workflow is not None
        assert workflow.timezone == "UTC"


# --- API ---


def test_create_workflow_keeps_the_given_timezone(client: Any) -> None:
    response = client.post("/api/workflows", json=_payload("wf_tz_given", timezone="Asia/Tokyo"))

    assert response.status_code == 201
    assert response.json()["timezone"] == "Asia/Tokyo"
    assert client.get(f"/api/workflows/{response.json()['id']}").json()["timezone"] == "Asia/Tokyo"


def test_create_workflow_without_timezone_uses_the_server_default(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler_instance, "_default_timezone", "Europe/Paris")

    response = client.post("/api/workflows", json=_payload("wf_tz_default"))

    assert response.status_code == 201
    assert response.json()["timezone"] == "Europe/Paris"


def test_create_workflow_with_blank_timezone_uses_the_server_default(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler_instance, "_default_timezone", "Europe/Paris")

    response = client.post("/api/workflows", json=_payload("wf_tz_blank", timezone=""))

    assert response.status_code == 201
    assert response.json()["timezone"] == "Europe/Paris"


@pytest.mark.parametrize("name", ["Mars/Olympus", "not a zone", "../etc/passwd"])
def test_create_workflow_rejects_an_unknown_timezone(client: Any, name: str) -> None:
    response = client.post("/api/workflows", json=_payload("wf_tz_invalid", timezone=name))

    assert response.status_code == 422
    assert client.get("/api/workflows").json() == []


def test_update_workflow_can_change_the_timezone(client: Any) -> None:
    created = client.post("/api/workflows", json=_payload("wf_tz_update", timezone="UTC")).json()

    response = client.put(f"/api/workflows/{created['id']}", json=_payload("wf_tz_update", timezone="Asia/Tokyo"))

    assert response.status_code == 200
    assert response.json()["timezone"] == "Asia/Tokyo"


def test_update_workflow_without_timezone_keeps_the_stored_one(client: Any) -> None:
    created = client.post("/api/workflows", json=_payload("wf_tz_keep", timezone="Asia/Tokyo")).json()

    response = client.put(f"/api/workflows/{created['id']}", json=_payload("wf_tz_keep", description="changed"))

    assert response.status_code == 200
    assert response.json()["timezone"] == "Asia/Tokyo"
    assert response.json()["description"] == "changed"


def test_update_workflow_rejects_an_unknown_timezone(client: Any) -> None:
    created = client.post("/api/workflows", json=_payload("wf_tz_update_bad", timezone="UTC")).json()

    response = client.put(f"/api/workflows/{created['id']}", json=_payload("wf_tz_update_bad", timezone="Mars/Olympus"))

    assert response.status_code == 422
    assert client.get(f"/api/workflows/{created['id']}").json()["timezone"] == "UTC"


def test_workflow_list_shows_the_timezone(client: Any) -> None:
    client.post("/api/workflows", json=_payload("wf_tz_list", timezone="Asia/Tokyo"))

    workflows = client.get("/api/workflows").json()

    assert [workflow["timezone"] for workflow in workflows] == ["Asia/Tokyo"]


def test_creating_a_scheduled_workflow_registers_the_job_in_its_timezone(client: Any) -> None:
    response = client.post(
        "/api/workflows", json=_payload("wf_tz_scheduled", schedule="0 9 * * *", timezone="Asia/Tokyo")
    )
    assert response.status_code == 201
    workflow_id = response.json()["id"]
    try:
        job = scheduler_instance.get_scheduler().get_job(f"workflow_{workflow_id}")
        assert job is not None
        assert str(job.trigger.timezone) == "Asia/Tokyo"
    finally:
        client.delete(f"/api/workflows/{workflow_id}")


# --- スケジューラへの登録 ---


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> Generator[BackgroundScheduler, None, None]:
    """ジョブを実際には実行しない、テスト専用のスケジューラ。"""
    sched = BackgroundScheduler(jobstores={"default": MemoryJobStore()}, timezone="UTC")
    sched.start(paused=True)
    monkeypatch.setattr(scheduler_instance, "get_scheduler", lambda: sched)
    yield sched
    sched.shutdown(wait=False)


def _workflow(tz: Optional[str], schedule: str = "0 9 * * *") -> models.Workflow:
    workflow = models.Workflow(id=7, name="wf", schedule=schedule, is_enabled=True)
    if tz is not None:
        workflow.timezone = tz
    return workflow


# 日本時間の 9 時は、UTC の 0 時。この時刻の次の実行を調べる
NOW = datetime(2030, 1, 1, 0, 30, tzinfo=timezone.utc)


def test_cron_is_interpreted_in_the_workflow_timezone(scheduler: BackgroundScheduler) -> None:
    loader.schedule_workflow(_workflow("Asia/Tokyo"))

    job = scheduler.get_job("workflow_7")
    assert job is not None
    assert str(job.trigger.timezone) == "Asia/Tokyo"
    assert job.trigger.get_next_fire_time(None, NOW) == datetime(2030, 1, 2, 0, 0, tzinfo=timezone.utc)


def test_cron_in_utc_keeps_the_existing_run_time(scheduler: BackgroundScheduler) -> None:
    loader.schedule_workflow(_workflow("UTC"))

    job = scheduler.get_job("workflow_7")
    assert job is not None
    assert job.trigger.get_next_fire_time(None, NOW) == datetime(2030, 1, 1, 9, 0, tzinfo=timezone.utc)


def test_changing_the_timezone_reschedules_the_job(scheduler: BackgroundScheduler) -> None:
    loader.schedule_workflow(_workflow("UTC"))
    loader.schedule_workflow(_workflow("Asia/Tokyo"))

    job = scheduler.get_job("workflow_7")
    assert job is not None
    assert str(job.trigger.timezone) == "Asia/Tokyo"
    assert len(scheduler.get_jobs()) == 1
