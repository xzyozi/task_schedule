from dotenv import load_dotenv

load_dotenv()

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from core import database, instance_lock
from core.auth import verify_api_key
from core.config import settings
from modules.scheduler import job_sync, loader, scheduler_instance, schema_migration, system_jobs
from modules.scheduler.router import router as scheduler_router
from util import logger_util
from util.config_util import config
from webgui.router import router as webgui_router

logger_util.setup_logging(log_file_path=str(config.log_file_path), enable_file=not logger_util.is_dev_reload())
logger = logger_util.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # 起動時の処理順序は TSK-BD-001 4.1 節「起動時の処理順序」に従う
    logger.info("Application startup...")
    scheduler_instance.init_default_timezone()
    instance_lock.acquire(settings.DATABASE_URL, config.scheduler_lock_dir)
    try:
        database.init_db()
        database.Base.metadata.create_all(bind=database.engine)
        if database.engine is None:
            raise RuntimeError("Database engine is not initialized.")
        schema_migration.ensure_job_definition_columns(database.engine)
        schema_migration.ensure_workflow_columns(database.engine)
        system_jobs.sync_system_jobs_from_yaml(config.system_jobs_file)
        scheduler_instance.start_scheduler()
        job_sync.reconcile_jobs_from_db()
        loader.sync_workflows_from_db()
        yield
    finally:
        logger.info("Application shutdown...")
        scheduler_instance.shutdown_scheduler()
        instance_lock.release()


app = FastAPI(title="Task Scheduler API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[config.webgui_base_url],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="src/webgui/static"), name="static")

app.include_router(scheduler_router, dependencies=[Depends(verify_api_key)])
app.include_router(webgui_router)


if __name__ == "__main__":
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description="Task Scheduler server.")
    # ファイル変更による自動再起動は開発時だけに使う（TSK-ADR-001 2.4 節）
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload on file changes (development only).")
    args = parser.parse_args()

    if args.reload:
        # 子プロセスもファイルへ出力しないよう、起動前に伝える
        logger_util.mark_dev_reload()

    uvicorn.run(
        "main:app",
        host=config.api_host,
        port=config.api_port,
        reload=args.reload,
        reload_includes=["*.yaml"] if args.reload else None,
    )
