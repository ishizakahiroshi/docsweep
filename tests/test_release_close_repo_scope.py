"""``release close`` も ``archive_refs.scope: repo`` に従う。

sweep / promote / apply と同じく、移す前の止め（held）・repo 全体の参照の書き換え・
移した後の検証を通す。dry-run と本実行で同じ候補になる。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from docsweep.cli import main
from docsweep.config import load_config
from docsweep.release import close_release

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
        "---", "type: plan", "status: done", "target_release: v2.3.x", "---",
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
        "archive_partition: release",
        "release_tracking:",
        "  mode: enabled",
        "  archive_group_by: minor",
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
    _git(root, "tag", "v2.3.4")
    return root


def _cfg(root: Path):
    global_path = root / "global.yaml"
    global_path.write_text("roots: []\n", encoding="utf-8")
    return load_config(project_dir=root, explicit_roots=[str(root)], global_path=global_path)


def test_release_close_dry_run_holds_code_referenced_doc(project: Path):
    preview = close_release(_cfg(project), "v2.3.4", dry_run=True)

    assert {Path(item["path"]).name for item in preview.movable} == {"plan_free.md"}
    payload = preview.to_dict()
    held = {(Path(item["path"]).name, item["reason"]) for item in payload["held"]}
    assert held == {("plan_coderef.md", "referenced_by_code")}
    assert payload["verify"]["preview"] is True
    note_updates = [u for u in payload["ref_updates"] if u["path"].endswith("docs/obsidian/note.md")]
    assert note_updates, payload["ref_updates"]


def test_release_close_holds_rewrites_repo_refs_and_verifies(project: Path):
    q = project / "docs" / "local"

    result = close_release(_cfg(project), "v2.3.4")

    assert {Path(item["src"]).name for item in result.moved} == {"plan_free.md"}
    assert (q / "plan_coderef.md").is_file()
    assert (q / "archive" / "v2.3.x" / "plan_free.md").is_file()
    assert _read(project / "docs" / "obsidian" / "note.md") == (
        "docs/local/archive/v2.3.x/plan_free.md を見る\n"
    )
    payload = result.to_dict()
    assert {Path(item["path"]).name for item in payload["held"]} == {"plan_coderef.md"}
    assert payload["verify"]["ok"] is True, payload["verify"]


def test_release_close_cli_reports_held_in_json(project: Path, capsys):
    _cfg(project)  # global.yaml を作る
    code = main([
        "release", "close", "v2.3.4", "--dry-run", "--json",
        "--root", str(project), "--project-dir", str(project),
        "--config", str(project / "global.yaml"),
    ])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0, payload
    assert {Path(item["path"]).name for item in payload["held"]} == {"plan_coderef.md"}
