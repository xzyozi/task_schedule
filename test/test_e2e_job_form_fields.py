"""ジョブのフォームの入力欄（Cron の日・月・秒、Interval の秒、メール本文、シェルの説明）の E2E テスト（Issue #74）。

test_e2e_scenarios.py と同じ書き方で、フォームの操作のあとに、API の保存内容と、一覧・詳細画面の表示を確かめる。
作ったジョブは最後に必ず削除する。
"""

from typing import Any, Dict, List
import uuid

import pytest

from modules.scheduler import job_sync, scheduler_instance

# playwright が入っていない環境（ローカルの開発環境など）では、このファイルのテストを飛ばす
expect = pytest.importorskip("playwright.sync_api").expect

JOB_ROW = "#jobs-list-body tr"


def _new_id(prefix: str = "e2e_fields") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _get_job(page: Any, base: str, job_id: str) -> Dict[str, Any]:
    response = page.request.get(f"{base}/api/jobs/{job_id}")
    assert response.ok, response.text()
    job: Dict[str, Any] = response.json()
    return job


def _cleanup_jobs(page: Any, base: str, job_ids: List[str]) -> None:
    for job_id in job_ids:
        page.request.delete(f"{base}/api/jobs/{job_id}")
        job_sync.remove_job(scheduler_instance.get_scheduler(), job_id)


@pytest.mark.playwright
def test_e2e_cron_day_month_second_are_saved_and_shown_on_the_detail_page(page: Any, live_server: str) -> None:
    """Cron の秒・日・月を入力して保存すると、API に保存され、一覧と詳細画面に表示される。"""
    name = _new_id()
    try:
        page.goto(f"{live_server}/jobs")
        expect(page.locator('#task-select option[value="shell"]')).to_have_count(1)
        page.select_option("#task-select", "shell")
        page.fill("#job-name", name)
        page.fill("#param-command", "echo cron fields")
        page.select_option("#trigger-type", "cron")
        page.fill("#cron-second", "30")
        page.fill("#cron-minute", "15")
        page.fill("#cron-hour", "9")
        page.fill("#cron-day", "1")
        page.fill("#cron-month", "6")
        page.fill("#trigger-timezone", "Asia/Tokyo")
        page.click('#job-form button[type="submit"]')

        row = page.locator(JOB_ROW, has_text=name)
        expect(row).to_have_count(1)
        expect(row).to_contain_text("Cron: 30 15 9 1 6 *")

        trigger = _get_job(page, live_server, name)["trigger"]
        assert trigger["type"] == "cron"
        assert (trigger["second"], trigger["minute"], trigger["hour"]) == ("30", "15", "9")
        assert (trigger["day"], trigger["month"], trigger["day_of_week"]) == ("1", "6", "*")

        page.goto(f"{live_server}/jobs/{name}")
        expect(page.locator("#cron-second")).to_have_value("30")
        expect(page.locator("#cron-minute")).to_have_value("15")
        expect(page.locator("#cron-hour")).to_have_value("9")
        expect(page.locator("#cron-day")).to_have_value("1")
        expect(page.locator("#cron-month")).to_have_value("6")
    finally:
        _cleanup_jobs(page, live_server, [name])


@pytest.mark.playwright
def test_e2e_cron_with_empty_new_fields_keeps_the_existing_behavior(page: Any, live_server: str) -> None:
    """日・月は既定の「*」、秒は空欄のまま保存すると、秒・日・月は API に送られず、これまでのジョブと同じ内容になる。"""
    name = _new_id()
    try:
        page.goto(f"{live_server}/jobs")
        expect(page.locator('#task-select option[value="shell"]')).to_have_count(1)
        page.select_option("#task-select", "shell")
        page.fill("#job-name", name)
        page.fill("#param-command", "echo defaults")
        page.fill("#cron-minute", "5")
        page.fill("#cron-hour", "*")
        page.click('#job-form button[type="submit"]')

        row = page.locator(JOB_ROW, has_text=name)
        expect(row).to_have_count(1)

        trigger = _get_job(page, live_server, name)["trigger"]
        assert trigger["minute"] == "5"
        # 日・月の既定値「*」と、空欄の秒は送らず、スケジューラの既定に任せる
        assert trigger["day"] is None
        assert trigger["month"] is None
        assert trigger["second"] is None
    finally:
        _cleanup_jobs(page, live_server, [name])


@pytest.mark.playwright
def test_e2e_interval_seconds_are_saved_and_shown_on_the_detail_page(page: Any, live_server: str) -> None:
    """Interval の秒を入力して保存すると、API に保存され、一覧と詳細画面に表示される。"""
    name = _new_id()
    try:
        page.goto(f"{live_server}/jobs")
        expect(page.locator('#task-select option[value="shell"]')).to_have_count(1)
        page.select_option("#task-select", "shell")
        page.fill("#job-name", name)
        page.fill("#param-command", "echo interval seconds")
        page.select_option("#trigger-type", "interval")
        page.fill("#interval-minutes", "0")
        page.fill("#interval-seconds", "45")
        page.click('#job-form button[type="submit"]')

        row = page.locator(JOB_ROW, has_text=name)
        expect(row).to_have_count(1)
        expect(row).to_contain_text("Interval: 45s")

        trigger = _get_job(page, live_server, name)["trigger"]
        assert trigger["type"] == "interval"
        assert trigger["seconds"] == 45
        assert trigger["minutes"] == 0

        page.goto(f"{live_server}/jobs/{name}")
        expect(page.locator("#interval-seconds")).to_have_value("45")
        expect(page.locator("#interval-minutes")).to_have_value("0")
    finally:
        _cleanup_jobs(page, live_server, [name])


@pytest.mark.playwright
def test_e2e_edit_form_loads_cron_second_day_and_month(page: Any, live_server: str) -> None:
    """編集フォームに、保存済みの Cron の秒・日・月が読み込まれる。"""
    name = _new_id()
    payload = {
        "id": name,
        "name": name,
        "trigger": {"type": "cron", "second": "10", "minute": "0", "hour": "12", "day": "15", "month": "3"},
        "task_parameters": {"task_type": "shell", "command": "echo edit"},
    }
    try:
        response = page.request.post(f"{live_server}/api/jobs", data=payload)
        assert response.status == 201, response.text()

        page.goto(f"{live_server}/jobs")
        page.locator(JOB_ROW, has_text=name).locator(".btn-edit").click()
        expect(page.locator("#cron-second")).to_have_value("10")
        expect(page.locator("#cron-day")).to_have_value("15")
        expect(page.locator("#cron-month")).to_have_value("3")
    finally:
        _cleanup_jobs(page, live_server, [name])


@pytest.mark.playwright
def test_e2e_email_body_is_a_textarea_and_keeps_line_breaks(page: Any, live_server: str) -> None:
    """メールの本文は複数行の入力欄で、改行を保ったまま保存される。"""
    name = _new_id()
    body = "1行目\n2行目\n\n4行目"
    try:
        page.goto(f"{live_server}/jobs")
        expect(page.locator('#task-select option[value="email"]')).to_have_count(1)
        page.select_option("#task-select", "email")
        assert page.eval_on_selector("#param-body", "el => el.tagName") == "TEXTAREA"

        page.fill("#job-name", name)
        page.fill("#param-to_email", "user@example.com")
        page.fill("#param-subject", "件名")
        page.fill("#param-body", body)
        page.click('#job-form button[type="submit"]')

        row = page.locator(JOB_ROW, has_text=name)
        expect(row).to_have_count(1)
        assert _get_job(page, live_server, name)["task_parameters"]["body"] == body
    finally:
        _cleanup_jobs(page, live_server, [name])


@pytest.mark.playwright
def test_e2e_workflow_email_step_body_is_a_textarea_and_keeps_line_breaks(page: Any, live_server: str) -> None:
    """ワークフローのメールのステップも、本文は複数行の入力欄で、改行を保ったまま保存される。"""
    name = _new_id("e2e_wf_fields")
    body = "1行目\n2行目"
    page.on("dialog", lambda dialog: dialog.accept())
    try:
        page.goto(f"{live_server}/workflows")
        page.click("#add-step-btn")
        expect(page.locator('.step-job-type option[value="email"]')).to_have_count(1)
        page.select_option(".step-job-type", "email")

        step = page.locator(".step-card")
        assert step.locator('[name="body"]').evaluate("el => el.tagName") == "TEXTAREA"
        # 本文以外の JSON 入力欄は、これまでどおり JSON として扱う
        assert step.locator('[name="template_context"]').get_attribute("data-json") == "true"

        page.fill("#workflow-name", name)
        page.fill("#workflow-timezone", "Asia/Tokyo")
        page.fill(".step-name", "send")
        step.locator('[name="to_email"]').fill("user@example.com")
        step.locator('[name="subject"]').fill("件名")
        step.locator('[name="body"]').fill(body)
        page.click('#workflow-form button[type="submit"]')

        expect(page.locator("#workflows-list-body tr", has_text=name)).to_have_count(1)
        workflows = page.request.get(f"{live_server}/api/workflows").json()
        saved = next(workflow for workflow in workflows if workflow["name"] == name)
        assert saved["steps"][0]["task_parameters"]["body"] == body
    finally:
        for workflow in page.request.get(f"{live_server}/api/workflows").json():
            if workflow["name"] == name:
                page.request.delete(f"{live_server}/api/workflows/{workflow['id']}")


@pytest.mark.playwright
def test_e2e_shell_form_explains_that_the_command_does_not_use_a_shell(page: Any, live_server: str) -> None:
    """シェルのジョブのフォームに、パイプやリダイレクトが使えない旨の説明が出る。メールでは出ない。"""
    page.goto(f"{live_server}/jobs")
    expect(page.locator('#task-select option[value="shell"]')).to_have_count(1)

    page.select_option("#task-select", "shell")
    note = page.locator("#shell-command-note")
    expect(note).to_be_visible()
    expect(note).to_contain_text("パイプ")
    expect(note).to_contain_text("リダイレクト")

    page.select_option("#task-select", "email")
    expect(page.locator("#shell-command-note")).to_have_count(0)
