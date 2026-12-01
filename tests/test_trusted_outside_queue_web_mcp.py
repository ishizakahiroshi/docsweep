"""スキャンルートの外へつないだ queue の文書を、看板と MCP から開いて直せる（trusted_queue_dirs の先だけ）。

project の docs/local を junction / symlink でスキャンルートの外のフォルダへつないでいると、その文書は
看板に出るのに、プレビュー・編集・ラベル変更が拒否されていた（Web は 403、MCP は path_scope）。
利用者の ``~/.docsweep/config.yaml`` の ``trusted_queue_dirs`` に書いた先へつないだ queue に限って、
看板と MCP から扱えるようにする（undo・archive と同じ信じ方）。宣言の無い先・queue としてつないで
いない先は、今までどおり拒否する。値はすべて合成。
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from docsweep.config import load_config

TOKEN = "t" * 32


def _directory_link(link: Path, target: Path, kind: str) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junction は Windows だけ")
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True
        )
        if result.returncode != 0:
            pytest.skip("directory junction creation is unavailable")
        return
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlink creation is unavailable")


@pytest.fixture(autouse=True)
def _fresh_alias_cache():
    from docsweep.scan import clear_work_dir_alias_cache

    clear_work_dir_alias_cache()
    yield
    clear_work_dir_alias_cache()


def _outside_queue(tmp_path: Path, kind: str) -> tuple[Path, Path, Path, Path]:
    """スキャンルート（dev）の中の repo の docs/local が、ルートの外（drive）を指す構成。"""
    if shutil.which("git") is None:
        pytest.skip("git が無い")
    root = tmp_path / "dev"
    repo = root / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, capture_output=True)
    (repo / ".gitignore").write_text("docs/local/\n.docsweep/\n", encoding="utf-8")
    drive = tmp_path / "drive"
    outside = drive / "repo-local"
    outside.mkdir(parents=True)
    plan = outside / "plan_outside.md"
    plan.write_text("# [計画] 外の queue\n\n## 概要\n\n合成の文書。\n", encoding="utf-8")
    _directory_link(repo / "docs" / "local", outside, kind)
    return root, repo, drive, plan


def _cfg(tmp_path: Path, root: Path, trusted: list[Path] | None = None):
    global_path = tmp_path / "global.yaml"
    text = "roots: []\n"
    if trusted:
        text += "trusted_queue_dirs:\n" + "".join(f"  - '{p.as_posix()}'\n" for p in trusted)
    global_path.write_text(text, encoding="utf-8")
    return load_config(explicit_roots=[str(root)], global_path=global_path)


def _client(cfg):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from docsweep.server.app import create_app

    return TestClient(create_app(cfg, token=TOKEN))


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_web_opens_and_edits_doc_in_declared_outside_queue(tmp_path: Path, kind: str) -> None:
    from docsweep.state import get_view_state

    root, repo, drive, plan = _outside_queue(tmp_path, kind)
    client = _client(_cfg(tmp_path, root, trusted=[drive]))
    path = plan.resolve().as_posix()

    raw = client.get("/api/cards/raw", params={"token": TOKEN, "path": path})
    assert raw.status_code == 200, raw.text
    assert "外の queue" in raw.json()["content"]
    assert client.get("/preview", params={"token": TOKEN, "path": path}).status_code == 200

    new_text = "# [計画] 外の queue\n\n## 概要\n\n直した本文。\n"
    saved = client.post(
        "/api/cards/content",
        data={"token": TOKEN, "path": path, "content": new_text,
              "expected_mtime": str(plan.stat().st_mtime)},
    )
    assert saved.status_code == 200, saved.text
    assert plan.read_text(encoding="utf-8") == new_text

    pinned = client.post("/api/cards/pin", data={"token": TOKEN, "path": path, "pinned": "true"})
    assert pinned.status_code == 200, pinned.text
    assert get_view_state(repo.resolve(), plan.resolve()).pinned is True
    assert not (plan.parent / ".docsweep").exists()


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_web_still_refuses_outside_queue_without_declaration(tmp_path: Path, kind: str) -> None:
    root, _repo, _drive, plan = _outside_queue(tmp_path, kind)
    client = _client(_cfg(tmp_path, root))
    path = plan.resolve().as_posix()

    assert client.get("/api/cards/raw", params={"token": TOKEN, "path": path}).status_code == 403
    before = plan.read_text(encoding="utf-8")
    saved = client.post(
        "/api/cards/content", data={"token": TOKEN, "path": path, "content": "# [計画] x\n"}
    )
    assert saved.status_code == 403
    assert plan.read_text(encoding="utf-8") == before


def test_web_refuses_declared_folder_that_no_project_links_as_queue(tmp_path: Path) -> None:
    root, _repo, drive, _plan = _outside_queue(tmp_path, "junction")
    stray = drive / "other" / "plan_stray.md"
    stray.parent.mkdir(parents=True)
    stray.write_text("# [計画] stray\n", encoding="utf-8")
    client = _client(_cfg(tmp_path, root, trusted=[drive]))

    r = client.get("/api/cards/raw", params={"token": TOKEN, "path": stray.resolve().as_posix()})

    assert r.status_code == 403


def test_web_refuses_git_tracked_symlink_queue_even_when_declared(tmp_path: Path) -> None:
    """clone で来た（git に追跡された）symlink の queue は、宣言があっても信じない。"""
    root, repo, drive, plan = _outside_queue(tmp_path, "symlink")
    (repo / ".gitignore").write_text(".docsweep/\n", encoding="utf-8")
    for args in (("config", "core.symlinks", "true"), ("add", "docs/local")):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    client = _client(_cfg(tmp_path, root, trusted=[drive]))

    r = client.get("/api/cards/raw", params={"token": TOKEN, "path": plan.resolve().as_posix()})

    assert r.status_code == 403


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_mcp_updates_status_of_doc_in_declared_outside_queue(tmp_path: Path, kind: str) -> None:
    pytest.importorskip("mcp.server.fastmcp")
    from docsweep.mcp_server import _project_root_for, build_server

    root, repo, drive, plan = _outside_queue(tmp_path, kind)
    cfg = _cfg(tmp_path, root, trusted=[drive])
    tool = build_server(cfg)._tool_manager._tools["update_status"].fn

    out = tool(path=str(plan.resolve()), new_status="in-progress")

    assert "error" not in out, out
    assert out["old_label"] != out["new_label"]
    assert _project_root_for(plan.resolve(), cfg) == repo.resolve()


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_mcp_still_refuses_outside_queue_without_declaration(tmp_path: Path, kind: str) -> None:
    pytest.importorskip("mcp.server.fastmcp")
    from docsweep.mcp_server import build_server

    root, _repo, _drive, plan = _outside_queue(tmp_path, kind)
    before = plan.read_text(encoding="utf-8")
    tool = build_server(_cfg(tmp_path, root))._tool_manager._tools["update_status"].fn

    out = tool(path=str(plan.resolve()), new_status="in-progress")

    assert out.get("kind") == "path_scope"
    assert plan.read_text(encoding="utf-8") == before
