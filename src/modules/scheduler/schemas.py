from datetime import datetime, timedelta
import re
from typing import Annotated, Any, Dict, List, Literal, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl, field_validator, model_validator

from modules.scheduler import models
from util.config_util import config


class BaseTrigger(BaseModel):
    type: str
    # 地域名（例: Asia/Tokyo）。省略した場合は、登録時に起動時の既定のタイムゾーンで補う（TSK-ADR-001 2.7 節）
    timezone: Optional[str] = None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return None
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"Unknown timezone: '{v}'. Use an IANA name such as 'Asia/Tokyo'.")
        return v


class CronTrigger(BaseTrigger):
    type: str = "cron"
    year: Optional[str] = None
    month: Optional[str] = None
    day: Optional[str] = None
    week: Optional[str] = None
    day_of_week: Optional[str] = None
    hour: Optional[str] = None
    minute: Optional[str] = None
    second: Optional[str] = None


class IntervalTrigger(BaseTrigger):
    type: str = "interval"
    weeks: int = 0
    days: int = 0
    hours: int = 0
    minutes: int = 0
    seconds: int = 0


# --- Task-specific Parameter Schemas ---


class PythonJobParams(BaseModel):
    task_type: Literal["python"]
    module: str = Field(..., description="The Python module path, e.g., 'my_tasks.main'")
    function: str = Field(..., description="The function name to execute within the module")
    args: List[Any] = Field(default_factory=list, description="Positional arguments for the function")
    kwargs: Dict[str, Any] = Field(default_factory=dict, description="Keyword arguments for the function")
    cwd: Optional[str] = Field(
        default=None,
        description="Working directory for the job. Must be a relative path within the project's work dir.",
    )
    timeout: Optional[int] = Field(default=None, gt=0, description="Maximum execution time in seconds.")

    model_config = ConfigDict(extra="allow")

    @field_validator("cwd")
    def validate_cwd(cls, v: Optional[str]) -> Optional[str]:
        # ShellJobParams.validate_cwd と同じ一次チェック。最終防御は実行時の
        # config.resolve_sandboxed_path()。
        if v is None:
            return v
        if _ABSOLUTE_PATH_PATTERN.match(v) or ".." in v:
            raise ValueError('CWD must be a relative path and cannot contain "..".')
        return v

    @model_validator(mode="before")
    @classmethod
    def _collect_extra_fields_to_kwargs(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        defined_fields = {field for field in cls.model_fields.keys()}

        # Use a copy of keys for safe iteration while popping
        extra_keys = set(data.keys()) - defined_fields

        # Ensure kwargs exists
        if "kwargs" not in data:
            data["kwargs"] = {}

        for key in extra_keys:
            data["kwargs"][key] = data.pop(key)

        return data


# POSIX/Windowsいずれの絶対パス表記も検出するための正規表現。
# 標準ライブラリの os.path.isabs / ntpath.isabs は実行環境のOSや
# Pythonバージョンによって挙動が異なる(例: Python 3.13でntpath.isabsの
# 仕様が変更され、ドライブ文字なしの'/foo'を絶対パスと判定しなくなった)ため、
# CI(Linux)でもローカル(Windows)でも一貫した判定になるよう自前で定義する。
# - POSIXスタイル: '/foo' のように先頭がスラッシュ
# - Windowsドライブ表記: 'C:\foo' や 'C:/foo'
# - Windows UNC/ルート相対: '\\server\share' や '\foo'
_ABSOLUTE_PATH_PATTERN = re.compile(r"^(/|\\|[a-zA-Z]:[\\/])")


class ShellJobParams(BaseModel):
    task_type: Literal["shell"]
    command: str = Field(..., description="The shell command to execute")
    cwd: Optional[str] = Field(
        None, description="Working directory for the command. Must be a relative path within the project's work dir."
    )
    env: Optional[Dict[str, str]] = Field(None, description="Environment variables for the command.")
    timeout: Optional[int] = Field(default=None, gt=0, description="Maximum execution time in seconds.")

    @field_validator("cwd")
    def validate_cwd(cls, v: Optional[str]) -> Optional[str]:
        # ここでの絶対パス / '..' チェックは、明らかに不正な入力を早期に拒否するための
        # 一次チェックにすぎない。Windowsのドライブ相対パス（例: 'D:temp'）は
        # このチェックを通過してしまうが、実行時に config.resolve_sandboxed_path()
        # が resolve() 後のパスが work_dir 配下であることを必ず再検証するため、
        # そちらが最終的な防御となる。
        if v is None:
            return v
        if _ABSOLUTE_PATH_PATTERN.match(v) or ".." in v:
            raise ValueError('CWD must be a relative path and cannot contain "..".')
        return v


class EmailJobParams(BaseModel):
    task_type: Literal["email"]
    to_email: EmailStr = Field(..., description="Recipient's email address")
    subject: str = Field(..., min_length=1, description="Email subject")
    template_name: Optional[str] = Field(None, description="Name of the Jinja2 template file")
    template_context: Optional[Dict[str, Any]] = Field(
        default_factory=dict, description="Context data for the template"
    )
    body: Optional[str] = Field(None, description="Direct email body (used if no template_name)")
    body_type: str = Field("plain", description="Type of email body (plain or html)")
    image_paths: Optional[List[str]] = Field(default_factory=list, description="List of image file paths to attach")

    @model_validator(mode="after")
    def check_body_or_template(self) -> "EmailJobParams":
        if not self.template_name and not self.body:
            raise ValueError("Either 'template_name' or 'body' must be provided.")
        return self


# Discriminated union for all possible task parameters
AnyJobParams = Union[PythonJobParams, ShellJobParams, EmailJobParams]


def python_module_error(module: Any) -> Optional[str]:
    """module が Python ジョブの許可リスト外ならエラーメッセージを返す。許可内なら None を返す。"""
    if config.is_python_module_allowed(module):
        return None
    return (
        f"Python module '{module}' is not allowed. "
        f"Allowed module prefixes: {', '.join(config.allowed_python_modules)}. "
        "Add more with 'scheduler.allowed_python_modules' in config.yaml."
    )


def _ensure_python_module_allowed(params: Optional[AnyJobParams]) -> None:
    """
    Python ジョブの module が許可リスト内であることを検証する（TSK-FT-002）。

    登録・更新の入力（JobCreate / JobUpdate / WorkflowStepCreate）だけで検証する。
    PythonJobParams 自体では検証しない。DB に保存済みのジョブの読み込みを失敗させないためで、
    保存済みのジョブは実行時に job_executors が検査する。
    """
    if isinstance(params, PythonJobParams):
        message = python_module_error(params.module)
        if message:
            raise ValueError(message)


# --- Core Job Schemas ---


class JobBase(BaseModel):
    name: str
    description: Optional[str] = None
    is_enabled: bool = True
    trigger: CronTrigger | IntervalTrigger
    task_parameters: Annotated[AnyJobParams, Field(discriminator="task_type")]

    # 同一ジョブの重複実行を防ぎ、過ぎた予定は1回にまとめるのを既定にする（TSK-ADR-001 2.5、2.6 節）
    max_instances: int = Field(default=1, ge=1)
    coalesce: bool = True
    misfire_grace_time: Optional[int] = 3600

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="before")
    @classmethod
    def assemble_from_db_model(cls, data: Any) -> Any:
        if not isinstance(data, models.JobDefinition):
            return data

        # Convert SQLAlchemy model to a dictionary
        model_dict = {c.name: getattr(data, c.name) for c in data.__table__.columns}

        # Assemble the 'trigger' field
        model_dict["trigger"] = {"type": model_dict.get("trigger_type"), **(model_dict.get("trigger_config") or {})}

        # Assemble the 'task_parameters' field for the discriminated union
        task_params = model_dict.get("task_parameters", {})
        if isinstance(task_params, dict):
            task_params["task_type"] = model_dict.get("task_type")
            model_dict["task_parameters"] = task_params

        return model_dict


def _ensure_positive_interval(trigger: Optional[BaseTrigger]) -> None:
    """
    interval トリガーの間隔が 0 以下でないことを検証する。

    APScheduler は間隔 0 を 1 秒間隔として扱うため、入力時に拒否する。
    type が interval でも CronTrigger として解釈される場合があるため、
    型ではなく type の値で判定する。
    既に DB に保存されたジョブの読み込み（Job）は対象外とし、登録・更新時だけ検証する。
    """
    if trigger is None or trigger.type != "interval":
        return
    interval = timedelta(
        weeks=getattr(trigger, "weeks", 0),
        days=getattr(trigger, "days", 0),
        hours=getattr(trigger, "hours", 0),
        minutes=getattr(trigger, "minutes", 0),
        seconds=getattr(trigger, "seconds", 0),
    )
    if interval.total_seconds() <= 0:
        raise ValueError("Interval trigger must have a positive interval (weeks, days, hours, minutes or seconds).")


class JobCreate(JobBase):
    id: Optional[str] = None

    @model_validator(mode="after")
    def check_interval(self) -> "JobCreate":
        _ensure_positive_interval(self.trigger)
        return self

    @model_validator(mode="after")
    def check_python_module(self) -> "JobCreate":
        _ensure_python_module_allowed(self.task_parameters)
        return self


class JobUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    is_enabled: Optional[bool] = None
    trigger: Optional[CronTrigger | IntervalTrigger] = None
    task_parameters: Optional[Annotated[AnyJobParams, Field(discriminator="task_type")]] = None
    max_instances: Optional[int] = None
    coalesce: Optional[bool] = None
    misfire_grace_time: Optional[int] = None

    @model_validator(mode="after")
    def check_interval(self) -> "JobUpdate":
        _ensure_positive_interval(self.trigger)
        return self

    @model_validator(mode="after")
    def check_python_module(self) -> "JobUpdate":
        _ensure_python_module_allowed(self.task_parameters)
        return self


class Job(JobBase):
    id: str
    next_run_time: Optional[datetime] = None


class JobOut(BaseModel):
    """Schema for job output, which flattens task parameters for display."""

    id: str
    name: str
    description: Optional[str] = None
    is_enabled: bool = True
    trigger: Union[CronTrigger, IntervalTrigger]
    task_parameters: Dict[str, Any]
    next_run_time: Optional[datetime] = None
    source: str = "user"
    is_paused: bool = False
    paused_until: Optional[datetime] = None

    max_instances: int = 1
    coalesce: bool = True
    misfire_grace_time: Optional[int] = 3600

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="before")
    @classmethod
    def assemble_and_flatten(cls, data: Any) -> Any:
        """
        Constructs the schema from a DB model and flattens the task_parameters
        for Python jobs to make it more UI-friendly.
        """
        if not isinstance(data, models.JobDefinition):
            # If it's not a DB model, just return it as is.
            return data

        # Convert the SQLAlchemy model instance to a dictionary
        model_dict = {c.name: getattr(data, c.name) for c in data.__table__.columns}

        # Assemble the 'trigger' field from DB columns
        model_dict["trigger"] = {"type": model_dict.get("trigger_type"), **(model_dict.get("trigger_config") or {})}

        # Get the task parameters, which might be a JSON string or a dict
        task_params = model_dict.get("task_parameters") or {}
        if isinstance(task_params, dict):
            # For Python jobs, the UI-input parameters are nested in 'kwargs'.
            # We lift them to the top level for easier display in the UI.
            if task_params.get("task_type") == "python" and "kwargs" in task_params:
                kwargs = task_params.pop("kwargs", {})
                task_params.update(kwargs)

        model_dict["task_parameters"] = task_params

        return model_dict


# --- Schemas for Workflow Parameters ---
class WorkflowParameter(BaseModel):
    name: str
    label: str


# Schemas for WorkflowStep
class WorkflowStepBase(BaseModel):
    name: str
    step_order: int
    task_parameters: Annotated[AnyJobParams, Field(discriminator="task_type")]  # Unified task definition
    on_failure: str = "stop"
    timeout: Optional[int] = None
    run_in_background: bool = False


class WorkflowStepCreate(WorkflowStepBase):
    @model_validator(mode="after")
    def check_python_module(self) -> "WorkflowStepCreate":
        _ensure_python_module_allowed(self.task_parameters)
        return self


class WorkflowStep(WorkflowStepBase):
    id: int
    workflow_id: int
    model_config = ConfigDict(from_attributes=True)


# Schemas for Workflow
class WorkflowBase(BaseModel):
    name: str
    description: Optional[str] = None
    schedule: Optional[str] = None
    # cron を解釈する地域名（例: Asia/Tokyo）。登録時に省略した場合は、起動時の既定のタイムゾーンを保存し、
    # 更新時に省略した場合は、保存済みの値を変えない（TSK-DD-001）
    timezone: Optional[str] = None
    is_enabled: bool = True
    params_def: Optional[List[WorkflowParameter]] = None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, v: Optional[str]) -> Optional[str]:
        return BaseTrigger.validate_timezone(v)


class WorkflowCreate(WorkflowBase):
    steps: List[WorkflowStepCreate]


class Workflow(WorkflowBase):
    id: int
    timezone: str = "UTC"
    steps: List[WorkflowStep] = []
    runs: List["WorkflowRun"] = []
    model_config = ConfigDict(from_attributes=True)


class WorkflowRunCreate(BaseModel):
    pass


class WorkflowRun(BaseModel):
    id: int
    workflow_id: int
    status: str
    current_step: int
    start_time: datetime
    end_time: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True)


class TimelineItem(BaseModel):
    id: str
    content: str
    start: datetime
    end: Optional[datetime] = None
    status: str
    group: Optional[str] = None


class BulkJobUpdate(BaseModel):
    job_ids: List[str]


class DashboardSummary(BaseModel):
    total_jobs: int
    running_jobs: int
    successful_runs: int
    failed_runs: int


class ProcessExecutionLogInfo(BaseModel):
    id: str
    job_id: Optional[str] = None
    workflow_run_id: Optional[int] = None
    command: str
    exit_code: Optional[int] = None
    stdout: Optional[str] = None
    stderr: Optional[str] = None
    start_time: datetime
    end_time: Optional[datetime] = None
    status: str
    model_config = ConfigDict(from_attributes=True)


class ErrorResponse(BaseModel):
    detail: str


class UnifiedJobItem(BaseModel):
    id: str
    type: str  # 'job' or 'workflow'
    name: str
    description: Optional[str] = None
    is_enabled: bool
    schedule: Optional[str]
    next_run_time: Optional[datetime] = None
    status: str  # 'enabled', 'disabled', 'paused'


# --- Schemas for Email Tasks ---
# Note: EmailJobParams is now the primary schema for creating email jobs.
# These schemas below are for specific, structured notification types.


class NotificationEmailParams(BaseModel):
    subject: str = Field(..., min_length=1, description="Email subject")
    main_message: str = Field(..., min_length=1, description="Main message content for the email body")
    to_email: EmailStr = Field("admin@example.com", description="Recipient's email address (defaults to admin)")
    details: Optional[Dict[str, str]] = Field(None, description="Key-value pairs for a details table in the email")
    error_message: Optional[str] = Field(None, description="Error message to display prominently")
    error_details: Optional[str] = Field(None, description="Detailed error information (e.g., traceback)")
    call_to_action_url: Optional[HttpUrl] = Field(None, description="URL for a call-to-action button")
    call_to_action_text: Optional[str] = Field(None, description="Text for the call-to-action button")
    recipient_name: Optional[str] = Field(None, description="Name for the email greeting (e.g., 'Dear [Name]')")
    image_paths: Optional[List[str]] = Field(None, description="List of image file paths to attach")


class TaskFailureNotificationParams(BaseModel):
    task_id: str = Field(..., min_length=1, description="ID of the failed task")
    error_message: str = Field(..., min_length=1, description="Concise error message for the failure")
    error_details: Optional[str] = Field(None, description="Detailed error information (e.g., traceback)")
    recipient_email: EmailStr = Field("admin@example.com", description="Recipient's email address (defaults to admin)")
    log_url: Optional[HttpUrl] = Field(None, description="URL to the task's log for more details")


# --- Schemas for Discoverable Tasks ---


class AvailableTaskParameter(BaseModel):
    name: str
    type: str
    required: bool
    label: str
    description: Optional[str] = None


class AvailableTask(BaseModel):
    id: str
    name: str
    task_type: str
    description: str
    parameters: List["AvailableTaskParameter"]
    module: Optional[str] = None
    function: Optional[str] = None
