"""``archive_refs.scope: repo`` で、git に確かめられないときと symlink のあるときの固定。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from docsweep import archive_guard
from docsweep.cli import main

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git が無い")

DOC = "docs/local/plan_x.md"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "core.autocrlf=false", *args],
        check=True, capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    (root / "docs/local").mkdir(parents=True)
    (root / ".docsweep.yaml").write_text("archive_refs:\n  scope: repo\n", encoding="utf-8")
    (root / DOC).write_text(
        "---\ntype: plan\nstatus: draft\ndocsweep_state: done\n---\n# [完了] x\n", encoding="utf-8"
    )
    (root / "docs/GUIDE.md").write_text(f"see {DOC}\n", encoding="utf-8", newline="\n")
    _git(root, "init", "-q")
    return root


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "x")


@pytest.mark.parametrize("failure", ["refused", "status", "timeout"])
def test_sweep_stops_when_git_cannot_report_uncommitted_changes(
    repo: Path, failure: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo)
    guide = repo / "docs/GUIDE.md"
    guide.write_text(f"see {DOC}\nedit in progress\n", encoding="utf-8", newline="\n")
    if failure == "refused":  # 所有者の違うフォルダを git が拒むとき
        monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    else:
        real = archive_guard._git

        def _broken(root, *args, **kwargs):
            if args[0] != "status":
                return real(root, *args, **kwargs)
            if failure == "timeout":
                return None
            return subprocess.CompletedProcess(args, 128, "", "fatal: index file corrupt")

        monkeypatch.setattr(archive_guard, "_git", _broken)
    before = guide.read_bytes()
    assert main(["sweep", "--root", str(repo), "--json"]) != 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["moved"] == []
    assert payload["failed"]
    assert (repo / DOC).is_file()
    assert guide.read_bytes() == before


def test_folder_that_is_not_a_git_repository_still_sweeps(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    (root / "docs/local").mkdir(parents=True)
    (root / ".docsweep.yaml").write_text("archive_refs:\n  scope: repo\n", encoding="utf-8")
    (root / DOC).write_text("# [完了] x\n", encoding="utf-8")
    assert main(["sweep", "--root", str(root)]) == 0
    assert (root / "docs/local/archive/plan_x.md").is_file()


def test_tracked_symlink_stays_a_symlink(repo: Path) -> None:
    alias = repo / "docs/ALIAS.md"
    try:
        os.symlink("GUIDE.md", alias)
    except OSError:
        pytest.skip("symlink を作れない環境")
    _commit(repo)
    assert main(["sweep", "--root", str(repo)]) == 0
    assert alias.is_symlink()
    assert (repo / "docs/GUIDE.md").read_text(encoding="utf-8") == (
        "see docs/local/archive/plan_x.md\n"
    )


def test_symlink_that_leaves_the_repository_is_not_copied_in(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text(f"see {DOC}\n", encoding="utf-8", newline="\n")
    alias = repo / "docs/ALIAS.md"
    try:
        os.symlink(outside, alias)
    except OSError:
        pytest.skip("symlink を作れない環境")
    _commit(repo)
    main(["sweep", "--root", str(repo)])
    assert alias.is_symlink()
    assert outside.read_text(encoding="utf-8") == f"see {DOC}\n"
