"""一括操作の API のテスト。

/scheduler/jobs/bulk/pause が、/scheduler/jobs/{job_id}/pause より後に登録されていると、
「job_id が bulk の 1 件の操作」として扱われて 404 になる。この取り違えを防ぐ。
"""

from typing import Any, Generator, List
import uuid

import pytest

from modules.scheduler import job_sync, scheduler_instance
from modules.scheduler.routers import scheduler as scheduler_router


def _create_job(client: Any, job_id: str) -> None:
    payload = {
        "id": job_id,
        "name": job_id,
        "trigger": {"type": "interval", "hours": 1},
        "task_parameters": {"task_type": "shell", "command": "echo test"},
    }
    assert client.post("/api/jobs", json=payload).status_code == 201


@pytest.fixture
def job_ids(client: Any) -> Generator[List[str], None, None]:
    ids = [f"test_bulk_{uuid.uuid4().hex[:8]}" for _ in range(2)]
    for job_id in ids:
        _create_job(client, job_id)
    yield ids
    for job_id in ids:
        job_sync.remove_job(scheduler_instance.get_scheduler(), job_id)


def _is_paused(client: Any, job_id: str) -> bool:
    return bool(client.get(f"/api/jobs/{job_id}").json()["is_paused"])


def test_bulk_routes_are_registered_before_the_job_id_routes() -> None:
    paths = [route.path for route in scheduler_router.router.routes if hasattr(route, "path")]
    for action in ("pause", "resume"):
        bulk = paths.index(f"/scheduler/jobs/bulk/{action}")
        single = paths.index(f"/scheduler/jobs/{{job_id}}/{action}")
        assert bulk < single, f"/scheduler/jobs/bulk/{action} must be registered before the {{job_id}} route"


def test_bulk_pause_and_resume(client: Any, job_ids: List[str]) -> None:
    response = client.post("/api/scheduler/jobs/bulk/pause", json={"job_ids": job_ids})
    assert response.status_code == 200
    assert response.json() == {"message": "All selected jobs paused successfully."}
    assert all(_is_paused(client, job_id) for job_id in job_ids)

    response = client.post("/api/scheduler/jobs/bulk/resume", json={"job_ids": job_ids})
    assert response.status_code == 200
    assert response.json() == {"message": "All selected jobs resumed successfully."}
    assert not any(_is_paused(client, job_id) for job_id in job_ids)


def test_bulk_pause_reports_jobs_that_do_not_exist(client: Any, job_ids: List[str]) -> None:
    response = client.post("/api/scheduler/jobs/bulk/pause", json={"job_ids": [job_ids[0], "no_such_job"]})

    assert response.status_code == 200
    body = response.json()
    assert body["message"] == "Partial success"
    assert body["paused"] == [job_ids[0]]
    assert list(body["failed"]) == ["no_such_job"]
    assert _is_paused(client, job_ids[0]) is True
    assert _is_paused(client, job_ids[1]) is False


def test_bulk_actions_reject_an_empty_list(client: Any) -> None:
    for action in ("pause", "resume"):
        response = client.post(f"/api/scheduler/jobs/bulk/{action}", json={"job_ids": []})
        assert response.status_code == 400
        assert response.json() == {"detail": "No job IDs provided"}


def test_single_pause_still_works_for_a_job_id_in_the_path(client: Any, job_ids: List[str]) -> None:
    assert client.post(f"/api/scheduler/jobs/{job_ids[0]}/pause").status_code == 200
    assert _is_paused(client, job_ids[0]) is True
    assert client.post("/api/scheduler/jobs/no_such_job/pause").status_code == 404
