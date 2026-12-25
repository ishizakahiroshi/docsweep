"""看板のキー操作・絞り込み・失敗の表示の固定。

画面側の JS は DOM の試験環境が無いので、``test_edit_pane_raw_guard.py`` と同じく守りの形を字面で確かめる。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from docsweep.config import load_config  # noqa: E402
from docsweep.server.app import create_app  # noqa: E402

TOKEN = "test-token-board"
STATIC = Path(__file__).resolve().parents[1] / "docsweep" / "server" / "static"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "dev" / "proj"
    (root / ".git").mkdir(parents=True)
    return root


def _client(project: Path, token: str = TOKEN) -> TestClient:
    cfg = load_config(
        explicit_roots=[str(project.parent)], global_path=project.parent / "no_global.yaml"
    )
    return TestClient(create_app(cfg, token=token))


def test_cards_carry_flags_and_review_status_for_the_filters(project: Path) -> None:
    (project / "plan_x.md").write_text(
        "---\ntype: plan\nreview_status: published\n---\n# 見出しだけ\n", encoding="utf-8"
    )
    html = _client(project).get("/board", headers={"x-docsweep-token": TOKEN}).text
    assert 'data-review="published"' in html
    assert re.search(r'data-flags="[^"]*needs_fix', html)


def _js(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_browser_shortcuts_do_not_edit_documents() -> None:
    js = _js("keymap.js")
    handlers = js.split('document.addEventListener("keydown"')[1:]
    assert len(handlers) == 2
    for handler in handlers:
        guard = handler.index("if (e.ctrlKey || e.metaKey || e.altKey) return;")
        assert guard < handler.index("preventDefault", handler.index("INPUT"))


def test_dates_are_taken_from_the_local_clock() -> None:
    assert "toISOString().slice" not in _js("keymap.js")


def test_escape_in_the_search_box_recounts_the_visible_cards() -> None:
    clear = _js("keymap.js").split('e.target.id === "card-search") {\n      if (e.key === "Escape")', 1)[1]
    assert "updateBulkBar();" in clear.split("return;", 1)[0]


def test_failed_drop_is_reported() -> None:
    drop = _js("dnd.js").split('document.addEventListener("drop"')[1]
    assert len(re.findall(r"report\(\s*await postForm\(", drop)) == 3
    assert drop.count("postForm(") == 4 and "report(r1," in drop


def test_bulk_actions_take_only_the_visible_cards() -> None:
    """絞り込みで隠れているカードを、列の一括ボタン・全選択・プロジェクトでの選択に入れない。"""
    js = _js("keymap.js")

    def body(name: str) -> str:
        return js.split(f"function {name}(", 1)[1].split("\n  }\n", 1)[0]

    for hidden in ("card.hidden", '"filter-hide"', '"snoozed"', "showSnoozed"):
        assert hidden in body("isFilteredOut")
    assert "!isFilteredOut(card)" in body("visibleCards")
    assert "visibleCards(" in body("sectionCardPaths") and "visibleCards(" in body("selectProjectOnly")
    assert "isFilteredOut(" in body("setProjectSelection")
    # 隠れたカードを含む一覧は、選択から「もう無いカード」を落とすときだけに使う。
    assert js.count("allCardPaths()") == 2
    assert "new Set(allCardPaths())" in body("syncSelectionToCheckboxes")
