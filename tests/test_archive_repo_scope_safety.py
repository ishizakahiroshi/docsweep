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


@pytest.mark.parametrize("kind", ["symlink", "junction"])
@pytest.mark.parametrize("option", ["config", "flag"])
def test_queue_linked_outside_the_repository_still_sweeps(
    tmp_path: Path, kind: str, option: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """作業フォルダを link でリポジトリの外へ出していても、外の文書は ignore の対象でないだけで移せる。"""
    root = tmp_path / "app"
    notes = tmp_path / "notes"
    (root / "docs").mkdir(parents=True)
    notes.mkdir()
    link = root / "docs/local"
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junction は Windows だけ")
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(notes)], check=True, capture_output=True
        )
    else:
        try:
            os.symlink(notes, link, target_is_directory=True)
        except OSError:
            pytest.skip("symlink を作れない環境")
    (root / ".gitignore").write_text("docs/local\n", encoding="utf-8")
    args = ["sweep", "--root", str(root), "--json"]
    if option == "config":
        (root / ".docsweep.yaml").write_text("archive_refs:\n  scope: repo\n", encoding="utf-8")
    else:
        args += ["--ref-scope", "repo"]
    trusted = tmp_path / "config.yaml"
    trusted.write_text(f"trusted_queue_dirs:\n- '{notes.as_posix()}'\n", encoding="utf-8")
    (notes / "plan_x.md").write_text("# [完了] x\n", encoding="utf-8")
    _git(root, "init", "-q")
    _commit(root)
    assert main([*args, "--config", str(trusted)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["moved"]) == 1
    assert payload["failed"] == []
    assert (notes / "archive/plan_x.md").is_file()


@pytest.mark.parametrize("option", ["config", "flag"])
def test_ignored_document_moves_to_an_archive_outside_the_repository(
    repo: Path, tmp_path: Path, option: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """archive 先が作業ツリーの外なら、移しても git に拾われないので、ignore を理由に止めない。"""
    (repo / ".gitignore").write_text("docs/local\n", encoding="utf-8")
    (repo / "docs/GUIDE.md").write_text("guide\n", encoding="utf-8")
    args = ["sweep", "--root", str(repo), "--json"]
    if option == "flag":
        (repo / ".docsweep.yaml").unlink()
        args += ["--ref-scope", "repo"]
    _commit(repo)
    outside = tmp_path / "shelf"
    config = tmp_path / "config.yaml"
    config.write_text(f"archive_dir: '{outside.as_posix()}'\n", encoding="utf-8")
    assert main([*args, "--config", str(config)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload.get("held", []) == []
    assert len(payload["moved"]) == 1
    assert not (repo / DOC).exists()
    assert len(list(outside.rglob("plan_x.md"))) == 1


def test_ignored_paths_are_still_reported_next_to_outside_paths(
    repo: Path, tmp_path: Path
) -> None:
    (repo / ".gitignore").write_text("docs/local/*.md\n", encoding="utf-8")
    inside = repo / DOC
    ignored = archive_guard._git_ignored(repo, [tmp_path / "outside.md", inside, repo / "docs/GUIDE.md"])
    assert ignored == {archive_guard._key(inside)}
    assert archive_guard._git_ignored(repo, [tmp_path / "outside.md"]) == set()


def test_check_ignore_failure_inside_the_repository_still_stops(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo)
    real = archive_guard._git

    def _broken(root, *args, **kwargs):
        if args[0] != "check-ignore":
            return real(root, *args, **kwargs)
        return subprocess.CompletedProcess(args, 128, "", "fatal: broken")

    monkeypatch.setattr(archive_guard, "_git", _broken)
    assert main(["sweep", "--root", str(repo), "--json"]) != 0
    assert json.loads(capsys.readouterr().out)["moved"] == []
    assert (repo / DOC).is_file()
