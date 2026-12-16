"""Cron の日・月・秒と Interval の秒が、API の保存とスケジューラへの登録で使えることを確かめる（Issue #74）。

画面（jobs.html）はこれらの欄を送る。バックエンドは変更せずに対応できることを、ここで固定する。
"""

from datetime import datetime, timedelta, timezone
from typing import Any
import uuid

from apscheduler.triggers.interval import IntervalTrigger

from modules.scheduler import job_sync


def _payload(job_id: str, trigger: dict) -> dict:
    return {
        "id": job_id,
        "name": job_id,
        "trigger": trigger,
        "task_parameters": {"task_type": "shell", "command": "echo test"},
    }


def test_cron_day_month_second_are_saved_and_returned(client: Any) -> None:
    job_id = f"test_cron_fields_{uuid.uuid4().hex[:8]}"
    trigger = {
        "type": "cron",
        "second": "30",
        "minute": "15",
        "hour": "9",
        "day": "1",
        "month": "6",
        "day_of_week": "*",
        "timezone": "UTC",
    }
    try:
        assert client.post("/api/jobs", json=_payload(job_id, trigger)).status_code == 201
        saved = client.get(f"/api/jobs/{job_id}").json()["trigger"]
        for field, value in trigger.items():
            assert saved[field] == value
    finally:
        client.delete(f"/api/jobs/{job_id}")


def test_cron_without_new_fields_keeps_existing_behavior(client: Any) -> None:
    """日・月・秒を送らない既存のジョブは、日・月が None のまま保存され、画面では "*" と表示される。"""
    job_id = f"test_cron_default_{uuid.uuid4().hex[:8]}"
    trigger = {"type": "cron", "minute": "0", "hour": "9", "day_of_week": "*", "timezone": "UTC"}
    try:
        assert client.post("/api/jobs", json=_payload(job_id, trigger)).status_code == 201
        saved = client.get(f"/api/jobs/{job_id}").json()["trigger"]
        assert saved["day"] is None
        assert saved["month"] is None
        assert saved["second"] is None
    finally:
        client.delete(f"/api/jobs/{job_id}")


def test_interval_seconds_are_saved_and_returned(client: Any) -> None:
    job_id = f"test_interval_seconds_{uuid.uuid4().hex[:8]}"
    trigger = {"type": "interval", "minutes": 0, "seconds": 30, "timezone": "UTC"}
    try:
        assert client.post("/api/jobs", json=_payload(job_id, trigger)).status_code == 201
        saved = client.get(f"/api/jobs/{job_id}").json()["trigger"]
        assert saved["type"] == "interval"
        assert saved["seconds"] == 30
    finally:
        client.delete(f"/api/jobs/{job_id}")


def test_scheduler_trigger_uses_day_month_second() -> None:
    trigger = job_sync.build_trigger(
        "cron",
        {"second": "30", "minute": "15", "hour": "9", "day": "1", "month": "6", "day_of_week": "*", "timezone": "UTC"},
    )
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    fire_time = trigger.get_next_fire_time(None, now)
    assert fire_time is not None
    assert (fire_time.month, fire_time.day, fire_time.hour, fire_time.minute, fire_time.second) == (6, 1, 9, 15, 30)


def test_scheduler_trigger_runs_at_second_zero_when_second_is_empty() -> None:
    """画面の「秒を空欄にすると 0 秒に実行します」という説明が、スケジューラの挙動と一致する。"""
    trigger = job_sync.build_trigger("cron", {"minute": "*/5", "hour": "*", "day_of_week": "*", "timezone": "UTC"})
    fire_time = trigger.get_next_fire_time(None, datetime(2030, 1, 1, 0, 0, 1, tzinfo=timezone.utc))
    assert fire_time is not None
    assert (fire_time.minute, fire_time.second) == (5, 0)


def test_scheduler_trigger_uses_interval_seconds() -> None:
    trigger = job_sync.build_trigger("interval", {"minutes": 0, "seconds": 30, "timezone": "UTC"})
    assert isinstance(trigger, IntervalTrigger)
    assert trigger.interval == timedelta(seconds=30)
