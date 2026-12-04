"""service 層と router 層の責務の分離のテスト（Issue #31、TSK-BD-002）。"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import pytest

from modules.scheduler import models, schemas, service
from modules.scheduler.exceptions import WorkflowNameConflictError

SCHEDULER_DIR = Path(__file__).parent.parent / "src" / "modules" / "scheduler"


def _workflow_payload(name: str) -> Dict[str, Any]:
    return {
        "name": name,
        "steps": [
            {"name": "step", "step_order": 1, "task_parameters": {"task_type": "shell", "command": "echo test"}},
        ],
    }


def test_service_does_not_depend_on_fastapi() -> None:
    assert "fastapi" not in (SCHEDULER_DIR / "service.py").read_text(encoding="utf-8")


def test_routers_do_not_query_the_database_directly() -> None:
    offenders = [
        path.name
        for path in (SCHEDULER_DIR / "routers").glob("*.py")
        if "db.query(" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_update_with_steps_raises_domain_error_on_name_conflict(db_session: Any) -> None:
    def make(name: str) -> schemas.WorkflowCreate:
        return schemas.WorkflowCreate.model_validate(_workflow_payload(name))

    service.workflow_service.create_with_steps(db_session, obj_in=make("wf_a"))
    second = service.workflow_service.create_with_steps(db_session, obj_in=make("wf_b"))

    with pytest.raises(WorkflowNameConflictError, match="wf_a"):
        service.workflow_service.update_with_steps(db_session, db_obj=second, obj_in=make("wf_a"))


def test_update_workflow_name_conflict_returns_409(client: Any) -> None:
    first = client.post("/api/workflows", json=_workflow_payload("wf_conflict_a"))
    second = client.post("/api/workflows", json=_workflow_payload("wf_conflict_b"))
    assert first.status_code == 201
    assert second.status_code == 201

    response = client.put(f"/api/workflows/{second.json()['id']}", json=_workflow_payload("wf_conflict_a"))

    assert response.status_code == 409
    assert response.json() == {"detail": "Workflow with name 'wf_conflict_a' already exists."}


def test_workflow_run_logs_are_returned_oldest_first(client: Any, db_session: Any) -> None:
    assert client.get("/api/workflow-runs/999/logs").status_code == 404

    workflow = models.Workflow(name="wf_logs", is_enabled=True)
    db_session.add(workflow)
    db_session.commit()
    run = models.WorkflowRun(workflow_id=workflow.id, status="COMPLETED")
    db_session.add(run)
    db_session.commit()

    def log(log_id: str, command: str, hour: int) -> models.ProcessExecutionLog:
        return models.ProcessExecutionLog(
            id=log_id,
            job_id="step",
            workflow_run_id=run.id,
            command=command,
            status="COMPLETED",
            start_time=datetime(2026, 1, 1, hour, 0, tzinfo=timezone.utc),
        )

    # 開始時刻の遅いものから先に保存し、並び順が保存順ではなく開始時刻の順であることを確かめる
    db_session.add_all([log("log_late", "second", 11), log("log_early", "first", 10)])
    db_session.commit()

    response = client.get(f"/api/workflow-runs/{run.id}/logs")

    assert response.status_code == 200
    assert [entry["command"] for entry in response.json()] == ["first", "second"]
