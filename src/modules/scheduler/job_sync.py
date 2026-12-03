"""
ジョブ定義のテーブル（正本）を、APScheduler のジョブストア（写し）へ反映する。

TSK-ADR-001 2.1、2.2 節と TSK-BD-001 4.1 節の方針に従う。
- 変更は対象のジョブだけに反映し、全件の同期はしない。
- トリガーが変わらなければ、次回実行時刻を保つ。
- 全件照合は起動時に1回だけ行う。
"""

from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set
import uuid

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.base import BaseScheduler
from apscheduler.triggers.base import BaseTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.orm import Session

from core import database
from util import logger_util, time_util

from . import models, scheduler_instance

logger = logger_util.get_logger(__name__)

SCHEDULED_JOB_FUNC = "modules.scheduler.job_executors:run_scheduled_job"
AUTO_RESUME_FUNC = "modules.scheduler.job_sync:auto_resume_job"

WORKFLOW_JOB_PREFIX = "workflow_"
RESUME_JOB_PREFIX = "__resume__"
RETRY_JOB_PREFIX = "__retry__"
MANUAL_JOB_PREFIX = "__manual__"

CRON_FIELDS = ("year", "month", "day", "week", "day_of_week", "hour", "minute", "second")
INTERVAL_FIELDS = ("weeks", "days", "hours", "minutes", "seconds")


def resume_job_id(job_id: str) -> str:
    return f"{RESUME_JOB_PREFIX}{job_id}"


def retry_job_id(job_id: str) -> str:
    return f"{RETRY_JOB_PREFIX}{job_id}"


def to_utc(value: datetime) -> datetime:
    """DB から読んだタイムゾーンなしの日時は UTC とみなし、UTC の aware な日時にそろえる。"""
    return time_util.ensure_aware(value).astimezone(timezone.utc)


def build_trigger(trigger_type: str, trigger_config: Optional[Dict[str, Any]]) -> BaseTrigger:
    """ジョブ定義のトリガー設定から APScheduler のトリガーを作る。"""
    config = trigger_config or {}
    tz = config.get("timezone") or scheduler_instance.get_default_timezone()
    if trigger_type == "cron":
        fields = {name: config[name] for name in CRON_FIELDS if config.get(name) not in (None, "")}
        return CronTrigger(timezone=tz, **fields)
    if trigger_type == "interval":
        intervals = {name: int(config.get(name) or 0) for name in INTERVAL_FIELDS}
        return IntervalTrigger(timezone=tz, **intervals)
    raise ValueError(f"Unsupported trigger type: {trigger_type}")


def same_trigger(current: Any, desired: BaseTrigger) -> bool:
    """
    スケジューラ上のトリガーと、定義から作ったトリガーが同じ予定を表すかを判定する。

    interval の開始時刻は、トリガーを作った時刻から決まるため比較しない。
    """
    if type(current) is not type(desired):
        return False
    if str(getattr(current, "timezone", None)) != str(getattr(desired, "timezone", None)):
        return False
    if getattr(current, "jitter", None) != getattr(desired, "jitter", None):
        return False
    if getattr(current, "end_date", None) != getattr(desired, "end_date", None):
        return False
    if isinstance(desired, CronTrigger):
        current_fields = [str(field) for field in current.fields]
        desired_fields = [str(field) for field in desired.fields]
        return current_fields == desired_fields and current.start_date == desired.start_date
    if isinstance(desired, IntervalTrigger):
        return bool(current.interval == desired.interval)
    return False


def build_job_kwargs(job_def: models.JobDefinition) -> Dict[str, Any]:
    """定周期実行の関数に渡す引数。executor は task_type を含む task_params を検証する。"""
    task_params = dict(job_def.task_parameters or {})
    task_params["task_type"] = job_def.task_type
    return {"job_id": job_def.id, "task_type": job_def.task_type, "task_params": task_params}


def should_run(job_def: models.JobDefinition) -> bool:
    """有効かつ一時停止していないジョブだけを実行予定にする。"""
    return bool(job_def.is_enabled) and not bool(job_def.is_paused)


def _remove_if_exists(scheduler: BaseScheduler, job_id: str) -> None:
    try:
        scheduler.remove_job(job_id)
    except JobLookupError:
        pass


def _apply_resume_schedule(scheduler: BaseScheduler, job_def: models.JobDefinition) -> None:
    """一時停止に再開日時がある場合だけ、1回限りの再開用ジョブを置く。"""
    rid = resume_job_id(job_def.id)
    if job_def.is_paused and job_def.paused_until is not None:
        scheduler.add_job(
            AUTO_RESUME_FUNC,
            trigger="date",
            run_date=to_utc(job_def.paused_until),
            args=[job_def.id],
            id=rid,
            name=f"Resume {job_def.id}",
            replace_existing=True,
            misfire_grace_time=None,
            coalesce=True,
        )
    else:
        _remove_if_exists(scheduler, rid)


def apply_job(scheduler: BaseScheduler, job_def: models.JobDefinition) -> None:
    """1件のジョブ定義をスケジューラに反映する。"""
    desired_trigger = build_trigger(job_def.trigger_type, job_def.trigger_config)
    options: Dict[str, Any] = {
        "func": SCHEDULED_JOB_FUNC,
        "kwargs": build_job_kwargs(job_def),
        "name": job_def.name or job_def.id,
        "max_instances": job_def.max_instances,
        "coalesce": job_def.coalesce,
        "misfire_grace_time": job_def.misfire_grace_time,
    }
    run = should_run(job_def)

    existing = scheduler.get_job(job_def.id)
    if existing is not None and same_trigger(existing.trigger, desired_trigger):
        # トリガーが同じなら、次回実行時刻を保ったまま属性だけを更新する
        scheduler.modify_job(job_def.id, **options)
        if not run and existing.next_run_time is not None:
            scheduler.pause_job(job_def.id)
        elif run and existing.next_run_time is None:
            scheduler.resume_job(job_def.id)
    else:
        # 新規、またはトリガーが変わったジョブは、反映した時点を起点に次回実行時刻を決め直す
        extra: Dict[str, Any] = {} if run else {"next_run_time": None}
        scheduler.add_job(trigger=desired_trigger, id=job_def.id, replace_existing=True, **options, **extra)

    _apply_resume_schedule(scheduler, job_def)


def remove_job(scheduler: BaseScheduler, job_id: str) -> None:
    """ジョブと、そのジョブの再開用・再試行用のジョブをスケジューラから外す。"""
    for scheduled_id in (job_id, resume_job_id(job_id), retry_job_id(job_id)):
        _remove_if_exists(scheduler, scheduled_id)


def set_paused(
    scheduler: BaseScheduler,
    db: Session,
    job_def: models.JobDefinition,
    paused: bool,
    until: Optional[datetime] = None,
) -> models.JobDefinition:
    """一時停止の状態をテーブルに記録してから、スケジューラに反映する。"""
    job_def.is_paused = paused
    job_def.paused_until = to_utc(until) if paused and until is not None else None
    db.add(job_def)
    db.commit()
    db.refresh(job_def)
    apply_job(scheduler, job_def)
    return job_def


def run_now(scheduler: BaseScheduler, job_def: models.JobDefinition) -> str:
    """
    ジョブを1回だけすぐに実行する。

    一時停止や次回実行時刻を変えないよう、元のジョブとは別の1回限りのジョブとして実行する。
    即時実行は再試行しない（TSK-BD-001 8 章）。
    """
    # 再起動をまたいで未実行の即時実行が残っていても重ならないよう、ランダムな識別子にする
    manual_id = f"{MANUAL_JOB_PREFIX}{job_def.id}_{uuid.uuid4().hex[:8]}"
    kwargs = build_job_kwargs(job_def)
    kwargs["allow_retry"] = False
    scheduler.add_job(
        SCHEDULED_JOB_FUNC,
        trigger="date",
        run_date=time_util.get_current_utc_time(),
        kwargs=kwargs,
        id=manual_id,
        name=f"Manual run {job_def.id}",
        misfire_grace_time=None,
    )
    return manual_id


def auto_resume_job(job_id: str) -> None:
    """再開日時に到達した一時停止を解除する。再開用のジョブから呼ばれる。"""
    db = next(database.get_db())
    try:
        job_def = db.get(models.JobDefinition, job_id)
        if job_def is None or not job_def.is_paused:
            return
        set_paused(scheduler_instance.scheduler, db, job_def, paused=False)
        logger.info(f"Job '{job_id}' was resumed automatically.")
    finally:
        db.close()


def _owner_job_id(scheduled_id: str) -> Optional[str]:
    """内部用ジョブの識別子から、元のジョブ定義の ID を取り出す。内部用でなければ None を返す。"""
    for prefix in (RESUME_JOB_PREFIX, RETRY_JOB_PREFIX):
        if scheduled_id.startswith(prefix):
            return scheduled_id[len(prefix) :]
    if scheduled_id.startswith(MANUAL_JOB_PREFIX):
        return scheduled_id[len(MANUAL_JOB_PREFIX) :].rsplit("_", 1)[0]
    return None


def reconcile_jobs(scheduler: BaseScheduler, db: Session) -> None:
    """
    テーブルとスケジューラの全件照合。起動時に1回だけ呼ぶ。

    - テーブルの各ジョブを反映する。再開日時を過ぎた一時停止は解除する。
    - テーブルにないジョブを、スケジューラから削除する。ワークフローのジョブは対象外。
    """
    now = time_util.get_current_utc_time()
    job_ids: Set[str] = set()
    for job_def in db.query(models.JobDefinition).all():
        job_ids.add(job_def.id)
        if job_def.is_paused and job_def.paused_until is not None and to_utc(job_def.paused_until) <= now:
            job_def.is_paused = False
            job_def.paused_until = None
            db.add(job_def)
            db.commit()
            logger.info(f"Resumed job '{job_def.id}' because its resume time passed while the scheduler was stopped.")
        try:
            apply_job(scheduler, job_def)
        except Exception as e:
            logger.error(f"Failed to apply job '{job_def.id}' to the scheduler: {e}", exc_info=True)

    for scheduled in scheduler.get_jobs():
        scheduled_id = scheduled.id
        if scheduled_id.startswith(WORKFLOW_JOB_PREFIX):
            continue
        owner = _owner_job_id(scheduled_id)
        if owner is None and scheduled_id in job_ids:
            continue
        if owner is not None and owner in job_ids:
            continue
        _remove_if_exists(scheduler, scheduled_id)
        logger.info(f"Removed job '{scheduled_id}' from the scheduler because it has no job definition.")


def reconcile_jobs_from_db() -> None:
    """起動時の全件照合を、新しい DB セッションで行う。"""
    db = next(database.get_db())
    try:
        reconcile_jobs(scheduler_instance.scheduler, db)
    finally:
        db.close()
