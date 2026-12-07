import atexit
import threading
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler

from core.config import settings
from util import logger_util
from util.config_util import config

logger = logger_util.get_logger(__name__)

# 同一ジョブの重複実行を既定で防ぎ、停止中に過ぎた予定は1回にまとめる（TSK-ADR-001 2.5、2.6 節）
JOB_DEFAULTS = {"coalesce": True, "max_instances": 1}

# スケジューラは import 時には作らず、最初に使うときに作る（get_scheduler）。
# import しただけでデータベースの接続先（設定）が決まってしまうのを避ける。
_scheduler: Optional[BackgroundScheduler] = None
_scheduler_lock = threading.Lock()

_default_timezone: Optional[str] = None


def create_scheduler() -> BackgroundScheduler:
    """新しいスケジューラを作る。ジョブストアの接続先は、呼び出した時点の設定から決める。"""
    return BackgroundScheduler(
        jobstores={"default": SQLAlchemyJobStore(url=settings.DATABASE_URL)},
        # ジョブはサブプロセスで実行するため、スレッドプールだけを使う
        executors={"default": ThreadPoolExecutor(20)},
        job_defaults=JOB_DEFAULTS,
        timezone="UTC",
    )


def get_scheduler() -> BackgroundScheduler:
    """アプリで共有するスケジューラを返す。最初に呼ばれたときに作る。"""
    global _scheduler
    with _scheduler_lock:
        if _scheduler is None:
            _scheduler = create_scheduler()
        return _scheduler


def _is_valid_timezone(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def _detect_server_timezone() -> Optional[str]:
    """サーバーのタイムゾーンを地域名（例: Asia/Tokyo）で取得する。判定できなければ None を返す。"""
    try:
        from tzlocal import get_localzone_name

        name = get_localzone_name()
    except Exception as e:
        logger.warning(f"Could not detect the server timezone: {e}")
        return None
    if name and _is_valid_timezone(name):
        return str(name)
    return None


def init_default_timezone() -> str:
    """
    既定のタイムゾーンを決める。起動時に1回だけ呼ぶ（TSK-ADR-001 2.7 節）。

    設定の明示値を優先し、なければサーバーのタイムゾーンを使う。
    明示値が不正な場合は ValueError を送出する。サーバーのタイムゾーンを判定できない場合は UTC を使う。
    """
    global _default_timezone
    configured = config.scheduler_timezone
    if configured:
        if not _is_valid_timezone(configured):
            raise ValueError(f"Invalid scheduler.timezone in config.yaml: '{configured}'")
        _default_timezone = configured
    else:
        detected = _detect_server_timezone()
        if detected is None:
            logger.warning("Falling back to UTC as the default timezone.")
            detected = "UTC"
        _default_timezone = detected
    logger.info(f"Default timezone for new jobs: {_default_timezone}")
    return _default_timezone


def get_default_timezone() -> str:
    """起動時に決めた既定のタイムゾーンを返す。未決定の場合はここで決める。"""
    if _default_timezone is None:
        return init_default_timezone()
    return _default_timezone


def start_scheduler() -> None:
    scheduler = get_scheduler()
    if not scheduler.running:
        logger.info("Starting scheduler...")
        scheduler.start()
        atexit.register(shutdown_scheduler)


def shutdown_scheduler() -> None:
    # 一度も作られていなければ、停止するものがない（終了時に、わざわざ作らない）
    if _scheduler is None:
        return
    try:
        if _scheduler.running:
            _scheduler.shutdown(wait=False)
    except Exception:
        pass
