from datetime import datetime, timedelta, timezone
import importlib
import inspect
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import uuid

from apscheduler.jobstores.base import JobLookupError
from sqlalchemy.orm import Session, joinedload

from core.crud import CRUDBase
from util import logger_util
from util.config_util import config

from . import job_sync, models, scheduler_instance, schemas
from .exceptions import WorkflowNameConflictError

logger = logger_util.get_logger(__name__)


class JobDefinitionCRUD(CRUDBase[models.JobDefinition, schemas.JobCreate, schemas.JobUpdate]):
    pass


job_definition_service = JobDefinitionCRUD(models.JobDefinition)


class WorkflowCRUD(CRUDBase[models.Workflow, schemas.WorkflowCreate, schemas.Workflow]):
    def get_by_name(self, db: Session, *, name: str) -> Optional[models.Workflow]:
        return db.query(self.model).filter(self.model.name == name).first()

    def create_with_steps(self, db: Session, *, obj_in: schemas.WorkflowCreate) -> models.Workflow:
        """
        Create a new workflow and its associated steps.
        """
        workflow_data = obj_in.model_dump(exclude={"steps"})
        # タイムゾーンを省略した場合は、起動時に決めた既定のタイムゾーンを保存する（TSK-ADR-001 2.7 節）
        if not workflow_data.get("timezone"):
            workflow_data["timezone"] = scheduler_instance.get_default_timezone()
        db_workflow = self.model(**workflow_data)
        db.add(db_workflow)
        db.commit()
        db.refresh(db_workflow)

        self._add_steps(db, workflow_id=db_workflow.id, steps=obj_in.steps)

        db.commit()
        db.refresh(db_workflow)
        return db_workflow

    def update_with_steps(
        self, db: Session, *, db_obj: models.Workflow, obj_in: schemas.WorkflowCreate
    ) -> models.Workflow:
        """
        Update a workflow and its steps.
        """
        # Update workflow fields
        if obj_in.name != db_obj.name:
            existing = self.get_by_name(db, name=obj_in.name)
            if existing and existing.id != db_obj.id:
                raise WorkflowNameConflictError(obj_in.name)
            db_obj.name = obj_in.name

        update_data = obj_in.model_dump(exclude={"steps", "name"})
        # タイムゾーンを省略した更新では、保存済みの値を変えない
        if not update_data.get("timezone"):
            update_data.pop("timezone", None)
        for field, value in update_data.items():
            setattr(db_obj, field, value)

        # Delete old steps
        for step in db_obj.steps:
            db.delete(step)

        # Create new steps
        self._add_steps(db, workflow_id=db_obj.id, steps=obj_in.steps)

        db.commit()
        db.refresh(db_obj)
        return db_obj

    @staticmethod
    def _add_steps(db: Session, *, workflow_id: int, steps: List[schemas.WorkflowStepCreate]) -> None:
        """ステップをセッションに追加する。commit は呼び出し側で行う。"""
        for step_in in steps:
            step_data = step_in.model_dump(exclude={"task_parameters"})
            step_data["task_parameters"] = step_in.task_parameters.model_dump()
            db.add(models.WorkflowStep(**step_data, workflow_id=workflow_id))

    def get(self, db: Session, id: int) -> Optional[models.Workflow]:
        """
        Get a workflow by ID, including its steps.
        """
        # steps と runs を結合ロードするように修正
        return (
            db.query(self.model)
            .options(joinedload(self.model.steps), joinedload(self.model.runs))
            .filter(self.model.id == id)
            .first()
        )


workflow_service = WorkflowCRUD(models.Workflow)


USER_JOB_SOURCE = "user"
SYSTEM_JOB_SOURCE = "system"


def split_trigger(trigger: schemas.BaseTrigger) -> Tuple[str, Dict[str, Any]]:
    """
    トリガーを、DB に保存する種類と設定に分ける。

    タイムゾーンを省略した場合は、起動時に決めた既定のタイムゾーンを保存する（TSK-ADR-001 2.7 節）。
    """
    trigger_dict = trigger.model_dump()
    trigger_type = trigger_dict.pop("type")
    if not trigger_dict.get("timezone"):
        trigger_dict["timezone"] = scheduler_instance.get_default_timezone()
    return trigger_type, trigger_dict


def job_definition_columns(job_in: schemas.JobBase) -> Dict[str, Any]:
    """ジョブ作成スキーマから、ジョブ定義の列の値を作る。状態（一時停止）と種類は含めない。"""
    trigger_type, trigger_config = split_trigger(job_in.trigger)
    task_params_dict = job_in.task_parameters.model_dump()
    task_type = task_params_dict.pop("task_type")
    return {
        "name": job_in.name,
        "description": job_in.description,
        "is_enabled": job_in.is_enabled,
        "task_type": task_type,
        "task_parameters": task_params_dict,
        "trigger_type": trigger_type,
        "trigger_config": trigger_config,
        "max_instances": job_in.max_instances,
        "coalesce": job_in.coalesce,
        "misfire_grace_time": job_in.misfire_grace_time,
    }


def is_system_job(job_def: models.JobDefinition) -> bool:
    return job_def.source == SYSTEM_JOB_SOURCE


def create_job_from_schema(
    db: Session, *, job_in: schemas.JobCreate, source: str = USER_JOB_SOURCE
) -> Optional[models.JobDefinition]:
    """
    Creates a JobDefinition in the database from the new JobCreate Pydantic schema.
    """
    # Check for ID conflict if an ID is provided
    if hasattr(job_in, "id") and job_in.id and job_definition_service.get(db, id=job_in.id):
        logger.warning(f"Job with ID '{job_in.id}' already exists.")
        return None

    # Generate a unique ID for the job if not provided
    job_id = getattr(job_in, "id", None) or uuid.uuid4().hex[:12]

    db_obj = models.JobDefinition(id=job_id, source=source, is_paused=False, **job_definition_columns(job_in))
    db.add(db_obj)
    db.commit()
    db.refresh(db_obj)
    return db_obj


def update_job_from_schema(
    db: Session, *, db_obj: models.JobDefinition, job_in: schemas.JobUpdate
) -> models.JobDefinition:
    """
    Updates a JobDefinition in the database from the new JobUpdate Pydantic schema.
    """
    update_data = job_in.model_dump(exclude_unset=True)

    if "trigger" in update_data and update_data["trigger"] is not None and job_in.trigger is not None:
        update_data.pop("trigger")
        db_obj.trigger_type, db_obj.trigger_config = split_trigger(job_in.trigger)

    if "task_parameters" in update_data and update_data["task_parameters"] is not None:
        task_params_dict = update_data.pop("task_parameters")
        db_obj.task_type = task_params_dict.get("task_type")
        task_params_dict.pop("task_type", None)
        db_obj.task_parameters = task_params_dict

    for field, value in update_data.items():
        setattr(db_obj, field, value)

    db.add(db_obj)
    db.commit()
    db.refresh(db_obj)
    return db_obj


def update_workflow_enabled_status(db: Session, workflow_id: int, is_enabled: bool) -> Optional[models.Workflow]:
    """
    Updates the is_enabled status of a workflow.
    """
    workflow = workflow_service.get(db, id=workflow_id)
    if workflow:
        workflow.is_enabled = is_enabled
        db.add(workflow)
        db.commit()
        db.refresh(workflow)
    return workflow


def get_dashboard_summary(db: Session) -> schemas.DashboardSummary:
    """
    Retrieves a summary of job statuses for the dashboard.
    """
    total_job_defs = db.query(models.JobDefinition).count()
    total_workflows = db.query(models.Workflow).count()
    total_jobs = total_job_defs + total_workflows

    running_jobs = db.query(models.ProcessExecutionLog).filter(models.ProcessExecutionLog.status == "RUNNING").count()
    successful_runs = (
        db.query(models.ProcessExecutionLog).filter(models.ProcessExecutionLog.status == "COMPLETED").count()
    )
    failed_runs = db.query(models.ProcessExecutionLog).filter(models.ProcessExecutionLog.status == "FAILED").count()
    return schemas.DashboardSummary(
        total_jobs=total_jobs, running_jobs=running_jobs, successful_runs=successful_runs, failed_runs=failed_runs
    )


def get_timeline_data(db: Session) -> List[schemas.TimelineItem]:
    """
    Provides data for the job execution timeline.
    - Scheduled jobs and workflows are shown as points.
    - Executed workflow runs are shown as single ranges.
    - Executed regular jobs (not part of a workflow) are shown as ranges.
    - Individual workflow steps are NOT shown.
    """

    def _make_aware(dt: Optional[datetime]) -> Optional[datetime]:
        if dt and dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt

    def _make_aware_required(dt: Optional[datetime]) -> datetime:
        """start_time等、DBのserver_defaultにより常に値が入る前提のカラム用。"""
        aware = _make_aware(dt)
        if aware is None:
            raise ValueError("Expected a non-null datetime value.")
        return aware

    timeline_items: List[schemas.TimelineItem] = []
    now = datetime.now(timezone.utc)
    seven_days_ago = now - timedelta(days=7)

    # Part 1: Scheduled Jobs & Workflows
    workflows_by_id = {wf.id: wf for wf in db.query(models.Workflow).all()}
    scheduled_jobs = scheduler_instance.get_scheduler().get_jobs()
    for job in scheduled_jobs:
        if job.next_run_time:
            start_time_aware = _make_aware_required(job.next_run_time)
            content = job.id
            group = job.id
            item_id = f"scheduled-{job.id}"

            if job.id.startswith("workflow_"):
                try:
                    workflow_id = int(job.id.split("_")[1])
                    workflow = workflows_by_id.get(workflow_id)
                    if workflow:
                        content = workflow.name
                        group = f"workflow_{workflow.id}"
                except (IndexError, ValueError):
                    pass

            timeline_items.append(
                schemas.TimelineItem(
                    id=f"{item_id}-{start_time_aware.isoformat()}",
                    content=f"{content} (Scheduled)",
                    start=start_time_aware,
                    status="scheduled",
                    group=group,
                )
            )

    # Part 2: Executed Workflow Runs
    recent_workflow_runs = (
        db.query(models.WorkflowRun)
        .options(joinedload(models.WorkflowRun.workflow))
        .filter(models.WorkflowRun.start_time >= seven_days_ago)
        .all()
    )

    for run in recent_workflow_runs:
        timeline_items.append(
            schemas.TimelineItem(
                id=f"wf_run-{run.id}",
                content=run.workflow.name if run.workflow else f"Workflow {run.workflow_id} (deleted)",
                start=_make_aware_required(run.start_time),
                end=_make_aware(run.end_time) or (now if run.status == "RUNNING" else None),
                status=run.status.lower(),
                group=f"workflow_{run.workflow_id}",
            )
        )

    # Part 3: Executed Regular Jobs (non-workflow)
    recent_job_logs = (
        db.query(models.ProcessExecutionLog)
        .filter(
            models.ProcessExecutionLog.workflow_run_id.is_(None),
            models.ProcessExecutionLog.start_time >= seven_days_ago,
        )
        .all()
    )

    for log in recent_job_logs:
        # Redundant check to ensure steps are not shown, in case of data inconsistency
        if log.job_id and "_step_" in log.job_id:
            continue
        timeline_items.append(
            schemas.TimelineItem(
                id=f"log-{log.id}",
                content=log.job_id or f"log-{log.id}",
                start=_make_aware_required(log.start_time),
                end=_make_aware(log.end_time) or (now if log.status == "RUNNING" else None),
                status=log.status.lower(),
                group=log.job_id,
            )
        )

    timeline_items.sort(key=lambda item: item.start)
    return timeline_items


def get_execution_logs(db: Session, skip: int = 0, limit: int = 100) -> List[models.ProcessExecutionLog]:
    """
    Retrieves a paginated list of job execution logs.
    """
    return (
        db.query(models.ProcessExecutionLog)
        .order_by(models.ProcessExecutionLog.start_time.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )


def get_workflow_run_logs(db: Session, run_id: int) -> List[models.ProcessExecutionLog]:
    """Returns the execution logs of one workflow run, oldest first."""
    return (
        db.query(models.ProcessExecutionLog)
        .filter(models.ProcessExecutionLog.workflow_run_id == run_id)
        .order_by(models.ProcessExecutionLog.start_time)
        .all()
    )


def get_job_execution_history(db: Session, job_id: str) -> List[models.ProcessExecutionLog]:
    """
    Retrieves the execution history for a specific job.
    """
    return (
        db.query(models.ProcessExecutionLog)
        .filter(models.ProcessExecutionLog.job_id == job_id)
        .order_by(models.ProcessExecutionLog.start_time.desc())
        .all()
    )


def get_scheduled_jobs_info(db: Session) -> List[schemas.Job]:
    """
    Retrieves a list of currently scheduled jobs, combining scheduler info
    with database definitions to return the full `schemas.Job` model.
    """
    scheduled_jobs = scheduler_instance.get_scheduler().get_jobs()
    job_ids = [job.id for job in scheduled_jobs if not job.id.startswith("workflow_")]

    if not job_ids:
        return []

    # Fetch corresponding job definitions from the database
    job_defs = db.query(models.JobDefinition).filter(models.JobDefinition.id.in_(job_ids)).all()
    job_defs_map = {job_def.id: job_def for job_def in job_defs}

    job_infos = []
    for job in scheduled_jobs:
        if job.id in job_defs_map:
            db_job = job_defs_map[job.id]

            # Use the Pydantic model's validator to construct the base object
            # The validator `assemble_from_db_model` in `schemas.py` handles the transformation
            job_model = schemas.Job.model_validate(db_job)

            # Add the dynamic next_run_time from the scheduler
            job_model.next_run_time = job.next_run_time

            job_infos.append(job_model)

    return job_infos


def delete_bulk_jobs(db: Session, job_ids: List[str]) -> List[str]:
    """
    Deletes a list of job definitions from the database.
    Returns the IDs of the jobs that were actually deleted.
    システムジョブは jobs.yaml が正本のため削除しない（TSK-ADR-001 2.3 節）。
    """
    deleted_ids: List[str] = []
    for job_id in job_ids:
        job_def = job_definition_service.get(db, id=job_id)
        if job_def is None:
            continue
        if is_system_job(job_def):
            logger.warning(f"Skipped deleting system job '{job_id}'. System jobs are defined in jobs.yaml.")
            continue
        if job_definition_service.remove(db, id=job_id):
            deleted_ids.append(job_id)
    return deleted_ids


def set_job_paused(db: Session, job_id: str, paused: bool, until: Optional[datetime] = None) -> bool:
    """
    ジョブの一時停止を切り替える。ジョブ定義があればテーブルに記録してから反映し、True を返す。
    ジョブ定義がない（ワークフローなどの）スケジューラ上のジョブは、スケジューラだけを操作する。
    どちらにも見つからない場合は JobLookupError を送出する。
    """
    job_def = job_definition_service.get(db, id=job_id)
    if job_def is not None:
        job_sync.set_paused(scheduler_instance.get_scheduler(), db, job_def, paused, until)
        return True
    if paused:
        scheduler_instance.get_scheduler().pause_job(job_id)
    else:
        scheduler_instance.get_scheduler().resume_job(job_id)
    return False


def pause_bulk_scheduled_jobs(db: Session, job_ids: List[str]) -> Dict[str, Any]:
    """
    Pauses a list of scheduled jobs.
    Returns a dictionary with lists of successfully paused and failed job IDs.
    """
    paused_ids = []
    failed_ids = {}
    for job_id in job_ids:
        try:
            set_job_paused(db, job_id, paused=True)
            paused_ids.append(job_id)
        except JobLookupError:
            failed_ids[job_id] = "Not Found"
    return {"paused": paused_ids, "failed": failed_ids}


def resume_bulk_scheduled_jobs(db: Session, job_ids: List[str]) -> Dict[str, Any]:
    """
    Resumes a list of scheduled jobs.
    Returns a dictionary with lists of successfully resumed and failed job IDs.
    """
    resumed_ids = []
    failed_ids = {}
    for job_id in job_ids:
        try:
            set_job_paused(db, job_id, paused=False)
            resumed_ids.append(job_id)
        except JobLookupError:
            failed_ids[job_id] = "Not Found"
    return {"resumed": resumed_ids, "failed": failed_ids}


def list_subdirectories(relative_path: str = "") -> List[str]:
    """
    Lists subdirectories within the scheduler's work_dir for autocompletion.
    """
    # config.resolve_sandboxed_path が resolve() 後に work_dir 配下であることを
    # 検証するため、'..' の文字列チェックだけでなく Windows のドライブ相対パス
    # (例: 'D:temp') によるサンドボックス回避も防げる。
    scan_path = config.resolve_sandboxed_path(relative_path)

    if scan_path is None:
        return []

    if not scan_path.is_dir():
        return []

    try:
        return [entry.name for entry in os.scandir(scan_path) if entry.is_dir()]
    except OSError:
        return []


def get_unified_jobs_list(db: Session) -> List[schemas.UnifiedJobItem]:
    """
    Retrieves a unified list of all jobs and workflows for dashboard display.
    """
    scheduled_jobs = {job.id: job for job in scheduler_instance.get_scheduler().get_jobs()}

    unified_list = [_unified_job_item(job_def, scheduled_jobs) for job_def in db.query(models.JobDefinition).all()]
    unified_list += [_unified_workflow_item(workflow, scheduled_jobs) for workflow in db.query(models.Workflow).all()]
    return unified_list


def _job_status(job_def: models.JobDefinition) -> str:
    """状態はテーブルを正とする。無効と一時停止が両方の場合は無効を優先する（TSK-ADR-001 2.1 節）。"""
    if not job_def.is_enabled:
        return "disabled"
    if job_def.is_paused:
        return "paused"
    return "enabled"


def _format_trigger(trigger_type: str, trigger_config: Dict[str, Any]) -> str:
    """ダッシュボードに表示するトリガーの文字列。"""
    if trigger_type == "cron":
        cron_fields = ["minute", "hour", "day", "month", "day_of_week"]
        parts = ["*" if trigger_config.get(field) is None else str(trigger_config[field]) for field in cron_fields]
    elif trigger_type == "interval":
        units = ["weeks", "days", "hours", "minutes", "seconds"]
        parts = [f"{trigger_config[unit]}{unit[0]}" for unit in units if trigger_config.get(unit, 0) > 0]
    else:
        parts = []
    return f"{trigger_type}: " + " ".join(parts)


def _unified_job_item(job_def: models.JobDefinition, scheduled_jobs: Dict[str, Any]) -> schemas.UnifiedJobItem:
    scheduled_job = scheduled_jobs.get(job_def.id)
    return schemas.UnifiedJobItem(
        id=job_def.id,
        type="job",
        name=job_def.name or job_def.id,
        description=job_def.description,
        is_enabled=job_def.is_enabled,
        schedule=_format_trigger(job_def.trigger_type, job_def.trigger_config or {}),
        next_run_time=scheduled_job.next_run_time if scheduled_job is not None else None,
        status=_job_status(job_def),
    )


def _unified_workflow_item(workflow: models.Workflow, scheduled_jobs: Dict[str, Any]) -> schemas.UnifiedJobItem:
    # ワークフローの一時停止はスケジューラ上の状態で判断する。スケジュールのないワークフローは無効として扱う
    scheduled_job = scheduled_jobs.get(f"workflow_{workflow.id}") if workflow.is_enabled else None
    if scheduled_job is None:
        status, next_run = "disabled", None
    else:
        next_run = scheduled_job.next_run_time
        status = "paused" if next_run is None else "enabled"
    return schemas.UnifiedJobItem(
        id=str(workflow.id),
        type="workflow",
        name=workflow.name,
        description=workflow.description,
        is_enabled=workflow.is_enabled,
        schedule=workflow.schedule or "Not Scheduled",
        next_run_time=next_run,
        status=status,
    )


def run_workflow_immediately(workflow_id: int) -> Dict[str, str]:
    """
    Schedules a one-off, immediate execution of a workflow.
    """
    scheduler_instance.get_scheduler().add_job(
        "modules.scheduler.job_executors:run_workflow", kwargs={"workflow_id": workflow_id}
    )
    return {"message": "Workflow scheduled for immediate execution."}


def get_available_tasks() -> List[schemas.AvailableTask]:
    """
    Scans for available tasks and returns a structured list with their parameters,
    controlled by decorators and application configuration.
    """
    logger.info("--- Starting task discovery ---")
    tasks: List[schemas.AvailableTask] = []

    try:
        tasks.extend(_discover_python_tasks())
    except Exception as e:
        logger.critical(f"A critical error occurred during Python task discovery phase: {e}", exc_info=True)

    try:
        tasks.extend(_builtin_tasks())
    except Exception as e:
        logger.critical(f"A critical error occurred during built-in task discovery phase: {e}", exc_info=True)

    logger.info(f"--- Task discovery finished. Total tasks found: {len(tasks)} ---")
    return sorted(tasks, key=lambda t: t.name)


# タスク関数の引数のうち、画面の入力欄に出さないもの
_HIDDEN_TASK_PARAMETERS = ("self", "cls", "db", "db_session", "job_id", "workflow_run_id", "kwargs")

# 画面に表示する組み込みタスク。表示する入力欄は config.yaml の task_ui_config で決める
_BUILTIN_TASKS = (
    ("shell", "Shell Command", "Executes a shell command or script."),
    ("email", "Send Email", "Sends an email notification."),
)


def _discover_python_tasks() -> List[schemas.AvailableTask]:
    """tasks ディレクトリから、@task を付けた Python 関数を探す。"""
    tasks_dir = Path(__file__).parent.joinpath("tasks")
    logger.info(f"Scanning for Python tasks in: {tasks_dir}")

    tasks: List[schemas.AvailableTask] = []
    for file_path in tasks_dir.glob("*.py"):
        if file_path.name.startswith("__"):
            continue
        module_name = f"modules.scheduler.tasks.{file_path.stem}"
        try:
            module = importlib.import_module(module_name)
            for name, func in inspect.getmembers(module, inspect.isfunction):
                task = _describe_python_task(module_name, name, func)
                if task is not None:
                    tasks.append(task)
        except Exception as e:
            logger.error(f"Error inspecting module {module_name} for tasks: {e}", exc_info=True)
    return tasks


def _describe_python_task(module_name: str, name: str, func: Any) -> Optional[schemas.AvailableTask]:
    """@task を付けた有効な関数なら、画面に出すタスクの情報を返す。それ以外は None を返す。"""
    meta = getattr(func, "_task_meta", None)
    if meta is None:
        return None
    if not meta.get("enabled", False):
        logger.warning(f"Task '{name}' is defined but not enabled. Skipping.")
        return None

    docstring = inspect.getdoc(func) or ""
    parameters = [
        schemas.AvailableTaskParameter(
            name=param.name,
            type=_parameter_type(param.annotation),
            required=param.default is inspect.Parameter.empty,
            label=param.name.replace("_", " ").title(),
        )
        for param in inspect.signature(func).parameters.values()
        if param.name not in _HIDDEN_TASK_PARAMETERS
    ]
    return schemas.AvailableTask(
        id=f"python:{module_name}:{name}",
        name=meta.get("name") or name.replace("_", " ").title(),
        task_type="python",
        module=module_name,
        function=name,
        description=meta.get("description") or (docstring.strip().splitlines()[0] if docstring else ""),
        parameters=parameters,
    )


def _parameter_type(annotation: Any) -> str:
    """引数の型注釈を、画面で入力欄を決めるための文字列にする。"""
    if annotation is inspect.Parameter.empty:
        return "Any"
    # List、Dict、Literal、Union などの typing の型は __origin__ を持つ
    if hasattr(annotation, "__origin__"):
        type_str = str(annotation).replace("typing.", "")
        if "Union[" in type_str and "NoneType" in type_str:
            main_type = type_str.replace("Union[", "").replace(", NoneType]", "")
            type_str = f"Optional[{main_type}]"
        return type_str
    return str(annotation.__name__)


def _builtin_tasks() -> List[schemas.AvailableTask]:
    """config.yaml の task_ui_config で有効にした組み込みタスク（shell、email）を返す。"""
    ui_config = config.task_ui_config
    tasks: List[schemas.AvailableTask] = []
    for task_type, display_name, description in _BUILTIN_TASKS:
        task_config = ui_config.get(task_type, {})
        if not task_config.get("enabled", False):
            logger.warning(f"{display_name} task is disabled in config.")
            continue
        tasks.append(
            schemas.AvailableTask(
                id=task_type,
                name=display_name,
                task_type=task_type,
                description=description,
                parameters=[schemas.AvailableTaskParameter(**param) for param in task_config.get("parameters", [])],
            )
        )
    return tasks
