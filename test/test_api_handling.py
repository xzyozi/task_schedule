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

    scheduler = scheduler_instance.scheduler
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
    scheduler = scheduler_instance.scheduler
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
