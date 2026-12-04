"""logger_util のファイル出力のテスト（Issue #32）。"""

import logging
from pathlib import Path
from typing import Generator, List

import pytest

from util import logger_util


@pytest.fixture
def isolated_logging(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """setup_logging はルートロガーのハンドラーを入れ替えるため、テストの前後で元に戻す。"""
    root = logging.getLogger()
    saved_handlers: List[logging.Handler] = root.handlers[:]
    saved_level = root.level
    monkeypatch.setattr(logger_util, "_logger_initialized", False)
    monkeypatch.delenv(logger_util.DEV_RELOAD_ENV, raising=False)
    yield
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()
    for handler in saved_handlers:
        root.addHandler(handler)
    root.setLevel(saved_level)


def _flush() -> None:
    for handler in logging.getLogger().handlers:
        handler.flush()


def test_setup_logging_writes_to_file(isolated_logging: None, tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "app.log"

    logger_util.setup_logging(log_file_path=str(log_file))
    logger_util.get_logger("test_logger_util").warning("日本語のメッセージ")
    _flush()

    assert "日本語のメッセージ" in log_file.read_text(encoding="utf-8")


def test_setup_logging_without_file_does_not_create_it(isolated_logging: None, tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "app.log"

    logger_util.setup_logging(log_file_path=str(log_file), enable_file=False)
    logger_util.get_logger("test_logger_util").warning("console only")
    _flush()

    assert not log_file.exists()


def test_setup_logging_continues_when_file_cannot_be_opened(isolated_logging: None, tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("this is a file, not a directory", encoding="utf-8")

    # ディレクトリの場所にファイルがあるため、ログファイルを開けない
    logger_util.setup_logging(log_file_path=str(blocker / "app.log"))

    assert logger_util._logger_initialized is True


def test_is_dev_reload_detects_command_line_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(logger_util.DEV_RELOAD_ENV, raising=False)

    assert logger_util.is_dev_reload(["main.py", "--reload"]) is True
    assert logger_util.is_dev_reload(["main.py"]) is False


def test_mark_dev_reload_is_visible_to_child_process(monkeypatch: pytest.MonkeyPatch) -> None:
    # 先に monkeypatch で値を設定しておくと、失敗してもテスト終了時に元の状態へ戻る
    monkeypatch.setenv(logger_util.DEV_RELOAD_ENV, "0")
    assert logger_util.is_dev_reload(["main.py"]) is False

    logger_util.mark_dev_reload()

    # 自動再起動の子プロセスのコマンドライン引数には --reload が含まれない
    assert logger_util.is_dev_reload(["multiprocessing-child"]) is True
