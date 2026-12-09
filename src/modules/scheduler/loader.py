from apscheduler.jobstores.base import JobLookupError
from apscheduler.triggers.cron import CronTrigger

from core import database
from modules.scheduler import models, scheduler_instance
from util import logger_util

logger = logger_util.get_logger(__name__)

# ジョブ定義の反映は job_sync、jobs.yaml のシステムジョブの反映は system_jobs が担当する
# （TSK-ADR-001）。このモジュールはワークフローのスケジュールだけを扱う。


def schedule_workflow(workflow: models.Workflow) -> None:
    """
    Schedules a workflow as a single job in APScheduler.
    The job will call the run_workflow executor.
    """
    logger.info(f"Attempting to schedule workflow '{workflow.name}' (ID: {workflow.id}).")
    job_id = f"workflow_{workflow.id}"

    if not workflow.is_enabled or not workflow.schedule:
        logger.warning(
            f"Workflow '{workflow.name}' is disabled or has no schedule. Removing from scheduler if present."
        )
        try:
            scheduler_instance.get_scheduler().remove_job(job_id)
        except JobLookupError:
            pass
        return

    try:
        logger.info(f"Parsing schedule for workflow '{workflow.name}': '{workflow.schedule}'")
        cron_parts = workflow.schedule.split()
        if len(cron_parts) != 5:
            logger.error(
                f"Invalid cron string format for workflow '{workflow.name}'. Expected 5 parts, got {len(cron_parts)}."
            )
            return

        minute, hour, day, month, day_of_week = cron_parts

        # cron は、ワークフローに保存した地域名で解釈する（TSK-DD-001）
        trigger = CronTrigger(
            minute=minute,
            hour=hour,
            day=day,
            month=month,
            day_of_week=day_of_week,
            timezone=workflow.timezone or "UTC",
        )
        scheduler_instance.get_scheduler().add_job(
            "modules.scheduler.job_executors:run_workflow",
            trigger=trigger,
            args=[workflow.id],
            id=job_id,
            replace_existing=True,
            misfire_grace_time=3600,
            max_instances=1,
            jobstore="default",
        )
        logger.info(f"Scheduled workflow '{workflow.name}' with job ID '{job_id}'.")
    except Exception as e:
        logger.error(f"Failed to schedule workflow '{workflow.name}': {e}", exc_info=True)


def sync_workflows_from_db() -> None:
    """
    Loads all enabled workflows from the database and schedules them.
    """
    logger.info("Syncing workflows from database...")
    with database.session_scope() as db:
        workflows = db.query(models.Workflow).filter(models.Workflow.is_enabled.is_(True)).all()
        for wf in workflows:
            schedule_workflow(wf)


def remove_workflow_job(workflow_id: int) -> None:
    """Removes a workflow job from the scheduler."""
    job_id = f"workflow_{workflow_id}"
    try:
        scheduler_instance.get_scheduler().remove_job(job_id)
        logger.info(f"Removed scheduled job for workflow {workflow_id}.")
    except JobLookupError:
        pass  # It's fine if it doesn't exist
