"""編集ペイン（edit.js）は、生 MD を読めたときだけ編集・保存できる。

生 MD を取れなかった（秘密を含むので 403・UTF-8 で読めない など）ときに、プレビューの
文字列や失敗の文言が textarea に入り、そのまま保存すると本文を全部置き換えてしまう。
edit.js は DOM の試験環境が無いので、守りの形を字面で確かめる。
"""

from __future__ import annotations

import re
from pathlib import Path

EDIT_JS = Path(__file__).resolve().parents[1] / "docsweep" / "server" / "static" / "edit.js"


def _js() -> str:
    return EDIT_JS.read_text(encoding="utf-8")


def test_edit_js_does_not_fill_the_textarea_from_the_preview():
    js = _js()
    assert not re.search(r"ta\.value\s*=\s*previewEl\.textContent", js)


def test_edit_js_save_requires_raw_content_loaded():
    js = _js()
    body = js[js.index("async function saveContent()"):]
    body = body[: body.index("\n  }\n")]
    assert re.search(r"if\s*\(\s*!currentPath\s*\|\|\s*!editable\s*\)\s*return;", body)


def test_edit_js_discards_stale_load_results():
    js = _js()
    body = js[js.index("async function loadEditPane(card)"):]
    body = body[: body.index("window.__docsweepLoadEditPane")]
    assert "loadSeq" in body
    assert re.search(r"if\s*\(\s*seq\s*!==\s*loadSeq\s*\)\s*return;", body)


def test_edit_js_ctrl_s_saves_only_from_the_editor():
    js = _js()
    handler = js[js.index('document.addEventListener("keydown"'):]
    assert ".ep-editor" in handler
    assert ".edit-pane\")" not in handler
