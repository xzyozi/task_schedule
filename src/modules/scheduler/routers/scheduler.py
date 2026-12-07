from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from apscheduler.jobstores.base import JobLookupError
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from core.database import get_db
from modules.scheduler import job_sync, scheduler_instance, schemas, service
from modules.scheduler.service import job_definition_service
from util import logger_util, time_util

logger = logger_util.get_logger(__name__)

router = APIRouter()


@router.get("/scheduler/jobs", response_model=List[schemas.Job], tags=["Scheduler Control"])
def get_scheduled_jobs(db: Session = Depends(get_db)) -> List[schemas.Job]:
    try:
        return service.get_scheduled_jobs_info(db)
    except Exception as e:
        logger.error(f"Error fetching scheduled jobs: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch scheduled jobs")


def _normalize_until(until: Optional[datetime]) -> Optional[datetime]:
    """
    再開日時を UTC にそろえる。タイムゾーンのない日時は、起動時の既定のタイムゾーンで解釈する。
    過去の日時は受け付けない（TSK-BD-001 4.1 節「一時停止と自動再開」）。
    """
    if until is None:
        return None
    if until.tzinfo is None:
        until = until.replace(tzinfo=ZoneInfo(scheduler_instance.get_default_timezone()))
    until_utc = job_sync.to_utc(until)
    if until_utc <= time_util.get_current_utc_time():
        raise HTTPException(status_code=400, detail="'until' must be a future date and time.")
    return until_utc


# 注意: 一括操作の /bulk/ の経路は、{job_id} を含む経路より前に登録する。
# FastAPI は登録された順に照合するため、後ろに置くと /scheduler/jobs/bulk/pause が
# job_id が "bulk" の 1 件の操作として扱われ、404 になる。
@router.post("/scheduler/jobs/bulk/pause", tags=["Scheduler Control"])
def pause_bulk_scheduled_jobs(payload: schemas.BulkJobUpdate, db: Session = Depends(get_db)) -> Dict[str, Any]:
    if not payload.job_ids:
        raise HTTPException(status_code=400, detail="No job IDs provided")
    try:
        result = service.pause_bulk_scheduled_jobs(db, payload.job_ids)
        if result["failed"]:
            return {"message": "Partial success", "paused": result["paused"], "failed": result["failed"]}
        return {"message": "All selected jobs paused successfully."}
    except Exception as e:
        logger.error(f"Error during bulk pause of jobs: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to pause jobs")


@router.post("/scheduler/jobs/bulk/resume", tags=["Scheduler Control"])
def resume_bulk_scheduled_jobs(payload: schemas.BulkJobUpdate, db: Session = Depends(get_db)) -> Dict[str, Any]:
    if not payload.job_ids:
        raise HTTPException(status_code=400, detail="No job IDs provided")
    try:
        result = service.resume_bulk_scheduled_jobs(db, payload.job_ids)
        if result["failed"]:
            return {"message": "Partial success", "resumed": result["resumed"], "failed": result["failed"]}
        return {"message": "All selected jobs resumed successfully."}
    except Exception as e:
        logger.error(f"Error during bulk resume of jobs: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to resume jobs")


@router.post("/scheduler/jobs/{job_id}/pause", tags=["Scheduler Control"])
def pause_scheduled_job(
    job_id: str,
    until: Optional[datetime] = Query(
        None, description="一時停止を自動で解除する日時（ISO 8601）。省略すると、再開の操作まで一時停止を続ける。"
    ),
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    until_utc = _normalize_until(until)
    try:
        service.set_job_paused(db, job_id, paused=True, until=until_utc)
    except JobLookupError:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    if until_utc is not None:
        return {"message": f"Job '{job_id}' paused until {until_utc.isoformat()}."}
    return {"message": f"Job '{job_id}' paused successfully."}


@router.post("/scheduler/jobs/{job_id}/resume", tags=["Scheduler Control"])
def resume_scheduled_job(job_id: str, db: Session = Depends(get_db)) -> Dict[str, str]:
    try:
        service.set_job_paused(db, job_id, paused=False)
        return {"message": f"Job '{job_id}' resumed successfully."}
    except JobLookupError:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")


@router.post("/scheduler/jobs/{job_id}/run", tags=["Scheduler Control"])
def run_scheduled_job_immediately(job_id: str, db: Session = Depends(get_db)) -> Dict[str, str]:
    job_def = job_definition_service.get(db, id=job_id)
    if job_def is not None:
        # 一時停止や次回実行時刻を変えないよう、1回限りの別のジョブとして実行する
        job_sync.run_now(scheduler_instance.get_scheduler(), job_def)
        return {"message": f"Job '{job_id}' scheduled for immediate execution."}
    try:
        scheduler_instance.get_scheduler().modify_job(job_id, next_run_time=time_util.get_current_utc_time())
        return {"message": f"Job '{job_id}' scheduled for immediate execution."}
    except JobLookupError:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
