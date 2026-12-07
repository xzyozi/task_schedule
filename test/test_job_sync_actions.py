"""一時停止の自動再開と即時実行のテスト（Issue #48、TSK-ADR-001 2.1、2.2 節）。"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Generator, Iterator, Optional

from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.background import BackgroundScheduler
import pytest
from sqlalchemy.orm import Session

from modules.scheduler import job_sync, models, scheduler_instance


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> Generator[BackgroundScheduler, None, None]:
    """ジョブを実際には実行しない、テスト専用のスケジューラ。アプリのスケジューラの代わりに使う。"""
    sched = BackgroundScheduler(jobstores={"default": MemoryJobStore()}, timezone="UTC")
    sched.start(paused=True)
    monkeypatch.setattr(scheduler_instance, "_scheduler", sched)
    yield sched
    sched.shutdown(wait=False)


@pytest.fixture
def use_test_session(monkeypatch: pytest.MonkeyPatch, db_session: Session) -> None:
    """auto_resume_job が開く DB セッションを、テスト用のセッションに差し替える。"""

    @contextmanager
    def fake_session_scope() -> Iterator[Session]:
        yield db_session

    monkeypatch.setattr(job_sync.database, "session_scope", fake_session_scope)


def _add_job(
    db: Session, job_id: str = "job_a", *, is_paused: bool = False, paused_until: Optional[datetime] = None
) -> models.JobDefinition:
    job_def = models.JobDefinition(
        id=job_id,
        name=job_id,
        source="user",
        is_enabled=True,
        is_paused=is_paused,
        paused_until=paused_until,
        task_type="shell",
        task_parameters={"command": "echo test"},
        trigger_type="interval",
        trigger_config={"hours": 1, "timezone": "UTC"},
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    db.add(job_def)
    db.commit()
    return job_def


def test_auto_resume_unpauses_the_job_and_schedules_it(
    scheduler: BackgroundScheduler, use_test_session: None, db_session: Session
) -> None:
    job_def = _add_job(db_session, is_paused=True, paused_until=datetime.now(timezone.utc) + timedelta(days=1))
    job_sync.apply_job(scheduler, job_def)
    assert scheduler.get_job("job_a").next_run_time is None
    assert scheduler.get_job(job_sync.resume_job_id("job_a")) is not None

    job_sync.auto_resume_job("job_a")

    db_session.refresh(job_def)
    assert job_def.is_paused is False
    assert job_def.paused_until is None
    assert scheduler.get_job("job_a").next_run_time is not None
    assert scheduler.get_job(job_sync.resume_job_id("job_a")) is None


def test_auto_resume_ignores_a_job_that_is_not_paused(
    scheduler: BackgroundScheduler, use_test_session: None, db_session: Session
) -> None:
    job_def = _add_job(db_session)
    job_sync.apply_job(scheduler, job_def)
    next_run = scheduler.get_job("job_a").next_run_time

    job_sync.auto_resume_job("job_a")

    assert scheduler.get_job("job_a").next_run_time == next_run


def test_auto_resume_ignores_a_deleted_job(scheduler: BackgroundScheduler, use_test_session: None) -> None:
    job_sync.auto_resume_job("no_such_job")

    assert scheduler.get_jobs() == []


def test_auto_resume_does_not_resume_a_disabled_job(
    scheduler: BackgroundScheduler, use_test_session: None, db_session: Session
) -> None:
    job_def = _add_job(db_session, is_paused=True, paused_until=datetime.now(timezone.utc) + timedelta(days=1))
    job_def.is_enabled = False
    db_session.commit()
    job_sync.apply_job(scheduler, job_def)

    job_sync.auto_resume_job("job_a")

    db_session.refresh(job_def)
    assert job_def.is_paused is False
    # 一時停止は解除されても、無効のジョブは実行しない（無効を優先する）
    assert scheduler.get_job("job_a").next_run_time is None


def test_run_now_adds_a_one_off_job_without_touching_the_paused_job(
    scheduler: BackgroundScheduler, db_session: Session
) -> None:
    job_def = _add_job(db_session, is_paused=True)
    job_sync.apply_job(scheduler, job_def)

    manual_id = job_sync.run_now(scheduler, job_def)

    assert manual_id.startswith(f"{job_sync.MANUAL_JOB_PREFIX}job_a_")
    manual_job = scheduler.get_job(manual_id)
    assert manual_job is not None
    assert manual_job.kwargs["job_id"] == "job_a"
    assert manual_job.kwargs["allow_retry"] is False
    # 元のジョブは、一時停止のまま変わらない
    assert scheduler.get_job("job_a").next_run_time is None


def test_run_now_creates_a_distinct_job_each_time(scheduler: BackgroundScheduler, db_session: Session) -> None:
    job_def = _add_job(db_session)

    first = job_sync.run_now(scheduler, job_def)
    second = job_sync.run_now(scheduler, job_def)

    assert first != second
    assert scheduler.get_job(first) is not None
    assert scheduler.get_job(second) is not None


def test_reconcile_keeps_the_internal_jobs_of_existing_definitions(
    scheduler: BackgroundScheduler, db_session: Session
) -> None:
    job_def = _add_job(db_session)
    job_sync.apply_job(scheduler, job_def)
    manual_id = job_sync.run_now(scheduler, job_def)

    job_sync.reconcile_jobs(scheduler, db_session)

    assert scheduler.get_job(manual_id) is not None
