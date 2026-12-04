"""service の整理で切り出した関数のテスト（Issue #34）。"""

from datetime import datetime, timezone
from typing import Any, List, Optional

from modules.scheduler import models, schemas, service


def _job(is_enabled: bool = True, is_paused: bool = False) -> models.JobDefinition:
    return models.JobDefinition(
        id="job_a",
        name="job_a",
        source="user",
        is_enabled=is_enabled,
        is_paused=is_paused,
        task_type="shell",
        task_parameters={"command": "echo"},
        trigger_type="interval",
        trigger_config={"hours": 1},
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


def test_job_status_prefers_disabled() -> None:
    assert service._job_status(_job()) == "enabled"
    assert service._job_status(_job(is_paused=True)) == "paused"
    assert service._job_status(_job(is_enabled=False, is_paused=True)) == "disabled"


def test_format_trigger() -> None:
    assert service._format_trigger("cron", {"minute": "0", "hour": "9"}) == "cron: 0 9 * * *"
    assert service._format_trigger("interval", {"hours": 1, "minutes": 30, "seconds": 0}) == "interval: 1h 30m"


class _ScheduledJob:
    def __init__(self, next_run_time: Optional[datetime]) -> None:
        self.next_run_time = next_run_time


def _workflow(is_enabled: bool = True) -> models.Workflow:
    return models.Workflow(id=1, name="wf", description=None, schedule="0 9 * * *", is_enabled=is_enabled)


NEXT_RUN = datetime(2099, 1, 1, 9, 0, tzinfo=timezone.utc)


def test_workflow_item_status() -> None:
    assert service._unified_workflow_item(_workflow(), {}).status == "disabled"

    enabled = service._unified_workflow_item(_workflow(), {"workflow_1": _ScheduledJob(NEXT_RUN)})
    assert enabled.status == "enabled"
    assert enabled.next_run_time == NEXT_RUN

    assert service._unified_workflow_item(_workflow(), {"workflow_1": _ScheduledJob(None)}).status == "paused"

    disabled = service._unified_workflow_item(_workflow(is_enabled=False), {"workflow_1": _ScheduledJob(NEXT_RUN)})
    assert disabled.status == "disabled"
    assert disabled.next_run_time is None


def test_create_and_update_workflow_steps(db_session: Any) -> None:
    def steps(*names: str) -> List[schemas.WorkflowStepCreate]:
        return [
            schemas.WorkflowStepCreate.model_validate(
                {"name": name, "step_order": i, "task_parameters": {"task_type": "shell", "command": f"echo {name}"}}
            )
            for i, name in enumerate(names, start=1)
        ]

    created = service.workflow_service.create_with_steps(
        db_session, obj_in=schemas.WorkflowCreate(name="wf_steps", steps=steps("a", "b"))
    )
    assert [s.name for s in sorted(created.steps, key=lambda s: s.step_order)] == ["a", "b"]
    assert created.steps[0].task_parameters["task_type"] == "shell"

    updated = service.workflow_service.update_with_steps(
        db_session, db_obj=created, obj_in=schemas.WorkflowCreate(name="wf_steps", steps=steps("c"))
    )
    assert [s.name for s in updated.steps] == ["c"]
