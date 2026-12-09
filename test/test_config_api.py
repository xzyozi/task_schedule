"""設定画面が使う API のテスト（Issue #21）。

通知設定の保存先は PROJECT_ROOT 直下のファイルのため、テストでは一時ディレクトリへ向ける。
"""

from pathlib import Path
import re
from typing import Any

import pytest

from modules.scheduler import scheduler_instance
from util import config_util
from util.config_util import AppConfig, config

OVERVIEW_KEYS = {"default_timezone", "system_jobs_file", "system_jobs_file_exists"}


@pytest.fixture
def notification_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config_util, "PROJECT_ROOT", tmp_path)
    return tmp_path


def test_overview_returns_startup_default_timezone_and_system_jobs_file(client: Any) -> None:
    response = client.get("/api/config/overview")

    assert response.status_code == 200
    body = response.json()
    assert body["default_timezone"] == scheduler_instance.get_default_timezone()
    assert body["system_jobs_file"] == str(config.system_jobs_file)
    assert body["system_jobs_file_exists"] is config.system_jobs_file.is_file()


def test_overview_reflects_configured_system_jobs_file(
    client: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs_file = tmp_path / "custom_jobs.yaml"
    monkeypatch.setattr(AppConfig, "system_jobs_file", property(lambda self: jobs_file))

    missing = client.get("/api/config/overview").json()
    assert missing["system_jobs_file"] == str(jobs_file)
    assert missing["system_jobs_file_exists"] is False

    jobs_file.write_text("jobs: []\n", encoding="utf-8")
    assert client.get("/api/config/overview").json()["system_jobs_file_exists"] is True


def test_overview_does_not_expose_secrets(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """API キー、DB の接続文字列、メールの認証情報は、設定にあっても応答に含まれない。"""
    secrets = {
        "database_url": "postgresql://dbuser:DB-PASSWORD-VALUE@dbhost/db",
        "smtp_user": "smtp-user-value@example.com",
        "smtp_password": "SMTP-PASSWORD-VALUE",
    }
    monkeypatch.setattr(AppConfig, "database_url", property(lambda self: secrets["database_url"]))
    monkeypatch.setattr(
        AppConfig,
        "email_config",
        property(lambda self: {"smtp_user": secrets["smtp_user"], "smtp_password": secrets["smtp_password"]}),
    )
    monkeypatch.setenv("API_KEY", "API-KEY-VALUE")
    monkeypatch.setenv("EMAIL_SENDER_PASSWORD", secrets["smtp_password"])

    response = client.get("/api/config/overview")

    assert response.status_code == 200
    # 返すキーは許可したものだけ。値にも秘密は含まれない
    assert set(response.json()) == OVERVIEW_KEYS
    for secret in [*secrets.values(), "API-KEY-VALUE", "DB-PASSWORD-VALUE"]:
        assert secret not in response.text


def test_notification_settings_default_when_not_saved(client: Any, notification_root: Path) -> None:
    response = client.get("/api/config/notification-settings")

    assert response.status_code == 200
    assert response.json() == {"email_recipients": "", "webhook_url": ""}


def test_notification_settings_round_trip(client: Any, notification_root: Path) -> None:
    payload = {"email_recipients": "a@example.com, b@example.com", "webhook_url": "https://hooks.example.com/x"}

    saved = client.post("/api/config/notification-settings", json=payload)
    assert saved.status_code == 200

    assert client.get("/api/config/notification-settings").json() == payload
    assert (notification_root / config_util.NOTIFICATION_SETTINGS_FILE).is_file()


def test_settings_js_calls_only_existing_api_paths(client: Any) -> None:
    """settings.js が呼ぶ API のパスは、すべて存在する。存在しない /api/scheduler/pause と /api/jobs_yaml は呼ばない。"""
    text = (Path(__file__).parent.parent / "src" / "webgui" / "static" / "settings.js").read_text(encoding="utf-8")
    paths = client.get("/openapi.json").json()["paths"]

    called = set(re.findall(r"\$\{base\}(/api/[A-Za-z0-9_/\-]+)", text))
    assert called == {"/api/config/overview", "/api/config/notification-settings"}
    for path in called:
        assert path in paths
    assert "/api/scheduler/pause" not in text
    assert "/api/jobs_yaml" not in text
