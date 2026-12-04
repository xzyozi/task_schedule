"""スケジューラの多重起動を防ぐロックのテスト（Issue #48、TSK-ADR-001 2.4 節）。"""

import os
from pathlib import Path
import subprocess
import sys
from typing import Generator

import pytest

from core import instance_lock

SRC_DIR = Path(__file__).parent.parent / "src"
DATABASE_URL = "postgresql://user:secret-password@db.example.com:5432/app"

# 別のプロセスで同じロックを取得しようとし、取得できなかったときだけ終了コード 42 で終わる
CHILD_SCRIPT = """
import sys
from pathlib import Path
from core import instance_lock

try:
    instance_lock.acquire(sys.argv[1], Path(sys.argv[2]))
except instance_lock.SchedulerAlreadyRunningError:
    sys.exit(42)
instance_lock.release()
sys.exit(0)
"""


@pytest.fixture(autouse=True)
def clean_lock_state() -> Generator[None, None, None]:
    """ロックの状態はモジュール全体で共有されるため、テストの前後で解放しておく。"""
    yield
    while instance_lock._lock_file is not None:
        instance_lock.release()


def _try_acquire_in_other_process(lock_dir: Path) -> int:
    env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
    result = subprocess.run(
        [sys.executable, "-c", CHILD_SCRIPT, DATABASE_URL, str(lock_dir)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result.returncode


def test_lock_file_name_does_not_expose_the_connection_string(tmp_path: Path) -> None:
    path = instance_lock.lock_path(DATABASE_URL, tmp_path)

    assert path.parent == tmp_path
    assert "secret-password" not in path.name
    assert "db.example.com" not in path.name


def test_lock_file_name_depends_on_the_database(tmp_path: Path) -> None:
    assert instance_lock.lock_path(DATABASE_URL, tmp_path) == instance_lock.lock_path(DATABASE_URL, tmp_path)
    assert instance_lock.lock_path(DATABASE_URL, tmp_path) != instance_lock.lock_path("sqlite:///other.db", tmp_path)


def test_same_process_can_acquire_repeatedly_and_release_in_order(tmp_path: Path) -> None:
    instance_lock.acquire(DATABASE_URL, tmp_path)
    instance_lock.acquire(DATABASE_URL, tmp_path)

    instance_lock.release()
    # 1 回目の解放では、まだロックを持っている
    assert instance_lock._lock_file is not None

    instance_lock.release()
    assert instance_lock._lock_file is None


def test_other_process_cannot_acquire_while_locked(tmp_path: Path) -> None:
    instance_lock.acquire(DATABASE_URL, tmp_path)

    assert _try_acquire_in_other_process(tmp_path) == 42


def test_other_process_can_acquire_after_release(tmp_path: Path) -> None:
    instance_lock.acquire(DATABASE_URL, tmp_path)
    instance_lock.release()

    assert _try_acquire_in_other_process(tmp_path) == 0


def test_release_without_acquire_is_harmless() -> None:
    instance_lock.release()
    assert instance_lock._lock_file is None
