"""
スケジューラの多重起動を防ぐプロセス間ロック（TSK-ADR-001 2.4 節、TSK-BD-001 4.1 節）。

接続先 DB ごとにロックファイルを排他ロックする。防げるのは同じマシン上の多重起動だけである。
同じプロセス内では重ねて取得できる（テストで同じプロセス内のアプリを複数回起動するため）。
"""

import hashlib
from pathlib import Path
import sys
import threading
from typing import IO, Optional


class SchedulerAlreadyRunningError(RuntimeError):
    """同じ DB に対して、別のプロセスのスケジューラが既に動いている。"""


_lock = threading.Lock()
_lock_file: Optional[IO[bytes]] = None
_ref_count = 0


def lock_path(database_url: str, lock_dir: Path) -> Path:
    """接続先 DB の URL からロックファイルのパスを決める。URL は認証情報を含むため、ハッシュだけを使う。"""
    digest = hashlib.sha256(database_url.encode("utf-8")).hexdigest()[:16]
    return lock_dir / f"scheduler-{digest}.lock"


def acquire(database_url: str, lock_dir: Path) -> None:
    """ロックを取得する。別のプロセスが保持している場合は SchedulerAlreadyRunningError を送出する。"""
    global _lock_file, _ref_count
    with _lock:
        if _lock_file is not None:
            _ref_count += 1
            return

        lock_dir.mkdir(parents=True, exist_ok=True)
        path = lock_path(database_url, lock_dir)
        handle = open(path, "a+b")
        try:
            _lock_handle(handle)
        except OSError as e:
            handle.close()
            raise SchedulerAlreadyRunningError(
                f"Another scheduler process is already running for this database (lock file: {path})."
            ) from e
        _lock_file = handle
        _ref_count = 1


def release() -> None:
    """ロックを解放する。取得した回数だけ呼ばれたときに、実際に解放する。"""
    global _lock_file, _ref_count
    with _lock:
        if _lock_file is None:
            return
        _ref_count -= 1
        if _ref_count > 0:
            return
        try:
            _unlock_handle(_lock_file)
        except OSError:
            pass
        finally:
            _lock_file.close()
            _lock_file = None
            _ref_count = 0


def _lock_handle(handle: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_handle(handle: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
