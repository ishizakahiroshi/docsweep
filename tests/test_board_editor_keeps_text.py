"""看板の編集欄が、保存した項目・書きかけの本文・改行を黙って失わないことの固定。

本文保存は Node があれば実際の JS に遅延応答を返す。他の画面操作は守りの形を字面で確かめる。
"""

from __future__ import annotations

import shutil
import subprocess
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


def _save(project: Path, path: Path, content: str) -> None:
    response = _client(project).post(
        "/api/cards/content",
        data={"path": str(path), "content": content},
        headers={"x-docsweep-token": TOKEN},
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_saving_from_the_editor_keeps_the_document_newlines(project: Path, newline: bytes) -> None:
    doc = project / "plan_x.md"
    original = "# [計画] x\n\n1\n2\n3\n".encode().replace(b"\n", newline)
    doc.write_bytes(original)
    # ブラウザの textarea は、改行を LF にそろえて送る。
    _save(project, doc, "# [計画] x\n\n1\n2x\n3\n")
    assert doc.read_bytes() == original.replace(b"2", b"2x")


def test_explicit_crlf_content_is_written_as_given(project: Path) -> None:
    doc = project / "plan_x.md"
    doc.write_bytes("# [計画] x\n".encode())
    _save(project, doc, "# [計画] y\r\n")
    assert doc.read_bytes() == "# [計画] y\r\n".encode()


def _js(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def _function(js: str, head: str) -> str:
    body = js[js.index(head):]
    return body[: body.index("\n  }\n")]


def test_pending_save_keeps_later_edits_and_ignores_stale_responses() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to exercise the editor")
    features = subprocess.run(
        [node, "-p", "typeof Response !== 'undefined' && typeof Response.json === 'function'"],
        capture_output=True,
        check=True,
        text=True,
        timeout=5,
    )
    if features.stdout.strip() != "true":
        pytest.skip("The editor tests require Node.js with Response.json()")
    suite = Path(__file__).with_name("edit-save.test.mjs")
    subprocess.run([node, "--test", str(suite)], check=True, timeout=15)


def test_saving_fields_refreshes_the_editor_text() -> None:
    js = _js("edit.js")
    for head in ("async function saveOkf()", "async function claim(unclaim)"):
        body = _function(js, head)
        assert "isDirty()" in body
        assert "await refreshEditor();" in body


def test_switching_cards_asks_before_dropping_unsaved_text() -> None:
    js = _js("edit.js")
    body = _function(js, "async function loadEditPane(card)")
    assert body.index("isDirty()") < body.index("currentPath = ")
    assert "beforeunload" in js


def test_preview_buttons_are_wired() -> None:
    js = _js("edit.js")
    assert "/api/open" in js and "/api/reveal" in js
