from contextlib import contextmanager
import logging
from typing import Any, Generator, Iterator, Optional

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from tenacity import after_log, before_log, retry, retry_if_exception_type, stop_after_attempt, wait_fixed

from core.config import settings

logger = logging.getLogger(__name__)

Base = declarative_base()

engine: Optional[Engine] = None
SessionLocal: Optional[sessionmaker] = None


@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection: Any, connection_record: Any) -> None:
    """Enables WAL mode for SQLite databases to improve concurrency."""
    # This check is to ensure this pragma is only set for SQLite databases
    if dbapi_connection.__class__.__module__ == "sqlite3":
        try:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.close()
            logger.info("SQLite journal_mode set to WAL.")
        except Exception as e:
            logger.warning(f"Could not set journal_mode to WAL: {e}")


@retry(
    wait=wait_fixed(3),
    stop=stop_after_attempt(5),
    before=before_log(logger, logging.INFO),
    after=after_log(logger, logging.WARNING),
    reraise=True,
    retry=retry_if_exception_type(OperationalError),
)
def _create_engine_with_retries() -> Engine:
    logger.info("Attempting to connect to the database...")
    # check_same_thread / timeout は SQLite 専用の引数。PostgreSQL 等に渡すと接続に失敗する。
    connect_args: dict[str, Any] = {}
    if settings.DATABASE_URL.startswith("sqlite"):
        connect_args = {"check_same_thread": False, "timeout": 15}
    new_engine = create_engine(settings.DATABASE_URL, connect_args=connect_args)
    # create_engine は遅延接続のため、ここで接続確認しないと retry が機能しない。
    with new_engine.connect():
        pass
    return new_engine


def init_db() -> None:
    global engine, SessionLocal
    if engine is None:
        logger.info("Initializing database...")
        try:
            engine = _create_engine_with_retries()
            SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
            logger.info("Database initialized successfully.")
        except Exception as e:
            logger.critical(f"Failed to initialize database: {e}", exc_info=True)
            raise


@contextmanager
def session_scope() -> Iterator[Session]:
    """
    FastAPI の依存性注入を使わない処理（スケジューラから呼ばれるジョブなど）で使う DB セッション。
    with を抜けると必ずセッションを閉じる。commit は呼び出し側で行う。
    """
    generator = get_db()
    session = next(generator)
    try:
        yield session
    finally:
        generator.close()


def get_db() -> Generator[Session, None, None]:
    if SessionLocal is None:
        init_db()

    if SessionLocal is None:
        raise RuntimeError("Database could not be initialized.")

    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
