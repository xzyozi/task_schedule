"""
jobs.yaml で定義したシステムジョブを、ジョブ定義のテーブルへ反映する。

TSK-ADR-001 2.3 節と TSK-FT-002 3 章の方針に従う。
- 起動時に、テーブルのシステムジョブを YAML に合わせる（追加・更新・削除）。
- 一時停止の状態は、YAML を反映し直しても保つ。
- ファイルが読めない場合は、システムジョブを一切変更しない。
"""

from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from pydantic import ValidationError
from sqlalchemy.orm import Session
import yaml

from core import database
from util import logger_util

from . import models, schemas, service

logger = logger_util.get_logger(__name__)

# job_type ごとに、YAML からそのまま task_parameters に渡す項目
_SHELL_KEYS = ("command", "cwd", "env", "timeout")
_EMAIL_KEYS = ("to_email", "subject", "template_name", "template_context", "body", "body_type", "image_paths")
_PYTHON_OPTIONAL_KEYS = ("cwd", "timeout")


def _split_func(func: str) -> List[str]:
    """'module:function' を分割する。互換のため 'module.function' も受け付ける。"""
    if ":" in func:
        module, function = func.rsplit(":", 1)
    elif "." in func:
        module, function = func.rsplit(".", 1)
    else:
        raise ValueError(f"Invalid func '{func}'. Use the 'module:function' format.")
    if not module or not function:
        raise ValueError(f"Invalid func '{func}'. Use the 'module:function' format.")
    return [module, function]


def _task_parameters(entry: Dict[str, Any]) -> Dict[str, Any]:
    job_type = entry.get("job_type")
    if job_type == "python":
        func = entry.get("func")
        if not func:
            raise ValueError("'func' is required for python jobs.")
        module, function = _split_func(str(func))
        params: Dict[str, Any] = {
            "task_type": "python",
            "module": module,
            "function": function,
            "args": entry.get("args") or [],
            "kwargs": entry.get("kwargs") or {},
        }
        params.update({key: entry[key] for key in _PYTHON_OPTIONAL_KEYS if key in entry})
        return params
    if job_type == "shell":
        return {"task_type": "shell", **{key: entry[key] for key in _SHELL_KEYS if key in entry}}
    if job_type == "email":
        return {"task_type": "email", **{key: entry[key] for key in _EMAIL_KEYS if key in entry}}
    raise ValueError(f"Unsupported job_type '{job_type}'. Use python, shell or email.")


def to_job_create(entry: Dict[str, Any]) -> schemas.JobCreate:
    """YAML の1件を、ジョブ作成スキーマに変換する。不正な場合は ValueError か ValidationError を送出する。"""
    job_id = str(entry["id"])
    data: Dict[str, Any] = {
        "id": job_id,
        "name": entry.get("name") or job_id,
        "description": entry.get("description"),
        "is_enabled": entry.get("is_enabled", True),
        "trigger": entry.get("trigger"),
        "task_parameters": _task_parameters(entry),
    }
    for key in ("max_instances", "coalesce", "misfire_grace_time"):
        if key in entry:
            data[key] = entry[key]
    return schemas.JobCreate.model_validate(data)


def _load_entries(path: Path) -> Optional[List[Any]]:
    """YAML を読む。読めない場合は None を返す（呼び出し側はシステムジョブを変更しない）。"""
    if not path.exists():
        logger.warning(f"System jobs file not found: {path}. System jobs are left unchanged.")
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            loaded = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        logger.error(f"Failed to read system jobs file {path}: {e}. System jobs are left unchanged.")
        return None
    if loaded is None:
        return []
    if not isinstance(loaded, list):
        logger.error(f"System jobs file {path} must contain a list of jobs. System jobs are left unchanged.")
        return None
    return loaded


def sync_system_jobs(db: Session, path: Path) -> None:
    """テーブルのシステムジョブを YAML に合わせる。"""
    entries = _load_entries(path)
    if entries is None:
        return

    defined_ids: Set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("id"):
            logger.error(f"Skipped a system job without 'id' in {path}.")
            continue
        job_id = str(entry["id"])
        # 定義が誤っていても、既存のジョブを削除しないよう ID は記録しておく
        defined_ids.add(job_id)
        try:
            job_in = to_job_create(entry)
        except (ValidationError, ValueError, TypeError) as e:
            logger.error(f"Skipped invalid system job '{job_id}' in {path}: {e}")
            continue

        existing = service.job_definition_service.get(db, id=job_id)
        if existing is None:
            service.create_job_from_schema(db, job_in=job_in, source=service.SYSTEM_JOB_SOURCE)
            logger.info(f"Created system job '{job_id}'.")
            continue

        if not service.is_system_job(existing):
            logger.warning(f"Job '{job_id}' is defined in {path}. The existing job is now treated as a system job.")
        # 定義だけを YAML に合わせ、一時停止の状態は保つ
        for column, value in service.job_definition_columns(job_in).items():
            setattr(existing, column, value)
        existing.source = service.SYSTEM_JOB_SOURCE
        db.add(existing)
        db.commit()

    query = db.query(models.JobDefinition).filter(models.JobDefinition.source == service.SYSTEM_JOB_SOURCE)
    if defined_ids:
        query = query.filter(models.JobDefinition.id.notin_(defined_ids))
    stale = query.all()
    for job_def in stale:
        logger.info(f"Deleted system job '{job_def.id}' because it was removed from {path}.")
        db.delete(job_def)
    db.commit()


def sync_system_jobs_from_yaml(path: Path) -> None:
    """起動時の反映を、新しい DB セッションで行う。"""
    db = next(database.get_db())
    try:
        sync_system_jobs(db, path)
    finally:
        db.close()
