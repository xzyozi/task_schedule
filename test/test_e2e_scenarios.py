"""画面の操作と API の結果を確かめる E2E テスト（Playwright）。

既存の test_e2e_webgui.py は、画面が開いて要素が見えることだけを確かめる。
このファイルは、ボタンを押したあとの画面の表示と、API の状態の両方を確かめる。
ライブサーバーのデータベースはテストごとに作り直さないため、ジョブの ID は毎回違う値にして、
作ったジョブは最後に必ず削除する。
"""

from typing import Any, Dict, List
import uuid

import pytest

from modules.scheduler import job_sync, models, scheduler_instance

# playwright が入っていない環境（ローカルの開発環境など）では、このファイルのテストを飛ばす
expect = pytest.importorskip("playwright.sync_api").expect

JOB_ROW = "#jobs-list-body tr"
DASHBOARD_ROW = "#job-list-body tr"


def _new_id(prefix: str = "e2e") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _create_job(page: Any, base: str, job_id: str) -> None:
    payload = {
        "id": job_id,
        "name": job_id,
        "trigger": {"type": "interval", "hours": 1},
        "task_parameters": {"task_type": "shell", "command": "echo e2e"},
    }
    response = page.request.post(f"{base}/api/jobs", data=payload)
    assert response.status == 201, response.text()


def _get_job(page: Any, base: str, job_id: str) -> Dict[str, Any]:
    response = page.request.get(f"{base}/api/jobs/{job_id}")
    assert response.ok, response.text()
    job: Dict[str, Any] = response.json()
    return job


def _cleanup_jobs(page: Any, base: str, job_ids: List[str]) -> None:
    for job_id in job_ids:
        page.request.delete(f"{base}/api/jobs/{job_id}")
        # API で削除できないジョブ（システムジョブ）や、途中で失敗したジョブも、スケジューラから外す
        job_sync.remove_job(scheduler_instance.get_scheduler(), job_id)


@pytest.mark.playwright
def test_e2e_jobs_bulk_pause_resume_and_delete(page: Any, live_server: str) -> None:
    """複数のジョブを選んで、一括で一時停止・再開・削除できる（Issue #44）。"""
    job_ids = [_new_id(), _new_id()]
    page.on("dialog", lambda dialog: dialog.accept())
    try:
        for job_id in job_ids:
            _create_job(page, live_server, job_id)
        page.goto(f"{live_server}/jobs")
        rows = [page.locator(JOB_ROW, has_text=job_id) for job_id in job_ids]
        for row in rows:
            expect(row).to_have_count(1)

        bulk_actions = page.locator("#bulk-actions-group")
        expect(bulk_actions).to_be_hidden()

        for job_id in job_ids:
            page.check(f'.job-checkbox[data-job-id="{job_id}"]')
        expect(bulk_actions).to_be_visible()

        page.click("#bulk-pause-btn")
        for row in rows:
            expect(row).to_contain_text("一時停止")
        for job_id in job_ids:
            assert _get_job(page, live_server, job_id)["is_paused"] is True
        # 一覧を描き直すと、選択は解除されて、ボタンも隠れる
        expect(bulk_actions).to_be_hidden()

        for job_id in job_ids:
            page.check(f'.job-checkbox[data-job-id="{job_id}"]')
        page.click("#bulk-resume-btn")
        for row in rows:
            expect(row).to_contain_text("有効")
        for job_id in job_ids:
            assert _get_job(page, live_server, job_id)["is_paused"] is False

        for job_id in job_ids:
            page.check(f'.job-checkbox[data-job-id="{job_id}"]')
        page.click("#bulk-delete-btn")
        for row in rows:
            expect(row).to_have_count(0)
        for job_id in job_ids:
            assert page.request.get(f"{live_server}/api/jobs/{job_id}").status == 404
    finally:
        _cleanup_jobs(page, live_server, job_ids)


@pytest.mark.playwright
def test_e2e_jobs_search_limits_the_rows_and_the_bulk_target(page: Any, live_server: str) -> None:
    """検索で絞り込んだ行だけが表示され、全選択と一括操作の対象も、その行だけになる。"""
    keep_id, other_id = _new_id("e2e_keep"), _new_id("e2e_other")
    try:
        _create_job(page, live_server, keep_id)
        _create_job(page, live_server, other_id)
        page.goto(f"{live_server}/jobs")
        keep_row = page.locator(JOB_ROW, has_text=keep_id)
        other_row = page.locator(JOB_ROW, has_text=other_id)
        expect(keep_row).to_be_visible()
        expect(other_row).to_be_visible()

        page.fill("#job-search-input", "e2e_keep")
        expect(keep_row).to_be_visible()
        expect(other_row).to_be_hidden()

        page.check("#select-all-jobs")
        page.click("#bulk-pause-btn")
        expect(keep_row).to_contain_text("一時停止")

        assert _get_job(page, live_server, keep_id)["is_paused"] is True
        # 検索で隠れていたジョブは、一括操作の対象にならない
        assert _get_job(page, live_server, other_id)["is_paused"] is False
    finally:
        _cleanup_jobs(page, live_server, [keep_id, other_id])


@pytest.mark.playwright
def test_e2e_dashboard_pause_and_resume_buttons(page: Any, live_server: str) -> None:
    """ダッシュボードの一時停止/再開ボタンが、正しい API を呼んで、表示が変わる（Issue #43）。"""
    job_id = _new_id()
    try:
        _create_job(page, live_server, job_id)
        page.goto(live_server)
        row = page.locator(DASHBOARD_ROW, has_text=job_id)
        expect(row).to_have_count(1)

        with page.expect_response(lambda r: r.url.endswith(f"/api/scheduler/jobs/{job_id}/pause")) as pause:
            row.locator(".btn-pause").click()
        assert pause.value.status == 200
        expect(row).to_contain_text("一時停止")
        assert _get_job(page, live_server, job_id)["is_paused"] is True

        with page.expect_response(lambda r: r.url.endswith(f"/api/scheduler/jobs/{job_id}/resume")) as resume:
            row.locator(".btn-resume").click()
        assert resume.value.status == 200
        expect(row).to_contain_text("有効")
        assert _get_job(page, live_server, job_id)["is_paused"] is False
    finally:
        _cleanup_jobs(page, live_server, [job_id])


@pytest.mark.playwright
def test_e2e_system_job_can_only_be_paused(page: Any, live_server: str, live_server_db: Any) -> None:
    """システムジョブは、編集と削除のボタンが押せず、一時停止だけできる（TSK-ADR-001 2.3 節）。"""
    job_id = _new_id("e2e_system")
    live_server_db.add(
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
    live_server_db.commit()
    try:
        page.goto(f"{live_server}/jobs")
        row = page.locator(JOB_ROW, has_text=job_id)
        expect(row).to_have_count(1)
        expect(row).to_contain_text("System")
        expect(row.locator(".btn-edit")).to_be_disabled()
        expect(row.locator(".btn-delete")).to_be_disabled()

        assert page.request.delete(f"{live_server}/api/jobs/{job_id}").status == 403

        page.goto(live_server)
        dashboard_row = page.locator(DASHBOARD_ROW, has_text=job_id)
        dashboard_row.locator(".btn-pause").click()
        expect(dashboard_row).to_contain_text("一時停止")
        assert _get_job(page, live_server, job_id)["is_paused"] is True
    finally:
        job = live_server_db.get(models.JobDefinition, job_id)
        if job is not None:
            live_server_db.delete(job)
            live_server_db.commit()
        _cleanup_jobs(page, live_server, [job_id])


@pytest.mark.playwright
def test_e2e_create_a_shell_job_from_the_form(page: Any, live_server: str) -> None:
    """フォームからシェルジョブを作ると、一覧に出て、入力したトリガーとタイムゾーンで保存される。"""
    name = _new_id("e2e_form")
    try:
        page.goto(f"{live_server}/jobs")
        expect(page.locator('#task-select option[value="shell"]')).to_have_count(1)
        page.select_option("#task-select", "shell")
        page.fill("#job-name", name)
        page.fill("#param-command", "echo from the form")
        page.select_option("#trigger-type", "interval")
        page.fill("#interval-minutes", "10")
        page.fill("#trigger-timezone", "Asia/Tokyo")
        page.click('#job-form button[type="submit"]')

        row = page.locator(JOB_ROW, has_text=name)
        expect(row).to_have_count(1)
        expect(row).to_contain_text("Asia/Tokyo")

        job = _get_job(page, live_server, name)
        assert job["trigger"]["timezone"] == "Asia/Tokyo"
        assert job["trigger"]["minutes"] == 10
        assert job["task_parameters"]["command"] == "echo from the form"
    finally:
        _cleanup_jobs(page, live_server, [name])


@pytest.mark.playwright
def test_e2e_workflow_detail_shows_the_steps(page: Any, live_server: str) -> None:
    """ワークフロー詳細に、各ステップの種類と実行内容が表示される。"""
    payload = {
        "name": _new_id("e2e_workflow"),
        "timezone": "Asia/Tokyo",
        "steps": [
            {"name": "build", "step_order": 1, "task_parameters": {"task_type": "shell", "command": "echo build"}},
        ],
    }
    response = page.request.post(f"{live_server}/api/workflows", data=payload)
    assert response.status == 201, response.text()
    workflow_id = response.json()["id"]
    try:
        page.goto(f"{live_server}/workflows/{workflow_id}")
        row = page.locator("#workflow-steps-body tr")
        expect(row).to_have_count(1)
        expect(row).to_contain_text("build")
        expect(row).to_contain_text("shell")
        expect(row).to_contain_text("echo build")
        expect(page.locator("#workflow-timezone")).to_have_text("Asia/Tokyo")
    finally:
        page.request.delete(f"{live_server}/api/workflows/{workflow_id}")


@pytest.mark.playwright
def test_e2e_workflow_form_defaults_to_the_browser_timezone(page: Any, live_server: str) -> None:
    """新規ワークフローのフォームには、ブラウザのタイムゾーンが初期値として入る。"""
    page.goto(f"{live_server}/workflows")
    browser_timezone = page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")

    expect(page.locator("#workflow-timezone")).to_have_value(browser_timezone)


@pytest.mark.playwright
@pytest.mark.parametrize("path", ["/", "/jobs", "/workflows", "/logs", "/settings"])
def test_e2e_page_has_no_uncaught_javascript_errors(page: Any, live_server: str, path: str) -> None:
    """どの画面も、読み込み中に JavaScript の未処理の例外が起きない。"""
    errors: List[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    page.goto(f"{live_server}{path}")
    page.wait_for_load_state("networkidle")

    assert errors == []
