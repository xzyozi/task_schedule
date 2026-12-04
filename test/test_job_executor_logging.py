"""executor の共通処理（セッション管理・例外処理・実行記録）のテスト（Issue #27）。"""

from typing import Any

import pytest

from modules.scheduler import job_executors, models


def _logs(db: Any, job_id: str) -> list:
    return db.query(models.ProcessExecutionLog).filter(models.ProcessExecutionLog.job_id == job_id).all()


def test_shell_job_records_success(db_session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        job_executors, "_execute_subprocess", lambda **kwargs: {"stdout": "ok", "stderr": "", "exit_code": 0}
    )

    result = job_executors.execute_shell_job("shell_ok", {"task_type": "shell", "command": "echo ok"}, db=db_session)

    assert result["exit_code"] == 0
    logs = _logs(db_session, "shell_ok")
    assert len(logs) == 1
    assert logs[0].status == "COMPLETED"
    assert logs[0].stdout == "ok"


def test_invalid_shell_params_fail_without_log(db_session: Any) -> None:
    result = job_executors.execute_shell_job("shell_invalid", {"task_type": "shell"}, db=db_session)

    assert result["exit_code"] == 1
    assert result["return_value"] is None
    assert _logs(db_session, "shell_invalid") == []


def test_unexpected_error_is_recorded_as_failure(db_session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(**kwargs: Any) -> Any:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(job_executors, "_execute_subprocess", boom)

    result = job_executors.execute_shell_job("shell_boom", {"task_type": "shell", "command": "echo x"}, db=db_session)

    assert result["exit_code"] == 1
    assert "unexpected" in result["stderr"]
    logs = _logs(db_session, "shell_boom")
    assert len(logs) == 1
    assert logs[0].status == "FAILED"
    assert "unexpected" in logs[0].stderr


def test_email_send_failure_is_recorded(db_session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_send(**kwargs: Any) -> None:
        raise ConnectionError("smtp down")

    monkeypatch.setattr(job_executors.email_tasks, "send_email_task", fail_send)
    params = {"task_type": "email", "to_email": "user@example.com", "subject": "s", "body": "b"}

    result = job_executors.execute_email_job("email_fail", params, db=db_session)

    assert result["exit_code"] == 1
    logs = _logs(db_session, "email_fail")
    assert len(logs) == 1
    assert logs[0].status == "FAILED"
    assert "smtp down" in logs[0].stderr


def test_python_job_requires_module_and_function(db_session: Any) -> None:
    result = job_executors.execute_python_job("python_invalid", {"task_type": "python"}, db=db_session)

    assert result["exit_code"] == 1
    assert _logs(db_session, "python_invalid") == []


def test_execution_options_per_task_type() -> None:
    assert job_executors._execution_options("python", 10, True) == {"timeout": 10}
    assert job_executors._execution_options("shell", 10, True) == {"timeout": 10, "run_in_background": True}
    assert job_executors._execution_options("email", 10, True) == {}
