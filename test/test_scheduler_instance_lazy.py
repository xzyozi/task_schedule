"""スケジューラを import 時には作らず、最初に使うときに作ることのテスト（Issue #34）。

実際のデータベース（jobs.sqlite）に触れないよう、ジョブストアはメモリ上のものに差し替える。
"""

from typing import Any, Dict, List

from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.background import BackgroundScheduler
import pytest

from modules.scheduler import scheduler_instance


@pytest.fixture(autouse=True)
def isolated_scheduler_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """アプリが作った共有のスケジューラに影響しないよう、未作成の状態にし、ジョブストアも差し替える。"""
    monkeypatch.setattr(scheduler_instance, "_scheduler", None)
    monkeypatch.setattr(scheduler_instance, "SQLAlchemyJobStore", lambda url: MemoryJobStore())


def test_module_has_no_scheduler_created_at_import() -> None:
    """import しただけでは、スケジューラやジョブストアのオブジェクトが、モジュールの属性として作られない。"""
    for name in ("scheduler", "jobstores", "executors", "job_defaults"):
        assert not hasattr(scheduler_instance, name), name


def test_get_scheduler_creates_it_once_and_returns_the_same_object() -> None:
    first = scheduler_instance.get_scheduler()
    second = scheduler_instance.get_scheduler()

    assert isinstance(first, BackgroundScheduler)
    assert first is second


def test_create_scheduler_resolves_the_job_store_url_when_it_is_called(monkeypatch: pytest.MonkeyPatch) -> None:
    """ジョブストアの接続先は、import 時ではなく、作成する時点の設定から決まる。"""
    urls: List[str] = []

    def recording_job_store(url: str) -> MemoryJobStore:
        urls.append(url)
        return MemoryJobStore()

    monkeypatch.setattr(scheduler_instance, "SQLAlchemyJobStore", recording_job_store)
    monkeypatch.setattr(
        type(scheduler_instance.settings), "DATABASE_URL", property(lambda self: "sqlite:///first-use.sqlite")
    )
    assert urls == []

    scheduler_instance.create_scheduler()

    assert urls == ["sqlite:///first-use.sqlite"]


def test_create_scheduler_passes_the_default_job_options(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: Dict[str, Any] = {}

    class RecordingScheduler:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(scheduler_instance, "BackgroundScheduler", RecordingScheduler)

    scheduler_instance.create_scheduler()

    # 同一ジョブの重複実行を防ぎ、過ぎた予定は1回にまとめる（TSK-ADR-001 2.5、2.6 節）
    assert captured["job_defaults"] == {"coalesce": True, "max_instances": 1}
    assert captured["timezone"] == "UTC"


def test_shutdown_does_not_create_a_scheduler() -> None:
    scheduler_instance.shutdown_scheduler()

    assert scheduler_instance._scheduler is None


def test_shutdown_stops_a_running_scheduler() -> None:
    scheduler = scheduler_instance.get_scheduler()
    scheduler.start(paused=True)
    assert scheduler.running

    scheduler_instance.shutdown_scheduler()

    assert not scheduler.running
