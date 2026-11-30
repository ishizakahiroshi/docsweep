"""看板と MCP の ``archive_done`` も ``archive_refs.scope: repo`` に従う。

sweep / promote / apply / release close と同じく、移す前の止め（held）・repo 全体の
参照の書き換え・移した後の検証を通す。止めた文書は移さず、``skipped`` にも理由つきで出す
（「スキャン結果にこのパスがありません」とは出さない）。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from docsweep.config import load_config
from docsweep.i18n import t
from docsweep.services.archive import archive_done

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git が無い")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "core.hooksPath=.no-hooks", "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True,
    )


def _put(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def _plan(path: Path) -> Path:
    return _put(path, "\n".join([
        "---", "type: plan", "status: done", "---",
        "# [完了] 合成", "", "## 概要", "", "本文", "",
    ]))


def _read(path: Path) -> str:
    return path.open("r", encoding="utf-8", newline="").read()


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    q = root / "docs" / "local"
    _put(root / ".docsweep.yaml", "\n".join([
        "archive_dir: docs/local/archive",
        "archive_refs:",
        "  scope: repo",
        "",
    ]))
    _put(root / ".gitignore", ".docsweep/\nglobal.yaml\n")
    _plan(q / "plan_free.md")
    _plan(q / "plan_coderef.md")
    _put(root / "src" / "app.py", "# 仕様は docs/local/plan_coderef.md を見る\n")
    _put(root / "docs" / "obsidian" / "note.md", "docs/local/plan_free.md を見る\n")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _cfg(root: Path):
    global_path = root / "global.yaml"
    global_path.write_text("roots: []\n", encoding="utf-8")
    return load_config(project_dir=root, explicit_roots=[str(root)], global_path=global_path)


def _paths(root: Path) -> list[str]:
    q = root / "docs" / "local"
    return [str(q / "plan_free.md"), str(q / "plan_coderef.md")]


def test_named_archive_holds_code_referenced_doc_and_rewrites_repo_refs(project: Path):
    q = project / "docs" / "local"

    res = archive_done(config=_cfg(project), paths=_paths(project))

    assert {Path(m.src).name for m in res.moved} == {"plan_free.md"}
    assert (q / "plan_coderef.md").is_file()
    assert (q / "archive" / "plan_free.md").is_file()
    assert _read(project / "docs" / "obsidian" / "note.md") == (
        "docs/local/archive/plan_free.md を見る\n"
    )
    payload = res.to_dict()
    held = {(Path(item["path"]).name, item["reason"]) for item in payload["held"]}
    assert held == {("plan_coderef.md", "referenced_by_code")}
    assert payload["verify"]["ok"] is True, payload["verify"]
    skipped = {Path(s["path"]).name: s["reason"] for s in payload["skipped"]}
    assert set(skipped) == {"plan_coderef.md"}
    assert skipped["plan_coderef.md"] != t("services_archive.skip_not_found")


def test_named_archive_dry_run_reports_the_same_hold_and_moves_nothing(project: Path):
    q = project / "docs" / "local"

    res = archive_done(config=_cfg(project), paths=_paths(project), dry_run=True)

    assert {Path(m.src).name for m in res.moved} == {"plan_free.md"}
    assert (q / "plan_free.md").is_file()
    assert not (q / "archive").exists()
    assert _read(project / "docs" / "obsidian" / "note.md") == "docs/local/plan_free.md を見る\n"
    payload = res.to_dict()
    assert {Path(item["path"]).name for item in payload["held"]} == {"plan_coderef.md"}
    assert payload["verify"]["preview"] is True


def test_auto_archive_holds_code_referenced_doc(project: Path):
    q = project / "docs" / "local"

    res = archive_done(config=_cfg(project), auto=True)

    assert {Path(m.src).name for m in res.moved} == {"plan_free.md"}
    assert (q / "plan_coderef.md").is_file()
    assert {Path(item["path"]).name for item in res.to_dict()["held"]} == {"plan_coderef.md"}


def test_mcp_archive_done_reports_held_and_verify(project: Path):
    pytest.importorskip("mcp.server.fastmcp")
    from docsweep.mcp_server import build_server

    q = project / "docs" / "local"
    server = build_server(_cfg(project))
    tool = server._tool_manager._tools["archive_done"].fn

    out = tool(paths=_paths(project))

    assert {Path(m["from"]).name for m in out["moved"]} == {"plan_free.md"}
    assert (q / "plan_coderef.md").is_file()
    assert {Path(item["path"]).name for item in out["held"]} == {"plan_coderef.md"}
    assert out["verify"]["ok"] is True, out["verify"]


def test_project_without_repo_scope_is_unchanged(tmp_path: Path):
    root = tmp_path / "plain"
    q = root / "docs" / "local"
    _put(root / ".docsweep.yaml", "archive_dir: docs/local/archive\n")
    _plan(q / "plan_coderef.md")
    _put(root / "src" / "app.py", "# 仕様は docs/local/plan_coderef.md を見る\n")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")

    res = archive_done(config=_cfg(root), paths=[str(q / "plan_coderef.md")])

    assert {Path(m.src).name for m in res.moved} == {"plan_coderef.md"}
    payload = res.to_dict()
    assert "held" not in payload
    assert "verify" not in payload
