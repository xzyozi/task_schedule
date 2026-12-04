"""起動時の既定タイムゾーンの決定のテスト（Issue #48、TSK-ADR-001 2.7 節）。"""

from typing import Optional

import pytest

from modules.scheduler import scheduler_instance
from util.config_util import AppConfig


@pytest.fixture(autouse=True)
def reset_default_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler_instance, "_default_timezone", None)


def _configured(monkeypatch: pytest.MonkeyPatch, value: Optional[str]) -> None:
    monkeypatch.setattr(AppConfig, "scheduler_timezone", property(lambda self: value))


def test_configured_timezone_takes_precedence_over_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured(monkeypatch, "Asia/Tokyo")
    monkeypatch.setattr(scheduler_instance, "_detect_server_timezone", lambda: "Europe/Paris")

    assert scheduler_instance.init_default_timezone() == "Asia/Tokyo"


def test_server_timezone_is_used_when_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured(monkeypatch, None)
    monkeypatch.setattr(scheduler_instance, "_detect_server_timezone", lambda: "Europe/Paris")

    assert scheduler_instance.init_default_timezone() == "Europe/Paris"


def test_falls_back_to_utc_when_the_server_timezone_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured(monkeypatch, None)
    monkeypatch.setattr(scheduler_instance, "_detect_server_timezone", lambda: None)

    assert scheduler_instance.init_default_timezone() == "UTC"


def test_invalid_configured_timezone_stops_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured(monkeypatch, "Mars/Olympus")

    with pytest.raises(ValueError, match="Mars/Olympus"):
        scheduler_instance.init_default_timezone()


def test_default_timezone_is_decided_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured(monkeypatch, "Asia/Tokyo")
    assert scheduler_instance.get_default_timezone() == "Asia/Tokyo"

    # 起動後に設定が変わっても、次の起動までは変わらない
    _configured(monkeypatch, "Europe/Paris")
    assert scheduler_instance.get_default_timezone() == "Asia/Tokyo"


def test_detect_server_timezone_returns_the_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tzlocal.get_localzone_name", lambda: "Asia/Tokyo")

    assert scheduler_instance._detect_server_timezone() == "Asia/Tokyo"


def test_detect_server_timezone_ignores_unknown_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tzlocal.get_localzone_name", lambda: "Not/AZone")

    assert scheduler_instance._detect_server_timezone() is None


def test_detect_server_timezone_returns_none_when_detection_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> str:
        raise RuntimeError("cannot detect")

    monkeypatch.setattr("tzlocal.get_localzone_name", fail)

    assert scheduler_instance._detect_server_timezone() is None
