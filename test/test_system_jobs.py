"""jobs.yaml のシステムジョブをテーブルへ反映する処理のテスト。TSK-ADR-001 2.3 節、TSK-FT-002 3 章。"""

from pathlib import Path
from typing import Any

import pytest

from modules.scheduler import models, scheduler_instance, schemas, service, system_jobs

BASE_YAML = """
- id: 'sys_python'
  job_type: 'python'
  func: 'modules.scheduler.tasks.sample_tasks:print_current_time'
  kwargs:
    greeting: 'hello'
  trigger:
    type: 'interval'
    minutes: 10
    timezone: 'UTC'
- id: 'sys_shell'
  job_type: 'shell'
  command: 'echo hello'
  timeout: 30
  trigger:
    type: 'cron'
    hour: '2'
    minute: '0'
"""


@pytest.fixture(autouse=True)
def default_timezone(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(scheduler_instance, "_default_timezone", "Asia/Tokyo")
    return "Asia/Tokyo"


def write_yaml(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "jobs.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def get_job(db: Any, job_id: str) -> models.JobDefinition:
    job_def = db.get(models.JobDefinition, job_id)
    assert job_def is not None
    db.refresh(job_def)
    return job_def


def test_creates_system_jobs_of_each_type(db_session: Any, tmp_path: Path) -> None:
    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, BASE_YAML))

    python_job = get_job(db_session, "sys_python")
    assert python_job.source == "system"
    assert python_job.task_type == "python"
    assert python_job.task_parameters["module"] == "modules.scheduler.tasks.sample_tasks"
    assert python_job.task_parameters["function"] == "print_current_time"
    assert python_job.task_parameters["kwargs"] == {"greeting": "hello"}

    shell_job = get_job(db_session, "sys_shell")
    assert shell_job.source == "system"
    assert shell_job.task_type == "shell"
    assert shell_job.task_parameters["command"] == "echo hello"
    assert shell_job.task_parameters["timeout"] == 30


def test_omitted_timezone_uses_default(db_session: Any, tmp_path: Path, default_timezone: str) -> None:
    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, BASE_YAML))

    assert get_job(db_session, "sys_shell").trigger_config["timezone"] == default_timezone
    assert get_job(db_session, "sys_python").trigger_config["timezone"] == "UTC"


def test_legacy_dotted_func_is_accepted(db_session: Any, tmp_path: Path) -> None:
    text = """
- id: 'legacy'
  job_type: 'python'
  func: 'modules.scheduler.tasks.sample_tasks.print_current_time'
  trigger:
    type: 'interval'
    minutes: 10
"""
    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, text))

    job_def = get_job(db_session, "legacy")
    assert job_def.task_parameters["module"] == "modules.scheduler.tasks.sample_tasks"
    assert job_def.task_parameters["function"] == "print_current_time"


def test_removed_system_jobs_are_deleted_and_user_jobs_are_kept(db_session: Any, tmp_path: Path) -> None:
    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, BASE_YAML))
    service.create_job_from_schema(
        db_session,
        job_in=schemas.JobCreate.model_validate(
            {
                "id": "user_job",
                "name": "user_job",
                "trigger": {"type": "interval", "hours": 1},
                "task_parameters": {"task_type": "shell", "command": "echo user"},
            }
        ),
    )

    only_python = BASE_YAML.split("- id: 'sys_shell'")[0]
    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, only_python))

    assert db_session.get(models.JobDefinition, "sys_shell") is None
    assert db_session.get(models.JobDefinition, "sys_python") is not None
    assert get_job(db_session, "user_job").source == "user"


def test_pause_state_is_kept_when_yaml_is_applied_again(db_session: Any, tmp_path: Path) -> None:
    path = write_yaml(tmp_path, BASE_YAML)
    system_jobs.sync_system_jobs(db_session, path)
    job_def = get_job(db_session, "sys_python")
    job_def.is_paused = True
    db_session.commit()

    system_jobs.sync_system_jobs(db_session, path)

    assert get_job(db_session, "sys_python").is_paused is True


def test_definition_changes_are_applied(db_session: Any, tmp_path: Path) -> None:
    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, BASE_YAML))

    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, BASE_YAML.replace("echo hello", "echo changed")))

    assert get_job(db_session, "sys_shell").task_parameters["command"] == "echo changed"


def test_invalid_entry_does_not_delete_existing_job(db_session: Any, tmp_path: Path) -> None:
    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, BASE_YAML))

    broken = BASE_YAML.replace("  command: 'echo hello'\n", "")
    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, broken))

    assert get_job(db_session, "sys_shell").task_parameters["command"] == "echo hello"


def test_missing_file_leaves_system_jobs_unchanged(db_session: Any, tmp_path: Path) -> None:
    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, BASE_YAML))

    system_jobs.sync_system_jobs(db_session, tmp_path / "missing.yaml")

    assert db_session.get(models.JobDefinition, "sys_shell") is not None


def test_existing_user_job_with_same_id_is_adopted(db_session: Any, tmp_path: Path) -> None:
    service.create_job_from_schema(
        db_session,
        job_in=schemas.JobCreate.model_validate(
            {
                "id": "sys_shell",
                "name": "old",
                "trigger": {"type": "interval", "hours": 1},
                "task_parameters": {"task_type": "shell", "command": "echo old"},
            }
        ),
    )

    system_jobs.sync_system_jobs(db_session, write_yaml(tmp_path, BASE_YAML))

    job_def = get_job(db_session, "sys_shell")
    assert job_def.source == "system"
    assert job_def.task_parameters["command"] == "echo hello"
