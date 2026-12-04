"""画面の JavaScript が呼ぶ API のパスのテスト（Issue #43、#44）。"""

from pathlib import Path
import re
from typing import Any, List

STATIC_DIR = Path(__file__).parent.parent / "src" / "webgui" / "static"


def _read(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_every_api_base_url_fetch_includes_api_prefix() -> None:
    """getApiBaseUrl() に続くパスは /api/ で始まる。API のルーターの接頭辞が /api のため（Issue #43）。"""
    pattern = re.compile(r"getApiBaseUrl\(\)\}(/[^`'\"]*)")
    wrong: List[str] = []
    for js_file in sorted(STATIC_DIR.glob("*.js")):
        for line_no, line in enumerate(js_file.read_text(encoding="utf-8").splitlines(), start=1):
            for match in pattern.finditer(line):
                if not match.group(1).startswith("/api/"):
                    wrong.append(f"{js_file.name}:{line_no}: {match.group(0)}")
    assert wrong == []


def test_dashboard_pause_and_resume_call_the_api_path() -> None:
    assert "/api/scheduler/jobs/${schedulerId}/${action}" in _read("script.js")


def test_jobs_js_wires_bulk_actions() -> None:
    """一括操作のボタンと全選択のチェックボックスに、クリックなどの処理がある（Issue #44）。"""
    text = _read("jobs.js")
    for element in ("bulkPauseBtn", "bulkResumeBtn", "bulkDeleteBtn", "selectAllCheckbox"):
        assert re.search(rf"\b{element}\.addEventListener\(", text), element


def test_jobs_js_wires_the_search_input() -> None:
    """検索欄に入力の処理がある。要素を取得しただけで使わない状態を防ぐ。"""
    assert re.search(r"\bsearchInput\.addEventListener\(\s*'input'", _read("jobs.js"))


def test_bulk_actions_only_target_visible_rows() -> None:
    """検索で隠れた行を、一括操作や全選択の対象にしない。見えない行を誤って削除しないため。"""
    text = _read("jobs.js")
    assert "function getVisibleCheckboxes()" in text
    assert "getVisibleCheckboxes().filter(checkbox => checkbox.checked)" in text


def test_bulk_api_paths_used_by_jobs_js_exist(client: Any) -> None:
    """jobs.js が呼ぶ一括操作のパスが、API に存在する。"""
    text = _read("jobs.js")
    paths = client.get("/openapi.json").json()["paths"]
    for path in ("/api/scheduler/jobs/bulk/pause", "/api/scheduler/jobs/bulk/resume", "/api/jobs/bulk/delete"):
        assert path in text
        assert path in paths
