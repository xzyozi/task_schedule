"""Python ジョブの module の許可リストのテスト（Issue #22、TSK-FT-002）。"""

import copy
from typing import Any, Dict, List

from pydantic import ValidationError
import pytest

from modules.scheduler import job_executors, models, schemas, system_jobs
from util.config_util import AppConfig, config

ALLOWED_MODULE = "modules.scheduler.tasks.sample_tasks"
DENIED_MODULE = "os"


@pytest.fixture(autouse=True)
def default_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    """config.yaml の内容に左右されないよう、追加の許可設定を外す（既定の許可リストだけにする）。"""
    _configure(monkeypatch, None)


def _configure(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    """scheduler.allowed_python_modules だけを差し替えた設定を使う。"""
    current = copy.deepcopy(config._config) or {}
    scheduler_section = dict(current.get("scheduler") or {})
    scheduler_section["allowed_python_modules"] = value
    current["scheduler"] = scheduler_section
    monkeypatch.setattr(config, "_config", current)


def _python_params(module: str, function: str = "print_current_time") -> Dict[str, Any]:
    return {"task_type": "python", "module": module, "function": function}


def _module_of(job: schemas.JobCreate) -> str:
    params = job.task_parameters
    assert isinstance(params, schemas.PythonJobParams)
    return params.module


def _job_payload(job_id: str, module: str) -> Dict[str, Any]:
    return {
        "id": job_id,
        "name": job_id,
        "trigger": {"type": "interval", "hours": 1},
        "task_parameters": _python_params(module),
    }


# --- 判定 ---


@pytest.mark.parametrize(
    "module",
    [
        "modules.scheduler.tasks",
        "modules.scheduler.tasks.sample_tasks",
        "modules.scheduler.tasks.sub.deeper",
    ],
)
def test_default_allows_modules_under_scheduler_tasks(module: str) -> None:
    assert config.is_python_module_allowed(module) is True


@pytest.mark.parametrize(
    "module",
    [
        "os",
        "subprocess",
        "modules.scheduler",
        "modules.scheduler.job_executors",
        "modules.scheduler.tasks_evil",  # 前方一致の抜け道
        "modules.scheduler.tasksevil.x",
        "modules.scheduler.tasks.",  # 末尾のドット
        "modules.scheduler.tasks..x",
        "modules.scheduler.tasks.x/../../evil",
        "modules.scheduler.tasks:os",
        "modules.scheduler.tasks.x y",
        "",
    ],
)
def test_default_rejects_other_modules(module: str) -> None:
    assert config.is_python_module_allowed(module) is False


def test_non_string_module_is_rejected() -> None:
    assert config.is_python_module_allowed(None) is False
    assert config.is_python_module_allowed(123) is False


def test_configured_prefixes_are_added_to_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, ["my_tasks", " other.pkg. "])

    assert config.allowed_python_modules == ["modules.scheduler.tasks", "my_tasks", "other.pkg"]
    assert config.is_python_module_allowed("my_tasks") is True
    assert config.is_python_module_allowed("my_tasks.main") is True
    assert config.is_python_module_allowed("other.pkg.job") is True
    assert config.is_python_module_allowed("modules.scheduler.tasks.sample_tasks") is True
    # 追加したプレフィックスにも、前方一致の抜け道を作らない
    assert config.is_python_module_allowed("my_tasks_evil") is False
    assert config.is_python_module_allowed("other.pkgx") is False


@pytest.mark.parametrize("value", [None, [], "", [""], 123, {"a": 1}])
def test_unusable_config_values_fall_back_to_the_default(monkeypatch: pytest.MonkeyPatch, value: Any) -> None:
    _configure(monkeypatch, value)

    assert config.allowed_python_modules == ["modules.scheduler.tasks"]


def test_single_string_config_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, "my_tasks")

    assert config.allowed_python_modules == ["modules.scheduler.tasks", "my_tasks"]


# --- 登録時（schemas / API） ---


def test_job_create_accepts_allowed_module() -> None:
    job = schemas.JobCreate.model_validate(
        {"name": "ok", "trigger": {"type": "interval", "hours": 1}, "task_parameters": _python_params(ALLOWED_MODULE)}
    )
    assert _module_of(job) == ALLOWED_MODULE


def test_job_create_rejects_module_outside_the_allowlist() -> None:
    with pytest.raises(ValidationError, match="not allowed"):
        schemas.JobCreate.model_validate(
            {"name": "ng", "trigger": {"type": "interval", "hours": 1}, "task_parameters": _python_params(DENIED_MODULE)}
        )


def test_job_create_rejects_prefix_lookalike() -> None:
    with pytest.raises(ValidationError, match="not allowed"):
        schemas.JobCreate.model_validate(
            {
                "name": "ng",
                "trigger": {"type": "interval", "hours": 1},
                "task_parameters": _python_params("modules.scheduler.tasks_evil"),
            }
        )


def test_job_create_accepts_module_added_by_config(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, ["my_tasks"])

    job = schemas.JobCreate.model_validate(
        {"name": "ok", "trigger": {"type": "interval", "hours": 1}, "task_parameters": _python_params("my_tasks.main")}
    )
    assert _module_of(job) == "my_tasks.main"


def test_job_update_checks_python_module_only_when_given() -> None:
    assert schemas.JobUpdate.model_validate({"name": "renamed"}).task_parameters is None
    assert schemas.JobUpdate.model_validate({"task_parameters": {"task_type": "shell", "command": "echo x"}})
    with pytest.raises(ValidationError, match="not allowed"):
        schemas.JobUpdate.model_validate({"task_parameters": _python_params(DENIED_MODULE)})


def test_python_job_params_alone_do_not_check_the_module() -> None:
    """DB に保存済みのジョブを読み込めるよう、PythonJobParams 自体は検証しない。"""
    assert schemas.PythonJobParams.model_validate(_python_params(DENIED_MODULE)).module == DENIED_MODULE


def test_api_rejects_job_with_module_outside_the_allowlist(client: Any) -> None:
    response = client.post("/api/jobs", json=_job_payload("allowlist_denied", DENIED_MODULE))

    assert response.status_code == 422
    assert "not allowed" in response.text
    assert client.get("/api/jobs/allowlist_denied").status_code == 404


def test_api_rejects_prefix_lookalike_module(client: Any) -> None:
    response = client.post("/api/jobs", json=_job_payload("allowlist_lookalike", "modules.scheduler.tasks_evil"))

    assert response.status_code == 422


def test_api_accepts_job_with_allowed_module(client: Any) -> None:
    from modules.scheduler import job_sync, scheduler_instance

    job_id = "allowlist_allowed"
    try:
        response = client.post("/api/jobs", json=_job_payload(job_id, ALLOWED_MODULE))
        assert response.status_code == 201
    finally:
        job_sync.remove_job(scheduler_instance.get_scheduler(), job_id)


def test_api_rejects_update_to_module_outside_the_allowlist(client: Any, db_session: Any) -> None:
    from modules.scheduler import job_sync, scheduler_instance

    job_id = "allowlist_update"
    db_session.add(_job_definition(job_id, ALLOWED_MODULE))
    db_session.commit()
    try:
        response = client.put(f"/api/jobs/{job_id}", json={"task_parameters": _python_params(DENIED_MODULE)})
        assert response.status_code == 422
    finally:
        job_sync.remove_job(scheduler_instance.get_scheduler(), job_id)


def test_api_rejects_workflow_step_with_module_outside_the_allowlist(client: Any) -> None:
    payload = {
        "name": "allowlist_workflow",
        "steps": [{"step_order": 1, "name": "step", "task_parameters": _python_params(DENIED_MODULE)}],
    }

    response = client.post("/api/workflows", json=payload)

    assert response.status_code == 422
    assert "not allowed" in response.text


def _job_definition(job_id: str, module: str) -> models.JobDefinition:
    return models.JobDefinition(
        id=job_id,
        name=job_id,
        source="user",
        is_enabled=True,
        is_paused=False,
        task_type="python",
        task_parameters={"module": module, "function": "f", "args": [], "kwargs": {}},
        trigger_type="interval",
        trigger_config={"hours": 1, "timezone": "UTC"},
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


def test_api_still_reads_stored_job_with_module_outside_the_allowlist(client: Any, db_session: Any) -> None:
    """DB に既にある許可外のジョブは、一覧・詳細で読めて、実行時に失敗する。"""
    job_id = "allowlist_legacy"
    db_session.add(_job_definition(job_id, DENIED_MODULE))
    db_session.commit()

    assert client.get(f"/api/jobs/{job_id}").status_code == 200
    assert job_id in [job["id"] for job in client.get("/api/jobs").json()]


# --- jobs.yaml ---


def test_system_job_with_module_outside_the_allowlist_is_rejected() -> None:
    entry = {"id": "sys", "job_type": "python", "func": "os:getcwd", "trigger": {"type": "interval", "minutes": 5}}

    with pytest.raises(ValidationError, match="not allowed"):
        system_jobs.to_job_create(entry)


def test_system_job_with_allowed_module_is_accepted() -> None:
    entry = {
        "id": "sys",
        "job_type": "python",
        "func": f"{ALLOWED_MODULE}:print_current_time",
        "trigger": {"type": "interval", "minutes": 5},
    }

    assert _module_of(system_jobs.to_job_create(entry)) == ALLOWED_MODULE


# --- 実行時 ---


def _logs(db: Any, job_id: str) -> List[models.ProcessExecutionLog]:
    return db.query(models.ProcessExecutionLog).filter(models.ProcessExecutionLog.job_id == job_id).all()


def _fail_if_subprocess_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(**kwargs: Any) -> Any:
        raise AssertionError("A job with a disallowed module must not be executed.")

    monkeypatch.setattr(job_executors, "_execute_subprocess", boom)


@pytest.mark.parametrize("module", [DENIED_MODULE, "modules.scheduler.tasks_evil", "modules.scheduler.tasks..x"])
def test_execution_fails_for_module_outside_the_allowlist(
    db_session: Any, monkeypatch: pytest.MonkeyPatch, module: str
) -> None:
    _fail_if_subprocess_runs(monkeypatch)

    result = job_executors.execute_python_job("denied_job", _python_params(module), db=db_session)

    assert result["exit_code"] == 1
    assert "not allowed" in result["stderr"]
    assert result["return_value"] is None
    logs = _logs(db_session, "denied_job")
    assert len(logs) == 1
    assert logs[0].status == "FAILED"
    assert "not allowed" in (logs[0].stderr or "")


def test_execution_runs_allowed_module(db_session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: List[Dict[str, Any]] = []

    def fake_subprocess(**kwargs: Any) -> Dict[str, Any]:
        calls.append(kwargs)
        return {"stdout": '{"return_value": "done"}', "stderr": "", "exit_code": 0}

    monkeypatch.setattr(job_executors, "_execute_subprocess", fake_subprocess)

    result = job_executors.execute_python_job("allowed_job", _python_params(ALLOWED_MODULE), db=db_session)

    assert result["exit_code"] == 0
    assert result["return_value"] == "done"
    assert len(calls) == 1
    assert calls[0]["command_to_run"][2] == f"{ALLOWED_MODULE}:print_current_time"


def test_execution_runs_module_added_by_config(db_session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, ["my_tasks"])
    monkeypatch.setattr(
        job_executors, "_execute_subprocess", lambda **kwargs: {"stdout": "", "stderr": "", "exit_code": 0}
    )

    result = job_executors.execute_python_job("config_job", _python_params("my_tasks.main"), db=db_session)

    assert result["exit_code"] == 0


def test_allowlist_is_read_from_the_app_config_property(monkeypatch: pytest.MonkeyPatch) -> None:
    """テストから許可リストを差し替える方法（プロパティの差し替え）が使えることを確認する。"""
    monkeypatch.setattr(AppConfig, "allowed_python_modules", property(lambda self: ["custom"]))

    assert config.is_python_module_allowed("custom.job") is True
    assert config.is_python_module_allowed(ALLOWED_MODULE) is False
