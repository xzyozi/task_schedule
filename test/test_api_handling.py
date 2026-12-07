"""API エラーハンドリングおよび基本エンドポイントのテスト。"""

def test_read_root(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Task Scheduler Dashboard" in response.text


def test_read_job_not_found(client):
    response = client.get("/api/jobs/non_existent_job_id")
    assert response.status_code == 404
    assert response.json() == {"detail": "Job not found"}


def test_create_job_missing_data(client):
    response = client.post("/api/jobs", json={})
    assert response.status_code == 422


def test_bulk_delete_removes_jobs_from_scheduler(client):
    """一括削除したジョブがスケジューラからも外れることを確認する（Issue #24）。"""
    import uuid

    from modules.scheduler import scheduler_instance

    job_id = f"test_bulk_delete_{uuid.uuid4().hex[:8]}"
    payload = {
        "id": job_id,
        "name": job_id,
        "trigger": {"type": "interval", "hours": 1},
        "task_parameters": {"task_type": "shell", "command": "echo test"},
    }
    response = client.post("/api/jobs", json=payload)
    assert response.status_code == 201

    scheduler = scheduler_instance.get_scheduler()
    # テストの DB はインメモリに差し替えているため、スケジューラへの登録は直接行う
    scheduler.add_job(
        "modules.scheduler.job_executors:execute_shell_job",
        trigger="interval",
        hours=1,
        id=job_id,
        kwargs={"job_id": job_id, "task_params": payload["task_parameters"]},
        replace_existing=True,
    )
    try:
        assert scheduler.get_job(job_id) is not None

        response = client.post("/api/jobs/bulk/delete", json={"job_ids": [job_id]})
        assert response.status_code == 200
        assert response.json() == {"message": "Successfully deleted 1 jobs."}

        assert scheduler.get_job(job_id) is None
        assert client.get(f"/api/jobs/{job_id}").status_code == 404
    finally:
        if scheduler.get_job(job_id) is not None:
            scheduler.remove_job(job_id)


def test_bulk_delete_does_not_touch_unknown_scheduler_jobs(client):
    """DB に存在しない ID を指定しても、スケジューラ上の別のジョブは外さない。"""
    import uuid

    from modules.scheduler import scheduler_instance

    job_id = f"test_unknown_{uuid.uuid4().hex[:8]}"
    scheduler = scheduler_instance.get_scheduler()
    scheduler.add_job(
        "modules.scheduler.job_executors:execute_shell_job",
        trigger="interval",
        hours=1,
        id=job_id,
        kwargs={"job_id": job_id, "task_params": {"task_type": "shell", "command": "echo test"}},
        replace_existing=True,
    )
    try:
        response = client.post("/api/jobs/bulk/delete", json={"job_ids": [job_id]})
        assert response.status_code == 200
        assert response.json() == {"message": "Successfully deleted 0 jobs."}
        assert scheduler.get_job(job_id) is not None
    finally:
        if scheduler.get_job(job_id) is not None:
            scheduler.remove_job(job_id)


def test_create_job_rejects_zero_interval(client):
    """間隔が 0 の interval ジョブは登録できない。"""
    payload = {
        "name": "zero_interval",
        "trigger": {"type": "interval", "weeks": 0, "days": 0, "hours": 0, "minutes": 0},
        "task_parameters": {"task_type": "shell", "command": "echo test"},
    }
    response = client.post("/api/jobs", json=payload)
    assert response.status_code == 422


# --- TSK-ADR-001: システムジョブ、一時停止、タイムゾーン ---


def _create_user_job(client, job_id, **trigger):
    payload = {
        "id": job_id,
        "name": job_id,
        "trigger": {"type": "interval", "hours": 1, **trigger},
        "task_parameters": {"task_type": "shell", "command": "echo test"},
    }
    return client.post("/api/jobs", json=payload)


def _cleanup_scheduler(job_id):
    from modules.scheduler import job_sync, scheduler_instance

    job_sync.remove_job(scheduler_instance.get_scheduler(), job_id)


def test_system_job_cannot_be_edited_or_deleted(client, db_session):
    import uuid

    from modules.scheduler import models

    job_id = f"test_system_{uuid.uuid4().hex[:8]}"
    db_session.add(
        models.JobDefinition(
            id=job_id,
            name=job_id,
            source="system",
            is_enabled=True,
            is_paused=False,
            task_type="shell",
            task_parameters={"command": "echo system"},
            trigger_type="interval",
            trigger_config={"hours": 1, "timezone": "UTC"},
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
    )
    db_session.commit()
    try:
        assert client.put(f"/api/jobs/{job_id}", json={"name": "renamed"}).status_code == 403
        assert client.delete(f"/api/jobs/{job_id}").status_code == 403

        response = client.post("/api/jobs/bulk/delete", json={"job_ids": [job_id]})
        assert response.json() == {"message": "Successfully deleted 0 jobs."}

        detail = client.get(f"/api/jobs/{job_id}").json()
        assert detail["source"] == "system"
        assert detail["name"] == job_id
    finally:
        _cleanup_scheduler(job_id)


def test_system_job_can_be_paused_and_resumed(client, db_session):
    import uuid

    from modules.scheduler import models

    job_id = f"test_system_pause_{uuid.uuid4().hex[:8]}"
    db_session.add(
        models.JobDefinition(
            id=job_id,
            name=job_id,
            source="system",
            is_enabled=True,
            is_paused=False,
            task_type="shell",
            task_parameters={"command": "echo system"},
            trigger_type="interval",
            trigger_config={"hours": 1, "timezone": "UTC"},
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
    )
    db_session.commit()
    try:
        assert client.post(f"/api/scheduler/jobs/{job_id}/pause").status_code == 200
        assert client.get(f"/api/jobs/{job_id}").json()["is_paused"] is True

        assert client.post(f"/api/scheduler/jobs/{job_id}/resume").status_code == 200
        assert client.get(f"/api/jobs/{job_id}").json()["is_paused"] is False
    finally:
        _cleanup_scheduler(job_id)


def test_pause_is_recorded_and_kept_after_editing_another_job(client):
    import uuid

    from modules.scheduler import scheduler_instance

    paused_id = f"test_paused_{uuid.uuid4().hex[:8]}"
    other_id = f"test_other_{uuid.uuid4().hex[:8]}"
    try:
        assert _create_user_job(client, paused_id).status_code == 201
        assert _create_user_job(client, other_id).status_code == 201

        assert client.post(f"/api/scheduler/jobs/{paused_id}/pause").status_code == 200
        assert client.put(f"/api/jobs/{other_id}", json={"description": "edited"}).status_code == 200

        assert client.get(f"/api/jobs/{paused_id}").json()["is_paused"] is True
        assert scheduler_instance.get_scheduler().get_job(paused_id).next_run_time is None
    finally:
        _cleanup_scheduler(paused_id)
        _cleanup_scheduler(other_id)


def test_pause_until_schedules_auto_resume(client):
    from datetime import datetime, timedelta, timezone
    import uuid

    from modules.scheduler import job_sync, scheduler_instance

    job_id = f"test_until_{uuid.uuid4().hex[:8]}"
    until = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    try:
        assert _create_user_job(client, job_id).status_code == 201

        response = client.post(f"/api/scheduler/jobs/{job_id}/pause", params={"until": until})
        assert response.status_code == 200

        detail = client.get(f"/api/jobs/{job_id}").json()
        assert detail["is_paused"] is True
        assert detail["paused_until"] is not None
        assert scheduler_instance.get_scheduler().get_job(job_sync.resume_job_id(job_id)) is not None
    finally:
        _cleanup_scheduler(job_id)


def test_pause_rejects_past_until(client):
    from datetime import datetime, timedelta, timezone
    import uuid

    job_id = f"test_past_until_{uuid.uuid4().hex[:8]}"
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    try:
        assert _create_user_job(client, job_id).status_code == 201

        response = client.post(f"/api/scheduler/jobs/{job_id}/pause", params={"until": past})
        assert response.status_code == 400
        assert client.get(f"/api/jobs/{job_id}").json()["is_paused"] is False
    finally:
        _cleanup_scheduler(job_id)


def test_create_job_fills_default_timezone(client):
    import uuid

    from modules.scheduler import scheduler_instance

    job_id = f"test_tz_default_{uuid.uuid4().hex[:8]}"
    try:
        response = _create_user_job(client, job_id)
        assert response.status_code == 201
        assert response.json()["trigger"]["timezone"] == scheduler_instance.get_default_timezone()
    finally:
        _cleanup_scheduler(job_id)


def test_create_job_keeps_explicit_timezone(client):
    import uuid

    job_id = f"test_tz_explicit_{uuid.uuid4().hex[:8]}"
    try:
        response = _create_user_job(client, job_id, timezone="Asia/Tokyo")
        assert response.status_code == 201
        assert response.json()["trigger"]["timezone"] == "Asia/Tokyo"
    finally:
        _cleanup_scheduler(job_id)


def test_create_job_rejects_unknown_timezone(client):
    response = _create_user_job(client, "test_tz_invalid", timezone="Mars/Olympus")
    assert response.status_code == 422
