import pytest
from pydantic import ValidationError
from modules.scheduler.schemas import ShellJobParams

# Minimal valid shell job params for testing the validator
def get_minimal_shell_params(**kwargs):
    base_config = {
        "task_type": "shell",
        "command": "echo test",
    }
    base_config.update(kwargs)
    return base_config

def test_validate_cwd_valid():
    """Tests that a valid relative path passes validation."""
    config = get_minimal_shell_params(cwd="my/relative/path")
    job_config = ShellJobParams.model_validate(config)
    assert job_config.cwd == "my/relative/path"


def test_validate_cwd_none():
    """Tests that a None cwd passes validation."""
    config = get_minimal_shell_params(cwd=None)
    job_config = ShellJobParams.model_validate(config)
    assert job_config.cwd is None


def test_validate_cwd_rejects_absolute_posix():
    """Tests that an absolute POSIX-style path is rejected."""
    with pytest.raises(ValidationError, match='CWD must be a relative path'):
        config = get_minimal_shell_params(cwd="/an/absolute/path")
        ShellJobParams.model_validate(config)


def test_validate_cwd_rejects_absolute_windows():
    """Tests that an absolute Windows-style path is rejected."""
    with pytest.raises(ValidationError, match='CWD must be a relative path'):
        config = get_minimal_shell_params(cwd="C:\\an\\absolute\\path")
        ShellJobParams.model_validate(config)


def test_validate_cwd_rejects_traversal():
    """Tests that a path with directory traversal is rejected."""
    with pytest.raises(ValidationError, match='CWD must be a relative path'):
        config = get_minimal_shell_params(cwd="../some/path")
        ShellJobParams.model_validate(config)


# --- interval トリガーの間隔の検証 ---

from modules.scheduler.schemas import JobCreate, JobUpdate  # noqa: E402

SHELL_TASK = {"task_type": "shell", "command": "echo test"}


def test_job_create_accepts_positive_interval():
    job = JobCreate.model_validate(
        {"name": "ok", "trigger": {"type": "interval", "minutes": 5}, "task_parameters": SHELL_TASK}
    )
    assert job.trigger.type == "interval"


@pytest.mark.parametrize(
    "trigger",
    [
        {"type": "interval"},
        {"type": "interval", "weeks": 0, "days": 0, "hours": 0, "minutes": 0, "seconds": 0},
        {"type": "interval", "minutes": -5},
    ],
)
def test_job_create_rejects_non_positive_interval(trigger):
    with pytest.raises(ValidationError, match="positive interval"):
        JobCreate.model_validate({"name": "ng", "trigger": trigger, "task_parameters": SHELL_TASK})


def test_job_create_accepts_cron_without_interval_fields():
    job = JobCreate.model_validate(
        {"name": "cron", "trigger": {"type": "cron", "hour": "9", "minute": "0"}, "task_parameters": SHELL_TASK}
    )
    assert job.trigger.type == "cron"


def test_job_update_rejects_zero_interval():
    with pytest.raises(ValidationError, match="positive interval"):
        JobUpdate.model_validate({"trigger": {"type": "interval", "hours": 0}})


def test_job_update_without_trigger_is_valid():
    assert JobUpdate.model_validate({"name": "renamed"}).trigger is None
