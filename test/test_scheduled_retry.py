"""定周期実行の失敗時の再試行と通知のテスト（Issue #26、TSK-BD-001 8 章）。"""

from typing import Any, Dict, Generator, List

from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.background import BackgroundScheduler
import pytest

from modules.scheduler import job_executors, job_sync, scheduler_instance
from util.config_util import AppConfig

TASK_PARAMS = {"task_type": "shell", "command": "echo test"}


def failing_executor(**kwargs: Any) -> Dict[str, Any]:
    return {"stdout": "", "stderr": "boom\ndetails", "exit_code": 1, "return_value": None}


def succeeding_executor(**kwargs: Any) -> Dict[str, Any]:
    return {"stdout": "ok", "stderr": "", "exit_code": 0, "return_value": None}


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> Generator[BackgroundScheduler, None, None]:
    sched = BackgroundScheduler(jobstores={"default": MemoryJobStore()}, timezone="UTC")
    sched.start(paused=True)
    monkeypatch.setattr(scheduler_instance, "scheduler", sched)
    yield sched
    sched.shutdown(wait=False)


@pytest.fixture
def notified(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    calls: List[str] = []
    monkeypatch.setattr(job_executors, "_notify_failure", lambda job_id, result: calls.append(job_id))
    return calls


def set_max_retries(monkeypatch: pytest.MonkeyPatch, value: int) -> None:
    monkeypatch.setattr(AppConfig, "retry_max_retries", property(lambda self: value))


def test_failure_schedules_retry(
    scheduler: BackgroundScheduler, notified: List[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_max_retries(monkeypatch, 2)
    monkeypatch.setitem(job_executors._SCHEDULED_EXECUTORS, "shell", failing_executor)

    job_executors.run_scheduled_job(job_id="job_a", task_type="shell", task_params=TASK_PARAMS)

    retry = scheduler.get_job(job_sync.retry_job_id("job_a"))
    assert retry is not None
    assert retry.kwargs["attempt"] == 1
    assert notified == []


def test_failure_after_last_retry_notifies(
    scheduler: BackgroundScheduler, notified: List[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_max_retries(monkeypatch, 2)
    monkeypatch.setitem(job_executors._SCHEDULED_EXECUTORS, "shell", failing_executor)

    job_executors.run_scheduled_job(job_id="job_a", task_type="shell", task_params=TASK_PARAMS, attempt=2)

    assert scheduler.get_job(job_sync.retry_job_id("job_a")) is None
    assert notified == ["job_a"]


def test_success_does_not_retry(
    scheduler: BackgroundScheduler, notified: List[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_max_retries(monkeypatch, 2)
    monkeypatch.setitem(job_executors._SCHEDULED_EXECUTORS, "shell", succeeding_executor)

    job_executors.run_scheduled_job(job_id="job_a", task_type="shell", task_params=TASK_PARAMS)

    assert scheduler.get_job(job_sync.retry_job_id("job_a")) is None
    assert notified == []


def test_manual_run_does_not_retry(
    scheduler: BackgroundScheduler, notified: List[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_max_retries(monkeypatch, 2)
    monkeypatch.setitem(job_executors._SCHEDULED_EXECUTORS, "shell", failing_executor)

    job_executors.run_scheduled_job(job_id="job_a", task_type="shell", task_params=TASK_PARAMS, allow_retry=False)

    assert scheduler.get_job(job_sync.retry_job_id("job_a")) is None
    assert notified == ["job_a"]


def test_retries_disabled_by_default_notifies_on_first_failure(
    scheduler: BackgroundScheduler, notified: List[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_max_retries(monkeypatch, 0)
    monkeypatch.setitem(job_executors._SCHEDULED_EXECUTORS, "shell", failing_executor)

    job_executors.run_scheduled_job(job_id="job_a", task_type="shell", task_params=TASK_PARAMS)

    assert scheduler.get_job(job_sync.retry_job_id("job_a")) is None
    assert notified == ["job_a"]


def test_notify_failure_skips_when_no_recipients(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: List[str] = []
    monkeypatch.setattr(job_executors, "get_notification_settings", lambda: {"email_recipients": ""})
    monkeypatch.setattr(
        job_executors.email_tasks, "send_task_failure_notification", lambda **kwargs: sent.append(kwargs["task_id"])
    )

    job_executors._notify_failure("job_a", failing_executor())

    assert sent == []


def test_notify_failure_sends_to_each_recipient(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        job_executors, "get_notification_settings", lambda: {"email_recipients": "a@example.com, b@example.com"}
    )
    monkeypatch.setattr(job_executors.email_tasks, "send_task_failure_notification", lambda **kwargs: sent.append(kwargs))

    job_executors._notify_failure("job_a", failing_executor())

    assert [s["recipient_email"] for s in sent] == ["a@example.com", "b@example.com"]
    assert sent[0]["error_message"] == "boom"
