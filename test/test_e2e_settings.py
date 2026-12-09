"""設定画面の E2E テスト（Playwright、Issue #21）。

通知設定の保存先は PROJECT_ROOT 直下のファイルのため、テストごとに一時ディレクトリへ向ける。
ライブサーバーは同じプロセスのスレッドで動くので、monkeypatch の変更がサーバー側にも効く。
"""

from pathlib import Path
from typing import Any, List

import pytest

from modules.scheduler import scheduler_instance
from util import config_util

# playwright が入っていない環境（ローカルの開発環境など）では、このファイルのテストを飛ばす
expect = pytest.importorskip("playwright.sync_api").expect


@pytest.fixture
def notification_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config_util, "PROJECT_ROOT", tmp_path)
    return tmp_path


@pytest.mark.playwright
def test_e2e_settings_page_has_no_javascript_errors_or_failed_api_calls(
    page: Any, live_server: str, notification_root: Path
) -> None:
    """設定画面を開いても、JavaScript の未処理の例外と、失敗した API の呼び出しがない。"""
    errors: List[str] = []
    failed_calls: List[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response", lambda response: failed_calls.append(response.url) if "/api/" in response.url and response.status >= 400 else None)

    page.goto(f"{live_server}/settings")
    page.wait_for_load_state("networkidle")

    assert errors == []
    assert failed_calls == []


@pytest.mark.playwright
def test_e2e_settings_page_shows_current_configuration(page: Any, live_server: str, notification_root: Path) -> None:
    """現在の設定（起動時に決めた既定のタイムゾーンと、システムジョブのファイル）が表示される。"""
    page.goto(f"{live_server}/settings")

    expect(page.locator("#config-default-timezone")).to_have_text(scheduler_instance.get_default_timezone())
    expect(page.locator("#config-system-jobs-file")).to_have_text(str(config_util.config.system_jobs_file))
    expect(page.locator("#config-system-jobs-file-exists")).to_have_text(
        "あり" if config_util.config.system_jobs_file.is_file() else "なし"
    )


@pytest.mark.playwright
def test_e2e_settings_page_saves_notification_settings_and_reloads_them(
    page: Any, live_server: str, notification_root: Path
) -> None:
    """通知設定を保存すると、保存の結果が画面に出て、画面を開き直しても保存した値が入っている。"""
    recipients = "ops@example.com, dev@example.com"
    webhook = "https://hooks.example.com/services/e2e"

    page.goto(f"{live_server}/settings")
    expect(page.locator("#email-recipients")).to_have_value("")

    page.fill("#email-recipients", recipients)
    page.fill("#webhook-url", webhook)
    page.click("#save-notification")
    expect(page.locator("#notification-status")).to_have_text("保存しました。")

    saved = page.request.get(f"{live_server}/api/config/notification-settings").json()
    assert saved == {"email_recipients": recipients, "webhook_url": webhook}

    page.reload()
    expect(page.locator("#email-recipients")).to_have_value(recipients)
    expect(page.locator("#webhook-url")).to_have_value(webhook)
    # Webhook URL の入力欄は、値を画面に出さない種類（password）である
    expect(page.locator("#webhook-url")).to_have_attribute("type", "password")
