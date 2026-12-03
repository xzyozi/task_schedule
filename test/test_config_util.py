"""config_util の設定取得に関するテスト。"""

import pytest

from util.config_util import config


def test_email_config_does_not_store_password_in_shared_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """email_config がパスワードを返しても、共有の設定 dict には書き込まない（Issue #33）。"""
    monkeypatch.setenv("EMAIL_SENDER_PASSWORD", "dummy-password")

    email_conf = config.email_config

    assert email_conf["smtp_password"] == "dummy-password"
    assert "smtp_password" not in (config.get("email", {}) or {})


def test_email_config_returns_independent_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """返した dict を変更しても、共有の設定 dict は変わらない。"""
    monkeypatch.setenv("EMAIL_SENDER_PASSWORD", "dummy-password")

    email_conf = config.email_config
    email_conf["smtp_server"] = "changed.example.com"

    assert config.get("email.smtp_server") != "changed.example.com"
