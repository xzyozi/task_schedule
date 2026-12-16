"""ジョブとワークフローを、登録から実行、結果の確認まで通して確かめる E2E テスト（Playwright、Issue #75）。

既存の E2E は、画面の表示と、ボタンを押したあとの API の状態を確かめる。
このファイルは、画面から登録したジョブとワークフローを実際にスケジューラで実行して、
実行履歴・ログ画面・ワークフロー詳細に、結果と標準出力/標準エラー出力が表示されることを確かめる。

ライブサーバーの実行環境について:
- conftest の live_server は、API が使うデータベースだけをメモリ上のものに差し替える。
  ジョブの実行記録は、スケジューラのスレッドが別のセッション（core.database）で書くため、
  そのままでは API から実行記録を読めない。そこでこのファイルでは、API と実行側の両方を同じ
  一時ファイルの SQLite に向ける（exec_db）。終了時に、元の状態へ戻す。
- 実行の完了は、API の状態を繰り返し読んで待つ。固定の待ち時間は使わない。
- 実行するコマンドは sys.executable の python だけにして、OS に依存しないようにする。
- 失敗の通知メールが、ローカルの通知設定によって実際に送られないようにする。
ジョブとワークフローの名前はテストごとに違う値にして、作ったものは最後に必ず削除する。
"""

from datetime import timedelta
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Callable, Dict, Generator, List, Tuple
import uuid

import pytest
from apscheduler.executors.pool import ThreadPoolExecutor
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from core import database
from core.database import Base, get_db
from main import app
from modules.scheduler import job_executors, job_sync, scheduler_instance

# playwright が入っていない環境（ローカルの開発環境など）では、このファイルのテストを飛ばす
expect = pytest.importorskip("playwright.sync_api").expect

JOB_ROW = "#jobs-list-body tr"
HISTORY_ROW = "#execution-history-body tr"
LOG_ROW = "#log-list-body tr"
WORKFLOW_ROW = "#workflows-list-body tr"
WORKFLOW_RUN_ROW = "#workflow-runs-body tr"
PYTHON_ECHO_TASK = "python:modules.scheduler.tasks.sample_tasks:echo"

# スケジューラのスレッドでの実行（サブプロセスの起動を含む）を待つ上限。CI の遅さを見込んで長めにする
RUN_TIMEOUT_SECONDS = 60.0


# --- fixtures ---


def _renew_scheduler_executor() -> None:
    """
    スケジューラの実行用スレッドプールを、新しいものに入れ替える。

    スケジューラはプロセス内で 1 つを共有している。先に動いた別のテスト（TestClient のライフスパンなど）が
    スケジューラを停止すると、その実行用スレッドプールも閉じる。あとから同じスケジューラを開始し直しても、
    閉じたプールは作り直されないため、ジョブを実行しようとしても
    "cannot schedule new futures after shutdown" で失敗し、履歴が残らない。
    このファイルだけを動かすと起きず、他のテストと一緒に動かしたときだけ起きる。
    """
    scheduler = scheduler_instance.get_scheduler()
    scheduler.remove_executor("default")
    scheduler.add_executor(ThreadPoolExecutor(20), "default")


@pytest.fixture(scope="module")
def exec_db(live_server: str) -> Generator[sessionmaker, None, None]:
    """API と、スケジューラが実行するジョブの両方が使う、一時ファイルの SQLite。"""
    # StaticPool のメモリ DB は 1 本の接続を複数のスレッドで共有するため、API の読み取りの終了処理が、
    # 実行側の書き込み途中のトランザクションを巻き戻すことがある。接続を分けられるファイルの DB にする。
    temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    engine = create_engine(
        f"sqlite:///{Path(temp_dir.name) / 'e2e_lifecycle.sqlite'}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    previous_override = app.dependency_overrides.get(get_db)
    previous_engine, previous_session_local = database.engine, database.SessionLocal
    previous_notification_settings = job_executors.get_notification_settings

    app.dependency_overrides[get_db] = override_get_db
    database.engine, database.SessionLocal = engine, session_factory
    job_executors.get_notification_settings = lambda: {"email_recipients": "", "webhook_url": ""}
    _renew_scheduler_executor()
    try:
        yield session_factory
    finally:
        job_executors.get_notification_settings = previous_notification_settings
        database.engine, database.SessionLocal = previous_engine, previous_session_local
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()
        temp_dir.cleanup()


@pytest.fixture
def server(live_server: str, exec_db: sessionmaker) -> str:
    """実行記録を API から読めるライブサーバーの URL。"""
    return live_server


# --- helpers ---


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _python_command(code: str) -> str:
    """OS を問わず動く、sys.executable で python のコードを実行するシェルコマンド。code に二重引用符は使えない。"""
    return f'"{sys.executable}" -c "{code}"'


def _print_command(text: str) -> str:
    return _python_command(f"print('{text}')")


def _fail_command(stderr_text: str, exit_code: int) -> str:
    return _python_command(f"import sys; sys.stderr.write('{stderr_text}'); sys.exit({exit_code})")


def _wait_until(page: Any, predicate: Callable[[], Any], what: str, timeout: float = RUN_TIMEOUT_SECONDS) -> Any:
    """predicate が真になる値を返すまで、短い間隔で繰り返し確かめる。上限を過ぎたら失敗にする。"""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(f"Timed out waiting for {what}.")
        page.wait_for_timeout(100)


def _collect_dialogs(page: Any) -> List[str]:
    """alert と confirm のメッセージを集めて、すべて承認する。集めたメッセージのリストを返す。"""
    messages: List[str] = []

    def on_dialog(dialog: Any) -> None:
        messages.append(dialog.message)
        dialog.accept()

    page.on("dialog", on_dialog)
    return messages


def _wait_for_dialog(page: Any, messages: List[str], text: str) -> str:
    """text を含むダイアログが出るまで待ち、そのメッセージを返す。"""
    found: str = _wait_until(
        page, lambda: next((m for m in messages if text in m), None), f"a dialog containing {text!r}", timeout=15.0
    )
    return found


def _get_json(page: Any, url: str) -> Any:
    response = page.request.get(url)
    assert response.ok, f"{url}: {response.status} {response.text()}"
    return response.json()


def _cleanup_jobs(page: Any, base: str, job_ids: List[str]) -> None:
    for job_id in job_ids:
        page.request.delete(f"{base}/api/jobs/{job_id}")
        # API で削除できなかったジョブも、スケジューラから外す
        job_sync.remove_job(scheduler_instance.get_scheduler(), job_id)


def _cleanup_workflows(page: Any, base: str, names: List[str]) -> None:
    """
    名前でワークフローを削除する。

    実行履歴のあるワークフローは、現状の実装では削除できない（API が 500 を返す）ため、結果は確認しない。
    残ったものは、exec_db の一時データベースごと、このファイルのテストの終了時に消える。
    """
    for workflow in page.request.get(f"{base}/api/workflows").json():
        if workflow["name"] in names:
            page.request.delete(f"{base}/api/workflows/{workflow['id']}")


# --- job form helpers ---


def _open_new_job_form(page: Any, base: str, task: str) -> None:
    page.goto(f"{base}/jobs")
    expect(page.locator(f'#task-select option[value="{task}"]')).to_have_count(1)
    page.select_option("#task-select", task)


def _fill_interval(page: Any, hours: str, minutes: str) -> None:
    page.select_option("#trigger-type", "interval")
    page.fill("#interval-hours", hours)
    page.fill("#interval-minutes", minutes)


def _submit_job_form(page: Any) -> None:
    page.click('#job-form button[type="submit"]')


def _create_job_from_form(page: Any, base: str, name: str, task: str, params: Dict[str, str]) -> None:
    """フォームからジョブを作る。定周期の実行が試験中に起きないよう、1 時間ごとにする。"""
    _open_new_job_form(page, base, task)
    page.fill("#job-name", name)
    for key, value in params.items():
        page.fill(f"#param-{key}", value)
    _fill_interval(page, hours="1", minutes="0")
    _submit_job_form(page)
    expect(page.locator(JOB_ROW, has_text=name)).to_have_count(1)


def _create_job_by_api(page: Any, base: str, payload: Dict[str, Any]) -> None:
    response = page.request.post(f"{base}/api/jobs", data=payload)
    assert response.status == 201, response.text()


def _run_now_from_detail_page(page: Any, base: str, job_id: str) -> None:
    """ジョブ詳細画面の「今すぐ実行」を押す。呼び出し側で _collect_dialogs を済ませておくこと（確認ダイアログの承認）。"""
    page.goto(f"{base}/jobs/{job_id}")
    expect(page.locator("#job-id")).to_have_value(job_id)
    page.click("#run-job-now-btn")
    expect(page.locator(".toast")).to_contain_text("scheduled for immediate execution")


def _wait_for_finished_runs(page: Any, base: str, job_id: str, count: int = 1) -> List[Dict[str, Any]]:
    """実行が終わった履歴が count 件になるまで待つ。新しい順の履歴を返す。"""

    def finished_runs() -> Any:
        history = _get_json(page, f"{base}/api/jobs/{job_id}/history")
        finished = [entry for entry in history if entry["status"] != "RUNNING"]
        return finished if len(finished) >= count else None

    runs: List[Dict[str, Any]] = _wait_until(page, finished_runs, f"{count} finished run(s) of job '{job_id}'")
    return runs


def _open_log_of_first_history_row(page: Any, base: str, job_id: str) -> None:
    """ジョブ詳細を開き直して、いちばん新しい実行の「ログ表示」を開く。"""
    page.goto(f"{base}/jobs/{job_id}")
    row = page.locator(HISTORY_ROW).first
    expect(row).to_be_visible()
    row.locator(".btn-view-log").click()
    expect(page.locator("#log-display-section")).to_be_visible()


# --- scenario 1: register -> run -> result and log ---


@pytest.mark.playwright
def test_e2e_shell_job_registered_in_the_form_runs_and_shows_stdout(page: Any, server: str) -> None:
    """画面から登録したシェルジョブを「今すぐ実行」すると、COMPLETED と標準出力が、詳細画面とログ画面に出る。"""
    job_id = _new_id("e2e_run_ok")
    token = f"stdout-{uuid.uuid4().hex[:8]}"
    _collect_dialogs(page)
    try:
        _create_job_from_form(page, server, job_id, "shell", {"command": _print_command(token)})
        assert _get_json(page, f"{server}/api/jobs/{job_id}/history") == []

        _run_now_from_detail_page(page, server, job_id)
        run = _wait_for_finished_runs(page, server, job_id)[0]
        assert run["status"] == "COMPLETED"
        assert run["exit_code"] == 0
        assert run["stdout"] == token
        assert run["stderr"] == ""

        _open_log_of_first_history_row(page, server, job_id)
        expect(page.locator(HISTORY_ROW)).to_have_count(1)
        expect(page.locator(HISTORY_ROW).first).to_contain_text("COMPLETED")
        expect(page.locator("#log-stdout")).to_have_text(token)
        expect(page.locator("#log-stderr")).to_have_text("")

        page.goto(f"{server}/logs")
        log_row = page.locator(LOG_ROW, has_text=job_id)
        expect(log_row).to_have_count(1)
        expect(log_row).to_contain_text("Completed")
        # 終了コードの列
        expect(log_row.locator("td").nth(5)).to_have_text("0")
    finally:
        _cleanup_jobs(page, server, [job_id])


@pytest.mark.playwright
def test_e2e_failing_shell_job_shows_failed_and_stderr(page: Any, server: str) -> None:
    """終了コードが 0 でないシェルジョブは、FAILED になり、終了コードと標準エラー出力が画面に出る。"""
    job_id = _new_id("e2e_run_ng")
    token = f"stderr-{uuid.uuid4().hex[:8]}"
    _collect_dialogs(page)
    try:
        _create_job_from_form(page, server, job_id, "shell", {"command": _fail_command(token, 3)})

        _run_now_from_detail_page(page, server, job_id)
        run = _wait_for_finished_runs(page, server, job_id)[0]
        assert run["status"] == "FAILED"
        assert run["exit_code"] == 3
        assert run["stdout"] == ""
        assert run["stderr"] == token

        _open_log_of_first_history_row(page, server, job_id)
        expect(page.locator(HISTORY_ROW).first).to_contain_text("FAILED")
        expect(page.locator("#log-stderr")).to_have_text(token)
        expect(page.locator("#log-stdout")).to_have_text("")

        page.goto(f"{server}/logs")
        log_row = page.locator(LOG_ROW, has_text=job_id)
        expect(log_row).to_have_count(1)
        expect(log_row).to_contain_text("Failed")
        expect(log_row.locator("td").nth(5)).to_have_text("3")
    finally:
        _cleanup_jobs(page, server, [job_id])


@pytest.mark.playwright
def test_e2e_python_job_registered_in_the_form_runs_and_shows_stdout(page: Any, server: str) -> None:
    """画面から登録した Python ジョブ（Simple Echo）を実行すると、COMPLETED と、タスクが出力した文字列が出る。"""
    job_id = _new_id("e2e_py_ok")
    message = f"hello-{uuid.uuid4().hex[:8]}"
    _collect_dialogs(page)
    try:
        _create_job_from_form(page, server, job_id, PYTHON_ECHO_TASK, {"message": message})
        task_parameters = _get_json(page, f"{server}/api/jobs/{job_id}")["task_parameters"]
        assert task_parameters["module"] == "modules.scheduler.tasks.sample_tasks"
        assert task_parameters["function"] == "echo"

        _run_now_from_detail_page(page, server, job_id)
        run = _wait_for_finished_runs(page, server, job_id)[0]
        assert run["status"] == "COMPLETED", run["stderr"]
        assert run["exit_code"] == 0
        assert f"Echo: {message}" in run["stdout"]

        _open_log_of_first_history_row(page, server, job_id)
        expect(page.locator(HISTORY_ROW).first).to_contain_text("COMPLETED")
        expect(page.locator("#log-stdout")).to_contain_text(f"Echo: {message}")

        page.goto(f"{server}/logs")
        expect(page.locator(LOG_ROW, has_text=job_id)).to_contain_text("Completed")
    finally:
        _cleanup_jobs(page, server, [job_id])


@pytest.mark.playwright
def test_e2e_failing_python_job_records_the_traceback(page: Any, server: str) -> None:
    """Python ジョブの実行が例外で失敗すると、FAILED になり、トレースバックが標準エラー出力に残る。"""
    job_id = _new_id("e2e_py_ng")
    _collect_dialogs(page)
    try:
        # echo は message だけを受け取る。存在しない引数を渡して、関数の呼び出しを失敗させる
        _create_job_by_api(
            page,
            server,
            {
                "id": job_id,
                "name": job_id,
                "trigger": {"type": "interval", "hours": 1},
                "task_parameters": {
                    "task_type": "python",
                    "module": "modules.scheduler.tasks.sample_tasks",
                    "function": "echo",
                    "unknown_argument": "x",
                },
            },
        )

        _run_now_from_detail_page(page, server, job_id)
        run = _wait_for_finished_runs(page, server, job_id)[0]
        assert run["status"] == "FAILED"
        assert run["exit_code"] == 1
        assert "unknown_argument" in run["stderr"]

        _open_log_of_first_history_row(page, server, job_id)
        expect(page.locator(HISTORY_ROW).first).to_contain_text("FAILED")
        expect(page.locator("#log-stderr")).to_contain_text("unknown_argument")

        page.goto(f"{server}/logs")
        expect(page.locator(LOG_ROW, has_text=job_id)).to_contain_text("Failed")
    finally:
        _cleanup_jobs(page, server, [job_id])


# --- scenario 2: edit -> reflected ---


def _create_job_and_run_it_once(page: Any, server: str, job_id: str, old_command: str) -> None:
    """フォームでジョブを作り、変更前の定義で 1 回実行して、実行が終わるまで待つ。"""
    _create_job_from_form(page, server, job_id, "shell", {"command": old_command})
    scheduled = scheduler_instance.get_scheduler().get_job(job_id)
    assert scheduled is not None
    assert scheduled.kwargs["task_params"]["command"] == old_command
    assert scheduled.trigger.interval == timedelta(hours=1)

    _run_now_from_detail_page(page, server, job_id)
    _wait_for_finished_runs(page, server, job_id, count=1)


def _assert_edit_is_reflected(page: Any, server: str, job_id: str, old_token: str, new_token: str) -> None:
    """コマンドを new_token の出力に、間隔を 30 分に変えたあと、その内容が使われ、古い定義が残っていないことを確かめる。"""
    new_command = _print_command(new_token)
    job = _get_json(page, f"{server}/api/jobs/{job_id}")
    assert job["description"] == "edited by e2e"
    assert job["task_parameters"]["command"] == new_command
    assert job["trigger"]["hours"] == 0
    assert job["trigger"]["minutes"] == 30

    # スケジューラ上の定義も、同じジョブ ID のまま新しい内容になっている
    scheduled = scheduler_instance.get_scheduler().get_job(job_id)
    assert scheduled is not None
    assert scheduled.kwargs["task_params"]["command"] == new_command
    assert scheduled.trigger.interval == timedelta(minutes=30)
    assert [j["id"] for j in _get_json(page, f"{server}/api/jobs") if j["id"] == job_id] == [job_id]

    # 変更後の定義で、もう 1 回実行する
    _run_now_from_detail_page(page, server, job_id)
    newest, oldest = _wait_for_finished_runs(page, server, job_id, count=2)[:2]
    assert newest["status"] == "COMPLETED"
    assert newest["stdout"] == new_token
    # 前の実行の記録は、そのときの出力のまま残る
    assert oldest["stdout"] == old_token

    page.reload()
    expect(page.locator("#job-task-parameters")).to_contain_text(new_token)
    expect(page.locator("#job-task-parameters")).not_to_contain_text(old_token)


@pytest.mark.playwright
def test_e2e_job_edited_through_the_api_runs_with_the_updated_definition(page: Any, server: str) -> None:
    """
    編集フォームが送る内容の更新（PUT）が、保存、スケジューラ上の定義、一覧の表示、次の実行に反映される。

    ジョブ一覧の編集フォームそのものは、下のテストで確かめる。
    """
    job_id = _new_id("e2e_edit_api")
    old_token = f"old-{uuid.uuid4().hex[:8]}"
    new_token = f"new-{uuid.uuid4().hex[:8]}"
    _collect_dialogs(page)
    try:
        _create_job_and_run_it_once(page, server, job_id, _print_command(old_token))

        response = page.request.put(
            f"{server}/api/jobs/{job_id}",
            data={
                "name": job_id,
                "description": "edited by e2e",
                "is_enabled": True,
                "trigger": {"type": "interval", "timezone": "Asia/Tokyo", "weeks": 0, "days": 0, "hours": 0, "minutes": 30},
                "task_parameters": {"task_type": "shell", "command": _print_command(new_token)},
            },
        )
        assert response.ok, response.text()

        page.goto(f"{server}/jobs")
        row = page.locator(JOB_ROW, has_text=job_id)
        expect(row).to_have_count(1)
        expect(row).to_contain_text("30m")
        expect(row).not_to_contain_text("1h")

        _assert_edit_is_reflected(page, server, job_id, old_token, new_token)
    finally:
        _cleanup_jobs(page, server, [job_id])


@pytest.mark.playwright
@pytest.mark.xfail(
    reason=(
        "ジョブ一覧の編集フォームに、保存済みのタスクの入力欄が出ない。"
        "GET /api/jobs の task_parameters に task_type が含まれないため、jobs.js が編集するタスクを判別できない"
        "（同じ原因で、一覧の「実行関数」は Unknown Task と表示される）。直ると、このテストは XPASS になる。"
    ),
    strict=False,
)
def test_e2e_job_edited_in_the_form_runs_with_the_updated_definition(page: Any, server: str) -> None:
    """編集フォームで変えたコマンドとトリガーが、保存、スケジューラ上の定義、次の実行に反映され、古い定義が残らない。"""
    job_id = _new_id("e2e_edit")
    old_token = f"old-{uuid.uuid4().hex[:8]}"
    new_token = f"new-{uuid.uuid4().hex[:8]}"
    old_command, new_command = _print_command(old_token), _print_command(new_token)
    _collect_dialogs(page)
    try:
        _create_job_and_run_it_once(page, server, job_id, old_command)

        # 編集フォームで、説明、コマンド、トリガーを変える
        page.goto(f"{server}/jobs")
        row = page.locator(JOB_ROW, has_text=job_id)
        expect(row).to_have_count(1)
        row.locator(".btn-edit").click()
        expect(page.locator("#job-form-title")).to_contain_text(job_id)
        expect(page.locator("#param-command")).to_have_value(old_command)
        page.fill("#job-description", "edited by e2e")
        page.fill("#param-command", new_command)
        _fill_interval(page, hours="0", minutes="30")
        _submit_job_form(page)
        expect(row).to_contain_text("30m")
        expect(row).not_to_contain_text("1h")

        _assert_edit_is_reflected(page, server, job_id, old_token, new_token)
    finally:
        _cleanup_jobs(page, server, [job_id])


# --- scenario 3: workflow ---


def _create_workflow_from_form(
    page: Any, base: str, messages: List[str], name: str, steps: List[Tuple[str, str, str]]
) -> int:
    """
    フォームからワークフローを作り、その ID を返す。steps は、(ステップ名、コマンド、失敗時の挙動) の並び。
    スケジュールは空にして、定周期の実行が起きないようにする。
    """
    # 一覧の取得は、タスク一覧を読み込んだ後に始まる。ステップの選択肢は、このタスク一覧から作られるため、
    # 一覧の取得の要求が出るのを待ってから、フォームを操作する
    with page.expect_request(lambda r: r.method == "GET" and r.url.endswith("/api/workflows")):
        page.goto(f"{base}/workflows")
    page.fill("#workflow-name", name)
    page.fill("#workflow-timezone", "Asia/Tokyo")
    for index, (step_name, command, on_failure) in enumerate(steps):
        page.click("#add-step-btn")
        card = page.locator(".step-card").nth(index)
        card.locator(".step-name").fill(step_name)
        card.locator(".step-job-type").select_option("shell")
        card.locator('[name="command"]').fill(command)
        card.locator(".step-on-failure").select_option(on_failure)
    page.click('#workflow-form button[type="submit"]')
    _wait_for_dialog(page, messages, "作成されました")

    workflows = _get_json(page, f"{base}/api/workflows")
    workflow_id = next(w["id"] for w in workflows if w["name"] == name)
    assert isinstance(workflow_id, int)
    return workflow_id


def _run_workflow_from_list(page: Any, base: str, messages: List[str], name: str) -> None:
    """ワークフロー一覧の「実行」から、確認のモーダルで実行する。"""
    page.goto(f"{base}/workflows")
    row = page.locator(WORKFLOW_ROW, has_text=name)
    expect(row).to_have_count(1)
    row.locator(".btn-run-workflow").click()
    page.click("#confirm-run-workflow-btn")
    _wait_for_dialog(page, messages, "実行キューに追加されました")


def _wait_for_workflow_run(page: Any, base: str, workflow_id: int) -> Dict[str, Any]:
    """ワークフローの実行が終わるまで待ち、その実行の情報を返す。"""

    def finished_run() -> Any:
        runs = _get_json(page, f"{base}/api/workflows/{workflow_id}")["runs"]
        return next((run for run in runs if run["status"] != "RUNNING"), None)

    run: Dict[str, Any] = _wait_until(page, finished_run, f"a finished run of workflow {workflow_id}")
    return run


def _step_logs_by_command(page: Any, base: str, run_id: int) -> Dict[str, Dict[str, Any]]:
    """ワークフローの実行で記録された各ステップのログを、実行したコマンドをキーにして返す。"""
    logs = _get_json(page, f"{base}/api/workflow-runs/{run_id}/logs")
    by_command = {log["command"]: log for log in logs}
    assert len(by_command) == len(logs), "each step must be logged once"
    return by_command


@pytest.mark.playwright
def test_e2e_workflow_runs_every_step_in_order(page: Any, server: str) -> None:
    """全ステップが成功するワークフローは COMPLETED になり、各ステップの出力が実行の詳細ログに順に出る。"""
    name = _new_id("e2e_wf_ok")
    first, second = f"first-{uuid.uuid4().hex[:6]}", f"second-{uuid.uuid4().hex[:6]}"
    messages = _collect_dialogs(page)
    try:
        workflow_id = _create_workflow_from_form(
            page,
            server,
            messages,
            name,
            [("one", _print_command(first), "stop"), ("two", _print_command(second), "stop")],
        )
        _run_workflow_from_list(page, server, messages, name)
        run = _wait_for_workflow_run(page, server, workflow_id)
        assert run["status"] == "COMPLETED"
        assert run["end_time"] is not None

        logs = _get_json(page, f"{server}/api/workflow-runs/{run['id']}/logs")
        assert [(log["status"], log["exit_code"], log["stdout"]) for log in logs] == [
            ("COMPLETED", 0, first),
            ("COMPLETED", 0, second),
        ]
        assert [log["job_id"] for log in logs] == [f"{name}_1_one", f"{name}_2_two"]
        assert all(log["workflow_run_id"] == run["id"] for log in logs)

        page.goto(f"{server}/workflows/{workflow_id}")
        run_row = page.locator(WORKFLOW_RUN_ROW)
        expect(run_row).to_have_count(1)
        expect(run_row).to_contain_text("COMPLETED")
        run_row.locator(".btn-view-run-logs").click()
        stdout = page.locator("#log-stdout")
        expect(stdout).to_contain_text(first)
        expect(stdout).to_contain_text(second)
        assert (stdout.text_content() or "").index(first) < (stdout.text_content() or "").index(second)
    finally:
        _cleanup_workflows(page, server, [name])


@pytest.mark.playwright
def test_e2e_workflow_stops_after_a_failed_step_when_on_failure_is_stop(page: Any, server: str) -> None:
    """on_failure が stop のステップが失敗すると、以降のステップは実行されず、ワークフローは FAILED になる。"""
    name = _new_id("e2e_wf_stop")
    ok, err, skipped = (f"{label}-{uuid.uuid4().hex[:6]}" for label in ("ok", "err", "skipped"))
    messages = _collect_dialogs(page)
    try:
        workflow_id = _create_workflow_from_form(
            page,
            server,
            messages,
            name,
            [
                ("ok", _print_command(ok), "stop"),
                ("bad", _fail_command(err, 4), "stop"),
                ("never", _print_command(skipped), "stop"),
            ],
        )
        _run_workflow_from_list(page, server, messages, name)
        run = _wait_for_workflow_run(page, server, workflow_id)
        assert run["status"] == "FAILED"

        logs = _step_logs_by_command(page, server, run["id"])
        assert set(logs) == {_print_command(ok), _fail_command(err, 4)}
        assert (logs[_print_command(ok)]["status"], logs[_print_command(ok)]["stdout"]) == ("COMPLETED", ok)
        failed = logs[_fail_command(err, 4)]
        assert (failed["status"], failed["exit_code"], failed["stderr"]) == ("FAILED", 4, err)

        page.goto(f"{server}/workflows/{workflow_id}")
        run_row = page.locator(WORKFLOW_RUN_ROW)
        expect(run_row).to_have_count(1)
        expect(run_row).to_contain_text("FAILED")
        run_row.locator(".btn-view-run-logs").click()
        expect(page.locator("#log-stderr")).to_contain_text(err)
        expect(page.locator("#log-stdout")).to_contain_text(ok)
        expect(page.locator("#log-stdout")).not_to_contain_text(skipped)
    finally:
        _cleanup_workflows(page, server, [name])


@pytest.mark.playwright
def test_e2e_workflow_continues_after_a_failed_step_when_on_failure_is_continue(page: Any, server: str) -> None:
    """
    on_failure が continue のステップが失敗しても、次のステップが実行される。

    現状の挙動として、失敗したステップがあっても、ワークフロー全体の最終ステータスは COMPLETED になる
    （FAILED になるのは、stop のステップが失敗した場合と、実行中に例外が起きた場合だけ）。
    失敗したステップは、各ステップのログに FAILED と終了コードで残る。
    """
    name = _new_id("e2e_wf_cont")
    err, after = f"err-{uuid.uuid4().hex[:6]}", f"after-{uuid.uuid4().hex[:6]}"
    messages = _collect_dialogs(page)
    try:
        workflow_id = _create_workflow_from_form(
            page,
            server,
            messages,
            name,
            [("bad", _fail_command(err, 5), "continue"), ("after", _print_command(after), "stop")],
        )
        _run_workflow_from_list(page, server, messages, name)
        run = _wait_for_workflow_run(page, server, workflow_id)
        assert run["status"] == "COMPLETED"

        logs = _step_logs_by_command(page, server, run["id"])
        assert set(logs) == {_fail_command(err, 5), _print_command(after)}
        failed = logs[_fail_command(err, 5)]
        assert (failed["status"], failed["exit_code"], failed["stderr"]) == ("FAILED", 5, err)
        later = logs[_print_command(after)]
        assert (later["status"], later["exit_code"], later["stdout"]) == ("COMPLETED", 0, after)

        page.goto(f"{server}/workflows/{workflow_id}")
        run_row = page.locator(WORKFLOW_RUN_ROW)
        expect(run_row).to_have_count(1)
        expect(run_row).to_contain_text("COMPLETED")
        run_row.locator(".btn-view-run-logs").click()
        expect(page.locator("#log-stdout")).to_contain_text(after)
        expect(page.locator("#log-stderr")).to_contain_text(err)
    finally:
        _cleanup_workflows(page, server, [name])


# --- scenario 4: validation and error handling ---


@pytest.mark.playwright
def test_e2e_job_form_rejects_incomplete_input_without_sending_it(page: Any, server: str) -> None:
    """タスク未選択、必須パラメータの未入力、不正な JSON は、画面で知らせて、保存の要求を送らない。"""
    name = _new_id("e2e_incomplete")
    messages = _collect_dialogs(page)
    saved_requests: List[str] = []
    page.on("request", lambda r: saved_requests.append(r.url) if r.method in ("POST", "PUT") else None)
    try:
        page.goto(f"{server}/jobs")
        expect(page.locator('#task-select option[value="shell"]')).to_have_count(1)

        # タスクを選んでいない
        page.fill("#job-name", name)
        _submit_job_form(page)
        assert messages[-1] == "タスクを選択してください。"

        # 必須の command が空
        page.select_option("#task-select", "shell")
        _submit_job_form(page)
        assert "必須パラメータ" in messages[-1]
        assert '"Command"' in messages[-1]

        # JSON の入力欄（env）に、JSON ではない文字列
        page.fill("#param-command", "echo x")
        page.fill("#param-env", "{not json")
        _submit_job_form(page)
        assert any('Parameter "env" has invalid JSON' in message for message in messages)

        assert saved_requests == []
        assert page.request.get(f"{server}/api/jobs/{name}").status == 404
        expect(page.locator(JOB_ROW, has_text=name)).to_have_count(0)
    finally:
        _cleanup_jobs(page, server, [name])


@pytest.mark.playwright
def test_e2e_job_form_reports_a_duplicate_job_and_keeps_the_first(page: Any, server: str) -> None:
    """同じ名前（ジョブ ID）のジョブをもう一度登録すると、重複のエラーが出て、最初のジョブは変わらない。"""
    name = _new_id("e2e_dup")
    messages = _collect_dialogs(page)
    try:
        _create_job_from_form(page, server, name, "shell", {"command": "echo first"})

        _open_new_job_form(page, server, "shell")
        page.fill("#job-name", name)
        page.fill("#param-command", "echo second")
        _fill_interval(page, hours="2", minutes="0")
        _submit_job_form(page)
        message = _wait_for_dialog(page, messages, "ジョブの保存に失敗しました")
        assert "already exist" in message

        page.goto(f"{server}/jobs")
        expect(page.locator(JOB_ROW, has_text=name)).to_have_count(1)
        job = _get_json(page, f"{server}/api/jobs/{name}")
        assert job["task_parameters"]["command"] == "echo first"
        assert job["trigger"]["hours"] == 1
    finally:
        _cleanup_jobs(page, server, [name])


@pytest.mark.playwright
def test_e2e_job_form_reports_an_invalid_timezone_and_schedule(page: Any, server: str) -> None:
    """存在しないタイムゾーンと、間隔が 0 のスケジュールは、サーバーが拒否して、理由が画面に出る。ジョブは作られない。"""
    name = _new_id("e2e_badtrigger")
    messages = _collect_dialogs(page)
    try:
        _open_new_job_form(page, server, "shell")
        page.fill("#job-name", name)
        page.fill("#param-command", "echo x")
        _fill_interval(page, hours="1", minutes="0")

        page.fill("#trigger-timezone", "Mars/Olympus")
        _submit_job_form(page)
        message = _wait_for_dialog(page, messages, "Unknown timezone")
        assert "Mars/Olympus" in message
        assert page.request.get(f"{server}/api/jobs/{name}").status == 404

        # タイムゾーンを直しても、間隔がすべて 0 のままではスケジュールにならない
        page.fill("#trigger-timezone", "Asia/Tokyo")
        _fill_interval(page, hours="0", minutes="0")
        _submit_job_form(page)
        _wait_for_dialog(page, messages, "positive interval")
        assert page.request.get(f"{server}/api/jobs/{name}").status == 404
        expect(page.locator(JOB_ROW, has_text=name)).to_have_count(0)

        # 入力を直すと、同じフォームのまま保存できる（エラーのあとも、入力が残っている）
        _fill_interval(page, hours="1", minutes="0")
        _submit_job_form(page)
        expect(page.locator(JOB_ROW, has_text=name)).to_have_count(1)
        assert _get_json(page, f"{server}/api/jobs/{name}")["trigger"]["timezone"] == "Asia/Tokyo"
    finally:
        _cleanup_jobs(page, server, [name])


@pytest.mark.playwright
def test_e2e_workflow_form_reports_invalid_input(page: Any, server: str) -> None:
    """ワークフローのフォームは、ジョブタイプ未選択、重複した名前、不正なタイムゾーンを、画面で知らせる。"""
    name = _new_id("e2e_wf_invalid")
    messages = _collect_dialogs(page)
    existing = page.request.post(
        f"{server}/api/workflows",
        data={
            "name": name,
            "steps": [{"name": "s", "step_order": 1, "task_parameters": {"task_type": "shell", "command": "echo x"}}],
        },
    )
    assert existing.status == 201, existing.text()
    try:
        with page.expect_request(lambda r: r.method == "GET" and r.url.endswith("/api/workflows")):
            page.goto(f"{server}/workflows")
        page.fill("#workflow-name", name)

        # ステップのジョブタイプを選んでいない
        page.click("#add-step-btn")
        page.locator(".step-card").first.locator(".step-name").fill("step")
        page.click('#workflow-form button[type="submit"]')
        assert "ジョブタイプを選択してください" in messages[-1]

        # 同じ名前のワークフローが、すでにある
        card = page.locator(".step-card").first
        card.locator(".step-job-type").select_option("shell")
        card.locator('[name="command"]').fill("echo x")
        page.click('#workflow-form button[type="submit"]')
        assert "already exists" in _wait_for_dialog(page, messages, "ワークフローの保存に失敗しました")

        # 存在しないタイムゾーン（名前を変えて、重複を避ける）
        other_name = _new_id("e2e_wf_badtz")
        page.fill("#workflow-name", other_name)
        page.fill("#workflow-timezone", "Mars/Olympus")
        page.click('#workflow-form button[type="submit"]')
        assert "Unknown timezone" in _wait_for_dialog(page, messages, "Unknown timezone")

        names = [w["name"] for w in _get_json(page, f"{server}/api/workflows")]
        assert names.count(name) == 1
        assert other_name not in names
    finally:
        _cleanup_workflows(page, server, [name])
