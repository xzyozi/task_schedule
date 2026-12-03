"""job_sync（ジョブ定義をスケジューラへ反映する処理）のテスト。TSK-ADR-001 2.1、2.2 節。"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Generator, Optional

from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.background import BackgroundScheduler
import pytest

from modules.scheduler import job_sync, models

FIXED_NEXT_RUN = datetime(2099, 1, 1, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def scheduler() -> Generator[BackgroundScheduler, None, None]:
    """ジョブを実際には実行しない、テスト専用のスケジューラ。"""
    sched = BackgroundScheduler(jobstores={"default": MemoryJobStore()}, timezone="UTC")
    sched.start(paused=True)
    yield sched
    sched.shutdown(wait=False)


def make_job(
    job_id: str = "job_a",
    trigger_type: str = "interval",
    trigger_config: Optional[Dict[str, Any]] = None,
    *,
    is_enabled: bool = True,
    is_paused: bool = False,
    paused_until: Optional[datetime] = None,
) -> models.JobDefinition:
    return models.JobDefinition(
        id=job_id,
        name=job_id,
        source="user",
        is_enabled=is_enabled,
        is_paused=is_paused,
        paused_until=paused_until,
        task_type="shell",
        task_parameters={"command": "echo test"},
        trigger_type=trigger_type,
        trigger_config=trigger_config if trigger_config is not None else {"hours": 1, "timezone": "UTC"},
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


def next_run(scheduler: BackgroundScheduler, job_id: str) -> Optional[datetime]:
    job = scheduler.get_job(job_id)
    assert job is not None
    return job.next_run_time


def test_reapply_without_trigger_change_keeps_next_run_time(scheduler: BackgroundScheduler) -> None:
    job_def = make_job()
    job_sync.apply_job(scheduler, job_def)
    scheduler.modify_job("job_a", next_run_time=FIXED_NEXT_RUN)

    job_def.task_parameters = {"command": "echo changed"}
    job_sync.apply_job(scheduler, job_def)

    assert next_run(scheduler, "job_a") == FIXED_NEXT_RUN
    assert scheduler.get_job("job_a").kwargs["task_params"]["command"] == "echo changed"


def test_applying_another_job_does_not_change_next_run_time(scheduler: BackgroundScheduler) -> None:
    job_sync.apply_job(scheduler, make_job("job_a"))
    scheduler.modify_job("job_a", next_run_time=FIXED_NEXT_RUN)

    job_sync.apply_job(scheduler, make_job("job_b"))

    assert next_run(scheduler, "job_a") == FIXED_NEXT_RUN


def test_trigger_change_recomputes_next_run_time(scheduler: BackgroundScheduler) -> None:
    job_def = make_job()
    job_sync.apply_job(scheduler, job_def)
    scheduler.modify_job("job_a", next_run_time=FIXED_NEXT_RUN)

    job_def.trigger_config = {"hours": 2, "timezone": "UTC"}
    job_sync.apply_job(scheduler, job_def)

    assert next_run(scheduler, "job_a") != FIXED_NEXT_RUN


def test_timezone_change_recomputes_next_run_time(scheduler: BackgroundScheduler) -> None:
    job_def = make_job(trigger_type="cron", trigger_config={"hour": "9", "minute": "0", "timezone": "UTC"})
    job_sync.apply_job(scheduler, job_def)
    scheduler.modify_job("job_a", next_run_time=FIXED_NEXT_RUN)

    job_def.trigger_config = {"hour": "9", "minute": "0", "timezone": "Asia/Tokyo"}
    job_sync.apply_job(scheduler, job_def)

    assert next_run(scheduler, "job_a") != FIXED_NEXT_RUN


def test_paused_job_stays_paused_when_another_job_is_applied(scheduler: BackgroundScheduler) -> None:
    job_sync.apply_job(scheduler, make_job("job_a", is_paused=True))
    assert next_run(scheduler, "job_a") is None

    job_sync.apply_job(scheduler, make_job("job_b"))

    assert next_run(scheduler, "job_a") is None


def test_disabled_job_is_not_scheduled(scheduler: BackgroundScheduler) -> None:
    job_sync.apply_job(scheduler, make_job(is_enabled=False))
    assert next_run(scheduler, "job_a") is None


def test_disabled_takes_precedence_over_resume(scheduler: BackgroundScheduler) -> None:
    job_def = make_job(is_enabled=False, is_paused=True)
    job_sync.apply_job(scheduler, job_def)

    job_def.is_paused = False
    job_sync.apply_job(scheduler, job_def)

    assert next_run(scheduler, "job_a") is None


def test_resuming_schedules_the_job(scheduler: BackgroundScheduler) -> None:
    job_def = make_job(is_paused=True)
    job_sync.apply_job(scheduler, job_def)

    job_def.is_paused = False
    job_sync.apply_job(scheduler, job_def)

    assert next_run(scheduler, "job_a") is not None


def test_pause_with_until_schedules_auto_resume(scheduler: BackgroundScheduler) -> None:
    until = datetime.now(timezone.utc) + timedelta(days=1)
    job_def = make_job(is_paused=True, paused_until=until)
    job_sync.apply_job(scheduler, job_def)

    resume = scheduler.get_job(job_sync.resume_job_id("job_a"))
    assert resume is not None
    assert resume.args == ("job_a",)

    job_def.is_paused = False
    job_def.paused_until = None
    job_sync.apply_job(scheduler, job_def)

    assert scheduler.get_job(job_sync.resume_job_id("job_a")) is None


def test_job_kwargs_include_task_type(scheduler: BackgroundScheduler) -> None:
    job_sync.apply_job(scheduler, make_job())

    kwargs = scheduler.get_job("job_a").kwargs
    assert kwargs["task_type"] == "shell"
    assert kwargs["task_params"]["task_type"] == "shell"


def test_same_trigger_ignores_interval_start_date() -> None:
    first = job_sync.build_trigger("interval", {"minutes": 5, "timezone": "UTC"})
    second = job_sync.build_trigger("interval", {"minutes": 5, "timezone": "UTC"})
    assert job_sync.same_trigger(first, second)


def test_remove_job_removes_internal_jobs(scheduler: BackgroundScheduler) -> None:
    until = datetime.now(timezone.utc) + timedelta(days=1)
    job_sync.apply_job(scheduler, make_job(is_paused=True, paused_until=until))

    job_sync.remove_job(scheduler, "job_a")

    assert scheduler.get_job("job_a") is None
    assert scheduler.get_job(job_sync.resume_job_id("job_a")) is None


def test_reconcile_removes_orphans_and_keeps_workflow_jobs(scheduler: BackgroundScheduler, db_session: Any) -> None:
    db_session.add(make_job("kept"))
    db_session.commit()
    scheduler.add_job(
        job_sync.SCHEDULED_JOB_FUNC,
        "interval",
        hours=1,
        id="orphan",
        kwargs={"job_id": "orphan", "task_type": "shell", "task_params": {"task_type": "shell", "command": "x"}},
    )
    scheduler.add_job("modules.scheduler.job_executors:run_workflow", "interval", hours=1, id="workflow_1", args=[1])
    scheduler.add_job(
        job_sync.AUTO_RESUME_FUNC, "date", run_date=FIXED_NEXT_RUN, id=job_sync.resume_job_id("gone"), args=["gone"]
    )

    job_sync.reconcile_jobs(scheduler, db_session)

    assert scheduler.get_job("kept") is not None
    assert scheduler.get_job("orphan") is None
    assert scheduler.get_job("workflow_1") is not None
    assert scheduler.get_job(job_sync.resume_job_id("gone")) is None


def test_reconcile_resumes_pause_whose_resume_time_passed(scheduler: BackgroundScheduler, db_session: Any) -> None:
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    db_session.add(make_job("expired", is_paused=True, paused_until=past))
    db_session.commit()

    job_sync.reconcile_jobs(scheduler, db_session)

    job_def = db_session.get(models.JobDefinition, "expired")
    assert job_def.is_paused is False
    assert job_def.paused_until is None
    assert next_run(scheduler, "expired") is not None
