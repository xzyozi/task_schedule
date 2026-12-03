import base64
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import traceback
from typing import Any, Callable, Dict, Optional
import uuid

from pydantic import ValidationError
from sqlalchemy.orm import Session, joinedload

from core import database
from util import logger_util, time_util
from util.config_util import config, get_notification_settings

from . import models, schemas
from .tasks import email_tasks

logger = logger_util.get_logger(__name__)

# --- Utility Functions ---


def _split_shell_command(command: str) -> list:
    """
    シェルコマンド文字列をトークンに分割する。

    標準の shlex.split() (posix=True) は POSIX シェル文法でパースするため、
    Windows パスの区切り文字 '\\' をエスケープ文字として解釈し、パスを破壊してしまう
    (例: 'C:\\Users\\test' -> 'C:Userstest')。
    このプロジェクトはWindows専用のため、posix=False で分割してバックスラッシュを
    保持し、その後に残る引用符(") のみを手動で除去する。
    """
    parts = shlex.split(command, posix=False)
    cleaned = []
    for part in parts:
        if len(part) >= 2 and part[0] == part[-1] and part[0] in ('"', "'"):
            cleaned.append(part[1:-1])
        else:
            cleaned.append(part)
    return cleaned


def _resolve_attachment_paths(paths: Optional[list]) -> list:
    """
    メール添付パスを work_dir 配下の絶対パスへ解決する。
    サンドボックス外に解決されるパスが含まれる場合は ValueError を送出する。
    """
    resolved: list = []
    for p in paths or []:
        if not p:
            continue
        safe = config.resolve_sandboxed_path(p)
        if safe is None:
            raise ValueError(f"Attachment path '{p}' resolves outside of the sandboxed work directory.")
        resolved.append(str(safe))
    return resolved


def _log_job_start(
    db: Session, job_id: str, command: str, workflow_run_id: Optional[int] = None
) -> models.ProcessExecutionLog:
    """Creates and returns a new log entry for a job start."""
    log_entry = models.ProcessExecutionLog(
        id=str(uuid.uuid4()),
        job_id=job_id,
        workflow_run_id=workflow_run_id,
        command=command,
        start_time=time_util.get_current_utc_time(),
        status="RUNNING",
    )
    db.add(log_entry)
    # ジョブの実行中に書き込みロックを持ち続けないよう、開始の記録はここで確定する（TSK-ADR-001 2.5 節）
    db.commit()
    return log_entry


def _log_job_end(log_entry: models.ProcessExecutionLog, exit_code: int, stdout: str = "", stderr: str = "") -> None:
    """Updates a log entry with the job's final status and output."""
    log_entry.end_time = time_util.get_current_utc_time()
    log_entry.exit_code = exit_code
    log_entry.stdout = stdout
    log_entry.stderr = stderr
    log_entry.status = "COMPLETED" if exit_code == 0 else "FAILED"


def _execute_subprocess(
    command_to_run: list,
    cwd: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
    run_in_background: bool = False,
    timeout: Optional[int] = None,
) -> Dict[str, Any]:
    """Executes a command in a subprocess, handling path resolution and logging."""
    log_command = " ".join(command_to_run)

    absolute_cwd = None
    if cwd:
        absolute_cwd = config.resolve_sandboxed_path(cwd)
        if absolute_cwd is None:
            logger.error(f"Rejected CWD outside of sandbox (work_dir): '{cwd}'")
            return {
                "stdout": "",
                "stderr": f"Invalid cwd: '{cwd}' resolves outside of the sandboxed work directory.",
                "exit_code": 1,
            }
        absolute_cwd.mkdir(parents=True, exist_ok=True)

    logger.info(f"Executing: {log_command}" + (f" in {absolute_cwd}" if absolute_cwd else ""))

    try:
        process_env = os.environ.copy()
        if env:
            process_env.update(env)

        if run_in_background:
            logger.info(f"Executing in background: {log_command}")
            subprocess.Popen(command_to_run, shell=False, cwd=absolute_cwd, env=process_env)
            return {"stdout": "Process launched in background.", "stderr": "", "exit_code": 0}

        process = subprocess.run(
            command_to_run,
            capture_output=True,
            text=True,
            check=False,
            shell=False,
            cwd=absolute_cwd,
            env=process_env,
            timeout=timeout,
        )
        stdout = process.stdout.strip()
        stderr = process.stderr.strip()
        exit_code = process.returncode

        if exit_code != 0:
            logger.error(
                f"Command '{log_command}' failed with exit code {exit_code}.\n"
                f"CWD: {absolute_cwd}\nSTDOUT: {stdout}\nSTDERR: {stderr}"
            )

        return {"stdout": stdout, "stderr": stderr, "exit_code": exit_code}

    except subprocess.TimeoutExpired:
        logger.error(f"Command '{log_command}' timed out after {timeout} seconds.")
        return {"stdout": "", "stderr": f"Command timed out after {timeout} seconds.", "exit_code": 124}
    except FileNotFoundError:
        cmd_name = command_to_run[0]
        logger.error(f"Command not found: {cmd_name}", exc_info=True)
        return {"stdout": "", "stderr": f"Command not found: {cmd_name}", "exit_code": 127}
    except Exception as e:
        logger.error(f"Error executing command '{log_command}': {e}", exc_info=True)
        return {"stdout": "", "stderr": str(e), "exit_code": 1}


# --- New Job Executors ---


def execute_shell_job(
    job_id: str,
    task_params: dict,
    db: Optional[Session] = None,
    workflow_run_id: Optional[int] = None,
    timeout: Optional[int] = None,
    run_in_background: bool = False,
) -> Dict[str, Any]:
    db_session = db if db else next(database.get_db())
    local_session = not db

    try:
        log_entry = None
        try:
            params = schemas.ShellJobParams.model_validate(task_params)
            log_entry = _log_job_start(db_session, job_id, params.command, workflow_run_id=workflow_run_id)

            command_list = _split_shell_command(params.command)

            result = _execute_subprocess(
                command_to_run=command_list,
                cwd=params.cwd,
                env=params.env,
                run_in_background=run_in_background,
                timeout=timeout if timeout is not None else params.timeout,
            )
            if result["exit_code"] == 0:
                logger.info(f"Shell job '{job_id}' completed successfully. Output:\n{result['stdout']}")

            _log_job_end(log_entry, **result)
            db_session.commit()
            return result
        except ValidationError as e:
            logger.error(f"Invalid parameters for shell job '{job_id}': {e}")
            result = {"stdout": "", "stderr": str(e), "exit_code": 1, "return_value": None}
            if log_entry:
                _log_job_end(log_entry, exit_code=1, stdout="", stderr=str(e))
            db_session.commit()
            return result
        except Exception as e:
            logger.error(f"Error in execute_shell_job for job '{job_id}': {e}", exc_info=True)
            result = {"stdout": "", "stderr": traceback.format_exc(), "exit_code": 1, "return_value": None}
            if log_entry:
                _log_job_end(log_entry, exit_code=1, stdout="", stderr=traceback.format_exc())
            db_session.commit()
            return result
    finally:
        if local_session:
            db_session.close()


def execute_python_job(
    job_id: str,
    task_params: dict,
    db: Optional[Session] = None,
    workflow_run_id: Optional[int] = None,
    timeout: Optional[int] = None,
) -> Dict[str, Any]:
    db_session = db if db else next(database.get_db())
    local_session = not db

    try:
        log_entry = None
        try:
            module = task_params.get("module")
            function = task_params.get("function")

            if not module or not function:
                raise ValueError("'module' and 'function' are required for Python jobs.")

            target_func_path = f"{module}:{function}"
            log_entry = _log_job_start(db_session, job_id, target_func_path, workflow_run_id=workflow_run_id)

            # Collect all non-standard params to be passed to the task function.
            func_kwargs = {
                k: v
                for k, v in task_params.items()
                if k not in ["task_type", "module", "function", "args", "cwd", "timeout"]
            }

            # Defensively handle cases where params might be incorrectly nested under a 'kwargs' key from the UI/DB.
            if len(func_kwargs) == 1 and "kwargs" in func_kwargs and isinstance(func_kwargs.get("kwargs"), dict):
                func_kwargs = func_kwargs["kwargs"]

            # For tasks decorated with @task, we expect all parameters to be passed
            # in a single dictionary argument named 'params'.
            payload_kwargs = {"params": func_kwargs}

            try:
                payload = json.dumps({"args": task_params.get("args", []), "kwargs": payload_kwargs})
                encoded_payload = base64.b64encode(payload.encode("utf-8")).decode("utf-8")
            except (TypeError, OverflowError) as e:
                err_msg = f"Failed to serialize arguments for Python job: {e}. Arguments must be JSON-serializable."
                result = {"stdout": "", "stderr": err_msg, "exit_code": 1, "return_value": None}
                _log_job_end(log_entry, exit_code=1, stdout="", stderr=err_msg)
                db_session.commit()
                return result

            wrapper_path = Path(__file__).parent.joinpath("python_job_wrapper.py")
            command_to_run = [sys.executable, str(wrapper_path), target_func_path, encoded_payload]

            subprocess_result = _execute_subprocess(
                command_to_run=command_to_run,
                cwd=task_params.get("cwd"),
                timeout=timeout if timeout is not None else task_params.get("timeout"),
            )

            exit_code = int(subprocess_result["exit_code"])
            raw_stdout = str(subprocess_result["stdout"])
            raw_stderr = str(subprocess_result["stderr"])

            return_value = None
            final_stdout = raw_stdout  # Default to raw stdout

            if exit_code == 0 and raw_stdout:
                try:
                    # The wrapper script outputs a JSON with 'return_value'
                    output_data = json.loads(raw_stdout)
                    return_value = output_data.get("return_value")
                    # For logging and DB storage, use the cleaner, unescaped return value.
                    # Coerce to string just in case the return value isn't a string itself.
                    final_stdout = str(return_value) if return_value is not None else ""
                except json.JSONDecodeError:
                    # Output wasn't JSON, so the raw stdout is the only thing we have.
                    pass

            subprocess_result["return_value"] = return_value

            # Log the "real" output for the user to see
            if exit_code == 0:
                logger.info(f"Python job '{job_id}' completed successfully. Output:\n{final_stdout}")

            _log_job_end(log_entry, exit_code=exit_code, stdout=final_stdout, stderr=raw_stderr)
            db_session.commit()
            return subprocess_result

        except Exception as e:
            logger.error(f"Error in execute_python_job for job '{job_id}': {e}", exc_info=True)
            result = {"stdout": "", "stderr": traceback.format_exc(), "exit_code": 1, "return_value": None}
            if log_entry:
                _log_job_end(log_entry, exit_code=1, stdout="", stderr=traceback.format_exc())
            db_session.commit()
            return result
    finally:
        if local_session:
            db_session.close()


def execute_email_job(
    job_id: str, task_params: dict, db: Optional[Session] = None, workflow_run_id: Optional[int] = None
) -> Dict[str, Any]:
    db_session = db if db else next(database.get_db())
    local_session = not db

    try:
        log_entry = None
        try:
            params = schemas.EmailJobParams.model_validate(task_params)
            log_command = f"send_email to:{params.to_email} subject:{params.subject}"
            log_entry = _log_job_start(db_session, job_id, log_command, workflow_run_id=workflow_run_id)

            try:
                email_kwargs = params.model_dump()
                email_kwargs.pop("task_type", None)
                email_kwargs["job_id"] = job_id
                # 任意パスのファイルをメール添付で外部送信できないよう、work_dir 内に限定する
                email_kwargs["image_paths"] = _resolve_attachment_paths(email_kwargs.get("image_paths"))
                email_tasks.send_email_task(**email_kwargs)
                result = {"stdout": "Email sent successfully.", "stderr": "", "exit_code": 0, "return_value": None}
                _log_job_end(log_entry, exit_code=0, stdout="Email sent successfully.", stderr="")
            except Exception as e:
                logger.error(f"Email sending failed for job '{job_id}': {e}", exc_info=True)
                result = {"stdout": "", "stderr": traceback.format_exc(), "exit_code": 1, "return_value": None}
                _log_job_end(log_entry, exit_code=1, stdout="", stderr=traceback.format_exc())

            db_session.commit()
            return result
        except ValidationError as e:
            logger.error(f"Invalid parameters for email job '{job_id}': {e}")
            result = {"stdout": "", "stderr": str(e), "exit_code": 1, "return_value": None}
            if log_entry:
                _log_job_end(log_entry, exit_code=1, stdout="", stderr=str(e))
            db_session.commit()
            return result
        except Exception as e:
            logger.error(f"Error in execute_email_job for job '{job_id}': {e}", exc_info=True)
            result = {"stdout": "", "stderr": traceback.format_exc(), "exit_code": 1, "return_value": None}
            if log_entry:
                _log_job_end(log_entry, exit_code=1, stdout="", stderr=traceback.format_exc())
            db_session.commit()
            return result
    finally:
        if local_session:
            db_session.close()


# --- Scheduled Job Entry Point ---

_SCHEDULED_EXECUTORS: Dict[str, Callable[..., Dict[str, Any]]] = {
    "python": execute_python_job,
    "shell": execute_shell_job,
    "email": execute_email_job,
}


def run_scheduled_job(
    job_id: str,
    task_type: str,
    task_params: dict,
    attempt: int = 0,
    allow_retry: bool = True,
) -> Dict[str, Any]:
    """
    スケジューラから呼ばれるジョブの実行入口。

    失敗した場合は、設定の回数まで再試行を予約する。再試行をすべて終えても失敗した場合は、
    失敗を通知する（TSK-BD-001 8 章「失敗時の再試行と通知」）。
    """
    executor = _SCHEDULED_EXECUTORS.get(task_type)
    if executor is None:
        message = f"Unknown task type '{task_type}' for job '{job_id}'."
        logger.error(message)
        result: Dict[str, Any] = {"stdout": "", "stderr": message, "exit_code": 1, "return_value": None}
    else:
        result = executor(job_id=job_id, task_params=task_params)

    if int(result.get("exit_code", 1)) != 0:
        _handle_scheduled_failure(job_id, task_type, task_params, attempt, allow_retry, result)
    return result


def _handle_scheduled_failure(
    job_id: str,
    task_type: str,
    task_params: dict,
    attempt: int,
    allow_retry: bool,
    result: Dict[str, Any],
) -> None:
    from . import job_sync, scheduler_instance

    max_retries = config.retry_max_retries
    if allow_retry and attempt < max_retries:
        run_date = time_util.get_current_utc_time() + timedelta(seconds=config.retry_delay_seconds)
        scheduler_instance.scheduler.add_job(
            job_sync.SCHEDULED_JOB_FUNC,
            trigger="date",
            run_date=run_date,
            kwargs={"job_id": job_id, "task_type": task_type, "task_params": task_params, "attempt": attempt + 1},
            id=job_sync.retry_job_id(job_id),
            name=f"Retry {job_id}",
            replace_existing=True,
            misfire_grace_time=None,
        )
        logger.warning(f"Job '{job_id}' failed. Retry {attempt + 1}/{max_retries} is scheduled at {run_date}.")
        return

    if allow_retry and max_retries > 0:
        logger.error(f"Job '{job_id}' failed and reached the maximum number of retries ({max_retries}).")
    _notify_failure(job_id, result)


def _notify_failure(job_id: str, result: Dict[str, Any]) -> None:
    """通知設定にメール宛先がある場合だけ、失敗を通知する。通知の失敗はジョブの結果に影響させない。"""
    try:
        recipients_value = get_notification_settings().get("email_recipients") or ""
    except Exception as e:
        logger.error(f"Failed to read notification settings: {e}")
        return
    recipients = [r.strip() for r in str(recipients_value).split(",") if r.strip()]
    if not recipients:
        return

    stderr = str(result.get("stderr") or "")
    first_line = stderr.strip().splitlines()[0] if stderr.strip() else ""
    error_message = first_line[:300] or f"Exit code {result.get('exit_code')}"
    for recipient in recipients:
        try:
            email_tasks.send_task_failure_notification(
                task_id=job_id,
                error_message=error_message,
                error_details=stderr[:5000] or None,
                recipient_email=recipient,
            )
        except Exception as e:
            logger.error(f"Failed to send failure notification for job '{job_id}' to a recipient: {e}")


# --- Workflow Executor ---
# Note: ステップ間の動的な変数受け渡し・テンプレート機能はスコープ外としている。
# ワークフローは「登録されたジョブ(shell/python/email)を順番に実行し、失敗したら止まる」
# という単純な直列実行のみを提供する。


def run_workflow(workflow_id: int, job_id: Optional[str] = None, db: Optional[Session] = None) -> None:
    db_session = db if db else next(database.get_db())
    local_session = not db
    workflow_run = None
    workflow = None  # Initialize workflow to None
    final_status = "COMPLETED"  # Assume success initially

    try:
        workflow = (
            db_session.query(models.Workflow)
            .options(joinedload(models.Workflow.steps))
            .filter(models.Workflow.id == workflow_id)
            .first()
        )
        if not workflow:
            logger.error(f"Workflow with id {workflow_id} not found.")
            return

        workflow_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", workflow.name)

        logger.info(f"Starting workflow '{workflow.name}' (ID: {workflow.id})")
        workflow_run = models.WorkflowRun(
            workflow_id=workflow.id,
            status="RUNNING",
        )
        db_session.add(workflow_run)
        db_session.commit()
        db_session.refresh(workflow_run)

        steps = sorted(workflow.steps, key=lambda s: s.step_order)

        for i, step in enumerate(steps):
            logger.info(f"Executing step {i + 1}/{len(steps)}: '{step.name}' for workflow '{workflow_name}'")
            step_job_id = f"{workflow_name}_{step.step_order}_{step.name}"

            try:
                task_type = step.task_parameters.get("task_type")

                step_result = None
                if task_type == "python":
                    step_result = execute_python_job(
                        job_id=step_job_id,
                        task_params=step.task_parameters,
                        db=db_session,
                        workflow_run_id=workflow_run.id,
                        timeout=step.timeout,
                    )
                elif task_type == "shell":
                    step_result = execute_shell_job(
                        job_id=step_job_id,
                        task_params=step.task_parameters,
                        db=db_session,
                        workflow_run_id=workflow_run.id,
                        timeout=step.timeout,
                        run_in_background=bool(step.run_in_background),
                    )
                elif task_type == "email":
                    step_result = execute_email_job(
                        job_id=step_job_id,
                        task_params=step.task_parameters,
                        db=db_session,
                        workflow_run_id=workflow_run.id,
                    )
                else:
                    logger.error(f"Unknown step task_type: {task_type} for step '{step.name}'")
                    final_status = "FAILED"
                    break

                if step_result.get("exit_code", 1) != 0:
                    if step.on_failure == "stop":
                        logger.error(f"Workflow '{workflow_name}' stopping due to failed step '{step.name}'.")
                        final_status = "FAILED"
                        break

            except Exception as e:
                logger.error(f"An unhandled error occurred during step '{step.name}': {e}", exc_info=True)
                final_status = "FAILED"
                # Log this as a failed step execution
                fail_log = _log_job_start(db_session, step_job_id, "Workflow Step Execution", workflow_run.id)
                _log_job_end(fail_log, exit_code=1, stderr=traceback.format_exc())
                db_session.commit()
                break

    except Exception as e:
        workflow_name = workflow.name if workflow else f"ID {workflow_id}"
        logger.error(f"A critical error occurred during workflow execution for '{workflow_name}': {e}", exc_info=True)
        final_status = "FAILED"

    finally:
        if workflow_run:
            workflow_run.status = final_status
            workflow_run.end_time = time_util.get_current_utc_time()
            db_session.commit()

        workflow_name = workflow.name if workflow else f"ID {workflow_id}"
        logger.info(f"Workflow '{workflow_name}' finished with status {final_status}.")

        if local_session:
            db_session.close()
